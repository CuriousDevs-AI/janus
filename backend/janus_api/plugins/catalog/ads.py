"""Ad platforms' lead forms."""

from janus_api.plugins.catalog import FormField, Plugin

PLUGINS = (
    Plugin(
        key="meta_lead_ads",
        name="Meta Lead Ads",
        category="Ads",
        summary="Facebook and Instagram Instant Forms from every Page and ad account you pick.",
        plug_and_play="Click and pick",
        methods=("oauth",),
        stage="next",
        repeat_default="open_lead",
        note="Needs Meta to approve Janus (business verification and app review are under way). "
        "Then: sign in with Facebook, pick Pages and forms, and the last 90 days come in too. "
        "Today, send these leads through Zapier or Make.",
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
