# Decision Tree

从本地 Codex 会话生成一棵项目决策树。选中一项决策可以查看谁提出、谁拍板、谁实施，以及对应的原始对话、文件和 Git 提交。也可以从一行代码反查它背后的需求。

默认离线运行。每个项目独立建库，前端进程只服务一个项目。网页、命令行和导出共用相同的决策与证据。

![用合成会话查看 SQLite 选型及其上游需求](docs/workbench.png)

## 开始使用

适用于 macOS 和 Linux，需要 Python 3.11+ 及支持 FTS5 trigram 的 SQLite。仓库已包含构建好的网页。安装需要 [uv](https://docs.astral.sh/uv/) 和 Git，分析项目本身无需 Git。

```sh
git clone https://github.com/kawhicurry/decision-tree.git
cd decision-tree
uv tool install . --python 3.12
cd /path/to/project
dt import .
dt tree
dt serve
```

想先用合成示例体验，可以在仓库根目录执行[示例命令](#本地示例)。如要直接从开发目录运行，用 `uv sync --frozen` 和 `uv run dt`，或用 `uv tool install --editable . --python 3.12` 安装可编辑版本。

每次 `dt serve` 只为当前项目启动一个独立的本地前端进程，打开终端打印的地址即可。默认优先使用 [127.0.0.1:8731](http://127.0.0.1:8731)，若端口被占用则自动分配空闲端口。可用 `--port 0` 直接选择空闲端口。要同时查看另一个项目，在该目录另开终端运行 `dt serve`。页面与 API 都绑定启动时的项目，无法列出或切换其他项目。会话、时间和分支只用于筛选项目内的记录。

默认从 Git 工作树根目录识别项目。无 Git 时向上查找最近已建索引的项目，首次使用时以当前目录为根。也可以在仓库内用 `uv run dt -p /path/to/project import` 或 `uv run dt -p /path/to/project serve` 显式指定项目路径。

## 一棵项目树

运行 `dt` 或 `dt tree` 可直接打印目录树，`dt tree --json` 输出项目名、先序排列的节点（id、parent、kind）和完整决策。网页、命令行与离线 HTML 共享同一套层级规则。

```text
field-notes/
├── D001 支持离线使用
│   ├── D002 为了离线使用，需要本地持久化
│   ├── D003 我选择 SQLite 作为本地数据库
│   └── D004 我选择 WAL 日志模式
└── D005 请添加全文检索
    └── D006 我选择 FTS5
```

- 每条决策仅显示一次。按推导、实现、依赖的优先级选取一个上游作为父节点，自动避开循环。缺少有效上游时挂到项目根下。同级有五条以上且主题不同时，按标题和类别生成主题目录。
- 自动目录只用于导航。详情保留完整关系，包括其他上游、冲突和替代。
- 筛选时保留灰色祖先作为路径。展开或折叠分支可点击箭头，也可以聚焦树行后用方向键导航。

初次导入默认使用离线规则，不会启动模型。若要用 Codex 处理历史，请先看下一节，再开始首次导入。两种方式都可能误判或漏掉选择。需要判断责任时，请核对原始对话。[验收记录](docs/validation.md) 区分了当前功能验证与早期版本的盲测。

## 提取与隐私

只记录已有明确证据的选择、需求和约束。人明确指定或采纳的选择归为人类，其余按证据分为模型受托、模型推导和模型自主。提取器不提出新方案。未采纳的建议、计划、进度、单独的文件改动和归属不明的内容留在原始对话中，不进入决策树、历史快照或导出。

建议被明确选定后才产生决策，历史从选定时刻开始，详情可追溯最初的发言。升级旧项目时，首次打开会在项目数据库旁保存本地备份 `tree.before-v1.db`，再清理旧记录与失效引用。保留原始证据和已记录决策的编号，编号可能不连续。

```sh
dt import . --preview         # 仅采集和预览下一批 Codex 输入
dt model on                   # 仅对当前项目启用，设置会持久保存
dt import . --limit 1         # 先处理一批
dt import .                   # 补齐剩余批次
dt model off                  # 后续改用本地规则
```

- 从 `$CODEX_HOME/{sessions,archived_sessions}` 读取 JSONL，默认目录是 `~/.codex`。按会话元数据中的工作目录筛选当前项目及子目录。可用 `--sessions <文件或目录>` 替换扫描范围，可以重复指定。预览、导入时使用相同参数。预览后若文件发生追加，下一次扫描会包含新增事件。
- 仅保留用户消息、公开回复、子代理消息、成功补丁路径和可辨识的命令退出码。跳过系统指令、隐藏推理、上下文压缩摘要、任意 stdout 和补丁正文。子代理消息不能直接证明人工要求。仅有 shell 写入且没有补丁事件时，文件关系可能缺失。
- 入库前对常见凭据、私钥、邮箱、手机号和主目录做模式脱敏。自由文本、业务名和相对路径仍可能包含隐私。数据库、备份和导出均未加密。原始日志被移动或替换后，已索引的历史记录仍会保留。请检查预览，避免发送未经授权的内容。
- 模型模式需要本地已登录的 Codex CLI。每批通过临时目录下的 `codex exec --ephemeral --output-schema` 调用，关闭 hooks、记忆读取、子代理、联网搜索及 shell 工具。输入含脱敏事件、同轮必要上下文、同一会话中可能被本轮采纳的上一条模型发言和最多 200 条已有决策摘要。指定扫描范围时，模型上下文限于该范围。模型不可指定文件、时间、执行者。程序核对事件 ID、引文、角色和先后顺序，新决策的标题必须摘自证据。调用失败会保留未处理批次，下次扫描重试。模型单批等待上限默认为 900 秒，可用环境变量 `DT_CODEX_TIMEOUT` 修改。
- 引擎切换不自动重发已处理的会话。`dt import . --reextract --preview` 可检查重新提取范围，去掉 `--preview` 后补充提取。按原文证据与标题去重，保护人工修订。不同引擎生成的同义改写仍可能形成重复记录。需要独立比较时请设置新的 `DT_HOME`。
- 数据默认在 `~/.local/share/decision-tree/<项目绝对路径摘要>/tree.db`，可用 `DT_HOME` 更改根目录。仅在可信设备运行，所有本地进程都能访问已启动的网页接口。工作台不会读取用户传入的任意日志路径。

## 增量采集

```sh
dt watch --interval 30        # 前台轮询，Ctrl-C 退出
dt watch --once               # 扫描一轮
dt hook --print-config        # 生成当前项目专用配置
```

可选择将生成的 Stop 项合并到受信项目的 `.codex/hooks.json`，按 [Codex Hooks 文档](https://developers.openai.com/codex/hooks/) 在 Codex 中检查并信任。配置包含安装环境的绝对路径，移动后需重新生成。工具不会替你修改全局配置或信任设置。Hook 只接受项目内的 Stop 事件，启动后台导入后即退出。失败可用 `dt import .` 补齐并查看报错。每个项目的导入串行运行，按路径、大小和修改时间跳过未变化文件，追加写入的文件会重新解析并按证据 ID 去重。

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
- 默认 HTML 只保留图结构、来源、状态、时间和匿名文件，支持断网浏览。`--include-details` 增加标题、理由、路径和提交，规则标题可能是原话。两种 HTML 均不嵌入会话正文列表。JSONL 与 Markdown 包含原始证据，分享或提交 Git 之前需检查敏感内容。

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

在仓库根目录执行以下命令。测试数据目录应为空。示例使用合成会话和临时 Git 提交，生成的 `outputs/example.html` 可离线打开。

```sh
uv run python tests/demo.py outputs/demo
DT_HOME="$PWD/outputs/demo/db" uv run dt -p outputs/demo/field-notes import --sessions outputs/demo/sessions
DT_HOME="$PWD/outputs/demo/db" uv run dt -p outputs/demo/field-notes bind D003 "$(git -C outputs/demo/field-notes rev-parse HEAD)"
DT_HOME="$PWD/outputs/demo/db" uv run dt -p outputs/demo/field-notes export html --include-details -o outputs/example.html
DT_HOME="$PWD/outputs/demo/db" uv run dt -p outputs/demo/field-notes serve
```

浏览器测试使用本地 Chrome，缺少时回退 Playwright Chromium。测试在临时目录创建 Git 项目、合成会话和独立数据库，截图写入 `outputs/`。[盲测工具](evaluation/README.md) 单独运行。

| 模块 | 职责 |
| --- | --- |
| dt/parser.py | 兼容新旧事件、去重、脱敏、定位 |
| dt/extract.py | 离线规则、结构化模型、证据校验 |
| dt/ingest.py | 采集进度、分批、提取与事件历史 |
| dt/tree.py | 生成统一项目树、选择主上游与处理循环 |
| dt/store.py | SQLite、FTS5、图查询、复核、统计 |
| dt/gitlinks.py | Git 文件、提交和行级关联 |
| dt/cli.py、dt/server.py、web/ | 命令、HTTP 接口、导出、交互式工作台 |


## 许可

本项目使用 [MIT 许可证](LICENSE)。前端包含的 React、React DOM 和 Scheduler 许可见 [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES)。
