import json
from pathlib import Path

import pytest

from dt import extract as ex


def events(*messages):
    return [
        {
            "id": f"E{i}",
            "session_id": "s1",
            "turn_id": "t1",
            "at": f"2026-02-01T00:00:{i:02d}+00:00",
            "role": role,
            "quote": quote,
            "files": ["src/x.py"] if role == "tool" else [],
            "path": "DO_NOT_SEND",
        }
        for i, (role, quote) in enumerate(messages)
    ]


def test_delegation_derived_and_autonomous():
    es = events(
        ("human", "支持离线使用，其他你自己决定。"),
        ("model", "为了离线使用，需要本地持久化。我选择 SQLite。"),
        ("human", "请添加检索。"),
        ("model", "我选择 BM25。"),
    )
    req, derived, delegated, _, auto = ex.extract(es, [])
    assert [d["origin"] for d in [req, derived, delegated, auto]] == [
        "human",
        "inferred",
        "delegated",
        "autonomous",
    ]
    assert derived["relations"] == [{"type": "derived_from", "target": req["key"]}]
    assert derived["reason"] == "离线使用"
    assert delegated["evidence"] == ["E0", "E1"]
    assert auto["alternatives"] == []


def test_only_context():
    es = events(
        ("human", "支持离线使用，其他你自己决定。"), ("model", "我选择 SQLite。")
    )
    es[0]["context_only"] = True
    [d] = ex.extract(es, [])
    assert d["origin"] == "delegated"


def test_propose_then_accept_and_execute():
    es = events(
        ("model", "建议使用 PostgreSQL"),
        ("human", "可以。"),
        ("model", "已实现 PostgreSQL。"),
    )
    [d] = ex.extract(es, [])
    assert (d["proposed_by"], d["decided_by"], d["executed_by"]) == (
        "model",
        "human",
        "model",
    )
    assert [d["proposed_at"], d["decided_at"], d["executed_at"]] == [
        e["at"] for e in es
    ]


def test_already_done():
    es = events(
        ("model", "我选择 SQLite。"), ("tool", "修改文件 src/x.py"), ("human", "同意。")
    )
    [d] = ex.extract(es, [])
    assert d["origin"] == "autonomous" and d["review"] == "confirmed"
    assert d["files"] == ["src/x.py"] and d["confirmed_at"] == es[2]["at"]


def test_not_adopted():
    es = events(
        ("model", "建议使用 SQLite。"),
        ("human", "批准执行命令。"),
        ("agent", "用户要求使用 PostgreSQL。"),
        ("model", "用户要求使用 MySQL。"),
    )
    assert not list(ex.extract(es, []))


def test_code_only():
    es = events(("tool", "修改文件 src/x.py"))
    assert not list(ex.extract(es, []))


def test_replacement_and_rejection():
    es = events(("model", "我选择 SQLite。"), ("human", "改用 PostgreSQL。"))
    a, b = ex.extract(es, [])
    assert b["relations"] == [{"type": "supersedes", "target": a["key"]}]
    es = events(("model", "我选择 SQLite。"), ("human", "不要用 SQLite。"))
    [d] = ex.extract(es, [])
    assert d["status"] == "rejected" and d["rejected_at"] == es[1]["at"]


def test_updates_and_lock():
    es = events(
        ("model", "建议使用 PostgreSQL。"),
        ("human", "同意。"),
        ("model", "已实现 PostgreSQL。"),
    )
    assert not list(ex.extract(es[:1], []))
    es[0]["context_only"] = True
    [old] = ex.extract(es[:2], [])
    assert old["origin"] == "human" and old["proposed_by"] == "model"
    assert old["proposed_at"] == es[0]["at"] and old["decided_at"] == es[1]["at"]
    old.pop("key")
    old.update(id="D001", evidence=es[:2])
    [implemented] = ex.extract(es[2:], [old])
    assert implemented["action"] == "implement" and implemented["origin"] == "human"
    assert implemented["update_id"] == "D001" and implemented["evidence"] == [
        "E0",
        "E1",
        "E2",
    ]
    assert implemented["proposed_at"] == es[0]["at"]
    old["manual"] = True
    assert not list(ex.extract(es[2:], [old]))


def test_invalid_claims(monkeypatch):
    es = events(
        ("agent", "请使用 X"), ("human", "批准执行命令"), ("model", "我选择 SQLite")
    )
    rows = [ex._candidate(e, e["quote"], f"K{i}", "human") for i, e in enumerate(es)]
    rows.extend(
        [
            dict(rows[-1], key="bad1", source="missing"),
            dict(rows[-1], key="bad2", excerpt="invented"),
            dict(
                rows[-1],
                key="K3",
                origin="delegated",
                authority="E1",
                reason="invented",
                alternatives=["phantom"],
                relations=[{"target": "D999", "type": "implements"}],
            ),
        ]
    )
    monkeypatch.setattr(ex, "_codex", lambda prompt: rows)
    ds = list(ex.extract(es, [], True))
    assert not ds
    rows[-1].update(origin="autonomous", authority="")
    [valid] = ex.extract(es, [], True)
    assert not valid["reason"] and not valid["alternatives"] and not valid["relations"]


def test_implementation_before_acceptance(monkeypatch):
    es = events(
        ("model", "我选择 SQLite。"), ("tool", "修改文件 src/x.py"), ("human", "同意。")
    )
    row = ex._candidate(es[2], "同意。", "K1", "human")
    row.update(proposal="E0", execution="E1")
    monkeypatch.setattr(ex, "_codex", lambda prompt: [row])
    [d] = ex.extract(es, [], True)
    assert d["origin"] == "autonomous" and d["confirmed_at"] == es[-1]["at"]


def test_cli_protocol(monkeypatch):
    es = events(("human", "请用 SQLite。"))

    def fake_run(cmd, **kwargs):
        assert "--ephemeral" in cmd and "--output-schema" in cmd
        assert (
            kwargs["input"] == ex.preview(es, [])
            and "DO_NOT_SEND" not in kwargs["input"]
        )
        assert kwargs["env"]["DT_EXTRACTING"] == "1"
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(
            json.dumps({"decisions": []})
        )

    monkeypatch.setattr(ex.subprocess, "run", fake_run)
    assert not list(ex.extract(es, [], True))

    def fail(*args, **kwargs):
        raise FileNotFoundError("DO_NOT_SEND")

    monkeypatch.setattr(ex.subprocess, "run", fail)
    with pytest.raises(RuntimeError) as err:
        list(ex.extract(es, [], True))
    assert "DO_NOT_SEND" not in str(err.value)


def test_ignore_markdown_research_and_plan():
    es = events(
        (
            "model",
            """我先看一下实现，确认需要检查哪些文件。
<proposed_plan>
## 同类产品调研
其他软件使用 Postgres。
## 设计
采用 SQLite。
| 项目 | 采用 React |
> 例如，使用 MySQL。
```text
我选择 Rust。
```
</proposed_plan>""",
        )
    )
    assert not list(ex.extract(es, []))


def test_reporting_mode_change_does_not_revoke_requirements():
    es = events(
        ("human", "请实现文档编辑。"), ("human", "我切换了新的工作模式，允许并行开发。")
    )
    rows = list(ex.extract(es, []))
    assert rows[0]["origin"] == "human" and not any(d["relations"] for d in rows)


def test_schema_permits_only_decisions():
    assert set(ex.ITEM["properties"]["origin"]["enum"]) == {
        "human",
        "delegated",
        "inferred",
        "autonomous",
    }
    assert "propose" not in ex.ITEM["properties"]["action"]["enum"]


@pytest.mark.parametrize(
    "message",
    [
        "我计划使用 SQLite。",
        "我建议采用 SQLite。",
        "我会使用 SQLite。",
        "用户要求使用 SQLite。",
        "<proposed_plan>使用 SQLite。</proposed_plan>",
        "正在使用 SQLite 进行测试。",
        "已完成测试。",
        "我先检查是否使用 SQLite。",
        "I plan to use SQLite.",
        "I will use SQLite.",
        "测试全部通过。",
        "已执行命令。",
        "已完成开发。",
        "我已经运行了测试。",
    ],
)
def test_exclude_plans_and_operations(message, monkeypatch):
    es = events(("model", message))
    assert not list(ex.extract(es, []))
    row = ex._candidate(es[0], message, "K1", "autonomous")
    monkeypatch.setattr(ex, "_codex", lambda _: [row])
    assert not list(ex.extract(es, [], True))
    if "使用 SQLite" in message:
        row.update(excerpt="使用 SQLite")
        assert not list(ex.extract(es, [], True))


def test_context_only_proposal_is_not_a_decision(monkeypatch):
    es = events(("model", "建议使用 PostgreSQL。"), ("human", "就用 PostgreSQL。"))
    es[0]["context_only"] = True
    assert not list(ex.extract(es[:1], []))
    [accepted] = ex.extract(es, [])
    assert accepted["origin"] == "human"
    assert accepted["evidence"] == ["E0", "E1"]
    assert accepted["proposed_by"] == "model"
    assert accepted["proposed_at"] == es[0]["at"]
    assert accepted["decided_at"] == es[1]["at"]
    rows = [
        ex._candidate(es[0], "建议使用 PostgreSQL", "K1", "autonomous"),
        dict(ex._candidate(es[1], "就用 PostgreSQL", "K2", "human"), proposal="E0"),
    ]
    monkeypatch.setattr(ex, "_codex", lambda _: rows)
    [verified] = ex.extract(es, [], True)
    assert verified["proposed_by"] == "model" and verified["proposed_at"] == es[0]["at"]


def test_model_implements_previous_proposal():
    es = events(
        ("model", "建议使用 PostgreSQL。"),
        ("model", "已实现 PostgreSQL。"),
        ("human", "同意。"),
    )
    es[0]["context_only"] = True
    [d] = ex.extract(es, [])
    assert d["origin"] == "autonomous" and d["review"] == "confirmed"
    assert d["decided_at"] == d["executed_at"] == es[1]["at"]
    assert d["proposed_at"] == es[0]["at"]


def test_rejected_or_ambiguous_proposal():
    assert not list(
        ex.extract(events(("model", "建议使用 SQLite。"), ("human", "不同意。")), [])
    )
    assert not list(
        ex.extract(
            events(("model", "建议使用 SQLite。建议使用 MySQL。"), ("human", "同意。")),
            [],
        )
    )


def test_bad_model_output_is_not_persistable(monkeypatch):
    es = events(
        ("model", "我选择 SQLite。"),
        ("agent", "我选择 PostgreSQL。"),
        ("tool", "修改文件 src/x.py"),
        ("model", "你好。"),
    )
    rows = [
        ex._candidate(es[0], "我选择 SQLite", "K1", "unknown"),
        ex._candidate(es[0], "我选择 SQLite", "K2", "autonomous", "propose"),
        ex._candidate(es[1], "我选择 PostgreSQL", "K3", "autonomous"),
        ex._candidate(es[2], es[2]["quote"], "K4", "autonomous"),
        dict(ex._candidate(es[3], "你好", "K5", "autonomous"), title="采用 MySQL"),
    ]
    monkeypatch.setattr(ex, "_codex", lambda _: rows)
    assert not list(ex.extract(es, [], True))


@pytest.mark.parametrize(
    "text",
    [
        "本地回归盲测已完成。",
        "任务已经完成三轮测试，第四次超时。",
        "两轮回放已通过。",
        "I will switch to SQL.",
        "准备使用 Redis。",
        "执行命令 退出码 0",
        "测试全部通过",
        "The benchmarks have passed.",
    ],
)
def test_old_progress_titles(text):
    assert ex.is_nondecision(text)
    assert not list(ex.extract(events(("model", text)), []))


@pytest.mark.parametrize(
    "text",
    [
        "每个租户都是独立的后台进程，无其他边界。",
        "所有记录要归到同一棵目录树，自行组织分支。",
        "干掉候选项，只记录不提出新的。",
        "不要生成新的建议。",
    ],
)
def test_human_constraints(text):
    assert not ex.is_nondecision(text)
    [d] = ex.extract(events(("human", text)), [])
    assert d["origin"] == "human"


@pytest.mark.parametrize(
    "title", ["采用 MySQL", "建议使用 Redis", "我选择 SQLite，并开启备份"]
)
def test_real_citation_cannot_introduce_an_unrecorded_choice(monkeypatch, title):
    es = events(("model", "我选择 SQLite。"))
    row = ex._candidate(es[0], "我选择 SQLite", "K1", "autonomous")
    row["title"] = title
    monkeypatch.setattr(ex, "_codex", lambda _: [row])
    assert not list(ex.extract(es, [], True))


@pytest.mark.parametrize(
    "response", ["未采纳", "还没同意。", "没有接受。", "别用 SQLite。"]
)
def test_negative_reply_cannot_adopt_a_suggestion(response):
    es = events(("model", "建议使用 SQLite。"), ("human", response))
    assert not list(ex.extract(es, []))


@pytest.mark.parametrize(
    "message",
    [
        "我的建议是：\n使用 Redis。\n开启缓存。",
        "## 备选方案\n- 使用 Redis\n- 启用缓存",
        "我们推荐用 Redis，使用专有缓存。",
        "可能采用 Redis。",
        "已完成代码修改。",
        "可以启用 Redis。",
    ],
)
def test_indirect_suggestions_never_create_choices(message):
    assert not list(ex.extract(events(("model", message)), []))


def test_named_user_choice_takes_precedence_over_a_different_proposal():
    es = events(("model", "建议采用 Redis。"), ("human", "我同意使用 MySQL。"))
    [d] = ex.extract(es, [])
    assert "MySQL" in d["title"] and d["proposed_by"] == "human"
    assert d["evidence"] == ["E1"]


def test_model_echo_does_not_create_an_independent_choice():
    es = events(("human", "请使用 Redis。"), ("model", "采用 Redis。"))
    [d] = ex.extract(es, [])
    assert d["origin"] == "human"


@pytest.mark.parametrize(
    "text", ["要求尽可能减少存储开销。", "Read the approved plan and implement it."]
)
def test_direct_requests_survive_upgrade(text):
    assert not ex.is_nondecision(text)
    [d] = ex.extract(events(("human", text)), [])
    assert d["origin"] == "human"


def test_future_tense_is_not_an_adopted_decision():
    assert not list(
        ex.extract(
            events(("model", "后端将会使用 Redis。"), ("model", "网页会保留旧布局。")),
            [],
        )
    )


def test_user_request_repeated_across_batches():
    es = events(("human", "请使用 Redis。"), ("model", "采用 Redis。"))
    [old] = ex.extract(es[:1], [])
    old.pop("key")
    old.update(id="D001", evidence=es[:1])
    es[0]["context_only"] = True
    assert not list(ex.extract(es, [old]))
    assert not ex.repeats_request("使用 Redis", "不要用 Redis")


def test_successive_patches_survive_same_batch_and_incremental_import():
    es = events(
        ("model", "我选择 Redis。"),
        ("tool", "修改文件 src/x.py"),
        ("tool", "修改文件 src/y.py"),
        ("model", "已使用 Redis。"),
    )
    es[2]["files"] = ["src/y.py"]
    [combined] = ex.extract(es, [])
    assert combined["files"] == ["src/x.py", "src/y.py"]
    assert combined["evidence"] == ["E0", "E1", "E2"]
    assert combined["executed_at"] == es[1]["at"]
    [old] = ex.extract(es[:1], [])
    old.pop("key")
    old.update(id="D001", evidence=es[:1])
    first, second = ex.extract(es[1:3], [old])
    assert first["action"] == second["action"] == "implement"
    assert first["update_id"] == second["update_id"] == "D001"
    assert first["files"] == ["src/x.py"]
    assert second["files"] == combined["files"]
    assert second["evidence"] == combined["evidence"]
    assert second["executed_at"] == first["executed_at"] == es[1]["at"]


@pytest.mark.parametrize(
    "different", [{"turn_id": "t2"}, {"turn_id": ""}, {"session_id": "s2"}]
)
def test_patch_needs_matching_turn_and_session(different):
    es = events(("model", "我选择 Redis。"), ("tool", "修改文件 src/x.py"))
    es[1].update(different)
    [old] = ex.extract(es, [])
    assert old["files"] == []
    old.pop("key")
    old.update(id="D001", evidence=es[:1])
    assert not list(ex.extract(es[1:], [old]))


@pytest.mark.parametrize(
    "answer",
    [
        "禁止使用 Redis。",
        "不要使用 Redis。",
        "不再采用 Redis。",
        "别再用 Redis。",
        "Don't use Redis.",
    ],
)
def test_negation_does_not_choose_the_proposed_option(answer):
    assert not list(
        ex.extract(events(("model", "建议使用 Redis。"), ("human", answer)), [])
    )
    [d] = ex.extract(events(("model", "我选择 Redis。"), ("human", answer)), [])
    assert d["status"] == "rejected"


@pytest.mark.parametrize(
    "answer", ["请确认 Redis 是否合适。", "请确认 Redis 的版本。", "还没有确认 Redis。"]
)
def test_pending_review_is_not_a_rejection_or_confirmation(answer):
    [d] = ex.extract(events(("model", "我选择 Redis。"), ("human", answer)), [])
    assert d["status"] == "active" and d["evidence"] == ["E0"]


@pytest.mark.parametrize(
    "text", ["我自己决定。", "不要自己决定。", "不要让模型自己决定。", "禁止自行选择。"]
)
def test_no_implicit_delegation(text):
    ds = list(ex.extract(events(("human", text), ("model", "我选择 Redis。")), []))
    assert ds[-1]["origin"] == "autonomous"


def test_restated_explicit_choice():
    [d] = ex.extract(
        events(("human", "请使用 Redis。"), ("model", "我选择 Redis。")), []
    )
    assert d["origin"] == "human"


def test_ambiguous_options_need_named_adoption():
    assert not list(
        ex.extract(
            events(("model", "建议使用 Redis 或 SQLite。"), ("human", "同意。")), []
        )
    )
    [d] = ex.extract(
        events(("model", "建议使用 Redis 或 SQLite。"), ("human", "请使用 SQLite。")),
        [],
    )
    assert (
        d["origin"] == "human" and "Redis" not in d["title"] and "SQLite" in d["title"]
    )


@pytest.mark.parametrize(
    "text",
    [
        "我已经完成了修改。",
        "SQLite has not been implemented.",
        "不推荐使用 Redis。",
        "不建议使用 Redis。",
    ],
)
def test_progress_or_negative_advice_is_not_a_decision(text):
    assert not list(ex.extract(events(("model", text)), []))


@pytest.mark.parametrize(
    "result",
    [
        "not json",
        '{"decisions":[{"title":"DO_NOT_SEND"}]}',
        '{"decisions":[],"extra":true}',
    ],
)
def test_malformed_cli_response_is_retriable_and_private(monkeypatch, result):
    def fake_run(cmd, **kwargs):
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(result)

    monkeypatch.setattr(ex.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError) as err:
        list(ex.extract(events(("human", "请使用 Redis。")), [], True))
    assert "DO_NOT_SEND" not in str(err.value)


@pytest.mark.parametrize(
    ("source", "excerpt", "title"),
    [
        ("禁止使用 Redis。", "禁止使用 Redis", "使用 Redis"),
        ("禁止使用 Redis。", "使用 Redis", "使用 Redis"),
        ("Don't use Redis.", "use Redis", "use Redis"),
    ],
)
def test_model_cannot_trim_a_prohibition(monkeypatch, source, excerpt, title):
    es = events(("human", source))
    row = ex._candidate(es[0], excerpt, "K1", "human")
    row["title"] = title
    monkeypatch.setattr(ex, "_codex", lambda _: [row])
    assert not list(ex.extract(es, [], True))


@pytest.mark.parametrize(
    ("proposal", "answer"),
    [
        ("建议使用 Redis。", "请使用 SQLite。"),
        ("建议使用 Redis。", "不要使用 Redis。"),
        ("建议使用 Redis 或 SQLite。", "同意。"),
        ("建议使用 Redis。建议采用 SQLite。", "同意。"),
        ("不建议使用 Redis。", "同意。"),
    ],
)
def test_model_cannot_invent_adoption(monkeypatch, proposal, answer):
    es = events(("model", proposal), ("human", answer))
    row = ex._candidate(es[1], answer, "K1", "human")
    row.update(proposal="E0", title="使用 Redis")
    monkeypatch.setattr(ex, "_codex", lambda _: [row])
    assert not list(ex.extract(es, [], True))


def test_invalid_unicode_from_cli_never_reaches_storage(monkeypatch):
    es = events(("human", "请使用 Redis。"))
    row = ex._candidate(es[0], es[0]["quote"], "K1", "human")
    row.update(category="\ud800", rejection="")

    def fake_run(cmd, **kwargs):
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(
            json.dumps({"decisions": [row]})
        )

    monkeypatch.setattr(ex.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="UnicodeEncodeError"):
        list(ex.extract(es, [], True))
