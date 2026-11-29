"""Website forms and sheets."""

from janus_api.plugins.catalog import FormField, Plugin

PLUGINS = (
    Plugin(
        key="website_form",
        name="Website forms",
        category="Forms & sheets",
        summary="An enquiry form on your website: each submission is a lead in seconds.",
        plug_and_play="Copy snippet",
        methods=("embed",),
        stage="built",
        endpoint="embed",
        fields=(
            FormField("label", "Name", placeholder="Website – contact page"),
            FormField(
                "origins",
                "Website addresses allowed to send",
                kind="origins",
                help="One per line, like https://www.example.in. Other sites are refused.",
                placeholder="https://www.example.in",
            ),
        ),
        steps=(
            "Paste the snippet where the form should appear on your site.",
            "Janus forms you build in CRM & Sales → Lead Sources → Web forms show here too.",
        ),
    ),
    Plugin(
        key="google_sheets",
        name="Google Sheets",
        category="Forms & sheets",
        summary="New rows in a sheet you pick become leads every few minutes.",
        plug_and_play="Pick a sheet",
        methods=("oauth",),
        stage="next",
        note="Sign in with Google and pick one file (Janus asks only for that file). Waiting on "
        "Google's verification of Janus.",
    ),
    Plugin(
        key="typeform",
        name="Typeform",
        category="Forms & sheets",
        summary="Typeform responses as leads; Janus registers the webhook for you.",
        plug_and_play="Click",
        methods=("oauth",),
        stage="next",
    ),
    Plugin(
        key="google_forms",
        name="Google Forms",
        category="Forms & sheets",
        summary="Google Forms responses, through the sheet the form writes to.",
        plug_and_play="Pick a sheet",
        methods=("oauth",),
        stage="next",
        note="Arrives with Google Sheets.",
    ),
)
