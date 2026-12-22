"""Offline M6.7 publication drill. Count work, never estimate embedding latency.

Run standalone in an isolated process. Only the embedding callback, storage
location and injected final rename failure are substituted for M6.1.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from experiments.m61 import catalog_sync as sync

REVISION = "m67-fixture-v1"
CHANGES = 24
HOT_PRODUCTS = 3


def _require(value, reason):
    if not value:
        raise RuntimeError(reason)


@contextmanager
def _storage(path):
    reencoded = 0

    def encode(texts):
        nonlocal reencoded
        reencoded += len(texts)
        return [[1.0, 0.0] for _ in texts]

    with patch.object(sync, "resources", lambda: (path, REVISION, encode)):
        yield lambda: reencoded


def _snapshot():
    with (sync.ROOT / "catalog/products.tsv").open(encoding="utf-8") as stream:
        return {
            "products": [
                dict(row, publish_status=1)
                for row in csv.DictReader(stream, delimiter="|")
            ]
        }


def _burst(path, approved, coalesce):
    snapshot = _snapshot()
    publications = 0
    with _storage(path) as count:
        version = sync.refresh_catalog(snapshot, approved, "")
        initial = count()
        for i in range(CHANGES):
            row = snapshot["products"][i % HOT_PRODUCTS]
            row["description"] = f"公开样例修订 {i + 1}"
            if not coalesce or i == CHANGES - 1:
                version = sync.refresh_catalog(snapshot, approved, version)
                publications += 1
        docs, _, active = sync.reviewed(path, REVISION)
        _require(
            active == version and docs == sync.documents(snapshot, approved),
            "published snapshot differs from last approved export",
        )
        return active, {"publications": publications, "reencoded": count() - initial}


def _faults(path, approved):
    base = _snapshot()
    first = sync.refresh_catalog(base, approved, "")
    start = Barrier(2, timeout=10)

    def writer(index):
        changed = _snapshot()
        changed["products"][index]["publish_status"] = 0
        start.wait()
        try:
            return sync.refresh_catalog(changed, approved, first)
        except ValueError as error:
            if str(error) != "stale catalogue version":
                raise
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(writer, range(2)))
    docs, _, current = sync.reviewed(path, REVISION)
    expected = sync.documents(base, approved)
    _require(
        results.count(None) == 1 and current in results and current != first,
        "concurrent writers did not produce one unique winner",
    )
    removed = base["products"][results.index(current)]["name"]
    _require(
        docs == {k: v for k, v in expected.items() if k != removed},
        "partial or mixed generation",
    )
    before = path.read_bytes()

    def reject(titles, previous, reason):
        try:
            sync.refresh_catalog(base, titles, previous)
        except ValueError as error:
            if str(error) != reason:
                raise
        else:
            raise RuntimeError("unexpectedly accepted rejected batch")
        _require(path.read_bytes() == before, "rejected publish changed live file")

    reject(approved, first, "stale catalogue version")
    reject(approved - {removed}, current, "unapproved product title")

    class SwitchFailure(OSError):
        pass

    def fail(source, destination):
        _require(
            destination == path and sync.reviewed(source, REVISION)[2] == first,
            "rollback candidate not fully staged",
        )
        raise SwitchFailure("injected rename failure")

    # Replace only the publisher's os binding, never os.replace process-wide.
    with patch.object(sync, "os", SimpleNamespace(replace=fail)):
        try:
            sync.refresh_catalog(base, approved, current)
        except SwitchFailure:
            pass
        else:
            raise RuntimeError("switch failure was not propagated")
    _require(path.read_bytes() == before, "failed switch changed active generation")
    restored = sync.refresh_catalog(base, approved, current)
    docs, _, active = sync.reviewed(path, REVISION)
    _require(restored == active == first and docs == expected, "rollback mismatch")
    return {
        "writers": len(results),
        "accepted": results.count(current),
        "stale": results.count(None),
        "late_rejected": True,
        "unapproved_rejected": True,
        "switch_preserved_bytes": True,
        "rollback_verified": True,
    }


def probe():
    approved = frozenset(row["name"] for row in _snapshot()["products"])
    with TemporaryDirectory() as directory:
        root = Path(directory)
        one, per_change = _burst(root / "per-change.db", approved, False)
        two, coalesced = _burst(root / "batch.db", approved, True)
        _require(one == two, "coalescing changed final generation")
        path = root / "race.db"
        with _storage(path):
            faults = _faults(path, approved)
    return {
        "catalogue_size": len(approved),
        "encoder": REVISION,
        "burst": {
            "changes": CHANGES,
            "changed_products": HOT_PRODUCTS,
            "per_change": per_change,
            "coalesced": coalesced,
            "equal_final_generation": True,
        },
        "faults": faults,
    }


if __name__ == "__main__":
    print(json.dumps(probe(), sort_keys=True, indent=2))
