"""Online stores: an order or a new customer becomes a lead (plugins/providers/stores.py)."""

from janus_api.plugins.catalog import FormField, Plugin

NOTE = (
    "Janus keeps the customer's contact details, what was ordered and the total. An order with "
    "no phone and no email is skipped, and a repeat order is added to the customer's open lead."
)

PLUGINS = (
    Plugin(
        key="shopify",
        name="Shopify",
        category="Commerce",
        summary="New orders and customers from your Shopify store, as leads.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="built",
        endpoint="webhook",
        preset="shopify",
        repeat_default="open_lead",
        fields=(FormField("label", "Store name", placeholder="Shopify – main store"),),
        steps=(
            "In Shopify, open Settings → Notifications → Webhooks and choose Create webhook.",
            "Event: Order creation. Format: JSON. URL: the one below. Save. Do the same for "
            "Customer creation if you want sign-ups too.",
            "Copy the signing key Shopify shows on that page and paste it here.",
        ),
        note=NOTE,
        docs_url="https://help.shopify.com/en/manual/fulfillment/setup/notifications/webhooks",
    ),
    Plugin(
        key="woocommerce",
        name="WooCommerce",
        category="Commerce",
        summary="New orders and customers from your WordPress store, as leads.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="built",
        endpoint="webhook",
        preset="woocommerce",
        repeat_default="open_lead",
        fields=(FormField("label", "Store name", placeholder="WooCommerce – main store"),),
        steps=(
            "In WordPress, open WooCommerce → Settings → Advanced → Webhooks → Add webhook.",
            "Status: Active. Topic: Order created. Delivery URL: the one below. Secret: the "
            "secret below. API version: the newest. Save.",
            "Add a second webhook with the topic Customer created if you want sign-ups too.",
        ),
        note=NOTE,
        docs_url="https://woocommerce.com/document/webhooks/",
    ),
)
