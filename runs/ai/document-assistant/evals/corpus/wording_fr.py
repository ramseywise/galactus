"""French wording for the synthetic corpus.

Names enter text only through the generator's header lines, never through this wording. Clause
variants use the slots {days}, {amount} and {date}. Each variant holds its topic word and one of
" le ", " la ", " les ", " du ", " des ", and avoids capitals inside a sentence.
"""

DOC_TITLES = {
    "invoice": "FACTURE",
    "receipt": "REÇU",
    "contract": "CONTRAT DE PRESTATION",
}

LABELS = {
    "invoice": [
        "Numéro de facture",
        "Fournisseur",
        "Date d'émission",
        "Date d'échéance",
        "Devise",
    ],
    "receipt": ["Commerçant", "Date", "Devise", "Payé par"],
    "contract": ["Contrat", "Contrepartie", "Signé par", "Date d'effet"],
}

TOTAL_LABEL = "Total"

ITEMS = (
    "heures de conseil",
    "licence logicielle",
    "câble réseau",
    "ordinateur portable",
    "lampe de bureau",
    "chaise de bureau",
    "cartouche d'encre",
    "grains de café",
    "séance de formation",
    "plan de maintenance",
    "baie de serveurs",
    "support d'écran",
    "clavier",
    "gants de sécurité",
    "cartons d'emballage",
    "produits d'entretien",
    "rames de papier",
)

ADJUSTMENT_ITEM = "ajustement"

TOPIC_TITLES = {
    "termination": "Résiliation",
    "payment_terms": "Conditions de paiement",
    "confidentiality": "Confidentialité",
    "liability": "Responsabilité",
    "governing_law": "Droit applicable",
    "renewal": "Renouvellement",
    "warranty": "Garantie",
    "delivery": "Livraison",
    "penalties": "Pénalités",
    "audit": "Audit",
}

TOPIC_PHRASES = {
    "termination": "la résiliation",
    "payment_terms": "les conditions de paiement",
    "confidentiality": "les informations confidentielles",
    "liability": "la responsabilité",
    "governing_law": "le droit applicable",
    "renewal": "le renouvellement",
    "warranty": "la garantie",
    "delivery": "la livraison",
    "penalties": "les pénalités",
    "audit": "les droits d'audit",
}

QUESTION_TEMPLATE = "Que prévoit le contrat avec {counterparty} au sujet de {topic_phrase} ?"

CLAUSE_WORDING = {
    "termination": (
        "Chaque partie peut procéder à la résiliation du contrat moyennant un préavis écrit de {days} jours.",
        "Le client peut résilier les services à tout moment avec un préavis de {days} jours.",
    ),
    "payment_terms": (
        "Chaque facture est payée dans les {days} jours suivant sa date d'émission, et le paiement se fait en euros.",
        "Le client règle les factures non contestées par un paiement bancaire {days} jours après réception.",
    ),
    "confidentiality": (
        "Chaque partie garde secrètes toutes les informations confidentielles de l'autre partie et les utilise seulement pour le contrat.",
        "Les informations confidentielles peuvent être transmises aux conseillers tenus du même devoir pendant {days} jours.",
    ),
    "liability": (
        "La responsabilité du fournisseur est limitée à {amount} EUR pour un même événement.",
        "Aucune partie n'exclut la responsabilité en cas de fraude, et toute autre responsabilité est plafonnée à {amount} EUR par an.",
    ),
    "governing_law": (
        "Le droit applicable au contrat est celui du lieu de signature, et les tribunaux de ce lieu jugent le litige.",
        "Le droit applicable est choisi par les deux parties comme le droit du pays du fournisseur, à partir du {date}.",
    ),
    "renewal": (
        "Le contrat se renouvelle pour un an de plus, sauf opposition d'une partie {days} jours avant la date anniversaire.",
        "Tout renouvellement des services exige une commande écrite signée par les deux parties avant le {date}.",
    ),
    "warranty": (
        "Le fournisseur accorde une garantie de {days} jours sur la conformité des services à la description convenue.",
        "Les défauts constatés pendant la période de garantie sont corrigés par le fournisseur sans frais.",
    ),
    "delivery": (
        "Le fournisseur effectue la livraison du travail dans les {days} jours suivant la date d'effet.",
        "La livraison a lieu à l'adresse du client, et le risque passe à la réception.",
    ),
    "penalties": (
        "Une pénalité de {amount} EUR s'applique pour chaque semaine de retard d'exécution du fournisseur.",
        "Les pénalités pour retard d'exécution sont déduites de la prochaine facture et ne dépassent pas {amount} EUR.",
    ),
    "audit": (
        "Le client peut réaliser un audit des registres du fournisseur une fois par an avec un préavis de {days} jours.",
        "Les droits d'audit couvrent seulement les registres liés à la présente convention.",
    ),
}
