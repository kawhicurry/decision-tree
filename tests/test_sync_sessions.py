"""Exercise the Stop ingestion boundary using only synthetic local rollouts."""

import json
from contextlib import closing

import pytest
from demo import candidate, rollout

from dt import extract, ingest, organizer
from dt.store import Store


@pytest.fixture
def synced(tmp_path, monkeypatch):
    monkeypatch.setenv("DT_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    logs = tmp_path / "sessions"
    logs.mkdir()
    (tmp_path / "archived_sessions").mkdir()
    project = tmp_path / "project"
    project.mkdir()
    prompts = []

    def model(prompt):
        data = json.loads(prompt.removeprefix(extract.PROMPT))
        prompts.append(data)
        return [
            candidate(e, e["quote"], f"K{i}", "human")
            for i, e in enumerate(data["events"], 1)
            if not e["context_only"] and e["role"] == "human" and e["at"]
        ]

    monkeypatch.setattr(extract, "_codex", model)
    monkeypatch.setattr(organizer, "start", lambda *a, **kw: None)
    monkeypatch.setattr(ingest.time, "sleep", lambda _: None)
    store = Store(project)
    with closing(store.db):
        store.setting("sync_since", "2026-02-20T08:01:00Z")
        yield store, logs, prompts


def stored(store):
    return {
        json.loads(data)["quote"]
        for (data,) in store.db.execute("select data from evidence")
    }


def test_scoped_sync_excludes_history_even_after_preview(synced):
    store, logs, prompts = synced
    selected = logs / "rollout-2026-a.jsonl"
    archive = logs.parent / "archived_sessions" / "renamed.jsonl"
    other = logs / "b.jsonl"  # Misleading filename.
    rollout(selected, store.root, "a", [("user", "old A"), ("user", "current A")])
    rollout(archive, store.root, "b", [("user", "old B"), ("user", "current B")])
    rollout(other, store.root, "another", [("user", "old C"), ("user", "current C")])
    ingest.ingest(store, [selected], preview_only=True)
    result = ingest.sync_sessions(store, ["a", "b"])
    assert result["processed"] == result["changed"] == result["sessions"] == 2
    assert [e["quote"] for p in prompts for e in p["events"]] == [
        "current A",
        "current B",
    ]
    assert stored(store) == {"old A", "current A", "current B"}
    assert ingest.sync_sessions(store, ["a", "b"])["processed"] == 0
    assert len(prompts) == 2
    # Scoped capture doesn't mark earlier messages processed or hide them
    # from a later, explicit full import of the same files.
    assert ingest.ingest(store, [selected, archive])["processed"] == 2
    assert stored(store) == {"old A", "old B", "current A", "current B"}


def test_sync_context_and_organization_boundary(synced):
    store, logs, prompts = synced
    other = logs / "other.jsonl"
    path = logs / "a.jsonl"
    rollout(other, store.root, "other", [("user", "unrelated transcript")])
    ingest.ingest(store, [other])
    entries = [("user", "before activation"), ("user", "enabled")]
    rollout(path, store.root, "a", entries)
    ingest.sync_sessions(store, ["a"])
    rollout(path, store.root, "a", [*entries, ("user", "next")])
    assert ingest.sync_sessions(store, ["a"])["processed"] == 1
    assert [(e["quote"], bool(e["context_only"])) for e in prompts[-1]["events"]] == [
        ("enabled", True),
        ("next", False),
    ]
    assert "before activation" not in stored(store)
    assert "unrelated transcript" not in json.dumps(prompts[1:])
    assert [
        json.loads(s)
        for (s,) in store.db.execute("select scope from organization_jobs order by id")
    ] == [["D001"], None, None]
    rollout(
        other,
        store.root,
        "other",
        [("user", "unrelated transcript"), ("user", "manual")],
    )
    ingest.ingest(store, [other])
    scope = store.db.execute(
        "select scope from organization_jobs order by id desc limit 1"
    ).fetchone()[0]
    assert json.loads(scope) == ["D001", "D004"]
    assert "enabled" not in json.dumps(prompts[-1])


def test_missing_or_wrong_project_retries_without_broadening(synced):
    store, logs, prompts = synced
    rollout(logs / "a.jsonl", store.root, "a", [("user", "old"), ("user", "allowed")])
    rollout(
        logs / "b.jsonl", logs.parent, "b", [("user", "old"), ("user", "wrong project")]
    )
    rollout(
        logs / "c.jsonl", store.root, "c", [("user", "old"), ("user", "wrong session")]
    )
    with pytest.raises(RuntimeError, match="未找到"):
        ingest.sync_sessions(store, ["a", "b"])
    assert stored(store) == {"allowed"}
    rollout(logs / "b.jsonl", store.root, "b", [("user", "old"), ("user", "recovered")])
    assert ingest.sync_sessions(store, ["a", "b"])["processed"] == 1
    assert stored(store) == {"allowed", "recovered"}
    assert len(prompts) == 2


def test_file_appears_then_finishes_writing(synced, monkeypatch):
    store, logs, prompts = synced
    path = logs / "a.jsonl"
    rollout(path, store.root, "a", [("user", "old"), ("user", "complete")])
    content = path.read_text()
    path.unlink()
    writes = iter([content[:-5], content.rstrip()])
    monkeypatch.setattr(ingest.time, "sleep", lambda _: path.write_text(next(writes)))
    assert ingest.sync_sessions(store, ["a"])["processed"] == 1
    assert stored(store) == {"complete"}
    assert len(prompts) == 1


def test_unknown_time_and_invalid_filter_fail_closed(synced):
    store, logs, prompts = synced
    path = logs / "a.jsonl"
    rollout(path, store.root, "a", [("user", "old"), ("user", "unknown")])
    path.write_text(path.read_text().replace("2026-02-20T08:01:00Z", "invalid"))
    for ids in ([], [""], ["a", None], "a"):
        with pytest.raises(ValueError):
            ingest.sync_sessions(store, ids)
    assert ingest.sync_sessions(store, ["a"])["processed"] == 0
    store.setting("sync_since", "")
    with pytest.raises(RuntimeError):
        ingest.sync_sessions(store, ["a"])
    assert stored(store) == set()
    assert not prompts
    assert ingest.sync_sessions(store, None)["processed"] == 2


def test_filename_without_session_metadata_cannot_authorize_capture(synced):
    store, logs, prompts = synced
    path = logs / "a.jsonl"
    rollout(path, store.root, "a", [("user", "old"), ("user", "untrusted")])
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    del rows[0]["payload"]["id"]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    with pytest.raises(RuntimeError, match="未找到"):
        ingest.sync_sessions(store, ["a"])
    assert not stored(store) and not prompts


def test_disabled_model_cannot_capture(synced):
    store, logs, prompts = synced
    rollout(logs / "a.jsonl", store.root, "a", [("user", "old"), ("user", "current")])
    store.setting("engine", "off")
    with pytest.raises(RuntimeError, match="停用模型"):
        ingest.sync_sessions(store, ["a"])
    assert not stored(store) and not prompts
