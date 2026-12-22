"""Offline publication tests. Only the external embedding model is substituted."""

import json
import sqlite3

import pytest

from experiments.m511 import index
from experiments.m61 import catalog_sync
from shop_agent_stack import product_recall as recall

NAMES = (
    "晨白 陶瓷马克杯",
    "茶间 玻璃滤茶壶",
    "笔立 金属笔筒",
    "熠光 露营灯",
    "净杯 长柄杯刷",
    "识途 行李挂牌",
)
NEW = "云山 便携水壶"


def export(names=NAMES):
    return {
        "products": [
            dict(
                name=name,
                category="用品",
                description="便于携带",
                material="金属",
                specification="白色",
                publish_status=1,
                price="999.99",
                stock=8675309,
            )
            for name in names
        ]
    }


@pytest.fixture
def publish(monkeypatch, tmp_path):
    path = tmp_path / "products-m61.sqlite"
    monkeypatch.setattr(recall, "SOCKET", str(tmp_path / "products.sock"))
    calls = []

    def encode(texts):
        calls.extend(texts)
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(catalog_sync, "resources", lambda: (path, "rev", encode))
    return catalog_sync.refresh_catalog, calls, path


def test_unapproved_title(publish):
    refresh, calls, _ = publish
    with pytest.raises(ValueError, match="unapproved"):
        refresh(export((*NAMES, NEW)), frozenset(NAMES), "")
    assert calls == []
    assert recall.catalogue() == (recall.TITLES, recall.VERSION)


def test_unpublish(publish):
    refresh, calls, path = publish
    approved = frozenset(NAMES)
    first = refresh(export(), approved, "")
    changed = export()
    changed["products"][0]["publish_status"] = 0
    second = refresh(changed, approved, first)
    assert first != second
    assert recall.catalogue() == (tuple(sorted(NAMES[1:])), second)
    docs, vectors, version = index.reviewed(path, "rev")
    assert set(docs) == set(vectors) == set(NAMES[1:]) and version == second
    assert len(calls) == len(NAMES)


@pytest.mark.asyncio
async def test_changed_title(publish):
    refresh, calls, path = publish
    approved = frozenset((*NAMES, NEW))
    old = refresh(export(), approved, "")
    current = refresh(export((*NAMES[1:], NEW)), approved, old)
    assert old != current and len(calls) == len(NAMES) + 1
    names, version = recall.catalogue()
    assert version == current and NEW in names and NAMES[0] not in names
    assert "999.99" not in str(calls) and "8675309" not in str(calls)
    assert "999.99" not in str(index.reviewed(path, "rev")[0])
    result = await recall.select("便携水壶", [], {}, None)
    assert result.targets == (names.index(NEW),)
    assert NEW in recall.Slate(((("水壶",), result.targets),), names).render()
    third = refresh(export((*NAMES, NEW)), approved, current)
    assert third != current and len(calls) == len(NAMES) + 2
    assert set(recall.catalogue()[0]) == approved


def test_failed_refresh_preserves_generation(publish, monkeypatch):
    refresh, _, path = publish
    approved = frozenset((*NAMES, NEW))
    old = refresh(export(), approved, "")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="stale"):
        refresh(export((*NAMES, NEW)), approved, "")
    monkeypatch.setattr(
        catalog_sync, "resources", lambda: (path, "rev", lambda _: [[0.0, 0.0]])
    )
    with pytest.raises(ValueError, match="embeddings"):
        refresh(export((*NAMES, NEW)), approved, old)
    assert path.read_bytes() == before
    assert recall.catalogue() == (tuple(sorted(NAMES)), old)


@pytest.mark.asyncio
async def test_two_items_share_generation(publish):
    refresh, _, path = publish
    approved = frozenset((*NAMES, NEW))
    old = refresh(export(), approved, "")
    names, _ = recall.catalogue()
    versions = []

    async def lookup(q):
        if versions:
            refresh(export((*NAMES, NEW)), approved, old)
        docs, vectors, version = index.reviewed(path, "rev")
        versions.append(version)
        row = index.search(
            q, docs, vectors, [1.0, 0.0], lambda _, ds: [0.95] + [0.0] * (len(ds) - 1)
        )
        return dict(row, version=version)

    with pytest.raises(ValueError, match="index changed"):
        await recall.select("出游用品和餐桌用具", [], {}, None, lookup=lookup)
    assert len(versions) == 2 and versions[0] != versions[1]
    with pytest.raises(ValueError, match="index changed"):
        await recall.select("笔筒", [], {}, None, catalogue=(names, old))


@pytest.mark.asyncio
async def test_wrong_first_version_or_unknown_name(publish):
    refresh, _, path = publish
    current = refresh(export(), frozenset(NAMES), "")
    docs, vectors, _ = index.reviewed(path, "rev")
    row = index.search(
        "旅行", docs, vectors, [1.0, 0.0], lambda _, ds: [0.95] + [0.0] * (len(ds) - 1)
    )

    async def lookup(q):
        return row

    row["version"] = "f" * 64
    with pytest.raises(ValueError, match="index changed"):
        await recall.select("出游用品", [], {}, None, lookup=lookup)
    row["version"] = current
    row["ranked"][0] = NEW
    with pytest.raises(ValueError, match="invalid candidates"):
        await recall.select("出游用品", [], {}, None, lookup=lookup)


def test_corrupt_generation_or_wrong_model_rejected(publish):
    refresh, _, path = publish
    refresh(export(), frozenset(NAMES), "")
    with pytest.raises(ValueError, match="revision"):
        index.reviewed(path, "other")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE vectors SET vec=?", (json.dumps([0.0, 1.0]),))
    with pytest.raises(ValueError):
        index.reviewed(path, "rev")
    with pytest.raises(ValueError):
        recall.catalogue()


@pytest.mark.asyncio
async def test_bad_publication_never_falls_back_to_static_seed(tmp_path, monkeypatch):
    (tmp_path / "products-m61.sqlite").write_bytes(b"truncated")
    monkeypatch.setattr(recall, "SOCKET", str(tmp_path / "products.sock"))
    with pytest.raises(ValueError):
        await recall.select("笔筒", [], {}, None)


def test_changed_content_only_reencodes_one_document(publish):
    refresh, calls, _ = publish
    approved = frozenset(NAMES)
    rows = export()
    first = refresh(rows, approved, "")
    rows["products"][0].update(price="0.98", stock=0)
    assert refresh(rows, approved, first) == first
    rows["products"][0]["material"] = "陶瓷"
    assert refresh(rows, approved, first) != first
    assert len(calls) == len(NAMES) + 1
    assert calls[-1].endswith("陶瓷 白色")


@pytest.mark.parametrize("invalid", [None, 3, "0", False])
def test_invalid_publication_status(publish, invalid):
    refresh, _, _ = publish
    rows = export()
    rows["products"][0]["publish_status"] = invalid
    with pytest.raises(ValueError):
        refresh(rows, frozenset(NAMES), "")


@pytest.mark.asyncio
async def test_all_unpublished_does_not_restore_static_menu(publish):
    refresh, _, path = publish
    first = refresh(export(), frozenset(NAMES), "")
    second = refresh(export(()), frozenset(), first)
    assert recall.catalogue() == ((), second)
    assert index.reviewed(path, "rev") == ({}, {}, second)
    assert not (await recall.select("笔筒", [], {}, None)).targets


def test_deleted_product_cannot_remain_visible(publish):
    refresh, _, _ = publish
    rows = export()
    rows["products"][0]["delete_status"] = 1
    refresh(rows, frozenset(NAMES), "")
    assert NAMES[0] not in recall.catalogue()[0]


def test_final_switch_failure_leaves_old_file(publish, monkeypatch):
    refresh, _, path = publish
    old = refresh(export(), frozenset(NAMES), "")
    before = path.read_bytes()

    def fail_switch(source, destination):
        assert destination == path
        assert recall.catalogue()[1] == old
        assert index.reviewed(source, "rev")[2] != old
        raise OSError("switch failed")

    monkeypatch.setattr(catalog_sync.os, "replace", fail_switch)
    with pytest.raises(OSError, match="switch failed"):
        refresh(export(NAMES[1:]), frozenset(NAMES), old)
    assert path.read_bytes() == before
