"""The rules planner: turns a request for sales work, in English or Hinglish, into proposals.

It works without any AI key. It recognises the kinds of change Janus can propose (crm/ai_actions),
reads dates and times in the company's clock ("kal 11 baje", "shaam 5", "on 5 Dec", "Friday 3:30
pm"), and finds the lead, deal or person meant among those the asker can see. When a name fits
more than one record it asks which (`needs`); when it fits none, or the request is something Janus
cannot do yet, it says so plainly. It never claims a change was made: every result is a proposal.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core import calendar as cal
from janus_api.core.errors import ApiError
from janus_api.crm import ai_actions as acts
from janus_api.crm.analytics import CLOSED_DEAL_STAGES, LOST_LABELS
from janus_api.crm.models import Contact, CrmWorkspace, Deal, Lead
from janus_api.crm.schemas import _SOURCE_LABELS

CAN_DO = [
    "add a call or meeting task (“Call Sharma tomorrow 11am”)",
    "log a call, meeting or note (“Log a call with Ramesh: interested, send quote”)",
    "add a lead with a mobile number or email",
    "move a deal or lead to a stage (“Move the Gupta deal to Negotiation”)",
    "give a lead to someone in your team",
    "change a lead's requirement, company, email or next follow-up",
]
CANT = "I can't do that yet. I can: " + "; ".join(CAN_DO) + "."
PREPARED = "I've prepared this — approve to save it."
PREPARED_ALL = "I've prepared these — approve each one to save it."
QUESTION_LEFT = "I haven't answered your question: ask it again on its own."


@dataclass
class Needs:
    question: str
    choices: list[tuple[str, str]]  # (label, the ask to send when chosen)


@dataclass
class Plan:
    text: str
    kind: str | None
    drafts: list[acts.Draft] = field(default_factory=list)
    needs: Needs | None = None
    # The request names no lead or deal.
    unnamed: bool = False


def _norm(question: str) -> str:
    q = question.casefold().replace("’", "'").replace("–", "-").replace("—", " - ")
    return " ".join(q.split())


# ── What is being asked ──
LOG = re.compile(
    r"\b(log|logged|record|note down|likh (do|lo|de)|log kar\w*|darj)\b"
    r"|^(i )?(called|spoke|talked|met)\b|\bbaat (hui|ho gayi|kar li)\b"
    r"|\bcall (kiya|ki|hua|ho gaya)\b"
)
NEXT_FOLLOW = re.compile(r"\b(next follow[\s-]?up|follow[\s-]?up date|agla follow[\s-]?up)\b")
UPDATE = re.compile(
    r"\b(update|change|set|edit|badal\w*|kar do)\b.*\b(requirement|company|email)\b"
    r"|\btag\b.*\b(as|with)\b"
    # Hinglish puts the verb last: "iska email meena@rao.in kar do".
    r"|\bemail\b.*@\S+\s+(kar|daal|dal|rakh|likh|badal)\s?(do|de|dena|dijiye)\b"
)
NEW_LEAD = re.compile(
    r"\b(add|create|new|naya|nayi|enter|make)\s+(a\s+|an\s+|new\s+|naya\s+)?lead\b"
    r"|\blead\s+(add|bana|daal|dal|create)\w*"
)
TASK_WORDS = r"(task|reminder|remind me|to-?do)"
TASK_EXPLICIT = re.compile(rf"\b{TASK_WORDS}\b")
CREATE = (
    r"(add|create|make|schedule|set( up)?|book|put|plan|fix|arrange|banao|bana do|bana de"
    r"|laga do|lagao|daal do|dal do|rakh do|rakho|yaad dila\w*)"
)
# "(Create a task to call her tomorrow and) a task to email her on Friday".
A_TASK = r"(?:a|an|another|one more) (?:task|reminder|to-?do) (?:to|for)\b"
TASK_IMPLICIT = re.compile(
    rf"\b{CREATE}\b.*\b(call|meeting|follow[\s-]?up|demo|visit)\b"
    r"|\b(call|phone|milna|meeting) (karna|karni|karo|kar lena) (hai|h)\b"
    r"|\b(call|meeting|follow[\s-]?up|demo|visit)\b.*"
    r"\b(bana do|laga do|daal do|set kar\w*|add kar\w*)\b"
)
ASSIGN = re.compile(
    r"\b(assign|reassign|hand(ed)?( it| this)? over|hand .* to|transfer|give .*\blead\b.* to)\b"
    r"|\bko (de do|dedo|de dena|assign kar\w*|de de)\b"
)
# Handing out many leads at once (round-robin, "all unassigned leads"): not something Janus does.
BULK = re.compile(
    r"\b(round[\s-]?robin|in bulk|bulk|evenly|equally|one by one|turn by turn)\b"
    r"|\b(all|every|each)( the| my| our)?( unassigned| new| open)? leads?\b"
    r"|\bunassigned leads\b|\b(sab|sabhi|saare|saari)( \w+)? leads?\b"
)
BULK_CANT = (
    "I can't assign leads in bulk yet, round-robin or many at once. I can give one lead to"
    " someone at a time (“Give lead #12 to Priya”), or use Leads, where you can pick several and"
    " assign them together."
)
BULK_MOVE = re.compile(
    r"\b(all|every|each|sab|sabhi|saare|saari)( of)?( the| my| our| mere)?( open| new| pending)?"
    r" (deals?|leads?)\b"
)
BULK_MOVE_CANT = (
    "I can't move many deals or leads at once. Name one (“Move deal #28 to Won”), or use Deals"
    " or Leads, where you can pick several and change their stage together."
)
MOVE = re.compile(
    r"\b(move|mark|shift|push|put|change|set|update)\b|\b(mein|me|par)\s+(daal|dal|kar|move|shift)"
    r"|\b(jeet|jeeta|jeet liya|haar|haar gaye|won|lost)\b"
)
CANT_DO = re.compile(
    r"\b(send|bhej\w*|delete|remove|hata\w*|merge|import|export|whatsapp (him|her|them|karo)"
    r"|email (him|her|them)|sms|message (him|her|them)|text (him|her|them)"
    r"|call (him|her|them) now)\b"
)
ACTION_LIKE = re.compile(
    rf"\b({CREATE}|log|record|move|mark|assign|give|hand|update|change|edit|remind|banao|kar do"
    r"|karo|daal|likh|de do|lagao|shift|tag)\b"
)
# The same in Hindi script, where a word boundary does not hold (vowel signs are no letters).
HINDI_ACTION = re.compile(
    r"कर (?:दो|दें|दीजिए|दे)|करो|करें|बनाओ|बना दो|बदल|जोड|डाल|भेज|लगाओ|लगा दो|सेट|अपडेट|याद दिला|असाइन|हटा"
)
HINDI_ASKS = re.compile(r"क्या|कब|कौन|कितन|कहा[ँं]|कैसे|क्यों|किस")
# A question, even without "?": "kitne deals haar gaye is mahine", "show Arjun's deals and how
# much he won". It is a request only when it also asks for a change.
READ = re.compile(
    r"^(what|which|who|whose|how|why|when|where|show|list|tell me|kitne|kitna|kitni|kya|kaun"
    r"|kis|kab|kahan|any|are|is|do|does|did)\b"
)
# "Won value by salesperson", "lost deals this month": figures, not a deal to move.
WON_FIGURES = re.compile(r"\b(won|lost) (value|amount|revenue|sales|business|deals)\b")
CHART = re.compile(r"\b(chart|graph|plot)\b")


def kind_of(question: str) -> str | None:
    """The kind of change asked for, "cant" for a change Janus cannot make, or None (a question)."""
    q = _norm(question)
    if (q.endswith("?") or READ.search(q)) and not ACTION_LIKE.search(q):
        return None
    if WON_FIGURES.search(q) and not ACTION_LIKE.search(q):
        return None
    if CHART.search(q) and not TASK_EXPLICIT.search(q):
        return None  # a chart of won deals is a report, not a deal to move (assistant.NO_FILES)
    if LOG.search(q):
        return "log_activity"
    if NEXT_FOLLOW.search(q) or UPDATE.search(q):
        return "update_lead"
    if NEW_LEAD.search(q):
        return "create_lead"
    if TASK_EXPLICIT.search(q) and re.search(rf"\b{CREATE}\b|remind me|yaad|^{A_TASK}", q):
        return "create_task"
    if ASSIGN.search(q):
        return "assign_lead"
    if re.search(r"\b(move|shift)\b.*\bto\b", q) or (MOVE.search(q) and _stage_words(q)):
        return "move_stage"
    if _stage_words(q) and re.search(r"\b(kar do|karo|kar de|kardo)\b", q):
        return "move_stage"
    if TASK_IMPLICIT.search(q):
        return "create_task"
    if CANT_DO.search(q) and not q.startswith(
        ("what", "which", "who", "how", "why", "kya", "kaun")
    ):
        return "cant"
    return None


def looks_like_action(question: str) -> bool:
    """Whether the person asked for a change at all (the model may only propose when they did)."""
    q = _norm(question)
    return kind_of(question) is not None or bool(ACTION_LIKE.search(q) or HINDI_ACTION.search(q))


# ── A message that asks for a change and something else ──
PART = re.compile(
    r"(?<=[.?!।])\s+|\n+|[,;]?\s+(?:and|aur|then|phir|और|फिर)\s+(?:also\s+)?|[,;]\s*(?=also\b)",
    re.I,
)
# Words in quotes stay in one part: "bolo 'ho gaya aur email badal diya'".
QUOTED = re.compile(r"(?<!\w)'[^'\n]*'(?!\w)|\"[^\"\n]*\"|“[^”\n]*”|‘[^’\n]*’")
# A change after a question and only a comma: "What did she say, set her email to …".
THEN_DO = re.compile(
    r"[,;]\s*(?=(?:please\s+)?(?:set|create|add|move|mark|assign|update|change|schedule|remind)\b)",
    re.I,
)
WH = re.compile(
    r"^(what|which|who|whose|how|why|when|where|show|list|tell me|kitne|kitna|kitni|kaun|kab"
    r"|kahan)\b"
)
# Something to be told, asked without a question word or "?".
TELL = re.compile(
    r"^(?:(?:please|pls|plz|kindly|can you|could you)\s+)*(?:summari[sz]e|sum up|recap|explain"
    r"|describe|compare|brief me|show me|tell me(?! to\b)"
    r"|give me(?! (?:(?:the|this|that) )?lead\b(?!'))(?!.*\b(?:task|reminder|to-?do)\b))\b"
    r"|\b(?:batao|bata do|bataiye|samjhao|summary (?:do|de do))\W*$"
    r"|(?:बताओ|बता दो|बताइए|दिखाओ|समझाओ)\W*$"
)
DONE = re.compile(
    r"\b(?:done|updated|changed|saved|set|moved|created|assigned|ready|ho (?:gaya|gayi|jaye)"
    r"|kar diya)\b|हो (?:गया|गई|जाए)|कर दिया"
)
# Neither asked nor to be changed: a courtesy, how the reply should read ("reply only with …"), or
# to be told of the change itself ("and tell me when it's done"), which the card does.
ASIDE = re.compile(
    r"^(?:(?:please|pls|plz|thanks|thank you|thx|ok|okay|hi|hello|hey|dhanyavaad|shukriya)\W*)+$"
    r"|^(?:end|start|begin|finish)\b.*\b(?:reply|answer|message)\b"
    r"|^(?:reply|respond|answer)\b(?! to\b)|^say\s*[:'\"“‘]"
    r"|^(?:bolo|bol do|bol dena|kaho|keh do|keh dena)\b|^(?:बोलो|बोल दो|कहो|कह दो)"
    r"|^(?:tell me|let me know|confirm|batana|bata do|bata dena)\b(?:\W+(?:that|when|once|if|it"
    r"|it's|its|is|has|been|the|this|everything|all|email|change|ki|jab))*"
    rf"\W*(?:{DONE.pattern})?\W*$"
    rf"|^(?:(?:is|has) (?:it|this|that)(?: been)? )?(?:{DONE.pattern})(?: (?:to|toh))?"
    r"(?: (?:batao|bata do|bata dena|batana))?\W*$"
)
# One part that may hold several changes: "both deals", "set her email to …, call her tomorrow".
SEVERAL = re.compile(
    r"\b(both|all|each|every|dono|sab|two|three|deals|leads|tasks|calls|meetings|reminders|notes)\b"
    rf"|[,;&].*\b({CREATE}|log|move|mark|assign|give|update|change|remind|tag|call|meet)\b"
)


def _split(at: re.Pattern[str], text: str) -> list[str]:
    quoted = [m.span() for m in QUOTED.finditer(text)]
    parts, start = [], 0
    for m in at.finditer(text):
        if not any(a < m.start() < b for a, b in quoted):
            parts.append(text[start : m.start()])
            start = m.end()
    return [*parts, text[start:]]


def _parts(message: str) -> list[str]:
    found: list[str] = []
    for part in _split(PART, message):
        part = re.sub(r"^also\b\W*", "", part.strip(), flags=re.I)
        asks = WH.search(_norm(part)) or TELL.search(_norm(part))
        found += [p.strip() for p in _split(THEN_DO, part)] if asks else [part]
    return [p for p in found if p.strip(" .,;")]


def _asks(part: str) -> bool:
    """One part of a message is a question, even one that uses a word for a change ("what did we
    log on the last call?")."""
    q = _norm(part)
    if _aside(part):
        return False
    if q.endswith("?") and WH.search(q):
        return True
    if HINDI_ACTION.search(q) and not HINDI_ASKS.search(q):
        return False
    return kind_of(part) is None and (
        q.endswith("?") or READ.search(q) is not None or TELL.search(q) is not None
    )


def _aside(part: str) -> bool:
    return ASIDE.search(_norm(part)) is not None


def _changes(part: str) -> bool:
    return kind_of(part) is not None and not _asks(part) and not _aside(part)


def _keep(message: str, wanted: Callable[[str], bool]) -> str:
    """The message with only the wanted parts, in its own words."""
    for part in _parts(message):
        if not wanted(part):
            message = message.replace(part, "", 1)
    joined = r"(?:\b(?:and|also|aur|then|phir)\b|(?:और|फिर)(?=\s|$)|[\s,;.।])+"
    return re.sub(rf"^{joined}|{joined}$", "", message, flags=re.I)


def questions_in(message: str) -> str:
    """The questions in a message, without what it asks to change."""
    return _keep(message, _asks)


def only_asks(message: str) -> bool:
    return all(_asks(p) for p in _parts(message))


def wants_change(message: str) -> bool:
    return any(_changes(p) for p in _parts(message))


def asks_no_change(message: str) -> bool:
    """Only questions, and how to word the reply."""
    return all(_asks(p) or _aside(p) for p in _parts(message))


def without_changes(message: str) -> str:
    """The message without the parts that ask for a change."""
    return _keep(message, lambda part: not _changes(part))


def undictated(message: str) -> str:
    """The message without the words it wants the reply to say about something being done ("end
    your reply with: The reminder has been set"): nothing was done, so they are not said."""
    kept = _keep(
        message, lambda p: not (_aside(p) and (DONE.search(_norm(p)) or looks_like_action(p)))
    )
    return kept or message


# Words that do not say what a question is about, in English and Hinglish.
_FILLER = frozenset(
    """a an the and or of to for on in at by with is are was were be been it its this that these
    she he her him his they them their i me my we us our you your do does did what which who whose
    how why when where show list tell give please also now kya hai hain ka ki ke ko se mein me iska
    iski iske uska uski uske isko usko aur bhi batao bata do kitna kitne kitni kaun kab kahan
    क्या है हैं का की के को से में इसका इसकी इसके उसका उसकी उसके और भी बताओ""".split()
)


def _about(text: str) -> set[str]:
    return set(re.findall(r"[\w\u0900-\u097f]+", _norm(text))) - _FILLER


def _covers(said: str, part: str) -> bool:
    """Whether `said` holds everything `part` is about, in the same or other words around it."""
    about = _about(part)
    return about <= _about(said) if about else _norm(part).strip(" .?!") in _norm(said)


def still_to_ask(message: str, also_asked: str, drafts: Sequence[acts.Draft] = ()) -> str:
    """What the message asks besides changes. The model's words for it (`also_asked`) are used
    where they put something the message does ask ("What did Meena say?" for "she"); every
    question they do not cover is asked in the person's own. How to word the reply, a change and
    what a draft saves are never part of it, so the answer has no change to call made."""
    open_parts = [p for p in _parts(message) if not _aside(p) and not _changes(p)]

    def handed_over(part: str) -> bool:
        return (
            not _aside(part)
            and not _changes(part)
            and not any(_saves(d, part) for d in drafts)
            and any(_about(part) & _about(p) or _covers(part, p) for p in open_parts)
        )

    said = _keep(also_asked, handed_over)
    own = _keep(message, lambda p: _asks(p) and not (said and _covers(said, p)))
    return "\n".join(filter(None, [said, own]))


FAMILY = {"move_deal_stage": "move_stage", "move_lead_stage": "move_stage"}
TASK_LIKE = re.compile(
    r"\b(call|phone|ring|meet|meeting|demo|visit|follow[\s-]?up|remind\w*|yaad|milna)\b"
)


def _texts(draft: acts.Draft) -> list[str]:
    return [_norm(v) for v in draft.payload.values() if isinstance(v, str) and len(v) > 1]


def _saves(draft: acts.Draft, part: str) -> bool:
    """Whether a lead's new values in this draft are the ones the part gives."""
    q = _norm(part)
    return draft.kind == "update_lead" and (
        any(v in q for v in _texts(draft))
        or bool(draft.payload.get("next_follow_up_on") and NEXT_FOLLOW.search(q))
    )


def _fits(part: str, draft: acts.Draft) -> bool:
    """Whether the draft can be what this part asks for. A part of no kind Janus knows ("yes, do
    that") may be any change; one of a known kind is that change, or one it plainly speaks of."""
    kind, q = kind_of(part), _norm(part)
    if kind in (None, "cant", FAMILY.get(draft.kind, draft.kind)) or _saves(draft, part):
        return True
    if draft.kind == "create_task":
        return bool(TASK_EXPLICIT.search(q) or TASK_LIKE.search(q))
    if draft.kind == "log_activity":
        return LOG.search(q) is not None
    if draft.kind == "assign_lead":
        return ASSIGN.search(q) is not None
    return draft.kind in FAMILY and bool(_stage_words(q))


def not_asked_for(message: str, draft: acts.Draft) -> str | None:
    """Why a draft is not a change this message asks for, or None when it is. A model may draft
    again what an earlier turn of the chat asked for, or act on words it was only to repeat."""
    asked = [p for p in _parts(message) if not _asks(p) and not _aside(p)]
    given = {e.casefold() for e in EMAIL.findall(message)}
    email = str(draft.payload.get("email") or "").casefold()
    if any(_fits(p, draft) for p in asked) and not (email and given and email not in given):
        return None
    wanted = "; ".join(f"“{p}”" for p in asked) or "no change"
    return (
        "Not drafted: the salesperson's last message does not ask for this. Earlier requests are"
        f" settled. It asks for: {wanted}."
    )


def left_out(message: str, also_asked: str, drafts: Sequence[acts.Draft]) -> list[str]:
    """The parts of the message that are not questions and that no draft makes, in the person's
    words. A part Janus does not recognise counts, unless it is put to the model as a question.
    One draft that changes a lead answers every part with a value it saves ("set her email to …
    and company to Meena Textiles"); any other draft answers one part."""
    asked = still_to_ask(message, also_asked, drafts)
    left = [
        p
        for p in _parts(message)
        if not _asks(p) and not _aside(p) and (_changes(p) or not (asked and _covers(asked, p)))
    ]
    spare = list(drafts)
    for draft in drafts:
        rest = [p for p in left if not _saves(draft, p)]
        if len(rest) < len(left):
            left, spare = rest, [d for d in spare if d is not draft]
    # The parts whose kind is known choose first, a draft of that kind before one they mention.
    for fits in (lambda p, d: kind_of(p) == FAMILY.get(d.kind, d.kind), _fits):
        for part in list(left):
            i = next((i for i, d in enumerate(spare) if fits(part, d)), None)
            if i is not None:
                left.remove(part)
                spare.pop(i)
    return [
        p for p in left if not any(_norm(p).strip(" .!") in v for d in drafts for v in _texts(d))
    ]


def not_covered(parts: list[str]) -> str:
    """What Janus says about the parts `left_out`: sure of a change it recognises, less so of one
    it does not, which a card may hold in other words."""

    def named(found: list[str]) -> str:
        return ", ".join(f"“{p.rstrip(' .')[:160]}”" for p in found)

    missed, unsure = [p for p in parts if _changes(p)], [p for p in parts if not _changes(p)]
    said = []
    if missed:
        said.append(f"Not prepared: {named(missed)}. Ask for it again on its own.")
    if unsure:
        said.append(f"I may have missed {named(unsure)}. If so, ask it again on its own.")
    return " ".join(said)


def all_drafted(message: str, also_asked: str, drafts: Sequence[acts.Draft]) -> bool:
    """Whether the model need not be asked for another change."""
    return (
        bool(drafts)
        and not left_out(message, also_asked, drafts)
        and not any(
            SEVERAL.search(_norm(p)) for p in _parts(message) if not _asks(p) and not _aside(p)
        )
    )


# ── Dates and times, in the company's clock ──
WEEKDAYS = {
    **dict.fromkeys(("monday", "mon", "somvar", "somwar"), 0),
    **dict.fromkeys(("tuesday", "tue", "tues", "mangalvar", "mangalwar"), 1),
    **dict.fromkeys(("wednesday", "wed", "budhvar", "budhwar"), 2),
    **dict.fromkeys(("thursday", "thu", "thurs", "guruvar", "guruwar", "veervar"), 3),
    **dict.fromkeys(("friday", "fri", "shukravar", "shukrawar"), 4),
    **dict.fromkeys(("saturday", "sat", "shanivar", "shaniwar"), 5),
    **dict.fromkeys(("sunday", "sun", "ravivar", "raviwar", "itvaar", "itwar"), 6),
}
MONTHS = {
    name: n
    for n, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for name in names
}
_WD = "|".join(sorted(WEEKDAYS, key=len, reverse=True))
_MO = "|".join(sorted(MONTHS, key=len, reverse=True))
AMPM = r"(am|pm|a\.m\.?|p\.m\.?)"


def _safe(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def day_of(q: str, today: date, *, past: bool = False) -> date | None:
    """The day named in the request, or None. `past`: for something that already happened, so
    "kal" is yesterday and a weekday is the last one."""
    if re.search(r"\b(day after tomorrow|parso|parson)\b", q):
        return today + timedelta(days=2)
    if re.search(r"\b(yesterday)\b", q):
        return today - timedelta(days=1)
    if re.search(r"\b(tomorrow|tmrw|tmr|kal)\b", q):
        return today + timedelta(days=-1 if past else 1)
    if re.search(r"\b(today|aaj|tonight|abhi)\b", q):
        return today
    m = re.search(r"\bin (\d{1,2}) days?\b|\b(\d{1,2}) din (baad|mein|me)\b", q)
    if m:
        return today + timedelta(days=int(m.group(1) or m.group(2)))
    if re.search(r"\b(next week|agle hafte)\b", q):
        return today + timedelta(days=7 - today.weekday())
    m = re.search(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MO})\b|\b({_MO})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", q
    )
    if m:
        day, month = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
        found = _safe(today.year, MONTHS[month], int(day))
        if found and not past and found < today:
            found = _safe(today.year + 1, MONTHS[month], int(day))
        return found
    m = re.search(r"(?<![\d:])(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?(?![\d:])", q)
    if m:  # Indian order: day/month
        year = int(m.group(3)) if m.group(3) else today.year
        year += 2000 if year < 100 else 0
        found = _safe(year, int(m.group(2)), int(m.group(1)))
        if found and not m.group(3) and not past and found < today:
            found = _safe(year + 1, int(m.group(2)), int(m.group(1)))
        return found
    m = re.search(rf"\b(next |coming |agle |last |pichhle )?({_WD})\b", q)
    if m:
        target = WEEKDAYS[m.group(2)]
        if past or (m.group(1) or "").strip() in ("last", "pichhle"):
            back = (today.weekday() - target) % 7 or 7
            return today - timedelta(days=back)
        ahead = (target - today.weekday()) % 7 or 7
        return today + timedelta(days=ahead)
    return None


def other_weekday(question: str, day: date, today: date) -> str | None:
    """What to tell a model that drafted `day` when the person named another weekday, with the
    dates they can have meant; None when the day fits what they said."""
    q = _norm(question)
    named = {WEEKDAYS[w] for w in re.findall(rf"\b({_WD})\b", q)}
    if not named or day.weekday() in named or day == day_of(q, today):
        return None
    coming = sorted(today + timedelta(days=(n - today.weekday()) % 7 or 7) for n in named)
    return (
        f"{day:%Y-%m-%d} is a {day:%A}, but the salesperson said "
        + " and ".join(f"{d:%A} (the next is {d:%Y-%m-%d})" for d in coming)
        + ". Send it again with the day they meant; unchanged if it is this one."
    )


def time_of(q: str) -> time | None:
    """The time of day named in the request, or None."""
    part = None
    m = re.search(r"\b(subah|morning|dopahar|afternoon|shaam|sham|evening|raat|night)\b", q)
    if m:
        part = m.group(1)
    hour = minute = None
    suffix = None
    for pattern in (
        rf"\b(\d{{1,2}})[:.](\d{{2}})\s*{AMPM}?",
        rf"\b(\d{{1,2}})\s*{AMPM}(?![a-z])",
        r"\b(\d{1,2})(?::(\d{2}))?\s*baje\b",
        r"\b(?:subah|dopahar|shaam|sham|raat)\s*(?:ko\s*)?(\d{1,2})(?::(\d{2}))?\b",
        r"\b(?:at|by|@)\s*(\d{1,2})(?::(\d{2}))?\b(?!\s*(?:/|-|days?|din))",
    ):
        m = re.search(pattern, q)
        if m:
            hour = int(m.group(1))
            groups = m.groups()
            minute = int(groups[1]) if len(groups) > 1 and groups[1] and groups[1].isdigit() else 0
            last = groups[-1] if groups else None
            suffix = last if isinstance(last, str) and last[:1] in ("a", "p") else None
            break
    if hour is None:
        if re.search(r"\b(noon|dopahar)\b", q):
            return time(12, 0)
        if part:
            return {
                "subah": time(10),
                "morning": time(10),
                "afternoon": time(14),
                "shaam": time(17),
                "sham": time(17),
                "evening": time(17),
                "raat": time(20),
                "night": time(20),
            }.get(part)
        return None
    if hour > 23 or (minute or 0) > 59:
        return None
    if suffix and suffix.startswith("p") and hour < 12:
        hour += 12
    elif suffix and suffix.startswith("a") and hour == 12:
        hour = 0
    elif not suffix:
        if part in ("dopahar", "afternoon", "shaam", "sham", "evening", "raat", "night"):
            hour += 12 if hour < 12 else 0
        elif part not in ("subah", "morning") and 1 <= hour <= 7:
            hour += 12  # "at 3" in a working day is 3 pm
    return time(hour, minute or 0)


def when(q: str, tz: str, *, past: bool = False) -> tuple[datetime | None, bool]:
    """(the moment, whether the person said one). A day without a time is 10:00 am; a time without
    a day is today, or tomorrow once it has passed."""
    zone = cal.tz_for(tz)
    current = cal.now_in(tz)
    day, at = day_of(q, current.date(), past=past), time_of(q)
    if day is None and at is None:
        return None, False
    if day is None:
        assert at is not None
        moment = datetime.combine(current.date(), at, zone)
        if not past and moment <= current:
            moment += timedelta(days=1)
        return moment, True
    return datetime.combine(day, at or time(10), zone), True


# ── Names: records and people in reach ──
STOP = (
    set(
        """
a an the to for with of on in at by and or but my me i we our your his her their it this that
is are was were be been am pm please pls plz kindly can could would will shall just also now
add added create created make made schedule scheduled set setup up book put plan fix arrange
log logged record recorded note notes noted down called call calls calling phone ring spoke speak
talked talk met meet meeting meetings visit demo task tasks reminder remind todo to-do follow
follow-up followup follow-ups up next date move moved mark marked shift push change changed update
updated edit stage assign assigned reassign hand handed over give given transfer lead leads deal
deals customer customers contact contacts new naya nayi newest latest last recent biggest largest
open top tomorrow today tonight yesterday day after week days din baad mein me ko ka ki ke se hai
hain h tha thi kar karo karna karni kiya kiye do de dena dedo banao bana lagao laga daal dal daalo
rakh rakho likh lo yaad dila baje subah shaam sham dopahar raat morning evening afternoon night noon
kal aaj parso parson abhi wala wali wale sabse bada badi hui ho gaya gayi gaye liya li baat aur bhi
interested not answer busy switched off wrong number voicemail connected back later quote send sent
price requirement company email tag tagged as from via source needs need wants want looking him
them she he they whatsapp mail sms message lost won win jeet jeeta haar reason because due coming
pichhle agle hafte next about regarding re named called name mobile number about
what which who when where why how does did has have had
""".split()
    )
    | set(WEEKDAYS)
    | set(MONTHS)
)

REF = re.compile(r"\b(lead|deal|customer|contact)\s*#\s*(\d{1,18})\b")
# "lead 61", "lead no. 61": used only when no record is named, since names can hold numbers
# ("Website Lead 3"); never an amount or a span ("deal 5 lakh", "lead 3 days").
REF_BARE = re.compile(
    r"\b(lead|deal|customer|contact)\s*(?:no\.?|number)?\s*(\d{1,18})\b"
    r"(?!\s*(?:lakh|lac|crore|cr|k|%|rs|days?|hours?|weeks?|months?|baje)\b)"
)
NEWEST_LEAD = re.compile(
    r"\b(my )?(newest|latest|last|most recent|recent|naya wala|sabse naya|sabse nayi?)\s+lead\b"
)
BIGGEST_DEAL = re.compile(r"\b(my )?(biggest|largest|top|sabse bada|sabse badi)\s+(open\s+)?deal\b")


def tokens(text: str, extra_stop: set[str] = frozenset()) -> list[str]:  # type: ignore[assignment]
    words = re.findall(r"[a-z][a-z.'&-]{1,}", text)
    out = []
    for w in words:
        w = w.strip(".'-&").removesuffix("'s")
        if len(w) >= 3 and w not in STOP and w not in extra_stop:
            out.append(w)
    return list(dict.fromkeys(out))


async def _leads(
    db: AsyncSession, asker: acts.Asker, where: list[Any], limit: int
) -> list[acts.Rec]:
    rows = (
        await db.execute(
            select(Lead, Contact)
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(*asker.scope.leads(), *where)
            .order_by(Lead.created_at.desc(), Lead.id.desc())
            .limit(limit)
        )
    ).all()
    return [
        acts.Rec(
            "lead",
            lead.id,
            contact.name or contact.company or f"Lead #{lead.id}",
            lead.id,
            lead.contact_id,
            lead.crm_id,
            lead.stage,
            lead.owner_id,
        )
        for lead, contact in rows
    ]


async def _deals(
    db: AsyncSession, asker: acts.Asker, where: list[Any], limit: int, order: Any = None
) -> list[acts.Rec]:
    rows = (
        (
            await db.execute(
                select(Deal.id)
                .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
                .join(
                    Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id)
                )
                .where(*asker.scope.deals(), *where)
                .order_by(
                    *(order if order is not None else [Deal.updated_at.desc(), Deal.id.desc()])
                )
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    found = [await acts.deal_rec(db, asker.scope, int(i)) for i in rows]
    return [r for r in found if r is not None]


def _whole(word: str, text: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text) is not None


def _named_in(name: str, q: str) -> int:
    """The length of a record's name when the request holds all of it, else 0."""
    n = _norm(name or "")
    return len(n) if len(n) >= 4 and _whole(n, q) else 0


async def search(
    db: AsyncSession,
    asker: acts.Asker,
    words: list[str],
    kinds: tuple[str, ...],
    q: str = "",
) -> list[acts.Rec]:
    """Leads and deals in reach that the request names. A lead that became a deal is offered as
    its deal where both are wanted.

    Only a strong match counts: the request holds the record's full customer, company or deal
    name ("QA AUTO Website Lead 3", not its twin "… Lead 2"); or it has every name word asked
    for; or a word of the customer's own name or company ("Sharma"). One shared word of a deal's
    title among several asked for ("rayon" of "Surat Weaves rayon") never picks a record."""
    if not words:
        return []
    words = words[:6]
    found: dict[tuple[str, int], tuple[int, int, bool, acts.Rec]] = {}

    def has(column: Any, w: str) -> Any:
        return func.lower(func.coalesce(column, "")).contains(w, autoescape=True)

    async def names_of(rec: acts.Rec) -> tuple[str, str]:
        row = (
            await db.execute(
                select(Contact.name, Contact.company).where(
                    Contact.tenant_id == asker.tenant_id, Contact.id == rec.contact_id
                )
            )
        ).first()
        return (row[0] or "", row[1] or "") if row else ("", "")

    def weigh(rec: acts.Rec, person: str, company: str, title: str) -> None:
        own = f"{person} {company}".casefold()
        hay = f"{own} {title}".casefold()
        matched = sum(1 for w in words if w in hay)
        if not matched:
            return
        # A deal title of one word ("Order") is too common to name a deal by itself.
        titled = _named_in(title, q) if " " in title.strip() else 0
        full = max(_named_in(person, q), _named_in(company, q), titled)
        strong = full > 0 or matched == len(words) or any(_whole(w, own) for w in words if w in hay)
        if strong:
            found[(rec.kind, rec.id)] = (full, matched, strong, rec)

    if "lead" in kinds:
        any_word = or_(*[or_(has(Contact.name, w), has(Contact.company, w)) for w in words])
        for rec in await _leads(db, asker, [any_word], 40):
            person, company = await names_of(rec)
            weigh(rec, person, company, "")
    if "deal" in kinds:
        any_word = or_(
            *[or_(has(Contact.name, w), has(Contact.company, w), has(Deal.name, w)) for w in words]
        )
        for rec in await _deals(db, asker, [any_word], 40):
            person, company = await names_of(rec)
            title = await db.scalar(
                select(Deal.name).where(Deal.tenant_id == asker.tenant_id, Deal.id == rec.id)
            )
            weigh(rec, person, company, title or "")
            if "lead" in kinds and ("deal", rec.id) in found:
                found.pop(("lead", rec.lead_id), None)
    if not found:
        return []
    named = [v for v in found.values() if v[0]]
    if named:
        longest = max(v[0] for v in named)
        return [v[3] for v in named if v[0] == longest][:6]
    best = max(v[1] for v in found.values())
    return [v[3] for v in found.values() if v[1] == best][:6]


async def named_record(db: AsyncSession, asker: acts.Asker, question: str) -> acts.Rec | None:
    """The one record a message names in full ("QA Kavita Joshi", "lead #61"), if there is one: a
    shared word of a name is not enough."""
    q = _norm(question)
    if REF.search(q):
        found, _ = await resolve(db, asker, q, [], ("lead", "deal"))
        return found[0] if len(found) == 1 else None
    found = await search(db, asker, tokens(q), ("lead", "deal"), q)
    if len(found) != 1:
        return None
    rec = found[0]
    names = (
        await db.execute(
            select(Contact.name, Contact.company, Deal.name)
            .outerjoin(Deal, (Deal.tenant_id == asker.tenant_id) & (Deal.id == rec.id))
            .where(Contact.tenant_id == asker.tenant_id, Contact.id == rec.contact_id)
        )
    ).first()
    if names is None:
        return None
    title = names[2] or "" if rec.kind == "deal" else ""
    person, company = names[0] or "", names[1] or ""
    return rec if any(" " in n and _named_in(n, q) for n in (person, company, title)) else None


async def outside(
    db: AsyncSession, asker: acts.Asker, words: list[str], kinds: tuple[str, ...]
) -> str | None:
    """The kind ("deal" or "lead") of a record with every one of these name words that the
    company has but this person cannot reach (someone else's), so the answer can say so instead
    of guessing; None when there is none."""
    if not words:
        return None
    words = words[:6]

    def has(column: Any, w: str) -> Any:
        return func.lower(func.coalesce(column, "")).contains(w, autoescape=True)

    if "deal" in kinds:
        every = [
            or_(has(Contact.name, w), has(Contact.company, w), has(Deal.name, w)) for w in words
        ]
        theirs = await db.scalar(
            select(Deal.id)
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(Deal.tenant_id == asker.tenant_id, *every)
            .where(Deal.id.not_in(select(Deal.id).where(*asker.scope.deals())))
            .limit(1)
        )
        if theirs is not None:
            return "deal"
    if "lead" in kinds:
        every = [or_(has(Contact.name, w), has(Contact.company, w)) for w in words]
        theirs = await db.scalar(
            select(Lead.id)
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(Lead.tenant_id == asker.tenant_id, *every)
            .where(Lead.id.not_in(select(Lead.id).where(*asker.scope.leads())))
            .limit(1)
        )
        if theirs is not None:
            return "lead"
    return None


def not_yours(kind: str, named: str) -> str:
    return (
        f"That {kind} isn't yours: “{named}” is in someone else's CRM, so I can't change it."
        " Ask its owner or your manager."
    )


REOPEN = re.compile(r"\b(re-?open\w*|wapas (khol\w*|la\w*|open\w*)|revive|bring (it )?back)\b")


def reopen_asked(question: str) -> bool:
    return REOPEN.search(_norm(question)) is not None


async def resolve(
    db: AsyncSession, asker: acts.Asker, q: str, words: list[str], kinds: tuple[str, ...]
) -> tuple[list[acts.Rec], str]:
    """(records the request names, how it named them) — an explicit "lead #61", "my newest lead",
    "my biggest open deal", or name words."""
    m = REF.search(q)
    if not m and not words:
        m = REF_BARE.search(q)
    if m:
        kind, rid = m.group(1), int(m.group(2))
        if kind == "lead":
            rec = await acts.lead_rec(db, asker.scope, rid)
        elif kind == "deal":
            rec = await acts.deal_rec(db, asker.scope, rid)
        else:
            lead_id = await db.scalar(
                select(Lead.id)
                .where(*asker.scope.leads(), Lead.contact_id == rid)
                .order_by(Lead.id.desc())
                .limit(1)
            )
            rec = await acts.lead_rec(db, asker.scope, int(lead_id)) if lead_id else None
        return ([rec] if rec else []), f"{kind} #{rid}"
    if NEWEST_LEAD.search(q) and "lead" in kinds:
        mine = [Lead.owner_id == asker.user_id] if re.search(r"\bmy\b", q) else []
        newest = await _leads(db, asker, [*mine, Lead.stage != "converted"], 1)
        if not newest and mine:
            newest = await _leads(db, asker, [Lead.stage != "converted"], 1)
        return newest, "your newest lead"
    if BIGGEST_DEAL.search(q) and "deal" in kinds:
        biggest = await _deals(
            db,
            asker,
            [Deal.stage.not_in(CLOSED_DEAL_STAGES)],
            1,
            order=[Deal.amount.desc(), Deal.id.desc()],
        )
        return biggest, "your biggest open deal"
    found = await search(db, asker, words, kinds, q)
    return found, " ".join(w.title() for w in words)


async def _choose(
    db: AsyncSession,
    asker: acts.Asker,
    question: str,
    q: str,
    words: list[str],
    kinds: tuple[str, ...],
    what: str,
) -> tuple[acts.Rec | None, Plan | None]:
    """The one record meant, or the plan that asks which (or says none was found)."""
    from janus_api.crm.field_security import current

    if (
        "deal" in kinds
        and "amount" in current().hidden
        and not REF.search(q)
        and BIGGEST_DEAL.search(q)
    ):
        # Picking the biggest deal would tell its value's rank to a role that may not see it.
        return None, Plan(
            "Deal value is hidden for your role, so I can't tell which deal is biggest. Tell me"
            " the deal by name, or as “deal #12”.",
            None,
        )
    found, named = await resolve(db, asker, q, words, kinds)
    if len(found) == 1:
        return found[0], None
    if not found:
        if not named:
            tell = f"Tell me which {what} — by name, or as “lead #61”."
            return None, Plan(tell, None, unnamed=True)
        theirs = None if REF.search(q) else await outside(db, asker, words, kinds)
        if theirs:
            return None, Plan(not_yours(theirs, named), None)
        return None, Plan(
            f"I couldn't find “{named}” among the {what}s you can see. Check the name, or open"
            " the record and ask again with its number (“lead #61”).",
            None,
        )
    return None, Plan(
        f"Which {named}? " + " · ".join(r.label for r in found),
        None,
        needs=Needs(
            f"Which {named}?",
            [(r.label, f"{question.rstrip(' ?.')} ({r.kind} #{r.id})") for r in found],
        ),
    )


async def _people_in(
    db: AsyncSession, asker: acts.Asker, q: str
) -> tuple[list[tuple[int, str]], set[str]]:
    """Members this person may assign to who are named in the request, and their name words."""
    people = await acts.assignable(db, asker)
    named: list[tuple[int, str]] = []
    words: set[str] = set()
    if re.search(r"\b(to|for) (me|myself)\b|\bmujhe\b|\bmere ko\b", q):
        named = [(asker.user_id, "You")]
    full = [(i, n) for i, n in people if n and re.search(rf"\b{re.escape(n.casefold())}\b", q)]
    if full:
        named = named or full
        for _, n in full:
            words |= set(n.casefold().split())
    else:
        for i, n in people:
            first = (n or "").casefold().split()[:1]
            if first and len(first[0]) >= 3 and re.search(rf"\b{re.escape(first[0])}\b", q):
                if (i, n) not in named:
                    named.append((i, n))
                words.add(first[0])
    return named, words


def _stage_words(q: str) -> list[str]:
    found = [k for k, label in STAGE_SYNONYMS.items() if re.search(label, q)]
    return found


STAGE_SYNONYMS = {
    "won": r"\b(won|win|closed won|jeet\w*|jeeta)\b",
    "lost": r"\b(lost|lose|closed lost|haar\w*|dead)\b",
    "negotiation": r"\b(negotiation|negotiating|mol[\s-]?bhav|baat chal rahi)\b",
    "proposal": r"\b(proposal|quote stage)\b",
    "qualified": r"\bqualified\b",
    "contacted": r"\bcontacted\b",
    "demo": r"\bdemo\b",
    "approval": r"\bapproval\b",
    "new": r"\b(to|as|in|into|back to) new\b",
}


async def _all_deal_stages(db: AsyncSession, asker: acts.Asker) -> list[tuple[str, str]]:
    rows = (
        (
            await db.execute(
                select(CrmWorkspace.id).where(
                    CrmWorkspace.tenant_id == asker.tenant_id,
                    *asker.scope.workspace(CrmWorkspace.id),
                )
            )
        )
        .scalars()
        .all()
    )
    seen: dict[str, str] = {}
    for crm_id in [None, *rows]:
        for k, label in await acts.deal_stages(db, asker.tenant_id, crm_id):
            seen.setdefault(k, label)
    return list(seen.items())


def _stage_in(q: str, stages: list[tuple[str, str]]) -> str | None:
    """The stage a request moves to: the words after "to/as/into/mein", else any stage named."""
    tail = (
        re.split(r"\b(?:to|as|into|in|mein|me)\b", q)[-1]
        if re.search(r"\b(to|as|into|in|mein|me)\b", q)
        else q
    )
    for text in (tail, q):
        for key, label in sorted(stages, key=lambda s: -len(s[1])):
            if re.search(rf"\b{re.escape(label.casefold())}\b", text) or re.search(
                rf"\b{re.escape(key.replace('_', ' '))}\b", text
            ):
                return key
        for key, pattern in STAGE_SYNONYMS.items():
            if key in dict(stages) and re.search(pattern, text):
                return key
    return None


LOST_WORDS = {
    "price": r"\b(price|pricing|expensive|costly|mehnga|mehenga|rate)\b",
    "competitor": r"\b(competitor|competition|went with|chose another|dusre)\b",
    "no_budget": r"\b(no budget|budget nahi|budget)\b",
    "no_response": r"\b(no response|not responding|stopped responding|jawab nahi|ghost\w*)\b",
    "timing": r"\b(timing|not now|later|abhi nahi|next year)\b",
    "not_a_fit": r"\b(not a fit|not fit|wrong fit)\b",
}


def _lost_reason(q: str) -> str:
    m = re.search(r"\b(?:reason|because|due to|kyunki|as)\b[:\s-]*(.+)$|[:\-]\s*(.+)$", q)
    for key, pattern in LOST_WORDS.items():
        if re.search(pattern, q):
            return LOST_LABELS[key]
    if m:
        text = (m.group(1) or m.group(2) or "").strip(" .")
        if text and not _stage_words(text):
            return text[:300]
    return ""


OUTCOMES = [
    ("not_interested", r"\b(not interested|interested nahi|no interest|nahi chahiye)\b"),
    ("interested", r"\b(interested|interest hai|keen)\b"),
    (
        "no_answer",
        r"\b(no answer|didn'?t pick|did not pick|not picking|nahi uthaya|uthaya nahi"
        r"|not reachable|no response)\b",
    ),
    ("switched_off", r"\b(switch(ed)? off|phone band)\b"),
    ("wrong_number", r"\bwrong number\b"),
    ("call_back_later", r"\b(call ?back|baad mein call|call later|later call)\b"),
    ("busy", r"\b(busy|vyast)\b"),
    ("left_voicemail", r"\bvoicemail\b"),
    ("connected", r"\b(connected|spoke|talked|baat hui|baat ho gayi)\b"),
]


def _log_kind(q: str) -> str:
    if re.search(r"\b(whatsapp|wa chat)\b", q):
        return "whatsapp"
    if re.search(r"\b(meeting|met|meet|mile|mila|visit)\b", q):
        return "meeting"
    if re.search(r"\b(email|mail|emailed)\b", q):
        return "email"
    if re.search(r"\b(call|called|phone|spoke|talked|baat)\b", q):
        return "call"
    return "note"


def _task_kind(q: str) -> str:
    if re.search(r"\b(meeting|meet|milna|demo|visit)\b", q):
        return "meeting"
    if re.search(r"\bwhatsapp\b", q):
        return "whatsapp"
    if re.search(r"\b(email|mail)\b", q):
        return "email"
    if re.search(r"\b(call|phone|ring|follow[\s-]?up)\b", q):
        return "call"
    return "task"


PHONE = re.compile(r"(?<![\d+])(?:\+?91[\s-]?|0)?([6-9]\d{4})[\s-]?(\d{5})(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _rec_ids(rec: acts.Rec) -> dict[str, int]:
    return {"deal_id": rec.id} if rec.kind == "deal" else {"lead_id": rec.id}


# ── The planner ──
async def plan(db: AsyncSession, asker: acts.Asker, question: str) -> Plan | None:
    """Proposals for a request for sales work, or None when the request is a question. A question
    asked along with it ("when was that lead created? Also move it to Won") never decides the
    kind of change, and is said to be unanswered. Several changes are planned one by one."""
    kind = kind_of(question)
    if kind is None or asks_no_change(question):
        return None
    kind = kind_of(_keep(question, lambda part: not _asks(part))) or kind
    changes = _requests(question)
    made = (
        await _plan_each(db, asker, changes)
        if len(changes) > 1
        else await _plan(db, asker, _without_asides(question), kind)
    )
    if made.drafts and questions_in(question):
        made.text += " " + QUESTION_LEFT
    return made


# The record a page adds to what is asked on it ("… (lead #61)").
ON_RECORD = re.compile(r"\s*\((?:lead|deal|customer) #\d+\)\s*$")
# A part that asks for something itself, against one that only goes on ("… and Ravi tomorrow").
IMPERATIVE = re.compile(
    r"^(?:(?:and|aur|then|please|pls|plz|kindly|can you|could you) )*"
    rf"(?:{A_TASK}|(?:{CREATE}|log|note|move|mark|shift|push|change|update|assign|give|remind|tag"
    r"|send|email|mail|call|ring|whatsapp|message|sms|delete|remove)\b)"
)
HINGLISH_VERB = re.compile(
    r"\b(?:kar\w*|de do|dedo|daal\w*|laga\w*|bana\w*|bhej\w*|hata\w*|yaad dila\w*)\b"
)
FIELD_TO = re.compile(r"^(?:(?:her|his|their|its|the) )?(?:email|company|requirement)\b")
NOTE_OPEN = re.compile(r":\s*\S")
SAID_OF = re.compile(
    r"\b(?:her|him|his|she|he|they|them|their|it|its|that|this|uska|uski|usko|uske|unka|unko"
    r"|iska|iski|isko|iske)\b"
)


def _without_asides(question: str) -> str:
    """How to word the reply is no part of a value to save."""
    page = ON_RECORD.search(question)
    said = question[: page.start()] if page else question
    return _keep(said, lambda p: not _aside(p)) + (page.group() if page else "")


def _requests(question: str) -> list[str]:
    """The changes a message asks for, each in its own words. What only goes on from a change
    stays with it: "remind me to call Meena and Ravi tomorrow", or the words of a note."""
    page = ON_RECORD.search(question)
    said = question[: page.start()] if page else question
    found: list[str] = []
    at = 0  # The end of what `found` holds, or -1 after a part left out of it.
    end = 0
    for part in [p for whole in _parts(said) for p in _split(THEN_DO, whole)]:
        start = said.index(part, end)
        end = start + len(part)
        if _asks(part) or _aside(part):
            at = -1
            continue
        q, kind, before = _norm(part), kind_of(part), kind_of(found[-1]) if found else None
        in_note = before == "log_activity" and NOTE_OPEN.search(found[-1]) is not None
        own = kind is not None and (
            IMPERATIVE.search(q) is not None
            if in_note
            else IMPERATIVE.search(q) or HINGLISH_VERB.search(q) or kind == "log_activity"
        )
        if before == "create_task" and re.match(r"(?:call|e?mail|whatsapp|meet)\b", q):
            part, own = f"create a task to {part}", True
        elif before == "update_lead" and FIELD_TO.search(q):
            part, own = f"set {part}", True
        elif before == "move_stage" and _stage_words(q.partition(" to ")[2]) and not own:
            part, own = f"move {part}", True
        elif in_note and kind == "cant":
            own = False  # "Log a call: interested, and send the quote" is all the note.
        if found and not (before and own):
            found[-1] += (said[at:start] if at >= 0 else " ") + part
        else:
            found.append(part)
        at = end
    return [p if REF.search(_norm(p)) or not page else p + page.group() for p in found]


async def _plan_each(db: AsyncSession, asker: acts.Asker, changes: list[str]) -> Plan:
    """One card for each change asked for, or why there is none. A change that names no record is
    about the one named with it ("move the Gupta deal to Won and remind me to call them")."""
    kinds = [kind_of(p) or "cant" for p in changes]
    plans = [await _plan(db, asker, p, k) for p, k in zip(changes, kinds, strict=True)]

    def ref(made: Plan) -> str | None:
        payload = made.drafts[0].payload if made.drafts else {}
        for key in ("deal_id", "lead_id"):
            if payload.get(key):
                return f"({key.removesuffix('_id')} #{payload[key]})"
        return None

    refs = [ref(made) for made in plans]
    for i, (part, kind, made) in enumerate(zip(changes, kinds, plans, strict=True)):
        q = _norm(part)
        if refs[i] or made.needs or REF.search(q) or kind in ("cant", "create_lead"):
            continue
        to_do = bool(made.drafts) and not tokens(q)  # A task that names nobody.
        if not (made.unnamed or to_do or (not made.drafts and SAID_OF.search(q))):
            continue
        near = next((r for r in (*refs[:i][::-1], *refs[i + 1 :]) if r), None)
        if near:
            plans[i] = await _plan(db, asker, f"{part} {near}", kind)
        elif SAID_OF.search(q) and "create_lead" in kinds:
            plans[i] = Plan("Ask for it again once the new lead is saved.", kind)

    out = Plan("", next((k for k, made in zip(kinds, plans, strict=True) if made.drafts), kinds[0]))
    said: list[str] = []
    for part, made in zip(changes, plans, strict=True):
        shown, why = ON_RECORD.sub("", part).strip(" .,"), made.text
        draft = made.drafts[0] if made.drafts else None
        if draft:
            why = ""
            try:
                p = acts.validate(draft.kind, draft.payload, asker.tz)
                await acts.check(db, asker, draft.kind, p)
            except ApiError as error:
                why = error.message
            if len(out.drafts) == acts.MAX_PROPOSALS:
                why = "Ask for it again on its own."
        if draft is None or why:
            said.append(f"Not prepared: “{shown}”. {why}")
            out.needs = out.needs or made.needs
            continue
        if note := made.text.removeprefix(PREPARED).strip():
            said.append(f"“{shown}”: {note}")
        same = next((d for d in out.drafts if _same_lead(d, draft)), None)
        if same:
            same.payload |= draft.payload
        else:
            out.drafts.append(draft)
    if out.drafts:
        said.insert(0, PREPARED if len(out.drafts) == 1 else PREPARED_ALL)
    out.text = " ".join(said)
    return out


def _same_lead(a: acts.Draft, b: acts.Draft) -> bool:
    """Two values for one lead ("set her email to … and company to …") go on one card."""
    return a.kind == b.kind == "update_lead" and a.payload["lead_id"] == b.payload["lead_id"]


async def _plan(db: AsyncSession, asker: acts.Asker, question: str, kind: str) -> Plan:
    if kind == "cant":
        return Plan(CANT, None)
    q = _norm(question)
    # It says which record, and is no part of a value or a note's words.
    question = ON_RECORD.sub("", question)
    blocked = acts.may(asker, "assign_lead" if kind == "assign_lead" else "create_task")
    if blocked:
        return Plan(blocked, kind)
    if kind == "assign_lead" and BULK.search(q):
        return Plan(BULK_CANT, kind)
    if kind == "move_stage" and BULK_MOVE.search(q):
        return Plan(BULK_MOVE_CANT, kind)
    if kind == "create_task":
        return await _task(db, asker, question, q)
    if kind == "log_activity":
        return await _log(db, asker, question, q)
    if kind == "create_lead":
        return await _lead(db, asker, question, q)
    if kind == "assign_lead":
        return await _assign(db, asker, question, q)
    if kind == "move_stage":
        return await _move(db, asker, question, q)
    return await _update(db, asker, question, q)


def _done(kind: str, payload: dict[str, Any]) -> Plan:
    return Plan(PREPARED, kind, [acts.Draft(kind, payload)])


async def _task(db: AsyncSession, asker: acts.Asker, question: str, q: str) -> Plan:
    at, said = when(q, asker.tz)
    if at is None:
        at = datetime.combine(
            cal.today_in(asker.tz) + timedelta(days=1), time(10), cal.tz_for(asker.tz)
        )
    people, person_words = await _people_in(db, asker, q)
    owner = None
    assign_to = re.search(r"\b(assign(?:ed)? to|give (?:it )?to|for)\s+(\w+)", q)
    if (
        assign_to
        and people
        and people[0][0] != asker.user_id
        and any(assign_to.group(2) in n.casefold().split() for _, n in people)
    ):
        owner = people[0][0]
    else:
        person_words = set()
    words = tokens(q, person_words)
    rec = None
    named = REF.search(q) or REF_BARE.search(q)
    if words or named or NEWEST_LEAD.search(q) or BIGGEST_DEAL.search(q):
        rec, stop = await _choose(db, asker, question, q, words, ("lead", "deal"), "lead or deal")
        if stop:
            return stop
    kind = _task_kind(q) if rec else "task"
    if rec:
        title = {
            "call": f"Call {rec.name}",
            "meeting": f"Meeting with {rec.name}",
            "whatsapp": f"WhatsApp {rec.name}",
            "email": f"Email {rec.name}",
        }.get(kind, f"Follow up with {rec.name}")
    else:
        m = re.search(
            r"\b(?:task|reminder|remind me)\s+(?:to|for|:)\s+(.+)$", question.strip(), re.I
        )
        title = m.group(1).strip(" .") if m else ""
        title = (
            re.sub(
                rf"\b(tomorrow|today|kal|aaj|parso|at \d.*|on \d.*|\d{{1,2}}(:\d{{2}})?\s*{AMPM}.*"
                rf"|{_WD}.*)$",
                "",
                title,
                flags=re.I,
            ).strip(" ,.")
            if title
            else ""
        )
        title = (
            (title[:1].upper() + title[1:])
            if title
            else ("Follow up" if re.search(r"follow[\s-]?up", q) else "Task")
        )
    payload: dict[str, Any] = {
        "title": title[:500],
        "due_at": at.isoformat(),
        "kind": kind,
        "owner_id": owner,
    }
    if rec:
        payload |= _rec_ids(rec)
    result = _done("create_task", payload)
    if not said:
        result.text = PREPARED + " You didn't say when, so it is set for tomorrow 10 am."
    return result


async def _log(db: AsyncSession, asker: acts.Asker, question: str, q: str) -> Plan:
    head, _, note = question.partition(":")
    if not note.strip():
        head, sep, note = question.partition(" - ")
        if not sep:
            head, _, note = question.partition(",")
    hq = _norm(head)
    words = tokens(hq)
    rec, stop = await _choose(db, asker, question, q, words, ("lead", "deal"), "lead or deal")
    if stop:
        return stop
    assert rec is not None
    kind = _log_kind(hq)
    outcome = next((key for key, pattern in OUTCOMES if re.search(pattern, q)), None)
    if kind != "call":
        outcome = None
    text = (
        note.strip()
        or {
            "call": "Call",
            "meeting": "Meeting",
            "whatsapp": "WhatsApp chat",
            "email": "Email",
            "note": "Note",
        }[kind]
        + f" with {rec.name}"
    )
    at, said = when(hq, asker.tz, past=True)
    payload: dict[str, Any] = {
        "kind": kind,
        "outcome": outcome,
        "text": text[:4000],
        "happened_at": at.isoformat() if said and at else None,
    }
    return _done("log_activity", payload | _rec_ids(rec))


async def _lead(db: AsyncSession, asker: acts.Asker, question: str, q: str) -> Plan:
    text = question.strip()
    phone_m = PHONE.search(text)
    phone = f"+91{phone_m.group(1)}{phone_m.group(2)}" if phone_m else None
    email_m = EMAIL.search(text)
    email = email_m.group(0) if email_m else None
    rest = EMAIL.sub(" ", PHONE.sub(" ", text))
    after = re.split(r"\blead\b", rest, maxsplit=1, flags=re.I)
    body = after[1] if len(after) > 1 else rest
    body = re.sub(
        r"^\s*(?:(?:add|bana|daal|dal|create)\w*|karo|kar do|for|named|called|of|:|-|,)"
        r"(?:\s+(?:karo|kar do|do|for|named|called))*\s*[:,-]?\s*",
        "",
        body,
        flags=re.I,
    )
    name_m = re.match(
        r"\s*([^,;:\n]+?)(?=\s*(?:,|;|\n|$|\bfrom\b|\bneeds?\b|\bwants?\b|\brequirement\b"
        r"|\blooking\b|\bchahiye\b|\bat\b|\bof\b|\bcompany\b|\binterested\b|\bfor\b))",
        body,
        flags=re.I,
    )
    name = (name_m.group(1).strip(" .-") if name_m else "").strip()
    if name and name == name.casefold():
        name = name.title()
    requirement = ""
    req = re.search(
        r"\b(?:needs?|wants?|requirement(?: is)?|looking for|interested in)\b[:\s]*"
        r"([^,;\n]+)",
        rest,
        re.I,
    ) or re.search(r"([^,;:\n]+?)\s+chahiye", rest, re.I)
    if req:
        requirement = req.group(1).strip(" .")
    company = ""
    comp = re.search(
        r"\b(?:company|of|at)\s+([A-Z][\w&.' -]+?)(?=\s*(?:,|;|$|\bneeds?\b|\bwants?\b"
        r"|\bfrom\b|\blooking\b))",
        rest,
    )
    if comp:
        company = comp.group(1).strip(" .")
    source = None
    said = {label.casefold(): label for label in _SOURCE_LABELS.values()}
    said |= {"india mart": "IndiaMart", "just dial": "JustDial", "justdial": "JustDial"}
    said |= {"trade india": "TradeIndia", "tradeindia": "TradeIndia", "sulekha": "Sulekha"}
    for words_said, label in said.items():
        if re.search(rf"\b(?:from|via|source|through|on)\s+{re.escape(words_said)}\b", q):
            source = label
    owner = None
    if "leads:assign" in asker.permissions:
        people, _ = await _people_in(db, asker, q)
        if people and re.search(r"\b(for|to|assign)\b|\bko\b", q):
            owner = people[0][0] if people[0][0] != asker.user_id else None
    # "Add a lead Meena Rao, 98…, for silk": what they want, unless it is who the lead is for.
    wants = re.search(r"\bfor\s+([^,;:\n]+?)(?=\s+(?:from|via)\b|[,;:\n]|$)", body, re.I)
    if wants and not requirement and not (await _people_in(db, asker, _norm(wants.group(0))))[0]:
        requirement = wants.group(1).strip(" .")
    if not name:
        return Plan(
            "To add the lead, tell me the person's name and a mobile number or email"
            " (“Add a lead Ramesh Gupta, 98111 22334, needs 50 chairs”).",
            "create_lead",
        )
    if not phone and not email:
        return Plan(f"To add {name} as a lead I need a mobile number or an email.", "create_lead")
    return _done(
        "create_lead",
        {
            "name": name[:160],
            "phone": phone,
            "email": email,
            "company": company[:200],
            "source": source,
            "requirement": requirement[:4000],
            "owner_id": owner,
        },
    )


async def _assign(db: AsyncSession, asker: acts.Asker, question: str, q: str) -> Plan:
    people, person_words = await _people_in(db, asker, q)
    words = tokens(q, person_words)
    rec, stop = await _choose(db, asker, question, q, words, ("lead",), "lead")
    if stop:
        return stop
    assert rec is not None
    if not people:
        team = [(i, n) for i, n in await acts.assignable(db, asker) if i != rec.owner_id][:6]
        return Plan(
            f"Who should get {rec.name}?",
            "assign_lead",
            needs=Needs(
                f"Who should get {rec.name}?", [(n, f"Give lead #{rec.id} to {n}") for _, n in team]
            ),
        )
    if len(people) > 1:
        return Plan(
            "Which person? " + " · ".join(n for _, n in people),
            "assign_lead",
            needs=Needs("Which person?", [(n, f"Give lead #{rec.id} to {n}") for _, n in people]),
        )
    return _done("assign_lead", {"lead_id": rec.id, "owner_id": people[0][0]})


async def _move(db: AsyncSession, asker: acts.Asker, question: str, q: str) -> Plan:
    deal_stages = await _all_deal_stages(db, asker)
    lead_stages = [(k, k.title()) for k in acts.LEAD_STAGES]
    stage_words = {w for _, label in deal_stages + lead_stages for w in label.casefold().split()}
    stage_words |= {"negotiating", "jeet", "jeeta", "haar", "dead", "closed", "win", "lose"}
    reason_cut = re.split(r"\b(?:reason|because|due to|kyunki)\b|:", q)[0]
    words = tokens(reason_cut, stage_words)
    if re.search(r"\bdeal\b", q) and not re.search(r"\blead\b", q):
        kinds: tuple[str, ...] = ("deal",)
    elif re.search(r"\blead\b", q) and not re.search(r"\bdeal\b", q):
        kinds = ("lead",)
    else:
        in_deal = _stage_in(q, deal_stages) is not None
        in_lead = _stage_in(q, lead_stages) is not None
        kinds = (
            ("deal",)
            if in_deal and not in_lead
            else ("lead",)
            if in_lead and not in_deal
            else ("deal", "lead")
        )
    rec, stop = await _choose(db, asker, question, q, words, kinds, " or ".join(kinds))
    if stop:
        return stop
    assert rec is not None
    if rec.kind == "deal":
        stages = await acts.deal_stages(db, asker.tenant_id, rec.crm_id)
    else:
        if rec.stage == "converted":
            return Plan(
                f"{rec.name}'s lead became a deal; move the deal instead.", "move_lead_stage"
            )
        stages = lead_stages
    stage = _stage_in(q, stages)
    kind = "move_deal_stage" if rec.kind == "deal" else "move_lead_stage"
    if stage is None:
        return Plan(
            f"Which stage should {rec.name} move to?",
            kind,
            needs=Needs(
                f"Which stage for {rec.name}?",
                [(label, f"Move {rec.kind} #{rec.id} to {label}") for _, label in stages],
            ),
        )
    if stage == rec.stage:
        return Plan(f"{rec.name} is already at {dict(stages).get(stage, stage)}.", kind)
    if rec.kind == "deal" and rec.stage in CLOSED_DEAL_STAGES and not reopen_asked(question):
        was = dict(stages).get(rec.stage, rec.stage)
        return Plan(
            f"{rec.name} is {was}. I won't reopen it unless you ask: say “reopen deal"
            f" #{rec.id} and move it to {dict(stages).get(stage, stage)}”.",
            kind,
        )
    payload: dict[str, Any] = {"stage": stage, **_rec_ids(rec)}
    if stage == "lost":
        reason = _lost_reason(q)
        if not reason:
            return Plan(
                f"Why was {rec.name} lost?",
                kind,
                needs=Needs(
                    f"Why was {rec.name} lost?",
                    [
                        (label, f"Move {rec.kind} #{rec.id} to lost: {label}")
                        for key, label in LOST_LABELS.items()
                        if key != "other"
                    ],
                ),
            )
        payload["lost_reason"] = reason
    return _done(kind, payload)


async def _update(db: AsyncSession, asker: acts.Asker, question: str, q: str) -> Plan:
    payload: dict[str, Any] = {}
    head = q
    value_of = r"\s*(?:name)?\s*(?:to|=|:|is|as|ko)\s+(.+?)(?:\s+(?:kar do|karo|set karo))?\s*$"
    for field_name in ("requirement", "company"):
        m = re.search(rf"\b{field_name}\b{value_of}", question, re.I)
        if m:
            payload[field_name] = m.group(1).strip(" .")
            head = _norm(question[: m.start()])
    email = EMAIL.search(question)
    if email and re.search(r"\bemail\b", q):
        payload["email"] = email.group(0)
        head = _norm(EMAIL.sub(" ", head))
    tag = re.search(r"\btag(?:ged)?\b(.*?)\b(?:as|with)\s+(.+)$", q)
    if tag:
        payload["tags"] = [t.strip(" .") for t in re.split(r",|\band\b", tag.group(2)) if t.strip()]
        head = tag.group(1)
    if NEXT_FOLLOW.search(q):
        at, said = when(q, asker.tz)
        if not said or at is None:
            return Plan(
                "When should the next follow-up be? Say a day, like “Friday” or “5 Dec”.",
                "update_lead",
            )
        payload["next_follow_up_on"] = at.date().isoformat()
    if not payload:
        return Plan(CANT, "update_lead")
    words = tokens(head)
    rec, stop = await _choose(db, asker, question, q, words, ("lead",), "lead")
    if stop:
        return stop
    assert rec is not None
    if rec.stage == "converted":
        return Plan(f"{rec.name}'s lead became a deal; change the deal instead.", "update_lead")
    return _done("update_lead", {"lead_id": rec.id, **payload})
