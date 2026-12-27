"""Channel-specific validators matching official rules (Meta for WhatsApp, RFC for email).

The same validator runs on save, before submit, and in the API. Each error
includes the exact rule so the user knows what to fix.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

WA_NAME_PATTERN = re.compile(r"^[a-z0-9_]{1,512}$")
WA_PROMO_KEYWORDS = re.compile(
    r"\b(buy|discount|offer|sale|free|promo|deal|coupon|cashback|limited.?time)\b", re.I
)


@dataclass
class ValidationResult:
    valid: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def validate_whatsapp(data: dict[str, Any]) -> ValidationResult:
    r = ValidationResult()
    name = data.get("name", "")
    category = data.get("category", "")
    language = data.get("language", "")
    components = data.get("components") or {}
    parameter_format = data.get("parameter_format", "positional")
    parameters = data.get("parameters", [])

    if not name:
        r.errors.append("Template name is required.")
    elif not WA_NAME_PATTERN.match(name):
        r.errors.append(
            "Name must be lowercase letters, digits and underscores only, up to 512 characters. "
            "Meta rejects names with spaces, uppercase or special characters."
        )

    if not category:
        r.errors.append("Category is required (marketing, utility, authentication).")
    elif category not in ("marketing", "utility", "authentication"):
        r.errors.append("Category must be marketing, utility or authentication.")

    if not language:
        r.errors.append("Language is required for WhatsApp templates.")

    body = components.get("body", "")
    if not body or not body.strip():
        r.errors.append("Template body is required.")
    elif len(body) > 1024:
        r.errors.append(f"Body exceeds 1024 characters ({len(body)}).")

    header = components.get("header", {})
    if isinstance(header, dict):
        htype = header.get("type", "none")
        if htype == "text":
            htext = header.get("text", "")
            if len(htext) > 60:
                r.errors.append("Header text exceeds 60 characters.")
            header_vars = re.findall(r"\{\{(\d+)\}\}", htext)
            if len(header_vars) > 1:
                r.errors.append("A text header supports at most 1 variable.")
        elif htype in ("image", "video", "document"):
            if not header.get("sample_url") and not header.get("sample_handle"):
                r.errors.append(f"A {htype} header requires a sample media file.")

    footer = components.get("footer", "")
    if isinstance(footer, str) and len(footer) > 60:
        r.errors.append("Footer exceeds 60 characters.")

    buttons = components.get("buttons", [])
    if not isinstance(buttons, list):
        buttons = []

    if len(buttons) > 10:
        r.errors.append("Maximum 10 buttons allowed.")

    quick_replies = [b for b in buttons if b.get("type") == "quick_reply"]
    url_buttons = [b for b in buttons if b.get("type") == "url"]
    phone_buttons = [b for b in buttons if b.get("type") == "phone_number"]
    copy_code = [b for b in buttons if b.get("type") == "copy_code"]
    otp_buttons = [b for b in buttons if b.get("type") == "otp"]

    if len(quick_replies) > 10:
        r.errors.append("Maximum 10 quick reply buttons.")
    if len(url_buttons) > 2:
        r.errors.append("Maximum 2 URL buttons.")
    if len(phone_buttons) > 1:
        r.errors.append("Maximum 1 phone number button.")

    for b in buttons:
        btn_text = b.get("text", "")
        if btn_text and len(btn_text) > 25:
            r.errors.append(f"Button text exceeds 25 characters: '{btn_text[:20]}...'")

    if category == "authentication":
        _validate_auth_template(r, components, buttons, body, copy_code, otp_buttons)

    if parameter_format == "positional":
        positions = sorted({int(n) for n in re.findall(r"\{\{(\d+)\}\}", body)})
        if positions and positions != list(range(1, len(positions) + 1)):
            r.errors.append("Variables must be sequential: {{1}}, {{2}}, etc.")
        if len(positions) > 20:
            r.errors.append("Maximum 20 variables allowed in body.")
        expected = len(positions)
        provided = len([p for p in parameters if not p.get("param_name", "").startswith("header_")])
        if provided and provided != expected:
            r.warnings.append(
                f"Body has {expected} variable(s) but {provided} parameter(s) are defined."
            )
    else:
        named_vars = re.findall(r"\{\{([a-z_]+)\}\}", body)
        for vname in named_vars:
            if "." in vname:
                r.errors.append(
                    f"Named parameter '{vname}' contains a dot. "
                    "Meta named parameters use underscores only "
                    "(e.g. first_name, not contact.first_name)."
                )

    for param in parameters:
        if not param.get("sample_value"):
            r.errors.append(
                "Sample value is required for parameter "
                f"'{param.get('param_name', param.get('position', '?'))}'."
                " Meta requires sample values for every variable."
            )

    if body and not body[0].isalpha():
        r.warnings.append("Body should start with text, not a variable or special character.")

    r.valid = len(r.errors) == 0
    return r


def _validate_auth_template(
    r: ValidationResult,
    components: dict[str, Any],
    buttons: list[dict[str, Any]],
    body: str,
    copy_code: list[dict[str, Any]],
    otp_buttons: list[dict[str, Any]],
) -> None:
    if WA_PROMO_KEYWORDS.search(body):
        r.errors.append(
            "Authentication templates must not contain promotional content. "
            "Remove marketing language from the body."
        )
    if not copy_code and not otp_buttons:
        r.errors.append("Authentication templates require a copy-code or OTP button.")
    footer = components.get("footer", "")
    if isinstance(footer, str) and footer:
        expire_match = re.search(r"(\d+)", footer)
        if expire_match:
            minutes = int(expire_match.group(1))
            if not 1 <= minutes <= 90:
                r.errors.append("Code expiry must be between 1 and 90 minutes.")


def validate_email(data: dict[str, Any]) -> ValidationResult:
    r = ValidationResult()

    subject = data.get("subject", "")
    if not subject or not subject.strip():
        r.errors.append("Email subject is required.")

    body_html = data.get("bodyHtml", "")
    if not body_html or not body_html.strip():
        r.errors.append("Email body is required.")
    if len(body_html) > 100_000:
        r.errors.append("Email body exceeds 100,000 characters.")

    category = data.get("category", "")
    is_marketing = category in ("marketing", "promotional", "newsletter")

    if is_marketing:
        if "{{unsubscribe_url}}" not in body_html and "unsubscribe" not in body_html.lower():
            r.errors.append(
                "Marketing emails require an unsubscribe link. "
                "Add {{unsubscribe_url}} or an unsubscribe section to the body."
            )
        if "{{company_address}}" not in body_html:
            r.warnings.append(
                "Marketing emails should include the company physical address "
                "({{company_address}})."
            )

    body_text = data.get("bodyText", "")
    if body_html and not body_text:
        r.warnings.append(
            "No plain-text version. A plain-text part improves deliverability and accessibility."
        )

    sender_email = data.get("senderEmail", "")
    if sender_email and not re.match(r"^[^@]+@[^@]+\.[^@]+$", sender_email):
        r.errors.append("Sender email format is invalid.")

    r.valid = len(r.errors) == 0
    return r


def validate_template(channel: str, data: dict[str, Any]) -> ValidationResult:
    if channel == "whatsapp":
        return validate_whatsapp(data)
    elif channel == "email":
        return validate_email(data)
    return ValidationResult()
