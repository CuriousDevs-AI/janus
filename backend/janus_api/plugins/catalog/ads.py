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
