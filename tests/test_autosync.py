"""Test the isolated Stop worker using a fake clock and inherited lock descriptors."""

import json
import os
import shutil
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from demo import rollout

from dt import autosync, organizer
from dt.store import Store


class Clock:
    current = 1767225600.0

    def time(self):
        return self.current

    def sleep(self, seconds):
        self.current += seconds


@pytest.fixture
def job(tmp_path, monkeypatch):
    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setenv("DT_HOME", str(tmp_path / "dt"))
    monkeypatch.setenv("CODEX_HOME", str(home))
    project = tmp_path / "project"
    project.mkdir()
    store = Store(project)
    peer = Store(project)
    clock = Clock()
    launches = []
    calls = []
    workers = []

    def popen(args, **options):
        assert args[:4] == [sys.executable, "-I", "-m", "dt.autosync"]
        assert args[4] == str(project) and options["cwd"] == project
        assert options["env"]["DT_HOME"] == str(tmp_path / "dt")
        assert Path(options["env"]["CODEX_HOME"]).is_relative_to(tmp_path)
        assert options["start_new_session"]
        fd = int(args[5])
        assert options["pass_fds"] == (fd,)
        launches.append(options["env"]["CODEX_HOME"])
        workers.append(os.fdopen(os.dup(fd), "a"))

    def sync(s, ids):
        assert not s.db.in_transaction
        assert autosync.status(peer)["status"] == "running"
        calls.append((clock.time(), os.environ["CODEX_HOME"], ids))

    def run():
        with workers.pop(0) as lock:
            autosync._drain(store, lock)

    monkeypatch.setattr(autosync, "time", clock)
    monkeypatch.setattr(autosync.subprocess, "Popen", popen)
    monkeypatch.setattr(autosync.ingest, "sync_sessions", sync, raising=False)
    with closing(store.db), closing(peer.db):
        yield SimpleNamespace(
            store=store,
            peer=peer,
            clock=clock,
            launches=launches,
            calls=calls,
            workers=workers,
            run=run,
            sync=sync,
            home=str(home),
        )
        for lock in workers:
            lock.close()


def test_stop_trailing_delay_deduplicates_and_rechecks_deadline(job):
    assert autosync.status(job.store)["status"] == "idle"
    start = job.clock.time()
    autosync.schedule(job.store, session_id="a")
    job.clock.sleep(21)
    result = autosync.schedule(job.peer, session_id="b")
    assert result["status"] == "pending"
    assert datetime.fromisoformat(result["due_at"]).timestamp() == start + 51
    sleep = job.clock.sleep

    def later(seconds):
        sleep(seconds)
        if job.clock.time() == start + 50:
            autosync.schedule(job.peer, session_id="a")

    job.clock.sleep = later
    job.run()
    assert job.calls == [(start + 80, job.home, ["a", "b"])]
    assert job.launches == [job.home]
    state = autosync.status(job.peer)
    assert state["status"] == "idle" and state["last_at"] and state["due_at"] is None


def test_in_flight_stop_starts_one_more_batch(job, monkeypatch):
    start = job.clock.time()

    def sync(store, ids):
        job.sync(store, ids)
        if len(job.calls) == 1:
            autosync.schedule(job.peer, session_id="x")
            autosync.schedule(job.peer, session_id="y")

    monkeypatch.setattr(autosync.ingest, "sync_sessions", sync)
    autosync.schedule(job.store, delay=0, session_id="x")
    job.run()
    assert job.launches == [job.home]
    assert job.calls == [(start, job.home, ["x"]), (start + 30, job.home, ["x", "y"])]


def test_legacy_import_does_not_widen_a_different_profile(job, tmp_path, monkeypatch):
    autosync.schedule(job.store, session_id="a")
    autosync.schedule(job.store)
    second = str(tmp_path / "other")
    monkeypatch.setenv("CODEX_HOME", second)
    autosync.schedule(job.store, session_id="b")
    job.run()
    assert [(home, ids) for _, home, ids in job.calls] == [
        (job.home, None),
        (second, ["b"]),
    ]


def test_cancel_waiting_task_and_retry_without_work(job):
    autosync.schedule(job.store, session_id="a")
    assert autosync.cancel(job.peer)["status"] == "idle"
    job.run()
    assert autosync.retry(job.store)["status"] == "idle"
    assert not job.calls and len(job.launches) == 1


def test_opt_out_invalidates_prior_generation(job):
    autosync.schedule(job.store, session_id="old")
    job.peer.setting("engine", "off")
    assert autosync.schedule(job.peer, delay=0, session_id="off")["status"] == "off"
    assert autosync.retry(job.store)["status"] == "off"
    job.peer.setting("engine", "codex")
    autosync.schedule(job.store, delay=0, session_id="new")
    job.run()
    assert [ids for _, _, ids in job.calls] == [["new"]]


@pytest.mark.parametrize("action", ["next", "retry", "cancel"])
def test_failure_is_private_durable_and_never_spins(job, monkeypatch, action):
    def fail(store, ids):
        job.sync(store, ids)
        raise RuntimeError("VERY_PRIVATE_MODEL_OUTPUT")

    monkeypatch.setattr(autosync.ingest, "sync_sessions", fail)
    autosync.schedule(job.store, delay=0, session_id="private-sid")
    job.run()
    state = autosync.status(job.peer)
    assert state["status"] == "error" and state["error"] and not state["due_at"]
    assert "VERY_PRIVATE_MODEL_OUTPUT" not in job.store.get(autosync._KEY)
    assert "private-sid" not in json.dumps(state) and len(job.calls) == 1
    monkeypatch.setattr(autosync.ingest, "sync_sessions", job.sync)
    if action == "cancel":
        autosync.cancel(job.peer)
        assert autosync.retry(job.store)["status"] == "idle"
        assert not job.workers
        return
    if action == "retry":
        autosync.retry(job.peer)
        expected = ["private-sid"]
    else:
        autosync.schedule(job.peer, session_id="second")
        expected = ["private-sid", "second"]
    job.run()
    assert job.calls[-1][2] == expected
    assert autosync.status(job.store)["status"] == "idle"


def test_crash_recovers_in_flight_and_queued_sessions(job, monkeypatch):
    def crash(store, ids):
        autosync.schedule(job.peer, session_id="b")
        raise SystemExit

    monkeypatch.setattr(autosync.ingest, "sync_sessions", crash)
    autosync.schedule(job.store, delay=0, session_id="a")
    with pytest.raises(SystemExit):
        job.run()
    assert autosync.status(job.peer)["status"] == "error"
    monkeypatch.setattr(autosync.ingest, "sync_sessions", job.sync)
    autosync.schedule(job.peer, session_id="c")
    job.run()
    assert len(job.calls) == 1 and sorted(job.calls[0][2]) == ["a", "b", "c"]


def test_pending_worker_crash_is_recoverable(job):
    autosync.schedule(job.store, session_id="a")
    job.workers.pop().close()
    assert autosync.status(job.peer)["status"] == "error"
    autosync.retry(job.peer)
    job.run()
    assert len(job.calls) == 1 and job.calls[0][2] == ["a"]


def test_failed_launch_keeps_original_scope(job, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("private stderr")

    with monkeypatch.context() as mp:
        mp.setattr(autosync.subprocess, "Popen", fail)
        result = autosync.schedule(job.store, session_id="first")
        assert result["status"] == "error" and "private" not in result["error"]
    autosync.retry(job.peer)
    job.run()
    assert job.calls[0][2] == ["first"]


@pytest.mark.parametrize("delay", [-1, None, True, float("inf"), float("nan")])
def test_bad_delay_never_starts_worker(job, delay):
    with pytest.raises(ValueError):
        autosync.schedule(job.store, delay=delay)
    assert not job.launches


def test_detached_worker_uses_original_profile_and_selected_session(
    tmp_path, monkeypatch
):
    assert (
        Path(shutil.which("codex")).resolve()
        == Path(__file__).resolve().parent / "bin" / "codex"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DT_HOME", str(tmp_path / "dt"))
    monkeypatch.setenv("CODEX_HOME", "codex")
    monkeypatch.delenv("DT_EXTRACTING", raising=False)
    project = tmp_path / "project"
    project.mkdir()
    sessions = tmp_path / "codex" / "sessions"
    sessions.mkdir(parents=True)
    rollout(sessions / "a.jsonl", project, "a", [("user", "使用 SQLite。")])
    rollout(sessions / "other.jsonl", project, "other", [("user", "使用其他方案。")])
    store = Store(project)
    with closing(store.db):
        store.setting("engine", "codex")
        store.setting("sync_enabled", "1")
        store.setting("sync_since", "2026-01-01T00:00:00Z")
        autosync.schedule(store, session_id="a", delay=0)
        until = time.monotonic() + 12
        while time.monotonic() < until:
            state = autosync.status(store)
            if state["status"] not in ("pending", "running") and organizer.status(
                store
            )["status"] not in ("pending", "running"):
                break
            time.sleep(0.05)
        assert state["status"] == "idle" and state["last_at"], state
        (decision,) = store.items(links=False)
        assert decision["title"] == "使用 SQLite"
        assert {e["session_id"] for e in decision["evidence"]} == {"a"}


def test_stop_during_failure_retries_once_with_next_batch(job, monkeypatch):
    def fail(store, ids):
        job.sync(store, ids)
        if len(job.calls) == 1:
            autosync.schedule(job.peer, session_id="next")
        raise RuntimeError("private")

    monkeypatch.setattr(autosync.ingest, "sync_sessions", fail)
    autosync.schedule(job.store, session_id="first", delay=0)
    job.run()
    assert [ids for _, _, ids in job.calls] == [["first"], ["next", "first"]]
    assert autosync.status(job.store)["status"] == "error"
