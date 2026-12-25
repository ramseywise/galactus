"""Classification: rules first, the gateway only for a document the rules cannot place.

The directory a file sits in is never read: it is the generator's label, not evidence. Only
the content and the suffix are. `other` is a recognised model reply that is then refused
(`ReplyUnusable`): a model's "none of these" is not a confident type, so this slice stores no
`other`. Gateway exceptions propagate; the caller decides which become `unclassified`.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Literal

from document_assistant.gateway import Gateway, ReplyUnusable

WORKBOOK_HEADER: str = "period,revenue_minor,costs_minor,result_minor"
TITLE_TYPES: dict[str, str] = {
    "SERVICE AGREEMENT": "contract",
    "CONTRAT DE PRESTATION": "contract",
    "INVOICE": "invoice",
    "FACTURE": "invoice",
    "RECEIPT": "receipt",
    "REÇU": "receipt",
}
GATEWAY_LABELS: tuple[str, ...] = ("contract", "invoice", "receipt", "workbook")
CLASSIFY_PREVIEW_CHARS: int = 2000
CLASSIFY_SYSTEM: str = (
    "Classify the document. Reply with exactly one word: "
    "contract, invoice, receipt, workbook or other."
)


@dataclass(frozen=True)
class Classification:
    doc_type: str
    source: Literal["rules", "gateway"]


def classify_by_rules(text: str, suffix: str) -> str | None:
    first = unicodedata.normalize("NFC", text.split("\n", 1)[0]).strip()
    if suffix == ".txt":
        return TITLE_TYPES.get(first)
    if suffix == ".csv" and first == WORKBOOK_HEADER:
        return "workbook"
    return None


def classify_with_gateway(text: str, gateway: Gateway) -> str:
    reply = gateway.complete(
        [{"role": "user", "content": text[:CLASSIFY_PREVIEW_CHARS]}],
        system=CLASSIFY_SYSTEM,
        tools=None,
    )
    if reply.tool_call is not None:
        raise ReplyUnusable("the classifier reply carried a tool call")
    label = reply.text.strip().lower().rstrip(".")
    if label not in GATEWAY_LABELS:
        raise ReplyUnusable(f"the classifier reply {label!r} is not a usable type")
    return label


def classify(text: str, suffix: str, gateway: Gateway) -> Classification:
    by_rules = classify_by_rules(text, suffix)
    if by_rules is not None:
        return Classification(by_rules, "rules")
    return Classification(classify_with_gateway(text, gateway), "gateway")
