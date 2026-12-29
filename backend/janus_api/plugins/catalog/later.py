"""Plugins for workspaces that do not use plugins yet: listed so the catalogue is honest about
what is planned, never connectable."""

from janus_api.plugins.catalog import Category, Plugin

ENTRIES: tuple[tuple[str, str, Category, str, bool], ...] = (
    ("tally", "Tally", "Finance", "Vouchers and ledgers through a small desktop agent.", True),
    ("zoho_books", "Zoho Books", "Finance", "Invoices and payments both ways.", True),
    ("bank_statements", "Bank statements", "Finance", "Statement files for reconciliation.", True),
    ("amazon_seller", "Amazon Seller", "Commerce", "Orders from Amazon.in.", True),
)

PLUGINS = tuple(
    Plugin(
        key=key,
        name=name,
        category=category,
        summary=summary,
        plug_and_play="Later",
        methods=("oauth",),
        stage="later",
        india=india,
        workspaces=(),
    )
    for key, name, category, summary, india in ENTRIES
)
