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
        fields=(FormField("label", "Name of this form", placeholder="Google Ads – Diwali form"),),
        steps=(
            "Connect once per lead form: each form gets its own URL and key, its own health and "
            "its own CRM switches (name it after the form).",
            "In Google Ads open Assets → Lead forms, open the form, and under Lead delivery "
            "choose Webhook integration (Export leads from Google Ads).",
            "Paste the webhook URL Janus shows into Webhook URL, and the key into Key.",
            "Click Send test data. Google marks it as a test (is_test), so Janus answers OK "
            "without making a lead; the form's health turns green with the first real lead.",
            "Answers to your own questions (budget, city, course…) are kept in the lead's "
            "requirement. Leads arrive in seconds; one sent twice is still one lead (lead_id).",
        ),
        note="Leads already in Google Ads from before can be downloaded as CSV there and brought "
        "in with Spreadsheet import. Reading leads through the Google Ads API comes later: it "
        "needs Google to grant Janus a developer token.",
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
