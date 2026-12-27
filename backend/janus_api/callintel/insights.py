"""What one call's transcript says about how it went: worked out by rules, never by a model.

- Talk and listen: seconds each side spoke (from the segments' timestamps), and the agent's share.
- Longest monologue: the longest stretch one side spoke without the other cutting in (pauses
  under three seconds between their own lines count as the same stretch).
- Questions asked by the agent: lines with "?" or a Hindi/Hinglish question word (kya, kitna,
  kab, कब, क्या…), one per line at least, each "?" counted.
- Trackers: the company's words ("price", "discount", a competitor's name), in every spelling the
  admin gave (Hindi and English), counted whole-word and case-free, with who said them and when.
- Filler words (um, uh, hmm) are left out before anything is counted, and their number is shown.
"""

import re
from typing import Any

FILLERS = re.compile(r"(?<![\wऀ-ॿ])(um+|uh+|uhm+|hmm+|erm+|er|ah+)(?![\wऀ-ॿ])[,.]?", re.I)
QUESTION_WORDS = re.compile(
    r"(?<![\wऀ-ॿ])(kya|kyaa|kitna|kitne|kitni|kab|kaise|kaisa|kyun|kyon|kaun|kahan|kaha|"
    r"what|when|how|why|which|who|where|क्या|कितना|कितने|कितनी|कब|कैसे|कैसा|क्यों|कौन|कहाँ|कहां)"
    r"(?![\wऀ-ॿ])",
    re.I,
)
SAME_STRETCH_GAP = 3.0
SIDES = ("agent", "customer")


def clean(text: str) -> tuple[str, int]:
    """The line without filler words, and how many there were."""
    found = len(FILLERS.findall(text))
    return re.sub(r"\s{2,}", " ", FILLERS.sub("", text)).strip(), found


def phrase_pattern(phrase: str) -> re.Pattern[str]:
    """A whole-word, case-free match that also works for Devanagari spellings."""
    words = r"\s+".join(re.escape(w) for w in phrase.split())
    return re.compile(rf"(?<![\wऀ-ॿ]){words}(?![\wऀ-ॿ])", re.I)


def questions_in(text: str) -> int:
    marks = text.count("?")
    if marks:
        return marks
    return 1 if QUESTION_WORDS.search(text) else 0


def _length(segment: dict[str, Any]) -> float:
    return max(0.0, float(segment.get("end") or 0) - float(segment.get("start") or 0))


def measure(segments: list[dict[str, Any]], trackers: list[dict[str, Any]]) -> dict[str, Any]:
    """The insights of one call from its segments: {start, end, text, speaker}. Speaker is
    "agent", "customer" or None (not known); talk figures are None when no line has a side."""
    talk = {side: 0.0 for side in SIDES}
    questions = {side: 0 for side in SIDES}
    fillers = 0
    longest = {side: 0.0 for side in SIDES}
    run_side: str | None = None
    run_start = run_end = 0.0
    lines: list[tuple[str | None, float, str]] = []
    for seg in sorted(segments, key=lambda s: float(s.get("start") or 0)):
        text, filler = clean(str(seg.get("text") or ""))
        fillers += filler
        side = seg.get("speaker") if seg.get("speaker") in SIDES else None
        start, end = float(seg.get("start") or 0), float(seg.get("end") or 0)
        lines.append((side, start, text))
        if side is None or not text:
            continue
        talk[side] += _length(seg)
        questions[side] += questions_in(text)
        if side == run_side and start - run_end < SAME_STRETCH_GAP:
            run_end = max(run_end, end)
        else:
            run_side, run_start, run_end = side, start, end
        longest[side] = max(longest[side], run_end - run_start)
    labelled = any(side for side, _, _ in lines)
    spoken = talk["agent"] + talk["customer"]
    hits: list[dict[str, Any]] = []
    for tracker in trackers:
        patterns = [phrase_pattern(p) for p in tracker.get("phrases") or [] if str(p).strip()]
        count, by = 0, {"agent": 0, "customer": 0, "unknown": 0}
        at: list[float] = []
        for side, start, text in lines:
            found = sum(len(p.findall(text)) for p in patterns)
            if found:
                count += found
                by[side or "unknown"] += found
                if len(at) < 10:
                    at.append(round(start, 1))
        if count:
            hits.append({"name": tracker.get("name"), "count": count, "by": by, "at": at})
    hits.sort(key=lambda h: (-h["count"], str(h["name"])))
    return {
        "labelled": labelled,
        "agentSeconds": round(talk["agent"]) if labelled else None,
        "customerSeconds": round(talk["customer"]) if labelled else None,
        # The agent's share of the talking, in percent ("talk/listen ratio").
        "agentTalkPercent": round(100 * talk["agent"] / spoken) if labelled and spoken else None,
        "longestAgentSeconds": round(longest["agent"]) if labelled else None,
        "longestCustomerSeconds": round(longest["customer"]) if labelled else None,
        "agentQuestions": questions["agent"] if labelled else None,
        "customerQuestions": questions["customer"] if labelled else None,
        "questions": sum(questions_in(t) for _, _, t in lines if t),
        "fillerWords": fillers,
        "trackers": hits,
    }
