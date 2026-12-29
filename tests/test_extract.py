"""Deterministic model fixtures exercise provenance validation, not semantic recall."""

import json
import subprocess
from pathlib import Path

import jsonschema
import pytest
from demo import candidate

from dt import extract as ex


@pytest.fixture(autouse=True)
def no_external_model(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("Unmocked model invocation")

    monkeypatch.setattr(ex.subprocess, "run", blocked)


def events(*messages):
    return [
        {
            "id": f"E{i}",
            "session_id": "s1",
            "turn_id": "t1",
            "at": f"2026-02-01T00:00:{i:02d}+00:00",
            "role": role,
            "quote": quote,
            "files": [f"src/{i}.py"] if role == "tool" else [],
            "path": "PRIVATE_LOG_PATH",
        }
        for i, (role, quote) in enumerate(messages)
    ]


def choice(event, origin="autonomous", key="K1", **fields):
    return candidate(event, event["quote"], key, origin) | fields


@pytest.fixture
def evaluate(monkeypatch):
    def invoke(messages, predictions, existing=None):
        existing = existing or []
        calls = []

        def fixed(prompt):
            calls.append(prompt)
            return predictions

        monkeypatch.setattr(ex, "_codex", fixed)
        result = list(ex.extract(messages, existing))
        assert calls == [ex.preview(messages, existing)]
        return result

    return invoke


def test_model_only_and_exact_preview(evaluate):
    messages = events(("human", "请使用 SQLite"), ("model", "我选择 Redis。"))
    assert evaluate(messages, []) == []
    assert "PRIVATE_LOG_PATH" not in ex.preview(messages, [])
    assert set(ex.ORIGINS) == {"human", "delegated", "inferred", "autonomous"}
    assert set(ex.ITEM["properties"]["origin"]["enum"]) == set(ex.ORIGINS)
    assert "propose" not in ex.ITEM["properties"]["action"]["enum"]


def test_model_failure_is_retriable_without_fallback(monkeypatch):
    def unavailable(prompt):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(ex, "_codex", unavailable)
    with pytest.raises(RuntimeError, match="unavailable"):
        list(ex.extract(events(("human", "请使用 SQLite。")), []))


def test_arbitrary_language_no_lexical_gate(evaluate):
    messages = events(
        ("human", "Le stockage restera local. À toi de choisir le moteur."),
        ("model", "Journal persistant sur le disque."),
        ("model", "SQLite pour le moteur."),
        ("model", "WAL par défaut."),
    )
    predictions = [
        choice(messages[0], "human", "K0", title="Le stockage restera local."),
        choice(
            messages[1],
            "inferred",
            "K1",
            authority="E0",
            relations=[{"type": "derived_from", "target": "K0"}],
        ),
        choice(
            messages[2],
            "delegated",
            "K2",
            authority="E0",
            relations=[{"type": "implements", "target": "K1"}],
            sensitive=True,
        ),
        choice(messages[3], "autonomous", "K3"),
    ]
    human, inferred, delegated, auto = evaluate(messages, predictions)
    assert human["decided_by"] == "human"
    assert inferred["relations"] == predictions[1]["relations"]
    assert inferred["evidence"] == ["E0", "E1"]
    assert delegated["evidence"] == ["E0", "E2"] and delegated["sensitive"]
    assert auto["decided_by"] == "model" and not auto["sensitive"]


def test_adopted_proposal_and_multiple_patches(evaluate):
    messages = events(
        ("model", "建议使用本地缓存。"),
        ("human", "可以。"),
        ("tool", "修改第一处"),
        ("tool", "修改第二处"),
    )
    messages[0]["context_only"] = True
    row = choice(
        messages[1],
        "human",
        title="使用本地缓存",
        proposal="E0",
        execution="E2",
        additional_patches=["E3", "E2"],
    )
    [d] = evaluate(messages, [row])
    assert (
        d["proposed_by"] == d["executed_by"] == "model" and d["decided_by"] == "human"
    )
    assert [d["proposed_at"], d["decided_at"], d["executed_at"]] == [
        e["at"] for e in messages[:3]
    ]
    assert d["files"] == ["src/2.py", "src/3.py"]
    assert d["evidence"] == ["E0", "E1", "E2", "E3"]


def test_posthoc_confirmation_preserves_original_actor(evaluate):
    messages = events(
        ("model", "WAL"), ("tool", "写入"), ("human", "同意。"), ("human", "撤销。")
    )
    row = choice(messages[0], execution="E1", confirmation="E2", rejection="E3")
    [d] = evaluate(messages, [row])
    assert d["decided_by"] == "model" and d["origin"] == "autonomous"
    assert (
        d["confirmed_at"] == messages[2]["at"] and d["rejected_at"] == messages[3]["at"]
    )
    assert d["status"] == "rejected"
    # Retrospective human consent cannot be backdated before execution.
    with pytest.raises(RuntimeError, match="证据校验"):
        evaluate(
            messages, [choice(messages[2], "human", proposal="E0", execution="E1")]
        )


@pytest.mark.parametrize(
    "fields",
    [
        {"source": "absent"},
        {"excerpt": "invented"},
        {"title": "invented"},
        {"origin": "human"},
        {"origin": "unknown"},
        {"action": "propose"},
        {"authority": "E1", "origin": "delegated"},
        {"origin": "inferred"},
        {"origin": "delegated", "authority": "E3"},
        {"proposal": "E0"},
        {"execution": "E0"},
        {"execution": "E5"},
        {"additional_patches": ["E1"]},
        {"confirmation": "E2"},
        {"confirmation": "E0"},
        {"rejection": "E6"},
        {"update_id": "missing"},
        {"key": ""},
    ],
)
def test_invalid_citations_never_persist(evaluate, fields):
    messages = events(
        ("human", "需求"),
        ("model", "选择"),
        ("tool", "实施"),
        ("human", "事后"),
        ("agent", "转述"),
        ("tool", "其他会话"),
        ("human", "其他会话"),
    )
    messages[5]["session_id"] = messages[6]["session_id"] = "s2"
    with pytest.raises(RuntimeError, match="证据校验"):
        evaluate(messages, [choice(messages[1]) | fields])


@pytest.mark.parametrize("role", ["agent", "tool", "system"])
def test_nonparticipants_cannot_make_a_choice(evaluate, role):
    messages = events((role, "选择"))
    with pytest.raises(RuntimeError, match="证据校验"):
        evaluate(messages, [choice(messages[0])])


def test_equal_timestamps_context_and_source_order(evaluate):
    messages = events(("human", "授权"), ("model", "选择"), ("human", "批准"))
    for e in messages:
        e["at"] = messages[0]["at"]
    messages[0]["context_only"] = True
    row = choice(messages[1], "delegated", authority="E0", confirmation="E2")
    [d] = evaluate(messages, [choice(messages[0], "human", "K0"), row])
    assert d["evidence"] == ["E0", "E1", "E2"]
    with pytest.raises(RuntimeError, match="证据校验"):
        evaluate(messages, [row | {"authority": "E2"}])
    messages[1]["at"] = "invalid"
    with pytest.raises(RuntimeError, match="证据校验"):
        evaluate(messages, [row])


def test_reason_alternatives_commit_refs_and_relations_require_real_evidence(evaluate):
    messages = events(
        ("human", "离线"),
        ("model", "SQLite 因为兼容性。也考虑过 Redis。"),
        ("tool", "修改并提交 12aBC34 和 123456789abcdef0"),
        ("human", "无关 7654321"),
    )
    row = choice(
        messages[1],
        reason="兼容性",
        alternatives=["Redis", "invented"],
        commit_refs=[
            "12aBC34",
            "12aBC34",
            "1234567",
            "7654321",
            "123456789abcdef0",
            "not-hex",
        ],
        execution="E2",
        relations=[
            {"type": "implements", "target": "K0"},
            {"type": "supersedes", "target": "K1"},
            {"type": "derived_from", "target": "missing"},
        ],
    )
    _, d = evaluate(messages, [choice(messages[0], "human", "K0"), row])
    assert d["reason"] == "兼容性" and d["alternatives"] == ["Redis"]
    assert d["commit_refs"] == ["12aBC34", "123456789abcdef0"]
    assert d["relations"] == [row["relations"][0]]
    [d] = evaluate(messages, [row | {"reason": "invented"}])
    assert d["reason"] == ""


def test_duplicate_ids_cannot_create_ambiguous_references(evaluate):
    messages = events(("model", "A"), ("model", "B"))
    with pytest.raises(RuntimeError, match="证据校验"):
        evaluate(messages, [choice(messages[0]), choice(messages[1])])
    with pytest.raises(ValueError, match="编号"):
        list(ex.extract([messages[0], messages[0]], []))


def test_incremental_implementation_confirmation_and_manual_lock(evaluate):
    messages = events(
        ("model", "A"),
        ("tool", "写入 111aaaa"),
        ("tool", "写入 222bbbb"),
        ("human", "认可"),
    )
    [old] = evaluate(messages[:1], [choice(messages[0], sensitive=True)])
    old.update(id="D001", evidence=messages[:1])
    changes = [
        choice(
            messages[1],
            key="K1",
            action="implement",
            update_id="D001",
            commit_refs=["111aaaa"],
        ),
        choice(
            messages[2],
            key="K2",
            action="implement",
            update_id="D001",
            commit_refs=["222bbbb"],
        ),
        choice(messages[3], "human", key="K3", action="confirm", update_id="D001"),
    ]
    first, second, confirmed = evaluate(messages[1:], changes, [old])
    assert first["executed_at"] == second["executed_at"] == messages[1]["at"]
    assert confirmed["files"] == ["src/1.py", "src/2.py"]
    assert confirmed["commit_refs"] == ["111aaaa", "222bbbb"]
    assert confirmed["review"] == "confirmed" and confirmed["sensitive"]
    assert confirmed["origin"] == "autonomous" and confirmed["title"] == "A"
    assert not evaluate(messages[1:], changes, [old | {"manual": True}])
    assert not evaluate(messages[1:], changes, [old | {"status": "rejected"}])


def test_run_model_reuses_isolated_protocol_with_other_schema(monkeypatch):
    schema = ex.object_schema(name=ex.STRING)

    def fake(cmd, **kwargs):
        assert "--ephemeral" in cmd and "--ignore-user-config" in cmd
        assert cmd[cmd.index("--sandbox") + 1] == "read-only"
        assert kwargs["input"] == "PRIVATE" and kwargs["env"]["DT_EXTRACTING"] == "1"
        assert (
            kwargs["stderr"] == subprocess.DEVNULL
            and kwargs["stdout"] == subprocess.DEVNULL
        )
        path = Path(cmd[cmd.index("--output-schema") + 1])
        assert json.loads(path.read_text()) == schema
        assert path.parent == Path(kwargs["cwd"])
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text('{"name":"OK"}')

    monkeypatch.setattr(ex.subprocess, "run", fake)
    assert ex.run_model("PRIVATE", schema) == {"name": "OK"}


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        '{"decisions":[{}]}',
        '{"decisions":[],"extra":true}',
        '{"decisions":[{"origin":"unknown"}]}',
        None,
    ],
)
def test_cli_failures_are_private(monkeypatch, payload):
    def fake(cmd, **kwargs):
        if payload is None:
            raise subprocess.TimeoutExpired("PRIVATE", 1)
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(payload)

    monkeypatch.setattr(ex.subprocess, "run", fake)
    with pytest.raises(RuntimeError) as err:
        ex._codex("PRIVATE")
    assert "PRIVATE" not in str(err.value)


def test_schema_and_cli_reject_unsavable_unicode(monkeypatch):
    [event] = events(("human", "choice"))
    row = choice(event, "human")
    jsonschema.validate(row, ex.ITEM)
    row["category"] = "\ud800"

    def fake(cmd, **kwargs):
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(
            json.dumps({"decisions": [row]})
        )

    monkeypatch.setattr(ex.subprocess, "run", fake)
    with pytest.raises(RuntimeError, match="UnicodeEncodeError"):
        ex._codex("PRIVATE")


def test_retriable_bad_batch_and_real_abstention(evaluate):
    messages = events(("model", "PRIVATE"))
    with pytest.raises(RuntimeError, match="证据校验") as error:
        evaluate(messages, [choice(messages[0], excerpt="not found")])
    assert "PRIVATE" not in str(error.value)
    assert evaluate(messages, []) == []
    [d] = evaluate(messages, [choice(messages[0])])
    assert d["title"] == "PRIVATE"


def test_update_preserves_out_of_window_links_and_earlier_events(evaluate):
    messages = events(("model", "A"), ("tool", "patch"), ("human", "reject"))
    [old] = evaluate(messages[:1], [choice(messages[0])])
    outside = [{"type": "derived_from", "target": "D001"}]
    old.update(id="D999", evidence=messages[:1], relations=outside)
    patch = choice(messages[1], key="a", action="implement", update_id="D999")
    rejection = choice(messages[2], "human", key="b", action="reject", update_id="D999")
    first, second = evaluate(messages[1:], [rejection, patch], [old])
    assert first["action"] == "implement" and second["status"] == "rejected"
    assert second["files"] == ["src/1.py"]
    assert first["relations"] == second["relations"] == outside


def test_preview_redacts_legacy_text_and_client_supplied_identifiers():
    messages = events(("human", "contact test@example.invalid"))
    messages[0].update(
        session_id="s@example.invalid",
        turn_id="turn@example.invalid",
        files=["private@example.invalid.txt"],
    )
    previous = [
        {
            "id": "D001",
            "title": "email old@example.invalid",
            "origin": "human",
            "status": "active",
        }
    ]
    prompt = ex.preview(messages, previous)
    assert "example.invalid" not in prompt
    assert "example.invalid" in previous[0]["title"]
    assert messages[0]["session_id"] == "s@example.invalid"
