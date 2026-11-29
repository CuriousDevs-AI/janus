"""Bring your data: the guided importer (files) and CRM migrations (Zoho CRM, HubSpot, LeadSquared).

Every import, whichever way it arrives, becomes "parts" (one per object: companies, customers,
leads, deals, activities) of rows in small staged chunks. The same mapping, owner and stage maps,
dry-run preview, background import with progress, error report and undo apply to all of them.
"""
