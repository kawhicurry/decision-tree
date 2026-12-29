"""Read local Codex rollouts without exposing prompts, tool output, or reasoning."""

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

# Redact before indexing, exporting or sending anything to an extractor. The
# allowlist in _message/_tool matters just as much: these patterns are not DLP.
_PRIVATE = re.compile(
    r"-----BEGIN [^\n]*PRIVATE KEY-----.*?(?:-----END [^\n]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)
_SECRET = re.compile(
    r"""(?ix)
    (?:(?<![a-z0-9_])(?:authorization|proxy-authorization|cookie|set-cookie)["']?\s*[:=]\s*[^\r\n]+)
    |(?:\b(?:bearer|basic)\s+[A-Za-z0-9+/=._~-]{6,})
    |(?:(?:[a-z0-9_.-]{0,60}(?:token|secret|password|passwd|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|session[_-]?id)|pwd|密码|密钥|令牌|口令)["']?\s*(?:[:=：]|是|\s+(?=[A-Za-z0-9_./+-]{6,}))\s*(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|[^\s,;，。]+))
    |(?:(?<![a-z0-9_])(?:sk-[\w-]{8,}|gh[pousr]_[\w-]{10,}|github_pat_\w+|AKIA[A-Z0-9]{16}|xox[baprs]-[\w-]+|eyJ[\w-]+\.[\w-]+\.[\w-]+))
    |(?:\b[\w+.-]{1,30}://[^/\s@]+@)
    |(?:[\w.+-]{1,100}@[\w.-]+\.[a-z]{2,})
    |(?:(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d))
    |(?:/(?:Users|home)/[^/\s]+)
    |(?:[a-z0-9+/]{120,}={0,2})
    """
)
_CONTEXT = re.compile(
    r"^\s*(?:# AGENTS\.md instructions|<error>|<(?:environment_context|permissions instructions|system|developer|instructions|turn_aborted|subagent_notification|context_summary|user_instructions|collaboration_mode|memory|skill|app-context|ide_context)\b|"
    r"A(nother)? language model (?:started|has started)|This session is being continued|"
    r"It is reference context only\.|"
    r"Below is a summary of the conversation|You are performing a CONTEXT CHECKPOINT)",
    re.IGNORECASE,
)
_CITATIONS = re.compile(r"<oai-mem-citation>.*?(?:</oai-mem-citation>|\Z)", re.DOTALL)
_RELAY = re.compile(
    r"^(?:Message Type:|<agent_message|<subagent|\[Message from agent)", re.IGNORECASE
)


def redact(text: str) -> str:
    return _SECRET.sub("[已脱敏]", _PRIVATE.sub("[已脱敏]", text))


def _hash(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[
        :24
    ]


def _rows(path):
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            try:
                row = json.loads(raw)
            except (ValueError, UnicodeError, RecursionError):
                # A writer may still be appending the last line.
                continue
            if not isinstance(row, dict):
                continue
            payload = row.get("payload", row)
            if isinstance(payload, dict):
                yield line, row, payload


def _in_project(cwd, project):
    # A descendant checkout is another project, even when physically nested.
    if not cwd.is_relative_to(project):
        return False
    while cwd != project:
        if cwd.name.lower() == ".git" or (cwd / ".git").exists():
            return False
        cwd = cwd.parent
    return True


def _workspace(value, project):
    if not isinstance(value, str) or not Path(value).is_absolute():
        return None
    try:
        path = Path(value).resolve()
        return path if _in_project(path, project) else None
    except (OSError, RuntimeError, ValueError):
        return None


def _meta(path, project):
    rows = _rows(path)
    try:
        for line, row, p in rows:
            if line > 32:
                break
            if row.get("type") not in ("session_meta", "turn_context"):
                continue
            if _workspace(p.get("cwd"), project) is None:
                return None
            return p
    finally:
        rows.close()


def _session(meta, path):
    return str(meta.get("id") or meta.get("session_id") or path.stem)


def scan(project: Path, roots: list[Path]):
    """Select by metadata, never by project names mentioned in conversation."""
    project = project.resolve()
    seen = set()
    for root in roots:
        root = root.expanduser()
        for path in [root] if root.is_file() else sorted(root.rglob("*.jsonl")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                path = path.resolve()
                if path in seen:
                    continue
                seen.add(path)
                meta = _meta(path, project)
                if meta:
                    yield path, _session(meta, path)
            except (OSError, ValueError):
                continue


def _time(value):
    try:
        if isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(value, UTC)
        else:
            dt = datetime.fromisoformat(value)
        if dt.tzinfo:
            return dt.astimezone(UTC).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return ""


def _text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        part["text"]
        for part in content
        if isinstance(part, dict)
        and part.get("type") in ("input_text", "output_text", "text", None)
        and isinstance(part.get("text"), str)
        and not _CONTEXT.match(part["text"])
    )


def _message(kind, p):
    typ = p.get("type")
    if p.get("phase") in ("analysis", "reasoning") or p.get("channel") in (
        "analysis",
        "reasoning",
    ):
        return None
    if typ == "message":
        role = {"user": "human", "assistant": "model"}.get(p.get("role"))
        if not role:
            return None
        text = _text(p.get("content"))
    elif typ in ("agent_message", "user_message"):
        role = (
            "human"
            if typ == "user_message"
            else (
                "agent"
                if p.get("author") or p.get("recipient") or kind == "response_item"
                else "model"
            )
        )
        text = _text(p.get("message") or p.get("content") or p.get("text"))
    else:
        return None
    text = _CITATIONS.sub("", text).strip()
    if (
        not text
        or _CONTEXT.match(text)
        or ("reference context only" in text and "side conversation" in text)
        or (_RELAY.match(text) and text.endswith("Payload:"))
    ):
        return None
    if _RELAY.match(text):
        role = "agent"
    return role, redact(text)


def project_file(filename, cwd, project):
    """Share the resolved checkout boundary between collection and Git lookup."""
    if not isinstance(filename, str) or not filename.strip():
        return None
    try:
        path = (cwd / filename).resolve()
        relative = path.relative_to(project)
        if not relative.name or not _in_project(path.parent, project):
            return None
    except (ValueError, OSError, RuntimeError):
        return None
    if (
        relative.name.lower().startswith(".env")
        or relative.suffix.lower() in (".key", ".pem", ".p12")
        or any(p.lower() in {".git", ".ssh", ".gnupg"} for p in relative.parts)
    ):
        return None
    name = relative.as_posix()
    return name if redact(name) == name else None


_PATCH = re.compile(
    r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.MULTILINE
)
_CHANGED = re.compile(r"^[AMD] (.+)$", re.MULTILINE)
_EXIT = re.compile(
    r'(?:Process exited with code |"exit_code"\s*:\s*|Exit code:\s*)(-?\d+)'
)


def _tool(p, calls, cwd, project):
    # Keep only outcomes and successful patch paths. In particular, never
    # forward shell arguments, diffs, stdout or stderr as evidence.
    typ = p.get("type")
    key = str(p.get("call_id") or "")
    if typ in ("custom_tool_call", "function_call", "local_shell_call"):
        name = p.get("name", "shell" if typ == "local_shell_call" else "")
        if key and name in (
            "apply_patch",
            "exec",
            "exec_command",
            "shell",
            "shell_command",
            "local_shell",
        ):
            args = p.get("arguments", p.get("input", ""))
            if isinstance(args, str) and args.startswith("{"):
                try:
                    args = json.loads(args)
                except ValueError:
                    pass
            if isinstance(args, dict):
                args = args.get("patch", args.get("input", args.get("cmd", "")))
            calls[key] = (
                name,
                _PATCH.findall(args)
                if name == "apply_patch" and isinstance(args, str)
                else [],
            )
        return None
    if typ == "patch_apply_end":
        if p.get("success") is not True or not isinstance(p.get("changes"), dict):
            return None
        paths = list(p["changes"])
        paths.extend(
            v.get("move_path") for v in p["changes"].values() if isinstance(v, dict)
        )
    elif typ == "exec_command_end":
        if type(p.get("exit_code")) is int:
            return f"执行命令 退出码 {p['exit_code']}", []
        return None
    elif (
        typ in ("function_call_output", "custom_tool_call_output")
        and key
        and key in calls
    ):
        name, paths = calls.pop(key)
        output = _text(p.get("output"))
        # In current Codex a JS exec result can wrap arbitrary tool output;
        # only use a structured process result, never patterns in stdout.
        if name == "exec" and output.startswith("Script "):
            match = re.search(r'"exit_code"\s*:\s*(-?\d+)', output[:500])
            if match and '"wall_time_seconds"' in output[:500]:
                return f"执行命令 退出码 {match[1]}", []
            return None
        code = _EXIT.search(output[:500])
        if name == "apply_patch" and (
            output.startswith("Success.") or (code and code[1] == "0")
        ):
            paths = paths or _CHANGED.findall(output)
        elif code:
            return f"执行命令 退出码 {code[1]}", []
        else:
            return None
    else:
        return None
    files = sorted({name for p in paths if (name := project_file(p, cwd, project))})
    if files:
        return "修改文件 " + "、".join(files), files


def parse(path: Path, project: Path):
    """Stream stable, locatable evidence records from an in-scope rollout."""
    path = path.resolve()
    project = project.resolve()
    meta = _meta(path, project)
    if not meta:
        return
    sid = _session(meta, path)
    source = meta.get("source")
    agent = source.get("subagent") if isinstance(source, dict) else None
    spawn = agent.get("thread_spawn") if isinstance(agent, dict) else None
    parent = (
        (spawn.get("parent_thread_id") if isinstance(spawn, dict) else None)
        or meta.get("parent_thread_id")
        or meta.get("forked_from_id")
        or ""
    )
    child = agent is not None or source == "subagent"
    branch = redact(
        str(
            (meta["git"].get("branch") if isinstance(meta.get("git"), dict) else "")
            or meta.get("branch")
            or ""
        )
    )
    cwd = Path(meta["cwd"]).resolve()
    turn = ""
    calls = {}
    seen = set()
    mirror = {}
    inherited = False
    first = True
    created = _time(meta.get("timestamp"))
    for line, row, p in _rows(path):
        kind = row.get("type")
        typ = p.get("type")
        if kind == "session_meta":
            # A fork can replay its parent's entire rollout, including metadata.
            if not first and _session(p, path) != sid:
                inherited = True
            first = False
            continue
        if inherited:
            if (typ == "thread_settings_applied" and p.get("thread_id") == sid) or (
                typ in ("task_started", "turn_started")
                and created
                and p.get("started_at") is not None
                and _time(p["started_at"])[:19] >= created[:19]
            ):
                inherited = False
            else:
                continue
        if kind == "turn_context" or typ in ("task_started", "turn_started"):
            turn = str(p.get("turn_id") or turn)
            if "cwd" in p:
                workspace = _workspace(p["cwd"], project)
                if workspace != cwd:
                    calls.clear()
                    cwd = workspace
            continue
        if (
            kind
            not in (
                "response_item",
                "event_msg",
                "message",
                "user_message",
                "agent_message",
            )
            or cwd is None
        ):
            continue
        message = _message(kind, p)
        files = []
        if message:
            role, quote = message
            if child:
                role = "agent"
        else:
            result = _tool(p, calls, cwd, project)
            if not result:
                continue
            role = "tool"
            quote, files = result
        at = _time(row.get("timestamp") or p.get("timestamp"))
        current = str(p.get("turn_id") or turn)
        msg = str(p.get("call_id") or p.get("message_id") or p.get("id") or "")
        # Old event_msg and response_item may mirror the same utterance
        # without sharing a message ID, or have timestamps several ms apart.
        fingerprint = (current, role, quote)
        if fingerprint in mirror and mirror[fingerprint] != kind and role != "tool":
            continue
        mirror[fingerprint] = kind
        if not msg:
            msg = "msg-" + _hash(current, role, quote, at)
        eid = "E" + _hash(sid, msg, role)
        if eid in seen:
            continue
        seen.add(eid)
        yield {
            "id": eid,
            "session_id": sid,
            "turn_id": current,
            "message_id": msg,
            "role": role,
            "at": at,
            "quote": quote,
            "files": files,
            "branch": branch,
            "line": line,
            "path": str(path),
            "parent_session_id": str(parent),
        }
