from contextlib import closing
from copy import deepcopy

import pytest

from dt import tree
from dt.store import Store
from dt.tree import VersionConflict, apply, hierarchy, history, render, snapshot


def decision(number):
    return {
        "id": f"D{number:03d}",
        "title": f"SQLite 需求 {number}",
        "category": "architecture",
        "origin": "human",
        "status": "active",
        "evidence": ["E001"],
        "files": [],
        "reason": "",
        "alternatives": [],
        "relations": [{"type": "implements", "target": "D001"}] if number > 1 else [],
    }


def folder(label, parent="root", **extra):
    return {"op": "mkdir", "label": label, "parent": parent, **extra}


def move(key, parent):
    return {"op": "move", "id": key, "parent": parent}


def edit(op, key, **extra):
    return {"op": op, "id": key, **extra}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("DT_HOME", str(tmp_path / "db"))
    project = tmp_path / "project"
    project.mkdir()
    s = Store(project)
    with closing(s.db):
        with s.db:
            for n in range(1, 5):
                s.save(decision(n), "create", "human")
        yield s


def test_only_explicit_placement():
    items = [decision(n) for n in range(1, 9)]
    items[-1]["title"] = "权限和界面"
    original = deepcopy(items)
    rows = hierarchy(items, "repo")
    assert rows[0] == {
        "id": "root",
        "label": "repo",
        "kind": "project",
        "parent": None,
        "locked": False,
    }
    assert all(row["parent"] == "root" and not row["locked"] for row in rows[1:])
    assert [r["id"] for r in rows[1:]] == [d["id"] for d in items]
    assert render(hierarchy([], "repo"), []) == "repo/"
    assert items == original


def test_nested_decisions_project_isolation_and_persistence(store, tmp_path):
    ops = [
        folder(" 数据 ", id="F001"),
        move("D001", "F001"),
        folder("优化", "D001", id="F002"),
        move("D002", "F002"),
        move("D003", "D002"),
        folder("空目录"),
    ]
    original = deepcopy(ops)
    old = store.raw("D002")
    snap = snapshot(store)
    assert snap == {"version": 0, "layout": {"next_id": 1, "nodes": {}}}
    preview = apply(store, ops, actor="agent", version=0, dry_run=True)
    assert preview["changed"] and preview["version"] == 0 and ops == original
    assert snapshot(store) == snap and not history(store)
    saved = apply(store, ops, actor="agent", version=0)
    assert saved["version"] == 1 and saved["layout"] == preview["layout"]
    assert saved["operations"][-1]["id"] == "F003"
    assert store.raw("D002") == old and store.graph("D001") == {"D002", "D003", "D004"}
    assert history(store)[0]["actor"] == "agent"
    with store.db:
        store.save(decision(5), "create", "human")
    reopened = Store(store.root)
    with closing(reopened.db):
        current = snapshot(reopened)
        assert current["version"] == 1 and current["layout"] == saved["layout"]
    items = [decision(i) for i in range(1, 6)]
    rows = hierarchy(items, "repo", saved["layout"])
    assert [r["id"] for r in rows] == [
        "root",
        "F001",
        "D001",
        "F002",
        "D002",
        "D003",
        "F003",
        "D004",
        "D005",
    ]
    assert rows[-1]["parent"] == "root"
    assert not any(r["locked"] for r in rows)
    text = render(rows, items)
    assert (
        "├── F001 数据/" in text and "F002 优化/" in text and "├── F003 空目录/" in text
    )
    subset = hierarchy([decision(3)], "repo", saved["layout"])
    assert {r["id"]: r["parent"] for r in subset} == {
        "root": None,
        "F001": "root",
        "F002": "F001",
        "D003": "F002",
        "F003": "root",
    }
    other = Store(tmp_path)
    with closing(other.db):
        assert snapshot(other) == snap and history(other) == []


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        None,
        {"op": []},
        {"op": "rm"},
        folder(""),
        folder(".."),
        folder("a／b"),
        folder("a\\b"),
        folder("x\ny"),
        folder("token=secret"),
        folder("a", id="F999"),
        folder("a", parent="missing"),
        folder("a", locked=True),
        folder("ＳＱＬ"),
        move("F001", "D001"),
        move("D001", "D001"),
        move("D001", "D999"),
        move("root", "F001"),
        move("D999", "root"),
        edit("rmdir", "D002"),
        edit("rmdir", "F001"),
        edit("rename", "D001", label="other"),
        edit("unlock", "F999"),
        edit("rename", "F002", label="Sql"),
        move("F003", "root"),
        {"op": "undo"},
    ],
)
def test_invalid_batch_never_partially_commits(store, invalid):
    apply(
        store,
        [folder("SQL"), folder("Data"), folder("SQL", "F002"), move("D001", "F001")],
    )
    state = snapshot(store)
    with pytest.raises(ValueError):
        apply(store, [move("D002", "D001"), invalid])
    assert snapshot(store) == state and len(history(store)) == 1


def test_lock_protects_complete_human_path_and_agent_cannot_bypass(store):
    apply(store, [folder("A"), move("D001", "F001")], actor="agent")
    apply(store, [move("D002", "D001"), move("D003", "root"), folder("B")])
    blocked = [
        edit("unlock", "D002"),
        move("D003", "F002"),
        move("D002", "root"),
        move("D001", "F002"),
        edit("rename", "F001", label="C"),
        move("F001", "root"),
        edit("rmdir", "F002"),
        {"op": "undo"},
    ]
    state = snapshot(store)
    for operation in blocked:
        with pytest.raises(ValueError):
            apply(store, [operation], actor="agent")
        assert snapshot(store) == state
    human = state["layout"]["nodes"]
    assert human["D003"] == {"parent": "root", "locked": True}
    assert human["F002"]["locked"] and not human["F001"]["locked"]
    apply(store, [move("D004", "F002")], actor="agent")
    apply(store, [edit("unlock", "D002"), edit("unlock", "D003")])
    assert "D003" not in snapshot(store)["layout"]["nodes"]
    result = apply(
        store,
        [edit("rename", "F001", label="C"), move("D002", "root"), move("D003", "F002")],
        actor="agent",
    )
    assert result["layout"]["nodes"]["F001"]["label"] == "C"
    assert "D002" not in result["layout"]["nodes"]


def test_stale_edit_and_noop(store):
    peer = Store(store.root)
    with closing(peer.db):
        baseline = snapshot(peer)
        assert apply(store, [])["changed"] is False
        assert apply(store, [edit("unlock", "D001")])["changed"] is False
        assert not history(store)
        apply(store, [folder("A")], version=baseline["version"])
        with pytest.raises(VersionConflict):
            apply(peer, [folder("B")], version=baseline["version"])
        assert not apply(peer, [edit("rename", "F001", label="A")])["changed"]
        assert len(history(store)) == 1
        for kwargs in [
            {"actor": "model"},
            {"version": True},
            {"version": -1},
            {"dry_run": "false"},
        ]:
            with pytest.raises(ValueError):
                apply(peer, [], **kwargs)


def test_timeline_and_successive_undo(store, monkeypatch):
    times = iter(f"2026-12-0{i}T10:00:00+00:00" for i in range(1, 9))
    monkeypatch.setattr(tree, "now", lambda: next(times))
    undo = [{"op": "undo"}]
    first = apply(store, [folder("存储")])
    apply(store, [edit("rename", "F001", label="数据")])
    apply(store, [edit("rmdir", "F001")])
    assert snapshot(store, "2026-11-30")["version"] == 0
    assert snapshot(store, "2026-12-01T18:00:00+08:00")["layout"] == first["layout"]
    assert (
        snapshot(store, "2026-12-02T11:00:00Z")["layout"]["nodes"]["F001"]["label"]
        == "数据"
    )
    assert not snapshot(store)["layout"]["nodes"]
    assert apply(store, undo)["layout"]["nodes"]["F001"]["label"] == "数据"
    assert apply(store, undo)["layout"] == first["layout"]
    assert not apply(store, undo)["layout"]["nodes"]
    with pytest.raises(ValueError):
        apply(store, undo)
    assert [h["version"] for h in history(store)] == [6, 5, 4, 3, 2, 1]
    assert snapshot(store, "2026-12-03T12:00:00Z")["version"] == 3
    assert apply(store, [folder("新目录")])["operations"][0]["id"] == "F002"
    assert not apply(store, undo)["layout"]["nodes"]


def test_deep_tree_without_recursion():
    items = [decision(n) for n in range(1, 1501)]
    layout = {
        "nodes": {
            f"D{n:03d}": {"parent": f"D{n - 1:03d}", "locked": False}
            for n in range(2, 1501)
        }
    }
    rows = hierarchy(items, "repo", layout)
    assert len(rows) == 1501 and rows[-1]["parent"] == "D1499"


def test_temporary_folder_does_not_block_undo(store):
    apply(store, [folder("A")])
    temp = apply(store, [folder("B"), edit("rmdir", "F002")])
    assert not temp["changed"] and temp["layout"]["next_id"] == 2
    assert apply(store, [{"op": "undo"}])["layout"]["nodes"] == {}


def test_projection_rejects_invalid_references_and_hidden_cycles():
    for nodes in [
        {"D001": {"parent": "F009"}},
        {"D001": {"parent": "D002"}, "D002": {"parent": "D002"}},
        {"D001": {"parent": "D001"}},
    ]:
        with pytest.raises(ValueError):
            hierarchy([decision(1)], "repo", {"nodes": nodes})
