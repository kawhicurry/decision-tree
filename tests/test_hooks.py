"""Exercise only project-specific hook handlers in an isolated Codex home."""

import json
import os
import shlex
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from demo import rollout

from dt import autosync, hooks
from dt.store import Store


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("DT_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    root = tmp_path / "notes ' and $"
    root.mkdir()
    (root / ".codex").mkdir()
    store = Store(root)
    with closing(store.db):
        yield store, root / ".codex" / "hooks.json"


def test_enable_idempotent_merge_and_disable(project):
    store, path = project
    other = {
        "description": "keep",
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "echo example"}]}],
            "SessionStart": [],
        },
    }
    path.write_text(json.dumps(other))
    first = hooks.manage(store, "enable")
    assert first["enabled"] and first["delay"] == 30 and first["since"]
    config = json.loads(path.read_text())
    original = path.read_bytes()
    assert len(config["hooks"]["Stop"]) == 2
    assert config["hooks"]["Stop"][1] == hooks.config(store.root)["hooks"]["Stop"][0]
    assert shlex.split(hooks.command(store.root))[-3:] == [
        str(store.root),
        "hook",
        "--managed",
    ]
    second = hooks.manage(store, "enable", delay=10)
    assert second["delay"] == 10 and second["since"] == first["since"]
    assert path.read_bytes() == original
    assert not hooks.manage(store, "disable")["enabled"]
    assert json.loads(path.read_text()) == other
    assert hooks.manage(store, "status", check=True)["hook_trust"] == "absent"


@pytest.mark.parametrize(
    "bad",
    [
        "no JSON",
        "[]",
        '{"hooks":{"Stop":"unexpected"}}',
        '{"hooks":{"Stop":[{"hooks":[0]}]}}',
    ],
)
def test_refuse_to_overwrite_invalid_config(project, bad):
    store, path = project
    path.write_text(bad)
    with pytest.raises(ValueError):
        hooks.manage(store, "enable")
    assert path.read_text() == bad
    assert not store.get("sync_enabled")


def test_do_not_follow_hooks_symlink(project):
    store, path = project
    dest = store.root.parent / "user.json"
    dest.write_text("{}")
    path.symlink_to(dest)
    with pytest.raises(ValueError):
        hooks.manage(store, "enable")
    assert dest.read_text() == "{}"


def test_project_filter_and_no_implicit_full_scan(project, monkeypatch):
    store, _ = project
    root = store.root
    nested = root / "nested"
    (nested / ".git").mkdir(parents=True)
    calls = []
    monkeypatch.setattr(autosync, "schedule", lambda s, **kw: calls.append(kw))
    monkeypatch.setenv("PATH", os.environ["PATH"])
    hooks.manage(store, "enable", delay=20)
    event = {"hook_event_name": "Stop", "cwd": str(root), "session_id": "s1"}
    for override in (
        {"hook_event_name": "UserPromptSubmit"},
        {"cwd": str(root.parent)},
        {"cwd": str(nested)},
        {"cwd": "."},
        {"session_id": ""},
        {"session_id": None},
    ):
        hooks.receive(root, event | override, managed=True)
    with monkeypatch.context() as patch:
        patch.setenv("DT_EXTRACTING", "1")
        hooks.receive(root, event, managed=True)
    assert not calls
    hooks.receive(root, event, managed=True)
    assert calls == [{"delay": 20, "session_id": "s1"}]
    hooks.manage(store, "disable")
    hooks.receive(root, event, managed=True)
    assert len(calls) == 1


def test_sync_cli_dispatches_only_new_messages(project):
    store, path = project

    def cli(*args):
        return json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "dt.cli",
                    "-p",
                    str(store.root),
                    *args,
                    "--json",
                ],
                cwd=store.root,
            )
        )

    cfg = cli("sync", "enable", "--delay", "0")
    home = Path(os.environ["CODEX_HOME"])
    logs = home / "sessions"
    logs.mkdir(parents=True)
    source = logs / "second.jsonl"
    rollout(source, store.root, "second", [("user", "old"), ("user", "new")])
    entries = [json.loads(line) for line in source.read_text().splitlines()]
    entries[-1]["timestamp"] = (
        datetime.fromisoformat(cfg["since"]) + timedelta(seconds=1)
    ).isoformat()
    source.write_text("".join(json.dumps(record) + "\n" for record in entries))
    assert cli("hook", "--print-config") == json.loads(path.read_text())
    program = json.loads(path.read_text())["hooks"]["Stop"][0]["hooks"][0]["command"]
    body = json.dumps(
        {"hook_event_name": "Stop", "cwd": str(store.root), "session_id": "second"}
    )
    response = subprocess.run(
        shlex.split(program),
        cwd=store.root,
        input=body,
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    )
    assert not response.stdout and not response.stderr
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not autosync.status(store)["last_at"]:
        time.sleep(0.05)
    summary = cli("sync", "status")
    assert summary["last_at"] and summary["status"] == "idle"
    assert summary["last_success"] == {
        "at": summary["last_at"],
        "sessions": 1,
        "processed": 1,
        "changed": 1,
    }
    assert [d["title"] for d in store.items(links=False)] == ["new"]
    assert not cli("sync", "disable")["installed"]


def test_disabled_model_stays_off(project):
    store, path = project
    store.setting("engine", "off")
    with pytest.raises(ValueError, match="关闭"):
        hooks.manage(store, "enable")
    assert store.engine == "off" and not path.exists()


def test_reenable_after_model_off_resets_boundary(project):
    store, _ = project
    hooks.manage(store, "enable")
    store.setting("sync_since", "2024-01-01T00:00:00+00:00")
    store.setting("engine", "codex")
    assert store.get("sync_since").startswith("2024-")
    store.setting("engine", "off")
    store.setting("engine", "codex")
    assert not store.get("sync_since").startswith("2024-")
