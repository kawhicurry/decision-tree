"""Freeze → sample → seal predictions → annotate → align → score."""

import argparse
import gzip
import hashlib
import json
import os
import random
import secrets
import sys
from collections import Counter
from pathlib import Path

from dt import extract, parser

DECISION_SCHEMA = 2
ORIGINS = set(extract.ORIGINS)


def encode(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()


def load(path):
    return json.loads(path.read_bytes())


def write(path, data):
    with path.open("xb") as f:
        f.write(data if isinstance(data, bytes) else encode(data))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def freeze():
    sources = [Path(parser.__file__), Path(extract.__file__), Path(__file__)]
    return {
        "sources": {p.name: digest(p.read_bytes()) for p in sources},
        "prompt": digest(extract.PROMPT.encode()),
        "schema": digest(encode(extract.SCHEMA)),
    }


def sample(args, seed):
    paths = {}
    for path, sid in parser.scan(args.project, args.root):
        if sid not in args.exclude and (
            not args.max_bytes or path.stat().st_size <= args.max_bytes
        ):
            paths.setdefault(sid, path)
    pool = sorted(paths)
    random.Random(seed).shuffle(pool)
    cases = {}
    for sid in pool:
        events = list(parser.parse(paths[sid], args.project))
        if not any(e["role"] == "human" for e in events):
            continue
        if args.max_chars and sum(len(e["quote"]) for e in events) > args.max_chars:
            continue
        # No source paths in the annotation artifact.
        for e in events:
            e.pop("path", None)
        cases[f"C{len(cases) + 1:03d}"] = events
        if len(cases) == args.count:
            return cases
    raise ValueError(f"仅有 {len(cases)} 份合格会话，未达到计划数量")


def predict(args):
    require(args.model, "预测必须使用 --model 明确允许向 Codex 发送脱敏会话")
    run = args.run
    run.mkdir(parents=True, mode=0o700)
    seed = args.seed if args.seed is not None else secrets.randbits(64)
    config = {
        "decision_schema": DECISION_SCHEMA,
        "seed": seed,
        "count": args.count,
        "max_bytes": args.max_bytes,
        "max_chars": args.max_chars,
        "exclude": args.exclude,
        "engine": "codex",
        "python": sys.version.split()[0],
        "hashes": freeze(),
    }
    write(run / "freeze.json", config)
    cases = sample(args, seed)
    write(
        run / "sample.json",
        {cid: digest(encode(events)) for cid, events in cases.items()},
    )
    predictions = {
        cid: list(extract.extract(events, [])) for cid, events in cases.items()
    }
    for cid, rows in predictions.items():
        validate(rows, cases[cid])
    require(freeze() == config["hashes"], "提取期间代码发生变化，请使用新的未见样本")
    payload = gzip.compress(encode(predictions), mtime=0)
    write(run / "predictions.json.gz", payload)
    seal = {
        name: digest((run / name).read_bytes())
        for name in ("freeze.json", "sample.json", "predictions.json.gz")
    }
    seal["cases.json"] = digest(encode(cases))
    write(run / "seal.json", seal)
    write(run / "cases.json", cases)
    write(run / "gold.json", {cid: None for cid in cases})
    return {"seed": seed, "sessions": len(cases), "seal_sha256": digest(encode(seal))}


def validate(rows, events, *, legacy=False):
    require(isinstance(rows, list), "请标注所有样本，没有决策请填 []")
    keys = {r["key"] for r in rows}
    require(len(keys) == len(rows) and all(keys), "决策 key 必须唯一且非空")
    index = {e["id"]: e for e in events}
    origins = ORIGINS | {"unknown"} if legacy else ORIGINS
    for r in rows:
        require(r["title"].strip() and r["origin"] in origins, "决策标题或来源无效")
        require(
            r["evidence"] and set(r["evidence"]) <= index.keys(), "证据必须来自当前会话"
        )
        if not legacy:
            actor = "human" if r["origin"] == "human" else "model"
            require(
                r.get("status", "active") in {"active", "rejected", "superseded"}
                and r.get("action") not in {"propose", "proposed"}
                and not r.get("speculative"),
                "仅收录已经作出的决策",
            )
            require(
                r.get("decided_by", actor) == actor and traceable(r, index),
                "缺少可定位的决策归属证据",
            )
        for edge in r.get("relations", []):
            require(
                edge["type"] in extract.RELATIONS
                and edge["target"] in keys - {r["key"]},
                "无效的关系",
            )
    return {r["key"]: r for r in rows}


def edges(items):
    return {
        (key, r["type"], r["target"])
        for key, d in items.items()
        for r in d.get("relations", [])
    }


def traceable(d, index):
    roles = {
        "human": {"human"},
        "autonomous": {"model"},
        "delegated": {"human", "model"},
        "inferred": {"human", "model"},
    }
    cited = [index[k] for k in d["evidence"]]
    return d["origin"] in roles and roles[d["origin"]] <= {
        e["role"]
        for e in cited
        if e.get("line") and e.get("quote") and e.get("session_id")
    }


def metrics(cases, gold, predictions, alignment):
    """Compute counts for already validated runs, including historical aggregates."""
    require(
        cases.keys() == gold.keys() == predictions.keys() == alignment.keys(),
        "样本集合不一致",
    )
    counts = Counter()
    for cid, events in cases.items():
        truth = validate(gold[cid], events, legacy=True)
        guesses = validate(predictions[cid], events, legacy=True)
        mapping = alignment[cid]
        require(
            isinstance(mapping, dict) and mapping.keys() == guesses.keys(),
            "每条预测都要对齐，误报填 null",
        )
        matched = {k: v for k, v in mapping.items() if v is not None}
        require(
            set(matched.values()) <= truth.keys()
            and len(set(matched.values())) == len(matched),
            "对齐必须一一对应",
        )
        index = {e["id"]: e for e in events}
        ge, pe = edges(truth), edges(guesses)
        counts.update(
            sessions=1,
            gold=len(truth),
            predicted=len(guesses),
            matched=len(matched),
            correct_origin=sum(
                guesses[k]["origin"] == truth[v]["origin"] for k, v in matched.items()
            ),
            predicted_human=sum(d["origin"] == "human" for d in guesses.values()),
            correct_human=sum(
                guesses[k]["origin"] == truth[v]["origin"] == "human"
                for k, v in matched.items()
            ),
            gold_edges=len(ge),
            predicted_edges=len(pe),
            correct_edges=sum((mapping[a], t, mapping[b]) in ge for a, t, b in pe),
            traceable=sum(traceable(d, index) for d in guesses.values()),
            certain=sum(d["origin"] != "unknown" for d in guesses.values()),
        )
        if any(d["origin"] == "unknown" for d in (*truth.values(), *guesses.values())):
            counts["unknown"] += sum(d["origin"] == "unknown" for d in guesses.values())

    def rate(n, d):
        return counts[n] / counts[d] if counts[d] else None

    return {
        "counts": dict(counts),
        "precision": rate("matched", "predicted"),
        "recall": rate("matched", "gold"),
        "origin_accuracy": rate("correct_origin", "matched"),
        "human_precision": rate("correct_human", "predicted_human"),
        "relation_precision": rate("correct_edges", "predicted_edges"),
        "relation_recall": rate("correct_edges", "gold_edges"),
        "certain_evidence_coverage": rate("traceable", "certain"),
    }


def annotate(run, score):
    seal = load(run / "seal.json")
    require(
        set(seal)
        == {"freeze.json", "sample.json", "predictions.json.gz", "cases.json"},
        "封存清单不完整",
    )
    for name, value in seal.items():
        require(
            digest((run / name).read_bytes()) == value,
            "封存文件被修改",
        )
    schema = load(run / "freeze.json").get("decision_schema", 1)
    require(schema in (1, DECISION_SCHEMA), "不支持此标注版本")
    legacy = score and schema == 1
    cases, gold = load(run / "cases.json"), load(run / "gold.json")
    require(gold.keys() == cases.keys(), "标注样本不完整")
    for cid, events in cases.items():
        validate(gold[cid], events, legacy=legacy)
    signature = digest((run / "gold.json").read_bytes())
    if score:
        require(signature == load(run / "gold-seal.json")["sha256"], "标注已变化")
    predictions = json.loads(
        gzip.decompress((run / "predictions.json.gz").read_bytes())
    )
    require(predictions.keys() == cases.keys(), "预测样本不完整")
    for cid, events in cases.items():
        validate(predictions[cid], events, legacy=legacy)
    if score:
        return metrics(cases, gold, predictions, load(run / "alignment.json"))
    write(run / "gold-seal.json", {"sha256": signature})
    write(run / "predictions.json", predictions)
    write(
        run / "alignment.json",
        {c: {r["key"]: "" for r in rows} for c, rows in predictions.items()},
    )
    return {"gold_sha256": signature}


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    sampling = commands.add_parser("predict")
    sampling.add_argument("run", type=Path)
    sampling.add_argument("--project", type=Path, required=True)
    sampling.add_argument("--root", type=Path, action="append", required=True)
    sampling.add_argument("--count", type=int, default=1)
    sampling.add_argument("--seed", type=int)
    sampling.add_argument("--exclude", action="append", default=[])
    sampling.add_argument("--max-bytes", type=int, default=0)
    sampling.add_argument("--max-chars", type=int, default=0)
    sampling.add_argument(
        "--model",
        action="store_true",
        required=True,
        help="显式允许向 codex exec 发送抽中的脱敏会话",
    )
    for name in ("seal-gold", "score"):
        commands.add_parser(name).add_argument("run", type=Path)
    args = cli.parse_args()
    try:
        result = (
            predict(args)
            if args.action == "predict"
            else annotate(args.run, args.action == "score")
        )
    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        cli.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
