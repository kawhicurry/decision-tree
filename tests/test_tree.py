import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

from demo import demo

from dt.tree import hierarchy, render


def choice(n, *links, title="需求"):
    return {
        "id": f"D{n:03}",
        "title": title,
        "category": "requirement",
        "origin": "human",
        "status": "active",
        "relations": [
            {"type": kind, "target": f"D{target:03}"} for kind, target in links
        ],
    }


def check(rows, items):
    assert rows[0]["kind"] == "project" and rows[0]["parent"] is None
    seen = set()
    for r in rows:
        assert r["id"] not in seen
        if r["id"] != "root":
            assert r["parent"] in seen
        seen.add(r["id"])
    assert {r["id"] for r in rows if r["kind"] == "decision"} == {
        d["id"] for d in items
    }


def test_disconnected_and_shared_children():
    items = [
        choice(1),
        choice(2),
        choice(3, ("depends_on", 1), ("implements", 2), ("derived_from", 4)),
        choice(4, ("conflicts_with", 2)),
        choice(5, ("supersedes", 4), ("implements", 99), title="数据库迁移"),
    ]
    original = deepcopy(items)
    rows = hierarchy(items, "repo")
    check(rows, items)
    parents = {r["id"]: r["parent"] for r in rows}
    assert parents["D003"] == "D004"
    assert not parents["D004"].startswith("D")
    assert not parents["D005"].startswith("D")
    assert original == items


def test_cycles_and_topic_groups():
    items = [
        choice(1, ("depends_on", 2)),
        choice(2, ("implements", 1)),
        choice(3, ("implements", 3)),
        choice(4, title="使用 SQLite"),
        choice(5, title="权限管理"),
        choice(6, title="添加页面"),
    ]
    rows = hierarchy(items, "repo")
    check(rows, items)
    assert next(r for r in rows if r["id"] == "D002")["parent"] == "D001"
    tree = render(rows, items)
    assert "架构与数据/" in tree and "安全与权限/" in tree
    assert "│   ├── D001" in tree and "│   │   └── D002" in tree
    assert render(hierarchy([], "repo"), []) == "repo/"


def test_deep_chain_without_recursion():
    items = [choice(1)] + [choice(n, ("derived_from", n - 1)) for n in range(2, 1501)]
    rows = hierarchy(items, "repo")
    check(rows, items)
    assert rows[-1]["parent"] == "D1499"


def test_default_command_and_json_tree(tmp_path, monkeypatch):
    monkeypatch.setenv("DT_HOME", str(tmp_path / "db"))
    project, logs, _ = demo(tmp_path)

    def run(*args):
        return subprocess.check_output(
            [Path(sys.executable).with_name("dt"), *args], cwd=project, text=True
        )

    run("import", "--sessions", logs)
    result = json.loads(run("tree", "--json"))
    check(result["tree"], result["decisions"])
    assert run() == run("tree") == render(result["tree"], result["decisions"]) + "\n"
    assert run().startswith("field-notes/\n├── D001")
