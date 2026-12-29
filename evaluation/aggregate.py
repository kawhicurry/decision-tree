"""Score several disjoint, sealed runs with micro-averaged metrics."""

import argparse
import gzip
import json
from pathlib import Path

from .blind import annotate, load, metrics, require


def combine(runs):
    config = None
    sets = [{} for _ in range(4)]
    sessions = set()
    for run in runs:
        annotate(run, True)
        freeze = load(run / "freeze.json")
        current = (freeze["hashes"], freeze["engine"])
        require(config is None or current == config, "只能合并同版本、同引擎的预测")
        config = current
        for suffix, target in zip(
            ("cases", "gold", "predictions", "alignment"), sets, strict=True
        ):
            source = (
                json.loads(gzip.decompress((run / "predictions.json.gz").read_bytes()))
                if suffix == "predictions"
                else load(run / (suffix + ".json"))
            )
            for cid, items in source.items():
                if suffix == "cases":
                    sid = items[0]["session_id"]
                    require(sid not in sessions, "不能重复计入同一会话")
                    sessions.add(sid)
                target[str(run) + "/" + cid] = items
    return metrics(*sets)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    print(json.dumps(combine(parser.parse_args().runs), indent=2))
