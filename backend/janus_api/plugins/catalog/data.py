"""Bring your data: spreadsheets and the CRMs people move from."""

from janus_api.plugins.catalog import FormField, Plugin

PLUGINS = (
    Plugin(
        key="csv_import",
        name="Spreadsheet / CSV",
        category="Bring your data",
        summary="Leads from a CSV file, checked row by row, each row's result kept.",
        plug_and_play="Upload",
        methods=("upload",),
        stage="built",
        endpoint="csv",
        fields=(FormField("label", "Name", placeholder="Trade fair list – Nov"),),
        steps=(
            "Upload a CSV of up to 1,000 rows with a header row; map its columns once.",
            "Each row becomes a lead or shows why it could not.",
        ),
        note="The guided importer (Excel, Hindi headers, saved templates, undo a whole import, "
        "no row limit) comes next.",
    ),
    *(
        Plugin(
            key=key,
            name=name,
            category="Bring your data",
            summary=f"Move leads, contacts, companies, deals, notes and activities from {name}.",
            plug_and_play="Sign in",
            methods=("oauth", "api_key"),
            stage="next" if key == "zoho_crm" else "later",
            note=note,
        )
        for key, name, note in (
            ("zoho_crm", "Zoho CRM", "Zoho's India data centre (zoho.in) handled."),
            ("hubspot", "HubSpot", ""),
            ("leadsquared", "LeadSquared", ""),
        )
    ),
    *(
        Plugin(
            key=key,
            name=name,
            category="Bring your data",
            summary=f"Your {name} export, with a saved column template in the importer.",
            plug_and_play="Upload",
            methods=("upload",),
            stage="next",
            note="Until the template is ready, export to CSV and use Spreadsheet / CSV.",
        )
        for key, name in (
            ("salesforce", "Salesforce"),
            ("pipedrive", "Pipedrive"),
            ("freshsales", "Freshsales"),
            ("bitrix24", "Bitrix24"),
            ("kylas", "Kylas"),
            ("telecrm", "TeleCRM"),
            ("meritto", "Meritto (NoPaperForms)"),
        )
    ),
)
