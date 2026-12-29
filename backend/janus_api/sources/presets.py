from dataclasses import dataclass

from janus_api.core.errors import ProcessingError

CANONICAL = tuple(
    (key, key)
    for key in ("name", "email", "phone", "company", "requirement", "campaign", "recording_url")
)


@dataclass(frozen=True)
class Preset:
    label: str
    group: str
    mapping: tuple[tuple[str, str], ...]
    event_id_field: str | None
    instructions: str
    documentation_url: str | None = None
    # The lead's source when it is not "webhook"/"phone_call" (marketplaces).
    source: str | None = None


PRESETS = {
    "custom": Preset(
        "Custom",
        "Custom",
        CANONICAL,
        None,
        "POST JSON with Janus HMAC headers and Idempotency-Key.",
    ),
    "exotel": Preset(
        "Exotel",
        "Calls",
        (("CallFrom", "phone"), ("RecordingUrl", "recording_url")),
        "CallSid",
        "Use an async Passthru after Connect/Voicemail in the inbound call flow only. "
        "Use the secret callback URL; Exotel sends GET query parameters. Configure one "
        "final callback per call.",
        "https://support.exotel.com/support/solutions/articles/48283-working-with-passthru-applet",
    ),
    "knowlarity": Preset(
        "Knowlarity",
        "Calls",
        (("caller_id", "phone"), ("resource_url", "recording_url")),
        "uuid",
        "Send the documented CDR JSON format to the secret callback URL. "
        "Call_Type must be Incoming. Configure post-call delivery for this account; this is "
        "not a streaming client.",
        "https://developer.knowlarity.com/",
    ),
    "myoperator": Preset(
        "MyOperator",
        "Calls",
        (("customer_identifier", "phone"), ("payload.recording_filename", "recording_reference")),
        "event_id",
        "Use Webhook v2 Call Ended (call.end), with X-Janus-Token set to the signing secret. "
        "Only incoming call events create leads. Recording filenames are retained as "
        "references, not invented URLs.",
        "https://support.myoperator.com/portal/en/kb/articles/what-is-the-exact-payload-structure-for-every-myoperator-webhook-v2-event",
    ),
    "tata_tele": Preset(
        "Tata Tele",
        "Calls",
        CANONICAL,
        "event_id",
        "Configure an inbound Call hangup (Missed or Answered) JSON webhook with "
        "event_id=$call_id, phone=$customer_number_with_prefix, recording_url=$recording_url, "
        "direction=$direction. Set X-Janus-Token to the signing secret.",
        "https://docs.smartflo.tatatelebusiness.com/docs/webhook",
    ),
    "ozonetel": Preset(
        "Ozonetel",
        "Calls",
        (("call.customer", "phone"), ("call.recording_url", "recording_url")),
        None,
        "In CloudAgent, set the campaign's URL to Push (or Admin Settings → System Settings → "
        "Callback URL) to the secret callback URL. Ozonetel posts a form field named data with "
        "the call as JSON.",
        "https://docs.ozonetel.com/docs/callback-url-config",
    ),
    "google_ads_lead_form": Preset(
        "Google Ads Lead Form",
        "Forms/ads",
        CANONICAL,
        "lead_id",
        "Set the form webhook URL and use the signing secret as Google Key. Test leads are "
        "acknowledged without creating contacts.",
        "https://developers.google.com/google-ads/webhook/docs/implementation",
    ),
    # Meta Lead Ads: Janus's own Meta app receives the leadgen webhook and reads each lead
    # (plugins/providers/meta_leads.py); there is no URL to paste.
    "meta_lead_ads": Preset(
        "Meta Lead Ads",
        "Forms/ads",
        (
            ("name", "name"),
            ("email", "email"),
            ("phone", "phone"),
            ("company", "company"),
            ("requirement", "requirement"),
            ("campaign", "campaign"),
        ),
        "leadgen_id",
        "Connect with Facebook in Plugins and pick Pages and forms.",
        "https://developers.facebook.com/docs/marketing-api/guides/lead-ads/retrieving/",
    ),
    "zapier": Preset(
        "Zapier",
        "Automation",
        CANONICAL,
        "event_id",
        "POST JSON with stable event_id and mapped contact fields; set X-Janus-Token to the "
        "signing secret.",
    ),
    "make": Preset(
        "Make",
        "Automation",
        CANONICAL,
        "event_id",
        "POST JSON with stable event_id and mapped contact fields; set X-Janus-Token to the "
        "signing secret.",
    ),
    "pabbly": Preset(
        "Pabbly Connect",
        "Automation",
        CANONICAL,
        "event_id",
        "POST JSON with stable event_id and mapped contact fields; set X-Janus-Token to the "
        "signing secret.",
    ),
}

# Marketplaces (plugins/marketplaces/): their own receivers and pollers shape every lead into the
# canonical fields first, so the default mapping is the canonical one.
for _key, _label, _source in (
    ("indiamart", "IndiaMART", "indiamart"),
    ("justdial", "JustDial", "webhook"),
    ("tradeindia", "TradeIndia", "webhook"),
    ("exportersindia", "ExportersIndia", "email"),
    ("sulekha", "Sulekha", "webhook"),
    ("99acres", "99acres", "webhook"),
    ("magicbricks", "MagicBricks", "webhook"),
    ("housing", "Housing.com", "webhook"),
    ("shiksha", "Shiksha", "webhook"),
    ("collegedekho", "CollegeDekho", "webhook"),
    ("email_portal", "Portal email", "email"),
):
    PRESETS[_key] = Preset(
        _label,
        "Marketplaces",
        CANONICAL,
        None,
        "Connect it in Business Management → Plugins.",
        source=_source,
    )
# Stores and payment gateways (plugins/providers/stores.py, payments.py): signed by the provider
# and shaped on arrival. A payment is not a lead: it goes on an invoice.
for _key, _label, _group in (
    ("shopify", "Shopify", "Commerce"),
    ("woocommerce", "WooCommerce", "Commerce"),
    ("razorpay", "Razorpay", "Finance"),
    ("cashfree", "Cashfree", "Finance"),
):
    PRESETS[_key] = Preset(
        _label, _group, CANONICAL, None, "Connect it in Business Management → Plugins."
    )
# Connected only in Plugins, with their own steps.
PLUGIN_ONLY_GROUPS = frozenset({"Marketplaces", "Commerce", "Finance"})
MARKETPLACE_PRESETS = frozenset(k for k, p in PRESETS.items() if p.group == "Marketplaces")

# Providers that cannot send a header: their token rides in the callback URL (and is redacted
# from logs). Everyone else sends X-Janus-Token.
TOKEN_IN_URL = frozenset({"exotel", "knowlarity", "ozonetel"})


def source_value(kind: str, preset: str) -> str:
    if kind == "oauth":
        return "whatsapp"
    if kind == "csv":
        return "csv_import"
    if kind == "embed":
        return "website"
    if kind == "api_key":
        return "api"
    if preset == "meta_lead_ads":
        return "meta_lead_ads"
    # Plugins with their own receiver or poller (Google Sheets, Typeform) are not presets here.
    spec = PRESETS.get(preset)
    if spec is None:
        return "webhook"
    if spec.source:
        return spec.source
    return "phone_call" if spec.group == "Calls" else "webhook"


def value_at(payload: dict[str, object], path: str) -> object:
    value: object = payload
    for segment in path.split("."):
        value = value.get(segment) if isinstance(value, dict) else None
    return value


def contact_payload(preset: str, payload: dict[str, object]) -> dict[str, object]:
    if preset == "meta_lead_ads":
        from janus_api.plugins.providers.meta_leads import shape

        return shape(payload)
    if preset != "google_ads_lead_form":
        return payload
    columns = payload.get("user_column_data")
    if not isinstance(columns, list):
        raise ProcessingError("invalid_google_columns")
    values: dict[str, str] = {}
    for column in columns:
        if not isinstance(column, dict):
            raise ProcessingError("invalid_google_columns")
        key, value = column.get("column_id"), column.get("string_value")
        if not isinstance(key, str) or not isinstance(value, str) or key in values:
            raise ProcessingError("invalid_google_columns")
        values[key] = value
    result: dict[str, object] = {
        "name": values.get("FULL_NAME")
        or " ".join(filter(None, (values.get("FIRST_NAME"), values.get("LAST_NAME")))),
        "phone": values.get("PHONE_NUMBER") or values.get("WORK_PHONE"),
        "email": values.get("EMAIL") or values.get("WORK_EMAIL"),
        "company": values.get("COMPANY_NAME"),
    }
    campaign = payload.get("campaign_id")
    if isinstance(campaign, (str, int)) and not isinstance(campaign, bool):
        result["campaign"] = str(campaign)
    # Everything else the person typed (city, job title, the form's own questions) goes into the
    # requirement, labelled as Google's column_name has it, so nothing they answered is lost.
    labels = {c.get("column_id"): c.get("column_name") for c in columns}
    extra = [
        f"{labels.get(key) or key.replace('_', ' ').capitalize()}: {value.strip()}"
        for key, value in values.items()
        if key not in GOOGLE_CONTACT_COLUMNS and value.strip()
    ]
    if extra:
        result["requirement"] = " · ".join(extra)[:4000]
    if values.get("CITY"):
        result["city"] = values["CITY"]
    form = payload.get("form_id")
    if isinstance(form, (str, int)) and not isinstance(form, bool):
        result["form_id"] = str(form)
    return result


# Lead form columns that are lead fields of their own; the rest go into the requirement.
# https://developers.google.com/google-ads/webhook/docs/implementation
GOOGLE_CONTACT_COLUMNS = frozenset(
    {
        "FULL_NAME",
        "FIRST_NAME",
        "LAST_NAME",
        "PHONE_NUMBER",
        "WORK_PHONE",
        "EMAIL",
        "WORK_EMAIL",
        "COMPANY_NAME",
    }
)
