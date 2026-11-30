"""Email inboxes, filed in Chats like a WhatsApp number. One plugin, four ways in (the number
row's provider says which): forwarding, IMAP + SMTP, Microsoft 365 sign-in, Gmail sign-in."""

from janus_api.core.config import Settings
from janus_api.plugins.catalog import Plugin, Requirement


def signed_in_mail(settings: Settings) -> str | None:
    microsoft = bool(
        settings.microsoft_client_id and settings.microsoft_client_secret.get_secret_value()
    )
    google = bool(
        settings.google_client_id
        and settings.google_client_secret.get_secret_value()
        and settings.gmail_approved
    )
    if microsoft or google:
        return None
    return (
        "Signing in with Microsoft 365 or Gmail is waiting for Microsoft's and Google's approval "
        "of Janus. Forward the inbox or connect it by IMAP meanwhile."
    )


PLUGINS = (
    Plugin(
        key="email_inbox",
        name="Email inbox",
        category="Email",
        summary="sales@ or enquiries@ in Chats, with a lead and an owner for each new sender; "
        "replies go out from the same mailbox.",
        plug_and_play="Sign in or set a forward",
        methods=("number", "oauth"),
        stage="built",
        endpoint="oauth",
        single_route=True,
        steps=(
            "Microsoft 365 / Outlook or Gmail: sign in and allow Janus to read and send mail.",
            "Zoho Mail, cPanel and other hosts: give the IMAP and SMTP servers and the password "
            "(an app password if the mailbox has two-step sign-in).",
            "Or keep your mail where it is: forward it to the Janus address shown after "
            "connecting, and give the SMTP details for replies.",
        ),
        note="Janus reads the inbox every two minutes and never marks mail as read unless you "
        "choose to. Mail it already has is recognised by its Message-ID and filed once.",
        requirements=(Requirement("oauth", signed_in_mail),),
    ),
)
