"""English wording for the synthetic corpus.

Names enter text only through the generator's header lines, never through this wording. Clause
variants use the slots {days}, {amount} and {date}. Each variant holds its topic word and the
word "the", and avoids capitals inside a sentence.
"""

DOC_TITLES = {
    "invoice": "INVOICE",
    "receipt": "RECEIPT",
    "contract": "SERVICE AGREEMENT",
}

LABELS = {
    "invoice": ["Invoice number", "Supplier", "Issue date", "Due date", "Currency"],
    "receipt": ["Merchant", "Date", "Currency", "Paid by"],
    "contract": ["Contract", "Counterparty", "Signed by", "Effective date"],
}

TOTAL_LABEL = "Total"

ITEMS = (
    "consulting hours",
    "software licence",
    "network cable",
    "laptop computer",
    "desk lamp",
    "office chair",
    "printer toner",
    "coffee beans",
    "training session",
    "maintenance plan",
    "server rack",
    "monitor stand",
    "keyboard",
    "safety gloves",
    "packaging boxes",
    "cleaning supplies",
    "paper reams",
)

ADJUSTMENT_ITEM = "adjustment"

TOPIC_TITLES = {
    "termination": "Termination",
    "payment_terms": "Payment terms",
    "confidentiality": "Confidentiality",
    "liability": "Liability",
    "governing_law": "Governing law",
    "renewal": "Renewal",
    "warranty": "Warranty",
    "delivery": "Delivery",
    "penalties": "Penalties",
    "audit": "Audit",
}

TOPIC_PHRASES = {
    "termination": "the right to terminate",
    "payment_terms": "payment terms",
    "confidentiality": "confidential information",
    "liability": "liability limits",
    "governing_law": "the governing law",
    "renewal": "renewal",
    "warranty": "the warranty",
    "delivery": "delivery",
    "penalties": "penalties",
    "audit": "audit rights",
}

QUESTION_TEMPLATE = "What does the contract with {counterparty} say about {topic_phrase}?"

CLAUSE_WORDING = {
    "termination": (
        "Either party may terminate this agreement by giving {days} days written notice to the other party.",
        "The customer may terminate the services at any time, provided {days} days notice is given in writing.",
    ),
    "payment_terms": (
        "Each invoice is payable within {days} days of the issue date, and every payment is made in euros.",
        "The customer settles undisputed invoices through bank payment {days} days after receipt.",
    ),
    "confidentiality": (
        "Each party keeps all confidential information of the other party secret and uses it only for this agreement.",
        "Confidential information may be shared with advisers who are bound by the same duty, for {days} days after the end of this agreement.",
    ),
    "liability": (
        "The liability of the supplier is capped at {amount} EUR for any single event.",
        "Neither party excludes liability for fraud, and any other liability is capped at {amount} EUR per year for the whole agreement.",
    ),
    "governing_law": (
        "The governing law of this agreement is the law of the place of signing, and its courts hear any dispute.",
        "The governing law is chosen by both parties as the law of the supplier's home country, from {date}.",
    ),
    "renewal": (
        "This agreement renews for one more year unless a party objects {days} days before the anniversary.",
        "Any renewal of the services needs a written order signed by both parties before {date}.",
    ),
    "warranty": (
        "The supplier gives a warranty of {days} days that the services meet the agreed description.",
        "Defects found within the warranty period are fixed by the supplier at no extra cost.",
    ),
    "delivery": (
        "The supplier makes delivery of the work within {days} days of the effective date.",
        "Delivery takes place at the address of the customer, and the risk passes on receipt.",
    ),
    "penalties": (
        "A penalty of {amount} EUR applies for each week of late performance by the supplier.",
        "Penalties for late performance are deducted from the next invoice and do not exceed {amount} EUR.",
    ),
    "audit": (
        "The customer may audit the records of the supplier once a year with {days} days notice.",
        "Audit rights cover only the records that relate to this agreement.",
    ),
}
