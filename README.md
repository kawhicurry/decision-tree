# Decision Tree

[简体中文](README.zh-CN.md) · [MIT license](LICENSE)

Trace a code change back to the Codex conversation that explains it. Decision Tree builds one searchable tree per project and shows who made each decision, what led to it, and which files and commits it affected.

![An offline notes app where the user delegated the database choice to Codex, which selected SQLite](docs/workbench.png)

*Sample project shown with English labels. The app currently uses Chinese.*

## Quick start

On macOS or Linux, install [uv](https://docs.astral.sh/uv/), Git, and the [Codex CLI](https://developers.openai.com/codex/cli/). Sign in to Codex, then preview the next batch of messages from a project where you've used Codex.

```sh
uv tool install git+https://github.com/kawhicurry/decision-tree.git --python 3.12
cd /path/to/project
dt import . --preview
```

**Preview stays local.** Import sends redacted messages and decision summaries to Codex. Redaction can miss sensitive details. The local database is unencrypted.

```sh
dt import . --wait
dt serve
```

Open the local URL printed by `dt serve` and select a decision to read the original exchange. In another terminal, try `dt tree` to browse the project or `dt why SQLite` to trace a specific choice.

## Keep the tree up to date

Run `dt sync enable` in your project, then open `/hooks` in Codex to review and trust the project’s Stop hook. Sync waits 30 seconds after the last reply, then processes new messages and organizes the tree if decisions changed. Use `dt sync disable` to stop.

[Tree editing skill](skills/decision-tree/SKILL.md) · [Sync skill](skills/decision-tree-sync/SKILL.md) · [Full guide in Chinese](docs/guide.zh-CN.md)
