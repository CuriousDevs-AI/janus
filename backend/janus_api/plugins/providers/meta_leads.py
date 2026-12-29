"""Meta Lead Ads (Facebook and Instagram Instant Forms).

How a lead reaches Janus
  1. Meta posts a `leadgen` change to Janus's one app-level webhook (meta_webhook.py) naming the
     Page, form, ad and lead id: https://developers.facebook.com/docs/graph-api/webhooks/getting-started/webhooks-for-leadgen/
  2. Janus keeps it at once (receipt keyed on the lead id, so Meta's retries over 36 hours and the
     backfill never make a second lead) with the route it arrived on (per-form filters work here:
     the notification carries form_id and page_id).
  3. The worker reads the lead itself, GET /{leadgen_id} with the Page token, and files it:
     https://developers.facebook.com/docs/marketing-api/guides/lead-ads/retrieving/

Backfill: GET /{form_id}/leads with filtering on time_created, the last 90 days (Meta keeps leads
for 90 days; older ones cannot be read), cursor by cursor, resumable.

Lead access: a Page that customised Leads Access Manager must give Janus (the CRM) access, and the
person who connected needs the ADVERTISE task on the Page. Meta answers 200/10 (permission) or
100/33 when it is missing; the Page then shows "needs attention" with what to do.
"""

import hashlib
import json
import logging
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.core.errors import ApiError, ProcessingError
from janus_api.core.security import cipher, now
from janus_api.core.tenancy import set_context
from janus_api.plugins.models import MetaPage, PluginConnection
from janus_api.plugins.providers import meta_graph
from janus_api.plugins.providers.meta_graph import MetaError, as_dict
from janus_api.sources.models import RawEvent

RETENTION_DAYS = 90
# Fields of a lead. Only field_data, created_time, ad_id and form_id are on the "retrieving
# leads" page; the ad, ad set and campaign names and is_organic / platform are long-standing Lead
# fields that CRM integrations read. If Meta refuses them (#100), the basic set is asked for.
LEAD_FIELDS = (
    "id,created_time,field_data,ad_id,ad_name,adset_id,adset_name,campaign_id,campaign_name,"
    "form_id,is_organic,platform,custom_disclaimer_responses"
)
BASIC_FIELDS = "id,created_time,field_data,ad_id,form_id"
BACKFILL_PAGE = 100
# One run of the backfill reads at most this many pages of leads per form, then carries on
# from where it stopped next time (Meta's LeadGen limit is per Page per day).
BACKFILL_PAGES_PER_RUN = 20

# Answers that are the customer's identity; every other answer goes into the requirement.
NAME_KEYS = ("full_name", "name")
FIRST_KEYS = ("first_name",)
LAST_KEYS = ("last_name",)
PHONE_KEYS = ("phone_number", "phone", "mobile_number", "work_phone_number", "whatsapp_number")
EMAIL_KEYS = ("email", "work_email")
COMPANY_KEYS = ("company_name", "company")
CITY_KEYS = ("city",)

DEFAULT_MAPPING = (
    ("name", "name"),
    ("email", "email"),
    ("phone", "phone"),
    ("company", "company"),
    ("requirement", "requirement"),
    ("campaign", "campaign"),
)


def event_key(leadgen_id: str) -> str:
    return "meta_lead:" + hashlib.sha256(leadgen_id.encode()).hexdigest()


def decrypt(value: str) -> str:
    try:
        return cipher().decrypt(value.encode()).decode()
    except Exception as error:  # InvalidToken: keys rotated away
        raise ApiError(
            "encryption_unavailable",
            "The Meta sign-in cannot be read with this server's keys.",
            503,
        ) from error


def _text(value: object, limit: int = 500) -> str:
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value).strip()[:limit]
    return ""


def answers(lead: dict[str, Any]) -> dict[str, str]:
    """field_data [{name, values: [..]}] → {name: "value, value"}."""
    out: dict[str, str] = {}
    data = lead.get("field_data")
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name"), 100)
        values = item.get("values")
        if not name or not isinstance(values, list):
            continue
        out[name] = ", ".join(v for v in (_text(x) for x in values) if v)[:1000]
    return out


def _first(found: dict[str, str], keys: tuple[str, ...]) -> str:
    for key in keys:
        if found.get(key):
            return found[key]
    return ""


def _label(key: str) -> str:
    return key.replace("_", " ").strip().capitalize()


def shape(payload: dict[str, object]) -> dict[str, object]:
    """The notification (and the lead, once read) as Janus lead fields. `answers.<question>`
    keeps every answer for custom mapping in Lead Sources."""
    lead = as_dict(payload.get("lead"))
    found = answers(lead)
    name = _first(found, NAME_KEYS) or " ".join(
        p for p in (_first(found, FIRST_KEYS), _first(found, LAST_KEYS)) if p
    )
    phone = _first(found, PHONE_KEYS)
    email = _first(found, EMAIL_KEYS).lower()
    extra: list[str] = []
    if phone:
        from janus_api.crm.service import normalize_phone

        try:
            phone = normalize_phone(phone) or ""
        except ProcessingError:
            # A mistyped number should not lose a lead that has an email: keep it as typed.
            if email:
                extra.append(f"Phone (as typed): {phone}")
                phone = ""
    used = set(NAME_KEYS + FIRST_KEYS + LAST_KEYS + PHONE_KEYS + EMAIL_KEYS + COMPANY_KEYS)
    for key, value in found.items():
        if key not in used and value:
            extra.append(f"{_label(key)}: {value}")
    form_name = _text(payload.get("form_name"), 200)
    page_name = _text(payload.get("page_name"), 200)
    where = " · ".join(p for p in (page_name, form_name and f"form {form_name}") if p)
    if where:
        extra.append(f"From {where}")
    if lead.get("is_organic") is True:
        extra.append("Organic (not from an ad)")
    campaign = _text(lead.get("campaign_name"), 200) or _text(lead.get("campaign_id"), 200)
    ad_id = _text(lead.get("ad_id")) or _text(payload.get("ad_id"))
    shaped: dict[str, object] = {
        "name": name[:160],
        "phone": phone or None,
        "email": email or None,
        "company": _first(found, COMPANY_KEYS)[:200],
        "city": _first(found, CITY_KEYS)[:120],
        "requirement": "\n".join(extra)[:4000],
        "campaign": campaign or None,
        "answers": found,
        "leadgen_id": _text(payload.get("leadgen_id")),
        "page_id": _text(payload.get("page_id")),
        "page_name": page_name,
        "form_id": _text(payload.get("form_id")) or _text(lead.get("form_id")),
        "form_name": form_name,
        "ad_id": ad_id,
        "ad_name": _text(lead.get("ad_name"), 200),
        "adset_id": _text(lead.get("adset_id")),
        "adset_name": _text(lead.get("adset_name"), 200),
        "campaign_id": _text(lead.get("campaign_id")),
        "campaign_name": _text(lead.get("campaign_name"), 200),
        "platform": _text(lead.get("platform"), 20),
    }
    return {k: v for k, v in shaped.items() if v not in (None, "")}


def notification(value: dict[str, Any], page: MetaPage | None = None) -> dict[str, object] | None:
    """A webhook `leadgen` value → the payload Janus keeps (ids only; the lead is read later)."""
    leadgen_id = _text(value.get("leadgen_id"), 40)
    page_id = _text(value.get("page_id"), 40)
    if not leadgen_id.isdigit() or not page_id.isdigit():
        return None
    form_id = _text(value.get("form_id"), 40)
    payload: dict[str, object] = {
        "leadgen_id": leadgen_id,
        "page_id": page_id,
        "form_id": form_id,
        # The webhook names the ad adgroup_id (older name) and ad_id.
        "ad_id": _text(value.get("ad_id"), 40) or _text(value.get("adgroup_id"), 40),
        "created_time": value.get("created_time")
        if isinstance(value.get("created_time"), int)
        else _text(value.get("created_time"), 40),
    }
    if page is not None:
        payload["page_name"] = page.name
        payload["form_name"] = _form_name(page, form_id)
    return {k: v for k, v in payload.items() if v not in (None, "")}


def _form_name(page: MetaPage, form_id: str) -> str:
    for form in page.forms or []:
        if isinstance(form, dict) and form.get("id") == form_id:
            return str(form.get("name") or "")
    return ""


def wanted(page: MetaPage, form_id: str) -> bool:
    """Whether this Page sends this form's leads (no forms picked: all of them)."""
    picked = [str(f) for f in page.form_ids or []]
    return page.leads and page.status != "removed" and (not picked or form_id in picked)


async def read_lead(token: str, leadgen_id: str) -> dict[str, Any]:
    try:
        return await meta_graph.call("GET", leadgen_id, token, params={"fields": LEAD_FIELDS})
    except MetaError as error:
        if error.kind != "rejected" or error.meta_code != 100:
            raise
    return await meta_graph.call("GET", leadgen_id, token, params={"fields": BASIC_FIELDS})


async def complete(db: AsyncSession, event: RawEvent) -> None:
    """Worker: read the lead behind a notification before it is filed. A lead already read (the
    backfill brings whole leads) is left as it is."""
    payload = dict(event.payload or {})
    if isinstance(payload.get("lead"), dict) or payload.get("test"):
        return
    leadgen_id = _text(payload.get("leadgen_id"), 40)
    page_id = _text(payload.get("page_id"), 40)
    if not leadgen_id or not page_id or event.plugin_connection_id is None:
        raise ProcessingError("invalid_meta_lead")
    page = await db.scalar(
        select(MetaPage).where(
            MetaPage.plugin_connection_id == event.plugin_connection_id,
            MetaPage.page_id == page_id,
        )
    )
    if page is None or page.status == "removed":
        raise ProcessingError("meta_page_missing")
    try:
        lead = await read_lead(decrypt(page.page_token_encrypted), leadgen_id)
    except MetaError as error:
        if error.kind in ("token", "permission"):
            words = f"Janus cannot read leads from {page.name or 'a Page'}: " + (
                "the Facebook sign-in expired or was removed. Connect Meta again."
                if error.kind == "token"
                else "give Janus lead access in Meta Business Suite → Settings → Leads "
                "access (or connect again as someone with the Advertise task on the Page)."
            )
            await mark_attention(db, event.plugin_connection_id, page.id, words)
            raise ProcessingError(
                "meta_sign_in_expired" if error.kind == "token" else "meta_lead_access"
            ) from error
        if error.kind == "gone":
            raise ProcessingError("meta_lead_gone") from error
        raise  # rate / transient / rejected: the worker tries again with a pause
    if not isinstance(lead.get("field_data"), list):
        raise ProcessingError("invalid_meta_lead")
    payload["lead"] = lead
    if not payload.get("form_id") and isinstance(lead.get("form_id"), str):
        payload["form_id"] = lead["form_id"]
    event.payload = payload


async def mark_attention(
    db: AsyncSession, plugin_connection_id: int, page_row_id: int | None, words: str
) -> None:
    """The connection (and the Page) need someone: shown in Plugins with these words. Uses only
    the columns the worker may change."""
    from sqlalchemy import text

    await db.execute(
        text(
            "UPDATE plugin_connections SET status = 'needs_attention', last_error = :w, "
            "last_error_at = now() WHERE id = :id AND status <> 'disconnected'"
        ),
        {"w": words[:300], "id": plugin_connection_id},
    )
    if page_row_id is not None:
        await db.execute(
            text(
                "UPDATE meta_pages SET status = 'needs_attention', last_error = :w "
                "WHERE id = :id AND status <> 'removed'"
            ),
            {"w": words[:300], "id": page_row_id},
        )


# ── Pages, forms, subscriptions (API side) ──────────────────────────────────────────────────


async def list_pages(token: str) -> list[dict[str, Any]]:
    """The Pages the sign-in reaches, each with its own Page token and the person's tasks.
    GET /me/accounts: https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived"""
    rows, _ = await meta_graph.pages(
        "me/accounts",
        token,
        {
            "fields": "id,name,access_token,tasks,instagram_business_account{id,username}",
            "limit": "100",
        },
        limit=10,
    )
    return rows


async def list_forms(page_token: str, page_id: str) -> list[dict[str, str]]:
    rows, _ = await meta_graph.pages(
        f"{page_id}/leadgen_forms",
        page_token,
        {"fields": "id,name,status", "limit": "100"},
        limit=10,
    )
    return [
        {
            "id": _text(r.get("id"), 40),
            "name": _text(r.get("name"), 200),
            "status": _text(r.get("status"), 20),
        }
        for r in rows
        if _text(r.get("id"), 40).isdigit()
    ]


async def subscribe(page_token: str, page_id: str, fields: list[str]) -> None:
    """POST /{page-id}/subscribed_apps with the Page token: this app gets the Page's webhooks.
    Subscribing again with the full list replaces it, so leads and messages share one call."""
    body = await meta_graph.call(
        "POST",
        f"{page_id}/subscribed_apps",
        page_token,
        params={"subscribed_fields": ",".join(sorted(set(fields)))},
    )
    if body.get("success") not in (True, "true"):
        raise MetaError("rejected", detail="not subscribed")


async def unsubscribe(page_token: str, page_id: str) -> None:
    """Best effort: DELETE /{page-id}/subscribed_apps (Janus stops listening either way)."""
    try:
        await meta_graph.call("DELETE", f"{page_id}/subscribed_apps", page_token)
    except ApiError:
        logging.getLogger("janus").info(json.dumps({"event": "meta_unsubscribe_failed"}))


async def backfill_form(
    page_token: str, form_id: str, state: dict[str, object]
) -> tuple[list[dict[str, Any]], dict[str, object]]:
    """The next leads of one form from the last 90 days (time_created filter), and the new state.
    state: {"since": unix, "after": cursor or absent, "done": bool, "count": n}."""
    since = state.get("since")
    floor = int(time.time()) - RETENTION_DAYS * 86400 + 600
    since = since if isinstance(since, int) and since > floor else floor
    after_value = state.get("after")
    after = after_value if isinstance(after_value, str) else None
    rows, cursor = await meta_graph.pages(
        f"{form_id}/leads",
        page_token,
        {
            "fields": LEAD_FIELDS,
            "limit": str(BACKFILL_PAGE),
            "filtering": json.dumps(
                [{"field": "time_created", "operator": "GREATER_THAN", "value": since}]
            ),
        },
        limit=BACKFILL_PAGES_PER_RUN,
        after=after,
    )
    previous = state.get("count")
    count = (previous if isinstance(previous, int) else 0) + len(rows)
    new_state: dict[str, object] = {"since": since, "count": count, "done": cursor is None}
    if cursor:
        new_state["after"] = cursor
    new_state["at"] = now().isoformat()
    return rows, new_state


# ── The worker's sign-in check ───────────────────────────────────────────────────────────────


# What a chat channel's Page token must still allow, and what stops without it.
CHAT_NEEDS = {
    "messenger": (("pages_messaging",), "answer Messenger chats"),
    "instagram_dm": (("instagram_manage_messages",), "answer Instagram chats"),
}


async def check_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """One Meta connection's sign-in checked with debug_token (about twice a day each): an
    expired or revoked sign-in shows "needs attention" with what to do, before leads go missing."""
    from sqlalchemy import text

    if not meta_graph.configured():
        return False
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_meta_check()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=int(claim.tenant_id))
        plugin = await db.get(PluginConnection, int(claim.id))
        if plugin is None:
            return True
        token = plugin.credentials_encrypted
        if plugin.plugin in CHAT_NEEDS:
            from janus_api.whatsapp.models import WhatsAppConnection

            # A chat channel's Page token is on the channel itself.
            token = await db.scalar(
                select(WhatsAppConnection.access_token_encrypted).where(
                    WhatsAppConnection.plugin_connection_id == plugin.id
                )
            )
        if not token:
            return True
        try:
            plain = decrypt(token)
            if not plain:
                return True  # Forgotten when Facebook said so; already asks to connect again.
            info = await meta_graph.debug(plain)
        except (MetaError, ApiError):
            return True  # Meta did not answer; next time.
        words = None
        if info.get("is_valid") is False:
            words = "The Facebook sign-in was removed or has expired. Connect Meta again."
        else:
            granted = {str(s) for s in info.get("scopes") or []}
            needs, what = CHAT_NEEDS.get(
                plugin.plugin, (("leads_retrieval", "pages_manage_metadata"), "read leads")
            )
            missing = [s for s in needs if s not in granted]
            if granted and missing:
                words = (
                    f"Facebook no longer lets Janus {what} ("
                    + ", ".join(missing)
                    + " was removed). Connect Meta again and allow everything asked."
                )
        if words:
            await mark_attention(db, plugin.id, None, words)
    return True
