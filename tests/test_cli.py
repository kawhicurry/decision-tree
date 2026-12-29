"""Black-box tests: a fresh CLI process for every operation, no user state."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from demo import demo, rollout


@pytest.fixture
def cli(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("DT_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    project, logs, sha = demo(tmp_path / "codex")
    executable = Path(sys.executable).with_name("dt")

    def run(*args, raw=False, error=False):
        command = [executable, *args]
        if not raw:
            command.append("--json")
        result = subprocess.run(
            command,
            cwd=project,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if error:
            assert result.returncode != 0 and not result.stdout
            return json.loads(result.stderr)
        assert result.returncode == 0, result.stderr
        return result.stdout if raw else json.loads(result.stdout)

    assert run("import", ".", "--wait")["changed"] == 6
    return run, project, logs, sha


def test_cli_lineage_and_evidence(cli):
    run, _, logs, sha = cli
    run("bind", "D003", sha)
    direct, parent = run("why", "src/db.py:2")
    assert (direct["id"], parent["id"]) == ("D003", "D001")
    assert direct["blame"] == sha
    assert direct["commits"] == [{"sha": sha, "strength": "explicit"}]
    assert {d["id"] for d in run("impact", parent["id"])} == {"D002", "D003", "D004"}
    assert run("why", "SQLite")[0]["id"] == direct["id"]

    context = run("context", "--file", "src/db.py")
    assert [d["id"] for d in context] == ["D003", "D001"]
    encoded = json.dumps(context, ensure_ascii=False)
    assert str(logs) not in encoded and "demo-notes" not in encoded
    assert '"quote"' not in encoded and "其他你自己决定" not in encoded
    assert context[0]["evidence"] == [e["id"] for e in direct["evidence"]]
    source = context[0]["evidence"][1]
    surrounding = run("evidence", source)
    assert surrounding["id"] == source
    events = surrounding["events"]
    assert [e["line"] for e in events] == [3, 4, 5, 6, 7]
    assert {e["session_id"] for e in events} == {"demo-notes"}
    assert events[2]["id"] == source and "SQLite" in events[2]["quote"]
    assert run("evidence", "missing", error=True)["error"]


def test_cli_review_stats_and_reimport(cli):
    run, *_ = cli
    assert run("stats")["autonomous_review_rate"] == 0
    assert [d["id"] for d in run("list", "--origin", "autonomous")] == ["D006"]
    run("review", "D006", "reject", "--reason", "不需要全文索引")
    reviewed = run("show", "D006")
    assert reviewed["status"] == "rejected"
    assert reviewed["history"][-1]["actor"] == "human"
    assert reviewed["history"][-1]["reason"] == "不需要全文索引"
    assert run("stats")["autonomous_review_rate"] == 1
    assert run("stats")["derived"]["D001"] == 3
    assert run("import")["processed"] == 0
    run("import", "--reextract")
    assert run("show", "D006") == reviewed
    assert run("stats")["total"] == 6


def test_cli_watch_and_exports(cli, tmp_path):
    run, project, logs, _ = cli
    assert run("watch", "--once")["processed"] == 0
    rollout(logs / "second.jsonl", project, "second", [("user", "请添加暗色主题。")])
    watched = run("watch", "--once")
    assert watched["new_events"] == watched["changed"] == 1
    assert run("watch", "--once")["changed"] == 0
    assert run("import")["changed"] == 0
    rows = [json.loads(line) for line in run("export", "jsonl", raw=True).splitlines()]
    assert len(rows) == 7 and rows == run("list")
    path = tmp_path / "notes.md"
    result = run("export", "md", "--session", "second", "-o", path)
    assert result == {"path": str(path), "decisions": 1}
    markdown = path.read_text()
    assert markdown.startswith("# Decision Tree")
    assert "暗色主题" in markdown and "SQLite" not in markdown


def test_invalid_capture_arguments(cli, tmp_path):
    run, *_ = cli
    assert run("import", "--limit", "0", error=True)["error"]
    assert run("watch", "--once", "--interval", "inf", error=True)["error"]
    assert run("import", "--sessions", tmp_path / "absent", error=True)["error"]


def test_json_flag_and_safe_export(cli):
    run, project, logs, _ = cli
    assert run() == run("tree")
    source = logs / "demo.jsonl"
    content = source.read_bytes()
    assert run("export", "md", "-o", source, error=True)["error"]
    assert source.read_bytes() == content
    db = next(project.parent.parent.glob("state/*/tree.db"))
    assert run("export", "jsonl", "-o", db, error=True)["error"]
    assert run("stats")["total"] == 6
    run(
        "review",
        "D002",
        "reason",
        "--reason",
        "<iframe>\n![image](https://example.invalid)",
    )
    markdown = run("export", "md", raw=True)
    assert "<iframe>" not in markdown and "![image]" not in markdown


def test_foreground_edits_share_agent_contract(cli, tmp_path):
    import jsonschema

    run, *_ = cli
    old = run("tree", "--compact")
    assert old["version"] == 1
    assert old["next_folder"] == "F001"
    assert all("evidence" not in row for row in old["decisions"])
    history = run("history")["history"]
    assert history[0]["actor"] == "agent"
    ops = [
        {"op": "mkdir", "id": "F001", "label": "Storage", "parent": "root"},
        {"op": "move", "id": "D003", "parent": "F001"},
    ]
    batch = {"version": 1, "operations": ops}
    jsonschema.validate(batch, run("schema"))
    jsonschema.validate({"operations": ops}, run("schema", "--agent"))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"operations": [{"op": "undo"}]}, run("schema", "--agent"))
    path = tmp_path / "batch.json"
    path.write_text(json.dumps(batch))
    preview = run("apply", path, "--dry-run")
    assert preview["changed"] and preview["dry_run"]
    assert run("tree", "--compact") == old
    assert run("apply", path)["version"] == 2
    assert run("tree", "--compact")["tree"] == preview["tree"]
    assert "版本冲突" in run("apply", path, error=True)["error"]
    assert run("history")["history"][0]["actor"] == "human"
    assert run("rename", "F001", "Data")["changed"]
    assert run("rmdir", "F001", error=True)["error"]
    assert run("move", "D003", "root")["changed"]
    assert run("unlock", "D003")["changed"]
    assert run("rmdir", "F001")["changed"]
    assert run("undo")["changed"]
    assert run("mkdir", "UI", "--parent", "D006")["operations"][0]["id"] == "F002"
    assert run("tree", "--compact")["decisions"] == old["decisions"]


def test_model_off_is_capture_only(cli):
    run, project, logs, _ = cli
    assert run("model")["engine"] == "codex"
    assert run("model", "off")["engine"] == "off"
    rollout(logs / "second.jsonl", project, "second", [("user", "请添加暗色主题。")])
    result = run("import")
    assert result["new_events"] == 1 and result["changed"] == 0
    assert run("organize", "--status")["status"] == "off"
    assert run("organize", error=True)["error"]
    assert "暗色主题" in run("import", "--preview")["next_prompt"]
    assert len(run("organize", "--preview")["decisions"]) == 6
    assert run("mkdir", "手动")["changed"]
    assert run("model", "on")["engine"] == "codex"
    assert run("import", "--wait")["changed"] == 1
    assert run("organize", "--retry", "--wait")["status"] == "idle"
