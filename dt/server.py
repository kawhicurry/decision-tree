"""One loopback-only UI per project."""

import errno
import html
import re
import socket
import sys
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import organizer, tree
from .store import Store, dumps, stats
from .tree import hierarchy

STATIC = Path(__file__).parent / "static"


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    action: str
    reason: str = ""
    origin: str = ""
    target: str = ""


class TreeEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int
    operations: list[dict]
    dry_run: bool = False


def serve(root, port=None):
    import uvicorn

    if port is not None and not 0 <= port <= 65535:
        raise ValueError("端口必须在 0 到 65535 之间")
    host = "127.0.0.1"
    # Keep the bound socket until shutdown. A separate port probe races with
    # concurrent project launches, which could expose the wrong UI.
    try:
        listener = socket.create_server((host, 8731 if port is None else port))
    except OSError as exc:
        if port is not None or exc.errno != errno.EADDRINUSE:
            raise
        listener = socket.create_server((host, 0))
    with listener:
        actual = listener.getsockname()[1]
        config = uvicorn.Config(app_for(root), host=host, port=actual, access_log=False)
        # Uvicorn does not emit its usual URL when supplied an existing socket.
        print(
            f"Uvicorn running on http://{host}:{actual} (Press CTRL+C to quit)",
            file=sys.stderr,
            flush=True,
        )
        uvicorn.Server(config).run(sockets=[listener])


def app_for(root):
    root = Path(root).expanduser().resolve(strict=True)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"]
    )
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def local(request: Request, call_next):
        origin = request.headers.get("origin")
        if (
            origin and origin != str(request.base_url).rstrip("/")
        ) or request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "仅允许本地同源访问"}, 403)
        if (
            request.method == "POST"
            and request.headers.get("content-type", "").split(";")[0]
            != "application/json"
        ):
            return JSONResponse({"detail": "需要 JSON"}, 415)
        if "project" in request.query_params:
            return JSONResponse({"detail": "此进程仅服务于启动时指定的项目"}, 400)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'"
        )
        return response

    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return JSONResponse(
            {"detail": str(error)},
            409 if isinstance(error, tree.VersionConflict) else 400,
        )

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/data")
    def data(
        q: str = "",
        origin: str = "",
        session: str = "",
        branch: str = "",
        start: str = "",
        end: str = "",
        at: str = "",
        unconfirmed: bool = False,
    ):
        store = Store(root)
        with closing(store.db):
            store.db.execute("begin")
            layout = tree.snapshot(store, at)
            items = store.query(q, origin, session, branch, start, end, at, unconfirmed)
            return {
                "project": root.name,
                "decisions": items,
                "stats": stats(items),
                "tree": hierarchy(items, root.name, layout["layout"]),
                "version": layout["version"],
                "agent": organizer.status(store),
            }

    @app.post("/api/tree")
    def edit(change: TreeEdit):
        store = Store(root)
        with closing(store.db):
            return tree.apply(store, **change.model_dump())

    @app.get("/api/agent")
    def agent():
        store = Store(root)
        with closing(store.db):
            return organizer.status(store)

    @app.post("/api/organize", status_code=202)
    def organize():
        store = Store(root)
        with closing(store.db):
            return organizer.request(store)

    @app.get("/api/evidence")
    def evidence(id: str, at: str = ""):
        store = Store(root)
        with closing(store.db):
            return {"events": store.surrounding(id, at=at)}

    @app.post("/api/review")
    def review(change: Review):
        store = Store(root)
        with closing(store.db):
            return store.review(**change.model_dump())

    return app


def _md(value):
    """Render untrusted conversation text as a single inert Markdown line."""
    text = html.escape(" ".join(value.splitlines()), quote=False)
    return re.sub(r"([\\`*_\[\]!|])", r"\\\1", text)


def export(items, fmt, include_details=False, project="项目", layout=None):
    if fmt == "jsonl":
        return "".join(dumps(d) + "\n" for d in items)
    if fmt == "md":
        lines = ["# Decision Tree", ""]
        for d in items:
            lines.extend(
                [
                    f"## {d['id']} · {_md(d['title'])}",
                    "",
                    f"{d['origin']} · {d['status']} · {d['review']} · {d['decided_at']}",
                    "",
                    _md(d["reason"]),
                    "",
                ]
            )
            for k in ("alternatives", "files", "relations", "commits"):
                if d[k]:
                    lines.append("- " + k + " " + _md(dumps(d[k])))
            lines.extend(
                f"- {e['id']} · {e['role']} · {e['at']} · {_md(e['quote'])}"
                for e in d["evidence"]
            )
            lines.append("")
        return "\n".join(lines)
    # Decision titles and directory labels can contain private excerpts.
    safe = []
    names = {
        "requirement": "需求",
        "architecture": "架构",
        "security": "安全",
        "implementation": "实现",
        "constraint": "约束",
    }
    aliases = {}
    for d in items:
        item = {
            k: d[k]
            for k in (
                "id",
                "origin",
                "proposed_by",
                "decided_by",
                "executed_by",
                "decided_at",
                "observed_at",
                "status",
                "review",
                "engine",
                "relations",
                "flags",
            )
        }
        item["category"] = d["category"] if d["category"] in names else "other"
        item.update(
            title=names.get(item["category"], "决策") + " · " + d["id"],
            reason="",
            alternatives=[],
            files=[],
            commits=[],
        )
        for file in d["files"]:
            item["files"].append(aliases.setdefault(file, f"文件 {len(aliases) + 1}"))
        item["history"] = [
            {**h, "reason": h["reason"] if include_details else ""}
            for h in d["history"]
        ]
        item["evidence"] = [
            {k: e[k] for k in ("id", "at", "role")} | {"quote": "原文已从分享版移除"}
            for e in d["evidence"]
        ]
        if include_details:
            for k in (
                "title",
                "category",
                "reason",
                "alternatives",
                "files",
                "file_links",
                "commits",
            ):
                if k in d:
                    item[k] = d[k]
        safe.append(item)
    label = project if include_details else "项目"
    rows = hierarchy(items, label, layout)
    if not include_details:
        for row in rows:
            if row["kind"] == "group":
                row["label"] = "目录 " + row["id"]
    data = dumps(
        {
            "project": label,
            "decisions": safe,
            "stats": stats(safe),
            "tree": rows,
        }
    ).replace("<", "\\u003c")
    page = (STATIC / "index.html").read_text()
    css = (STATIC / "app.css").read_text()
    js = (STATIC / "app.js").read_text().replace("</script", "<\\/script")
    return page.replace(
        '<link rel="stylesheet" href="/static/app.css">', f"<style>{css}</style>"
    ).replace(
        '<script src="/static/app.js"></script>',
        f"<script>window.DT_SNAPSHOT={data}</script><script>{js}</script>",
    )
