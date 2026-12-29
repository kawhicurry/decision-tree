import argparse
import json
import math
import sqlite3
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import organizer, tree
from .ingest import ingest
from .store import ORIGINS, Store, default_root, dumps, stats, walk


def arguments():
    parser = argparse.ArgumentParser(prog="dt", description="检索本地 Codex 决策和证据")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    parser.add_argument("-p", "--project", type=Path)
    subs = parser.add_subparsers(dest="command")
    help_text = {
        "import": "采集会话并提取决策，--preview 预览模型输入",
        "watch": "持续扫描项目",
        "hook": "处理 Stop 事件，--print-config 输出配置",
        "sync": "管理当前项目的 Codex Stop 自动采集",
        "model": "查看或切换本项目的模型提取和后台整理开关",
        "show": "查看单项决策、证据和修订历史",
        "evidence": "按证据 ID 查看原文上下文",
        "why": "按关键词、提交或 文件:行号 反查决策及其上游",
        "impact": "递归查看下游影响",
        "tree": "按目录树查看整个项目的决策",
        "mkdir": "创建项目目录",
        "move": "移动决策或目录",
        "rename": "重命名目录",
        "rmdir": "删除空目录",
        "unlock": "解除人工锁，允许 Agent 整理",
        "undo": "撤销最近一次目录变更",
        "apply": "从文件或标准输入原子执行 JSON 目录操作",
        "history": "查看项目目录操作历史",
        "schema": "输出目录操作的 JSON Schema",
        "organize": "通过 Codex 后台整理决策树",
        "list": "按来源、会话、分支和时间筛选",
        "context": "生成文件相关的 Agent 上下文",
        "stats": "查看来源、证据、模块、推翻和复核统计",
        "review": "人工确认、纠正、驳回、补充理由或标记替代",
        "bind": "把已有提交绑定到决策",
        "export": "导出 jsonl、md 或 html",
        "serve": "启动本地工作台",
    }
    for cmd, description in help_text.items():
        p = subs.add_parser(cmd, help=description, description=description)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if cmd in ("mkdir", "move", "rename", "rmdir", "unlock", "apply", "undo"):
            p.add_argument("--version", type=int, help="只在目录版本一致时提交")
            p.add_argument(
                "--dry-run", action="store_true", help="只验证和预览，不写入"
            )
        if cmd in ("move", "rename", "rmdir", "unlock"):
            p.add_argument("id")
        if cmd in ("mkdir", "rename"):
            p.add_argument("label")
        if cmd == "mkdir":
            p.add_argument("--parent", default="root")
        if cmd == "move":
            p.add_argument("parent")
        if cmd == "schema":
            p.add_argument(
                "--agent", action="store_true", help="仅包含后台 Agent 有权使用的操作"
            )
        if cmd == "apply":
            p.add_argument("file", nargs="?", default="-")
        if cmd in ("import", "watch", "organize"):
            p.add_argument("--wait", action="store_true", help="等待目录整理任务完成")
        if cmd == "organize":
            mode = p.add_mutually_exclusive_group()
            mode.add_argument(
                "--preview", action="store_true", help="仅预览发送给整理 Agent 的输入"
            )
            mode.add_argument(
                "--retry", action="store_true", help="按原范围重试失败的目录整理"
            )
            mode.add_argument("--status", action="store_true", help="查询后台状态")
        if cmd == "tree":
            p.add_argument(
                "--compact",
                action="store_true",
                help="仅显示目录结构和决策摘要，不含证据正文",
            )
        if cmd == "import":
            p.add_argument("path", nargs="?", type=Path)
            p.add_argument(
                "--reextract",
                action="store_true",
                help="重跑已处理的原文，保留人工结论",
            )
            p.add_argument(
                "--preview",
                action="store_true",
                help="仅采集，显示下一批 Codex 的完整输入",
            )
            p.add_argument("--limit", type=int, help="最多处理多少批")
        if cmd in ("import", "watch"):
            p.add_argument(
                "--sessions",
                type=Path,
                action="append",
                help="替换默认扫描目录，可多次传入",
            )
        if cmd == "watch":
            p.add_argument("--interval", type=float, default=30)
            p.add_argument("--once", action="store_true")
        if cmd == "hook":
            mode = p.add_mutually_exclusive_group()
            mode.add_argument("--print-config", action="store_true")
            mode.add_argument("--managed", action="store_true", help=argparse.SUPPRESS)
        if cmd == "sync":
            p.add_argument(
                "action",
                choices=["enable", "disable", "status", "retry"],
                nargs="?",
                default="status",
            )
            p.add_argument(
                "--delay", type=int, help="最后一次回复结束后合并等待的秒数，默认 30"
            )
            p.add_argument(
                "--check",
                action="store_true",
                help="通过 Codex 本地服务检查此项目的 Hook 信任状态",
            )
        if cmd == "model":
            p.add_argument(
                "mode", choices=["on", "off", "status"], default="status", nargs="?"
            )
        if cmd in ("show", "impact", "review", "bind", "evidence"):
            p.add_argument("id")
        if cmd == "review":
            p.add_argument(
                "action",
                choices=["confirm", "correct", "reason", "supersede", "reject"],
            )
            p.add_argument("--reason", default="")
            p.add_argument("--origin", choices=ORIGINS, default="")
            p.add_argument("--target", default="")
        if cmd == "bind":
            p.add_argument("sha")
        if cmd == "why":
            p.add_argument("query")
        if cmd == "context":
            p.add_argument("--file", required=True)
        if cmd in (
            "list",
            "export",
            "stats",
            "context",
            "why",
            "show",
            "impact",
            "tree",
        ):
            p.add_argument("--at")
        if cmd in ("list", "export", "stats"):
            p.add_argument("--origin", choices=ORIGINS)
            for k in ("session", "branch", "start", "end", "q"):
                p.add_argument("--" + k)
            p.add_argument("--unconfirmed", action="store_true")
            p.add_argument("--pending", action="store_true")
        if cmd == "export":
            p.add_argument("format", choices=["jsonl", "md", "html"])
            p.add_argument("-o", "--output", type=Path)
            p.add_argument(
                "--include-details",
                action="store_true",
                help="HTML 保留标题、理由、路径和提交，可能包含原话",
            )
        if cmd == "serve":
            p.add_argument(
                "--port", type=int, help="默认优先 8731，占用时自动分配。0 表示动态端口"
            )
    args = parser.parse_args()
    if not args.command:
        args.command = "tree"
        args.compact = False
    return args


def run(a):
    path = getattr(a, "path", None)
    if a.project is not None:
        root = a.project.expanduser().resolve()
    elif path and path != Path("."):
        root = path.expanduser().resolve()
    else:
        root = default_root()
    cmd = a.command
    if cmd == "schema":
        return tree.operation_schema(agent=a.agent)
    if cmd in ("hook", "sync"):
        from . import hooks

        if cmd == "sync":
            return hooks.manage(Store(root), a.action, delay=a.delay, check=a.check)
        if a.print_config:
            return hooks.config(root)
        return hooks.receive(root, json.load(sys.stdin), managed=a.managed)
    s = Store(root)
    if cmd == "serve":
        from .server import serve

        s.db.close()
        return serve(root, a.port)
    if cmd == "model":
        if a.mode != "status":
            s.setting("engine", "codex" if a.mode == "on" else "off")
        return {"project": str(root), "engine": s.engine}
    if cmd == "organize":
        if a.status:
            return organizer.status(s)
        if a.preview:
            return organizer.plan_input(s)
        return organizer.request(s, wait=a.wait, retry=a.retry)
    if cmd == "history":
        return {"history": tree.history(s)}
    if cmd in ("mkdir", "move", "rename", "rmdir", "unlock", "apply", "undo"):
        version = a.version
        if cmd == "apply":
            content = (
                sys.stdin.read()
                if a.file == "-"
                else Path(a.file).expanduser().read_text(encoding="utf-8")
            )
            batch = json.loads(content)
            if isinstance(batch, dict):
                if set(batch) - {"version", "operations"} or "operations" not in batch:
                    raise ValueError("批次只接受 version 和 operations")
                if version is not None and batch.get("version", version) != version:
                    raise ValueError("批次版本不一致")
                version = batch.get("version", version)
                ops = batch["operations"]
            else:
                ops = batch
        else:
            ops = [
                {
                    "op": cmd,
                    **{
                        k: v
                        for k, v in vars(a).items()
                        if k in ("id", "label", "parent")
                    },
                }
            ]
        result = tree.apply(s, ops, version=version, dry_run=a.dry_run)
        layout = result.pop("layout")
        result["dry_run"] = a.dry_run
        if a.dry_run:
            result["tree"] = tree.hierarchy(s.items(links=False), root.name, layout)
        return result
    if cmd in ("import", "watch") and a.sessions:
        for source in a.sessions:
            if not source.expanduser().exists():
                raise ValueError(f"找不到会话路径 {source}")
    if cmd == "import":
        if a.limit is not None and a.limit < 1:
            raise ValueError("批次数量必须大于零")
        return ingest(s, a.sessions, a.preview, a.limit, a.reextract, wait=a.wait)
    if cmd == "watch":
        if not math.isfinite(a.interval) or a.interval <= 0:
            raise ValueError("扫描间隔必须是有限正数")
        while True:
            try:
                result = ingest(s, a.sessions, wait=a.wait)
                if a.once:
                    return result
                if result["processed"]:
                    print(dumps(result), flush=True)
            except (RuntimeError, OSError, sqlite3.Error) as exc:
                if a.once:
                    raise
                print(str(exc), file=sys.stderr)
            time.sleep(max(1, a.interval))
    if cmd == "evidence":
        return {"id": a.id, "events": s.surrounding(a.id)}
    if cmd == "review":
        return s.review(a.id, a.action, a.reason, a.origin, a.target)
    if cmd == "bind":
        return s.review(a.id, "bind", target=a.sha)
    params = {
        k: v
        for k, v in vars(a).items()
        if v
        and k
        in ("origin", "session", "branch", "start", "end", "at", "q", "unconfirmed")
    }
    if cmd == "tree":
        from .tree import hierarchy, render

        s.db.execute("begin")
        info = tree.snapshot(s, params.get("at", ""))
        # Navigating the project or asking for a compact plan does not need
        # Git history, review flags, or per-file enrichment.
        loaded = (
            None
            if a.json and not a.compact
            else s.items(params.get("at", ""), links=False)
        )
        items = s.query(**params, loaded=loaded)
        rows = hierarchy(items, root.name, info["layout"])
        if a.json:
            if a.compact:
                items = [
                    {k: d[k] for k in ("id", "title", "origin", "status", "relations")}
                    for d in items
                ]
            return {
                "project": root.name,
                "tree": rows,
                "decisions": items,
                "version": info["version"],
                "next_folder": f"F{info['layout']['next_id']:03d}",
            }
        print(render(rows, items))
        return
    if cmd in ("list", "stats", "export"):
        items = s.query(**params)
        if a.pending:
            items = [d for d in items if d["flags"]]
        if cmd == "stats":
            return stats(items)
        if cmd == "export":
            from .server import export

            content = export(
                items,
                a.format,
                a.include_details,
                root.name,
                tree.snapshot(s, a.at or "")["layout"],
            )
            if a.output:
                dest = a.output.expanduser().resolve()
                if (
                    dest.is_relative_to(s.folder)
                    or s.db.execute(
                        "select 1 from progress where path=?", (str(dest),)
                    ).fetchone()
                ):
                    raise ValueError("导出目标不能覆盖项目索引或原始会话")
                with NamedTemporaryFile(dir=dest.parent, delete=False) as file:
                    temp = Path(file.name)
                try:
                    temp.write_text(content, encoding="utf-8")
                    temp.replace(dest)
                finally:
                    temp.unlink(missing_ok=True)
                return {"path": str(a.output), "decisions": len(items)}
            sys.stdout.write(content)
            return
        return items
    items = s.query(**params)
    lookup = {d["id"]: d for d in items}
    if cmd in ("show", "impact"):
        if a.id not in lookup:
            raise ValueError(f"未找到决策 {a.id}")
        if cmd == "show":
            return lookup[a.id]
        ids = s.graph(a.id) if not a.at else walk(items, a.id)
        return [d for d in items if d["id"] in ids]
    if cmd == "context":
        items = [d for d in items if d["status"] == "active"]
        direct = [d for d in items if a.file in d["files"]]
    else:
        direct = s.query(q=a.query, loaded=items, **params)
    hits = {d["id"] for d in direct}
    upstream = set()
    for d in direct:
        upstream.update(walk(items, d["id"], False))
    result = direct + [d for d in items if d["id"] in upstream - hits]
    if cmd == "context":
        return [
            {
                k: d[k]
                for k in (
                    "id",
                    "title",
                    "reason",
                    "origin",
                    "status",
                    "review",
                    "relations",
                    "files",
                    "commits",
                )
            }
            | {"evidence": [e["id"] for e in d["evidence"]]}
            for d in result
        ]
    return result


def main():
    a = arguments()
    try:
        result = run(a)
        if result is None:
            return
        if a.json:
            print(dumps(result))
        elif isinstance(result, list):
            for d in result:
                print(f"{d['id']}  {d['origin']:<11} {d['status']:<10} {d['title']}")
                if a.command in ("why", "context", "impact"):
                    for rel in d["relations"]:
                        print(f"  {rel['type']} → {rel['target']}")
                    if d["files"]:
                        print("  " + " · ".join(d["files"]))
                    if "blame" in d:
                        print(
                            "  git blame  " + (d["blame"] or "无匹配提交，仅按文件关联")
                        )
                    if a.command == "impact":
                        continue
                    if d["reason"]:
                        print("  " + d["reason"])
                    for e in d["evidence"]:
                        if isinstance(e, dict):
                            print(f"  {e['path']}#L{e['line']}  {e['quote'][:200]}")
                    for c in d["commits"]:
                        print(f"  {c['sha']}  {c['strength']}")
        elif a.command == "import" and result.get("next_prompt"):
            print(result["next_prompt"])
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as e:
        print(dumps({"error": str(e)}) if a.json else f"dt: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
