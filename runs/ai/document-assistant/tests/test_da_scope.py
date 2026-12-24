"""`CompanyScope`: required, non-empty after stripping, no default."""

from __future__ import annotations

import pytest
from document_assistant.records import CompanyScope
from pydantic import ValidationError


def test_company_scope_missing_raises() -> None:
    with pytest.raises(ValidationError):
        CompanyScope()  # type: ignore[call-arg]


def test_company_scope_empty_raises() -> None:
    with pytest.raises(ValidationError):
        CompanyScope(company="")


def test_company_scope_whitespace_only_raises() -> None:
    with pytest.raises(ValidationError):
        CompanyScope(company="   ")


def test_company_scope_strips_and_is_frozen() -> None:
    scope = CompanyScope(company="  acme  ")
    assert scope.company == "acme"
    with pytest.raises(ValidationError):
        scope.company = "other"  # type: ignore[misc]
