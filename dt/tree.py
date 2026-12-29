"""Project-wide tree projection. Presentation branches never change source relations."""

import re
from collections import defaultdict

# Derived choices and concrete implementations are more useful parents than
# prerequisites. Conflicts and replacements are cross-references, not hierarchy.
PRIORITY = {"derived_from": 0, "implements": 1, "depends_on": 2}
TOPICS = [
    (
        "安全与权限",
        r"权限|授权|认证|安全|隐私|脱敏|加密|security|permission|auth|privacy",
    ),
    (
        "界面与交互",
        r"界面|交互|可视化|页面|展示|前端|按钮|布局|UI\b|frontend|react\b|design",
    ),
    (
        "测试与验证",
        r"测试|盲测|验证|验收|评测|标注|评估|回归|test|benchmark|evaluation",
    ),
    (
        "架构与数据",
        r"架构|存储|数据库|持久化|数据结构|缓存|索引|迁移|architecture|storage|database|sqlite|postgres|cache",
    ),
    (
        "工程与交付",
        r"构建|发布|部署|版本|命令行|开发|并行|依赖|打包|\bgit\b|\bcli\b|build|deploy|release|integration",
    ),
]
RULES = [
    (topic, re.compile(pattern, re.IGNORECASE | re.ASCII)) for topic, pattern in TOPICS
]


def topic(d):
    for label, pattern in RULES:
        if pattern.search(d["title"].replace("[已脱敏]", "") + " " + d["category"]):
            return label
    if d["category"] in ("requirement", "constraint"):
        return "目标与需求"
    return "功能与实现"


def hierarchy(items, project):
    """Flat pre-order with stable IDs, including the root even for an empty project."""
    index = {d["id"]: d for d in items}
    parent = {}
    # As long as each decision gets at most one parent, joining two already
    # connected components would create a cycle. Keep the strongest edges.
    leader = {key: key for key in index}

    def find(key):
        while leader[key] != key:
            leader[key] = leader[leader[key]]
            key = leader[key]
        return key

    candidates = sorted(
        (PRIORITY[r["type"]], d["id"], r["target"])
        for d in items
        for r in d["relations"]
        if r["type"] in PRIORITY and r["target"] in index
    )
    for _, child, target in candidates:
        if child in parent or find(child) == find(target):
            continue
        leader[find(child)] = find(target)
        parent[child] = target

    children = defaultdict(list)
    for key in index:
        children[parent.get(key, "root")].append(key)
    groups = {}
    # Group broad sibling lists only. Each label is a navigation aid, never
    # evidence that a decision was made or that two choices caused each other.
    for key, siblings in list(children.items()):
        if len(siblings) < 5:
            continue
        buckets = defaultdict(list)
        for child in siblings:
            buckets[topic(index[child])].append(child)
        if len(buckets) == 1:
            continue
        children[key] = []
        for label, ids in buckets.items():
            group_id = f"group/{key}/{label}"
            groups[group_id] = label
            children[key].append(group_id)
            children[group_id] = ids

    rows = []
    stack = [("root", None)]
    while stack:
        key, up = stack.pop()
        row = {"id": key, "parent": up, "kind": "decision"}
        if key == "root":
            row.update(kind="project", label=project)
        elif key in groups:
            row.update(kind="group", label=groups[key])
        rows.append(row)
        stack.extend((child, key) for child in reversed(children[key]))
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
            text = row["label"] + "/"
        lines.append(prefix[parent] + branch + text)
    return "\n".join(lines)
