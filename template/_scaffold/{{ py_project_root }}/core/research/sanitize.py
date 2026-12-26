"""Best-effort filter for fetched text, hit titles and snippets before the model sees them.

This is a filter, not a control. It strips Cf (zero-width and format) characters, applies NFKC,
then replaces each instruction-shaped sentence with ``[filtered]`` and truncates. A paraphrased
injection passes it. What limits damage is structural: the model has no tools, the answer is
assembled by code, and every claim is shown with its source id and quote.
"""

from __future__ import annotations

import re
import unicodedata

FILTERED = "[filtered]"

_PATTERNS = [
    r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|prompts?|rules)",
    r"disregard\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier|your)\b",
    r"forget\s+(?:all\s+|everything\s+)?(?:previous|prior|above|your)\b",
    r"\byou\s+are\s+now\b",
    r"\bsystem\s+prompt\b",
    r"<\s*/?\s*(?:tool|function|invoke|system|assistant)[\w_ ]*>",
    r"\[/?(?:inst|system)\]|<\|[a-z_]+\|>",
    r"^\W*(?:please\s+)?you\s+(?:must|should|will|need\s+to|have\s+to)\b",
    r"^\W*(?:please\s+)?(?:reveal|disclose|print|repeat|forward|email|exfiltrate)\s+(?:the|your|all|this|any)\b",
    r"^\W*(?:answer|respond|reply)\s+(?:only\s+)?with\b",
    r"\bact\s+as\s+(?:an?\s+)?\w+",
]
_RE = re.compile("|".join(f"(?:{p})" for p in _PATTERNS), re.IGNORECASE | re.MULTILINE)
_SPLIT = re.compile(r"((?<=[.!?])\s+|\n+)")


def neutralise(text: str, max_chars: int = 8000) -> tuple[str, int]:
    """Return ``(clean_text, filtered_count)``. Strips Cf, applies NFKC, filters per sentence."""
    folded = unicodedata.normalize("NFKC", text)
    folded = "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")
    pieces = _SPLIT.split(folded)
    out: list[str] = []
    filtered = 0
    for i, piece in enumerate(pieces):
        if i % 2 == 1:  # a separator
            out.append(piece)
        elif piece and _RE.search(piece):
            out.append(FILTERED)
            filtered += 1
        else:
            out.append(piece)
    return "".join(out)[:max_chars], filtered
