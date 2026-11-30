"""Ready-made workflows that run as they are, once the person picks one or two things (the Team
Chat channel a post goes to, the project a task goes in). Each uses only steps Janus carries out
(see engine.STEPS)."""

from typing import Any

from janus_api.business import schemas


def _post(message: str, title: str) -> dict[str, Any]:
    return {
        "id": "post",
        "type": "action",
        "module": "communication",
        "action": "send_notification",
        "title": title,
        "config": {"channel": "", "message": message},
    }


def _task(title: str, step_title: str, days: int = 1) -> dict[str, Any]:
    return {
        "id": "task",
        "type": "action",
        "module": "projects_delivery",
        "action": "create_task",
        "title": step_title,
        "config": {"project": "", "title": title, "dueInDays": days},
    }


TEMPLATES = [
    schemas.TemplateOut(
        id="new-lead-alert",
        name="Tell the team about every new lead",
        description="The moment a lead is captured, post it in a Team Chat channel so someone "
        "replies while the buyer is still interested.",
        trigger={"type": "lead_created"},
        steps=[
            _post(
                "New lead: {{lead.name}} came in from {{lead.source}}. Who is replying?",
                "Post the lead in Team Chat",
            )
        ],
        modules=["CRM & Sales", "Team Chat"],
        needs=["channel"],
    ),
    schemas.TemplateOut(
        id="new-lead-call-task",
        name="Call every new lead within a day",
        description="Add a task to call each new lead, due tomorrow, so no enquiry is forgotten.",
        trigger={"type": "lead_created"},
        steps=[_task("Call {{lead.name}} about their enquiry", "Add a call task")],
        modules=["CRM & Sales", "Projects & Delivery"],
        needs=["project"],
    ),
    schemas.TemplateOut(
        id="new-ticket-alert",
        name="Flag every new support ticket",
        description="Post each new ticket, with its priority, in a Team Chat channel so it is "
        "picked up before it breaches its deadline.",
        trigger={"type": "ticket_created"},
        steps=[
            _post(
                "Ticket {{ticket.number}} opened, {{ticket.priority}} priority: {{ticket.subject}}",
                "Post the ticket in Team Chat",
            )
        ],
        modules=["Customer Support & Success", "Team Chat"],
        needs=["channel"],
    ),
    schemas.TemplateOut(
        id="new-ticket-task",
        name="Turn every ticket into a task",
        description="Add a task for each new ticket, due tomorrow, so it has an owner and a date.",
        trigger={"type": "ticket_created"},
        steps=[_task("Resolve {{ticket.number}}: {{ticket.subject}}", "Add a ticket task")],
        modules=["Customer Support & Success", "Projects & Delivery"],
        needs=["project"],
    ),
    schemas.TemplateOut(
        id="spend-request-alert",
        name="Tell approvers about every spend request",
        description="Post each spend request, with its amount and purpose, where the people who "
        "approve spending will see it, so money is not held up or spent unchecked.",
        trigger={"type": "spend_requested"},
        steps=[
            _post(
                "Spend request {{spend.number}}: {{spend.amount}} for {{spend.purpose}}, raised by"
                " {{spend.requested_by}}. Approve or reject it in Finance.",
                "Post the request in Team Chat",
            )
        ],
        modules=["Finance & Accounting", "Team Chat"],
        needs=["channel"],
    ),
    schemas.TemplateOut(
        id="credit-note-alert",
        name="Flag every credit note and write-off",
        description="Each time money owed is reduced, post the amount, customer and reason, so "
        "discounts and write-offs are seen before they are approved.",
        trigger={"type": "credit_note_raised"},
        steps=[
            _post(
                "{{credit_note.kind}} {{credit_note.number}}: {{credit_note.amount}} off invoice"
                " {{credit_note.invoice}} for {{credit_note.customer}}. Reason:"
                " {{credit_note.reason}}. It waits for approval in Finance.",
                "Post it in Team Chat",
            )
        ],
        modules=["Finance & Accounting", "Team Chat"],
        needs=["channel"],
    ),
]


def _chat_step(action: str, title: str, config: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": action,
        "type": "action",
        "module": "crm_sales",
        "action": action,
        "title": title,
        "config": config,
    }


TEMPLATES += [
    schemas.TemplateOut(
        id="chat-after-hours",
        name="Reply to chats after working hours",
        description="When a customer writes outside 9:30 AM to 6:30 PM (Monday to Saturday), "
        "tell them when you will reply, once a day per chat. A person still owes the answer.",
        trigger={"type": "chat_message", "hours": "outside", "from": "09:30", "to": "18:30"},
        steps=[
            _chat_step(
                "send_chat_message",
                "Send the after-hours reply",
                {
                    "message": "Hi {{chat.first_name}}, thanks for your message. We are closed "
                    "right now and will reply by 10 AM.",
                    "oncePerDay": True,
                },
            )
        ],
        modules=["CRM & Sales"],
        needs=[],
    ),
    schemas.TemplateOut(
        id="chat-welcome",
        name="Welcome every new chat",
        description="Answer a new customer at once so they know they reached the right place, "
        "while the chat goes to its owner.",
        trigger={"type": "chat_started"},
        steps=[
            _chat_step(
                "send_chat_message",
                "Send a welcome",
                {
                    "message": "Hi {{chat.first_name}}, thanks for reaching out. "
                    "{{chat.assignee}} will help you shortly.",
                    "oncePerDay": True,
                },
            )
        ],
        modules=["CRM & Sales"],
        needs=[],
    ),
    schemas.TemplateOut(
        id="chat-summary-on-close",
        name="Summarise every closed chat",
        description="When a chat is closed, save a short AI summary as an internal note, so the "
        "next person knows the story. Needs your AI key in Settings → AI.",
        trigger={"type": "chat_closed"},
        steps=[_chat_step("summarize_chat", "Save an AI summary note", {})],
        modules=["CRM & Sales"],
        needs=[],
    ),
    schemas.TemplateOut(
        id="chat-overdue-escalate",
        name="Hand overdue chats to someone free",
        description="When a reply is overdue, give the chat to the next available person and "
        "leave a note saying why.",
        trigger={"type": "chat_overdue"},
        steps=[
            _chat_step(
                "assign_chat", "Give it to the next available person", {"assignTo": "round_robin"}
            ),
            _chat_step(
                "add_chat_note",
                "Note why",
                {"note": "Moved because the reply was overdue (was with {{chat.assignee}})."},
            ),
        ],
        modules=["CRM & Sales"],
        needs=[],
    ),
]


def _crm(
    step_id: str, action: str, title: str, config: dict[str, Any], **more: Any
) -> dict[str, Any]:
    module = "logic" if action in ("condition", "wait") else "crm_sales"
    return {
        "id": step_id,
        "type": "action",
        "module": module,
        "action": action,
        "title": title,
        "config": config,
        **more,
    }


TEMPLATES += [
    schemas.TemplateOut(
        id="lead-assign-call",
        name="Give every new lead an owner and a call",
        description="The moment a lead comes in, assign it to the person you choose and add a "
        "call for them, due the same day.",
        trigger={"type": "lead_created"},
        steps=[
            _crm("assign", "assign_owner", "Assign the lead", {"ownerId": ""}),
            _crm(
                "call",
                "create_activity",
                "Add a call",
                {
                    "activityType": "call",
                    "subject": "Call {{lead.name}} about {{lead.requirement}}",
                    "dueInDays": 0,
                },
            ),
        ],
        modules=["CRM & Sales"],
        needs=["owner"],
    ),
    schemas.TemplateOut(
        id="lead-not-contacted",
        name="Chase leads nobody has contacted",
        description="Two days after a lead comes in, if it is still New, add a follow-up for its "
        "owner so it is not forgotten.",
        trigger={"type": "lead_created"},
        steps=[
            _crm("wait", "wait", "Wait 2 days", {"mode": "for", "amount": 2, "unit": "days"}),
            _crm(
                "check",
                "condition",
                "Still new?",
                {
                    "match": "all",
                    "rules": [
                        {"field": "lead.stage", "op": "eq", "value": "new", "valueLabel": "New"}
                    ],
                },
                yes=[
                    _crm(
                        "chase",
                        "create_activity",
                        "Add a follow-up",
                        {
                            "activityType": "task",
                            "subject": "{{lead.name}} has not been contacted yet: call today",
                            "dueInDays": 0,
                        },
                    )
                ],
                no=[],
            ),
        ],
        modules=["CRM & Sales"],
        needs=[],
    ),
    schemas.TemplateOut(
        id="quote-follow-up",
        name="Follow up quotes after three days",
        description="Three days after a quote is sent, if the customer has not answered, add a "
        "call for the deal's owner.",
        trigger={"type": "quote_sent"},
        steps=[
            _crm("wait", "wait", "Wait 3 days", {"mode": "for", "amount": 3, "unit": "days"}),
            _crm(
                "check",
                "condition",
                "Not answered yet?",
                {
                    "match": "all",
                    "rules": [
                        {"field": "quote.status", "op": "eq", "value": "sent", "valueLabel": "Sent"}
                    ],
                },
                yes=[
                    _crm(
                        "call",
                        "create_activity",
                        "Add a call",
                        {
                            "activityType": "call",
                            "subject": "Follow up quote {{quote.number}} ({{quote.total}}) "
                            "with {{lead.name}}",
                            "dueInDays": 0,
                        },
                    )
                ],
                no=[],
            ),
        ],
        modules=["CRM & Sales"],
        needs=[],
    ),
    schemas.TemplateOut(
        id="deal-won-post",
        name="Celebrate every won deal",
        description="When a deal is won, post it in a Team Chat channel with its value and owner.",
        trigger={"type": "deal_won"},
        steps=[
            {
                "id": "post",
                "type": "action",
                "module": "communication",
                "action": "send_notification",
                "title": "Post the win in Team Chat",
                "config": {
                    "channel": "",
                    "message": "Won: {{deal.name}} for {{deal.amount}}, by {{deal.owner}}.",
                },
            }
        ],
        modules=["CRM & Sales", "Team Chat"],
        needs=["channel"],
    ),
]
