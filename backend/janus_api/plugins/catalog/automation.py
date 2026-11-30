"""Automation tools and the universal fallbacks: anything not listed comes in through these."""

from janus_api.plugins.catalog import FormField, Plugin

LABEL = (FormField("label", "Name", placeholder="Zapier – Facebook leads"),)
HEADER_STEPS = (
    "Add a step that sends a POST request (Webhooks) with a JSON body to the URL below.",
    "Add the header X-Janus-Token with the token below.",
    "Send a stable event_id and the customer's name, phone or email, requirement, campaign.",
)

PLUGINS = (
    Plugin(
        key="zapier",
        name="Zapier",
        category="Automation tools",
        summary="Any of Zapier's apps (Facebook Lead Ads, Typeform, Calendly…) into the CRM.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="built",
        endpoint="webhook",
        preset="zapier",
        fields=LABEL,
        steps=HEADER_STEPS,
    ),
    Plugin(
        key="make",
        name="Make",
        category="Automation tools",
        summary="Make (Integromat) scenarios that end with a lead in Janus.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="built",
        endpoint="webhook",
        preset="make",
        fields=LABEL,
        steps=HEADER_STEPS,
    ),
    Plugin(
        key="pabbly",
        name="Pabbly Connect",
        category="Automation tools",
        summary="Pabbly Connect workflows, popular with Indian teams for its one-time pricing.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="built",
        india=True,
        endpoint="webhook",
        preset="pabbly",
        fields=LABEL,
        steps=HEADER_STEPS,
    ),
    Plugin(
        key="webhook",
        name="Webhook",
        category="Automation tools",
        summary="Your own system posts signed JSON; for developers and anything not listed.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="built",
        endpoint="webhook",
        preset="custom",
        fields=(FormField("label", "Name", placeholder="Our booking system"),),
        steps=(
            "POST JSON to the URL below with headers X-Janus-Timestamp, Idempotency-Key and "
            "X-Janus-Signature (HMAC-SHA256 of timestamp.key.body with the signing secret).",
        ),
    ),
    Plugin(
        key="rest_api",
        name="REST API key",
        category="Automation tools",
        summary="Your own app creates leads with a key that can do nothing else.",
        plug_and_play="Copy key",
        methods=("api_key",),
        stage="built",
        endpoint="api_key",
        fields=(FormField("label", "Name", placeholder="Mobile app"),),
        steps=(
            "POST JSON to the URL below with Authorization: Bearer <key> and an "
            "Idempotency-Key header.",
        ),
    ),
)
