"""Why an event failed or what became of it, in words an admin can act on."""

REASONS = {
    "invalid_phone": "The phone number is not a valid number.",
    "invalid_email": "The email address is not valid.",
    "missing_contact_identity": "The enquiry had no phone number or email.",
    "contact_identity_conflict": "Its phone and email belong to two different customers; "
    "merge them in Customers, then retry.",
    "invalid_contact_fields": "A field was too long or not text.",
    "invalid_field_type": "A mapped field was not text; check the field mapping.",
    "invalid_google_columns": "Google sent the form in a shape Janus did not expect.",
    "unknown_owner": "The owner email in the row is not an active member of this company.",
    "processing_failed": "Janus could not process it after five tries.",
    "whatsapp_phone_required": "The message had no sender number.",
    "email_sender_required": "The email had no sender address.",
    "invalid_whatsapp_message": "The provider sent a message Janus could not read.",
    "invalid_whatsapp_timestamp": "The provider sent a message with a broken time.",
    "whatsapp_message_id_conflict": "The provider sent the same message id twice with "
    "different content.",
    "whatsapp_recipient_conflict": "A delivery update named a different customer.",
    "invalid_meta_lead": "Meta sent a lead Janus could not read.",
    "meta_page_missing": "The Page this lead came from is no longer connected; connect it "
    "again in Plugins → Meta Lead Ads, then retry.",
    "meta_lead_access": "Meta did not let Janus read this lead: give Janus lead access in Meta "
    "Business Suite → Settings → Leads access, then retry.",
    "meta_sign_in_expired": "The Facebook sign-in expired or was removed: connect Meta again in "
    "Plugins, then retry.",
    "meta_lead_gone": "Meta no longer has this lead (Meta keeps leads for 90 days).",
    "payment_names_several": "The payment names more than one invoice; record it on the right one "
    "in Finance.",
    "payment_currency": "The payment is not in rupees; record it by hand in Finance.",
    "payment_period_locked": "The payment's date is in a locked period: ask the owner to reopen "
    "it, then retry.",
    "payment_over_due": "The payment is more than is still due on its invoice; check the invoice "
    "in Finance, then retry.",
}

RESULTS = {
    "new_profile": "New lead, new customer",
    "merged": "New lead for a known customer",
    "added_to_lead": "Added to the customer's open lead",
    "not_routed": "Not switched on in any CRM when it arrived",
    "delivery_update": "Delivery update",
    "reaction": "Reaction",
    "call_logged": "Call logged on the customer",
    "call_skipped": "Call not filed: not a customer, and this account makes no lead of it",
    "call_agent_noted": "Agent noted on the call",
    "echo": "Reply sent from Meta's own inbox",
    "duplicate": "Already in Janus",
    "payment_recorded": "Payment recorded on the invoice",
    "payment_unmatched": "Payment names no invoice in Janus: record it in Finance, or make the "
    "invoice and retry",
    "ignored": "Not part of a chat in Janus",
}


def reason(code: str | None) -> str | None:
    if not code:
        return None
    return REASONS.get(code, f"Could not be processed ({code.replace('_', ' ')}).")


def summary(status: str, result: str | None, code: str | None) -> str:
    if status == "pending":
        return "Waiting to be processed"
    if status == "failed":
        return reason(code) or "Failed"
    if result is None:
        return "Filed"
    return RESULTS.get(result, result.replace("_", " ").capitalize())
