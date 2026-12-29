"""Payment gateways: a payment is recorded on the invoice it names (plugins/providers/payments.py).

They feed the company's books, not a CRM: no route, so nothing to switch on in Lead Sources.
"""

from janus_api.plugins.catalog import FormField, Plugin

LABEL = (FormField("label", "Name", placeholder="Main account"),)
NOTE = (
    "Only a payment that carries one invoice number is recorded, never a guess by amount or name; "
    "the rest wait in the sync log. Refunds and the gateway's fees are not recorded. "
    "Test-mode payments are recorded like real ones, so use a test company to try it."
)

PLUGINS = (
    Plugin(
        key="razorpay",
        name="Razorpay",
        category="Finance",
        summary="Payments from Razorpay, recorded on the invoice they are for.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="built",
        india=True,
        workspaces=(),
        endpoint="webhook",
        preset="razorpay",
        routable=False,
        fields=LABEL,
        steps=(
            "In the Razorpay Dashboard, open Account & Settings → Webhooks → Add new webhook.",
            "Webhook URL and Secret: the ones below. Active event: payment.captured. Save.",
            "Put the invoice number in the payment link's description or notes. That is how "
            "Janus knows which invoice was paid.",
        ),
        note=NOTE,
        docs_url="https://razorpay.com/docs/webhooks/",
    ),
    Plugin(
        key="cashfree",
        name="Cashfree",
        category="Finance",
        summary="Payments from Cashfree, recorded on the invoice they are for.",
        plug_and_play="Paste URL",
        methods=("webhook_url",),
        stage="built",
        india=True,
        workspaces=(),
        endpoint="webhook",
        preset="cashfree",
        routable=False,
        fields=LABEL,
        steps=(
            "In the Cashfree dashboard, open Developers → Webhooks → Add webhook endpoint, "
            "paste the URL below and choose the event success payment.",
            "Copy the client secret (Developers → API Keys) of the same account and paste it "
            "here: Cashfree signs its webhooks with it.",
            "Use the invoice number as the order id (write - instead of /) or put it in the "
            "order note. That is how Janus knows which invoice was paid.",
        ),
        note=NOTE,
        docs_url="https://www.cashfree.com/docs/api-reference/payments/latest/payments/webhooks",
    ),
)
