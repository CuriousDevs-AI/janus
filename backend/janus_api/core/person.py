"""One person as stored text names them, for an erasure (privacy/service) to find and take out.

Every module that keeps a copy of a customer's details in free text clears it with these rules, so
a name, email or phone is recognised the same way everywhere.
"""

import re
from dataclasses import dataclass, field
from functools import cached_property

from janus_api.core.phones import typed_forms

ERASED = "[erased]"


@dataclass(frozen=True)
class Person:
    """A customer and the records merged into them: every id, name, email and phone they had."""

    id: int
    ids: frozenset[int]
    names: tuple[str, ...] = ()
    emails: tuple[str, ...] = ()
    phones: tuple[str, ...] = ()
    # Names another current customer has too: alone, such a name does not say it is this person.
    shared: frozenset[str] = field(default=frozenset())

    @cached_property
    def said(self) -> frozenset[str]:
        """Their names and emails as a whole text is compared: trimmed, in lower case."""
        return frozenset(v.strip().lower() for v in (*self.names, *self.emails) if v.strip())

    @cached_property
    def dialled(self) -> frozenset[str]:
        """Their phones as digits, each way they are typed."""
        return frozenset(form for phone in self.phones for form in typed_forms(phone))

    def only(self, text: object) -> bool:
        """Whether the whole text names this person and no other current customer."""
        if not isinstance(text, str) or not text.strip():
            return False
        said = text.strip().lower()
        if said in self.said:
            return said not in self.shared
        return bool(re.fullmatch(PHONE_TEXT, said)) and re.sub(r"\D", "", said) in self.dialled

    def scrub(self, text: str, *also: str | None) -> str:
        """The text without their names (whole, or any word of one of 3+ letters), emails and
        phones (with or without the country code, spaced or not), nor the texts in `also`."""
        parts = [re.escape(v.strip()) for v in (*self.names, *self.emails) if v.strip()]
        parts += [re.escape(w) for name in self.names for w in name.split() if len(w) >= 3]
        parts += [re.escape(v.strip()) for v in also if v and len(v.strip()) >= 3]
        for phone in self.phones:
            digits = re.sub(r"\D", "", phone)
            code, number = digits[:-10], digits[-10:]
            if number:
                prefix = rf"(?:(?:\+|00)?{code}[\s.-]?|0)?" if code else ""
                parts.append(prefix + r"[\s.()-]{0,2}".join(number))
        if not parts:
            return text
        parts.sort(key=len, reverse=True)
        return re.sub(rf"(?<!\w)(?:{'|'.join(parts)})(?!\w)", ERASED, text, flags=re.IGNORECASE)


# A text that is only a phone number, however it is spaced (also a PostgreSQL pattern).
PHONE_TEXT = r"[+(]{0,2}[0-9][0-9 ().-]+"
