"""Unit tests for pieces of validation.py that don't require Django/NetBox."""
from decimal import Decimal

import pytest

from netbox_idcp_movein.validation import (
    redundancy_factor,
    lint_cooling_redundancy,
)


class FakeResource:
    def __init__(self, rtype, scope, mode):
        self.resource_type = rtype
        self.sharing_scope = scope
        self.redundancy_mode = mode

    def __str__(self):
        return f"FakeResource<{self.resource_type},{self.sharing_scope},{self.redundancy_mode}>"


def test_redundancy_factor_n():
    assert redundancy_factor("N", 1) == Decimal("1.0")


def test_redundancy_factor_n_plus_1():
    assert redundancy_factor("N+1", 2) == Decimal("1") / Decimal("2")
    assert redundancy_factor("N+1", 4) == Decimal("3") / Decimal("4")


def test_redundancy_factor_2n():
    assert redundancy_factor("2N", 1) == Decimal("0.5")


def test_redundancy_factor_n_plus_1_degenerate():
    assert redundancy_factor("N+1", 1) == Decimal("0")


def test_redundancy_factor_unknown():
    with pytest.raises(ValueError):
        redundancy_factor("foo", 1)


def test_lint_warns_on_shared_cooling_n():
    r = FakeResource("cooling", "rack_cluster", "N")
    warnings = lint_cooling_redundancy(r)
    assert warnings and "N+1" in warnings[0]


def test_lint_silent_on_n_plus_1():
    r = FakeResource("cooling", "rack_cluster", "N+1")
    assert lint_cooling_redundancy(r) == []


def test_lint_silent_on_per_rack_cooling():
    r = FakeResource("cooling", "rack", "N")
    assert lint_cooling_redundancy(r) == []


def test_lint_silent_on_non_cooling():
    r = FakeResource("power", "rack_cluster", "N")
    assert lint_cooling_redundancy(r) == []
