"""Alerts in the team's chat (plugins/alerts.py), and each person's own calendar.

A calendar belongs to a person, not the company, so it is connected on My account → Calendar;
the catalogue only points there.
"""

from janus_api.core.config import Settings
from janus_api.plugins.catalog import FormField, Plugin, Requirement

ALERT_FIELDS = (
    FormField("label", "Channel", placeholder="#sales"),
    FormField(
        "url", "Webhook address", kind="secret", help="Kept encrypted and never shown again."
    ),
)
ALERT_NOTE = (
    "Alerts carry the customer's name and the deal, never a phone number or email address. Only "
    "what the person who connects it may see is sent."
)


def _google_calendar(settings: Settings) -> str | None:
    from janus_api.calendars.providers import configured

    return configured("google") and (
        "Waiting for Google approval. Until then, each person can use the calendar feed in "
        "My account → Calendar."
    )


def _outlook_calendar(settings: Settings) -> str | None:
    from janus_api.calendars.providers import configured

    return configured("microsoft") and (
        "Janus's Microsoft app is not set up on this server yet. Until then, each person can "
        "use the calendar feed in My account → Calendar."
    )


PLUGINS = (
    Plugin(
        key="slack",
        name="Slack",
        category="Productivity",
        summary="A message in a channel when a lead comes in, a deal is won and more.",
        plug_and_play="Paste once",
        methods=("webhook_url",),
        stage="built",
        workspaces=(),
        routable=False,
        fields=ALERT_FIELDS,
        steps=(
            "At api.slack.com/apps, create an app from scratch in your Slack workspace.",
            "Open Incoming Webhooks, switch it on, choose Add New Webhook to Workspace and pick "
            "the channel.",
            "Copy the webhook URL and paste it here. Janus sends a hello to check it.",
        ),
        note=ALERT_NOTE,
        docs_url="https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks",
    ),
    Plugin(
        key="microsoft_teams",
        name="Microsoft Teams",
        category="Productivity",
        summary="A message in a Teams channel when a lead comes in, a deal is won and more.",
        plug_and_play="Paste once",
        methods=("webhook_url",),
        stage="built",
        workspaces=(),
        routable=False,
        fields=ALERT_FIELDS,
        steps=(
            "In Teams, open the channel's … menu → Workflows.",
            "Choose “Post to a channel when a webhook request is received”, and add it to the "
            "channel.",
            "Copy the address it gives and paste it here. Janus sends a hello to check it.",
        ),
        note=ALERT_NOTE,
        docs_url="https://support.microsoft.com/en-us/office/create-incoming-webhooks-with-workflows-for-microsoft-teams-8ae491c7-0394-4861-ba59-055e33f75498",
    ),
    Plugin(
        key="google_calendar",
        name="Google Calendar",
        category="Productivity",
        summary="Each person's meetings and follow-ups, both ways.",
        plug_and_play="Sign in",
        methods=("oauth",),
        stage="built",
        workspaces=(),
        routable=False,
        page="/account/calendar",
        requirements=(Requirement("oauth", _google_calendar),),
    ),
    Plugin(
        key="outlook_calendar",
        name="Outlook Calendar",
        category="Productivity",
        summary="Each person's meetings and follow-ups, both ways.",
        plug_and_play="Sign in",
        methods=("oauth",),
        stage="built",
        workspaces=(),
        routable=False,
        page="/account/calendar",
        requirements=(Requirement("oauth", _outlook_calendar),),
    ),
)
