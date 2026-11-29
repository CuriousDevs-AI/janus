"""Ad platforms' lead forms."""

from janus_api.plugins.catalog import FormField, Plugin, Requirement, meta_leads_app

PLUGINS = (
    Plugin(
        key="meta_lead_ads",
        name="Meta Lead Ads",
        category="Ads",
        summary="Facebook and Instagram Instant Forms from every Page and ad account you pick.",
        plug_and_play="Click and pick",
        methods=("oauth",),
        stage="built",
        india=False,
        endpoint="webhook",
        preset="meta_lead_ads",
        repeat_default="open_lead",
        steps=(
            "Connect with Facebook and pick the business and Pages to share with Janus.",
            "Choose which Pages (and, if you like, which forms) send leads. Janus subscribes to "
            "each Page and brings in the last 90 days (Meta keeps leads for 90 days).",
            "If a Page uses Leads Access in Meta Business Suite, give Janus access there.",
        ),
        note="Several Facebook logins and many Pages are fine. In Lead Sources, a route can take "
        "only some forms (filter on form_id or form_name).",
        docs_url="https://www.facebook.com/business/help/1440176552713521",
        requirements=(Requirement("oauth", meta_leads_app),),
    ),
    Plugin(
        key="google_ads",
        name="Google Ads lead forms",
        category="Ads",
        summary="Leads from Google Ads lead form extensions, one connection per form.",
        plug_and_play="Paste per form",
        methods=("webhook_url",),
        stage="built",
        endpoint="webhook",
        preset="google_ads_lead_form",
        repeat_default="open_lead",
        fields=(FormField("label", "Name", placeholder="Google Ads – Diwali campaign"),),
        steps=(
            "In Google Ads, open the lead form asset and choose Export leads → Webhook.",
            "Paste the webhook URL below, and the key below as the Google Key.",
            "Click Send test data: Google's test lead is acknowledged without creating a lead.",
        ),
        docs_url="https://developers.google.com/google-ads/webhook/docs/implementation",
    ),
    Plugin(
        key="linkedin_lead_gen",
        name="LinkedIn Lead Gen Forms",
        category="Ads",
        summary="Lead Gen Form submissions from LinkedIn campaigns.",
        plug_and_play="Later",
        methods=("oauth",),
        stage="later",
        note="After LinkedIn grants Janus Lead Sync access.",
    ),
)
