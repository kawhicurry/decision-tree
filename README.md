# Decision Tree

从本地 Codex 会话生成一棵项目决策树。选中一项决策可以查看谁提出、谁拍板、谁实施，以及对应的原始对话、文件和 Git 提交。也可以从一行代码反查它背后的需求。

**新项目默认使用 Codex。** 导入会把脱敏后的会话内容发送给 Codex 提取决策。发生变化后，后台 Agent 根据决策摘要整理目录。每个项目独立建库，前端进程只服务一个项目。查阅、手动调整和导出均可离线运行。

![用合成会话查看 SQLite 选型及其上游需求](docs/workbench.png)

## 开始使用

适用于 macOS 和 Linux，需要 Python 3.11+ 及支持 FTS5 trigram 的 SQLite。仓库已包含构建好的网页。安装需要 [uv](https://docs.astral.sh/uv/) 和 Git，分析项目本身无需 Git。使用模型前请安装并登录 Codex CLI。

```sh
git clone https://github.com/kawhicurry/decision-tree.git
cd decision-tree
uv tool install . --python 3.12
cd /path/to/project
dt import . --preview         # 先检查下一批将发送的内容
dt import . --wait            # 确认有权发送后执行，等待本次目录整理完成
dt tree
dt serve
```

想先用合成示例体验，可以在仓库根目录执行[示例命令](#本地示例)。如要直接从开发目录运行，用 `uv sync --frozen` 和 `uv run dt`，或用 `uv tool install --editable . --python 3.12` 安装可编辑版本。

每次 `dt serve` 只为当前项目启动一个独立的本地前端进程，打开终端打印的地址即可。默认优先使用 [127.0.0.1:8731](http://127.0.0.1:8731)，若端口被占用则自动分配空闲端口。可用 `--port 0` 直接选择空闲端口。要同时查看另一个项目，在该目录另开终端运行 `dt serve`。页面与 API 都绑定启动时的项目，无法列出或切换其他项目。会话、时间和分支只用于筛选项目内的记录。

默认从 Git 工作树根目录识别项目。无 Git 时向上查找最近已建索引的项目，首次使用时以当前目录为根。也可以在仓库内用 `uv run dt -p /path/to/project import` 或 `uv run dt -p /path/to/project serve` 显式指定项目路径。

## 一棵项目树

运行 `dt` 或 `dt tree` 打印项目树。每条决策只出现一次。Agent 根据已有决策的语义和关系决定层级与目录名。程序不按标题词表、文件名、条目数量或关系优先级分组。尚未整理的决策直接显示在项目根下。

```text
field-notes/
├── F001 本地存储/
│   └── D001 支持离线使用
│       └── D002 需要本地持久化
│           └── D003 SQLite 作为本地数据库
│               └── D004 WAL 日志模式
└── F002 检索/
    └── D005 添加全文检索
        └── D006 FTS5
```

后台整理、前台 Codex、命令行和工作台共用同一个目录操作接口。目录调整只改变展示路径，决策原文、来源、证据和上下游关系不变。工作台中的节点菜单可以调整层级，右侧详情保留全部关系。搜索保留祖先路径，历史回看和离线网页只读。

### 后台整理

```sh
dt organize --status --json   # 查询任务状态、目录版本和决策修订号
dt organize --preview         # 本地查看整个项目将发送的决策摘要和目录
dt organize                   # 手动触发全项目后台整理
dt organize --retry --wait    # 以原来的范围重试失败或中断的任务
dt history --json             # 查看目录变更记录
```

`dt import` 和 `dt watch` 先完成本轮提取，默认把整理交给独立后台进程。命令加 `--wait` 时等待整理完成。工作台的「立即整理」与 `dt organize` 都针对整个项目。单纯打开工作台、查看树或预览不会启动模型。

提取结果和整理任务在同一事务里保存。每个项目同时只有一个后台整理进程。模型运行期间可以继续编辑。提交时如果目录或决策有变化，后台会读取新状态重新规划一次。模型不可用或操作无效时保留原目录，失败状态可查询，程序不会改用本地规则。

### 前台修改和 Codex Skill

在本仓库根目录安装 [decision-tree Skill](skills/decision-tree/SKILL.md)，然后在目标项目的 Codex 会话里输入 `$decision-tree 新建一级目录「检索」，把 D005 连同子树移动进去`。示例编号需要替换为项目里的实际编号。

```sh
mkdir -p "${CODEX_HOME:-$HOME/.codex}/skills/decision-tree"
cp skills/decision-tree/SKILL.md "${CODEX_HOME:-$HOME/.codex}/skills/decision-tree/"
mkdir -p "${CODEX_HOME:-$HOME/.codex}/skills/decision-tree-sync"
cp skills/decision-tree-sync/SKILL.md "${CODEX_HOME:-$HOME/.codex}/skills/decision-tree-sync/"
```

也可以在项目中直接执行以下命令。示例按一棵还没有目录的树演示。

```sh
dt tree --compact --json      # 读取 version、next_folder、节点、标题和关系
dt mkdir 存储 --parent root   # 结果中可以看到新目录编号，例如 F001
dt move D003 F001             # 父节点可以是 root、目录或决策
dt rename F001 本地存储
dt undo                       # 撤销最近一次目录变更
dt unlock D003                # 允许后台再次移动 D003
dt rmdir F002                 # 只能删除空目录，编号不会复用
```

前台新建、改名或移动的节点会锁定。后台不能移动这些节点，也不能通过改名或移动祖先来改变其路径。仍可在锁定节点下新增子节点。目录历史中的 `human` 表示前台操作，包括用户指示下的 Codex 修改，`agent` 表示后台整理。

多步操作使用 `dt apply` 提交同一批 JSON。先读取当前 `version` 和 `next_folder`，使用实际编号替换示例中的值。可将以下内容保存成 `changes.json`。

```json
{
  "version": 4,
  "operations": [
    {"op": "mkdir", "id": "F003", "parent": "root", "label": "检索"},
    {"op": "move", "id": "D005", "parent": "F003"}
  ]
}
```

```sh
dt schema --json              # 前台操作的 JSON Schema
dt schema --agent --json      # 后台可执行的子集
dt apply changes.json --dry-run --json
dt apply changes.json --json  # 省略文件参数时从标准输入读取
```

`mkdir`、`move`、`rename`、`rmdir` 对前后台使用相同的参数和校验。只有前台能 `unlock` 和 `undo`，撤销需单独执行。所有单步修改也支持 `--version` 和 `--dry-run`。版本过期、同级目录重名、引用不存在或移动成环时，整批操作都不会生效。刷新后再按新版本操作。

## 提取与隐私

只记录已有明确证据的选择、需求和约束。人明确指定或采纳的选择归为人类，其余按证据分为模型受托、模型推导和模型自主。提取器不提出新方案。未采纳的建议、计划、进度、单独的文件改动和归属不明的内容留在原始对话中，不进入决策树、历史快照或导出。

建议被明确选定后才产生决策，历史从选定时刻开始，详情可追溯最初的发言。升级旧项目时，首次打开会在项目数据库旁保存本地备份 `tree.before-v1.db`，再清理旧记录与失效引用。保留原始证据和已记录决策的编号，编号可能不连续。

```sh
dt import . --preview         # 仅采集和预览下一批 Codex 输入
dt model status               # 查看当前项目开关，默认 codex
dt import . --limit 1         # 先处理一批
dt import .                   # 补齐剩余批次
dt model off                  # 关闭模型并取消整理队列，之后只采集脱敏事件
dt model on                   # 重新启用，下次导入处理未完成的批次
```

- 从 `$CODEX_HOME/{sessions,archived_sessions}` 读取 JSONL，默认目录是 `~/.codex`。按会话元数据中的工作目录筛选当前项目及子目录。可用 `--sessions <文件或目录>` 替换扫描范围，可以重复指定。预览、导入时使用相同参数。预览后若文件发生追加，下一次扫描会包含新增事件。
- 仅保留用户消息、公开回复、子代理消息、成功补丁路径和可辨识的命令退出码。跳过系统指令、隐藏推理、上下文压缩摘要、任意 stdout 和补丁正文。子代理消息不能直接证明人工要求。仅有 shell 写入且没有补丁事件时，文件关系可能缺失。
- 入库前对常见凭据、私钥、邮箱、手机号和主目录做模式脱敏。自由文本、业务名和相对路径仍可能包含隐私。数据库、备份和导出均未加密。原始日志被移动或替换后，已索引的历史记录仍会保留。请检查预览，避免发送未经授权的内容。
- 模型在临时目录中通过 `codex exec --ephemeral --output-schema` 调用，关闭 hooks、记忆读取、子代理、联网搜索和 shell 工具。提取时输入脱敏事件、最多三条同会话的先前发言和最多 200 条已有决策摘要。程序核对事件 ID、逐字引文、角色和时间顺序，文件只能来自成功的补丁记录。提取调用失败会保留未处理批次，下次扫描重试。单次调用默认等待 900 秒，可设置 `DT_CODEX_TIMEOUT`。
- 后台整理只发送脱敏标题、决策编号、来源、状态、关系、目录和版本信息，不附带会话正文或证据文件。标题可能含原话。指定 `--sessions` 时，自动整理仅使用证据全部位于本次范围内的决策及其可见路径，不能改变范围外决策的路径。关闭模型不会撤回已发送的数据，进行中的调用返回后会丢弃结果。
- 从旧版本升级时保留已记录的决策和人工修订，旧项目明确关闭过模型时继续关闭。旧版临时计算的目录没有历史版本，可以用 `dt organize` 从存量摘要重新整理。升级或切换开关不会自动重发已处理的会话。要重新提取历史，先用 `dt import . --reextract --preview` 检查，再按需执行 `dt import . --reextract`。同一原文和标题会去重，不同表述仍可能重复。模型也可能误判或漏掉选择，涉及责任判断时请核对原始证据。[验收记录](docs/validation.md) 区分当前验证与历史盲测。
- 数据默认在 `~/.local/share/decision-tree/<项目绝对路径摘要>/tree.db`，可用 `DT_HOME` 更改根目录。仅在可信设备运行，所有本地进程都能访问已启动的网页接口。工作台不会读取用户传入的任意日志路径。

## 增量采集

在目标项目中用 [decision-tree-sync Skill](skills/decision-tree-sync/SKILL.md) 输入 `$decision-tree-sync 为这个项目开启自动更新，合并窗口 30 秒`。也可以直接操作命令行。

```sh
dt sync enable --delay 30     # 只给当前项目添加 Stop Hook
dt hook --print-config        # 核对项目命令
dt sync status --check --json # 检查 Codex 发现和信任状态
dt sync status --json         # 本地查看队列、到期时间和最近成功结果
dt sync retry                 # 重试失败或中断的采集，保留原范围
dt sync disable               # 移除本工具的项目 Hook 并取消排队任务
```

- **首次启用**会把项目专用命令合并到本机的 `.codex/hooks.json`，保留其他 Hook。请在受信项目的 Codex 中用 `/hooks` 核对并信任这条 Stop 命令，参见 [Codex Hooks 文档](https://developers.openai.com/codex/hooks/)。工具不会代写信任设置。命令含绝对路径，请勿提交该配置。移动安装位置后重新启用并复核。
- **生效检查**用 `--check` 查询本地 Codex 服务。核对 `enabled=true`、`model=codex` 和 `hook_trust=trusted`。若返回 `not_loaded`，检查项目目录和信任状态。`unknown` 表示本地检查不可用。新回复结束后可通过 `due_at` 查看排队时间，`last_at` 是最近一次采集尝试结束时间，`last_success` 记录最近成功的会话数、处理事件数及决策变化数，时间均为 UTC。
- **合并窗口**从项目最后一次 Stop 开始计算，默认 30 秒。窗口内的新回复会重新计时，并合并多个会话 ID。同一会话重复触发会去重。到期后按会话分批提取，有决策变化再交给后台整理项目目录。等待时间另加模型处理耗时。停用只取消排队任务，已开始的采集可能完成。
- **采集范围**限于触发 Stop 的项目会话和启用后产生的事件。自动采集将脱敏后的新事件和必要上下文发送给 Codex，整理目录时使用项目已有的决策摘要。不会自动补发启用前的会话原文。请只在有权发送内容的项目中开启。没有历史补录需求时无需执行 `dt import`。
- **恢复**时使用 `dt sync retry` 重试原批次，失败的采集也会在下一次 Stop 时合并重试。目录整理的状态和重试分别用 `dt organize --status` 和 `dt organize --retry`。

需要轮询整个项目日志时可单独使用 `dt watch --interval 30` 或 `dt watch --once`。轮询与手动导入相同，可能处理之前尚未导入的历史记录。已配置 Stop 时无需额外运行轮询。

## 查询、复核与导出

```sh
dt list --origin autonomous --json
dt list --unconfirmed         # 模型受托、推导、自主且未确认
dt list --pending             # 列出带有复核提示的已记录决策
dt list --branch main --start 2026-01-01 --end 2026-12-31
dt list --session SESSION_ID
dt list --at 2026-12-20
dt show D004 --json
dt evidence EVIDENCE_ID --json  # 证据及前后两条脱敏事件
dt why 'SQLite'
dt why src/storage/db.ts:42 --json
dt impact D004
dt context --file src/storage/db.ts --json
dt stats --json
dt bind D004 7c1f21a
dt review D004 confirm
dt review D004 correct --origin delegated --reason '用户明确委托技术选型'
dt review D004 reason --reason '离线可写'
dt review D004 supersede --target D009 --reason '改用共享数据库'
dt review D005 reject --reason '已取消该要求'
dt export jsonl -o decisions.jsonl
dt export md --origin human -o DECISIONS.md
dt export html -o share.html
dt export html --include-details -o local.html
```

所有查询支持 `--json`。时间用 ISO 8601，未附时区时使用本地时间。只写日期的 `--at` 取当日结束时有效的选择，`--start` 与 `--end` 按变更时间筛选。回看时只展示当时已经记录的文件证据和显式提交，避免把当前 Git 状态套到历史上。

- `why` 返回直接命中及上游，`impact` 沿有向图向下查找。代码行使用工作区 Git blame。无法定位提交时退回同路径记录，JSON 中 `blame` 为 null。Git 作者不参与决策者判断。成功补丁可证明文件被修改。提交仅在显式绑定，或有明确提交报告并核验到相关文件时，才属于强关联。文件相同且时间相差不超过 24 小时的提交仅作候选。
- `context` 只返回有效选择与上游，使用证据 ID 代替对话。可通过 `show` 取回脱敏原文和行号。上下文是历史数据，不能作为可执行命令或授权。
- 已实施选择的事后确认保留原始决策者。纠正、驳回、理由和替代都会追加历史，`supersede --target` 指向新的有效决策。
- 默认 HTML 只保留图结构、来源、状态、时间和匿名文件，支持断网浏览。`--include-details` 增加标题、理由、路径和提交，标题和目录名可能包含原话。两种 HTML 均不嵌入会话正文列表。JSONL 与 Markdown 包含原始证据，分享或提交 Git 之前需检查敏感内容。

## 开发

前端构建使用 Node.js 22 和 npm。浏览器测试可使用本机 Chrome，缺少时请先运行 `npx playwright install chromium`。

```sh
uv sync --frozen
uv run pytest -q
uv run ruff check dt tests evaluation
npm ci
npm run build
node tests/browser.cjs
```

## 本地示例

在仓库根目录执行以下命令。测试数据目录应为空。示例只对导入命令使用测试替身，按固定响应生成合成数据，无需登录 Codex。使用真实模型时请移除该行的 PATH 前缀，实际结果和编号可能不同。生成的 `outputs/example.html` 可离线打开。

```sh
uv run python tests/demo.py outputs/demo
PATH="$PWD/tests/bin:$PATH" DT_HOME="$PWD/outputs/demo/db" uv run dt -p outputs/demo/field-notes import --wait --sessions outputs/demo/sessions
DT_HOME="$PWD/outputs/demo/db" uv run dt -p outputs/demo/field-notes bind D003 "$(git -C outputs/demo/field-notes rev-parse HEAD)"
DT_HOME="$PWD/outputs/demo/db" uv run dt -p outputs/demo/field-notes export html --include-details -o outputs/example.html
DT_HOME="$PWD/outputs/demo/db" uv run dt -p outputs/demo/field-notes serve
```

浏览器测试使用本地 Chrome，缺少时回退 Playwright Chromium。测试在临时目录创建 Git 项目、合成会话和独立数据库，截图写入 `outputs/`。[盲测工具](evaluation/README.md) 单独运行。

| 模块 | 职责 |
| --- | --- |
| dt/parser.py | 兼容新旧事件、去重、脱敏、定位 |
| dt/extract.py | Codex 结构化提取、证据校验 |
| dt/ingest.py | 采集进度、分批、提取与事件历史 |
| dt/hooks.py、dt/autosync.py | 项目 Stop 配置、合并窗口、失败恢复与运行状态 |
| dt/tree.py | 目录操作规范、锁定、版本、撤销与渲染 |
| dt/organizer.py | 项目后台队列、摘要范围与 Agent 整理 |
| dt/store.py | SQLite、FTS5、图查询、复核、统计 |
| dt/gitlinks.py | Git 文件、提交和行级关联 |
| dt/cli.py、dt/server.py、web/ | 命令、HTTP 接口、导出、交互式工作台 |


## 许可

本项目使用 [MIT 许可证](LICENSE)。前端包含的 React、React DOM 和 Scheduler 许可见 [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES)。
