"""Local reproducible Git + Codex data, no user sessions or existing repository required."""

import json
import subprocess
import sys
from pathlib import Path


def candidate(event, text, key, origin, action="choose"):
    """Build a complete synthetic response row for tests, without interpreting text."""
    return {
        "key": key,
        "title": text,
        "category": "",
        "origin": origin,
        "action": action,
        "update_id": "",
        "source": event["id"],
        "excerpt": text,
        "proposal": "",
        "authority": "",
        "execution": "",
        "additional_patches": [],
        "confirmation": "",
        "rejection": "",
        "reason": "",
        "alternatives": [],
        "relations": [],
        "sensitive": False,
        "commit_refs": [],
    }


def rollout(file, project, sid, entries):
    records = [
        {
            "type": "session_meta",
            "payload": {"cwd": str(project), "id": sid, "git": {"branch": "main"}},
        },
        {"type": "turn_context", "payload": {"turn_id": "t1"}},
    ]
    for i, (role, text) in enumerate(entries):
        payload = {
            "type": "message",
            "role": role,
            "content": [
                {
                    "type": "input_text" if role == "user" else "output_text",
                    "text": text,
                }
            ],
        }
        if role == "patch":
            payload = {
                "type": "patch_apply_end",
                "success": True,
                "changes": {text: {}},
            }
        records.append(
            {
                "type": "event_msg" if role == "patch" else "response_item",
                "timestamp": f"2026-02-20T08:{i:02}:00Z",
                "payload": payload,
            }
        )
    file.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records)
    )


def demo(folder):
    project = folder / "field-notes"
    project.mkdir(parents=True)
    logs = folder / "sessions"
    logs.mkdir()
    (project / "src").mkdir()
    (project / "src/db.py").write_text(
        'import sqlite3\nconn = sqlite3.connect("local.db")\n'
    )

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(project), *args], text=True
        ).strip()

    git("init", "-q", "-b", "main")
    git("add", "src")
    git(
        "-c",
        "user.name=Demo",
        "-c",
        "user.email=dev@example.org",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Local database",
    )
    rollout(
        logs / "demo.jsonl",
        project,
        "demo-notes",
        [
            ("user", "支持离线使用，其他你自己决定。"),
            ("assistant", "为了离线使用，需要本地持久化。"),
            ("assistant", "我选择 SQLite 作为本地数据库。"),
            ("patch", "src/db.py"),
            ("assistant", "我选择 WAL 日志模式。"),
            ("user", "请添加全文检索。"),
            ("assistant", "我选择 FTS5。"),
            ("assistant", "建议使用云端备份。"),
        ],
    )
    return project, logs, git("rev-parse", "HEAD")


if __name__ == "__main__":
    print(demo(Path(sys.argv[1]).resolve()))
