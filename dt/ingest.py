"""Resumable capture. Slow model calls never hold a SQLite write transaction."""

import fcntl
import hashlib
import json
import os
from collections import defaultdict
from pathlib import Path

from . import organizer, parser
from .extract import commit_tokens, extract, preview
from .store import dumps, now


def defaults():
    folder = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()
    return [folder / "sessions", folder / "archived_sessions"]


def capture(store, roots):
    db = store.db
    seen = set()
    added = 0
    for path, sid in parser.scan(store.root, roots or defaults()):
        seen.add(str(path))
        stat = path.stat()
        signature = (stat.st_size, stat.st_mtime_ns)
        if (
            db.execute(
                """select size,mtime from progress where path=? and session=?
               and exists(select 1 from source_events where path=progress.path)""",
                (str(path), sid),
            ).fetchone()
            == signature
        ):
            continue
        with db:
            # A log can be truncated or replaced. Keep the audit trail but never
            # include obsolete entries in the next preview or model submission.
            db.execute("delete from source_events where path=?", (str(path),))
            for e in parser.parse(path, store.root):
                old = db.execute(
                    "select data from evidence where id=?", (e["id"],)
                ).fetchone()
                if old:
                    previous = json.loads(old[0])
                    if any(
                        previous[k] != e[k] for k in ("quote", "at", "files", "turn_id")
                    ):
                        # Some clients reuse a message ID when editing a log.
                        identity = dumps(
                            [e[k] for k in ("id", "quote", "at", "files", "turn_id")]
                        )
                        e["id"] = (
                            "E" + hashlib.sha256(identity.encode()).hexdigest()[:24]
                        )
                added += db.execute(
                    "insert or ignore into evidence values(?,?)", (e["id"], dumps(e))
                ).rowcount
                # Archived sessions may have moved since import.
                db.execute(
                    """update evidence set data=? where id=? and
                       (json_extract(data,'$.path')<>? or json_extract(data,'$.line')<>?)""",
                    (dumps(e), e["id"], str(path), e["line"]),
                )
                db.execute(
                    "insert or ignore into source_events values(?,?)",
                    (str(path), e["id"]),
                )
            db.execute(
                "insert or replace into progress values(?,?,?,?)",
                (str(path), sid, *signature),
            )
    return seen, added


def batches(store, paths, replay=False):
    # Only the paths selected in this scan are eligible. Changing the extractor
    # alone never resubmits previously processed conversation text.
    groups = defaultdict(list)
    for data, done in store.db.execute(
        """select data, exists(select 1 from processed p where p.id=e.id)
        from evidence e join source_events s on s.id=e.id and s.path=json_extract(data,'$.path')
        where s.path in (select value from json_each(?))
        order by json_extract(data,'$.at'),e.rowid""",
        (dumps(sorted(paths)),),
    ):
        e = json.loads(data)
        if done and not replay and e["role"] not in ("human", "model"):
            continue
        groups[e["session_id"]].append((e, done and not replay))
    tasks = []
    for group in groups.values():
        batch = []
        length = 0
        # Carry bounded, session-local dialogue. The model decides whether the
        # previous exchange contains a proposal, a delegation, or neither.
        context = []
        for e, done in group:
            if not done:
                if batch and length + len(e["quote"]) > 16000:
                    tasks.append(batch)
                    batch = []
                    length = 0
                if not batch:
                    batch.extend(
                        dict(message, context_only=True) for message in context
                    )
                batch.append(e)
                length += len(e["quote"])
            if e["role"] in ("model", "human"):
                context.append(e)
                context = context[-3:]
        if batch:
            tasks.append(batch)
    return sorted(
        tasks,
        key=lambda batch: next(e["at"] for e in batch if not e.get("context_only")),
    )


def record(store, d, events, action):
    """Materialize a revision at each observed transition; never show future evidence."""
    at = d.get("updated_at") or d["decided_at"] or d["observed_at"]
    if action == "create" and d.get("proposed_at") and d["origin"] == "human":
        action = "accept"
    changes = [(at, action, d["decided_by"])]
    for k, a, actor in [
        ("executed_at", "implement", "model"),
        ("confirmed_at", "confirm", "human"),
        ("rejected_at", "reject", "human"),
    ]:
        if d.get(k) and d[k] >= at and a != action:
            changes.append((d[k], a, actor))
    # Each patch becomes visible at its own timestamp. Deduplicate patches
    # emitted together and the initial execution transition.
    for t in sorted(
        {
            events[k]["at"]
            for k in d["evidence"]
            if events[k]["role"] == "tool"
            and events[k]["files"]
            and events[k]["at"] > at
        }
    ):
        if t != d.get("executed_at"):
            changes.append((t, "implement", "model"))
    for t, a, actor in sorted(changes, key=lambda x: x[0]):
        state = dict(d)
        if d.get("executed_at", "") > t:
            state["executed_by"] = "unknown"
        if d.get("rejected_at", "") > t >= at:
            state.update(
                status="active",
                review="confirmed" if d["origin"] == "human" else "unreviewed",
            )
        if d.get("confirmed_at") and d.get("rejected_at", "Z") > t:
            state["review"] = "confirmed" if d["confirmed_at"] <= t else "unreviewed"
        if a in ("confirm", "reject"):
            actor = "human"
        if a == "implement":
            actor = "model"
        state["evidence"] = [k for k in d["evidence"] if events[k]["at"] <= t]
        if len(state["evidence"]) != len(d["evidence"]):
            quotes = [events[k]["quote"] for k in state["evidence"]]
            tokens = commit_tokens(events[k] for k in state["evidence"])
            state["commit_refs"] = [
                ref for ref in d.get("commit_refs", []) if ref in tokens
            ]
            if not any(state["reason"] in q for q in quotes):
                state["reason"] = ""
            state["alternatives"] = [
                item for item in d["alternatives"] if any(item in q for q in quotes)
            ]
        state["files"] = sorted(
            {f for k in state["evidence"] for f in events[k]["files"]}
        )
        for field in (
            "proposed_at",
            "executed_at",
            "confirmed_at",
            "rejected_at",
            "updated_at",
        ):
            if state.get(field, "") > t:
                state.pop(field)
        store.save(
            state,
            a,
            actor,
            state["reason"] if a in ("create", "accept", "reject") else "",
            t,
        )


def apply_batch(
    store, events, rows, existing, engine, generation, *, eligible, replay, pending
):
    db = store.db
    index = {e["id"]: e for d in existing for e in d["evidence"]}
    index.update({e["id"]: e for e in events})

    # Match stable source + title on an explicit replay. A corrected item stays locked.
    def sources(d):
        if d.get("source_id"):
            return [d["source_id"]]
        return [e["id"] for e in d["evidence"] if e["at"] == d["decided_at"]]

    previous = {(d["title"], eid): d["id"] for d in existing for eid in sources(d)}
    counter = store.last_id()
    keys = {}
    allocated = {}
    for d in rows:
        key = d.get("update_id") or previous.get((d["title"], d.get("source_id")))
        signature = (d["title"], tuple(d["evidence"]))
        if not key and signature in allocated:
            key = allocated[signature]
        if not key:
            counter += 1
            key = f"D{counter:03d}"
        allocated[signature] = key
        keys[d["key"]] = key
    replaced = []
    count = 0
    with db:
        db.execute("begin immediate")
        store.check_model(generation)
        if replay:
            # Include reviews saved while Codex was running. A shared authority
            # or implementation event does not lock an unrelated decision.
            locked = {
                eid
                for d in store.items(links=False)
                if d.get("manual")
                for eid in sources(d)
            }
            rows = [
                d
                for d in rows
                if d.get("update_id") or d.get("source_id") not in locked
            ]
            valid = {d["id"] for d in existing} | {d["key"] for d in rows}
            for d in rows:
                d["relations"] = [r for r in d["relations"] if r["target"] in valid]
        for row in rows:
            d = row.copy()
            key = keys[d.pop("key")]
            action = d.pop("action", "create")
            d.pop("update_id", None)
            if db.execute("select 1 from decisions where id=?", (key,)).fetchone():
                old = store.raw(key)
                if (
                    old.get("manual")
                    or action == "create"
                    or set(d["evidence"]) <= set(old["evidence"])
                ):
                    continue
                for field in ("commits", "observed_at", "review", "proposed_at"):
                    if field in old:
                        d.setdefault(field, old[field])
                if old.get("executed_at"):
                    d["executed_at"] = old["executed_at"]
                    d["executed_by"] = old["executed_by"]
                d["evidence"] = list(dict.fromkeys(old["evidence"] + d["evidence"]))
            d.update(id=key, engine=engine)
            d.setdefault("commits", [])
            d.setdefault(
                "review", "confirmed" if d["origin"] == "human" else "unreviewed"
            )
            if d["status"] == "rejected":
                d["review"] = "rejected"
            d.setdefault("observed_at", d["decided_at"] or now())
            edges = dict.fromkeys(
                (r["type"], keys.get(r["target"], r["target"])) for r in d["relations"]
            )
            d["relations"] = [
                {"type": kind, "target": target}
                for kind, target in edges
                if target != key
            ]
            record(store, d, index, action)
            count += 1
            if d["status"] == "active":
                replaced.extend(
                    (r["target"], d)
                    for r in d["relations"]
                    if r["type"] == "supersedes"
                )
        for key, d in replaced:
            old = store.raw(key)
            if (
                old.get("manual")
                or old["status"] != "active"
                or old["decided_at"] > d["decided_at"]
            ):
                continue
            old["status"] = "superseded"
            store.save(old, "supersede", d["decided_by"], d["reason"], d["decided_at"])
        db.executemany(
            "insert or ignore into processed values(?,?)",
            [(e["id"], engine) for e in events if not e.get("context_only")],
        )
        if count:
            scope = [
                key
                for key, data in db.execute("select id,data from decisions order by id")
                if set(json.loads(data)["evidence"]) <= eligible
            ]
            pending = organizer.queue_in_transaction(store, scope, pending)
    return count, pending


def ingest(
    store, roots=None, preview_only=False, limit=None, replay=False, *, wait=False
):
    with (store.folder / "import.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        generation = store.model_generation
        engine = "codex" if preview_only else store.engine
        paths, added = capture(store, roots)
        if engine == "off":
            return {
                "engine": "off",
                "sessions": len(paths),
                "new_events": added,
                "processed": 0,
                "changed": 0,
                "agent": organizer.status(store),
            }
        eligible = {
            row[0]
            for row in store.db.execute(
                """select e.id from source_events s join evidence e on e.id=s.id
                    where s.path in (select value from json_each(?))
                    and s.path=json_extract(e.data,'$.path')""",
                (dumps(sorted(paths)),),
            )
        }
        sessions = len(paths)
        updated = processed = 0
        pending = None
        try:
            for n, events in enumerate(batches(store, paths, replay)):
                if limit is not None and n >= limit:
                    break
                latest = events[-1]["at"]
                prior = store.items(links=False)
                existing = [
                    d
                    for d in prior
                    if (not latest or d["decided_at"] <= latest)
                    and (
                        all(
                            e["path"] in paths and e["id"] in eligible
                            for e in d["evidence"]
                        )
                    )
                ]
                existing = existing[-200:]
                if preview_only:
                    return {
                        "engine": engine,
                        "sessions": sessions,
                        "new_events": added,
                        "next_prompt": preview(events, existing),
                    }
                store.check_model(generation)
                rows = list(extract(events, existing))
                store.check_model(generation)
                changed, pending = apply_batch(
                    store,
                    events,
                    rows,
                    prior,
                    engine,
                    generation,
                    eligible=eligible,
                    replay=replay,
                    pending=pending,
                )
                updated += changed
                processed += sum(not e.get("context_only") for e in events)
        finally:
            if (
                not preview_only
                and store.engine == "codex"
                and store.model_generation == generation
            ) and (not roots or updated):
                organizer.start(store, wait=wait)
        return {
            "engine": engine,
            "sessions": sessions,
            "new_events": added,
            "processed": processed,
            "changed": updated,
            "agent": organizer.status(store),
        }
