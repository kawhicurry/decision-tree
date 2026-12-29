import json

from dt.parser import parse, redact, scan


def write(path, *events):
    with path.open("w") as f:
        for kind, payload in events:
            print(
                json.dumps(
                    {
                        "type": kind,
                        "payload": payload,
                        "timestamp": "2026-12-30T08:15:00+08:00",
                    }
                ),
                file=f,
            )
    return path


def meta(root, **kw):
    return "session_meta", {"id": "s", "cwd": str(root), "git": {"branch": "dev"}, **kw}


def message(role, text, **kw):
    return "response_item", {
        "type": "message",
        "role": role,
        "content": [{"type": "input_text", "text": text}],
        **kw,
    }


def event(kind, **kw):
    return "event_msg", {"type": kind, **kw}


def test_scope_and_mirrors(tmp_path):
    root = tmp_path / "repo"
    path = write(
        tmp_path / "current.jsonl",
        meta(root / "src"),
        event("task_started", turn_id="t"),
        event("user_message", message="使用 SQLite"),
        message("user", "使用 SQLite"),
        ("turn_context", {"turn_id": "t", "cwd": str(root)}),
        message("assistant", "已完成", id="f"),
        event("agent_message", message="已完成"),
        (
            "compacted",
            {
                "message": "summary",
                "replacement_history": [{"role": "user", "content": "summary"}],
            },
        ),
        message("assistant", "已完成", id="f"),
        event("task_started", turn_id="u"),
        message("user", "使用 SQLite"),
        ("turn_context", {"cwd": str(root / ".." / "other")}),
        message("user", "跨项目发言"),
    )
    with path.open("ab") as f:
        f.write(b'{"payload":')
    other = write(
        tmp_path / "other.jsonl", meta(tmp_path / "repo-v2"), message("user", str(root))
    )
    assert list(scan(root, [tmp_path, path])) == [(path, "s")]
    assert list(parse(other, root)) == []
    data = list(parse(path, root))
    assert [(x["role"], x["turn_id"], x["line"]) for x in data] == [
        ("human", "t", 3),
        ("model", "t", 6),
        ("human", "u", 11),
    ]
    assert data[0]["at"] == "2026-12-30T00:15:00+00:00"
    assert data[1]["message_id"] == "f"
    assert all(x["branch"] == "dev" for x in data)
    archived = path.rename(tmp_path / "archived.jsonl")
    assert [x["id"] for x in parse(archived, root)] == [x["id"] for x in data]


def test_no_relay_or_inherited_human(tmp_path):
    source = {"subagent": {"thread_spawn": {"parent_thread_id": "root"}}}
    path = write(
        tmp_path / "branch.jsonl",
        meta(tmp_path, session_id="root", source=source),
        meta(tmp_path, id="root"),
        message("user", "已继承"),
        message("assistant", "已继承"),
        event("thread_settings_applied", thread_id="s"),
        event("task_started", turn_id="t"),
        message("user", "用户要求用 SQLite"),
        message("assistant", "执行 SQLite"),
    )
    result = list(parse(path, tmp_path))
    assert len(result) == 2
    assert all(
        r["role"] == "agent"
        and r["parent_session_id"] == "root"
        and r["session_id"] == "s"
        for r in result
    )


def test_tool_allowlist(tmp_path):
    def patch(key, output):
        return [
            (
                "response_item",
                {
                    "type": "custom_tool_call",
                    "name": "apply_patch",
                    "call_id": key,
                    "input": "*** Begin Patch\n*** Add File: app.py\n+SENSITIVE\n*** End Patch",
                },
            ),
            (
                "response_item",
                {"type": "custom_tool_call_output", "call_id": key, "output": output},
            ),
        ]

    path = write(
        tmp_path / "logs.jsonl",
        meta(tmp_path),
        *patch("a", "Success. Updated the following files:\nA app.py"),
        *patch("b", "Failed. SENSITIVE"),
        event(
            "patch_apply_end",
            success=True,
            changes={
                "../a": {},
                ".env": {},
                "file.py": {"move_path": "moved.py", "diff": "SENSITIVE"},
            },
        ),
        event("patch_apply_end", success=False, changes={"fail.py": {}}),
        event("exec_command_end", exit_code=3, stdout="SENSITIVE"),
        (
            "response_item",
            {
                "type": "function_call",
                "call_id": "x",
                "name": "exec_command",
                "arguments": "SENSITIVE",
            },
        ),
        (
            "response_item",
            {
                "type": "function_call_output",
                "call_id": "x",
                "output": "Process exited with code 0\nSENSITIVE",
            },
        ),
    )
    result = list(parse(path, tmp_path))
    assert [r["files"] for r in result] == [["app.py"], ["file.py", "moved.py"], [], []]
    assert all(r["role"] == "tool" for r in result)
    assert result[-1]["quote"].endswith("0")
    assert "SENSITIVE" not in str(result)


def test_private_data(tmp_path):
    path = write(
        tmp_path / "logs.jsonl",
        meta(tmp_path),
        message("user", "<environment_context>hidden"),
        message("user", "# AGENTS.md instructions for ..."),
        message("user", "Another language model started to solve this problem"),
        message("assistant", "hidden", channel="analysis"),
        message("developer", "hidden"),
        message("system", "hidden"),
        (
            "response_item",
            {
                "type": "agent_message",
                "author": "/root",
                "content": [
                    {"type": "input_text", "text": "Message Type: MESSAGE\nPayload:"},
                    {"type": "encrypted_content", "text": "hidden"},
                ],
            },
        ),
        ("response_item", {"type": "reasoning", "summary": "hidden"}),
        message("user", "启用 SQLite API_KEY=abc123"),
    )
    data = list(parse(path, tmp_path))
    assert len(data) == 1 and data[0]["quote"] == "启用 SQLite [已脱敏]"
    for text in [
        "Authorization: Bearer hidden",
        "https://usr:hidden@localhost",
        "api_key='hidden with spaces'",
        '{"secret":"hidden"}',
        "sk-hidden123456",
        "token=hidden",
        "密码：hidden",
        "-----BEGIN PRIVATE KEY-----\nhidden\n-----END PRIVATE KEY-----",
        "/Users/hidden/file.py",
        "hidden@example.org",
    ]:
        assert "hidden" not in redact(text)


def test_nested_git_project_is_separate(tmp_path):
    root = tmp_path / "repo"
    inner = root / "other"
    inner.mkdir(parents=True)
    (inner / ".git").write_text("gitdir: elsewhere")
    nested = write(tmp_path / "inner.jsonl", meta(inner), message("user", "另一个项目"))
    parent = write(
        tmp_path / "main.jsonl",
        meta(root),
        message("user", "当前项目"),
        ("turn_context", {"cwd": str(inner)}),
        message("user", "嵌套项目"),
    )
    assert list(scan(root, [nested, parent])) == [(parent, "s")]
    assert [e["quote"] for e in parse(parent, root)] == ["当前项目"]
    assert [e["quote"] for e in parse(nested, inner)] == ["另一个项目"]


def test_private_headers_and_tokens_in_prose(tmp_path):
    for text in [
        '{"Cookie":"session=hidden"}',
        '{"Authorization":"custom hidden"}',
        r'{"password": "escaped \"hidden"}',
        "passphrase=hidden",
        "口令：hidden",
        "session_id=hidden",
        "请用sk-hidden123456",
        "请切换到ghp_hidden123456789",
        "Authorization: Bearer hidden",
    ]:
        assert "hidden" not in redact(text)
    path = write(
        tmp_path / "events.jsonl",
        meta(tmp_path),
        event("agent_message", channel="analysis", message="hidden"),
        message(
            "user",
            "It is reference context only. Only messages submitted after this boundary are active user instructions for this side conversation.",
        ),
        message(
            "assistant",
            "已决定使用 SQLite。\n<oai-mem-citation>hidden</oai-mem-citation>",
        ),
    )
    assert [e["quote"] for e in parse(path, tmp_path)] == ["已决定使用 SQLite。"]


def test_patches_respect_nested_worktree_and_invalid_turn(tmp_path):
    root = tmp_path / "root"
    nested = root / "child"
    nested.mkdir(parents=True)
    (nested / ".git").write_text("gitdir: nested")
    (root / "alias").symlink_to(nested)
    path = write(
        tmp_path / "events.jsonl",
        meta(root),
        event(
            "patch_apply_end",
            success=True,
            changes={
                "child/foreign": {},
                "alias/foreign": {},
                "app.py": {},
                ".env.development": {},
                ".ssh/id_rsa": {},
            },
        ),
        ("turn_context", {"cwd": "bad\0path"}),
        message("user", "hidden"),
        ("turn_context", {"cwd": "."}),
        message("user", "hidden"),
        ("turn_context", {"cwd": str(root)}),
        message("user", "当前项目"),
    )
    rows = list(parse(path, root))
    assert [e["files"] for e in rows] == [["app.py"], []]
    assert rows[-1]["quote"] == "当前项目"


def test_ignore_malformed_rollout_and_cross_cwd_tool_pair(tmp_path):
    path = write(
        tmp_path / "events.jsonl",
        meta(tmp_path),
        (
            "response_item",
            {
                "type": "custom_tool_call",
                "name": "apply_patch",
                "call_id": "a",
                "input": "*** Add File: a.py",
            },
        ),
        ("turn_context", {"cwd": str(tmp_path / "src")}),
        (
            "response_item",
            {
                "type": "custom_tool_call_output",
                "call_id": "a",
                "output": "Success. Updated the following files:\nA a.py",
            },
        ),
        message("user", "同项目"),
    )
    assert [r["quote"] for r in parse(path, tmp_path)] == ["同项目"]
    broken = write(
        tmp_path / "bad.jsonl",
        meta(tmp_path, cwd="/bad\0path"),
        message("user", "hidden"),
    )
    assert not list(parse(broken, tmp_path))
