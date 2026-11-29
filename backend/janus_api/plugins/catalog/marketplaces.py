"""Indian B2B and property/education marketplaces. None is built yet (Phase 1 of the plan)."""

from janus_api.plugins.catalog import Plugin

PLUGINS = (
    Plugin(
        key="indiamart",
        name="IndiaMART",
        category="Marketplaces",
        summary="Buy leads and enquiries from IndiaMART Lead Manager as they arrive.",
        plug_and_play="Paste once",
        methods=("webhook_url", "api_key"),
        stage="next",
        india=True,
        repeat_default="open_lead",
        note="Push: paste one Janus URL in Lead Manager (IndiaMART sends an OTP). The pull key "
        "fills gaps; IndiaMART expires an unused key after 7 days and stops pushing after 48 "
        "hours of failures, so Janus will warn you before either happens.",
        docs_url="https://help.indiamart.com/knowledge-base/lms-crm-integration-v2/",
    ),
    Plugin(
        key="justdial",
        name="JustDial",
        category="Marketplaces",
        summary="JustDial enquiries into the CRM, set up by your JustDial account manager.",
        plug_and_play="Send one email",
        methods=("guided_email",),
        stage="next",
        india=True,
        repeat_default="open_lead",
        note="JustDial's staff switch on the push. Janus will write the email for your account "
        "manager with your own URL in it.",
    ),
    Plugin(
        key="tradeindia",
        name="TradeIndia",
        category="Marketplaces",
        summary="Pull buy leads from TradeIndia with your User ID, Profile ID and key.",
        plug_and_play="Paste three values",
        methods=("api_key",),
        stage="next",
        india=True,
        repeat_default="open_lead",
        note="We are confirming TradeIndia's API terms with them before switching this on.",
    ),
    *(
        Plugin(
            key=key,
            name=name,
            category="Marketplaces",
            summary=summary,
            plug_and_play="Email / forward",
            methods=("guided_email",),
            stage="next",
            india=True,
            repeat_default="open_lead",
            note="Where the portal offers a push, its staff set it up; otherwise you forward its "
            "enquiry emails to a Janus address and Janus reads them.",
        )
        for key, name, summary in (
            ("exportersindia", "ExportersIndia", "Export enquiries from ExportersIndia."),
            ("sulekha", "Sulekha", "Service enquiries from Sulekha."),
            ("99acres", "99acres", "Property buyer and tenant enquiries from 99acres."),
            ("magicbricks", "MagicBricks", "Property enquiries from MagicBricks."),
            ("housing", "Housing.com", "Property enquiries from Housing.com."),
            ("shiksha", "Shiksha", "Student enquiries from Shiksha."),
            ("collegedekho", "CollegeDekho", "Student enquiries from CollegeDekho."),
        )
    ),
)
