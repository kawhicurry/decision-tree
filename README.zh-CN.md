# Decision Tree

[English](README.md) · [MIT 许可](LICENSE)

从一行代码追溯到当初拍板的那段 Codex 对话。每个项目都有一棵可搜索的决策树，记录谁做了选择、依据是什么，以及关联的文件和 Git 提交。

![离线笔记应用示例，用户授权 Codex 选择数据库，Codex 选用了 SQLite](docs/workbench.png)

*截图使用合成示例，界面文字已译为英文。实际工作台使用中文。*

## 快速开始

支持 macOS 和 Linux。安装 [uv](https://docs.astral.sh/uv/)、Git 和 [Codex CLI](https://developers.openai.com/codex/cli/)，登录 Codex 后，在用过 Codex 的项目里预览下一批消息。

```sh
uv tool install git+https://github.com/kawhicurry/decision-tree.git --python 3.12
cd /path/to/project
dt import . --preview
```

**预览只在本地运行。** 正式导入会将脱敏后的消息和决策摘要发送给 Codex。脱敏可能遗漏敏感信息，本地数据库未加密。

```sh
dt import . --wait
dt serve
```

打开 `dt serve` 打印的本地地址，点击决策查看原始对话。也可以在另一个终端用 `dt tree` 查看整棵树，用 `dt why SQLite` 追溯当初为什么选择 SQLite。

## 自动更新

在项目里运行 `dt sync enable`，再到 Codex 的 `/hooks` 中核对并信任该项目的 Stop Hook。最后一次回复结束 30 秒后，系统会提取新消息中的决策。有变化时，后台会自动整理目录。运行 `dt sync disable` 即可停用。

[决策树编辑 Skill](skills/decision-tree/SKILL.md) · [自动同步 Skill](skills/decision-tree-sync/SKILL.md) · [完整使用指南](docs/guide.zh-CN.md)
