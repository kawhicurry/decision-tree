import hashlib
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import gitlinks
from .extract import ORIGINS

MODELS = set(ORIGINS) - {"human"}


def recorded(d):
    return (
        d.get("origin") in ORIGINS
        and d.get("status") in ("active", "rejected", "superseded")
        and bool(d.get("evidence"))
        and not d.get("speculative")
    )


def dumps(v):
    return json.dumps(v, ensure_ascii=False)


def now():
    return datetime.now(UTC).isoformat()


def home():
    return (
        Path(os.environ.get("DT_HOME", Path.home() / ".local/share/decision-tree"))
        .expanduser()
        .resolve()
    )


def uid(root):
    return hashlib.sha256(str(root).encode()).hexdigest()[:20]


def default_root():
    """Prefer the current Git worktree, then the closest indexed ancestor."""
    cwd = Path.cwd().resolve()
    top = gitlinks.git(cwd, "rev-parse", "--show-toplevel")
    if top:
        return Path(top).resolve()
    state = home()
    for parent in (cwd, *cwd.parents):
        marker = state / uid(parent) / "project"
        if marker.is_file() and marker.read_text() == str(parent):
            return parent
    return cwd


def bound(s, end=False):
    if not s:
        return ""
    try:
        t = datetime.fromisoformat(s)
        if end and len(s) == 10:
            t += timedelta(days=1, microseconds=-1)
        # Avoid rounding a local-time float into the next second at the
        # upper boundary of datetime on Python 3.12.
        if t.tzinfo is None and t.microsecond:
            utc = t.replace(microsecond=0).astimezone(UTC)
            return utc.replace(microsecond=t.microsecond).isoformat()
        return t.astimezone(UTC).isoformat()
    except (ValueError, OverflowError, OSError):
        raise ValueError("无法解析日期或时间，请使用 ISO 8601 格式") from None


def walk(items, start, down=True, types=None):
    adj = defaultdict(set)
    for d in items:
        for r in d["relations"]:
            if types and r["type"] not in types:
                continue
            a, b = d["id"], r["target"]
            adj[b if down else a].add(a if down else b)
    seen = {start}
    stack = [start]
    while stack:
        for n in adj[stack.pop()] - seen:
            seen.add(n)
            stack.append(n)
    return seen - {start}


def stats(items):
    modules = defaultdict(Counter)
    trend = defaultdict(Counter)
    origins = Counter()
    derived = {}
    overturned = []
    reviewed = covered = 0
    for d in items:
        o = d["origin"]
        origins[o] += 1
        if o == "autonomous" and any(
            h["actor"] == "human"
            and h["action"] in ("correct", "confirm", "reject", "supersede")
            for h in d["history"]
        ):
            reviewed += 1
        for m in {p.split("/")[0] for p in d["files"]} or {"未关联"}:
            modules[m][o] += 1
        trend[(d.get("decided_at") or d["observed_at"])[:7]][o] += 1
        if o == "human":
            children = walk(items, d["id"], types={"implements", "derived_from"})
            derived[d["id"]] = sum(
                i["origin"] in MODELS and i["id"] in children for i in items
            )
        if d["status"] in ("superseded", "rejected"):
            overturned.append(
                {
                    "id": d["id"],
                    "title": d["title"],
                    "reason": next(
                        (
                            h["reason"]
                            for h in reversed(d["history"])
                            if h["action"] in ("reject", "supersede")
                        ),
                        "",
                    ),
                }
            )
        covered += bool(d["evidence"])
    return {
        "total": len(items),
        "origins": origins,
        "autonomous_review_rate": reviewed / origins["autonomous"]
        if origins["autonomous"]
        else None,
        "coverage": covered / max(1, len(items)),
        "modules": modules,
        "trend": trend,
        "derived": derived,
        "overturned": overturned,
    }


class Store:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("项目必须是目录")
        self.folder = home() / uid(self.root)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not (self.folder / "project").exists():
            (self.folder / "project").write_text(str(self.root))
        self.db = sqlite3.connect(self.folder / "tree.db", timeout=30)
        self.db.executescript("""
        pragma journal_mode=wal;
        create table if not exists evidence(id text primary key,data text);
        create table if not exists source_events(path text,id text,primary key(path,id));
        create table if not exists progress(path text primary key,session text,size integer,mtime integer);
        create table if not exists processed(id text,engine text,primary key(id,engine));
        create table if not exists organization_jobs(
            id integer primary key autoincrement,scope text,status text,error text default '',at text);
        create table if not exists settings(key text primary key,value text);
        create table if not exists decisions(id text primary key,data text);
        create table if not exists revisions(seq integer primary key,id text,at text,data text,change text);
        create index if not exists timeline on revisions(id,at);
        create index if not exists evidence_location on evidence(json_extract(data,'$.session_id'),json_extract(data,'$.line'));
        create index if not exists evidence_path on evidence(json_extract(data,'$.path'));
        create table if not exists relations(src text,type text,dst text,primary key(src,type,dst));
        create index if not exists downstream on relations(dst,src);
        create virtual table if not exists search using fts5(id UNINDEXED,body, tokenize='trigram');
        """)
        if self.db.execute("pragma user_version").fetchone()[0] < 1:
            self._migrate()

    def last_id(self):
        current = self.db.execute(
            "select coalesce(max(cast(substr(id,2) as integer)),0) from decisions"
        ).fetchone()[0]
        return max(current, int(self.get("legacy_last_id", "0")))

    def _migrate(self):
        """Retire unadopted records and pre-acceptance snapshots atomically."""
        with self.db as db:
            db.execute("begin immediate")
            if db.execute("pragma user_version").fetchone()[0] >= 1:
                return
            if db.execute("select 1 from decisions limit 1").fetchone():
                # Copy the committed WAL snapshot while other writers are blocked.
                backup = self.folder / "tree.before-v1.db"
                if not backup.exists():
                    with NamedTemporaryFile(dir=self.folder, delete=False) as f:
                        temp = Path(f.name)
                    try:
                        with (
                            closing(sqlite3.connect(self.folder / "tree.db")) as source,
                            closing(sqlite3.connect(temp)) as dest,
                        ):
                            source.backup(dest)
                        temp.replace(backup)
                    finally:
                        temp.unlink(missing_ok=True)
                db.execute(
                    "insert or replace into settings values('legacy_last_id',?)",
                    (self.last_id(),),
                )
                self._clean_legacy()
            db.execute("pragma user_version=1")

    def _clean_legacy(self):
        db = self.db
        # Old titles are historical evidence. Never reclassify them from wording.
        removed = {
            key
            for key, data in db.execute("select id,data from decisions")
            if not recorded(json.loads(data))
        }
        for key in removed:
            db.execute("delete from decisions where id=?", (key,))
            db.execute("delete from revisions where id=?", (key,))
            db.execute("delete from search where id=?", (key,))
            db.execute("delete from relations where src=? or dst=?", (key, key))
        for table in ("decisions", "revisions"):
            for rowid, data in db.execute(f"select rowid,data from {table}").fetchall():
                d = json.loads(data)
                if not recorded(d):
                    db.execute(f"delete from {table} where rowid=?", (rowid,))
                    continue
                d["relations"] = [
                    r for r in d["relations"] if r["target"] not in removed
                ]
                d.pop("speculative", None)
                d.pop("first_observed_at", None)
                if dumps(d) != data:
                    db.execute(
                        f"update {table} set data=? where rowid=?", (dumps(d), rowid)
                    )

    def get(self, k, default=""):
        row = self.db.execute("select value from settings where key=?", (k,)).fetchone()
        return row[0] if row else default

    @property
    def engine(self):
        # Respect an explicit opt-out in pre-agent projects.
        return "codex" if self.get("engine", "codex") == "codex" else "off"

    @property
    def model_generation(self):
        return int(self.get("model_generation", "0"))

    @property
    def revision(self):
        return self.db.execute("select coalesce(max(seq),0) from revisions").fetchone()[
            0
        ]

    def check_model(self, generation):
        if self.engine != "codex" or self.model_generation != generation:
            raise RuntimeError("项目已停用模型，本次任务已取消")

    def setting(self, k, v):
        with self.db:
            if k == "engine" and v == "codex":
                self.db.execute("begin immediate")
                if self.engine == "off" and self.get("sync_enabled") == "1":
                    # Re-enabling must not share messages from the opt-out interval.
                    self.db.execute(
                        "insert or replace into settings values('sync_since',?)",
                        (now(),),
                    )
            self.db.execute("insert or replace into settings values(?,?)", (k, v))
            if k == "engine" and v != "codex":
                self.db.execute("delete from organization_jobs")
                self.db.execute(
                    "insert or replace into settings values('model_generation',?)",
                    (str(self.model_generation + 1),),
                )

    def graph(self, key, down=True):
        a, b = ("dst", "src") if down else ("src", "dst")
        return {
            r[0]
            for r in self.db.execute(
                f"""with recursive reach(id) as (values(?) union select {b} from relations join reach on {a}=reach.id) select id from reach""",
                (key,),
            )
        } - {key}

    def raw(self, key):
        row = self.db.execute(
            "select data from decisions where id=?", (key,)
        ).fetchone()
        if not row:
            raise ValueError(f"未找到决策 {key}")
        return json.loads(row[0])

    def save(self, d, action, actor, reason="", at=None):
        if not recorded(d):
            raise ValueError("只能记录有证据且归属明确的决策")
        key = d["id"]
        change = {
            "at": at or now(),
            "action": action,
            "actor": actor,
            "reason": reason or "",
        }
        self.db.execute(
            "insert into revisions(id,at,data,change) values(?,?,?,?)",
            (key, change["at"], dumps(d), dumps(change)),
        )
        if self.db.execute(
            "select 1 from revisions where id=? and at>? limit 1", (key, change["at"])
        ).fetchone():
            return
        self.db.execute("insert or replace into decisions values(?,?)", (key, dumps(d)))
        self.db.execute("delete from relations where src=?", (key,))
        self.db.executemany(
            "insert or ignore into relations values(?,?,?)",
            [(key, r["type"], r["target"]) for r in d["relations"]],
        )
        self.db.execute("delete from search where id=?", (key,))
        self.db.execute(
            "insert into search values(?,?)",
            (key, dumps([d["title"], d["reason"], d["alternatives"], d["files"]])),
        )

    def review(self, id, action, reason="", origin="", target=""):
        from .parser import redact

        reason = redact(reason)
        with self.db:
            self.db.execute("begin immediate")
            d = self.raw(id)
            at = now()
            if d["status"] != "active" and action in ("confirm", "reject", "supersede"):
                raise ValueError("无法再次确认、驳回或替代已经失效的选择")
            if action == "confirm":
                d["review"] = "confirmed"
            elif action == "correct" and origin in ORIGINS:
                d.update(
                    origin=origin,
                    decided_by="human" if origin == "human" else "model",
                    review="rejected" if d["status"] == "rejected" else "confirmed",
                )
            elif action == "reject":
                d.update(status="rejected", review="rejected")
            elif action == "reason" and reason.strip():
                d["reason"] = reason
            elif action == "supersede" and target != id:
                new = self.raw(target)
                if target in self.graph(id, False):
                    raise ValueError("替代关系会形成循环")
                link = {"type": "supersedes", "target": id}
                if link not in new["relations"]:
                    new["relations"].append(link)
                if new["status"] != "active":
                    raise ValueError("替代决策必须已生效")
                new["manual"] = True
                self.save(new, "replace", "human", reason, at)
                d.update(status="superseded", review="confirmed")
            elif action == "bind":
                sha = gitlinks.resolve(self.root, target)
                if not any(c["sha"] == sha for c in d["commits"]):
                    d["commits"].append({"sha": sha, "strength": "explicit"})
            else:
                raise ValueError("无效的操作或缺少参数")
            if action != "bind":
                d["manual"] = True
            self.save(d, action, "human", reason, at)
        return d

    def items(self, at="", links=True):
        limit = bound(at, True)
        history = defaultdict(list)
        rows = {}
        for key, data, change in self.db.execute(
            "select id,data,change from revisions where at<=? order by at,seq",
            (limit or "Z",),
        ):
            current = json.loads(data)
            previous = rows.get(key, {})
            history[key].append(
                {
                    **json.loads(change),
                    "origin": current["origin"],
                    "previous_origin": previous.get("origin"),
                    "status": current["status"],
                    "previous_status": previous.get("status"),
                }
            )
            rows[key] = current
        result = list(rows.values())
        needed = {k for d in result for k in d["evidence"]}
        events = {
            k: json.loads(v)
            for k, v in self.db.execute(
                "select id,data from evidence where id in (select value from json_each(?))",
                (dumps(sorted(needed)),),
            )
        }
        for d in result:
            d["history"] = history[d["id"]]
            d["evidence"] = [events[k] for k in d["evidence"]]
            if limit:
                d["relations"] = [r for r in d["relations"] if r["target"] in rows]
            if not links:
                continue
            flags = []
            if d["origin"] in MODELS and d["review"] == "unreviewed":
                flags.append("模型决策未经人工复核")
            if d["origin"] == "autonomous" and (
                len(d["files"]) >= 3
                or len(walk(result, d["id"]) if limit else self.graph(d["id"])) >= 3
            ):
                flags.append("自主决策影响较大")
            if d.get("sensitive"):
                flags.append("敏感变更")
            if any(
                r["type"] == "conflicts_with"
                and rows.get(r["target"], {}).get("origin") == "human"
                for r in d["relations"]
            ):
                flags.append("与人工选择冲突")
            if (
                d["review"] == "rejected"
                or d["review"] == "confirmed"
                and d.get("manual")
            ):
                flags = []
            if d["status"] == "superseded" and d["files"]:
                flags.append("已替代仍关联代码")
            d["flags"] = flags
        if links:
            if not limit:
                gitlinks.enrich(self.root, result)
            else:
                for d in result:
                    d["file_links"] = gitlinks.file_links(d)
        return result

    def surrounding(self, event_id, radius=2, *, at=""):
        limit = bound(at, True)
        row = self.db.execute(
            "select data from evidence where id=?", (event_id,)
        ).fetchone()
        if not row:
            raise ValueError("找不到证据")
        e = json.loads(row[0])
        if limit and (not e["at"] or e["at"] > limit):
            raise ValueError("该时刻找不到证据")
        records = self.db.execute(
            """select data from evidence where json_extract(data,'$.session_id')=?
            and (not ? or json_extract(data,'$.at') between '0' and ?)
            order by json_extract(data,'$.line')""",
            (e["session_id"], bool(limit), limit),
        )
        events = [json.loads(r[0]) for r in records]
        i = next(i for i, item in enumerate(events) if item["id"] == event_id)
        return events[max(0, i - radius) : i + radius + 1]

    def query(
        self,
        q="",
        origin="",
        session="",
        branch="",
        start="",
        end="",
        at="",
        unconfirmed=False,
        *,
        loaded=None,
    ):
        if "\x00" in q or len(q) > 4096 or (origin and origin not in ORIGINS):
            raise ValueError("无效的搜索条件")
        lo, hi = bound(start), bound(end, True)
        if lo and hi and lo > hi:
            raise ValueError("开始时间不能晚于结束时间")
        items = loaded if loaded is not None else self.items(at)
        line = re.fullmatch(r"(.+):(\d+)", q)
        if line and int(line[2]) < 1:
            raise ValueError("无效的代码位置")
        sha = (
            gitlinks.blame(self.root, line[1], int(line[2]))
            if line and not at
            else None
        )
        hits = set()
        if q and not line and not at and len(q) >= 3:
            hits = {
                r[0]
                for r in self.db.execute(
                    "select id from search where body match ?",
                    ('"' + q.replace('"', '""') + '"',),
                )
            }

        def matches(d):
            if origin and origin != d["origin"]:
                return False
            if unconfirmed and not (
                d["origin"] in MODELS and d["review"] == "unreviewed"
            ):
                return False
            if at and d["status"] != "active":
                return False
            if not any(
                (not session or session == e["session_id"])
                and (not branch or branch == e["branch"])
                for e in d["evidence"]
            ):
                return False
            if (lo or hi) and not any(
                lo <= h["at"] <= (hi or "Z") for h in d["history"]
            ):
                return False
            if line:
                match = (
                    any(
                        c["sha"] == sha
                        and (c["strength"] != "candidate" or line[1] in d["files"])
                        for c in d["commits"]
                    )
                    if sha
                    else line[1] in d["files"]
                )
                if match:
                    d["blame"] = sha
                return match
            return (
                not q
                or d["id"] in hits
                or q.casefold()
                in dumps(
                    [
                        d[k]
                        for k in (
                            "id",
                            "title",
                            "reason",
                            "alternatives",
                            "files",
                            "commits",
                        )
                    ]
                ).casefold()
            )

        return [d for d in items if matches(d)]
