import gzip
import json
from argparse import Namespace

import pytest
from demo import candidate

from dt import extract
from evaluation.blind import annotate, digest, encode, load, metrics, predict, validate


def item(key, origin, target=None):
    return {
        "key": key,
        "title": "choice",
        "origin": origin,
        "evidence": ["E1"],
        "relations": [{"type": "implements", "target": target}] if target else [],
    }


def test_historical_metrics_include_unmatched_edges_and_abstentions():
    cases = {
        "c": [
            {
                "id": "E1",
                "role": "human",
                "session_id": "S",
                "quote": "choice",
                "line": 8,
            }
        ]
    }
    gold = {
        "c": [
            item("a", "human"),
            item("b", "delegated", "a"),
            item("c", "autonomous", "a"),
        ]
    }
    pred = {
        "c": [
            item("x", "human"),
            item("y", "unknown", "x"),
            item("z", "human", "x"),
            item("w", "inferred"),
        ]
    }
    aligned = {"c": {"x": "a", "y": "b", "z": None, "w": None}}
    report = metrics(cases, gold, pred, aligned)
    assert report["precision"] == 1 / 2
    assert report["recall"] == 2 / 3
    assert report["origin_accuracy"] == report["human_precision"] == 1 / 2
    assert report["relation_precision"] == report["relation_recall"] == 1 / 2
    assert report["certain_evidence_coverage"] == 2 / 3
    assert report["counts"]["unknown"] == 1
    aligned["c"]["w"] = "a"
    with pytest.raises(ValueError, match="一一对应"):
        metrics(cases, gold, pred, aligned)
    empty = metrics(cases, {"c": []}, {"c": []}, {"c": {}})
    assert empty["precision"] is None and empty["human_precision"] is None


@pytest.fixture
def sampling(tmp_path, monkeypatch):
    def fixed_model(prompt):
        [event] = json.loads(prompt[len(extract.PROMPT) :])["events"]
        return [candidate(event, event["quote"], "K1", "human")]

    monkeypatch.setattr(extract, "_codex", fixed_model)
    run = tmp_path / "holdout"
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    for sid in ("s1", "s2"):
        path = sessions / f"{sid}.jsonl"
        path.write_text(
            "\n".join(
                json.dumps(e)
                for e in [
                    {
                        "type": "session_meta",
                        "payload": {"cwd": str(tmp_path), "id": sid},
                    },
                    {
                        "type": "event_msg",
                        "timestamp": "2026-12-01T00:00:00Z",
                        "payload": {"type": "user_message", "message": "使用 SQLite"},
                    },
                ]
            )
        )
    args = Namespace(
        project=tmp_path,
        root=[sessions],
        run=run,
        count=1,
        max_bytes=1000,
        max_chars=30,
        seed=42,
        model=True,
        exclude=["s1"],
    )
    return args


def test_seal_before_reveal_and_verify_integrity(sampling):
    run = sampling.run
    result = predict(sampling)
    assert load(run / "freeze.json")["decision_schema"] == 2
    assert result["sessions"] == 1
    assert not (run / "predictions.json").exists()
    event = load(run / "cases.json")["C001"][0]
    assert event["session_id"] == "s2" and "path" not in event
    with pytest.raises(ValueError, match="标注"):
        annotate(run, False)
    truth = item("G", "human")
    truth["evidence"] = [event["id"]]
    (run / "gold.json").write_text(json.dumps({"C001": [truth]}))
    annotate(run, False)
    assert load(run / "alignment.json") == {"C001": {"K1": ""}}
    (run / "alignment.json").write_text(json.dumps({"C001": {"K1": "G"}}))
    result = annotate(run, True)
    assert result["origin_accuracy"] == 1.0
    assert "unknown" not in result["counts"]
    (run / "gold.json").write_text(json.dumps({"C001": []}))
    with pytest.raises(ValueError, match="标注已变化"):
        annotate(run, True)
    (run / "cases.json").write_text("{}")
    with pytest.raises(ValueError, match="封存"):
        annotate(run, True)


@pytest.mark.parametrize(
    "invalid",
    [
        {"origin": "unknown"},
        {"status": "proposed"},
        {"action": "propose"},
        {"speculative": True},
        {"origin": "delegated"},
        {"decided_by": "model"},
    ],
)
def test_new_round_rejects_uncertain_or_pending_records(sampling, monkeypatch, invalid):
    run = sampling.run
    predict(sampling)
    data = load(run / "cases.json")
    row = item("G", "human") | invalid
    row["evidence"] = [data["C001"][0]["id"]]
    (run / "gold.json").write_bytes(encode({"C001": [row]}))
    with pytest.raises(ValueError):
        annotate(run, False)
    assert (
        not (run / "gold-seal.json").exists()
        and not (run / "predictions.json").exists()
    )
    monkeypatch.setattr("evaluation.blind.extract.extract", lambda *_: [row])
    sampling.run = run.parent / "another"
    with pytest.raises(ValueError):
        predict(sampling)
    assert not (sampling.run / "predictions.json.gz").exists()


def test_adopted_choices_and_superseded_history_are_valid():
    events = [
        {"id": "E1", "role": "human", "line": 1, "quote": "user", "session_id": "s"},
        {"id": "E2", "role": "model", "line": 2, "quote": "model", "session_id": "s"},
    ]
    choices = [
        item(str(i), origin) | {"evidence": ["E1", "E2"]}
        for i, origin in enumerate(("human", "delegated", "inferred", "autonomous"))
    ]
    choices[0].update(proposed_by="model", decided_by="human", status="superseded")
    choices[1].update(status="rejected")
    assert len(validate(choices, events)) == 4


def test_legacy_sealed_scores_are_preserved(tmp_path):
    from evaluation.aggregate import combine

    case = {
        "C001": [
            {
                "id": "E1",
                "role": "model",
                "session_id": "s",
                "line": 1,
                "quote": "suggestion",
            }
        ]
    }
    gold = {"C001": [item("G", "unknown")]}
    predictions = {"C001": [item("P", "unknown") | {"status": "proposed"}]}
    sealed = {
        "freeze.json": encode({"hashes": {}, "engine": "rules"}),
        "sample.json": encode({}),
        "cases.json": encode(case),
        "predictions.json.gz": gzip.compress(encode(predictions)),
    }
    for name, data in sealed.items():
        (tmp_path / name).write_bytes(data)
    (tmp_path / "seal.json").write_bytes(
        encode({k: digest(v) for k, v in sealed.items()})
    )
    (tmp_path / "gold.json").write_bytes(encode(gold))
    (tmp_path / "gold-seal.json").write_bytes(encode({"sha256": digest(encode(gold))}))
    (tmp_path / "alignment.json").write_bytes(encode({"C001": {"P": "G"}}))
    result = annotate(tmp_path, True)
    assert result["counts"]["unknown"] == 1 and result["origin_accuracy"] == 1
    assert result["certain_evidence_coverage"] is None
    assert combine([tmp_path]) == result


def test_predict_requires_explicit_authorization_before_sampling(sampling):
    sampling.model = False
    with pytest.raises(ValueError, match="--model"):
        predict(sampling)
    assert not sampling.run.exists()
