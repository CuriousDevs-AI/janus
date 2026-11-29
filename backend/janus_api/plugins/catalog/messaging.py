"""Chat channels. A number files every conversation in one CRM."""

from janus_api.plugins.catalog import Plugin, Requirement, meta_app

PLUGINS = (
    Plugin(
        key="whatsapp",
        name="WhatsApp Business",
        category="Messaging",
        summary="Your WhatsApp numbers in Chats: every new customer becomes a lead with an owner.",
        plug_and_play="Click (Meta) / paste key",
        methods=("oauth", "number"),
        stage="built",
        india=True,
        endpoint="oauth",
        single_route=True,
        steps=(
            "Connect with Meta to keep using the WhatsApp Business app on the same phone, or "
            "paste the API key from Gupshup, WATI, AiSensy, Interakt, 360dialog or DoubleTick.",
            "Add as many numbers as you use; each one can feed a different CRM.",
        ),
        requirements=(Requirement("oauth", meta_app),),
    ),
    Plugin(
        key="instagram_dm",
        name="Instagram Direct",
        category="Messaging",
        summary="Instagram DMs answered from Chats, with the sender as a lead.",
        plug_and_play="Click",
        methods=("oauth",),
        stage="next",
        note="Uses the same Meta approval as Meta Lead Ads; switched on once Meta approves Janus.",
    ),
    Plugin(
        key="messenger",
        name="Facebook Messenger",
        category="Messaging",
        summary="Messages to your Facebook Page, answered from Chats.",
        plug_and_play="Click",
        methods=("oauth",),
        stage="next",
        note="Uses the same Meta approval as Meta Lead Ads; switched on once Meta approves Janus.",
    ),
)
