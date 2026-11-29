"""Words and passages: how a question becomes search terms, and how text becomes passages.

Customers write English, Hinglish (Roman) and Hindi (Devanagari), often in one message. Python's
`\\w` leaves out Devanagari vowel signs (matras), which cut "रिफंड" into pieces, so words are taken
with the Devanagari block included.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

# Letters, digits and the Devanagari block, without the danda (।, ॥) that ends a Hindi sentence.
WORD = re.compile(r"[\wऀ-ॣ०-ॿ]+", re.UNICODE)

# Words that say nothing about what is asked, in English, Hinglish and Hindi.
STOPWORDS = frozenset(
    """
    a an the is are was were be been am do does did of to in on at for from by with and or but
    if then than so as it its this that these those there here what which who whom whose when
    where why how i me my we our you your he she they them their his her can could would should
    will shall may might must have has had not no yes please pls plz kindly tell want need know
    about any some all also just get give much many more most very too only
    hai hain ho hoga hogi kya kyaa ka ki ke ko se me mein mai main par pe aur ya bhi to toh tha
    thi the kaise kaisa kaisi kitna kitni kitne kab kahan kaha kya koi kuch hum ham aap ap tum
    mera meri mere hamara hamari apna apni batao bataiye bataye bata chahiye milega milegi wala
    wali wale ji haan nahi nahin na hota hoti hote raha rahi rahe
    है हैं हो था थी थे का की के को से में मैं पर और या भी तो क्या कैसे कितना कितनी कितने कब कहाँ
    कहां कोई कुछ हम आप तुम मेरा मेरी मेरे हमारा हमारी अपना अपनी बताओ बताइए बताएं चाहिए मिलेगा
    मिलेगी वाला वाली वाले जी हाँ नहीं ना होता होती होते रहा रही रहे
    """.split()
)

# A word a customer uses, and the words the company's own sheet or policy is likely to use.
SYNONYMS: dict[str, tuple[str, ...]] = {}
for group in (
    (
        "price",
        "rate",
        "rates",
        "cost",
        "mrp",
        "daam",
        "dam",
        "kimat",
        "keemat",
        "कीमत",
        "दाम",
        "रेट",
        "मूल्य",
        "प्राइस",
    ),
    ("delivery", "deliver", "shipping", "dispatch", "courier", "डिलीवरी", "पहुंचाना"),
    ("refund", "refunds", "return", "returns", "wapas", "wapsi", "रिफंड", "वापसी", "वापस"),
    ("warranty", "guarantee", "wty", "वारंटी", "गारंटी"),
    ("discount", "offer", "scheme", "chhoot", "chhut", "छूट", "ऑफर", "डिस्काउंट"),
    ("payment", "pay", "upi", "paisa", "भुगतान", "पेमेंट"),
    ("stock", "available", "availability", "उपलब्ध", "स्टॉक"),
    ("policy", "niti", "नीति", "पॉलिसी"),
    ("days", "day", "din", "दिन"),
    ("years", "year", "saal", "sal", "साल", "वर्ष"),
):
    for word in group:
        SYNONYMS[word] = group

MAX_TERMS = 12


def words(text: str) -> list[str]:
    """Every word in the text, lowercased, in order."""
    return [w.lower() for w in WORD.findall(text)]


def terms(question: str) -> list[str]:
    """The words worth searching for: no stopwords, no one-letter words (numbers stay, since
    "2 inch" and "18%" matter), each once, at most twelve."""
    out: list[str] = []
    for word in words(question):
        if word in STOPWORDS or word in out:
            continue
        if len(word) < 2 and not word.isdigit():
            continue
        out.append(word.replace("_", ""))
        if len(out) == MAX_TERMS:
            break
    return [w for w in out if w]


def _lexeme(word: str) -> str:
    # A word from WORD never holds a quote or backslash; quoting keeps the parser from reading
    # it as an operator.
    return "'" + word.replace("'", "").replace("\\", "") + "'"


def tsquery(found: list[str], *, every: bool) -> str:
    """A to_tsquery('simple', …) text: each term or one of its synonyms; all of them (`every`)
    or any of them."""
    groups = []
    for word in found:
        options = SYNONYMS.get(word, (word,))
        groups.append("(" + " | ".join(_lexeme(w) for w in options) + ")")
    return (" & " if every else " | ").join(groups)


def expanded(found: list[str]) -> list[str]:
    """The terms and their synonyms, for highlighting what matched."""
    out: list[str] = []
    for word in found:
        for option in SYNONYMS.get(word, (word,)):
            if option not in out:
                out.append(option)
    return out


@dataclass
class Piece:
    """Text read from a source, with where it came from (p. 3, Sheet1 rows 2-21)."""

    text: str
    location: str | None = None


@dataclass
class Passage:
    text: str
    location: str | None


LIMIT = 1200
OVERLAP = 150


def _sentences(paragraph: str) -> list[str]:
    parts = re.split(r"(?<=[.!?।])\s+", paragraph.strip())
    out: list[str] = []
    for part in parts:
        part = part.strip()
        # A sentence longer than a passage is cut between words, never inside one.
        while len(part) > LIMIT:
            cut = part.rfind(" ", 0, LIMIT)
            cut = cut if cut > LIMIT // 2 else LIMIT
            out.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            out.append(part)
    return out


def _tail(text: str) -> str:
    """The last whole words of a passage, about 150 characters, to start the next one with, so
    an answer split across the boundary is found whole in one of them."""
    if len(text) <= OVERLAP:
        return text
    start = text.find(" ", len(text) - OVERLAP)
    return text[start + 1 :] if start != -1 else ""


def _units(text: str) -> list[tuple[str, str]]:
    """(sentence, what joins it to the one before): a blank line, a line break or a space."""
    out: list[tuple[str, str]] = []
    for p, paragraph in enumerate(re.split(r"\n\s*\n", text)):
        for n, line in enumerate(paragraph.split("\n")):
            for s, sentence in enumerate(_sentences(line)):
                joiner = " " if s else ("\n" if n else ("\n\n" if p else ""))
                out.append((sentence, joiner))
    return out


def passages(pieces: list[Piece]) -> list[Passage]:
    """Cuts text into passages of at most 1,200 characters, at paragraph, line, then sentence
    boundaries, with a short overlap so an answer split across a boundary is found whole. A
    piece's location stays with its passages; pieces are never merged across locations."""
    out: list[Passage] = []
    for piece in pieces:
        current = ""
        for sentence, joiner in _units(piece.text):
            if current and len(current) + len(joiner) + len(sentence) > LIMIT:
                out.append(Passage(current.strip(), piece.location))
                tail = _tail(current)
                current = tail if len(tail) + len(sentence) + 1 <= LIMIT else ""
                joiner = " " if current else ""
            current = f"{current}{joiner if current else ''}{sentence}"
        if current.strip():
            out.append(Passage(current.strip(), piece.location))
    return out


def rupees(value: object) -> str:
    """₹ with Indian grouping (₹1,23,456.50); whole rupees without paise."""
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return str(value)
    sign = "-" if amount < 0 else ""
    whole, paise = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups) + "," + tail
    return f"{sign}₹{whole}" + ("" if paise == "00" else f".{paise}")
