"""Project-local Stop integration. Codex owns hook discovery and trust."""

import fcntl
import json
import os
import shlex
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Timer

from . import autosync, parser
from .store import Store, now

DEFAULT_DELAY = 30


def command(root, *, managed=True):
    args = [sys.executable, "-I", "-m", "dt.cli", "-p", str(root), "hook"]
    if managed:
        args.append("--managed")
    return shlex.join(args)


def config(root, *, managed=True):
    handler = {"type": "command", "command": command(root, managed=managed)}
    return {"hooks": {"Stop": [{"hooks": [handler]}]}}


def _read(path):
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("拒绝通过符号链接配置项目 Hook")
    if not path.exists():
        return {}, None
    original = path.read_bytes()
    data = json.loads(original)
    if type(data) is not dict or type(data.get("hooks", {})) is not dict:
        raise ValueError("项目 hooks.json 格式无效")
    groups = data.get("hooks", {}).get("Stop", [])
    if not isinstance(groups, list) or any(
        not isinstance(g, dict)
        or not isinstance(g.get("hooks"), list)
        or not all(isinstance(h, dict) for h in g["hooks"])
        for g in groups
    ):
        raise ValueError("项目 Stop 配置无效，请检查 hooks.json")
    return data, original


def _write(path, original, data):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        temp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if (
            path.is_symlink()
            or (path.read_bytes() if path.exists() else None) != original
        ):
            raise ValueError("项目 Hook 文件已变更，请重试")
        if original is not None:
            temp.chmod(path.stat().st_mode & 0o777)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _own(group, root):
    if set(group) != {"hooks"} or len(group["hooks"]) != 1:
        return False
    item = group["hooks"][0]
    if (
        set(item) != {"type", "command"}
        or item["type"] != "command"
        or not isinstance(item["command"], str)
    ):
        return False
    try:
        tokens = shlex.split(item["command"])
    except ValueError:
        return False
    return (
        bool(tokens)
        and Path(tokens[0]).is_absolute()
        and tokens[1:] == ["-I", "-m", "dt.cli", "-p", str(root), "hook", "--managed"]
    )


def _inspect(root, installed):
    """Check the exact hook through the local app server, without starting a thread."""
    try:
        with subprocess.Popen(
            ["codex", "app-server"],
            cwd=root,
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as process:
            timeout = Timer(8, process.kill)
            timeout.start()
            try:

                def request(method, params, number=None):
                    msg = {"method": method, "params": params}
                    if number is not None:
                        msg["id"] = number
                    print(json.dumps(msg), file=process.stdin, flush=True)
                    if number is not None:
                        for line in process.stdout:
                            response = json.loads(line)
                            if response.get("id") == number:
                                return response["result"]
                        raise ValueError("missing response")

                request(
                    "initialize",
                    {"clientInfo": {"name": "decision_tree", "version": "1"}},
                    1,
                )
                request("initialized", {})
                response = request("hooks/list", {"cwds": [str(root)]}, 2)
                for part in response["data"]:
                    for item in part["hooks"]:
                        if (
                            item["source"] == "project"
                            and item["eventName"] == "stop"
                            and item.get("command") == installed
                            and Path(item["sourcePath"]) == root / ".codex/hooks.json"
                        ):
                            return (
                                item["trustStatus"] if item["enabled"] else "disabled"
                            )
                return "not_loaded"
            finally:
                timeout.cancel()
                if process.poll() is None:
                    process.terminate()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return "unknown"


def manage(store, action, *, delay=None, check=False):
    if delay is not None and (action != "enable" or not 0 <= delay <= 86400):
        raise ValueError("仅启用时可设置 0 至 86400 秒的合并窗口")
    path = store.root / ".codex/hooks.json"
    with (store.folder / "sync-config.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data, original = _read(path)
        groups = data.get("hooks", {}).get("Stop", [])
        ours = [g for g in groups if _own(g, store.root)]
        installed = ours[0]["hooks"][0]["command"] if ours else ""
        enabled = store.get("sync_enabled") == "1"
        seconds = int(store.get("sync_delay", str(DEFAULT_DELAY)))
        if action == "enable":
            if store.engine == "off":
                raise ValueError("当前项目已关闭模型，请先检查 dt model status")
            binary = shutil.which("codex")
            if not binary:
                raise ValueError("找不到 Codex CLI")
            if delay is not None:
                seconds = delay
            entry = config(store.root)["hooks"]["Stop"][0]
            if any(
                item.get("command") == command(store.root, managed=False)
                for g in groups
                for item in g["hooks"]
            ):
                raise ValueError(
                    "已有旧版 dt hook，请先检查项目的 Stop 配置，避免重复导入"
                )
            if ours != [entry]:
                # Keep other handlers and their indices unchanged during upgrades.
                entries = []
                for group in groups:
                    if not _own(group, store.root):
                        entries.append(group)
                    elif entry not in entries:
                        entries.append(entry)
                if not ours:
                    entries.append(entry)
                data.setdefault("hooks", {})["Stop"] = entries
                _write(path, original, data)
            if not enabled or not installed or not store.get("sync_since"):
                store.setting("sync_since", now())
            store.setting("sync_delay", str(seconds))
            store.setting("sync_codex", os.path.abspath(binary))
            store.setting("sync_enabled", "1")
            installed = command(store.root)
            enabled = True
        elif action == "disable":
            store.setting("sync_enabled", "0")
            autosync.cancel(store)
            enabled = False
            if ours:
                remaining = [g for g in groups if not _own(g, store.root)]
                if remaining:
                    data["hooks"]["Stop"] = remaining
                else:
                    del data["hooks"]["Stop"]
                _write(path, original, data)
                installed = ""
        elif action == "retry":
            if not enabled or not installed:
                raise ValueError("未启用此项目的自动同步")
            autosync.retry(store)
        result = {
            "project": str(store.root),
            "enabled": enabled and bool(installed),
            "installed": bool(installed),
            "model": store.engine,
            "delay": seconds,
            "since": store.get("sync_since") or None,
            **autosync.status(store),
        }
    if check:
        result["hook_trust"] = (
            _inspect(store.root, installed) if installed else "absent"
        )
    return result


def receive(root, event, *, managed=False):
    if (
        os.getenv("DT_EXTRACTING")
        or not isinstance(event, dict)
        or event.get("hook_event_name") != "Stop"
        or not parser._workspace(event.get("cwd"), root)
    ):
        return
    sid = event.get("session_id", "")
    if not isinstance(sid, str) or (managed and not sid.strip()):
        return
    store = Store(root)
    with closing(store.db), (store.folder / "sync-config.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        if managed:
            if store.get("sync_enabled") != "1" or not store.get("sync_since"):
                return
            binary = store.get("sync_codex")
            if binary:
                os.environ["PATH"] = (
                    str(Path(binary).parent) + os.pathsep + os.environ.get("PATH", "")
                )
            autosync.schedule(
                store,
                delay=int(store.get("sync_delay", str(DEFAULT_DELAY))),
                session_id=sid,
            )
        else:
            # Original manually installed command predates per-session sync.
            autosync.schedule(store, delay=DEFAULT_DELAY if sid else 0)
