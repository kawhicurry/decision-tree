import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from http.client import HTTPConnection

import pytest
from demo import candidate, demo, rollout
from fastapi.testclient import TestClient

from dt import ingest as pipeline
from dt.ingest import ingest
from dt.server import app_for, export
from dt.store import Store, stats, uid


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("DT_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    project, logs, sha = demo(tmp_path)
    s = Store(project)
    yield s, logs, sha
    s.db.close()


def test_idempotent_history_and_reverse(db):
    s, logs, sha = db
    assert ingest(s)["changed"] == 6
    assert ingest(s)["processed"] == 0
    assert s.graph("D001") == {"D002", "D003", "D004"}
    assert [d["id"] for d in s.query(q="离线使用")] == ["D001", "D002"]
    assert len(s.query(at="2026-02-20T08:01:30Z")) == 2
    assert len(s.query(at="2026-02-20")) == 6
    chosen = s.query(at="2026-02-20T08:02:00Z", q="SQLite")[0]
    assert chosen["files"] == [] and chosen["executed_by"] == "unknown"
    assert len(chosen["evidence"]) == 2
    assert (
        s.query(branch="main", session="demo-notes", origin="autonomous")[0]["id"]
        == "D006"
    )
    s.review("D003", "bind", target=sha)
    [line] = s.query(q="src/db.py:2")
    assert line["blame"] == sha
    assert line["commits"] == [{"sha": sha, "strength": "explicit"}]
    assert line["file_links"][0]["strength"] == "direct"
    assert s.query(q=sha[:8])[0]["id"] == "D003"
    assert s.surrounding(line["evidence"][1]["id"])[0]["role"] == "human"
    arch = logs.parent / "archived_sessions"
    logs.rename(arch)
    assert ingest(s)["changed"] == 0
    assert s.items()[0]["evidence"][0]["path"] == str(arch / "demo.jsonl")


def test_manual_history_replay_and_stats(db):
    s, _logs, _ = db
    ingest(s)
    s.review("D003", "correct", origin="autonomous", reason="没有授权")
    s.review("D003", "reason", reason="数据结构简单")
    s.review("D006", "reject", reason="无需索引")
    s.review("D004", "confirm")
    s.review("D002", "supersede", target="D004", reason="已调整")
    with pytest.raises(ValueError):
        s.review("D004", "supersede", target="D001")
    assert ingest(s, replay=True)["changed"] == 0
    rows = s.items()
    assert len(rows) == 6
    assert s.raw("D003")["origin"] == "autonomous"
    assert s.raw("D003")["reason"] == "数据结构简单"
    assert (
        s.raw("D004")["review"] == "confirmed"
        and s.raw("D004")["origin"] == "delegated"
    )
    assert s.query(at="2026-02-20", q="SQLite")[0]["origin"] == "delegated"
    report = stats(rows)
    assert report["autonomous_review_rate"] == 1
    assert report["derived"]["D001"] == 3
    assert {x["reason"] for x in report["overturned"]} == {"无需索引", "已调整"}
    assert [h["action"] for h in s.query(q="SQLite")[0]["history"]] == [
        "create",
        "implement",
        "correct",
        "reason",
    ]


def test_incremental_approval_and_at(db):
    s, logs, _ = db
    f = logs / "demo.jsonl"
    messages = [("assistant", "建议使用 PostgreSQL。")]
    rollout(f, s.root, "only", messages)
    assert ingest(s)["changed"] == 0
    assert not s.items() and not s.query(at="2026-02-20T08:00:00Z")
    messages.extend([("user", "同意。"), ("assistant", "已实现 PostgreSQL。")])
    rollout(f, s.root, "only", messages)
    assert ingest(s)["processed"] == 2
    [current] = s.items()
    assert (current["proposed_by"], current["decided_by"], current["executed_by"]) == (
        "model",
        "human",
        "model",
    )
    assert [h["action"] for h in current["history"]] == [
        "accept",
        "implement",
    ]
    assert not s.items(at="2026-02-20T08:00:59Z")
    assert s.query(at="2026-02-20T08:01:00Z")[0]["executed_by"] == "unknown"
    assert ingest(s)["changed"] == 0


def test_same_batch_approval_rejection(db):
    s, logs, _ = db
    rollout(
        logs / "demo.jsonl",
        s.root,
        "only",
        [
            ("assistant", "我选择 SQLite。"),
            ("patch", "src/db.py"),
            ("user", "同意。"),
            ("user", "不要用 SQLite。"),
        ],
    )
    ingest(s)
    [d] = s.items()
    assert d["origin"] == "autonomous" and d["status"] == "rejected"
    assert [h["action"] for h in d["history"]] == [
        "create",
        "implement",
        "confirm",
        "reject",
    ]
    [old] = s.query(at="2026-02-20T08:02:30Z")
    assert old["review"] == "confirmed" and len(old["evidence"]) == 3
    assert not s.query(at="2026-02-20T08:03:00Z")


def test_scoped_preview_and_retry(db, monkeypatch):
    s, logs, _ = db
    f = logs / "test.jsonl"
    rollout(f, s.root, "other", [("user", "请使用 MY_PRIVATE_PROJECT。")])
    assert "MY_PRIVATE_PROJECT" in ingest(s, [f], True)["next_prompt"]
    seen = []

    original = pipeline.extract

    def fail(events, existing):
        seen.append(pipeline.preview(events, existing))
        raise RuntimeError("offline")

    monkeypatch.setattr(pipeline, "extract", fail)
    s.setting("engine", "codex")
    scope = [logs / "demo.jsonl"]
    prompt = ingest(s, scope, True)["next_prompt"]
    assert "MY_PRIVATE_PROJECT" not in prompt and str(logs) not in prompt
    with pytest.raises(RuntimeError):
        ingest(s, scope)
    assert [prompt] == seen and ingest(s, scope, True)["next_prompt"] == prompt
    s.setting("engine", "off")
    assert ingest(s, [f])["processed"] == 0
    s.setting("engine", "codex")
    monkeypatch.setattr(pipeline, "extract", original)
    assert ingest(s, [f])["changed"] == 1
    assert ingest(s, scope, True)["next_prompt"] == prompt


def test_api_and_offline_isolation(db):
    s, logs, sha = db
    ingest(s)
    client = TestClient(app_for(s.root), base_url="http://127.0.0.1:8731")
    assert client.get("/api/projects").status_code == 404
    data = client.get("/api/data", params={"q": "SQLite"}).json()
    assert data["project"] == s.root.name
    [d] = data["decisions"]
    e = d["evidence"][1]
    assert e in client.get("/api/evidence", params={"id": e["id"]}).json()["events"]
    assert client.get("/api/data?project=../../").status_code == 400
    assert client.get("/api/data", params={"at": "wrong"}).status_code == 400
    assert client.get("/api/data", headers={"Host": "other.site"}).status_code == 400
    change = {
        "id": d["id"],
        "action": "reason",
        "reason": "private text</script><script>oops()",
    }
    assert (
        client.post(
            "/api/review",
            json=change,
            headers={"Origin": "https://other.site"},
        ).status_code
        == 403
    )
    sibling = s.root.parent / "other"
    sibling.mkdir()
    other = TestClient(app_for(sibling), base_url="http://127.0.0.1:9000")
    assert other.get("/api/data").json()["decisions"] == []
    assert other.get("/api/evidence", params={"id": e["id"]}).status_code == 400
    params = {"project": uid(s.root)}
    assert other.get("/api/data", params=params).status_code == 400
    assert (
        other.get("/api/evidence", params={**params, "id": e["id"]}).status_code == 400
    )
    assert other.post("/api/review", params=params, json=change).status_code == 400
    assert (
        client.post("/api/review", params={"project": ""}, json=change).status_code
        == 400
    )
    assert s.raw(d["id"])["reason"] != change["reason"]
    assert client.post("/api/review", json=change).status_code == 200
    s.review("D003", "bind", target=sha)
    items = s.items()
    share = export(items, "html")
    assert all(
        x not in share
        for x in (
            "private text",
            "我选择 SQLite",
            str(logs),
            "src/db.py",
            sha,
            "demo-notes",
        )
    )
    full = export(items, "html", True)
    assert "我选择 SQLite" in full and "private text</script>" not in full
    assert len(export(items, "jsonl").splitlines()) == 6
    assert "D003" in export(items, "md")


def test_stop_hook_runs_detached_and_respects_recursion(db):
    s, _logs, _ = db
    cmd = [sys.executable, "-I", "-m", "dt.cli", "-p", str(s.root), "hook"]
    body = json.dumps({"hook_event_name": "Stop", "cwd": str(s.root)})
    subprocess.run(
        cmd,
        input=body,
        text=True,
        env={**os.environ, "DT_EXTRACTING": "1"},
        check=True,
        cwd=s.root,
    )
    assert not s.items()
    subprocess.run(cmd, input=body, text=True, check=True, cwd=s.root)
    for _ in range(100):
        if s.items():
            break
        time.sleep(0.05)
    assert len(s.items()) == 6


def test_cross_session_supersession_preserves_past(db):
    s, logs, _ = db
    f = logs / "demo.jsonl"
    rollout(f, s.root, "a", [("user", "使用 SQLite。")])
    assert ingest(s)["changed"] == 1
    later = logs / "next.jsonl"
    rollout(later, s.root, "b", [("user", "把 SQLite 改为 PostgreSQL。")])
    later.write_text(later.read_text().replace("2026-02-20", "2026-02-21"))
    assert ingest(s)["changed"] == 1
    [old, new] = s.items()
    assert old["status"] == "superseded"
    assert old["history"][-1]["previous_status"] == "active"
    assert new["relations"] == [{"type": "supersedes", "target": old["id"]}]
    assert s.query(at="2026-02-20T23:59:59Z")[0]["status"] == "active"
    assert s.query(at="2026-02-22T00:00:00Z") == [new]
    assert stats(s.items())["derived"][old["id"]] == 0


def test_multi_parent_and_conflict(db, monkeypatch):
    from dt import extract as backend

    s, logs, _ = db
    rollout(
        logs / "demo.jsonl",
        s.root,
        "one",
        [
            ("user", "支持离线。"),
            ("user", "请使用本地存储。"),
            ("assistant", "我选择 SQLite。"),
        ],
    )

    def model(prompt):
        events = json.loads(prompt[len(backend.PROMPT) :])["events"]
        choices = [
            candidate(e, e["quote"], f"K{i}", "human" if i < 2 else "autonomous")
            for i, e in enumerate(events)
        ]
        choices[2]["relations"] = [
            {"type": "implements", "target": "K0"},
            {"type": "conflicts_with", "target": "K1"},
            {"type": "depends_on", "target": "not-real"},
        ]
        return choices

    monkeypatch.setattr(backend, "_codex", model)
    s.setting("engine", "codex")
    ingest(s)
    assert s.graph("D003", False) == {"D001", "D002"}
    assert s.graph("D001") == {"D003"}
    assert "与人工选择冲突" in s.items()[2]["flags"]
    s.review("D003", "correct", origin="inferred", reason="推导")
    assert s.items()[2]["history"][-1]["previous_origin"] == "autonomous"
    assert s.items()[2]["history"][-1]["origin"] == "inferred"
    assert ingest(s, replay=True)["changed"] == 0


def test_opt_out_prevents_next_batch(db, monkeypatch):
    s, logs, _ = db
    rollout(logs / "next.jsonl", s.root, "new", [("user", "请使用另一个主题。")])
    calls = []

    def batch(events, existing):
        calls.append(events)
        s.setting("engine", "off")
        return []

    s.setting("engine", "codex")
    monkeypatch.setattr(pipeline, "extract", batch)
    with pytest.raises(RuntimeError, match="停用"):
        ingest(s)
    assert len(calls) == 1


def test_cli_project_discovery(db, tmp_path):
    s, _, _ = db

    def project(cwd, *args):
        output = subprocess.check_output(
            [sys.executable, "-I", "-m", "dt.cli", *args, "model", "status", "--json"],
            cwd=cwd,
            text=True,
        )
        return json.loads(output)["project"]

    # Even if an inner directory has its own explicitly created index, Git
    # commands without a project selector refer to the enclosing worktree.
    sub = s.root / "src"
    assert project(sub, "-p", ".") == str(sub)
    assert project(sub) == str(s.root)
    outside = tmp_path / "plain"
    inner = outside / "inner"
    deep = inner / "deep"
    deep.mkdir(parents=True)
    assert project(outside) == str(outside)
    assert project(deep) == str(outside)
    assert project(deep, "-p", "..") == str(inner)
    assert project(deep) == str(inner)


@contextmanager
def running_project(root, *args):
    log = root / "server.log"
    with (
        log.open("wb") as output,
        subprocess.Popen(
            [sys.executable, "-I", "-m", "dt.cli", "-p", str(root), "serve", *args],
            cwd=root,
            stderr=output,
            stdout=output,
        ) as server,
    ):
        try:
            for _ in range(200):
                match = re.search(
                    r"Uvicorn running on http://127\.0\.0\.1:(\d+)", log.read_text()
                )
                if match:
                    yield int(match[1])
                    return
                if server.poll() is not None:
                    break
                time.sleep(0.05)
            pytest.fail(log.read_text())
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()


def test_serve_independent_ports_and_projects(db, tmp_path):
    s, _, _ = db
    ingest(s)
    second = tmp_path / "other"
    second.mkdir()

    def read(port):
        client = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            client.request("GET", "/api/data")
            return json.load(client.getresponse())
        finally:
            client.close()

    with running_project(s.root) as first, running_project(second) as fallback:
        assert first != fallback and fallback != 8731
        assert read(first)["project"] == s.root.name
        assert read(fallback)["project"] == second.name
        assert not read(fallback)["decisions"]
        with running_project(s.root, "--port", "0") as dynamic:
            assert dynamic not in (0, first, fallback)
            assert len(read(dynamic)["decisions"]) == 6
        assert len(read(first)["decisions"]) == 6


@pytest.mark.parametrize("split", [True, False])
def test_multiple_patch_timeline(db, split):
    s, logs, _ = db
    path = logs / "demo.jsonl"
    entries = [("assistant", "我选择 SQLite。")]
    if split:
        rollout(path, s.root, "multi", entries)
        ingest(s)
    entries.extend([("patch", "db.py"), ("patch", "schema.py")])
    rollout(path, s.root, "multi", entries)
    ingest(s)
    [current] = s.items()
    assert current["files"] == ["db.py", "schema.py"]
    assert current["executed_at"].startswith("2026-02-20T08:01:00")
    assert [h["action"] for h in current["history"]] == [
        "create",
        "implement",
        "implement",
    ]
    [first] = s.query(at="2026-02-20T08:01:15Z")
    assert first["files"] == ["db.py"]
    assert len(first["evidence"]) == 2
    assert ingest(s)["changed"] == 0


def test_replaced_log_preview_excludes_stale_rows(db):
    s, logs, _ = db
    path = logs / "demo.jsonl"

    def write(text):
        rollout(path, s.root, "same-id", [("user", text)])
        path.write_text(
            path.read_text().replace('"role": "user"', '"role": "user", "id": "msg1"')
        )

    write("请使用 OLD_CHOICE。")
    ingest(s)
    write("请使用 NEW_SETTING。")
    prompt = ingest(s, [path], preview_only=True, replay=True)["next_prompt"]
    assert "NEW_SETTING" in prompt and "OLD_CHOICE" not in prompt
    assert s.items()[0]["evidence"][0]["quote"] == "请使用 OLD_CHOICE。"
    assert ingest(s)["changed"] == 1
    assert ingest(s)["processed"] == 0
    assert (
        "OLD_CHOICE"
        not in ingest(s, [path], preview_only=True, replay=True)["next_prompt"]
    )


def test_snapshot_bounds_in_api(db):
    s, _, _ = db
    ingest(s)
    client = TestClient(app_for(s.root), base_url="http://127.0.0.1:8731")
    choice, patch = s.query(q="SQLite")[0]["evidence"][-2:]
    at = choice["at"]
    events = client.get("/api/evidence", params={"id": choice["id"], "at": at}).json()[
        "events"
    ]
    assert events[-1] == choice
    assert (
        client.get("/api/evidence", params={"id": patch["id"], "at": at}).status_code
        == 400
    )
    for params in (
        {"at": "10000-01-01"},
        {"start": "2026-01-02", "end": "2026-01-01"},
        {"origin": "unknown"},
        {"q": "src/db.py:0", "at": at},
    ):
        assert client.get("/api/data", params=params).status_code == 400


def test_review_replacement_is_atomic_and_retired_status_sticks(db):
    s, _, _ = db
    ingest(s)
    s.review("D002", "supersede", target="D004")
    actions = {d["id"]: d["history"][-1] for d in s.items()}
    assert actions["D002"]["at"] == actions["D004"]["at"]
    with pytest.raises(ValueError):
        s.review("D002", "reject")
    s.review("D006", "reject")
    assert s.review("D006", "correct", origin="human")["review"] == "rejected"
