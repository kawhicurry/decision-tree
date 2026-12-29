---
name: decision-tree-sync
description: 用 dt 为指定项目配置、检查或停用 Codex 会话到决策树的自动同步。适用于启用 Stop Hook、修改合并窗口、排查后续会话未更新、重试失败采集。仅调整已有决策层级时用 decision-tree。
---

在目标项目根目录运行 `dt`，或统一用 `dt -p /path/to/project`。先运行 `dt sync status --check --json`，核对 project、enabled、model、hook_trust、delay 和最近执行时间。查询状态时不要修改配置。使用稳定安装的 dt，避免用临时环境的路径注册长期 Hook。

## 配置

- 在用户明确要求为该项目开启后，运行 `dt sync enable --delay 30 --check --json`。按用户给定的秒数调整，默认 30 秒。每次回复结束都会重置倒计时。同一项目在窗口内的多个 Stop 合并为一次采集。启用后会把触发会话自启用以来的新脱敏事件发给 Codex，发生决策变化后会再发送项目摘要整理目录。
- 只管理该项目的 Stop 命令，保留其他钩子。不要额外启动 `dt watch`，不要用全量 `dt import` 代替自动采集。项目模型开关关闭时，先告知用户原因，未经授权不要打开。
- 用 `dt hook --print-config` 核对具体命令。若 Codex 返回 untrusted 或 modified，需通过原生 `/hooks` 审核当前项目对应的 Stop 命令。只信任用户授权的这一项，禁止跳过信任检查或直接写信任哈希。not_loaded 时先核对 Codex 的项目目录和项目受信状态。修改后用 `dt sync status --check --json` 复查。
- 停用用 `dt sync disable --json`，它会取消等待中的任务，已发出的请求可能完成。不要删索引、原始会话或其他 Hook。

## 验证和排障

- `enabled=true`、`model=codex` 和 `hook_trust=trusted` 表示已完成配置。要验证实际触发，观察该项目新回复结束后 `dt sync status --json` 的 due_at、status、last_at。pending 时等待到期，running 时等待提取完成。报告时区，区分最近一次尝试 last_at 和有记录的成功结果 last_success。受限环境可能无法启动本地检查服务而返回 unknown，此时如实说明信任状态未验证，结合最近成功结果判断是否执行过，不自行提升权限。
- 失败或进程中断时，在用户要求恢复后用 `dt sync retry --json` 按原范围重试一次，仍失败时报告原因。单独的目录整理用 `dt organize --status --json` 检查，失败后可用 `dt organize --retry --wait`。避免重复提交。
- 采集完成但没有新决策时，树版本可以保持不变。核对 `dt tree --compact --json` 或 `dt history --json`，不回显会话原文或凭据。不用重复导入旧会话来证明同步成功。
