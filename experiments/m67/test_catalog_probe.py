"""Contracts for the synthetic M6.7 publication drill."""

import pytest

from experiments.m61 import catalog_sync
from experiments.m67 import catalog_probe


def test_probe_exercises_actual_publication_and_restores_resources():
    original = catalog_sync.resources
    results = catalog_probe.probe()
    assert catalog_sync.resources is original
    assert results["catalogue_size"] == 100
    assert results["burst"] == {
        "changes": 24,
        "changed_products": 3,
        "per_change": {"publications": 24, "reencoded": 24},
        "coalesced": {"publications": 1, "reencoded": 3},
        "equal_final_generation": True,
    }
    assert results["faults"] == {
        "writers": 2,
        "accepted": 1,
        "stale": 1,
        "late_rejected": True,
        "unapproved_rejected": True,
        "switch_preserved_bytes": True,
        "rollback_verified": True,
    }


def test_probe_propagates_unexpected_fault_and_restores_resources(monkeypatch):
    original = catalog_sync.resources

    def broken(*args):
        raise OSError("unexpected storage failure")

    monkeypatch.setattr(catalog_sync, "refresh_catalog", broken)
    with pytest.raises(OSError, match="unexpected storage failure"):
        catalog_probe.probe()
    assert catalog_sync.resources is original
