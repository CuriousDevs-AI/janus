"""Bring your data: spreadsheets and the CRMs people move from.

Every entry here opens the guided importer (backend janus_api/imports/): upload a file with a
saved column template for that system, or, for Zoho CRM, HubSpot and LeadSquared, connect the
account and pull leads, customers, companies, deals and activities directly. Nothing here is a
lead route, so none of these is switched on per CRM in Lead Sources (workspaces=()).
"""

from janus_api.core.config import Settings
from janus_api.plugins.catalog import Plugin, Requirement

STEPS_FILE = (
    "Upload a CSV or Excel file (up to 200,000 rows). Janus reads the columns, in English or "
    "Hindi, and suggests what each one is.",
    "Check the columns, who owns each record and how stages map; Janus runs a dry run first.",
    "Import runs in the background. Undo the whole import within 7 days if something is off.",
)


def _zoho(settings: Settings) -> str | None:
    if settings.zoho_client_id and settings.zoho_client_secret.get_secret_value():
        return None
    return (
        "Sign in with Zoho is waiting for Janus's Zoho app to be approved on this server. Until "
        "then, export from Zoho and import the files."
    )


def _hubspot(settings: Settings) -> str | None:
    if settings.hubspot_client_id and settings.hubspot_client_secret.get_secret_value():
        return None
    return (
        "Sign in with HubSpot is waiting for Janus's HubSpot app to be approved on this server. "
        "Until then, export from HubSpot and import the files."
    )


PLUGINS = (
    Plugin(
        key="csv_import",
        name="Spreadsheet / CSV / Excel",
        category="Bring your data",
        summary="Leads, customers, companies, deals and notes from any spreadsheet, with Hindi "
        "column names understood, duplicates merged and a dry run first.",
        plug_and_play="Upload",
        methods=("upload",),
        stage="built",
        india=True,
        workspaces=(),
        routable=False,
        steps=STEPS_FILE,
    ),
    Plugin(
        key="zoho_crm",
        name="Zoho CRM",
        category="Bring your data",
        summary="Move leads, contacts, accounts, deals, tasks, calls, meetings and notes from "
        "Zoho CRM, any data centre (zoho.in included).",
        plug_and_play="Sign in",
        methods=("oauth", "upload"),
        stage="built",
        india=True,
        workspaces=(),
        routable=False,
        note="Janus uses Zoho's Bulk Read API: each module costs 50 of your daily Zoho API "
        "credits per 200,000 records.",
        docs_url="https://www.zoho.com/crm/developer/docs/api/v8/bulk-read/overview.html",
        requirements=(Requirement("oauth", _zoho),),
    ),
    Plugin(
        key="hubspot",
        name="HubSpot",
        category="Bring your data",
        summary="Move contacts, companies, deals and notes from HubSpot, with owners, deal "
        "pipelines and associations.",
        plug_and_play="Sign in",
        methods=("oauth", "upload"),
        stage="built",
        workspaces=(),
        routable=False,
        note="Janus reads at most 100 requests every 10 seconds, inside HubSpot's limit for apps.",
        requirements=(Requirement("oauth", _hubspot),),
    ),
    Plugin(
        key="leadsquared",
        name="LeadSquared",
        category="Bring your data",
        summary="Move leads, opportunities and activities from LeadSquared with your own API keys.",
        plug_and_play="Paste two keys",
        methods=("api_key", "upload"),
        stage="built",
        india=True,
        workspaces=(),
        routable=False,
        note="Use an admin's Access Key and Secret Key (LeadSquared → Settings → API and "
        "Webhooks) and your region's API host.",
        docs_url="https://apidocs.leadsquared.com/authentication/",
    ),
    *(
        Plugin(
            key=key,
            name=name,
            category="Bring your data",
            summary=f"Your {name} export, read with a saved column template for {name}.",
            plug_and_play="Upload",
            methods=("upload",),
            stage="built",
            india=india,
            workspaces=(),
            routable=False,
            steps=STEPS_FILE,
        )
        for key, name, india in (
            ("salesforce", "Salesforce", False),
            ("pipedrive", "Pipedrive", False),
            ("freshsales", "Freshsales", True),
            ("bitrix24", "Bitrix24", False),
            ("kylas", "Kylas", True),
            ("telecrm", "TeleCRM", True),
            ("meritto", "Meritto (NoPaperForms)", True),
            ("tally_ledgers", "Tally party ledgers", True),
        )
    ),
)
