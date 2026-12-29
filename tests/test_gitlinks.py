import os
import subprocess

import pytest

from dt import gitlinks

WHEN = "2026-12-28T10:20:30+08:00"
OLD = "2026-12-20T00:00:00+00:00"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Unrelated")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Unrelated")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "local@example.invalid")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "local@example.invalid")

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(tmp_path), *args], text=True
        ).strip()

    git("init", "-q")
    root = tmp_path / "sub"
    root.mkdir()

    def commit(when, changes):
        monkeypatch.setenv("GIT_AUTHOR_DATE", when)
        monkeypatch.setenv("GIT_COMMITTER_DATE", when)
        for name, content in changes.items():
            (root / name).write_text(content)
        git("add", ".")
        git("commit", "-qm", "test")
        return git("rev-parse", "HEAD")

    return root, commit


def decision(files):
    return {
        "files": files,
        "commits": [],
        "decided_by": "model",
        "evidence": [
            {
                "id": "E1",
                "role": "tool",
                "at": WHEN,
                "files": files,
                "quote": "修改文件 " + "、".join(files),
            }
        ],
    }


def test_no_git_or_uncommitted_patch(tmp_path):
    d = decision(["a"])
    d["files"] = ["a", "b"]
    d["evidence"].append(
        {"id": "E2", "role": "model", "files": ["a", "b"], "quote": "修改文件 a b"}
    )
    gitlinks.enrich(tmp_path, [d])
    assert d["commits"] == []
    assert d["file_links"] == [
        {"path": "a", "strength": "direct", "evidence": ["E1"]},
        {"path": "b", "strength": "candidate", "evidence": ["E2"]},
    ]


def test_batch_history_and_blame(repo, monkeypatch):
    root, commit = repo
    names = ["路径 [a].py", "file\nname", *[f"file{i}" for i in range(50)]]
    first = commit(OLD, {name: "original\n" for name in names})
    second = commit(WHEN, {name: "original\nnew\n" for name in names})
    commit(WHEN, {"other": "unrelated"})
    decisions = [decision([name]) for name in names]
    logs = []
    original = gitlinks.git

    def traced(root, *args):
        if args[0] == "log":
            logs.append(args)
        return original(root, *args)

    monkeypatch.setattr(gitlinks, "git", traced)
    gitlinks.enrich(root, decisions)
    assert len(logs) == 1
    for d in decisions:
        assert d["commits"] == [{"sha": second, "strength": "candidate"}]
        assert d["file_links"][0]["strength"] == "direct"
        assert d["decided_by"] == "model"
    assert gitlinks.blame(root, names[0], 1) == first
    assert gitlinks.blame(root, names[0], 2) == second
    (root / names[0]).write_text("working tree\n")
    assert gitlinks.blame(root, names[0], 1) is None
    with pytest.raises(ValueError):
        gitlinks.blame(root, "../out", 1)
    with pytest.raises(ValueError):
        gitlinks.blame(root, names[0], 0)


def test_commit_needs_explicit_report_and_changed_file(repo):
    root, commit = repo
    old = commit(OLD, {"a": "old"})
    unrelated = commit(OLD, {"b": "unrelated"})
    current = commit(WHEN, {"a": "new"})
    d = decision(["a"])
    d["evidence"].append(
        {
            "id": "E2",
            "role": "model",
            "at": WHEN,
            "files": [],
            "quote": f"已提交 {old[:9]}。已提交 {unrelated}。参考 {current}。",
        }
    )
    d["commit_refs"] = [old[:9], unrelated]
    gitlinks.enrich(root, [d])
    assert d["commits"] == [
        {"sha": old, "strength": "direct"},
        {"sha": current, "strength": "candidate"},
    ]
    assert gitlinks.resolve(root, current[:9]) == current
    with pytest.raises(ValueError):
        gitlinks.resolve(root, "--all")
    d["commits"] = [{"sha": old, "strength": "explicit"}]
    d["evidence"][0]["sha"] = current
    gitlinks.enrich(root, [d])
    assert d["commits"] == [
        {"sha": old, "strength": "explicit"},
        {"sha": current, "strength": "direct"},
    ]


def test_git_context_and_nested_checkout_are_isolated(repo, monkeypatch):
    root, commit = repo
    original = commit(WHEN, {"app.py": "outer\n"})
    nested = root / "nested"
    nested.mkdir()
    subprocess.run(["git", "-C", str(nested), "init", "-q"], check=True)
    (nested / "app.py").write_text("inner\n")
    subprocess.run(["git", "-C", str(nested), "add", "."], check=True)
    subprocess.run(["git", "-C", str(nested), "commit", "-qm", "inner"], check=True)
    inner = gitlinks.git(nested, "rev-parse", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(nested / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(nested))
    assert gitlinks.blame(root, "app.py", 1) == original
    assert gitlinks.blame(nested, "app.py", 1) == inner
    with pytest.raises(ValueError):
        gitlinks.resolve(root, inner)
    with pytest.raises(ValueError):
        gitlinks.blame(root, "nested/app.py", 1)
    with pytest.raises(ValueError):
        gitlinks.blame(root, ".git/config", 1)
    d = decision(["app.py"])
    gitlinks.enrich(root, [d])
    assert d["commits"] == [{"sha": original, "strength": "candidate"}]


def test_git_history_ignores_invalid_paths_without_losing_good_matches(repo):
    root, commit = repo
    original = commit(WHEN, {"app.py": "new\n"})
    decisions = [decision([p]) for p in ("../other", "bad\0name", "app.py")]
    gitlinks.enrich(root, decisions)
    assert [d["commits"] for d in decisions] == [
        [],
        [],
        [{"sha": original, "strength": "candidate"}],
    ]


def test_candidates_use_each_file_observation_time(repo):
    root, commit = repo
    a = commit(OLD, {"a": "old A\n"})
    commit(OLD, {"b": "unrelated old B\n"})
    commit(WHEN, {"a": "unrelated new A\n"})
    b = commit(WHEN, {"b": "new B\n"})
    d = decision(["a", "b"])
    d["evidence"] = [
        {"id": "Ea", "role": "tool", "at": OLD, "quote": "patch a", "files": ["a"]},
        {"id": "Eb", "role": "tool", "at": WHEN, "quote": "patch b", "files": ["b"]},
    ]
    gitlinks.enrich(root, [d])
    assert {link["sha"] for link in d["commits"]} == {a, b}


def test_later_approval_does_not_widen_lookup_window(repo):
    root, commit = repo
    expected = commit(OLD, {"a": "one\n"})
    commit(WHEN, {"a": "different work\n"})
    d = decision(["a"])
    d["evidence"][0]["at"] = OLD
    d["evidence"].append(
        {"id": "E2", "role": "human", "at": WHEN, "quote": "Reviewed", "files": []}
    )
    gitlinks.enrich(root, [d])
    assert d["commits"] == [{"sha": expected, "strength": "candidate"}]


def test_direct_hash_must_be_an_exact_cited_token(repo):
    root, commit = repo
    sha = commit(OLD, {"a": "one\n"})
    d = decision(["a"])
    d["evidence"].append(
        {
            "id": "E2",
            "role": "model",
            "at": WHEN,
            "quote": f"identifier {sha[:9]}fff",
            "files": [],
        }
    )
    d["commit_refs"] = [sha[:9]]
    gitlinks.enrich(root, [d])
    assert not d["commits"]


def test_reusing_results_drops_stale_automatic_links(repo):
    root, commit = repo
    sha = commit(WHEN, {"a": "one\n"})
    d = decision(["a"])
    gitlinks.enrich(root, [d])
    assert d["commits"] == [{"sha": sha, "strength": "candidate"}]
    d["files"] = []
    gitlinks.enrich(root, [d])
    assert not d["commits"]
