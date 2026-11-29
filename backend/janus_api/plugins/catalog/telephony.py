"""Cloud telephony: calls from new numbers become leads; every call is logged on the customer
with its duration and recording. None of these providers lets Janus register its webhook through
an API (Exotel, MyOperator and Smartflo are set in their dashboards; Ozonetel per campaign;
Knowlarity by its support team), so Janus shows the exact URL and where to paste it."""

from janus_api.plugins.catalog import FormField, Plugin

LABEL = (FormField("label", "Name", placeholder="Sales line – Delhi"),)
AFTER = (
    "After connecting, choose which calls make a lead for a new number: every incoming call, "
    "only missed calls, or outgoing calls too."
)

PLUGINS = (
    Plugin(
        key="exotel",
        name="Exotel",
        category="Telephony",
        summary="Incoming and missed calls on your ExoPhone, with duration, agent and recording.",
        plug_and_play="Paste URL + keys",
        methods=("webhook_url",),
        stage="built",
        india=True,
        endpoint="webhook",
        preset="exotel",
        fields=LABEL,
        steps=(
            "In Exotel App Bazaar, open the inbound flow and add a Passthru applet after the "
            "Connect (or Voicemail) applet.",
            "Paste the URL below into the Passthru applet and tick 'Make Passthru Async'. "
            "Exotel cannot send headers, so the token is part of the URL.",
            "Optional but recommended: add your API key, API token and Account SID (Exotel → "
            "Settings → API) so Janus also reads the call log every ten minutes and catches any "
            "call the flow missed.",
            AFTER,
        ),
        note="Exotel recordings open only for people signed in to Exotel (or allowed IPs).",
        docs_url="https://support.exotel.com/support/solutions/articles/48283-working-with-passthru-applet",
    ),
    Plugin(
        key="myoperator",
        name="MyOperator",
        category="Telephony",
        summary="MyOperator call-ended events, with the agent who took the call.",
        plug_and_play="Paste URL + header",
        methods=("webhook_url",),
        stage="built",
        india=True,
        endpoint="webhook",
        preset="myoperator",
        fields=LABEL,
        steps=(
            "In MyOperator: Admin Panel → APIs & Webhooks → Webhooks → v2 → Add webhook.",
            "Paste the URL below; choose the events Call ended (call.end) and Call summary "
            "(call.summary, which names the agent).",
            "Authentication: API Key in a header named X-Janus-Token with the token below.",
            AFTER,
        ),
        note="MyOperator sends the recording's file name, not a link; Janus keeps it on the lead.",
        docs_url="https://support.myoperator.com/portal/en/kb/articles/how-do-i-configure-and-manage-webhook-in-myoperator",
    ),
    Plugin(
        key="tata_tele",
        name="Tata Smartflo",
        category="Telephony",
        summary="Tata Tele Business Smartflo calls (missed or answered), agent and recording.",
        plug_and_play="Paste URL + token",
        methods=("webhook_url",),
        stage="built",
        india=True,
        endpoint="webhook",
        preset="tata_tele",
        fields=LABEL,
        steps=(
            "In Smartflo: API Connect → Webhook → Add Webhook (ask Smartflo support to enable "
            "webhooks if the menu is missing). Trigger: Call hangup (Missed or Answered); call "
            "type Inbound; method POST; content type JSON; paste the URL below.",
            "Body: event_id=$call_id, phone=$customer_number_with_prefix, direction=$direction, "
            "call_status=$call_status, duration=$duration, recording_url=$recording_url, "
            "agent_number=$answered_agent_number, agent_name=$answered_agent_name, "
            "did_number=$call_to_number, start_stamp=$start_stamp.",
            "Custom header: janus_token with the token below (Smartflo adds it to the body).",
            "Optional: add a Smartflo API token (API Connect → API Tokens) so Janus also reads "
            "the call records every ten minutes. Tokens expire; Janus warns when it stops working.",
            AFTER,
        ),
        docs_url="https://docs.smartflo.tatatelebusiness.com/docs/webhook",
    ),
    Plugin(
        key="knowlarity",
        name="Knowlarity",
        category="Telephony",
        summary="Knowlarity call records (CDR) after each call.",
        plug_and_play="Send one URL",
        methods=("webhook_url",),
        stage="built",
        india=True,
        endpoint="webhook",
        preset="knowlarity",
        fields=LABEL,
        steps=(
            "Knowlarity's documentation has no self-serve webhook. Send the URL below to your "
            "Knowlarity account manager and ask them to post each call's CDR (JSON or form) "
            "to it.",
            "The token is part of the URL because Knowlarity cannot add headers.",
            AFTER,
        ),
        note="Built from Knowlarity's CDR field names (caller_id, Call_Type, call_duration, "
        "resource_url, agent_number); Janus reads both their streaming and call-log names, and "
        "keeps any call it cannot read in the sync log for a retry.",
        docs_url="https://developer.knowlarity.com/",
    ),
    Plugin(
        key="ozonetel",
        name="Ozonetel",
        category="Telephony",
        summary="Ozonetel CloudAgent call details pushed after each call, with the recording.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="built",
        india=True,
        endpoint="webhook",
        preset="ozonetel",
        fields=LABEL,
        steps=(
            "In CloudAgent, open the campaign → URL to Push, and paste the URL below (or set it "
            "once for every campaign in Admin Settings → System Settings → Callback URL).",
            "The token is part of the URL because Ozonetel cannot add headers.",
            AFTER,
        ),
        docs_url="https://docs.ozonetel.com/docs/callback-url-config",
    ),
)
