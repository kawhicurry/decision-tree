"""Read-only Git integration. Never use Git author data for attribution."""

import os
import re
import subprocess
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .extract import commit_tokens
from .parser import project_file

WINDOW = 86400


def git(root, *args):
    # A caller may be running in a different repository's hook. Environment
    # overrides take precedence over -C and can silently redirect blame.
    env = os.environ.copy()
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_PREFIX",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
    ):
        env.pop(key, None)
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    try:
        result = subprocess.run(
            [
                "git",
                "--no-pager",
                "--literal-pathspecs",
                "-c",
                "log.showSignature=false",
                "-C",
                str(root),
                *args,
            ],
            env=env,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        if result.returncode == 0:
            text = result.stdout.decode(errors="replace")
            return text if "-z" in args else text.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def resolve(root, sha):
    if not re.fullmatch("[a-fA-F0-9]{4,64}", sha):
        raise ValueError("请输入有效的 commit 哈希")
    full = git(root, "rev-parse", "--verify", sha + "^{commit}")
    if not full.startswith(sha.lower()):
        raise ValueError("该项目中找不到唯一的提交")
    return full


def blame(root, path, line):
    root = Path(root).resolve()
    path = project_file(str(path), root, root)
    if line < 1 or not path:
        raise ValueError("无效的代码位置")
    raw = git(
        root,
        "blame",
        "--no-textconv",
        "--line-porcelain",
        "-L",
        f"{line},{line}",
        "--",
        path,
    )
    return raw.split()[0] if raw and raw[0:40] != "0" * 40 else None


def _history(root, paths, earliest, latest):
    """Batch pathspecs and limit traversals to the observation window."""
    index = defaultdict(list)
    for i in range(0, len(paths), 256):
        raw = git(
            root,
            "log",
            "--all",
            "--relative",
            "--no-renames",
            "--name-only",
            "-z",
            "--format=%x00%H %ct",
            f"--since=@{earliest - WINDOW}",
            f"--until=@{latest + WINDOW}",
            "--",
            *paths[i : i + 256],
        )
        # NUL framing preserves whitespace, line breaks and non-ASCII filenames.
        for block in raw.removeprefix("\0").split("\0\0"):
            header, sep, names = block.partition("\0\n")
            if not sep:
                continue
            if not re.fullmatch(r"[a-f0-9]{40,64} [0-9]+", header):
                continue
            sha, ts = header.split()
            for name in names.rstrip("\0").split("\0"):
                index[name].append((int(ts), sha))
    for rows in index.values():
        rows.sort()
    return index


def _verified(root, ref):
    """Even an explicitly reported commit must actually touch the file."""
    try:
        sha = resolve(root, ref)
    except ValueError:
        return None, set()
    raw = git(
        root,
        "diff-tree",
        "--root",
        "-r",
        "-m",
        "--no-commit-id",
        "--name-only",
        "-z",
        "--relative",
        "--no-renames",
        sha,
    )
    return sha, set(raw.split("\0"))


def _references(d):
    # Only model-attributed exact spans or structured tool metadata.
    if d.get("commit_refs"):
        cited = commit_tokens(d["evidence"])
        yield from (ref for ref in d["commit_refs"] if ref in cited)
    for event in d["evidence"]:
        if event["role"] == "tool" and event.get("sha"):
            yield event["sha"]


def file_links(d):
    refs = defaultdict(list)
    patches = defaultdict(list)
    for e in d["evidence"]:
        for name in e.get("files", []):
            refs[name].append(e["id"])
            if e["role"] == "tool":
                patches[name].append(e["id"])
    return [
        {
            "path": name,
            "strength": "direct" if patches[name] else "candidate",
            "evidence": patches[name] or refs[name],
        }
        for name in d["files"]
    ]


def enrich(root, items):
    root = Path(root).resolve()
    observations = []
    paths = set()
    valid = {
        p
        for p in {name for d in items for name in d["files"]}
        if p and project_file(p, root, root) == p
    }
    for d in items:
        d["file_links"] = file_links(d)
        # A fresh lookup replaces automatic hints, including when the checkout
        # disappeared, a path became private or the file list changed.
        d["commits"] = [c for c in d["commits"] if c["strength"] == "explicit"]
        files = sorted(valid.intersection(d["files"]))
        if not files:
            continue
        # A later review and an unrelated patch are not evidence that this
        # file changed around that time. Keep each path's time window separate.
        times = defaultdict(set)
        for e in d["evidence"]:
            if not e.get("at") or not e.get("files"):
                continue
            try:
                stamp = datetime.fromisoformat(e["at"])
                if not stamp.tzinfo:
                    continue
                ts = int(stamp.timestamp())
            except (TypeError, ValueError, OverflowError, OSError):
                continue
            for name in valid.intersection(e["files"]):
                times[name].add(ts)
        observations.append((d, times, files))
        paths.update(times)
    if not observations or not git(root, "rev-parse", "--show-toplevel"):
        return
    all_times = [
        t for _, times, _ in observations for stamps in times.values() for t in stamps
    ]
    history = (
        _history(root, sorted(paths), min(all_times), max(all_times))
        if all_times
        else {}
    )
    verified = {}
    for d, times, files in observations:
        links = {c["sha"]: c for c in d["commits"]}
        for ref in _references(d):
            if ref not in verified:
                verified[ref] = _verified(root, ref)
            sha, changed = verified[ref]
            if sha and changed.intersection(files):
                links.setdefault(sha, {"sha": sha, "strength": "direct"})
        for path in files:
            rows = history.get(path, [])
            for t in sorted(times[path]):
                start = bisect_left(rows, (t - WINDOW,))
                end = bisect_left(rows, (t + WINDOW + 1,))
                for _, sha in rows[start:end]:
                    links.setdefault(sha, {"sha": sha, "strength": "candidate"})
        d["commits"] = list(links.values())
