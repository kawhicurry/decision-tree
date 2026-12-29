"""Exercise queue interleavings with real SQLite connections, never a live model."""

import fcntl
import json
import sqlite3
from contextlib import closing, suppress
from unittest.mock import Mock

import pytest
from demo import rollout

from dt import ingest, organizer, tree
from dt.store import Store


def folder(label="Data", key="F001"):
    return {"op": "mkdir", "id": key, "label": label, "parent": "root"}


def move(key, parent):
    return {"op": "move", "id": key, "parent": parent}


def synthetic_extract(events, existing):
    return [
        {
            "key": f"K{n}",
            "title": event["quote"],
            "origin": "human",
            "category": "requirement",
            "status": "active",
            "decided_by": "human",
            "decided_at": event["at"],
            "source_id": event["id"],
            "reason": "",
            "alternatives": [],
            "evidence": [event["id"]],
            "relations": [],
        }
        for n, event in enumerate(events, 1)
    ]


@pytest.fixture
def empty(tmp_path, monkeypatch):
    monkeypatch.setenv("DT_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(ingest, "extract", synthetic_extract)
    monkeypatch.setattr(organizer.extract, "run_model", lambda *_: {"operations": []})
    project = tmp_path / "project"
    project.mkdir()
    log = tmp_path / "synthetic.jsonl"
    rollout(
        log,
        project,
        "synthetic",
        [
            ("user", "使用本地存储"),
            ("user", "禁止自动共享"),
            ("user", "支持离线编辑"),
        ],
    )
    store = Store(project)
    peer = Store(project)
    with closing(store.db), closing(peer.db):
        store.setting("engine", "codex")
        yield store, peer, log


@pytest.fixture
def indexed(empty):
    store, peer, log = empty
    paths, _ = ingest.capture(store, [log])
    (events,) = ingest.batches(store, paths)
    with store.db:
        for i, row in enumerate(synthetic_extract(events, []), 1):
            row.pop("key")
            row.update(id=f"D{i:03d}", files=[], review="confirmed", commits=[])
            store.save(row, "create", "human", at=row["decided_at"])
        store.db.executemany(
            "insert into processed values(?, 'codex')",
            [(e["id"],) for e in events],
        )
    return store, peer, log


@pytest.mark.parametrize(
    "forbidden",
    [
        {"op": "rename", "id": "F001", "label": "shared ancestor"},
        move("F001", "root"),
        move("D001", "root"),
        move("D002", "root"),
        move("D001", "D003"),
    ],
)
def test_scoped_worker_cannot_change_hidden_subtrees(indexed, monkeypatch, forbidden):
    store, _, _ = indexed
    tree.apply(
        store,
        [
            folder("Top"),
            folder("Shared", "F002"),
            move("F001", "F002"),
            move("D001", "F001"),
            move("D002", "F001"),
            move("D003", "D001"),
            folder("Private folder", "F003"),
        ],
        actor="agent",
    )
    initial = tree.snapshot(store)

    def model(prompt, schema):
        assert "禁止自动共享" not in prompt and "支持离线编辑" not in prompt
        assert "Private folder" not in prompt
        return {"operations": [folder("must roll back", "F004"), forbidden]}

    monkeypatch.setattr(organizer.extract, "run_model", model)
    organizer.enqueue(store, ["D001"])
    with pytest.raises(RuntimeError):
        organizer.run_pending(store)
    assert tree.snapshot(store) == initial


def test_scoped_worker_may_organize_an_isolated_node(indexed, monkeypatch):
    store, _, _ = indexed
    monkeypatch.setattr(
        organizer.extract,
        "run_model",
        lambda *_: {"operations": [folder(), move("D001", "F001")]},
    )
    organizer.enqueue(store, ["D001"])
    organizer.run_pending(store)
    nodes = tree.snapshot(store)["layout"]["nodes"]
    assert nodes["D001"]["parent"] == "F001"
    assert set(nodes) == {"D001", "F001"}


def disable_before_write(store, peer):
    # sqlite invokes the callback when dispatching BEGIN, just before the
    # first connection acquires its write lock. No sleeps or thread races.
    def trace(sql):
        if sql.strip().upper().startswith("BEGIN"):
            store.db.set_trace_callback(None)
            peer.setting("engine", "off")

    store.db.set_trace_callback(trace)


def test_opt_out_at_layout_commit_discards_result(indexed, monkeypatch):
    store, peer, _ = indexed
    initial = tree.snapshot(store)

    def model(*_):
        disable_before_write(store, peer)
        return {"operations": [folder()]}

    monkeypatch.setattr(organizer.extract, "run_model", model)
    organizer.enqueue(store, ["D001"])
    with suppress(RuntimeError):
        organizer.run_pending(store)
    assert store.engine == "off"
    assert tree.snapshot(store) == initial


def test_opt_out_at_extraction_commit_discards_result(empty, monkeypatch):
    store, peer, log = empty

    def extract(*args, **kwargs):
        disable_before_write(store, peer)
        return synthetic_extract(*args, **kwargs)

    monkeypatch.setattr(ingest, "extract", extract)
    with suppress(RuntimeError):
        ingest.ingest(store, [log], wait=True)
    assert store.engine == "off"
    assert not store.items(links=False)
    assert not store.db.execute("select 1 from processed").fetchone()


@pytest.mark.parametrize("state", ["pending", "running"])
def test_reenabled_scope_does_not_resume_pre_opt_out_job(indexed, monkeypatch, state):
    store, peer, _ = indexed
    organizer.enqueue(store, None)
    with store.db:
        store.db.execute("update organization_jobs set status=?", (state,))
    peer.setting("engine", "off")
    peer.setting("engine", "codex")
    calls = []

    def model(prompt, schema):
        data = json.loads(prompt.removeprefix(organizer.PROMPT))
        calls.append([row["id"] for row in data["decisions"]])
        return {"operations": []}

    monkeypatch.setattr(organizer.extract, "run_model", model)
    organizer.enqueue(store, ["D001"])
    organizer.run_pending(store)
    assert calls == [["D001"]]


def test_running_worker_prevents_duplicate_spawns(indexed, monkeypatch):
    store, _, _ = indexed
    organizer.enqueue(store, ["D001"])
    with store.db:
        store.db.execute("update organization_jobs set status='running'")
    spawn = Mock()
    monkeypatch.setattr(organizer.subprocess, "Popen", spawn)
    with (store.folder / "organize.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for _ in range(3):
            organizer.start(store)
    spawn.assert_not_called()


def test_active_worker_drains_concurrently_enqueued_scope(indexed, monkeypatch):
    store, peer, _ = indexed
    calls = []

    def model(prompt, schema):
        data = json.loads(prompt.removeprefix(organizer.PROMPT))
        calls.append([row["id"] for row in data["decisions"]])
        if len(calls) == 1:
            organizer.enqueue(peer, ["D002"])
        return {"operations": []}

    monkeypatch.setattr(organizer.extract, "run_model", model)
    organizer.enqueue(store, ["D001"])
    organizer.run_pending(store)
    assert calls == [["D001"], ["D002"]]
    assert organizer.status(store)["status"] == "idle"


def test_opt_out_then_reenable_invalidates_in_flight_response(indexed, monkeypatch):
    store, peer, _ = indexed

    def model(*_):
        peer.setting("engine", "off")
        peer.setting("engine", "codex")
        return {"operations": [folder()]}

    monkeypatch.setattr(organizer.extract, "run_model", model)
    organizer.enqueue(store, ["D001"])
    with suppress(RuntimeError):
        organizer.run_pending(store)
    assert not tree.snapshot(store)["layout"]["nodes"]


def test_review_during_organization_invalidates_stale_plan(indexed, monkeypatch):
    store, peer, _ = indexed

    def model(prompt, schema):
        data = json.loads(prompt.removeprefix(organizer.PROMPT))
        if data["decisions"][0]["status"] == "active":
            peer.review("D001", "reject")
            return {"operations": [folder("Active"), move("D001", "F001")]}
        return {"operations": []}

    monkeypatch.setattr(organizer.extract, "run_model", model)
    organizer.enqueue(store, ["D001"])
    with suppress(RuntimeError):
        organizer.run_pending(store)
    assert store.raw("D001")["status"] == "rejected"
    assert not tree.snapshot(store)["layout"]["nodes"]


def test_review_during_replay_blocks_paraphrased_duplicate(indexed, monkeypatch):
    store, peer, log = indexed

    def model(*args, **kwargs):
        rows = synthetic_extract(*args, **kwargs)
        peer.review("D001", "reject")
        rows[0]["title"] = "改写的相同选择"
        return rows

    monkeypatch.setattr(ingest, "extract", model)
    with suppress(RuntimeError):
        ingest.ingest(store, [log], replay=True, wait=True)
    assert store.raw("D001")["status"] == "rejected"
    assert len(store.items(links=False)) == 3


def test_queue_failure_does_not_lose_an_import_batch(empty):
    store, _, log = empty
    # Simulate a failed SQLite job insertion, not a failure to launch a
    # worker after a job is already durably queued.
    store.db.execute("""create temp trigger fail_queue before insert on organization_jobs
        begin select raise(abort,'synthetic enqueue failure'); end""")
    with pytest.raises((sqlite3.Error, RuntimeError)):
        ingest.ingest(store, [log], wait=True)
    assert not store.items(links=False)
    assert not store.db.execute("select 1 from processed").fetchone()
    store.db.execute("drop trigger fail_queue")
    assert ingest.ingest(store, [log], wait=True)["changed"] == 3
