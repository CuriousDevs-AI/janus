"""Cloud telephony: calls from new numbers become leads, with the recording."""

from janus_api.plugins.catalog import FormField, Plugin

LABEL = (FormField("label", "Name", placeholder="Sales line – Delhi"),)

PLUGINS = (
    Plugin(
        key="exotel",
        name="Exotel",
        category="Telephony",
        summary="Inbound and missed calls on your Exotel number, with the recording.",
        plug_and_play="Paste key + URL",
        methods=("webhook_url",),
        stage="built",
        india=True,
        endpoint="webhook",
        preset="exotel",
        fields=LABEL,
        steps=(
            "In the Exotel App Bazaar flow, add a Passthru applet after Connect or Voicemail.",
            "Paste the URL below (Exotel cannot send headers, so the token is part of it).",
            "Use it on inbound flows only, once per call.",
        ),
        docs_url="https://support.exotel.com/support/solutions/articles/48283-working-with-passthru-applet",
    ),
    Plugin(
        key="myoperator",
        name="MyOperator",
        category="Telephony",
        summary="MyOperator call-ended events for incoming calls, recording kept as a reference.",
        plug_and_play="Paste key + URL",
        methods=("webhook_url",),
        stage="built",
        india=True,
        endpoint="webhook",
        preset="myoperator",
        fields=LABEL,
        steps=(
            "In MyOperator, add a Webhook v2 for Call Ended (call.end).",
            "Paste the URL below and add the header X-Janus-Token with the token below.",
        ),
        docs_url="https://support.myoperator.com/portal/en/kb/articles/what-is-the-exact-payload-structure-for-every-myoperator-webhook-v2-event",
    ),
    Plugin(
        key="tata_tele",
        name="Tata Smartflo",
        category="Telephony",
        summary="Tata Tele Business Smartflo call hang-up events (missed or answered).",
        plug_and_play="Paste key + URL",
        methods=("webhook_url",),
        stage="built",
        india=True,
        endpoint="webhook",
        preset="tata_tele",
        fields=LABEL,
        steps=(
            "In Smartflo, add an inbound Call hangup JSON webhook to the URL below.",
            "Send event_id=$call_id, phone=$customer_number_with_prefix, "
            "recording_url=$recording_url and direction=$direction.",
            "Add the header X-Janus-Token with the token below.",
        ),
        docs_url="https://docs.smartflo.tatatelebusiness.com/docs/webhook",
    ),
    Plugin(
        key="knowlarity",
        name="Knowlarity",
        category="Telephony",
        summary="Knowlarity incoming-call records (CDR) after each call.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="built",
        india=True,
        endpoint="webhook",
        preset="knowlarity",
        fields=LABEL,
        steps=(
            "Ask Knowlarity to post the CDR JSON for incoming calls to the URL below.",
            "The token is part of the URL because Knowlarity cannot add headers.",
        ),
        docs_url="https://developer.knowlarity.com/",
    ),
    Plugin(
        key="ozonetel",
        name="Ozonetel",
        category="Telephony",
        summary="Ozonetel CloudAgent call details for new callers.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="next",
        india=True,
    ),
)
