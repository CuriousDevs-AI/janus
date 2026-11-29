"""Cloud telephony: one shape for a call, whoever carried it.

Every provider's webhook (and the call records Janus pulls where a provider has an API) becomes
the same `call` record, kept on the raw event beside the provider's own fields:

    call_id, direction (inbound | outbound), customer (their number), business_number,
    answered (True | False | None when the provider did not say), status (the provider's word),
    duration (seconds), recording_url, recording_ref, agent_phone, agent_email, agent_name,
    started_at (the provider's text)

Field names come from each provider's documentation (URLs beside each reader). Knowlarity
documents only a streaming API and a call-log pull, not an HTTP push, so its reader is tolerant:
it accepts the CDR field names from its docs and the ones its call-log API returns.
"""

import json
import re
from typing import Any

from janus_api.sources.presets import value_at

CALL_PRESETS = frozenset({"exotel", "knowlarity", "myoperator", "tata_tele", "ozonetel"})


def _text(value: object) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    return value.strip().strip('"') if isinstance(value, str) else ""


def _first(payload: dict[str, Any], *names: str) -> str:
    for name in names:
        value = _text(value_at(payload, name))
        if value:
            return value
    return ""


def seconds(value: object) -> int | None:
    """ "125", 125, "00:02:05" or "2:05" → 125. Anything else: None."""
    text = _text(value)
    if not text:
        return None
    if re.fullmatch(r"\d{1,6}(\.\d+)?", text):
        return min(int(float(text)), 86400)
    if re.fullmatch(r"\d{1,3}(:\d{1,2}){1,2}", text):
        total = 0
        for part in text.split(":"):
            total = total * 60 + int(part)
        return min(total, 86400)
    return None


def _url(value: str) -> str | None:
    return value if re.match(r"^https://[^\s]{4,1990}$", value) else None


def _record(**values: object) -> dict[str, object]:
    return {key: value for key, value in values.items() if value not in (None, "")}


def exotel(payload: dict[str, Any]) -> dict[str, object]:
    """Passthru applet (GET query) or a Call Details record pulled from the API.

    Passthru: https://support.exotel.com/support/solutions/articles/48283-working-with-passthru-applet
    CallType completed = answered; call-attempt, client-hangup, incomplete = not answered.
    Call Details: https://developer.exotel.com/docs/voice-v1/api-reference/call-details
    """
    if "Sid" in payload and "CallSid" not in payload:  # a pulled Call Details record
        direction = _text(payload.get("Direction"))
        inbound = direction == "inbound"
        status = _text(payload.get("Status"))
        return _record(
            call_id=_text(payload.get("Sid")),
            direction="inbound" if inbound else "outbound",
            customer=_text(payload.get("From" if inbound else "To")),
            business_number=_text(payload.get("PhoneNumberSid")),
            answered=status == "completed" if status else None,
            status=status,
            duration=seconds(payload.get("Duration")),
            recording_url=_url(_text(payload.get("RecordingUrl"))),
            started_at=_text(payload.get("StartTime")),
        )
    call_type = _text(payload.get("CallType"))
    dial = _text(payload.get("DialCallStatus"))
    answered: bool | None = None
    if call_type:
        answered = call_type == "completed"
    elif dial:
        answered = dial == "completed"
    direction = _text(payload.get("Direction")).lower()
    return _record(
        call_id=_text(payload.get("CallSid")),
        direction="outbound" if direction.startswith("outbound") else "inbound",
        customer=_first(payload, "CallFrom", "From"),
        business_number=_first(payload, "CallTo", "To"),
        answered=answered,
        status=call_type or dial,
        duration=seconds(payload.get("DialCallDuration")),
        recording_url=_url(_text(payload.get("RecordingUrl"))),
        agent_phone=_text(payload.get("DialWhomNumber")),
        started_at=_text(payload.get("StartTime")),
    )


def myoperator(payload: dict[str, Any]) -> dict[str, object]:
    """Webhook v2 call.end (and call.summary, which carries the agent).
    https://support.myoperator.com/portal/en/kb/articles/what-is-the-exact-payload-structure-for-every-myoperator-webhook-v2-event
    Only recording_filename is documented (a reference, not a URL)."""
    given = payload.get("payload")
    inner: dict[str, Any] = given if isinstance(given, dict) else {}
    status = _text(inner.get("status")).lower()
    found = inner.get("legs")
    legs: list[Any] = found if isinstance(found, list) else []
    dialled = [str(leg.get("dial_status", "")).upper() for leg in legs if isinstance(leg, dict)]
    answered: bool | None = None
    if dialled:
        answered = "ANSWER" in dialled
    elif status:
        answered = status in {"answered", "completed", "connected"}
    named = inner.get("agent")
    agent: dict[str, Any] = named if isinstance(named, dict) else {}
    return _record(
        call_id=_first(payload, "session_id", "payload.id", "event_id"),
        direction="inbound" if _text(payload.get("direction")) == "incoming" else "outbound",
        customer=_text(payload.get("customer_identifier")),
        answered=answered,
        status=status,
        duration=seconds(inner.get("duration")),
        recording_ref=_text(inner.get("recording_filename")),
        agent_phone=_text(agent.get("contact")),
        agent_email=_text(agent.get("email")),
        agent_name=_text(agent.get("name")),
        started_at=_text(payload.get("timestamp")),
    )


def tata_tele(payload: dict[str, Any]) -> dict[str, object]:
    """Smartflo "Call hangup (Missed or Answered)" webhook with the variables Janus asks for
    (https://docs.smartflo.tatatelebusiness.com/docs/webhook), or a pulled call record
    (https://docs.smartflo.tatatelebusiness.com/reference/v1callrecords)."""
    status = _first(payload, "call_status", "status").lower()
    connected = _first(payload, "call_connected").lower()
    answered: bool | None = None
    if connected in {"true", "1", "yes"}:
        answered = True
    elif connected in {"false", "0", "no"}:
        answered = False
    elif status:
        answered = status in {"answered", "completed", "connected"}
    direction = _first(payload, "direction", "call_direction").lower()
    return _record(
        call_id=_first(payload, "event_id", "call_id", "uuid"),
        direction="outbound" if direction.startswith("out") else "inbound",
        customer=_first(
            payload, "phone", "customer_number", "customer_number_with_prefix", "client_number"
        ),
        business_number=_first(payload, "did_number", "call_to_number"),
        answered=answered,
        status=status,
        duration=seconds(_first(payload, "duration", "call_duration", "billsec")),
        recording_url=_url(_first(payload, "recording_url")),
        agent_phone=_first(
            payload, "agent_number", "answered_agent_number", "agent_number_with_prefix"
        ),
        agent_name=_first(payload, "agent_name", "answered_agent_name"),
        started_at=_first(payload, "start_stamp", "date"),
    )


MISSED_KNOWLARITY = {"agent missed", "customer missed", "missed call", "missed", "unanswered"}


def knowlarity(payload: dict[str, Any]) -> dict[str, object]:
    """Knowlarity CDR (https://developer.knowlarity.com/content/pstn.html). No HTTP push is
    documented; Knowlarity support sets one up on request, so both naming styles are read."""
    kind = _first(payload, "business_call_type").lower()
    call_type = _first(payload, "Call_Type", "call_type").lower()
    return _record(
        call_id=_first(payload, "uuid", "id"),
        direction="outbound" if call_type in {"outgoing", "1"} else "inbound",
        customer=_first(payload, "caller_id", "customer_number"),
        business_number=_first(payload, "dispnumber", "knowlarity_number"),
        answered=None if not kind else kind not in MISSED_KNOWLARITY,
        status=kind,
        duration=seconds(_first(payload, "call_duration")),
        recording_url=_url(_first(payload, "resource_url", "call_recording")),
        agent_phone=_first(payload, "agent_number", "destination"),
        started_at=_first(payload, "start_time"),
    )


def ozonetel_data(payload: dict[str, Any]) -> dict[str, Any]:
    """Ozonetel posts a form with one field, `data`, holding JSON: one object for a call, or a
    list (the call first) with AdvancedCallBacks.
    https://docs.ozonetel.com/docs/callback-url-configuration"""
    data: object = payload.get("data", payload)
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return {}
    if isinstance(data, list):
        data = data[0] if data else {}
    return data if isinstance(data, dict) else {}


def ozonetel(payload: dict[str, Any]) -> dict[str, object]:
    data = ozonetel_data(payload)
    status = _first(data, "Status", "DialStatus").lower()
    kind = _first(data, "Type").lower()
    return _record(
        call_id=_first(data, "monitorUCID", "UCID", "CallID"),
        direction="outbound"
        if kind in {"manual", "progressive", "predictive", "preview"} or kind.startswith("out")
        else "inbound",
        customer=_first(data, "CallerID"),
        business_number=_first(data, "dId", "Did", "DID"),
        answered=None if not status else status in {"answered", "answer", "completed"},
        status=status,
        duration=seconds(_first(data, "CallDuration", "Duration")),
        recording_url=_url(_first(data, "AudioFile")),
        agent_phone=_first(data, "AgentPhoneNumber"),
        agent_name=_first(data, "AgentName"),
        started_at=_first(data, "StartTime"),
    )


READERS = {
    "exotel": exotel,
    "myoperator": myoperator,
    "tata_tele": tata_tele,
    "knowlarity": knowlarity,
    "ozonetel": ozonetel,
}


def normalize(preset: str, payload: dict[str, Any]) -> dict[str, object] | None:
    reader = READERS.get(preset)
    return reader(payload) if reader else None
