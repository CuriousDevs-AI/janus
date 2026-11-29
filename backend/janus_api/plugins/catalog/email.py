"""Email inboxes, filed in Chats like a WhatsApp number."""

from janus_api.plugins.catalog import Plugin

PLUGINS = (
    Plugin(
        key="email_inbox",
        name="Email inbox",
        category="Email",
        summary="sales@ or enquiries@ in Chats: forward it to Janus, reply through your own SMTP.",
        plug_and_play="Set a forward",
        methods=("number",),
        stage="built",
        endpoint="oauth",
        single_route=True,
        steps=(
            "Give the address and your mail server's SMTP details for replies.",
            "Set a forward from that mailbox to the Janus address shown after connecting.",
        ),
        note="Signing in with Microsoft 365 comes next; Gmail sign-in after Google's security "
        "review of Janus.",
    ),
)
