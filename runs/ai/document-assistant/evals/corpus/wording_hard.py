"""Wording for the hard question set (slice A1): topic synonyms in English.

Each phrase replaces the topic phrase in the question and must share no matching token with its
own clause. `lexical_score` also matches a query token of 5 or more characters as a prefix of a
chunk token, so sharing no whole word is not enough; `tests/test_da_hard_questions.py` checks the
real rule against every clause variant of the topic. No names, no capitals inside a sentence.
"""

SYNONYMS = {
    "termination": "ending the engagement early",
    "payment_terms": "money owed and when",
    "confidentiality": "non-disclosure duties",
    "liability": "financial exposure ceiling",
    "governing_law": "which jurisdiction applies",
    "renewal": "extension for another term",
    "warranty": "assurance of quality",
    "delivery": "dispatch of the goods",
    "penalties": "fines for being behind schedule",
    "audit": "inspection of the books",
}

# Joins two topic phrases in one question, per question language.
AND = {"en": "and", "fr": "et"}

# The unit written after a day count when a clause figure is quoted without a name.
DAYS_UNIT = {"en": "days", "fr": "jours"}
