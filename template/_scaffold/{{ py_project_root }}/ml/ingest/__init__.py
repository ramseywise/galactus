"""Ingest stage — the data contract, checked before anything is assumed.

First in the stage order (naming.md §3). Owns schema checks, dtype assertions,
null policy, and row-count gates; owns no transformation. Nothing here imputes,
encodes, or coerces — a stage that repairs its input cannot report whether the
input was valid.
"""

from __future__ import annotations

from ml.ingest.contract import (
    ContractCheck,
    DataContractError,
    check_contract,
    infer_contract,
)
from ml.ingest.incremental import (
    IncrementalBatch,
    WatermarkCorruptError,
    WatermarkRegressionError,
    WatermarkStore,
    read_incremental,
)
from ml.ingest.readers import (
    IngestRefused,
    IngestTooLargeError,
    read_csv_checked,
    read_parquet_checked,
    read_sql_checked,
)

__all__ = [
    "ContractCheck",
    "DataContractError",
    "IncrementalBatch",
    "IngestRefused",
    "IngestTooLargeError",
    "WatermarkCorruptError",
    "WatermarkRegressionError",
    "WatermarkStore",
    "check_contract",
    "infer_contract",
    "read_csv_checked",
    "read_incremental",
    "read_parquet_checked",
    "read_sql_checked",
]
