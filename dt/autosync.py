"""Debounce Stop events per project and retain the claimed batch until completion."""

import fcntl
import json
import os
import subprocess
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from . import ingest
from .store import Store, dumps, now

_KEY = "autosync_queue"
_INTERRUPTED = "自动同步已中断，下次触发时重试"
_FAILED = "自动同步失败，请检查本地会话和模型配置"


def _load(store):
    state = json.loads(store.get(_KEY, "{}"))
    generation = store.model_generation
    if state.get("generation") != generation or store.engine != "codex":
        return {"generation": generation, "last_at": state.get("last_at")}
    return state


def _save(store, state):
    # Called with the caller's transaction; Store.setting would commit it.
    store.db.execute(
        "insert or replace into settings values(?,?)", (_KEY, dumps(state))
    )


def _summary(store, state):
    due = state.get("due")
    error = state.get("error", "")
    if store.engine != "codex":
        result = "off"
    elif "running" in state:
        result = "running"
    elif due is not None:
        result = "pending"
    elif error:
        result = "error"
    else:
        result = "idle"
    return {
        "status": result,
        "error": error,
        "due_at": datetime.fromtimestamp(due, UTC).isoformat()
        if due is not None
        else None,
        "last_at": state.get("last_at"),
        "last_success": state.get("last_success"),
    }


def _claim(lock):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def status(store):
    state = _load(store)
    if "running" not in state and "due" not in state:
        return _summary(store, state)
    # A probe must never briefly own the worker lock while a scheduler tries
    # to launch. Serialize probes and handovers with the same writer lock.
    with store.db as db:
        db.execute("begin immediate")
        state = _load(store)
        result = _summary(store, state)
        if result["status"] in ("pending", "running"):
            with (store.folder / "autosync.lock").open("a") as lock:
                if _claim(lock):
                    result.update(status="error", error=_INTERRUPTED)
        return result


def cancel(store):
    """Discard waiting work only. An in-flight sync can finish its own batch."""
    with store.db as db:
        db.execute("begin immediate")
        state = _load(store)
        for field in ("pending", "due", "error", "failed"):
            state.pop(field, None)
        if "running" in state:
            with (store.folder / "autosync.lock").open("a") as lock:
                if _claim(lock):
                    state.pop("running")
                    state.pop("cancelled", None)
                else:
                    state["cancelled"] = True
        _save(store, state)
        return _summary(store, state)


def _merge(pending, home, ids):
    # None is an explicit legacy project-wide scan, not an empty filter.
    old = pending.get(home, [])
    pending[home] = (
        None if old is None or ids is None else list(dict.fromkeys(old + ids))
    )


def schedule(store, *, delay=30, session_id=""):
    latest = datetime.max.replace(tzinfo=UTC, microsecond=0).timestamp()
    if type(delay) not in (int, float) or not 0 <= delay < latest - time.time():
        raise ValueError("无效的自动同步延迟")
    if not isinstance(session_id, str) or (session_id and not session_id.strip()):
        raise ValueError("无效的会话编号")
    home = str(
        Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        .expanduser()
        .resolve()
    )
    return _schedule(store, delay, home, session_id)


def retry(store):
    """Retry only previously failed or interrupted work, without expanding scope."""
    return _schedule(store, 0, None, None)


def _schedule(store, delay, home, session_id):
    with (store.folder / "autosync.lock").open("a") as lock:
        with store.db as db:
            db.execute("begin immediate")
            state = _load(store)
            if store.engine != "codex":
                return _summary(store, state)
            launch = _claim(lock)
            pending = state.setdefault("pending", {})
            if launch and "running" in state:
                # No worker owns the claim, so its process must have died.
                interrupted = state.pop("running")
                if not state.pop("cancelled", False):
                    _merge(pending, *interrupted)
            failed = state.pop("failed", {})
            for profile, ids in failed.items():
                _merge(pending, profile, ids)
            if home is not None:
                _merge(pending, home, [session_id] if session_id else None)
                state["due"] = time.time() + delay
            elif not pending or not (launch or failed):
                if launch:
                    state.pop("pending", None)
                    _save(store, state)
                    fcntl.flock(lock, fcntl.LOCK_UN)
                return _summary(store, state)
            elif launch or "due" not in state:
                state["due"] = time.time()
            state.pop("error", None)
            result = _summary(store, state)
            _save(store, state)
        if launch:
            fd = lock.fileno()
            try:
                subprocess.Popen(
                    [
                        sys.executable,
                        "-I",
                        "-m",
                        "dt.autosync",
                        str(store.root),
                        str(fd),
                    ],
                    cwd=store.root,
                    env={
                        **os.environ,
                        "DT_HOME": str(store.folder.parent),
                        "CODEX_HOME": next(iter(pending)),
                    },
                    pass_fds=(fd,),
                    start_new_session=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                with store.db as db:
                    db.execute("begin immediate")
                    state = _load(store)
                    if "pending" in state:
                        state["error"] = _INTERRUPTED
                        state["failed"] = state.pop("pending")
                        state.pop("due", None)
                        _save(store, state)
                    result = _summary(store, state)
                    fcntl.flock(lock, fcntl.LOCK_UN)
        return result


def _drain(store, lock):
    while True:
        with store.db as db:
            db.execute("begin immediate")
            state = _load(store)
            if "due" not in state:
                # Unlock before releasing SQLite's writer lock. A simultaneous
                # schedule either extends this loop or acquires the file lock.
                fcntl.flock(lock, fcntl.LOCK_UN)
                return
            remaining = state["due"] - time.time()
            if remaining <= 0:
                pending = state["pending"]
                home = next(iter(pending))
                ids = pending.pop(home)
                if not pending:
                    state.pop("due")
                    state.pop("pending")
                state["running"] = [home, ids]
                generation = state["generation"]
                _save(store, state)
        if remaining > 0:
            time.sleep(min(remaining, 1.0))
            continue

        # This is a dedicated worker. Restrict each batch to its original
        # Codex home even if the same project is opened from another profile.
        os.environ["CODEX_HOME"] = home
        try:
            store.check_model(generation)
            summary = ingest.sync_sessions(store, ids) or {}
        except Exception:  # noqa: BLE001 - isolate failures at the worker boundary.
            # A tool failure may include session text or credentials.
            store.db.rollback()
            failed = True
        else:
            failed = False
        with store.db as db:
            db.execute("begin immediate")
            state = _load(store)
            if state["generation"] != generation or "running" not in state:
                continue
            state.pop("running")
            state["last_at"] = now()
            if not failed:
                state["last_success"] = {
                    "at": state["last_at"],
                    **{
                        key: summary[key]
                        for key in ("sessions", "processed", "changed")
                        if type(summary.get(key)) is int
                    },
                }
            if failed and not state.get("cancelled"):
                state["error"] = _FAILED
                # A Stop that arrived during this call is also a retry
                # opportunity. Only reuse an existing batch for this profile.
                if home in state.get("pending", {}):
                    _merge(state["pending"], home, ids)
                else:
                    _merge(state.setdefault("failed", {}), home, ids)
            elif not state.get("failed"):
                state.pop("error", None)
            state.pop("cancelled", None)
            _save(store, state)


if __name__ == "__main__":
    project = Store(sys.argv[1])
    with closing(project.db), os.fdopen(int(sys.argv[2]), "a") as inherited:
        _drain(project, inherited)
