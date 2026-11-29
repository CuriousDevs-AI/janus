"""Indian B2B, property and education marketplaces (plugins/marketplaces/ does the work)."""

from janus_api.plugins.catalog import FormField, Plugin

LABEL = FormField("label", "Name", required=False, placeholder="IndiaMART – Delhi branch")

EMAIL_STEPS = (
    "Connect, and Janus gives this account its own private mail intake address.",
    "Point a forwarder at it (Postmark inbound, Cloudflare Email Routing, or any service that "
    "posts the email), then set your mailbox to forward the portal's enquiry emails there "
    "(a Gmail or Outlook filter on the portal's sender).",
    "Each enquiry email becomes a lead: name, phone, email, city and what they asked about. An "
    "email Janus cannot read for certain still becomes a lead when it has a phone number or "
    'email, marked "Check mapping" with the original text.',
)

PUSH_STEP = (
    "On a paid package, the portal's staff can also push leads straight to Janus: Janus writes "
    "the email to your account manager with this account's URL in it."
)


def _portal(key: str, name: str, summary: str, push: bool, note: str = "") -> Plugin:
    return Plugin(
        key=key,
        name=name,
        category="Marketplaces",
        summary=summary,
        plug_and_play="Forward emails" + (" / push" if push else ""),
        methods=("guided_email", "webhook_url") if push else ("guided_email",),
        stage="built",
        india=True,
        repeat_default="open_lead",
        fields=(FormField("label", "Name", required=False, placeholder=f"{name} enquiries"),),
        steps=EMAIL_STEPS + ((PUSH_STEP,) if push else ()),
        note=note
        or f"{name} publishes no API for this, so Janus reads its enquiry emails"
        + (
            "; a push, where your package has one, is set up by their staff and its fields "
            "are read the same tolerant way."
            if push
            else "."
        ),
    )


PLUGINS = (
    Plugin(
        key="indiamart",
        name="IndiaMART",
        category="Marketplaces",
        summary="Enquiries, buy leads and PNS calls from IndiaMART Lead Manager, as they arrive.",
        plug_and_play="Paste once",
        methods=("webhook_url", "api_key"),
        stage="built",
        india=True,
        repeat_default="open_lead",
        fields=(
            LABEL,
            FormField(
                "crm_key",
                "Pull API key (optional, recommended)",
                kind="secret",
                required=False,
                help="Lead Manager → Import/Export Leads → Pull API → Generate Key. IndiaMART "
                "emails it to your primary address. With it Janus fetches past leads and fills "
                "any gap in the push.",
            ),
        ),
        steps=(
            "Connect: Janus gives you a URL for this IndiaMART account.",
            "In IndiaMART seller panel open Lead Manager → ⋮ → Import/Export Leads → Push API, "
            "choose Other, enter Janus as the platform and paste the URL.",
            "Confirm with the OTP IndiaMART sends to your primary mobile. New leads now arrive "
            "within seconds.",
            "Optional: paste your Pull API key so Janus brings in up to a year of past leads "
            "and anything the push missed. Each lead is added once, however it arrives.",
        ),
        note="IndiaMART switches the push off after 48 hours of failed deliveries and expires "
        "a pull key left unused for 7 days (a new key stops the old one). Janus uses the key "
        "every few minutes, so it stays alive, and warns you if leads start arriving only "
        "through the key.",
        docs_url="https://help.indiamart.com/knowledge-base/lms-crm-integration-v2/",
    ),
    Plugin(
        key="justdial",
        name="JustDial",
        category="Marketplaces",
        summary="JustDial enquiries into the CRM, switched on by your JustDial account manager.",
        plug_and_play="Send one email",
        methods=("guided_email",),
        stage="built",
        india=True,
        repeat_default="open_lead",
        fields=(FormField("label", "Name", required=False, placeholder="JustDial – Pune"),),
        steps=(
            "Connect: Janus writes an email to your JustDial account manager with this "
            "account's own URL in it.",
            "Send it from the email address registered with JustDial. JustDial's staff set up "
            "the push; it usually takes a few working days and needs a paid JustDial package.",
            "When the first lead arrives, this account shows Working.",
        ),
        note="JustDial has no self-serve setting for this: their staff finish the setup. "
        "Janus accepts the push however they send it (GET or POST, form or JSON).",
    ),
    Plugin(
        key="tradeindia",
        name="TradeIndia",
        category="Marketplaces",
        summary="Buy enquiries from TradeIndia, fetched with your User ID, Profile ID and key.",
        plug_and_play="Paste three values",
        methods=("api_key",),
        stage="built",
        india=True,
        repeat_default="open_lead",
        fields=(
            FormField("label", "Name", required=False, placeholder="TradeIndia"),
            FormField("user_id", "User ID", placeholder="1234567"),
            FormField("profile_id", "Profile ID", placeholder="7654321"),
            FormField("key", "Key", kind="secret"),
        ),
        steps=(
            "In TradeIndia open My profile → Inquiries & Contacts → My Inquiry API and copy the "
            "User ID, Profile ID and Key.",
            "Paste all three here. Janus fetches the last 7 days, then checks every 15 minutes.",
        ),
        note="Beta: confirm with TradeIndia. TradeIndia publishes no documentation for this API; "
        "Janus follows what its dashboard and other CRMs show and is cautious with its limits. "
        'If it stops answering, forward TradeIndia\'s enquiry emails to an "Other portal" '
        "account meanwhile.",
    ),
    _portal(
        "exportersindia",
        "ExportersIndia",
        "Export and domestic enquiries from ExportersIndia emails.",
        push=False,
    ),
    _portal("sulekha", "Sulekha", "Service enquiries from Sulekha.", push=True),
    _portal("99acres", "99acres", "Property buyer and tenant enquiries from 99acres.", push=True),
    _portal("magicbricks", "MagicBricks", "Property enquiries from MagicBricks.", push=True),
    _portal("housing", "Housing.com", "Property enquiries from Housing.com.", push=True),
    _portal("shiksha", "Shiksha", "Student enquiries from Shiksha.", push=True),
    _portal("collegedekho", "CollegeDekho", "Student enquiries from CollegeDekho.", push=True),
    _portal(
        "email_portal",
        "Other portal (email)",
        "Any portal that emails you its enquiries: forward them and Janus reads them.",
        push=False,
        note="For any site that sends enquiry emails with labels like Name, Mobile, Email and "
        "City. Make one account per portal so each keeps its own source label.",
    ),
)
