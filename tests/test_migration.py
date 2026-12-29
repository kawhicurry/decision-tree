"""Upgrade a pre-v1 database including relations, search and historical revisions."""

import sqlite3
from contextlib import closing

import pytest
from demo import demo, rollout

from dt.ingest import ingest
from dt.server import export
from dt.store import Store, dumps, stats


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    monkeypatch.setenv("DT_HOME", str(tmp_path / "db"))
    project, logs, _ = demo(tmp_path)
    store = Store(project)
    ingest(store, [logs])
    store.review("D003", "correct", origin="autonomous", reason="人工核对")
    original = store.raw("D003")

    def snapshot(db, row, at):
        db.execute(
            "insert into revisions(id,at,data,change) values(?,?,?,?)",
            (
                row["id"],
                at,
                dumps(row),
                dumps({"at": at, "actor": "model", "action": "create", "reason": ""}),
            ),
        )

    with store.db as db:
        # Simulate an early suggestion subsequently adopted as D005.
        suggestion = dict(
            store.raw("D005"),
            title="建议增加全文索引",
            origin="unknown",
            status="proposed",
        )
        snapshot(db, suggestion, "2026-02-20T07:00:00+00:00")
        old = store.raw("D006")
        for key, changes in [
            ("D007", {"status": "proposed", "origin": "unknown"}),
            ("D008", {"origin": "unknown"}),
            ("D009", {"speculative": True}),
            ("D010", {"title": "旧提案", "status": "proposed"}),
            ("D011", {"title": "无证据的旧记录", "evidence": []}),
        ]:
            row = dict(old, id=key, **changes)
            db.execute("insert into decisions values (?,?)", (key, dumps(row)))
            db.execute("insert into search values (?,?)", (key, row["title"]))
            snapshot(db, row, old["decided_at"])
            db.execute("insert into relations values (?, 'depends_on', 'D001')", (key,))
        old["relations"].append({"type": "depends_on", "target": "D008"})
        store.save(old, "implement", "model")
        db.execute("pragma user_version=0")
        evidence_count = db.execute("select count(*) from evidence").fetchone()[0]
    store.db.close()
    return project, logs, original, evidence_count


def test_migrate_all_views_and_preserve_ids(legacy):
    project, logs, original, evidence_count = legacy
    store = Store(project)
    with closing(store.db) as db:
        backup = store.folder / "tree.before-v1.db"
        with closing(sqlite3.connect(backup)) as source:
            assert source.execute("select count(*) from decisions").fetchone()[0] == 11
        assert (
            db.execute("select count(*) from evidence").fetchone()[0] == evidence_count
        )
        assert db.execute("select count(*) from search").fetchone()[0] == 6
        assert not store.graph("D008") and not store.graph("D008", False)
        assert not store.items(at="2026-02-20T07:30:00Z")
        items = store.items()
        assert stats(items)["total"] == 6
        assert store.raw("D003") == original
        assert all(h["origin"] != "unknown" for d in items for h in d["history"])
        for kind in ("jsonl", "md", "html"):
            assert "D008" not in export(items, kind)
        with pytest.raises(ValueError):
            store.review("D007", "confirm")
        assert ingest(store, [logs])["changed"] == 0
        rollout(logs / "new.jsonl", project, "later", [("user", "请添加阅读模式。")])
        assert ingest(store, [logs])["changed"] == 1
        assert store.raw("D012")["title"] == "请添加阅读模式"
    again = Store(project)
    with closing(again.db):
        assert stats(again.items())["total"] == 7
        assert again.raw("D003") == original


def test_migration_rollback(legacy, monkeypatch):
    project, *_rest = legacy

    def fail(store):
        store.db.execute("delete from revisions")
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "_clean_legacy", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            Store(project)
    store = Store(project)
    with closing(store.db):
        assert len(store.items()) == 6


def test_invalid_records_blocked(legacy):
    project, _, original, _ = legacy
    store = Store(project)
    with closing(store.db):
        for invalid in (
            {"origin": "unknown"},
            {"status": "proposed"},
            {"speculative": True},
            {"evidence": []},
        ):
            with pytest.raises(ValueError):
                store.save(dict(original, **invalid), "create", "model")
        with pytest.raises(ValueError):
            store.review("D003", "correct", origin="unknown")
        assert store.raw("D003") == original
