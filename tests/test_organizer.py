"""Integration boundaries between isolated model calls, queue, and user edits."""

import json
import time
from contextlib import closing

import pytest
from demo import demo
from fastapi.testclient import TestClient

from dt import extract, organizer, tree
from dt.ingest import ingest
from dt.server import app_for
from dt.store import Store


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("DT_HOME", str(tmp_path / "state"))
    project, logs, _ = demo(tmp_path)
    store = Store(project)
    with closing(store.db):
        yield store, logs


def settle(store):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        state = organizer.status(store)
        if state["status"] not in ("pending", "running"):
            return state
        time.sleep(0.05)
    pytest.fail("worker did not finish")


def test_default_worker_and_http_share_tree(db):
    store, logs = db
    assert store.engine == "codex"
    assert ingest(store, [logs])["changed"] == 6
    result = settle(store)
    assert result["status"] == "idle" and result["version"] == 1
    assert tree.history(store)[0]["actor"] == "agent"
    client = TestClient(app_for(store.root), base_url="http://127.0.0.1")
    assert client.get("/api/agent").json() == result
    batch = {
        "version": 1,
        "operations": [{"op": "move", "id": "D003", "parent": "D002"}],
    }
    preview = client.post("/api/tree", json={**batch, "dry_run": True}).json()
    assert preview["layout"]["nodes"]["D003"]["locked"] and preview["version"] == 1
    assert client.post("/api/tree", json=batch).json()["version"] == 2
    assert client.post("/api/tree", json=batch).status_code == 409
    assert client.post("/api/tree", json={**batch, "actor": "agent"}).status_code == 422
    assert client.post("/api/organize", json={}).status_code == 202
    assert settle(store)["version"] == 2
    assert tree.history(store)[0]["actor"] == "human"
    data = client.get("/api/data").json()
    assert data["tree"] == tree.hierarchy(
        data["decisions"], store.root.name, tree.snapshot(store)["layout"]
    )
    assert client.get("/api/data?at=2026-02-21").json()["version"] == 0


def test_failed_job_keeps_scope_and_snapshot_for_retry(db, monkeypatch):
    store, logs = db
    ingest(store, [logs], wait=True)
    initial = tree.snapshot(store)
    organizer.enqueue(store, ["D005", "D006"])
    calls = []

    def model(prompt, schema):
        payload = json.loads(prompt.removeprefix(organizer.PROMPT))
        calls.append(payload)
        if len(calls) == 1:
            raise RuntimeError("private model output")
        return {"operations": []}

    monkeypatch.setattr(extract, "run_model", model)
    with pytest.raises(RuntimeError):
        organizer.run_pending(store)
    failure = organizer.status(store)
    assert failure["status"] == "error" and "private" not in failure["error"]
    assert tree.snapshot(store) == initial
    assert organizer.request(store, wait=True, retry=True)["status"] == "idle"
    assert len(calls) == 2 and calls[0] == calls[1]
    assert [d["id"] for d in calls[0]["decisions"]] == ["D005", "D006"]
    assert str(logs) not in str(calls) and "quote" not in str(calls)
    assert tree.snapshot(store) == initial


def test_edit_during_model_call_regenerates_plan(db, monkeypatch):
    store, logs = db
    ingest(store, [logs], wait=True)
    calls = []

    def model(prompt, schema):
        payload = json.loads(prompt.removeprefix(organizer.PROMPT))
        calls.append(payload["version"])
        if len(calls) == 1:
            tree.apply(store, [{"op": "move", "id": "D003", "parent": "D002"}])
            return {"operations": [{"op": "move", "id": "D003", "parent": "D004"}]}
        return {"operations": []}

    monkeypatch.setattr(extract, "run_model", model)
    assert organizer.request(store, wait=True)["status"] == "idle"
    assert calls == [1, 2]
    assert tree.snapshot(store)["layout"]["nodes"]["D003"] == {
        "parent": "D002",
        "locked": True,
    }


def test_no_keyword_fallback_when_codex_missing(db, monkeypatch):
    store, logs = db
    monkeypatch.setenv("PATH", str(logs))
    with pytest.raises(RuntimeError, match="Codex"):
        ingest(store, [logs])
    assert store.revision == 0 and tree.history(store) == []
    assert not store.db.execute("select 1 from processed").fetchone()
    assert ingest(store, [logs], preview_only=True)["next_prompt"]


def test_launch_failure_is_recoverable_without_losing_import(db, monkeypatch):
    store, logs = db

    def broken(*args, **kwargs):
        raise OSError("local process details")

    # Fail only the worker launcher, leaving the test model subprocess available.
    import types

    fake = types.SimpleNamespace(Popen=broken, DEVNULL=organizer.subprocess.DEVNULL)
    monkeypatch.setattr(organizer, "subprocess", fake)
    with pytest.raises(ValueError, match="后台进程启动失败"):
        ingest(store, [logs])
    state = organizer.status(store)
    assert state["status"] == "error" and "local process" not in state["error"]
    assert len(store.items(links=False)) == 6
    assert organizer.request(store, retry=True, wait=True)["status"] == "idle"
    assert tree.history(store)[0]["actor"] == "agent"


def test_orphaned_job_detected_before_worker_can_claim_it(db):
    store, _ = db
    organizer.enqueue(store)
    with store.db:
        store.db.execute("update organization_jobs set at='2000-01-01T00:00:00Z'")
    assert organizer.status(store)["status"] == "error"
    assert organizer.request(store, retry=True, wait=True)["status"] == "idle"
