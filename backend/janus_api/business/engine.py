"""The workflow runner: carries out a workflow's steps, one run at a time, in the worker.

A workflow has a draft (what the editor saves) and published versions. Events start runs of the
live version only, and each run keeps the version it started with, so editing the draft never
changes what is running.

A run is an `AutomationExecution`. It waits as `pending_approval` until someone approves it, or as
`queued` when the workflow needs no approval. The worker claims one due run (queued, approved, or
waiting with its wake-up time passed), then carries out its steps in order inside one transaction
and records each step's outcome on the run. A Wait step puts the run back to sleep (`waiting`,
`wake_at`); an If/else step takes its Yes or its No branch and then carries on after it.

Only the steps in `STEPS` are carried out. A run whose workflow has any other step is refused
before anything happens, so a workflow never half-runs because a later step was only a plan.

Steps act as a person, never as Janus itself: the person who started the run (for a run started by
an event, the person who published the workflow). Approving a run never changes who it acts as:
the approver is recorded on the run (`approved_by`), and the steps after the approval still act as
the publisher, as the publish dialog promises. Their current role decides what the step may do,
exactly as it would if they did it on the screen.
"""

import json
import logging
import random
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.business.access import may_open
from janus_api.business.models import (
    AutomationExecution,
    AutomationNotice,
    AutomationWorkflow,
    AutomationWorkflowVersion,
    BusinessWorkspace,
)
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context

if TYPE_CHECKING:
    from janus_api.crm.models import Lead

log = logging.getLogger("janus")
IST = timezone(timedelta(hours=5, minutes=30))
APPROVAL_ACTIONS = frozenset({"approval", "request_approval", "require_approval"})
LOGIC = frozenset({"business", "logic", ""})
# At most this many steps are carried out in one run, and branches nest at most this deep.
MAX_STEPS = 100
MAX_DEPTH = 3
MAX_WAIT = timedelta(days=90)
# Failed runs in a row before a workflow pauses itself, and how often its owner is told.
PAUSE_AFTER = 5
ALERT_EVERY = timedelta(hours=1)

# ---------------------------------------------------------------------------------------------
# The registry: how a workflow can start, and what each step does, needs and may be offered with.
# The editor reads both from the catalog, so the screen and the runner never disagree.
# ---------------------------------------------------------------------------------------------

CHAT_TRIGGERS = ("chat_started", "chat_message", "chat_overdue", "chat_closed", "chat_opted_out")
DEAL_TRIGGERS = ("deal_won", "deal_lost", "deal_stage_changed", "deal_reopened")
QUOTE_TRIGGERS = ("quote_sent", "quote_accepted", "quote_declined", "quote_expired")

TRIGGERS: dict[str, dict[str, Any]] = {
    "manual": {"label": "Run by hand", "record": None, "gives": (), "module": "", "group": "Other"},
    "lead_created": {
        "label": "When a lead comes in",
        "record": "lead",
        "gives": ("lead",),
        "module": "crm_sales",
        "group": "Leads",
        "filters": ("sources", "workspaceId", "owner"),
    },
    "lead_stage_changed": {
        "label": "When a lead moves stage",
        "record": "lead",
        "gives": ("lead",),
        "module": "crm_sales",
        "group": "Leads",
        "filters": ("fromStage", "stage", "workspaceId", "owner"),
    },
    "lead_quiet": {
        "label": "When a lead has no activity for some days",
        "record": "lead",
        "gives": ("lead",),
        "module": "crm_sales",
        "group": "Leads",
        "filters": ("days", "stage", "workspaceId", "owner"),
    },
    "deal_stage_changed": {
        "label": "When a deal moves stage",
        "record": "deal",
        "gives": ("deal", "lead"),
        "module": "crm_sales",
        "group": "Deals",
        "filters": ("fromStage", "stage", "workspaceId", "owner"),
    },
    "deal_quiet": {
        "label": "When a deal has no activity for some days",
        "record": "deal",
        "gives": ("deal", "lead"),
        "module": "crm_sales",
        "group": "Deals",
        "filters": ("days", "stage", "workspaceId", "owner"),
    },
    "deal_won": {
        "label": "When a deal is won",
        "record": "deal",
        "gives": ("deal", "lead"),
        "module": "crm_sales",
        "group": "Deals",
        "filters": ("workspaceId", "owner"),
    },
    "deal_lost": {
        "label": "When a deal is lost",
        "record": "deal",
        "gives": ("deal", "lead"),
        "module": "crm_sales",
        "group": "Deals",
        "filters": ("workspaceId", "owner"),
    },
    "deal_reopened": {
        "label": "When a closed deal is reopened",
        "record": "deal",
        "gives": ("deal", "lead"),
        "module": "crm_sales",
        "group": "Deals",
        "filters": ("workspaceId", "owner"),
    },
    "quote_sent": {
        "label": "When a quote is sent",
        "record": "quote",
        "gives": ("quote", "deal", "lead"),
        "module": "crm_sales",
        "group": "Quotes",
    },
    "quote_accepted": {
        "label": "When a quote is accepted",
        "record": "quote",
        "gives": ("quote", "deal", "lead"),
        "module": "crm_sales",
        "group": "Quotes",
    },
    "quote_declined": {
        "label": "When a quote is declined",
        "record": "quote",
        "gives": ("quote", "deal", "lead"),
        "module": "crm_sales",
        "group": "Quotes",
    },
    "quote_expired": {
        "label": "When a quote expires",
        "record": "quote",
        "gives": ("quote", "deal", "lead"),
        "module": "crm_sales",
        "group": "Quotes",
    },
    "chat_started": {
        "label": "When a new customer chat starts",
        "record": "chat",
        "gives": ("chat", "lead"),
        "module": "crm_sales",
        "group": "Customer chats",
    },
    "chat_message": {
        "label": "When a customer sends a message",
        "record": "chat",
        "gives": ("chat", "lead"),
        "module": "crm_sales",
        "group": "Customer chats",
    },
    "chat_overdue": {
        "label": "When a chat reply is overdue",
        "record": "chat",
        "gives": ("chat", "lead"),
        "module": "crm_sales",
        "group": "Customer chats",
    },
    "chat_closed": {
        "label": "When a chat is closed",
        "record": "chat",
        "gives": ("chat", "lead"),
        "module": "crm_sales",
        "group": "Customer chats",
    },
    "chat_opted_out": {
        "label": "When a customer sends STOP",
        "record": "chat",
        "gives": ("chat", "lead"),
        "module": "crm_sales",
        "group": "Customer chats",
    },
    "ticket_created": {
        "label": "When a support ticket is opened",
        "record": "ticket",
        "gives": ("ticket",),
        "module": "customer_support",
        "group": "Support",
    },
    "spend_requested": {
        "label": "When a spend request is raised",
        "record": "spend",
        "gives": ("spend",),
        "module": "finance_accounting",
        "group": "Finance",
    },
    "credit_note_raised": {
        "label": "When a credit note or write-off is raised",
        "record": "credit_note",
        "gives": ("credit_note",),
        "module": "finance_accounting",
        "group": "Finance",
    },
    # On the company's clock (Settings → Company → time zone): one run with this week's figures,
    # or one run for each lead or deal that matches, e.g. open deals closing this week.
    "schedule": {
        "label": "On a schedule (one run)",
        "record": None,
        "gives": ("summary",),
        "module": "",
        "group": "Schedule",
        "filters": ("schedule",),
    },
    "schedule_leads": {
        "label": "On a schedule, for each matching lead",
        "record": "lead",
        "gives": ("lead",),
        "module": "crm_sales",
        "group": "Schedule",
        "filters": ("schedule", "match", "stage", "workspaceId", "owner"),
    },
    "schedule_deals": {
        "label": "On a schedule, for each matching deal",
        "record": "deal",
        "gives": ("deal", "lead"),
        "module": "crm_sales",
        "group": "Schedule",
        "filters": ("schedule", "match", "stage", "workspaceId", "owner"),
    },
}
# Triggers the worker starts on its own clock (business/automation_scan.py), not on an event.
QUIET_TRIGGERS = ("lead_quiet", "deal_quiet")
SCHEDULE_TRIGGERS = ("schedule", "schedule_leads", "schedule_deals")
TIME_TRIGGERS = (*QUIET_TRIGGERS, *SCHEDULE_TRIGGERS)
MAX_QUIET_DAYS = 90
SCHEDULE_FREQUENCIES = ("daily", "weekly", "monthly")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# Which records a schedule runs for, by record: the words the editor shows.
SCHEDULE_MATCHES: dict[str, dict[str, str]] = {
    "lead": {
        "open": "Open leads (New, Contacted or Qualified)",
        "follow_up_due": "Open leads with a follow-up due today or earlier",
        "came_in_yesterday": "Leads that came in yesterday",
    },
    "deal": {
        "open": "Open deals",
        "closing_this_week": "Open deals closing this week",
        "closing_this_month": "Open deals closing this month",
        "close_date_passed": "Open deals whose close date has passed",
        "no_close_date": "Open deals with no close date",
    },
}
EVENT_TRIGGERS = tuple(key for key in TRIGGERS if key != "manual" and key not in TIME_TRIGGERS)
# The workspace each record lives in: a workflow about it is for people who may open that workspace.
RECORD_MODULES = {
    str(spec["record"]): str(spec["module"]) for spec in TRIGGERS.values() if spec["record"]
}
# The id an event carries for each record.
RECORD_KEYS = {
    "lead": "lead_id",
    "deal": "deal_id",
    "quote": "quote_id",
    "chat": "conversation_id",
    "ticket": "ticket_id",
    "spend": "fund_request_id",
    "credit_note": "credit_note_id",
}
RECORD_WORDS = {
    "lead": "lead",
    "deal": "deal",
    "quote": "quote",
    "chat": "customer chat",
    "ticket": "ticket",
    "spend": "spend request",
    "credit_note": "credit note or write-off",
    "summary": "sales figures",
}
CHAT_ACTIONS = frozenset(
    {
        "send_chat_message",
        "assign_chat",
        "add_chat_note",
        "tag_chat",
        "close_chat",
        "summarize_chat",
    }
)
CRM = frozenset({"crm_sales"})
# Steps any workspace may use: the module a step is saved under does not limit it.
ANY = frozenset(
    {
        "business",
        "logic",
        "crm_sales",
        "communication",
        "hr_people",
        "finance_accounting",
        "projects_delivery",
        "customer_support",
        "operations_inventory",
        "it_infrastructure",
        "",
    }
)

STEPS: dict[str, dict[str, Any]] = {
    "condition": {
        "label": "If / else",
        "hint": "Check the record and take the Yes or the No branch.",
        "modules": LOGIC,
        "module": "logic",
        "group": "Logic",
    },
    "wait": {
        "label": "Wait",
        "hint": "Pause for a time, or until a date on the record.",
        "modules": LOGIC,
        "module": "logic",
        "group": "Logic",
    },
    "approval": {
        "label": "Wait for approval",
        "hint": "Nothing after this happens until someone approves the run.",
        "modules": LOGIC,
        "module": "business",
        "group": "Logic",
    },
    "send_notification": {
        "label": "Post in Team Chat",
        "hint": "Post a message in a channel, as the person the workflow runs as.",
        "modules": frozenset({"communication", "team_chat", ""}),
        "module": "communication",
        "group": "Team",
        "required": (
            ("channel", "choose the Team Chat channel to post in"),
            ("message", "write the message to post"),
        ),
    },
    "notify_person": {
        "label": "Notify a person",
        "hint": "Tell someone in the bell, and by browser notification if they keep it on.",
        "modules": frozenset({"business", "communication", "crm_sales", ""}),
        "module": "business",
        "group": "Team",
        "required": (
            ("to", "choose who to notify"),
            ("title", "write what to tell them"),
        ),
    },
    "send_email": {
        "label": "Send an email",
        "hint": "Email the customer from your connected mailbox, or email a team member.",
        "modules": frozenset({"business", "communication", "crm_sales", ""}),
        "module": "business",
        "group": "Team",
        "outbound": True,
        "required": (("to", "choose who gets the email"),),
    },
    "call_webhook": {
        "label": "Call a webhook",
        "hint": "Send the record to another app's https address, signed by Janus.",
        "modules": frozenset({"business", ""}),
        "module": "business",
        "group": "Other apps",
        "required": (("url", "enter the https address to send to"),),
    },
    "create_task": {
        "label": "Add a project task",
        "hint": "Add a task to a project in Projects & Delivery.",
        "modules": frozenset({"projects_delivery", ""}),
        "module": "projects_delivery",
        "group": "Team",
        "permissions": ("projects:manage",),
        "required": (
            ("project", "choose the project to add the task to"),
            ("title", "name the task"),
        ),
    },
    "update_lead_stage": {
        "label": "Change the lead's stage",
        "hint": "Move the lead to New, Contacted, Qualified or Lost.",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Leads",
        "needs": "lead",
        "permissions": ("leads:write",),
        "required": (("stage", "choose the stage to move the lead to"),),
    },
    "assign_owner": {
        "label": "Assign the lead",
        "hint": "Make a team member the lead's owner, or the next in the CRM's round robin.",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Leads",
        "needs": "lead",
        "permissions": ("leads:assign",),
        "required": (("ownerId", "choose the team member to assign, or Round robin"),),
    },
    "create_activity": {
        "label": "Add a follow-up",
        "hint": "A call, meeting, email or task on the lead, for its owner.",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Leads",
        "needs": "lead",
        "permissions": ("leads:write",),
        "required": (
            ("activityType", "choose the activity type"),
            ("subject", "describe the activity"),
        ),
    },
    "enroll_in_sequence": {
        "label": "Add to a sequence",
        "hint": "Start the lead on a sequence of WhatsApp, email, call and task steps.",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Leads",
        "needs": "lead",
        "permissions": ("leads:write",),
        "required": (("sequenceId", "choose the sequence to add the lead to"),),
    },
    "add_tag": {
        "label": "Tag the lead",
        "hint": "Add a tag, creating it if it is new.",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Leads",
        "needs": "lead",
        "permissions": ("leads:write",),
        "required": (("tagName", "enter the tag name"),),
    },
    "create_deal": {
        "label": "Create a deal from the lead",
        "hint": "Convert the lead into a deal in the pipeline.",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Leads",
        "needs": "lead",
        "permissions": ("leads:write",),
    },
    "update_deal": {
        "label": "Update the deal",
        "hint": "Move its stage, set its close date, value, owner or next step.",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Deals",
        "needs": "deal",
        "permissions": ("leads:write",),
    },
    "send_chat_message": {
        "label": "Send a chat message",
        "hint": "Message the customer on WhatsApp or email.",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Customer chats",
        "needs": "chat",
        "permissions": ("leads:write",),
        "outbound": True,
    },
    "assign_chat": {
        "label": "Give the chat to someone",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Customer chats",
        "needs": "chat",
        "permissions": ("leads:write",),
        "required": (("assignTo", "choose who gets the chat"),),
    },
    "add_chat_note": {
        "label": "Add a note to the chat",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Customer chats",
        "needs": "chat",
        "permissions": ("leads:write",),
        "required": (("note", "write the note"),),
    },
    "tag_chat": {
        "label": "Tag the chat",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Customer chats",
        "needs": "chat",
        "permissions": ("leads:write",),
        "required": (("tagName", "enter the tag name"),),
    },
    "close_chat": {
        "label": "Close the chat",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Customer chats",
        "needs": "chat",
        "permissions": ("leads:write",),
        "required": (("reason", "choose why the chat is closed"),),
    },
    "summarize_chat": {
        "label": "Save an AI summary note",
        "modules": CRM,
        "module": "crm_sales",
        "group": "Customer chats",
        "needs": "chat",
        "permissions": ("leads:write",),
    },
    # AI steps (business/workflow_ai.py): any workspace, on any record the trigger gives. Each
    # needs the company's AI key; without one it is skipped and the run says so.
    "ai_classify": {
        "label": "Ask AI to classify",
        "hint": "The AI picks one of your labels (Hot, Warm, Cold…); check it with If / else.",
        "modules": ANY,
        "module": "business",
        "group": "AI",
        "ai": True,
    },
    "ai_extract": {
        "label": "Ask AI to extract",
        "hint": "Pull quantity, city, budget or product out of the record's text.",
        "modules": ANY,
        "module": "business",
        "group": "AI",
        "ai": True,
    },
    "ai_draft": {
        "label": "Ask AI to draft",
        "hint": "A WhatsApp, email or note, kept for a person to review. Never sent by itself.",
        "modules": ANY,
        "module": "business",
        "group": "AI",
        "ai": True,
    },
    "ai_decide": {
        "label": "AI decides the next step",
        "hint": "The AI chooses one of the actions you allow; others wait for approval.",
        "modules": ANY,
        "module": "business",
        "group": "AI",
        "ai": True,
    },
}
# A step saved without a module is under its action's own: the module is implied by the action.
SUPPORTED: dict[str, frozenset[str]] = {
    key: frozenset({*spec["modules"], ""}) for key, spec in STEPS.items()
}
# Why a step Janus does not carry out is refused, when there is more to say than "not yet".
UNSUPPORTED_REASONS = {
    ("create_task", "crm_sales"): (
        "Use “Add a follow-up” for CRM tasks: a project task belongs to Projects & Delivery."
    ),
}
PERMISSION_WORDS = {
    "projects:manage": "manage projects",
    "leads:write": "update leads",
    "leads:assign": "assign leads",
}
# Who a Notify a person or Send an email step is for, besides a chosen member.
RECIPIENTS = {
    "owner": "the record's owner",
    "runner": "the person the workflow runs as",
    "customer": "the customer",
}
# What an Update the deal step may change; at least one.
DEAL_CHANGES = ("stage", "closeInDays", "closeDate", "amount", "ownerId", "nextStep")

# Lead stages a workflow may set (a lead becomes converted only when its deal is created).
LEAD_STAGES = {"new": "New", "contacted": "Contacted", "qualified": "Qualified", "lost": "Lost"}
LOST_CATEGORIES = (
    "price",
    "competitor",
    "no_budget",
    "no_response",
    "timing",
    "not_a_fit",
    "other",
)
# Where a lead came from, as a message says it: "came in from WhatsApp", "from a team member".
SOURCE_WORDS = {
    "website": "your website",
    "whatsapp": "WhatsApp",
    "phone_call": "a phone call",
    "webhook": "a connected app",
    "api": "a connected app",
    "csv_import": "an import",
    "meta_lead_ads": "Meta ads",
    "messenger": "Messenger",
    "instagram_dm": "Instagram",
    "indiamart": "IndiaMART",
    "manual": "a team member",
    "referral": "a referral",
}
SOURCE_LABELS = {
    "website": "Website",
    "whatsapp": "WhatsApp",
    "phone_call": "Phone call",
    "indiamart": "IndiaMART",
    "meta_lead_ads": "Meta lead ads",
    "messenger": "Messenger",
    "instagram_dm": "Instagram Direct",
    "referral": "Referral",
    "manual": "Added by a team member",
    "csv_import": "Import",
    "webhook": "Connected app",
    "api": "API",
}
QUOTE_STATUS = {
    "draft": "Draft",
    "sent": "Sent",
    "accepted": "Accepted",
    "rejected": "Declined",
    "expired": "Expired",
}

# The fields of each record: for {{record.field}} in a step's text and for If/else rules.
# (key, label, type); type is text, number, money, date, choice or user. Choices come from the
# catalog (lead sources and stages, the pipeline's deal stages, the CRM workspaces).
FIELDS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "lead": (
        ("name", "Name", "text"),
        ("company", "Company", "text"),
        ("phone", "Phone", "text"),
        ("email", "Email", "text"),
        ("requirement", "What they want", "text"),
        ("source", "Source", "choice"),
        ("stage", "Stage", "choice"),
        ("owner", "Owner", "user"),
        ("workspace", "CRM workspace", "choice"),
        ("campaign", "Campaign", "text"),
        ("created", "Came in on", "date"),
        ("next_follow_up", "Next follow-up", "date"),
        # The stored lead score 0-100 and its grade (CRM Management → Lead scoring).
        ("score", "Lead score", "number"),
        ("grade", "Lead grade", "choice"),
    ),
    "deal": (
        ("name", "Name", "text"),
        ("amount", "Amount", "money"),
        ("stage", "Stage", "choice"),
        ("owner", "Owner", "user"),
        ("expected_close", "Expected close", "date"),
        ("forecast", "Forecast category", "choice"),
        ("workspace", "CRM workspace", "choice"),
    ),
    "quote": (
        ("number", "Number", "text"),
        ("status", "Status", "choice"),
        ("total", "Total", "money"),
        ("valid_until", "Valid until", "date"),
        ("version", "Version", "number"),
    ),
    "chat": (
        ("first_name", "First name", "text"),
        ("name", "Name", "text"),
        ("message", "Their message", "text"),
        ("company", "Company", "text"),
        ("phone", "Phone", "text"),
        ("email", "Email", "text"),
        ("subject", "Email subject", "text"),
        ("number", "Number or inbox", "text"),
        ("channel", "Channel", "choice"),
        ("assignee", "Who has the chat", "text"),
        ("reason", "Why it closed", "text"),
    ),
    "ticket": (
        ("number", "Ticket number", "text"),
        ("subject", "Subject", "text"),
        ("priority", "Priority", "choice"),
        ("status", "Status", "text"),
    ),
    "spend": (
        ("number", "Request number", "text"),
        ("amount", "Amount", "money"),
        ("purpose", "Purpose", "text"),
        ("requested_by", "Raised by", "text"),
        ("budget_line", "Budget line", "text"),
    ),
    "credit_note": (
        ("kind", "Credit note or write-off", "text"),
        ("number", "Number", "text"),
        ("amount", "Amount", "money"),
        ("reason", "Reason", "text"),
        ("invoice", "Invoice", "text"),
        ("customer", "Customer", "text"),
    ),
    # A scheduled run's figures, counted over what the person it runs as can see.
    "summary": (
        ("new_leads_yesterday", "New leads yesterday", "number"),
        ("open_leads", "Open leads", "number"),
        ("follow_ups_due", "Leads with a follow-up due", "number"),
        ("overdue_tasks", "Overdue follow-ups", "number"),
        ("open_deals", "Open deals", "number"),
        ("pipeline_value", "Open pipeline value", "money"),
        ("closing_this_week", "Deals closing this week", "number"),
        ("closing_this_week_value", "Value closing this week", "money"),
        ("won_this_month", "Deals won this month", "number"),
        ("won_this_month_value", "Value won this month", "money"),
        ("date", "Date", "text"),
    ),
}
FIELD_TYPES = {(record, key): kind for record, rows in FIELDS.items() for key, _, kind in rows}
FIELD_LABELS = {(record, key): label for record, rows in FIELDS.items() for key, label, _ in rows}
# Date fields a Wait step can wait until.
WAIT_UNTIL = ("deal.expected_close", "quote.valid_until", "lead.next_follow_up")
OPERATORS: dict[str, str] = {
    "eq": "is",
    "neq": "is not",
    "contains": "contains",
    "not_contains": "does not contain",
    "gt": "is more than",
    "gte": "is at least",
    "lt": "is less than",
    "lte": "is at most",
    "before": "is before",
    "after": "is after",
    "is_empty": "is empty",
    "not_empty": "is not empty",
}
OPERATORS_FOR = {
    "text": ("eq", "neq", "contains", "not_contains", "is_empty", "not_empty"),
    "choice": ("eq", "neq", "is_empty", "not_empty"),
    "user": ("eq", "neq", "is_empty", "not_empty"),
    "number": ("eq", "neq", "gt", "gte", "lt", "lte", "is_empty", "not_empty"),
    "money": ("eq", "neq", "gt", "gte", "lt", "lte", "is_empty", "not_empty"),
    "date": ("eq", "before", "after", "is_empty", "not_empty"),
}
NO_VALUE = frozenset({"is_empty", "not_empty"})

# The fields of the record a run is about, by record: {"lead": {"name": ...}}.
Values = dict[str, dict[str, Any]]
Path = tuple[int | str, ...]
TOKEN = re.compile(r"\{\{\s*([a-z_]+)\.([a-z_]+)\s*\}\}")


class StepError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class RetryLater(StepError):
    """A step that may work if tried again later (another app was down or busy): the run sleeps
    and tries the step again, at most `RETRY_AFTER` more times, then fails."""


class Skipped(StepError):
    """A step that cannot run and is passed over, saying why (no AI key). With `stop`, the whole
    run ends as skipped (an agent over its daily budget)."""

    def __init__(self, code: str, message: str, *, stop: bool = False) -> None:
        super().__init__(code, message)
        self.stop = stop


# How long a run sleeps before trying a step again, after its first and second failures.
RETRY_AFTER = (timedelta(minutes=1), timedelta(minutes=5))


def step_action(step: object) -> tuple[str, str]:
    """A saved step's action and module: the editor saves `action`, templates save `type`."""
    raw = step if isinstance(step, dict) else {}
    action = raw.get("action") or raw.get("type") or ""
    action = "approval" if action in APPROVAL_ACTIONS else str(action)
    return action, str(raw.get("module") or "")


def is_supported(action: str, module: str) -> bool:
    return module in SUPPORTED.get(action, frozenset())


def _config(step: dict[str, Any]) -> dict[str, Any]:
    raw = step.get("config")
    return raw if isinstance(raw, dict) else {}


def _branch(step: dict[str, Any], name: str) -> list[Any]:
    raw = step.get(name)
    return list(raw) if isinstance(raw, list) else []


def path_key(path: Path) -> str:
    return ".".join(str(part) for part in path)


def path_label(path: Path) -> str:
    """Step 3, or Step 3 › Yes › 1 for a step inside a branch."""
    words = [f"Step {int(path[0]) + 1}"]
    for part in path[1:]:
        words.append(("Yes" if part == "yes" else "No") if isinstance(part, str) else str(part + 1))
    return " › ".join(words)


def walk(
    actions: list[Any], prefix: Path = (), skip_disabled: bool = True
) -> Iterator[tuple[Path, dict[str, Any]]]:
    """Every step, depth first, with its path; a disabled If/else hides its branches too."""
    for index, raw in enumerate(actions):
        step = raw if isinstance(raw, dict) else {}
        path = (*prefix, index)
        if skip_disabled and step.get("disabled") is True:
            continue
        yield path, step
        if step_action(step)[0] == "condition":
            for name in ("yes", "no"):
                yield from walk(_branch(step, name), (*path, name), skip_disabled)


def refusals(actions: list[Any]) -> list[dict[str, Any]]:
    """Every enabled step Janus would not carry out, with the reason shown to the person."""
    refused = []
    for path, step in walk(actions):
        action, module = step_action(step)
        if not is_supported(action, module):
            refused.append(
                {
                    "index": int(path[0]),
                    "path": path_key(path),
                    "label": path_label(path),
                    "id": str(step.get("id", path_key(path))),
                    "action": action,
                    "module": module,
                    "reason": UNSUPPORTED_REASONS.get(
                        (action, module),
                        f"Janus does not carry out “{action.replace('_', ' ') or 'unnamed'}” "
                        "steps. Remove or disable this step to run the workflow.",
                    ),
                }
            )
    return refused


def gives(trigger: dict[str, Any] | None) -> set[str]:
    return set(TRIGGERS.get(str((trigger or {}).get("type") or ""), {}).get("gives", ()))


def _wait_delta(config: dict[str, Any]) -> timedelta | None:
    """A fixed wait's length, or None when it waits until a date or is not set up."""
    if config.get("mode") == "until":
        return None
    amount = config.get("amount")
    unit = config.get("unit")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 1:
        return None
    return {"minutes": timedelta(minutes=amount), "hours": timedelta(hours=amount)}.get(
        str(unit), timedelta(days=amount) if unit == "days" else None
    )


def _rule_problem(
    rule: object, given: set[str], variables: dict[str, str] | None = None
) -> str | None:
    if not isinstance(rule, dict):
        return "a rule is not set up"
    field_name = str(rule.get("field") or "")
    record_name, _, key = field_name.partition(".")
    if record_name == "ai":
        # A run variable an AI step before this one sets.
        kind = (variables or {}).get(key)
        if kind is None:
            return f"it checks the AI result “{key}”, but no AI step before it sets one"
        kind = "text" if kind == "choice" else kind
        op = str(rule.get("op") or "")
        if op not in OPERATORS_FOR[kind]:
            return f"choose how to compare the AI result “{key}”"
        if op not in NO_VALUE and not str(rule.get("value") or "").strip():
            return f"enter the value to compare the AI result “{key}” with"
        return None
    kind = FIELD_TYPES.get((record_name, key))
    if kind is None:
        return "choose the field to check"
    if record_name not in given:
        return (
            f"it checks the {RECORD_WORDS[record_name]}, but this workflow does not start from one"
        )
    op = str(rule.get("op") or "")
    if op not in OPERATORS_FOR[kind]:
        return f"choose how to compare {FIELD_LABELS[(record_name, key)].lower()}"
    if op not in NO_VALUE and not str(rule.get("value") or "").strip():
        return f"enter the value to compare {FIELD_LABELS[(record_name, key)].lower()} with"
    if op not in NO_VALUE and kind in ("number", "money"):
        try:
            Decimal(str(rule.get("value")))
        except InvalidOperation:
            return f"{FIELD_LABELS[(record_name, key)]} must be compared with a number"
    return None


CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _whole(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def trigger_problems(trigger: dict[str, Any] | None) -> list[str]:
    """What a time trigger still needs: how many quiet days, or when the schedule runs."""
    trigger = trigger or {}
    kind = str(trigger.get("type") or "")
    found: list[str] = []
    if kind in QUIET_TRIGGERS:
        days = _whole(trigger.get("days"))
        if days is None or not 1 <= days <= MAX_QUIET_DAYS:
            found.append(f"Set how many days without activity, from 1 to {MAX_QUIET_DAYS}.")
    if kind in SCHEDULE_TRIGGERS:
        frequency = str(trigger.get("frequency") or "")
        if frequency not in SCHEDULE_FREQUENCIES:
            found.append("Choose how often it runs: every day, every week or every month.")
        if not CLOCK.match(str(trigger.get("at") or "")):
            found.append("Choose the time it runs, like 09:30.")
        weekday = _whole(trigger.get("weekday"))
        if frequency == "weekly" and (weekday is None or not 0 <= weekday <= 6):
            found.append("Choose the day of the week it runs.")
        day = _whole(trigger.get("monthDay"))
        if frequency == "monthly" and (day is None or not 1 <= day <= 31):
            found.append("Choose the date of the month it runs, from 1 to 31.")
        record_kind = TRIGGERS[kind]["record"]
        if record_kind and str(trigger.get("match") or "") not in SCHEDULE_MATCHES[record_kind]:
            found.append(f"Choose which {record_kind}s it runs for.")
    return found


def problems(trigger: dict[str, Any] | None, actions: list[Any]) -> list[str]:
    """Why a workflow would not run as it stands, in words for the person: a step Janus does not
    carry out, a step not filled in, a step its trigger cannot give a record to, or a field its
    trigger does not give. Empty when ready."""
    found = [f"{item['label']}: {item['reason']}" for item in refusals(actions)]
    steps = list(walk(actions))
    if not steps:
        return ["Add a step: this workflow does nothing yet."]
    if len(steps) > MAX_STEPS:
        found.append(f"A workflow can have at most {MAX_STEPS} steps.")
    trigger_type = str((trigger or {}).get("type") or "")
    if trigger_type not in TRIGGERS:
        found.append("Choose how this workflow starts.")
    found += trigger_problems(trigger)
    given = gives(trigger)
    waited = timedelta(0)
    # Run variables set by AI steps so far, in the order the steps run: {"temperature": "choice"}.
    variables: dict[str, str] = {}
    for path, step in steps:
        action, module = step_action(step)
        if not is_supported(action, module):
            continue
        where = path_label(path)
        config = _config(step)
        spec = STEPS[action]
        if spec.get("ai"):
            from janus_api.business import workflow_ai

            found += workflow_ai.step_problems(action, config, given, where)
        if sum(1 for part in path if isinstance(part, str)) >= MAX_DEPTH and action == "condition":
            found.append(f"{where}: an If/else can be inside at most {MAX_DEPTH - 1} others.")
        for name, ask in spec.get("required", ()):
            if not str(config.get(name) or "").strip():
                found.append(f"{where}: {ask}.")
        needs = spec.get("needs")
        if needs and needs not in given:
            label = str(TRIGGERS.get(trigger_type, {}).get("label") or "")
            starts = (
                "is run by hand" if trigger_type in ("manual", "") else "starts " + label.lower()
            )
            also = " (or from a deal, quote or chat that has one)" if needs == "lead" else ""
            found.append(
                f"{where} needs a workflow that starts from a {needs}{also}, and this one {starts}."
            )
        if action == "send_chat_message" and not (
            str(config.get("message") or "").strip() or str(config.get("templateName") or "")
        ):
            found.append(f"{where}: write the message or choose a template.")
        if (
            action == "update_lead_stage"
            and config.get("stage")
            and config["stage"] not in LEAD_STAGES
        ):
            found.append(
                f"{where}: a lead can be moved to New, Contacted, Qualified or Lost "
                "(it becomes converted when its deal is created)."
            )
        found += _new_step_problems(action, config, given, where)
        if action == "condition":
            rules = config.get("rules")
            if not isinstance(rules, list) or not rules:
                found.append(f"{where}: add what to check.")
            else:
                for rule in rules[:20]:
                    problem = _rule_problem(rule, given, variables)
                    if problem:
                        found.append(f"{where}: {problem}.")
                        break
        if action == "wait":
            if config.get("mode") == "until":
                target = str(config.get("field") or "")
                if target not in WAIT_UNTIL:
                    found.append(f"{where}: choose the date to wait until.")
                elif target.split(".")[0] not in given:
                    found.append(
                        f"{where} waits for a {RECORD_WORDS[target.split('.')[0]]} date, but this "
                        "workflow does not start from one."
                    )
            else:
                delta = _wait_delta(config)
                if delta is None:
                    found.append(f"{where}: set how long to wait.")
                else:
                    waited += delta
        names = [name for name, _ in spec.get("required", ())]
        if action == "send_chat_message":
            names += ["message", "subject"]
        if action == "create_deal":
            names += ["name"]
        if action in ("notify_person", "send_email"):
            names += ["title", "message", "subject", "body"]
        if action == "update_deal":
            names += ["nextStep"]
        if spec.get("ai"):
            names += ["input"]
        for name in names:
            for match in TOKEN.finditer(str(config.get(name) or "")):
                if match.group(1) == "ai":
                    if match.group(2) not in variables:
                        found.append(
                            f"{where} uses {match.group(0)}, but no AI step before it sets it."
                        )
                    continue
                if match.group(1) not in given and match.group(1) != "workflow":
                    found.append(
                        f"{where} uses {match.group(0)}, but this workflow does not start"
                        f" from a {RECORD_WORDS.get(match.group(1), match.group(1))}."
                    )
        if spec.get("ai"):
            from janus_api.business import workflow_ai

            for name, kind, _ in workflow_ai.declares(action, config):
                variables[name] = kind
    if waited > MAX_WAIT:
        found.append("The waits add up to more than 90 days. Shorten them.")
    return found


def _new_step_problems(
    action: str, config: dict[str, Any], given: set[str], where: str
) -> list[str]:
    """What a Notify, Email, Update the deal or Webhook step still needs."""
    found: list[str] = []
    to = str(config.get("to") or "")
    if action in ("notify_person", "send_email") and to:
        if to == "owner" and not given & {"lead", "deal"}:
            found.append(
                f"{where}: this workflow does not start from a lead or deal, so there is no "
                "owner to tell. Choose a person."
            )
        if to == "customer" and action == "send_email" and "lead" not in given:
            found.append(
                f"{where}: this workflow does not start from a lead or deal, so there is no "
                "customer to email. Choose a person."
            )
        if to == "customer" and action == "notify_person":
            found.append(f"{where}: a notification goes to a team member, not the customer.")
        if to not in RECIPIENTS and not to.isdigit():
            found.append(f"{where}: choose who it is for.")
    if action == "send_email" and to:
        template = str(config.get("templateId") or "")
        if not template and not (
            str(config.get("subject") or "").strip() and str(config.get("body") or "").strip()
        ):
            found.append(f"{where}: choose an email template, or write the subject and the email.")
    if action == "update_deal":
        if not any(str(config.get(key) or "").strip() for key in DEAL_CHANGES):
            found.append(f"{where}: choose at least one thing to change on the deal.")
        days = config.get("closeInDays")
        if days not in (None, "") and (_whole(days) is None or not 0 <= int(str(days)) <= 365):
            found.append(f"{where}: the close date must be 0 to 365 days ahead.")
        if config.get("stage") == "lost" and not config.get("lostCategory"):
            found.append(f"{where}: choose why the deal was lost.")
        amount = config.get("amount")
        if amount not in (None, ""):
            try:
                if Decimal(str(amount)) < 0:
                    raise InvalidOperation
            except InvalidOperation:
                found.append(f"{where}: the deal value must be an amount in rupees.")
    if action == "call_webhook" and str(config.get("url") or "").strip():
        from janus_api.business.webhooks import url_problem

        problem = url_problem(str(config["url"]))
        if problem:
            found.append(f"{where}: {problem}")
    return found


def _step_permissions(step: dict[str, Any]) -> set[str]:
    action = step_action(step)[0]
    needed = set(STEPS.get(action, {}).get("permissions", ()))
    config = _config(step)
    if STEPS.get(action, {}).get("ai"):
        from janus_api.business.workflow_ai import step_permissions

        needed |= step_permissions(action, config)
    if action == "update_deal" and str(config.get("ownerId") or "").strip():
        needed.add("leads:assign")
    if action == "send_email" and config.get("to") == "customer":
        needed.add("leads:write")
    return needed


def may_start(trigger_type: str, permissions: set[str] | list[str]) -> bool:
    """Whether a person may build a workflow on this trigger: runs act as them and show them its
    record, so they must be able to open the workspace it lives in (Finance for a spend request)."""
    module = str(TRIGGERS.get(trigger_type, {}).get("module") or "")
    return not module or may_open(module, permissions)


def closed_record(refs: dict[str, Any], permissions: set[str] | list[str]) -> str | None:
    """The record a run is about that this person may not open by hand, in words, if any."""
    for kind, key in RECORD_KEYS.items():
        module = RECORD_MODULES.get(kind, "")
        if isinstance(refs.get(key), int) and module and not may_open(module, permissions):
            return RECORD_WORDS[kind]
    return None


def missing_permissions(actions: list[Any], permissions: set[str]) -> list[str]:
    """What the person a workflow runs as cannot do that its steps need, in words."""
    needed = {permission for _, step in walk(actions) for permission in _step_permissions(step)}
    return sorted(PERMISSION_WORDS.get(item, item) for item in needed - permissions)


def has_outbound(actions: list[Any]) -> bool:
    """Whether a workflow can message customers (an email step only when it emails them)."""
    for _, step in walk(actions):
        action = step_action(step)[0]
        if action == "send_email":
            if _config(step).get("to") == "customer":
                return True
        elif STEPS.get(action, {}).get("outbound"):
            return True
    return False


def refused_result(actions: list[Any]) -> dict[str, Any]:
    refused = refusals(actions)
    return {
        "steps": [
            {
                "index": item["index"],
                "path": item["path"],
                "label": item["label"],
                "id": item["id"],
                "action": item["action"],
                "module": item["module"],
                "status": "refused",
                "error": {"code": "unsupported_step", "message": item["reason"]},
            }
            for item in refused
        ],
        "error": {
            "code": "unsupported_steps",
            "message": "Nothing was run: this workflow has steps Janus does not carry out.",
        },
    }


def _in_hours(moment: Any, start: str, end: str, every_day: bool = False) -> bool:
    """Whether an instant falls in working hours, India time: Monday to Saturday, or every
    day when the business opens on Sundays too."""
    local = moment.astimezone(IST)
    clock = local.strftime("%H:%M")
    return bool((every_day or local.weekday() < 6) and start <= clock < end)


def matches(trigger: dict[str, Any], facts: dict[str, Any]) -> bool:
    """The trigger's own filters, for events that carry facts (chats): a keyword in the
    message, one number or inbox, only outside working hours, one closing reason."""
    keyword = str(trigger.get("keyword") or "").strip().casefold()
    if keyword and not re.search(
        rf"(?<!\w){re.escape(keyword)}(?!\w)", str(facts.get("text") or "").casefold()
    ):
        return False
    number = str(trigger.get("numberId") or "")
    if number and number != str(facts.get("number_id") or ""):
        return False
    reason = str(trigger.get("reason") or "")
    if reason and reason != str(facts.get("reason") or ""):
        return False
    if trigger.get("hours") == "outside" and facts.get("at") is not None:
        start = str(trigger.get("from") or "09:30")
        end = str(trigger.get("to") or "18:30")
        if _in_hours(facts["at"], start, end, trigger.get("days") == "all"):
            return False
    return True


async def _record_facts(
    db: AsyncSession, tenant_id: int, record_ref: dict[str, int]
) -> dict[str, Any]:
    """What a lead or deal trigger's filters look at: source, workspace, owner, stage."""
    from janus_api.crm.models import Deal, Lead

    deal_id = record_ref.get("deal_id")
    if isinstance(deal_id, int):
        deal = (
            await db.execute(
                select(Deal.crm_id, Deal.owner_id, Deal.stage).where(
                    Deal.tenant_id == tenant_id, Deal.id == deal_id
                )
            )
        ).first()
        if deal is not None:
            return {"workspace": deal.crm_id, "owner": deal.owner_id, "stage": deal.stage}
    lead_id = record_ref.get("lead_id")
    if isinstance(lead_id, int):
        lead = (
            await db.execute(
                select(Lead.source, Lead.crm_id, Lead.owner_id, Lead.stage).where(
                    Lead.tenant_id == tenant_id, Lead.id == lead_id
                )
            )
        ).first()
        if lead is not None:
            return {
                "source": lead.source,
                "workspace": lead.crm_id,
                "owner": lead.owner_id,
                "stage": lead.stage,
            }
    return {}


def passes(trigger: dict[str, Any], facts: dict[str, Any]) -> bool:
    """A lead or deal trigger's filters: only some sources, one CRM workspace, an owner (or none),
    a stage a deal moved to."""
    sources = trigger.get("sources")
    if isinstance(sources, list) and sources and facts.get("source") not in sources:
        return False
    workspace = str(trigger.get("workspaceId") or "")
    if workspace and workspace != str(facts.get("workspace") or ""):
        return False
    owner = str(trigger.get("owner") or "")
    if owner == "unassigned" and facts.get("owner") is not None:
        return False
    if owner.isdigit() and owner != str(facts.get("owner") or ""):
        return False
    stage = str(trigger.get("stage") or "")
    if stage and stage != str(facts.get("stage") or ""):
        return False
    from_stage = str(trigger.get("fromStage") or "")
    return not (from_stage and from_stage != str(facts.get("from_stage") or ""))


def _needs_facts(trigger: dict[str, Any]) -> bool:
    return any(
        trigger.get(key) for key in ("sources", "workspaceId", "owner", "stage", "fromStage")
    )


# Runs started by a run (a workflow moves a deal, which starts another workflow) carry how deep
# they are; past this, a change a workflow makes starts nothing more, so two workflows that move
# each other's stages stop instead of running for ever.
MAX_CHAIN = 3


async def current_depth(db: AsyncSession) -> int:
    """How deep in a chain of workflow runs this transaction is (0: a person or a source)."""
    raw = await db.scalar(text("SELECT current_setting('janus.workflow_depth', true)"))
    return int(raw) if raw and str(raw).isdigit() else 0


async def start_run(
    db: AsyncSession,
    workflow: AutomationWorkflow,
    version: AutomationWorkflowVersion,
    event: dict[str, Any],
) -> AutomationExecution:
    """One run of a workflow's live version, queued for the worker (or waiting for approval)."""
    refused = bool(refusals(version.actions or []))
    status = "refused" if refused else "pending_approval" if version.requires_approval else "queued"
    run = AutomationExecution(
        tenant_id=workflow.tenant_id,
        workflow_id=workflow.id,
        version=version.version,
        status=status,
        event={**event, "requested_by": version.run_as_user_id},
        result=refused_result(version.actions or []) if refused else {},
        completed_at=now() if refused else None,
    )
    db.add(run)
    if status == "pending_approval":
        await db.flush()
        await ask_approvers(db, run, workflow)
    return run


# Runs that have not finished: queued, approved, waiting for time or for an approval.
OPEN_RUNS = ("queued", "approved", "waiting", "pending_approval")


async def end_runs_about(
    db: AsyncSession, tenant_id: int, ref: str, record_ids: list[int], why: str
) -> int:
    """Runs not yet finished about records being deleted (`ref` "lead_id", "deal_id" …) end now
    as cancelled, saying why, so none wakes later about a record that is gone. A run the worker
    is carrying out right now is left to fail on its own. Returns how many ended."""
    if not record_ids:
        return 0
    runs = (
        await db.scalars(
            select(AutomationExecution)
            .where(
                AutomationExecution.tenant_id == tenant_id,
                AutomationExecution.status.in_(OPEN_RUNS),
                AutomationExecution.event[ref].astext.in_([str(i) for i in record_ids]),
            )
            .with_for_update(skip_locked=True)
        )
    ).all()
    for run in runs:
        result = dict(run.result or {})
        steps = list(result.get("steps", []))
        if steps and steps[-1].get("status") == "waiting":
            steps[-1] = {**steps[-1], "status": "cancelled", "detail": why}
        result.update(steps=steps, error={"code": "record_deleted", "message": why})
        run.result, run.status, run.completed_at, run.wake_at = result, "cancelled", now(), None
    return len(runs)


async def enqueue_event(
    db: AsyncSession,
    tenant_id: int,
    event: str,
    record_ref: dict[str, int],
    facts: dict[str, Any] | None = None,
    *,
    change: dict[str, str] | None = None,
    depth: int | None = None,
) -> None:
    """Start a run of the live version of every switched-on workflow this event triggers. Runs
    wait for the worker. Facts (a chat's message, number, time) let a trigger filter which events
    start it; lead and deal triggers filter on the record itself, and a stage change on the
    stages it moved from and to (`change`)."""
    # The same event, for the company's outbound webhooks (developers/outbound.py).
    from janus_api.developers.outbound import emit_trigger

    await emit_trigger(db, tenant_id, event, record_ref, change)
    if depth is None:
        depth = await current_depth(db)
    if depth >= MAX_CHAIN:
        log.info(json.dumps({"event": "workflow_chain_stopped", "trigger": event}))
        return
    rows = (
        await db.execute(
            select(AutomationWorkflow, AutomationWorkflowVersion)
            .join(
                AutomationWorkflowVersion,
                (AutomationWorkflowVersion.workflow_id == AutomationWorkflow.id)
                & (AutomationWorkflowVersion.version == AutomationWorkflow.live_version),
            )
            .outerjoin(BusinessWorkspace, BusinessWorkspace.id == AutomationWorkflow.workspace_id)
            .where(
                AutomationWorkflow.tenant_id == tenant_id,
                AutomationWorkflow.status == "active",
                AutomationWorkflowVersion.trigger["type"].astext == event,
                # A workspace the Owner switched off keeps its workflows but runs none of them.
                or_(
                    AutomationWorkflow.workspace_id.is_(None),
                    BusinessWorkspace.status == "active",
                ),
            )
            .order_by(AutomationWorkflow.id)
        )
    ).all()
    if facts is not None:
        rows = [row for row in rows if matches(dict(row[1].trigger or {}), facts)]
    record_facts: dict[str, Any] | None = None
    started = False
    moved = (
        {"from_stage": change.get("from", ""), "to_stage": change.get("to", "")} if change else {}
    )
    for workflow, version in rows:
        trigger = dict(version.trigger or {})
        if _needs_facts(trigger):
            if record_facts is None:
                record_facts = await _record_facts(db, tenant_id, record_ref)
                if change:
                    # The stages it moved between, not where it is by the time this is read.
                    record_facts = {**record_facts, **moved, "stage": moved["to_stage"]}
            if not passes(trigger, record_facts):
                continue
        await start_run(
            db,
            workflow,
            version,
            {"trigger": event, **record_ref, **moved, **({"depth": depth} if depth else {})},
        )
        started = True
    if started:
        await db.flush()


# ---------------------------------------------------------------------------------------------
# The record a run is about.
# ---------------------------------------------------------------------------------------------


def rupees(amount: Decimal | int | None) -> str:
    """₹2,50,000 or ₹2,50,000.50: the whole amount, Indian grouping, paise when there are any."""
    value = Decimal(amount or 0).quantize(Decimal("0.01"))
    sign = "−" if value < 0 else ""
    whole, paise = divmod(abs(value), 1)
    digits = str(int(whole))
    head, tail = digits[:-3], digits[-3:]
    groups = [head[max(0, end - 2) : end] for end in range(len(head), 0, -2)][::-1]
    text_value = ",".join([*groups, tail]) if head else tail
    cents = f".{int(paise * 100):02d}" if paise else ""
    return f"₹{sign}{text_value}{cents}"


def _day(value: date | datetime | None) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        value = value.astimezone(IST).date()
    return value.strftime("%-d %b %Y")


@dataclass
class Record:
    """The record a run is about: `values` for a step's text, `raw` for If/else and waits, and
    `refs` the ids of every record it reaches (a quote's deal and lead, a deal's lead)."""

    values: Values = field(default_factory=dict)
    raw: Values = field(default_factory=dict)
    refs: dict[str, int] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    # The type of each run variable an AI step set ("ai.temperature": "choice"), for If/else.
    kinds: dict[str, str] = field(default_factory=dict)
    # Fields hidden from the person the run acts as (crm/field_security): no step reads them.
    hidden: frozenset[str] = frozenset()
    # The CRM records' own values where `values` is scrubbed for that person: what a step saves
    # inside Janus is filled from these (`_saved_text`), and each reader then sees it through
    # their own field access. Text that leaves Janus keeps to `values`.
    kept: Values = field(default_factory=dict)

    def inside(self) -> Values:
        """`values` with each scrubbed CRM record's own values, for text saved inside Janus."""
        return {**self.values, **self.kept}


# A same-day follow-up made this close to the end of the working day is due the next one.
SAME_DAY_AT_LEAST = timedelta(hours=1)


async def _working_due(db: AsyncSession, tenant_id: int, base: datetime, days: int) -> datetime:
    """`days` working days after `base`, inside the company's working hours: a task a workflow
    adds at 11 pm is due the next working morning, not in the middle of the night. "The same
    day" (0 days) is the end of that working day, so it is not overdue the moment it is made;
    with less than an hour of the day left, the end of the next working day."""
    from janus_api.crm import sequences_time as timing
    from janus_api.org.models import Tenant

    tenant = await db.get(Tenant, tenant_id)
    settings = timing.defaults(
        tenant.timezone if tenant else None, (tenant.business_hours if tenant else None) or {}
    )
    due = timing.after_delay(base, days * 1440, settings)
    if days:
        return due
    tz = timing.zone(settings)
    closes = timing._clock(str(settings.get("windowEnd") or timing.DEFAULT_END))
    end = datetime.combine(due.astimezone(tz).date(), closes, tz)
    if end - due < SAME_DAY_AT_LEAST:
        tomorrow = timing.next_window(end + timedelta(minutes=1), settings)
        end = datetime.combine(tomorrow.astimezone(tz).date(), closes, tz)
    return end


async def _user_name(db: AsyncSession, user_id: int | None) -> str:
    from janus_api.auth.models import User

    if user_id is None:
        return ""
    name = await db.scalar(select(User.name).where(User.id == user_id))
    return str(name or f"user {user_id}")


async def _workspace_name(db: AsyncSession, tenant_id: int, crm_id: int | None) -> str:
    from janus_api.crm.models import CrmWorkspace

    if crm_id is None:
        return ""
    name = await db.scalar(
        select(CrmWorkspace.name).where(
            CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.id == crm_id
        )
    )
    return str(name or "")


async def _lead_score(db: AsyncSession, tenant_id: int, lead_id: int) -> dict[str, Any]:
    """{{lead.score}} and {{lead.grade}}: the stored score ("" when not scored yet)."""
    from janus_api.crm.models import LeadScore

    row = (
        await db.execute(
            select(LeadScore.score, LeadScore.grade).where(
                LeadScore.tenant_id == tenant_id, LeadScore.lead_id == lead_id
            )
        )
    ).first()
    if row is None:
        return {"score": "", "grade": ""}
    return {"score": int(row.score), "grade": (row.grade or "").capitalize()}


async def load_record(db: AsyncSession, tenant_id: int, event: dict[str, Any]) -> Record:
    """Everything a run's steps may use about its record: {{lead.name}}, {{deal.amount}} …"""
    from janus_api.crm.models import Contact, CrmQuote, Deal, Lead
    from janus_api.support.models import SupportTicket

    out = Record()
    refs = {
        key: value for key, value in event.items() if key.endswith("_id") and isinstance(value, int)
    }
    refs.pop("requested_by", None)
    quote_id = refs.get("quote_id")
    if quote_id is not None:
        quote = await db.scalar(
            select(CrmQuote).where(CrmQuote.tenant_id == tenant_id, CrmQuote.id == quote_id)
        )
        if quote is None:
            raise StepError("record_missing", "The quote this run is about no longer exists.")
        refs.setdefault("deal_id", quote.deal_id)
        out.values["quote"] = {
            "id": quote.id,
            "number": quote.number,
            "status": QUOTE_STATUS.get(quote.status, quote.status),
            "total": rupees(quote.total),
            "valid_until": _day(quote.valid_until),
            "version": quote.version,
        }
        out.raw["quote"] = {
            **out.values["quote"],
            "status": quote.status,
            "total": quote.total,
            "valid_until": quote.valid_until.isoformat() if quote.valid_until else "",
        }
        out.labels["quote"] = f"Quote {quote.number}"
    deal_id = refs.get("deal_id")
    if deal_id is not None:
        deal = await db.scalar(select(Deal).where(Deal.tenant_id == tenant_id, Deal.id == deal_id))
        if deal is None:
            raise StepError("record_missing", "The deal this run is about no longer exists.")
        refs.setdefault("lead_id", deal.lead_id)
        owner = await _user_name(db, deal.owner_id)
        out.values["deal"] = {
            "id": deal.id,
            "name": deal.name,
            "amount": rupees(deal.amount),
            "stage": deal.stage.replace("_", " ").capitalize(),
            "owner": owner or "nobody",
            "expected_close": _day(deal.expected_close_at),
            "forecast": deal.forecast_category.replace("_", " "),
            "workspace": await _workspace_name(db, tenant_id, deal.crm_id),
        }
        out.raw["deal"] = {
            **out.values["deal"],
            "amount": deal.amount,
            "stage": deal.stage,
            "owner": str(deal.owner_id or ""),
            "expected_close": deal.expected_close_at.isoformat() if deal.expected_close_at else "",
            "forecast": deal.forecast_category,
            "workspace": str(deal.crm_id or ""),
        }
        out.labels["deal"] = f"Deal: {deal.name}"
    lead_id = refs.get("lead_id")
    if lead_id is not None:
        row = (
            await db.execute(
                select(Lead, Contact)
                .join(Contact, Contact.id == Lead.contact_id)
                .where(Lead.tenant_id == tenant_id, Lead.id == lead_id)
            )
        ).first()
        if row is None:
            raise StepError("record_missing", "The lead this run is about no longer exists.")
        lead, contact = row
        owner = await _user_name(db, lead.owner_id)
        out.values["lead"] = {
            "id": lead.id,
            "name": contact.name or "New lead",
            "company": contact.company,
            "phone": contact.phone_e164 or "",
            "email": contact.email or "",
            "requirement": lead.requirement,
            "source": SOURCE_WORDS.get(lead.source, lead.source.replace("_", " ")),
            "stage": lead.stage.capitalize(),
            "owner": owner or "nobody",
            "workspace": await _workspace_name(db, tenant_id, lead.crm_id),
            "campaign": lead.campaign or "",
            "created": _day(lead.created_at),
            "next_follow_up": _day(lead.next_follow_up_on),
            **(await _lead_score(db, tenant_id, lead.id)),
        }
        out.raw["lead"] = {
            **out.values["lead"],
            "source": lead.source,
            "stage": lead.stage,
            "owner": str(lead.owner_id or ""),
            "workspace": str(lead.crm_id or ""),
            "created": lead.created_at.astimezone(IST).date().isoformat()
            if lead.created_at
            else "",
            "next_follow_up": lead.next_follow_up_on.isoformat() if lead.next_follow_up_on else "",
            "grade": (out.values["lead"]["grade"] or "").lower(),
        }
        out.labels["lead"] = f"Lead: {contact.name or 'New lead'}"
    ticket_id = refs.get("ticket_id")
    if ticket_id is not None:
        ticket = await db.scalar(
            select(SupportTicket).where(
                SupportTicket.tenant_id == tenant_id, SupportTicket.id == ticket_id
            )
        )
        if ticket is None:
            raise StepError("record_missing", "The ticket this run is about no longer exists.")
        out.values["ticket"] = {
            "id": ticket.id,
            "number": ticket.number,
            "subject": ticket.subject,
            "priority": ticket.priority,
            "status": ticket.status,
        }
        out.raw["ticket"] = dict(out.values["ticket"])
        out.labels["ticket"] = f"Ticket {ticket.number}"
    request_id = refs.get("fund_request_id")
    if request_id is not None:
        from janus_api.finance.models import FinanceFundRequest

        spend = await db.scalar(
            select(FinanceFundRequest).where(
                FinanceFundRequest.tenant_id == tenant_id, FinanceFundRequest.id == request_id
            )
        )
        if spend is None:
            raise StepError("record_missing", "The spend request this run is about is gone.")
        amount = Decimal(spend.amount_paise) / 100
        out.values["spend"] = {
            "id": spend.id,
            "number": spend.number,
            "purpose": spend.purpose,
            "amount": rupees(amount),
            "requested_by": spend.requested_by_name,
            "budget_line": spend.budget_line_key,
        }
        out.raw["spend"] = {**out.values["spend"], "amount": amount}
        out.labels["spend"] = f"Spend request {spend.number}"
    chat_id = refs.get("conversation_id")
    if chat_id is not None:
        from janus_api.whatsapp.automation import chat_values

        found_chat = await chat_values(db, tenant_id, chat_id)
        if found_chat is None:
            raise StepError("record_missing", "The chat this run is about no longer exists.")
        out.values["chat"] = found_chat
        out.raw["chat"] = dict(found_chat)
        out.labels["chat"] = f"Chat with {found_chat.get('name') or 'a customer'}"
    note_id = refs.get("credit_note_id")
    if note_id is not None:
        from janus_api.finance.models import FinanceCreditNote, FinanceInvoice

        found = (
            await db.execute(
                select(FinanceCreditNote, FinanceInvoice)
                .join(FinanceInvoice, FinanceInvoice.id == FinanceCreditNote.invoice_id)
                .where(FinanceCreditNote.tenant_id == tenant_id, FinanceCreditNote.id == note_id)
            )
        ).first()
        if found is None:
            raise StepError("record_missing", "The credit note this run is about is gone.")
        note, invoice = found
        amount = Decimal(note.amount_paise) / 100
        out.values["credit_note"] = {
            "id": note.id,
            "number": note.number,
            "kind": {"credit": "Credit note", "write-off": "Write-off"}.get(note.kind, note.kind),
            "amount": rupees(amount),
            "reason": note.reason,
            "invoice": invoice.number,
            "customer": invoice.customer_company or invoice.customer,
        }
        out.raw["credit_note"] = {**out.values["credit_note"], "amount": amount}
        out.labels["credit_note"] = f"Credit note {note.number}"
    out.refs = refs
    return out


async def add_summary(db: AsyncSession, tenant_id: int, who: "Runner", found: Record) -> None:
    """A scheduled run's figures, over what the person it runs as can see and without those
    that carry a field hidden from them (as `_keep_hidden_fields_out` does for records)."""
    from janus_api.business.workflow_steps import summary_values
    from janus_api.crm.field_security import redact_all

    shown, raw = await summary_values(db, tenant_id, who)
    found.values["summary"], found.raw["summary"] = redact_all(shown, found.hidden), raw
    found.labels["summary"] = "Scheduled summary"


def subject_of(record_obj: Record, trigger_type: str) -> str:
    """The run's record in words, for the run list: the trigger's own record first."""
    own = TRIGGERS.get(trigger_type, {}).get("record")
    if own and own in record_obj.labels:
        return record_obj.labels[own]
    return next(iter(record_obj.labels.values()), "Started by hand")


def _owner_hidden(values: Values) -> Values:
    """`values` as someone with Owner hidden reads them: each record's owner "(owner hidden)"."""
    from janus_api.crm.field_security import HIDDEN_WORDS

    return {
        group: {**fields, "owner": HIDDEN_WORDS["owner"]} if fields.get("owner") else fields
        for group, fields in values.items()
    }


@dataclass(frozen=True)
class SavedText:
    """A step's text: `saved` on the record it writes inside Janus, `shown` in the run's steps
    and test runs, as the person the run acts as sees it."""

    saved: str
    shown: str


def _saved_text(template: object, record_obj: Record, field_name: str, limit: int) -> SavedText:
    """Fill a text a step saves inside Janus. `values` is filled first, so a field hidden from
    the person the run acts as is still refused (`_refuse_hidden_text`)."""
    shown = _fill(template, record_obj.values, field_name)[:limit]
    if not record_obj.kept:
        return SavedText(shown, shown)
    return SavedText(_fill(template, record_obj.inside(), field_name)[:limit], shown)


def _fill(template: object, values: Values, field_name: str) -> str:
    if not isinstance(template, str) or not template.strip():
        raise StepError("missing_config", f"Set “{field_name}” in this step's configuration.")

    def replace(match: re.Match[str]) -> str:
        group, name = match.group(1), match.group(2)
        if group in values and name not in values[group] and (group, name) in FIELD_TYPES:
            _refuse_hidden_text(group, name)
        if group not in values or name not in values[group]:
            raise StepError(
                "unknown_field", f"“{match.group(0)}” is not available to this run's record."
            )
        return str(values[group][name])

    return TOKEN.sub(replace, template).strip()


# ---------------------------------------------------------------------------------------------
# If/else and Wait.
# ---------------------------------------------------------------------------------------------


def _compare(kind: str, op: str, actual: Any, wanted: Any) -> bool:
    empty = actual is None or str(actual).strip() == ""
    if op == "is_empty":
        return empty
    if op == "not_empty":
        return not empty
    if kind in ("number", "money"):
        if empty:
            return op == "neq"
        try:
            left, right = Decimal(str(actual)), Decimal(str(wanted))
        except InvalidOperation:
            return False
        return {
            "eq": left == right,
            "neq": left != right,
            "gt": left > right,
            "gte": left >= right,
            "lt": left < right,
            "lte": left <= right,
        }.get(op, False)
    left_text, right_text = (
        str(actual or "").strip().casefold(),
        str(wanted or "").strip().casefold(),
    )
    if kind == "date":
        if empty:
            return False
        return {
            "eq": left_text == right_text,
            "before": left_text < right_text,
            "after": left_text > right_text,
        }.get(op, False)
    return {
        "eq": left_text == right_text,
        "neq": left_text != right_text,
        "contains": right_text in left_text,
        "not_contains": right_text not in left_text,
    }.get(op, False)


def hidden_reads(action: str, config: dict[str, Any], hidden: frozenset[str]) -> list[str]:
    """The names of the fields in `hidden` an If/else or a Wait until step compares or waits on."""
    from janus_api.crm.field_security import LABELS, fields_of

    if action == "condition":
        targets = [
            str(r.get("field") or "") for r in config.get("rules") or [] if isinstance(r, dict)
        ]
    elif action == "wait" and config.get("mode") == "until":
        targets = [str(config.get("field") or "")]
    else:
        return []
    names: list[str] = []
    for target in targets:
        record_name, _, key = target.partition(".")
        for found in fields_of(key) if record_name in CRM_RECORDS else []:
            if found in hidden and LABELS[found] not in names:
                names.append(LABELS[found])
    return names


def _refuse_hidden_text(group: str, name: str) -> None:
    """A catalogue field missing from a run's values was taken out by `_keep_hidden_fields_out`:
    say so, as If/else does, rather than that it does not exist."""
    from janus_api.crm.field_security import LABELS, fields_of

    if group in CRM_RECORDS:
        _refuse_fields([LABELS[f] for f in fields_of(name)])


def _refuse_hidden(action: str, config: dict[str, Any], record_obj: Record) -> None:
    _refuse_fields(hidden_reads(action, config, record_obj.hidden))


def _refuse_fields(unseen: list[str]) -> None:
    if unseen:
        raise StepError(
            "field_hidden",
            f"{', '.join(unseen)} is hidden from the person this run acts as, so this step "
            "can't use it. Ask someone who can see it to publish the workflow, or change the step.",
        )


def evaluate(config: dict[str, Any], record_obj: Record) -> tuple[bool, str]:
    """Whether a record meets an If/else step's rules, and what was checked, in words."""
    _refuse_hidden("condition", config, record_obj)
    rules = [rule for rule in config.get("rules") or [] if isinstance(rule, dict)]
    want_all = config.get("match") != "any"
    results = []
    for rule in rules:
        record_name, _, key = str(rule.get("field") or "").partition(".")
        kind = FIELD_TYPES.get((record_name, key)) or record_obj.kinds.get(
            f"{record_name}.{key}", "text"
        )
        if kind == "choice" and record_name == "ai":
            kind = "text"
        actual = record_obj.raw.get(record_name, {}).get(key)
        shown = record_obj.values.get(record_name, {}).get(key)
        op = str(rule.get("op") or "eq")
        ok = _compare(kind, op, actual, rule.get("value"))
        label = FIELD_LABELS.get((record_name, key), key)
        words = f"{RECORD_WORDS.get(record_name, record_name).capitalize()} {label.lower()}"
        it_is = f" (it is {shown})" if shown not in (None, "") and op not in NO_VALUE else ""
        wanted = rule.get("valueLabel") or rule.get("value")
        if kind == "money" and op not in NO_VALUE:
            try:
                wanted = rupees(Decimal(str(rule.get("value"))))
            except InvalidOperation:
                pass
        compared = "" if op in NO_VALUE else f" {wanted}"
        results.append((ok, f"{words} {OPERATORS.get(op, op)}{compared}{'' if ok else it_is}"))
    matched = all(ok for ok, _ in results) if want_all else any(ok for ok, _ in results)
    shown_rules = [words for ok, words in results if ok == matched] or [w for _, w in results]
    return matched, ("Yes: " if matched else "No: ") + "; ".join(shown_rules[:3])


def wake_time(
    config: dict[str, Any], record_obj: Record, start: datetime
) -> tuple[datetime | None, str]:
    """When a Wait step ends, and the wait in words. None: no date to wait for, carry on now."""
    if config.get("mode") == "until":
        _refuse_hidden("wait", config, record_obj)
        target = str(config.get("field") or "")
        record_name, _, key = target.partition(".")
        raw = str(record_obj.raw.get(record_name, {}).get(key) or "")
        label = FIELD_LABELS.get((record_name, key), key).lower()
        if not raw:
            return (
                None,
                f"The {RECORD_WORDS.get(record_name, record_name)} has no {label}, "
                "so it carried on",
            )
        offset = config.get("offsetDays", 0)
        offset = offset if isinstance(offset, int) and not isinstance(offset, bool) else 0
        clock = str(config.get("at") or "10:00")
        try:
            hour, minute = (int(part) for part in clock.split(":", 1))
            moment = datetime.combine(
                date.fromisoformat(raw) + timedelta(days=offset), time(hour, minute), IST
            )
        except ValueError:
            return None, "The date could not be read, so it carried on"
        when = moment.astimezone(UTC)
        if when > start + MAX_WAIT:
            when = start + MAX_WAIT
        return when, f"until {moment.strftime('%-d %b %Y, %-I:%M %p')}"
    delta = _wait_delta(config)
    if delta is None:
        raise StepError("invalid_config", "Set how long to wait.")
    amount, unit = config["amount"], str(config["unit"])
    word = unit[:-1] if amount == 1 else unit
    return start + min(delta, MAX_WAIT), f"for {amount} {word}"


def _when(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%-d %b, %-I:%M %p")


# ---------------------------------------------------------------------------------------------
# Who a run acts as.
# ---------------------------------------------------------------------------------------------


class Runner:
    """The person a run acts as, with their current role's permissions."""

    def __init__(self, user_id: int, permissions: set[str], name: str = "") -> None:
        self.user_id, self.permissions, self.name = user_id, permissions, name


async def runner_for(
    db: AsyncSession, tenant_id: int, user_id: int, workspace_id: int | None
) -> Runner:
    from janus_api.business.service import ensure_workspace_access
    from janus_api.org.service import membership, permissions_of

    try:
        member, role = await membership(db, int(user_id), tenant_id)
        await ensure_workspace_access(db, tenant_id, int(user_id), workspace_id)
    except ApiError as error:
        raise StepError(
            "runner_not_allowed",
            "The person this run acts for is no longer an active member with access to it.",
        ) from error
    return Runner(int(user_id), set(permissions_of(member, role)), await _user_name(db, user_id))


async def in_reach(db: AsyncSession, tenant_id: int, who: Runner, refs: dict[str, Any]) -> bool:
    """Whether the person a workflow runs as may see the record it is about. A spend request,
    credit note or ticket needs its workspace; a manager's workflow acts on his team's leads,
    deals and quotes only, as he could by hand; owners and admins reach the whole company."""
    from janus_api.crm.crm_access import crm_scope
    from janus_api.crm.models import CrmQuote, Deal, Lead

    permissions = sorted(who.permissions)
    if closed_record(refs, permissions):
        return False
    if "leads:read_all" in permissions:
        return True
    keys = {k: refs.get(k) for k in ("lead_id", "deal_id", "quote_id")}
    if not any(isinstance(v, int) for v in keys.values()):
        return True
    scope = await crm_scope(db, tenant_id, who.user_id, permissions)
    if isinstance(keys["lead_id"], int) and not await db.scalar(
        select(Lead.id).where(*scope.leads(), Lead.id == keys["lead_id"])
    ):
        return False
    deal_id = keys["deal_id"]
    if isinstance(keys["quote_id"], int):
        deal_id = await db.scalar(
            select(CrmQuote.deal_id).where(
                CrmQuote.tenant_id == tenant_id, CrmQuote.id == keys["quote_id"]
            )
        )
        if deal_id is None:
            return False
    if isinstance(deal_id, int) and not await db.scalar(
        select(Deal.id).where(*scope.deals(), Deal.id == deal_id)
    ):
        return False
    return True


async def _runner(
    db: AsyncSession,
    run: AutomationExecution,
    workflow: AutomationWorkflow,
    version: AutomationWorkflowVersion | None,
) -> Runner:
    # Never the approver: approving lets the run carry on, it does not lend the approver's
    # identity or reach to the steps after it (and a retry keeps acting as the same person).
    user_id = (
        run.event.get("requested_by")
        or (version.run_as_user_id if version else None)
        or workflow.run_as_user_id
        or workflow.created_by
    )
    return await runner_for(db, run.tenant_id, int(user_id), workflow.workspace_id)


# ---------------------------------------------------------------------------------------------
# The steps.
# ---------------------------------------------------------------------------------------------


@dataclass
class StepCall:
    """What a step handler is given."""

    run: AutomationExecution
    key: str
    config: dict[str, Any]
    record: Record
    who: Runner
    test: bool = False
    # A test run calls the AI only when the person asks ("Try with AI").
    try_ai: bool = False
    # The AI calls, tokens and cost of this step, added to the run.
    usage: dict[str, Any] = field(default_factory=dict)


def _lead_id(call: StepCall) -> int:
    lead_id = call.record.refs.get("lead_id")
    if not isinstance(lead_id, int):
        raise StepError("missing_record", "This run is not about a lead.")
    return lead_id


async def _send_notification(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Post in a Team Chat channel the person has joined, as that person."""
    from janus_api.team.models import TeamMessage, TeamSpace
    from janus_api.team.service import ANNOUNCER, _member

    name = str(call.config.get("channel") or "").strip().lstrip("#").lower()
    if not name:
        raise StepError("missing_config", "Set “channel” to the Team Chat channel to post in.")
    body = _fill(call.config.get("message"), call.record.values, "message")
    if len(body) > 4000:
        raise StepError("message_too_long", "The message is longer than 4,000 characters.")
    space = await db.scalar(
        select(TeamSpace).where(
            TeamSpace.tenant_id == call.run.tenant_id,
            TeamSpace.kind == "channel",
            TeamSpace.name == name,
        )
    )
    joined = space and await _member(db, space.id, call.who.user_id)
    if space is None or (space.private and joined is None):
        raise StepError("channel_not_found", f"There is no Team Chat channel called #{name}.")
    if space.announcements and ANNOUNCER not in call.who.permissions:
        raise StepError(
            "announcers_only", "Only people who make announcements can post in this channel."
        )
    if joined is None:
        raise StepError("not_joined", f"The person this run acts for has not joined #{name}.")
    if call.test:
        return {"detail": f"Would post in #{name}: “{body}”", "output": {}}
    message = await db.scalar(
        select(TeamMessage).where(
            TeamMessage.tenant_id == call.run.tenant_id,
            TeamMessage.author_id == call.who.user_id,
            TeamMessage.idempotency_key == call.key,
        )
    )
    if message is None:
        message = TeamMessage(
            tenant_id=call.run.tenant_id,
            space_id=space.id,
            author_id=call.who.user_id,
            body=body,
            kind="announcement" if space.announcements else "text",
            idempotency_key=call.key,
        )
        db.add(message)
        await db.flush()
    return {"detail": f"Posted in #{name}", "output": {"messageId": str(message.id)}}


async def _create_task(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Add a task to a project, as the person, who must be able to manage projects."""
    from janus_api.projects.planning import _active_member, _project
    from janus_api.projects.planning_models import ProjectTask

    if "projects:manage" not in call.who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot manage projects.")
    project_key = str(call.config.get("project") or "").strip()
    if not project_key:
        raise StepError("missing_config", "Set “project” to the project's key.")
    # Saved as the run person sees it: project tasks are read without field access.
    title = _fill(call.config.get("title"), call.record.values, "title")[:200]
    days = call.config.get("dueInDays", 1)
    if not isinstance(days, int) or isinstance(days, bool) or not 0 <= days <= 365:
        raise StepError("invalid_config", "“dueInDays” must be a whole number from 0 to 365.")
    try:
        project = await _project(db, call.run.tenant_id, project_key)
        assignee = call.config.get("assignee")
        assignee_id = await _active_member(
            db, call.run.tenant_id, str(assignee) if assignee is not None else None
        )
    except ApiError as error:
        raise StepError(error.code, error.message) from error
    due = date.today() + timedelta(days=days)
    if call.test:
        return {
            "detail": f"Would add “{title}” to {project_key}, due {_day(due)}",
            "output": {},
        }
    task = await db.scalar(
        select(ProjectTask).where(
            ProjectTask.tenant_id == call.run.tenant_id, ProjectTask.external_key == call.key
        )
    )
    if task is None:
        task = ProjectTask(
            tenant_id=call.run.tenant_id,
            project_id=project.id,
            external_key=call.key,
            title=title,
            assignee_user_id=assignee_id,
            due_on=due,
            status="todo",
        )
        db.add(task)
        await db.flush()
        record(
            db,
            "project.task_created",
            user_id=call.who.user_id,
            tenant_id=call.run.tenant_id,
            details={"project_key": project_key, "task": call.key, "execution_id": call.run.id},
        )
    return {
        "detail": f"Added “{title}” to {project_key}, due {task.due_on.isoformat()}",
        "output": {"project": project_key, "taskKey": call.key},
    }


async def _update_lead_stage(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Move the run's lead to another stage, as the lead screen would: a lead becomes converted
    only by creating its deal, and a converted lead is tracked on its deal."""
    from janus_api.crm.models import Lead
    from janus_api.crm.service import set_lost

    if "leads:write" not in call.who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot update leads.")
    lead_id = _lead_id(call)
    stage = str(call.config.get("stage") or "").strip()
    if stage not in LEAD_STAGES:
        raise StepError(
            "invalid_stage", "Choose New, Contacted, Qualified or Lost as the lead's stage."
        )
    lead = await db.scalar(
        select(Lead)
        .where(Lead.tenant_id == call.run.tenant_id, Lead.id == lead_id)
        .with_for_update()
    )
    if lead is None:
        raise StepError("record_missing", "The lead no longer exists.")
    old_stage = lead.stage
    old_word = LEAD_STAGES.get(old_stage, old_stage.capitalize())
    if old_stage == "converted":
        raise StepError(
            "lead_converted", "This lead was converted to a deal; its stage is kept on the deal."
        )
    if old_stage == stage:
        return {"detail": f"The lead is already {old_word}", "output": {"leadId": lead_id}}
    if call.test:
        return {
            "detail": f"Would move the lead from {old_word} to {LEAD_STAGES[stage]}",
            "output": {},
        }
    lead.stage = stage
    lead.last_activity_at = now()
    if stage == "lost":
        lead.next_follow_up_on = None
        category = str(call.config.get("lostCategory") or "other")
        set_lost(
            lead,
            stage,
            category if category in LOST_CATEGORIES else "other",
            str(call.config.get("lostReason") or "Closed by a workflow")[:1000],
            lead.last_activity_at,
        )
    else:
        set_lost(lead, stage, None, "", lead.last_activity_at)
    await db.flush()
    record(
        db,
        "lead.updated",
        user_id=call.who.user_id,
        tenant_id=call.run.tenant_id,
        details={
            "lead_id": lead_id,
            "from_stage": old_stage,
            "to_stage": stage,
            "execution_id": call.run.id,
        },
    )
    return {
        "detail": f"Moved the lead from {old_word} to {LEAD_STAGES[stage]}",
        "output": {"leadId": lead_id, "fromStage": old_stage, "toStage": stage},
    }


ROUND_ROBIN = "round_robin"


async def _assign_owner(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Assign a team member as the lead's owner, or the next person in the CRM's round-robin.
    The new owner is told, as when a lead is given by hand."""
    from janus_api.crm import notifications
    from janus_api.crm.models import Contact, Lead
    from janus_api.crm.service import next_in_rotation, record_assigned, visible_owners
    from janus_api.org import overview as org

    if "leads:assign" not in call.who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot assign leads.")
    lead_id = _lead_id(call)
    owner_id_raw = str(call.config.get("ownerId") or "")
    rotate = owner_id_raw == ROUND_ROBIN
    if not rotate and not owner_id_raw.isdigit():
        raise StepError("missing_config", "Choose the team member to assign, or Round robin.")
    lead = await db.scalar(
        select(Lead)
        .where(Lead.tenant_id == call.run.tenant_id, Lead.id == lead_id)
        .with_for_update()
    )
    if lead is None:
        raise StepError("record_missing", "The lead no longer exists.")
    if rotate:
        # The CRM's own rotation, the same turn a new lead from a source takes. A test run's
        # turn is rolled back with the rest of it.
        turn = await next_in_rotation(db, call.run.tenant_id, lead.crm_id)
        if turn is None:
            raise StepError(
                "no_rotation",
                "Round robin is not on for this lead's CRM. Turn it on in the CRM's settings "
                "(who takes turns), or choose a person.",
            )
        owner_id = int(turn)
    else:
        owner_id = int(owner_id_raw)
    if await org.active_role(db, call.run.tenant_id, owner_id) is None:
        raise StepError("invalid_owner", "The chosen owner is not an active member.")
    reach = await visible_owners(
        db, call.run.tenant_id, call.who.user_id, sorted(call.who.permissions)
    )
    owner_name = await _user_name(db, owner_id)
    if reach is not None and owner_id not in reach:
        runs_as = call.who.name or "the person this runs as"
        raise StepError(
            "outside_team", f"{owner_name or 'The chosen owner'} is not in the team of {runs_as}."
        )
    if lead.owner_id == owner_id:
        return {"detail": f"Already with {owner_name}", "output": {"leadId": lead_id}}
    if call.test:
        how = " (next in the round robin)" if rotate else ""
        return {"detail": f"Would assign the lead to {owner_name}{how}", "output": {}}
    was = lead.owner_id
    lead.owner_id = owner_id
    await db.flush()
    await record_assigned(
        db,
        call.run.tenant_id,
        call.who.user_id,
        {lead_id: was},
        owner_id,
        execution_id=call.run.id,
    )
    customer = await db.scalar(
        select(Contact.name).where(
            Contact.tenant_id == call.run.tenant_id, Contact.id == lead.contact_id
        )
    )
    # The same bell (and browser notification) as a lead given by hand.
    await notifications.lead_given(
        db,
        call.run.tenant_id,
        lead_id,
        owner_id,
        customer,
        lead.source,
        lead.requirement or "",
        call.who.user_id,
    )
    how = " (round robin)" if rotate else ""
    return {
        "detail": f"Assigned to {owner_name}{how}",
        "output": {"leadId": lead_id, "ownerId": owner_id, "ownerName": owner_name},
    }


async def task_deal_id(db: AsyncSession, call: StepCall, lead: "Lead") -> int | None:
    """The deal an open task added by this run goes on, read as the records are now, or Skipped.

    A run can reach a task minutes after it began (an AI step, a wait). Nobody is asked to act on
    a decided lead or deal, and a lead converted since has its task on the deal. Every workflow
    path that adds an open CRM task (the activity step, AI drafts) asks here first."""
    from janus_api.crm.models import Deal

    if lead.stage == "lost":
        raise Skipped("record_closed", "Lead is lost; no task added.")
    deal_id = call.record.refs.get("deal_id")
    deal = await db.scalar(
        select(Deal)
        .where(
            Deal.tenant_id == call.run.tenant_id,
            Deal.id == deal_id if deal_id else Deal.lead_id == lead.id,
        )
        .order_by(Deal.id.desc())
        .limit(1)
    )
    if deal is None:
        return deal_id if isinstance(deal_id, int) else None
    if deal.stage in ("won", "lost"):
        raise Skipped("record_closed", f"Deal is {deal.stage}; no task added.")
    return deal.id


async def _create_activity(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Log a CRM activity (call, meeting, email, task, note) on the run's lead."""
    from janus_api.crm.models import Activity, Lead

    if "leads:write" not in call.who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot write to leads.")
    lead_id = _lead_id(call)
    kind = str(call.config.get("activityType") or "").strip()
    if kind not in ("call", "meeting", "email", "task", "note"):
        raise StepError(
            "invalid_config", "Set “activityType” to call, meeting, email, task or note."
        )
    written = _saved_text(call.config.get("subject"), call.record, "subject", 500)
    subject = written.saved
    # As someone with Owner hidden reads it: written with {{lead.owner}}/{{deal.owner}} hidden.
    values = _owner_hidden(call.record.inside())
    owner_hidden = _fill(call.config.get("subject"), values, "subject")[:500]
    lead = await db.scalar(
        select(Lead).where(Lead.tenant_id == call.run.tenant_id, Lead.id == lead_id)
    )
    if lead is None:
        raise StepError("record_missing", "The lead no longer exists.")
    due_days = call.config.get("dueInDays")
    days = int(due_days) if isinstance(due_days, int) and 0 <= due_days <= 365 else 0
    logged = kind == "note"
    deal_id = call.record.refs.get("deal_id") if logged else await task_deal_id(db, call, lead)
    for_whom = await _user_name(db, lead.owner_id or call.who.user_id)
    due = None if logged else await _working_due(db, call.run.tenant_id, now(), days)
    if call.test:
        when = f", due {_day(due)}" if due else ""
        return {
            "detail": f"Would add a {kind} for {for_whom}: “{written.shown}”{when}",
            "output": {},
        }
    # One activity per run and step: a retried step finds the one it already made.
    existing = await db.scalar(
        select(Activity.id).where(
            Activity.tenant_id == call.run.tenant_id, Activity.source_key == call.key
        )
    )
    if existing is None:
        ts = now()
        activity = Activity(
            tenant_id=call.run.tenant_id,
            kind=kind,
            subject=subject,
            owner_hidden_text={"subject": owner_hidden} if owner_hidden != subject else None,
            lead_id=lead_id,
            deal_id=deal_id,
            contact_id=lead.contact_id,
            owner_id=call.who.user_id,
            # The lead's owner does the work; an unassigned lead's task goes to the person the
            # automation runs as, so it is always on someone's list.
            assigned_to=lead.owner_id or call.who.user_id,
            created_by=call.who.user_id,
            crm_id=lead.crm_id,
            source="automation",
            source_key=call.key,
            due_at=due,
            completed_at=ts if logged else None,
            completed_by=call.who.user_id if logged else None,
        )
        db.add(activity)
        lead.last_activity_at = ts
        await db.flush()
        workflow = await db.scalar(
            select(AutomationWorkflow.name).where(
                AutomationWorkflow.tenant_id == call.run.tenant_id,
                AutomationWorkflow.id == call.run.workflow_id,
            )
        )
        record(
            db,
            "activity.created",
            user_id=call.who.user_id,
            tenant_id=call.run.tenant_id,
            # The journey credits the automation, not the person it runs as.
            details={
                "activity_id": activity.id,
                "kind": kind,
                "subject": subject,
                "lead_id": lead_id,
                "source": "automation",
                "workflow": workflow or "",
                "for": for_whom,
                "done": logged,
            },
        )
    return {
        "detail": f"Added a {kind} for {for_whom}: {written.shown}",
        "output": {"leadId": lead_id, "kind": kind, "subject": written.shown},
    }


async def _add_tag(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Tag the run's lead, creating the tag if it does not exist yet."""
    from janus_api.crm.models import CrmTag, Lead, LeadTag

    if "leads:write" not in call.who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot update leads.")
    lead_id = _lead_id(call)
    name = _saved_text(call.config.get("tagName"), call.record, "tagName", 50)
    tag_name = name.saved
    tenant_id = call.run.tenant_id
    lead = await db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id))
    if lead is None:
        raise StepError("record_missing", "The lead no longer exists.")
    if call.test:
        return {"detail": f"Would tag the lead “{name.shown}”", "output": {}}
    tag = await db.scalar(
        select(CrmTag).where(CrmTag.tenant_id == tenant_id, CrmTag.name == tag_name)
    )
    if tag is None:
        tag = CrmTag(tenant_id=tenant_id, name=tag_name)
        db.add(tag)
        await db.flush()
    existing = await db.scalar(
        select(LeadTag).where(
            LeadTag.tenant_id == tenant_id, LeadTag.lead_id == lead_id, LeadTag.tag_id == tag.id
        )
    )
    if existing is None:
        db.add(LeadTag(tenant_id=tenant_id, lead_id=lead_id, tag_id=tag.id))
        await db.flush()
    record(
        db,
        "lead.tagged",
        user_id=call.who.user_id,
        tenant_id=tenant_id,
        details={"lead_id": lead_id, "tag": tag_name, "execution_id": call.run.id},
    )
    return {
        "detail": f"Tagged with “{name.shown}”",
        "output": {"leadId": lead_id, "tagName": name.shown},
    }


async def _create_deal(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Create a deal from the run's lead and convert it, as the deal screen does: the pipeline's
    first stage (or the one chosen), the lead's owner, the forecast category the stage implies.
    Idempotent: a lead that already has a deal keeps it."""
    from janus_api.crm import crm_workspace
    from janus_api.crm.deals import _apply_stage_change
    from janus_api.crm.field_security import scrub_text
    from janus_api.crm.models import Deal, Lead

    if "leads:write" not in call.who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot create deals.")
    lead_id = _lead_id(call)
    tenant_id = call.run.tenant_id
    lead = await db.scalar(
        select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id).with_for_update()
    )
    if lead is None:
        raise StepError("record_missing", "The lead no longer exists.")
    deal = await db.scalar(select(Deal).where(Deal.tenant_id == tenant_id, Deal.lead_id == lead_id))
    if deal is not None:
        # Its name holds the record's own text; the run says it as the run person reads it.
        name_seen = scrub_text(deal.name, call.record.hidden)
        return {
            "detail": f"The lead already has a deal: {name_seen}",
            "output": {"dealId": deal.id, "leadId": lead_id, "name": name_seen},
        }
    if lead.stage == "lost":
        raise StepError("lead_lost", "This lead is lost; reopen it before creating its deal.")
    stages = [
        str(item["key"]) for item in await crm_workspace.stages_for(db, tenant_id, lead.crm_id)
    ]
    stage = str(call.config.get("stage") or "") or next(
        (key for key in stages if key not in ("won", "lost")), "new"
    )
    if stage not in stages or stage in ("won", "lost"):
        raise StepError("invalid_stage", "That stage is not an open stage in this pipeline.")
    raw_name = call.config.get("name")
    name = _saved_text(
        raw_name if isinstance(raw_name, str) and raw_name.strip() else "{{lead.name}}",
        call.record,
        "name",
        200,
    )
    amount = Decimal(0)
    if call.config.get("amount") not in (None, ""):
        try:
            amount = Decimal(str(call.config["amount"])).quantize(Decimal("0.01"))
        except InvalidOperation as error:
            raise StepError(
                "invalid_config", "The deal value must be an amount in rupees."
            ) from error
        if amount < 0:
            raise StepError("invalid_config", "The deal value cannot be negative.")
    if call.test:
        return {
            "detail": f"Would create the deal “{name.shown}” at {stage.replace('_', ' ')}, "
            f"{rupees(amount)}",
            "output": {},
        }
    ts = now()
    deal = Deal(
        tenant_id=tenant_id,
        crm_id=lead.crm_id,
        lead_id=lead_id,
        name=name.saved,
        amount=amount,
        stage=stage,
        owner_id=lead.owner_id,
    )
    _apply_stage_change(deal, stage, ts)
    db.add(deal)
    old_stage = lead.stage
    lead.stage, lead.last_activity_at = "converted", ts
    await db.flush()
    from janus_api.crm.activities import lead_converted

    await lead_converted(db, tenant_id, lead_id, deal.id, by=call.who.user_id)
    record(
        db,
        "deal.created",
        user_id=call.who.user_id,
        tenant_id=tenant_id,
        details={
            "deal_id": deal.id,
            "lead_id": lead_id,
            "stage": stage,
            "name": deal.name,
            "amount": format(amount, ".2f"),
            "execution_id": call.run.id,
        },
    )
    record(
        db,
        "lead.updated",
        user_id=call.who.user_id,
        tenant_id=tenant_id,
        details={"lead_id": lead_id, "from_stage": old_stage, "to_stage": "converted"},
    )
    call.record.refs["deal_id"] = deal.id
    return {
        "detail": f"Created the deal “{name.shown}”",
        "output": {"dealId": deal.id, "leadId": lead_id, "name": name.shown},
    }


async def _describe_chat(
    db: AsyncSession, action: str, call: StepCall, filled: dict[str, Any]
) -> str:
    """What a chat step would do, without doing it: a test never messages a customer, moves a
    chat or calls the AI."""
    from janus_api.whatsapp.models import Conversation

    chat = call.record.values.get("chat", {})
    if action == "send_chat_message":
        thread = await db.scalar(
            select(Conversation).where(
                Conversation.tenant_id == call.run.tenant_id,
                Conversation.id == call.record.refs["conversation_id"],
            )
        )
        to = chat.get("phone") or chat.get("email") or "the customer"
        if thread is not None and (thread.opted_out_at is not None):
            return "Would not send: the customer asked not to be contacted"
        if filled.get("templateName"):
            return f"Would send the template “{filled['templateName']}” to {to}"
        window = (
            thread is not None
            and thread.last_inbound_at is not None
            and thread.last_inbound_at > now() - timedelta(hours=24)
        )
        if chat.get("channel") == "WhatsApp" and not window:
            return (
                f"Would not send to {to}: the customer last wrote more than 24 hours ago, so "
                "WhatsApp needs an approved template"
            )
        return f"Would send to {to}: “{filled.get('message', '')}”"
    if action == "assign_chat":
        target = str(filled.get("assignTo") or "")
        who = (
            "the next available person"
            if target == "round_robin"
            else await _user_name(db, int(target) if target.isdigit() else None)
        )
        return f"Would give the chat to {who or 'nobody'}"
    if action == "add_chat_note":
        return f"Would add the note: “{filled.get('note', '')}”"
    if action == "tag_chat":
        return f"Would tag the chat “{filled.get('tagName', '')}”"
    if action == "close_chat":
        return f"Would close the chat as {str(filled.get('reason', '')).replace('_', ' ')}"
    return "Would save an AI summary of the chat as a note (the AI is not called in a test)"


def _chat(action: str) -> Any:
    async def step(db: AsyncSession, call: StepCall) -> dict[str, Any]:
        from janus_api.whatsapp import automation

        chat_id = call.record.refs.get("conversation_id")
        if not isinstance(chat_id, int):
            raise StepError("missing_record", "This run is not about a chat.")

        def fill(key: str, value: Any) -> Any:
            if isinstance(value, str) and value.strip():
                return _fill(value, call.record.values, key)
            if isinstance(value, list):
                return [fill(key, item) for item in value]
            return value

        # As the run person sees the record, a note or tag too: the inbox has no field access.
        filled = {key: fill(key, value) for key, value in call.config.items()}
        if call.test:
            if "leads:write" not in call.who.permissions:
                raise StepError("forbidden", "The person this run acts for cannot work on chats.")
            return {"detail": await _describe_chat(db, action, call, filled), "output": {}}
        try:
            return await automation.run_step(
                db,
                action,
                call.run.tenant_id,
                chat_id,
                filled,
                call.who.user_id,
                call.who.permissions,
                call.run,
            )
        except automation.ChatStepError as error:
            raise StepError(error.code, error.message) from error

    return step


async def _enroll_in_sequence(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Add the run's lead to a sequence, with the same checks as adding them by hand. A lead
    already in it counts as done, so a retried run adds nothing."""
    from janus_api.crm.sequences import enroll_from_workflow

    raw = call.config.get("sequenceId")
    try:
        sequence_id = int(str(raw))
    except (TypeError, ValueError):
        raise StepError("missing_config", "Choose the sequence to add the lead to.") from None
    lead_id = _lead_id(call)
    try:
        if call.test:
            # The real step, undone: the test says exactly what a run would do, a lead already
            # in the sequence included, and changes nothing.
            savepoint = await db.begin_nested()
            try:
                done = await enroll_from_workflow(
                    db,
                    tenant_id=call.run.tenant_id,
                    user_id=call.who.user_id,
                    permissions=call.who.permissions,
                    sequence_id=sequence_id,
                    lead_id=lead_id,
                )
            finally:
                await savepoint.rollback()
            detail = str(done["detail"])
            if detail.startswith("Added to"):
                detail = "Would add the lead to" + detail.removeprefix("Added to")
            elif detail.startswith("Already in"):
                detail = "Would add nothing: the lead is already in" + detail.removeprefix(
                    "Already in"
                )
            else:
                detail = "Would not add it. " + detail
            return {"detail": detail, "output": {}}
        return await enroll_from_workflow(
            db,
            tenant_id=call.run.tenant_id,
            user_id=call.who.user_id,
            permissions=call.who.permissions,
            sequence_id=sequence_id,
            lead_id=lead_id,
        )
    except ApiError as error:
        raise StepError(error.code, error.message) from error


def _elsewhere(name: str) -> Any:
    """A step carried out in business/workflow_steps.py, loaded when first used."""

    async def step(db: AsyncSession, call: StepCall) -> dict[str, Any]:
        from janus_api.business import workflow_steps

        handler = getattr(workflow_steps, name)
        result: dict[str, Any] = await handler(db, call)
        return result

    return step


def _ai(name: str) -> Any:
    """An AI step, carried out in business/workflow_ai.py."""

    async def step(db: AsyncSession, call: StepCall) -> dict[str, Any]:
        from janus_api.business import workflow_ai

        handler = getattr(workflow_ai, name)
        result: dict[str, Any] = await handler(db, call)
        return result

    return step


HANDLERS = {
    "notify_person": _elsewhere("notify_person"),
    "send_email": _elsewhere("send_email"),
    "call_webhook": _elsewhere("call_webhook"),
    "update_deal": _elsewhere("update_deal"),
    "send_notification": _send_notification,
    "create_task": _create_task,
    "update_lead_stage": _update_lead_stage,
    "assign_owner": _assign_owner,
    "create_activity": _create_activity,
    "add_tag": _add_tag,
    "create_deal": _create_deal,
    "enroll_in_sequence": _enroll_in_sequence,
    **{action: _chat(action) for action in CHAT_ACTIONS},
    "ai_classify": _ai("classify"),
    "ai_extract": _ai("extract"),
    "ai_draft": _ai("draft"),
    "ai_decide": _ai("decide"),
}


# ---------------------------------------------------------------------------------------------
# Carrying a run out.
# ---------------------------------------------------------------------------------------------


@dataclass
class Walk:
    """One pass through a run's steps."""

    run: AutomationExecution
    result: dict[str, Any]
    steps: list[dict[str, Any]]
    record: Record
    who: Runner
    test: bool = False
    # The approval or wait the run was paused at, now satisfied: (its path, "approval" or "wait").
    satisfied: tuple[Path, str] | None = None
    count: int = 0
    stop: str | None = None
    # Whether this walk stopped at an approval step, so the approvers are told.
    approval_asked: bool = False
    # A test run calls the AI only when the person asks ("Try with AI").
    try_ai: bool = False


def _key(run: AutomationExecution, path: Path) -> str:
    """The idempotency key of one step of one run: a retried step finds what it already made."""
    return f"workflow-run-{run.id}-{path_key(path)}"


async def _walk(
    db: AsyncSession, items: list[Any], cursor: list[Any], prefix: Path, st: Walk
) -> bool:
    """Carry out steps from the cursor; False when the run stopped (failed, waits, or pauses)."""
    start = int(cursor[0]) if cursor else 0
    for index in range(start, len(items)):
        step = items[index] if isinstance(items[index], dict) else {}
        path = (*prefix, index)
        inner = cursor[1:] if cursor and index == start else []
        if len(inner) >= 2 and inner[0] in ("yes", "no"):
            # Carrying on inside the branch this If/else already took.
            if not await _walk(
                db, _branch(step, str(inner[0])), inner[1:], (*path, str(inner[0])), st
            ):
                return False
            continue
        if not await _do(db, step, path, st):
            return False
    return True


def _pause(st: Walk, path: Path, status: str) -> None:
    st.result["cursor"] = list(path)
    st.stop = status


async def _do(db: AsyncSession, step: dict[str, Any], path: Path, st: Walk) -> bool:
    action, module = step_action(step)
    entry: dict[str, Any] = {
        "index": int(path[0]),
        "path": path_key(path),
        "label": path_label(path),
        "id": str(step.get("id", path_key(path))),
        "action": action,
        "module": module,
        "title": str(
            step.get("title") or STEPS.get(action, {}).get("label") or action.replace("_", " ")
        ),
    }
    st.result["cursor"] = list(path)
    st.count += 1
    done = "would_do" if st.test else "done"
    if st.count > MAX_STEPS:
        st.steps.append(
            {
                **entry,
                "status": "failed",
                "error": {
                    "code": "too_many_steps",
                    "message": f"A run carries out at most {MAX_STEPS} steps.",
                },
            }
        )
        st.stop = "failed"
        return False
    if step.get("disabled") is True:
        st.steps.append({**entry, "status": "skipped", "detail": "Step is switched off"})
        return True
    config = _config(step)
    satisfied = st.satisfied is not None and st.satisfied == (path, action)
    # An "AI decides" step that asked for approval carries out what was approved.
    approved_ai = action == "ai_decide" and st.satisfied == (path, "approval")
    if st.satisfied is not None and st.satisfied[0] == path:
        st.satisfied = None
    if action == "approval":
        if satisfied:
            name = await _user_name(db, st.run.approved_by)
            st.steps.append(
                {
                    **entry,
                    "status": "approved",
                    "detail": f"Approved by {name}",
                    "finishedAt": now().isoformat(),
                }
            )
            return True
        if st.test:
            st.steps.append(
                {
                    **entry,
                    "status": "would_wait",
                    "detail": "Would wait here until someone approves the run",
                }
            )
            return True
        st.steps.append({**entry, "status": "waiting", "detail": "Waiting for approval"})
        _pause(st, path, "pending_approval")
        st.approval_asked = True
        return False
    if action == "wait":
        if satisfied:
            st.steps.append(
                {
                    **entry,
                    "status": "done",
                    "detail": "Waited, then carried on",
                    "finishedAt": now().isoformat(),
                }
            )
            return True
        try:
            wake, words = wake_time(config, st.record, now())
        except StepError as error:
            st.steps.append(
                {
                    **entry,
                    "status": "would_fail" if st.test else "failed",
                    "error": {"code": error.code, "message": error.message},
                }
            )
            st.stop = "failed"
            return False
        if wake is None or wake <= now():
            detail = (
                words if wake is None else f"The time to wait {words} has passed, so it carried on"
            )
            st.steps.append({**entry, "status": done, "detail": detail})
            return True
        if st.test:
            st.steps.append(
                {
                    **entry,
                    "status": "would_wait",
                    "detail": f"Would wait {words} (until {_when(wake)}), then carry on",
                }
            )
            return True
        st.steps.append(
            {**entry, "status": "waiting", "detail": f"Waiting {words}", "until": wake.isoformat()}
        )
        st.run.wake_at = wake
        _pause(st, path, "waiting")
        return False
    if action == "condition":
        try:
            matched, detail = evaluate(config, st.record)
        except StepError as error:
            st.steps.append(
                {
                    **entry,
                    "status": "would_fail" if st.test else "failed",
                    "error": {"code": error.code, "message": error.message},
                }
            )
            st.stop = "failed"
            return False
        branch = "yes" if matched else "no"
        st.steps.append({**entry, "status": done, "detail": detail, "branch": branch})
        return await _walk(db, _branch(step, branch), [], (*path, branch), st)
    call = StepCall(
        st.run, _key(st.run, path), config, st.record, st.who, st.test, try_ai=st.try_ai
    )
    try:
        async with db.begin_nested():
            if approved_ai:
                from janus_api.business.workflow_ai import carry_out_approved

                pending = dict((st.result.get("proposals") or {}).get(path_key(path)) or {})
                approver = await _user_name(db, st.run.approved_by)
                outcome = await carry_out_approved(db, call, pending, approver)
            else:
                outcome = await HANDLERS[action](db, call)
    except Skipped as error:
        _tally(st, call, entry)
        if STEPS.get(action, {}).get("ai"):
            from janus_api.business.workflow_ai import declares

            # Later steps that use what it would have set read it as empty.
            for name, kind, _ in declares(action, config):
                st.record.values.setdefault("ai", {})[name] = ""
                st.record.raw.setdefault("ai", {})[name] = ""
                st.record.kinds[f"ai.{name}"] = kind
        st.steps.append({**entry, "status": "skipped", "detail": error.message})
        if error.stop:
            st.result["skip"] = {"code": error.code, "message": error.message}
            st.stop = "skipped"
            return False
        return True
    except RetryLater as error:
        _tally(st, call, entry)
        attempts: dict[str, int] = dict(st.result.get("attempts") or {})
        tried = int(attempts.get(path_key(path), 0))
        if st.test or tried >= len(RETRY_AFTER):
            st.steps.append(
                {
                    **entry,
                    "status": "would_fail" if st.test else "failed",
                    "error": {"code": error.code, "message": error.message},
                }
            )
            st.stop = "failed"
            return False
        attempts[path_key(path)] = tried + 1
        st.result["attempts"] = attempts
        wake = now() + RETRY_AFTER[tried]
        st.steps.append(
            {
                **entry,
                "status": "waiting",
                "detail": f"{error.message} Trying again at {_when(wake)} "
                f"(try {tried + 2} of {len(RETRY_AFTER) + 1}).",
                "until": wake.isoformat(),
                "error": {"code": error.code, "message": error.message},
            }
        )
        st.run.wake_at = wake
        _pause(st, path, "waiting")
        return False
    except StepError as error:
        _tally(st, call, entry)
        st.steps.append(
            {
                **entry,
                "status": "would_fail" if st.test else "failed",
                "error": {"code": error.code, "message": error.message},
            }
        )
        st.stop = "failed"
        return False
    except Exception as error:  # A step must never leave its run claimed forever.
        _tally(st, call, entry)
        log.error(
            json.dumps(
                {
                    "event": "workflow_step_crashed",
                    "execution_id": st.run.id,
                    "action": action,
                    "exception_type": type(error).__name__,
                    "detail": str(error)[:300],
                }
            )
        )
        st.steps.append(
            {
                **entry,
                "status": "would_fail" if st.test else "failed",
                "error": {
                    "code": "step_crashed",
                    "message": "This step hit an internal error. Retry it, or tell support "
                    "if it keeps failing.",
                },
            }
        )
        st.stop = "failed"
        return False
    _tally(st, call, entry)
    if st.record.values.get("ai"):
        # Kept on the run, so a later step still reads them after a wait or an approval.
        st.result["vars"] = dict(st.record.values["ai"])
        st.result["var_kinds"] = {
            key.removeprefix("ai."): kind
            for key, kind in st.record.kinds.items()
            if key.startswith("ai.")
        }
    pending = outcome.pop("pending", None)
    if pending and not st.test:
        st.result.setdefault("proposals", {})[path_key(path)] = pending
        st.result["asking"] = str(pending.get("asks") or "")
        st.steps.append({**entry, "status": "waiting", **outcome})
        _pause(st, path, "pending_approval")
        st.approval_asked = True
        return False
    st.steps.append({**entry, "status": done, **outcome, "finishedAt": now().isoformat()})
    return True


def _tally(st: "Walk", call: StepCall, entry: dict[str, Any]) -> None:
    """A step's AI calls, tokens and cost, on its line and added up on the run."""
    if not call.usage:
        return
    entry["ai"] = dict(call.usage)
    total = dict(st.result.get("ai") or {})
    for key in ("calls", "failed", "tokens"):
        total[key] = int(total.get(key, 0)) + int(call.usage.get(key, 0))
    if call.usage.get("costUsd"):
        cost = Decimal(str(total.get("costUsd") or "0")) + Decimal(str(call.usage["costUsd"]))
        total["costUsd"] = str(cost)
    st.result["ai"] = total


def skip_reason(found: Record, who: Runner, refs: dict[str, Any]) -> str:
    """Why a run did nothing: its record is outside the reach of the person it acts as."""
    runs_as = who.name or "the person this workflow runs as"
    closed = closed_record(refs, who.permissions)
    if closed:
        return (
            f"Skipped: {runs_as} cannot open this {closed}, so a workflow acting as them does "
            "nothing with it. Have someone who can open it publish the workflow."
        )
    kind = next((k for k in ("lead", "deal") if k in found.values), None)
    owner = str(found.values.get(kind, {}).get("owner") or "") if kind else ""
    if kind and owner and owner != "nobody":
        whose = f"this {kind} belongs to {owner}, who is"
    else:
        whose = "this record is"
    return (
        f"Skipped: {whose} outside the team of {runs_as}. A workflow acts only on the records "
        f"{runs_as} could open: their own, their team's and unassigned ones. To act on every "
        "team's records, have an admin publish it."
    )


async def plan_of(
    db: AsyncSession, run: AutomationExecution, workflow: AutomationWorkflow
) -> tuple[dict[str, Any], list[Any], AutomationWorkflowVersion | None]:
    """The trigger and steps a run carries out: its version's, or (for a run from before versions
    were kept) the workflow's."""
    if run.version is None:
        return dict(workflow.trigger or {}), list(workflow.actions or []), None
    version = await db.scalar(
        select(AutomationWorkflowVersion).where(
            AutomationWorkflowVersion.workflow_id == workflow.id,
            AutomationWorkflowVersion.version == run.version,
        )
    )
    if version is None:
        raise StepError("version_gone", f"Version {run.version} of this workflow no longer exists.")
    return dict(version.trigger or {}), list(version.actions or []), version


# The CRM records whose fields a role can hide, and a scheduled run's figures (its money ones are
# sums of deal values, so they go with Deal value), and a chat's customer, as the inbox reads them.
CRM_RECORDS = ("lead", "deal", "quote", "contact", "summary", "chat")


async def _keep_hidden_fields_out(
    db: AsyncSession, tenant_id: int, who: Runner, found: Record
) -> None:
    """A run sends no more than the person it acts as may see: fields hidden from their role
    leave the values steps send out with (messages, emails, webhooks, AI) and show in the run,
    and If/else and waits refuse to read them from `raw`. Text saved inside Janus is filled from
    the record's own values (`Record.kept`). The run's subject (`labels`) reads as `values` do."""
    from janus_api.crm.field_security import hidden_for, redact_all, scrub_text

    hidden = await hidden_for(db, tenant_id, who.user_id)
    found.hidden = hidden
    if hidden:
        for name in CRM_RECORDS:
            if name in found.values:
                found.kept[name] = found.values[name]
                found.values[name] = redact_all(found.values[name], hidden)
            if name in found.labels:
                found.labels[name] = scrub_text(found.labels[name], hidden)


async def carry_out(db: AsyncSession, run: AutomationExecution) -> None:
    """Carry out a claimed run from where it is until it ends, waits or waits for an approval."""
    workflow = await db.get(AutomationWorkflow, run.workflow_id)
    result: dict[str, Any] = dict(run.result or {})
    steps: list[dict[str, Any]] = list(result.get("steps", []))
    result.setdefault("started_at", now().isoformat())
    result.pop("error", None)

    def finish(status: str, error: dict[str, str] | None = None) -> None:
        if error:
            result["error"] = error
        result["steps"] = steps
        run.result, run.status, run.completed_at = result, status, now()
        run.wake_at = None

    if workflow is None or workflow.status == "archived":
        finish("failed", {"code": "workflow_gone", "message": "This workflow was archived."})
        return
    try:
        trigger, actions, version = await plan_of(db, run, workflow)
    except StepError as error:
        finish("failed", {"code": error.code, "message": error.message})
        return
    if refusals(actions):
        refused = refused_result(actions)
        steps.extend(refused["steps"])
        finish("refused", refused["error"])
        return
    cursor = list(result.get("cursor") or [int(result.get("next_index", 0))])
    # A fresh approval covers the approval step the run was paused at (or a leading one, for a
    # workflow that asks for approval before it starts); a wait that has ended covers its step.
    satisfied: tuple[Path, str] | None = None
    if run.status == "approved":
        satisfied = (tuple(cursor), "approval")
    elif run.status == "waiting":
        satisfied = (tuple(cursor), "wait")
    try:
        who = await _runner(db, run, workflow, version)
        found = await load_record(db, run.tenant_id, run.event)
    except StepError as error:
        finish("failed", {"code": error.code, "message": error.message})
        return
    await _keep_hidden_fields_out(db, run.tenant_id, who, found)
    result["acted_as"] = str(who.user_id)
    result["acted_as_name"] = who.name
    # Audit rows, and anything else a step writes, are written as that person.
    await set_context(db, tenant_id=run.tenant_id, user_id=who.user_id)
    if run.event.get("summary"):
        await add_summary(db, run.tenant_id, who, found)
    result["subject"] = subject_of(
        found, str(trigger.get("type") or run.event.get("trigger") or "")
    )
    # Changes this run makes that start other workflows say how deep the chain is.
    await db.execute(
        text("SELECT set_config('janus.workflow_depth', :depth, true)"),
        {"depth": str(int(run.event.get("depth") or 0) + 1)},
    )
    if not await in_reach(db, run.tenant_id, who, run.event):
        # Not a failure: the record belongs to another team. Nothing is done and nothing counts
        # towards the workflow switching itself off, but the run says why and the workflow's
        # owner is told (at most once an hour), so a workflow that never acts is noticed.
        reason = skip_reason(found, who, run.event)
        steps.append(
            {
                "index": 0,
                "path": "",
                "label": "Record",
                "id": "reach",
                "action": "reach",
                "module": "logic",
                "title": "Whose record it is",
                "status": "skipped",
                "detail": reason,
            }
        )
        finish("skipped", {"code": "outside_team", "message": reason})
        return
    found.values["workflow"] = {"name": workflow.name}
    if isinstance(result.get("vars"), dict):
        # What AI steps set before the run waited.
        found.values["ai"] = dict(result["vars"])
        found.raw["ai"] = dict(result["vars"])
        found.kinds.update({f"ai.{k}": str(v) for k, v in (result.get("var_kinds") or {}).items()})
    st = Walk(run, result, steps, found, who, satisfied=satisfied)
    if satisfied is not None and steps and steps[-1].get("status") == "waiting":
        steps.pop()  # The waiting line is replaced by what happened.
    completed = await _walk(db, actions, cursor, (), st)
    result.pop("next_index", None)
    if completed:
        result.pop("cursor", None)
        finish("completed")
        return
    if st.stop == "skipped":
        finish("skipped", result.pop("skip", None))
        return
    if st.stop == "failed":
        failed = next((s for s in reversed(steps) if s.get("status") == "failed"), {})
        finish(
            "failed",
            {
                "code": str(failed.get("error", {}).get("code") or "step_failed"),
                "message": f"{failed.get('label', 'A step')} failed: "
                + str(failed.get("error", {}).get("message") or ""),
            },
        )
        return
    result["steps"] = steps
    run.result, run.status = result, str(st.stop)
    if st.approval_asked:
        subject = str(result.get("subject") or "")
        asking = str(result.pop("asking", "") or "")
        if asking:
            asks = f"The AI asks to {asking}"
            subject = f"{subject}. {asks}" if subject else asks
        run.result = result
        await ask_approvers(db, run, workflow, subject[:300])


async def approvers(db: AsyncSession, tenant_id: int, workspace_id: int | None) -> list[int]:
    """Who may approve a run of a workflow in this workspace: active members whose role lets them
    approve (`approvals:manage`) and who can open the workspace."""
    from janus_api.business.service import ensure_workspace_access
    from janus_api.org.models import Membership, Role
    from janus_api.org.service import permissions_of

    rows = (
        await db.execute(
            select(Membership, Role)
            .join(Role, Role.id == Membership.role_id)
            .where(Membership.tenant_id == tenant_id, Membership.status == "active")
            .order_by(Membership.user_id)
        )
    ).all()
    found: list[int] = []
    for member, role in rows:
        if "approvals:manage" not in permissions_of(member, role):
            continue
        try:
            await ensure_workspace_access(db, tenant_id, int(member.user_id), workspace_id)
        except ApiError:
            continue
        found.append(int(member.user_id))
    return found


# What opens Business Management (lib/access.ts seesBusiness).
SEES_BUSINESS = frozenset({"workspaces:manage", "settings:manage", "reports:read"})


async def _approval_areas(
    db: AsyncSession, tenant_id: int, user_ids: list[int], workflow: AutomationWorkflow
) -> dict[int, str]:
    """Where a company-wide workflow's approval link opens for approvers Business Management does
    not open (approvals:manage given to an Agent, say): the first switched-on workspace the
    workflow touches that they open, where its Workflows page lists the run, else Team Chat. The
    Workflows page shows an approver the runs waiting for them in any workspace."""
    from janus_api.business.automation_routes import modules_of
    from janus_api.org.models import Membership, Role
    from janus_api.org.service import permissions_of

    rows = (
        await db.execute(
            select(Membership, Role)
            .join(Role, Role.id == Membership.role_id)
            .where(Membership.tenant_id == tenant_id, Membership.user_id.in_(user_ids))
        )
    ).all()
    held = {int(m.user_id): set(permissions_of(m, r)) for m, r in rows}
    outside = {user_id for user_id, perms in held.items() if not perms & SEES_BUSINESS}
    if not outside:
        return {}
    switched_on = set(
        (
            await db.scalars(
                select(BusinessWorkspace.workspace_type).where(
                    BusinessWorkspace.tenant_id == tenant_id, BusinessWorkspace.status == "active"
                )
            )
        ).all()
    )
    touched = [
        m
        for m in modules_of(workflow.trigger or {}, list(workflow.actions or []))
        if m in switched_on
    ]
    return {
        user_id: next(
            (m.replace("_", "-") for m in touched if may_open(m, held[user_id])), "team-chat"
        )
        for user_id in outside
    }


async def ask_approvers(
    db: AsyncSession, run: AutomationExecution, workflow: AutomationWorkflow, subject: str = ""
) -> list[int]:
    """Tell everyone who may approve it that a run is waiting for them: on the Workflows page's
    notices, and in their bell (a "workflow_approval" notification, which the worker also sends to
    their browsers and email as each person's notification settings say). Returns who was told."""
    from janus_api.crm import notifications

    about = f" on {subject}" if subject else ""
    message = f"A run of “{workflow.name}”{about} is waiting for your approval."
    told = await approvers(db, run.tenant_id, workflow.workspace_id)
    if run.id is None:
        await db.flush()
    kind = await db.scalar(
        select(BusinessWorkspace.workspace_type).where(
            BusinessWorkspace.id == workflow.workspace_id
        )
    )
    area = str(kind).replace("_", "-") if kind else "business"
    areas = await _approval_areas(db, run.tenant_id, told, workflow) if area == "business" else {}
    for user_id in told:
        db.add(
            AutomationNotice(
                tenant_id=run.tenant_id,
                user_id=user_id,
                workflow_id=workflow.id,
                execution_id=run.id,
                kind="approval",
                message=message[:1000],
            )
        )
        await notifications.tell(
            db,
            run.tenant_id,
            user_id,
            "workflow_approval",
            f"Waiting for your approval: {workflow.name}",
            f"/automations?workspace={areas.get(user_id, area)}&approve={run.id}#approvals",
            body=subject or "Open it to approve or turn it down.",
            record_id=run.id,
        )
    await db.flush()
    return told


async def test_run(
    db: AsyncSession,
    workflow: AutomationWorkflow,
    event: dict[str, Any],
    who: Runner,
    *,
    try_ai: bool = False,
) -> dict[str, Any]:
    """Run the draft against a real record without keeping anything: every step runs inside a
    savepoint that is rolled back, and steps that would message a customer, move a chat or call
    the AI only say what they would do."""
    actions = list(workflow.actions or [])
    trigger = dict(workflow.trigger or {})
    refused = refusals(actions)
    if refused:
        return {
            "status": "refused",
            "steps": refused_result(actions)["steps"],
            "subject": "",
            "problems": problems(trigger, actions),
        }
    # Not saved: a test run has no row, and its keys can never meet a real run's.
    run = AutomationExecution(
        id=-random.randint(10**9, 10**12),
        tenant_id=workflow.tenant_id,
        workflow_id=workflow.id,
        status="test",
        event=event,
        result={},
    )
    steps: list[dict[str, Any]] = []
    savepoint = await db.begin_nested()
    try:
        found = await load_record(db, workflow.tenant_id, event)
        await _keep_hidden_fields_out(db, workflow.tenant_id, who, found)
        if event.get("summary"):
            await add_summary(db, workflow.tenant_id, who, found)
        found.values["workflow"] = {"name": workflow.name}
        st = Walk(run, {}, steps, found, who, test=True, try_ai=try_ai)
        completed = await _walk(db, actions, [], (), st)
        subject = subject_of(found, str(trigger.get("type") or ""))
    except StepError as error:
        completed, subject = False, ""
        steps.append(
            {
                "status": "would_fail",
                "label": "Record",
                "error": {"code": error.code, "message": error.message},
            }
        )
    finally:
        await savepoint.rollback()
    return {
        "status": "ok" if completed else "would_fail",
        "steps": steps,
        "subject": subject,
        "actedAs": who.name,
        "problems": problems(trigger, actions),
    }


async def _after_run(
    db: AsyncSession, run: AutomationExecution
) -> list[tuple[int, dict[str, str]]]:
    """A failed run tells the workflow's owner (at most once an hour) and, after five failed runs
    in a row, pauses the workflow and says why. A completed run clears the count. Returns the
    browser notifications to send once the run is saved."""
    if run.status not in ("failed", "completed", "skipped"):
        return []
    row = (
        await db.execute(
            select(
                AutomationWorkflow.name,
                AutomationWorkflow.status,
                AutomationWorkflow.failure_streak,
                AutomationWorkflow.owner_id,
                AutomationWorkflow.created_by,
                AutomationWorkflow.last_alert_at,
            ).where(AutomationWorkflow.id == run.workflow_id)
        )
    ).first()
    if row is None:
        return []
    if run.status == "completed":
        if row.failure_streak:
            await db.execute(
                text("UPDATE automation_workflows SET failure_streak = 0 WHERE id = :id"),
                {"id": run.workflow_id},
            )
        return []
    if run.status == "skipped":
        if row.last_alert_at is not None and row.last_alert_at >= now() - ALERT_EVERY:
            return []
        await db.execute(
            text("UPDATE automation_workflows SET last_alert_at = now() WHERE id = :id"),
            {"id": run.workflow_id},
        )
        why = str((run.result or {}).get("error", {}).get("message") or "")
        db.add(
            AutomationNotice(
                tenant_id=run.tenant_id,
                user_id=int(row.owner_id or row.created_by),
                workflow_id=run.workflow_id,
                execution_id=run.id,
                kind="skipped",
                message=f"“{row.name}” did nothing. {why}"[:1000],
            )
        )
        await db.flush()
        return []
    streak = int(row.failure_streak or 0) + 1
    owner = int(row.owner_id or row.created_by)
    error = str((run.result or {}).get("error", {}).get("message") or "A step failed.")
    subject = str((run.result or {}).get("subject") or "")
    pushes: list[tuple[int, dict[str, str]]] = []
    alert = row.last_alert_at is None or row.last_alert_at < now() - ALERT_EVERY
    pause = streak >= PAUSE_AFTER and row.status == "active"
    if pause:
        reason = f"Paused after {PAUSE_AFTER} failed runs in a row: {error}"[:500]
        await db.execute(
            text(
                "UPDATE automation_workflows SET failure_streak = :streak, status = 'paused', "
                "paused_reason = :reason, last_alert_at = now() WHERE id = :id"
            ),
            {"streak": streak, "reason": reason, "id": run.workflow_id},
        )
        message = f"“{row.name}” was switched off after {PAUSE_AFTER} failed runs in a row. {error}"
        db.add(
            AutomationNotice(
                tenant_id=run.tenant_id,
                user_id=owner,
                workflow_id=run.workflow_id,
                execution_id=run.id,
                kind="paused",
                message=message[:1000],
            )
        )
        pushes.append(
            (
                owner,
                {
                    "title": f"Workflow switched off: {row.name}",
                    "body": error[:180],
                    "url": f"/automations/{run.workflow_id}?tab=runs",
                },
            )
        )
    elif alert:
        await db.execute(
            text(
                "UPDATE automation_workflows SET failure_streak = :streak, "
                "last_alert_at = now() WHERE id = :id"
            ),
            {"streak": streak, "id": run.workflow_id},
        )
        about = f" on {subject}" if subject else ""
        message = f"“{row.name}” failed{about}. {error}"
        db.add(
            AutomationNotice(
                tenant_id=run.tenant_id,
                user_id=owner,
                workflow_id=run.workflow_id,
                execution_id=run.id,
                kind="failed",
                message=message[:1000],
            )
        )
        pushes.append(
            (
                owner,
                {
                    "title": f"Workflow failed: {row.name}",
                    "body": error[:180],
                    "url": f"/automations/{run.workflow_id}?tab=runs",
                },
            )
        )
    else:
        await db.execute(
            text("UPDATE automation_workflows SET failure_streak = :streak WHERE id = :id"),
            {"streak": streak, "id": run.workflow_id},
        )
    await db.flush()
    return pushes


# A run whose pass keeps breaking (its transaction rolls back) is failed after this many tries,
# so it never holds up the runs queued after it, in any company.
MAX_BROKEN_TRIES = 3


async def _count_broken_try(
    factory: async_sessionmaker[AsyncSession], run_id: int, tenant_id: int
) -> list[tuple[int, dict[str, str]]]:
    """One more broken pass of the run; the last fails it, and a failed run is handled like any
    other (_after_run: the owner is told, the workflow paused after enough in a row)."""
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        run = await db.get(AutomationExecution, run_id, with_for_update=True)
        if run is None or run.status not in OPEN_RUNS:
            return []
        result = dict(run.result or {})
        tries = int(result.get("broken_tries", 0)) + 1
        result["broken_tries"] = tries
        if tries >= MAX_BROKEN_TRIES:
            result["error"] = {
                "code": "run_broke",
                "message": f"Janus could not carry out this run after {tries} tries. Retry it,"
                " or tell support if it fails again.",
            }
            run.status, run.completed_at, run.wake_at = "failed", now(), None
        run.result = result
        if run.status != "failed":
            return []
        # The broken pass rolled back, so this failure was not counted there. Should the failure
        # handling break too, the run still ends failed and the queue moves on.
        try:
            async with db.begin_nested():
                return await _after_run(db, run)
        except Exception as error:
            log.error(
                json.dumps(
                    {
                        "event": "workflow_failure_handling_crashed",
                        "execution_id": run_id,
                        "exception_type": type(error).__name__,
                        "detail": str(error)[:300],
                    }
                )
            )
            return []


async def _send_pushes(
    factory: async_sessionmaker[AsyncSession],
    tenant_id: int,
    pushes: list[tuple[int, dict[str, str]]],
) -> None:
    for user_id, message in pushes:
        # Browser notifications are best effort, sent once the run is saved.
        try:
            from janus_api.push import service as push

            if push._private_key() is not None:
                async with factory() as db, db.begin():
                    await push.send_to_user(db, user_id, [tenant_id], message)
        except Exception as error:
            log.warning(json.dumps({"event": "workflow_push_failed", "type": type(error).__name__}))


async def run_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    pushes: list[tuple[int, dict[str, str]]] = []
    claimed: tuple[int, int] | None = None
    try:
        async with factory() as db, db.begin():
            claim = (
                await db.execute(text("SELECT * FROM public.claim_automation_execution()"))
            ).first()
            if claim is None:
                return False
            tenant_id = int(claim.tenant_id)
            claimed = (int(claim.id), tenant_id)
            await set_context(db, tenant_id=tenant_id)
            run = await db.get(AutomationExecution, claim.id)
            if run is None:
                raise RuntimeError("Claimed workflow run is missing")
            await carry_out(db, run)
            acted_as = (run.result or {}).get("acted_as")
            actor = int(acted_as) if acted_as else None
            # A run can end before it takes on its runner (its record is gone), with the runner
            # of an earlier pass still on it: the audit row is written in that person's context.
            await set_context(db, tenant_id=run.tenant_id, user_id=actor)
            record(
                db,
                "business.automation_run_finished",
                user_id=actor,
                tenant_id=run.tenant_id,
                details={"execution_id": run.id, "status": run.status},
            )
            await db.flush()
            # Approvers of a run that now waits are told in ask_approvers (the bell, then the
            # worker's push and email as their notification settings say).
            pushes = await _after_run(db, run)
    except Exception:
        if claimed is not None:
            await _send_pushes(factory, claimed[1], await _count_broken_try(factory, *claimed))
        raise
    await _send_pushes(factory, tenant_id, pushes)
    return True
