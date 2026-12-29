"""A project directory is an explicit layout, independent of evidence and relations."""

import json
import unicodedata
from collections import defaultdict

from .extract import object_schema
from .parser import redact
from .store import bound, dumps, now


class VersionConflict(ValueError):
    """The caller edited a stale snapshot."""


def _exists(db):
    return (
        db.execute(
            "select 1 from sqlite_master where type='table' and name='tree_layouts'"
        ).fetchone()
        is not None
    )


def _read(db, *, at="", version=None):
    if not _exists(db) or version == 0:
        return 0, {"next_id": 1, "nodes": {}}, None
    if version is not None:
        row = db.execute(
            "select version,layout,previous from tree_layouts where version=?",
            (version,),
        ).fetchone()
        if row is None:
            raise ValueError("找不到历史目录版本")
    else:
        row = db.execute(
            """select version,layout,previous from tree_layouts
               where at <= ? order by version desc limit 1""",
            (at or "Z",),
        ).fetchone()
    if not row:
        return 0, {"next_id": 1, "nodes": {}}, None
    return row[0], json.loads(row[1]), row[2]


def snapshot(store, at=""):
    """The version counts layout edits only, independent of newly imported decisions."""
    version, layout, _ = _read(store.db, at=bound(at, True))
    return {"version": version, "layout": layout}


def history(store):
    if not _exists(store.db):
        return []
    return [
        {"version": v, "at": t, "actor": actor, "operations": json.loads(ops)}
        for v, t, actor, ops in store.db.execute(
            "select version,at,actor,operations from tree_layouts order by version desc"
        )
    ]


def _label(text):
    name = unicodedata.normalize("NFKC", text).strip()
    if (
        not name
        or len(name) > 100
        or name in (".", "..")
        or any(
            unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in text
        )
        or "/" in name
        or "\\" in name
        or redact(name) != name
    ):
        raise ValueError("目录名称无效或包含敏感信息")
    return name


_FIELDS = {
    "mkdir": {"op", "label", "parent"},
    "rename": {"op", "id", "label"},
    "move": {"op", "id", "parent"},
    "rmdir": {"op", "id"},
    "unlock": {"op", "id"},
    "undo": {"op"},
}


def operation_schema(*, agent=False):
    """A versioned edit batch for clients, or the tool subset allowed to a worker."""
    commands = []
    for name, fields in _FIELDS.items():
        if agent and name in ("undo", "unlock"):
            continue
        spec = object_schema(
            op={"type": "string", "enum": [name]},
            **{field: {"type": "string"} for field in sorted(fields - {"op"})},
        )
        if name == "mkdir":
            spec["properties"]["id"] = {"type": "string"}
            if agent:
                spec["required"].append("id")
        commands.append(spec)
    operations = {"type": "array", "items": {"anyOf": commands}}
    if agent:
        return object_schema(operations=operations)
    return object_schema(
        version={"type": "integer", "minimum": 0}, operations=operations
    )


def _operation(raw):
    if type(raw) is not dict or type(raw.get("op")) is not str:
        raise ValueError("目录操作必须为带 op 的对象")
    op = raw["op"]
    required = _FIELDS.get(op)
    fields = set(raw)
    if op == "mkdir":
        fields.discard("id")
    if (
        not required
        or required != fields
        or not all(isinstance(v, str) for v in raw.values())
    ):
        raise ValueError("未知目录操作或参数无效")
    result = dict(raw)
    if "label" in result:
        result["label"] = _label(result["label"])
    return result


def protected_paths(nodes, excluded=()):
    """Changing a locked node's ancestor would also change its full path."""
    protected = set()
    for key in set(excluded) | {key for key, node in nodes.items() if node["locked"]}:
        while key != "root" and key not in protected:
            protected.add(key)
            key = nodes.get(key, {}).get("parent", "root")
    return protected


def _edit(layout, decisions, operations, human, scope):
    nodes = layout["nodes"]
    excluded = decisions - set(scope) if scope is not None else set()
    protected = set() if human else protected_paths(nodes, excluded)
    siblings = {
        (row["parent"], row["label"].casefold()): k
        for k, row in nodes.items()
        if k.startswith("F")
    }

    def known(key):
        return (key in decisions and key not in excluded) or (
            key.startswith("F") and key in nodes
        )

    for command in operations:
        op = command["op"]
        key = command.get("id")
        if op == "mkdir":
            new = f"F{layout['next_id']:03d}"
            if key is not None and key != new:
                raise ValueError(f"新目录编号应为 {new}")
            command["id"] = key = new
            layout["next_id"] += 1
        elif not known(key):
            raise ValueError("节点不存在或不可编辑")
        elif not human and (op == "unlock" or key in protected):
            raise ValueError("代理不能解锁或改变人工锁定的路径")
        elif op in {"rename", "rmdir"} and not key.startswith("F"):
            raise ValueError("只有目录可以重命名或删除")

        old = nodes.get(key, {"parent": "root", "locked": False})
        if op == "unlock":
            if old["locked"]:
                nodes[key] = {**old, "locked": False}
                if key in decisions and old["parent"] == "root":
                    del nodes[key]
            continue
        if op == "rmdir":
            if any(n["parent"] == key for n in nodes.values()):
                raise ValueError("无法删除非空目录")
            del siblings[old["parent"], old["label"].casefold()]
            del nodes[key]
            continue

        parent = command.get("parent", old["parent"])
        if parent != "root" and not known(parent):
            raise ValueError("父节点不存在")
        if op == "move":
            ancestor = parent
            while ancestor != "root":
                if ancestor == key:
                    raise ValueError("移动会形成循环")
                ancestor = nodes.get(ancestor, {}).get("parent", "root")
        updated = {"parent": parent, "locked": human}
        if key.startswith("F"):
            label = command.get("label", old.get("label"))
            if "label" in old:
                del siblings[old["parent"], old["label"].casefold()]
            if (parent, label.casefold()) in siblings:
                raise ValueError("同级目录名称重复")
            siblings[parent, label.casefold()] = key
            updated["label"] = label
        if key in decisions and parent == "root" and not human:
            nodes.pop(key, None)
        else:
            nodes[key] = updated


def apply(
    store,
    operations,
    *,
    actor="human",
    version=None,
    dry_run=False,
    scope=None,
    generation=None,
    revision=None,
):
    """Validate and atomically append one layout revision per changed batch."""
    if actor not in ("human", "agent") or not isinstance(operations, list):
        raise ValueError("无效的操作者或操作列表")
    if version is not None and (type(version) is not int or version < 0):
        raise ValueError("目录版本必须是非负整数")
    if type(dry_run) is not bool:
        raise ValueError("dry_run 必须为布尔值")
    ops = [_operation(item) for item in operations]
    undo = any(item["op"] == "undo" for item in ops)
    if undo and (actor != "human" or len(ops) != 1):
        raise ValueError("仅允许人工单独执行撤销")
    with store.db as db:
        db.execute("begin immediate")
        if generation is not None:
            store.check_model(generation)
        if revision is not None and revision != store.revision:
            raise VersionConflict("整理期间决策有变动，请刷新后重试")
        current, layout, previous = _read(db)
        if version is not None and version != current:
            raise VersionConflict(f"目录版本冲突，当前版本为 {current}，请刷新后重试")
        # Edits replace node records, so comparing their mappings ignores
        # insertion order as well as IDs created and discarded in one batch.
        before = {"nodes": layout["nodes"].copy(), "next_id": layout["next_id"]}
        if undo:
            if previous is None:
                raise ValueError("没有可撤销的目录编辑")
            # Walk backwards through logical states, not the most recent action.
            # Keep the allocation high-water mark across deletions and undo.
            _, restored, previous = _read(db, version=previous)
            layout["nodes"] = restored["nodes"]
        elif ops:
            decisions = {r[0] for r in db.execute("select id from decisions")}
            _edit(layout, decisions, ops, actor == "human", scope)
            previous = current
        changed = layout["nodes"] != before["nodes"]
        if not changed:
            layout = before
        if changed and not dry_run:
            db.execute("""create table if not exists tree_layouts(
                version integer primary key, at text not null, actor text not null,
                operations text not null, layout text not null, previous integer)""")
            current += 1
            db.execute(
                "insert into tree_layouts(version,at,actor,operations,layout,previous) values(?,?,?,?,?,?)",
                (current, now(), actor, dumps(ops), dumps(layout), previous),
            )
        return {
            "version": current,
            "layout": layout,
            "changed": changed,
            "operations": ops,
        }


def hierarchy(items, project, layout=None):
    """Emit one pre-order row per visible node, with no inferred placement."""
    nodes = layout.get("nodes", {}) if layout else {}
    groups = [key for key in nodes if key.startswith("F")]
    keys = groups + [d["id"] for d in items]
    visible = set(keys)
    if len(visible) != len(keys) or "root" in visible:
        raise ValueError("节点编号重复")
    children = defaultdict(list)
    for key in keys:
        parent = nodes.get(key, {}).get("parent", "root")
        # Historical and filtered views can omit a decision that was a parent.
        skipped = set()
        while parent != "root" and parent not in visible:
            if parent in skipped or not parent.startswith("D"):
                raise ValueError("目录有循环或无效父节点")
            skipped.add(parent)
            parent = nodes.get(parent, {}).get("parent", "root")
        children[parent].append(key)
    rows = []
    stack = [("root", None)]
    while stack:
        key, parent = stack.pop()
        row = {
            "id": key,
            "parent": parent,
            "kind": "decision",
            "locked": nodes.get(key, {}).get("locked", False),
        }
        if key == "root":
            row.update(kind="project", label=project)
        elif key.startswith("F"):
            row.update(kind="group", label=nodes[key]["label"])
        rows.append(row)
        stack.extend((child, key) for child in reversed(children[key]))
    if len(rows) != len(keys) + 1:
        raise ValueError("目录有循环或无效父节点")
    return rows


def render(rows, items):
    index = {d["id"]: d for d in items}
    last = {row["parent"]: row["id"] for row in rows}
    lines = []
    prefix = {None: ""}
    for row in rows:
        key, parent = row["id"], row["parent"]
        tail = last[parent] == key
        prefix[key] = prefix[parent] + (("    " if tail else "│   ") if parent else "")
        branch = ("└── " if tail else "├── ") if parent else ""
        if key in index:
            d = index[key]
            title = " ".join(d["title"].splitlines())
            text = f"{key} {title}  [{d['origin']} · {d['status']}]"
        else:
            text = (f"{key} " if parent else "") + row["label"] + "/"
        lines.append(prefix[parent] + branch + text)
    return "\n".join(lines)
