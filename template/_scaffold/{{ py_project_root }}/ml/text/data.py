"""Loader for the 20 newsgroups text set, offline by construction.

The only download happens in a separate, named step; every call here passes
`download_if_missing=False`, so a missing cache is an error and never a fetch.
"""

from __future__ import annotations

from pathlib import Path

from sklearn.datasets import fetch_20newsgroups

STRIPPED = ("headers", "footers", "quotes")


class MissingDataError(RuntimeError):
    """The cached archive is absent; the loader refuses to fetch it."""


def load_newsgroups(
    data_home: str | Path, subset: str, remove: tuple[str, ...] = STRIPPED
) -> tuple[list[str], list[int], list[str]]:
    """Return (texts, integer labels, class names) from a local cache only."""
    try:
        bunch = fetch_20newsgroups(
            data_home=str(data_home), subset=subset, remove=remove, download_if_missing=False
        )
    except OSError as exc:
        raise MissingDataError(f"data: missing ({data_home}): {exc}") from exc
    return list(bunch.data), [int(t) for t in bunch.target], list(bunch.target_names)
