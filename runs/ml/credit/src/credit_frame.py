"""The credit frames: provenance, column decisions and loading. Toolkit-free.

Two frames live here. `uci` is the active one. `standin` is the 800-row sample the run
started on, kept as an archive so its old behaviour can still be reproduced.

Named `credit_frame`, not `frame`: lending's `src/` owns the bare name on the test path.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

logger = logging.getLogger("credit.frame")

_DATA_DIR = Path(__file__).resolve().parents[1] / "data"
UCI_DATA = _DATA_DIR / "uci_default_of_credit_card_clients.csv"
STANDIN_DATA = _DATA_DIR / "credit_default.csv"

TARGET = "default"

# --- provenance ---------------------------------------------------------------------
SOURCE_URL = "https://archive.ics.uci.edu/static/public/350/data.csv"
#: Both stated on the dataset's HTML page; the UCI API returns null for these fields.
LICENSE = "CC BY 4.0"
DOI = "10.24432/C55S3H"
CITATION = "Yeh, I-C. (2009). Default of Credit Card Clients. UCI Machine Learning Repository."
#: Features cover April to September 2005; the label is the October 2005 payment.
HORIZON = "one month"
HORIZON_SOURCE = "UCI variables table, column Y ('default payment next month')"

# --- columns ------------------------------------------------------------------------
#: UCI ships `ID, X1..X23, Y`. Written out in full because the repayment columns skip
#: PAY_1 (PAY_0, then PAY_2 to PAY_6), which a generated list would get wrong.
COLUMN_NAMES = {
    "X1": "LIMIT_BAL",
    "X2": "SEX",
    "X3": "EDUCATION",
    "X4": "MARRIAGE",
    "X5": "AGE",
    "X6": "PAY_0",
    "X7": "PAY_2",
    "X8": "PAY_3",
    "X9": "PAY_4",
    "X10": "PAY_5",
    "X11": "PAY_6",
    "X12": "BILL_AMT1",
    "X13": "BILL_AMT2",
    "X14": "BILL_AMT3",
    "X15": "BILL_AMT4",
    "X16": "BILL_AMT5",
    "X17": "BILL_AMT6",
    "X18": "PAY_AMT1",
    "X19": "PAY_AMT2",
    "X20": "PAY_AMT3",
    "X21": "PAY_AMT4",
    "X22": "PAY_AMT5",
    "X23": "PAY_AMT6",
}
PAY_COLUMNS = ["PAY_0", "PAY_2", "PAY_3", "PAY_4", "PAY_5", "PAY_6"]

#: Integer codes with no order. Cast to strings so the toolkit one-hot encodes them;
#: left as integers it would scale them as quantities.
NOMINAL_COLUMNS = ["SEX", "EDUCATION", "MARRIAGE"]

#: Codes present in the data that UCI's dictionary does not define. They are kept as their
#: own values. In PAY_0 alone, -2 and 0 cover 58% of rows, so folding them into a
#: documented level would invent a meaning for most of the frame.
UNDOCUMENTED_PAY_CODES = frozenset({-2, 0})
UNDOCUMENTED_EDUCATION_CODES = frozenset({0, 5, 6})
UNDOCUMENTED_MARRIAGE_CODES = frozenset({0})

IDENTIFIER_COLUMNS = ["ID"]

#: Empty on purpose. Every feature is dated September 2005 or earlier and the label is
#: October 2005, so nothing in the published schema is recorded after the outcome.
LEAKAGE_COLUMNS: list[str] = []
#: The September columns, closest to the label and so the ones to argue about. Under the
#: one-month horizon they are known when the score is made, so they are inputs.
CONSIDERED_AND_KEPT = ["BILL_AMT1", "PAY_AMT1", "PAY_0"]

# --- the archived stand-in ----------------------------------------------------------
STANDIN_IDENTIFIER_COLUMNS = ["uuid"]
#: Possibly recorded after the outcome, never settled. Left in, as the run always had
#: them, and named in a warning. Another reason no stand-in score is a finding.
STANDIN_LEAKAGE_SUSPECTS = ["has_paid", "recovery_debt"]


def prepare_frame(raw: pd.DataFrame) -> pd.DataFrame:
    """Raw UCI frame in, model-ready frame out. No undocumented code is changed."""
    df = raw.rename(columns={**COLUMN_NAMES, "Y": TARGET})
    missing = [c for c in [*COLUMN_NAMES.values(), TARGET] if c not in df.columns]
    if missing:
        raise ValueError(f"not the UCI credit frame: missing columns {missing}")

    n_before = len(df)
    df = df.drop_duplicates(subset=[c for c in df.columns if c not in IDENTIFIER_COLUMNS])
    logger.info("dropped %d duplicate rows", n_before - len(df))

    df = _drop_unlabelled(df)
    df = df.drop(columns=[c for c in IDENTIFIER_COLUMNS + LEAKAGE_COLUMNS if c in df.columns])
    return df.astype(dict.fromkeys(NOMINAL_COLUMNS, str))


def load_frame(path: Path = UCI_DATA) -> pd.DataFrame:
    """The active UCI frame, prepared."""
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found (it is gitignored). Download {SOURCE_URL} and save it there."
        )
    return prepare_frame(pd.read_csv(path))


def load_standin(path: Path = STANDIN_DATA) -> pd.DataFrame:
    """The archived 800-row sample, loaded as the run did before the UCI frame."""
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found (it is gitignored). See docs/PROVENANCE.md for its origin."
        )
    df = _drop_unlabelled(pd.read_csv(path, sep=";"))
    suspects = [c for c in STANDIN_LEAKAGE_SUSPECTS if c in df.columns]
    if suspects:
        logger.warning("stand-in keeps unresolved leakage suspects: %s", suspects)
    # Flags with gaps load as a mix of bool and NaN. The toolkit fills gaps in categorical
    # columns with a string, and its encoder refuses bools and strings together.
    for col in df.columns:
        if not pd.api.types.is_object_dtype(df[col]):
            continue
        is_bool = df[col].map(lambda v: isinstance(v, bool))
        if is_bool.any():
            df[col] = df[col].where(~is_bool, df[col].astype(str))
    return df.drop(columns=[c for c in STANDIN_IDENTIFIER_COLUMNS if c in df.columns])


def provenance() -> dict[str, object]:
    """What the UCI frame is and where it came from, for the summary and the record."""
    return {
        "name": "uci",
        "source_url": SOURCE_URL,
        "license": LICENSE,
        "doi": DOI,
        "citation": CITATION,
        "horizon": HORIZON,
        "horizon_source": HORIZON_SOURCE,
    }


def _drop_unlabelled(df: pd.DataFrame) -> pd.DataFrame:
    """An unlabelled row is not a training example, and filling the label invents outcomes."""
    labelled = df[df[TARGET].notna()].copy()
    if len(labelled) < len(df):
        logger.info("dropped %d unlabelled rows of %d", len(df) - len(labelled), len(df))
    return labelled
