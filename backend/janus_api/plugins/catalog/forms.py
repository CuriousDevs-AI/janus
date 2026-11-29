"""Website forms, sheets and form builders."""

from janus_api.plugins.catalog import FormField, Plugin, Requirement
from janus_api.plugins.providers import google_sheets, typeform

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
            "Janus forms you build in CRM & Sales → Lead Sources → Web forms show here too; "
            "their HTML works without JavaScript and can send visitors to your thank-you page.",
        ),
    ),
    Plugin(
        key="google_sheets",
        name="Google Sheets",
        category="Forms & sheets",
        summary="New rows in a sheet you pick become leads every few minutes.",
        plug_and_play="Pick a sheet",
        methods=("oauth",),
        stage="built",
        endpoint="oauth",
        repeat_default="open_lead",
        steps=(
            "Sign in with Google. Janus asks only for the files you pick, nothing else in "
            "your Drive.",
            "Pick the spreadsheet, then the tab. Janus finds the header row and guesses the "
            "columns (Naam, Mobile no, Shahar work too); fix any it got wrong.",
            "Choose whether rows already there come in too, or only rows added from now.",
            "Janus reads the sheet every 3 minutes. Each sheet is its own connection, so add "
            "another sheet from the same Google account without signing in again.",
        ),
        note="A row is recognised by its lead columns, so sorting the sheet or inserting rows "
        "never makes a lead twice; correcting a typo in an older row is not a new lead either.",
        docs_url="https://support.google.com/docs/answer/9330962",
        requirements=(Requirement("oauth", google_sheets.missing),),
    ),
    Plugin(
        key="typeform",
        name="Typeform",
        category="Forms & sheets",
        summary="Typeform responses as leads in seconds; Janus registers the webhook for you.",
        plug_and_play="Click and pick",
        methods=("oauth",),
        stage="built",
        endpoint="oauth",
        steps=(
            "Sign in with Typeform (tick EU data centre if your account stores responses in "
            "the EU).",
            "Choose the forms that send leads and match their questions to lead fields; the "
            "questions asking for email and phone are matched for you.",
            "Janus adds its own webhook to each form (signed, so nobody else can post to it) and "
            "brings in the last 30 days of responses.",
        ),
        note="Dropping a form, or disconnecting, removes Janus's webhook from it.",
        docs_url="https://www.typeform.com/help/a/webhooks-360029573471/",
        requirements=(Requirement("oauth", typeform.missing),),
    ),
    Plugin(
        key="google_forms",
        name="Google Forms",
        category="Forms & sheets",
        summary="Google Forms responses as leads, through the sheet the form writes to.",
        plug_and_play="Link a sheet",
        methods=("oauth",),
        stage="built",
        endpoint="oauth",
        repeat_default="open_lead",
        steps=(
            "In your Google Form open Responses and click Link to Sheets (a new sheet is fine).",
            "Sign in with Google here and pick that sheet. Its first row holds your questions; "
            "match them to lead fields.",
            "Each new response is a lead within about 3 minutes.",
        ),
        note="Why a sheet: Google's Forms API sends only a nudge through Google Cloud Pub/Sub "
        "that must be renewed every 7 days and asks for a wider permission. The linked sheet "
        "is Google's own, works with every form, and keeps a copy of every response.",
        docs_url="https://support.google.com/docs/answer/2917686",
        requirements=(Requirement("oauth", google_sheets.missing),),
    ),
)
