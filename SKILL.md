---
name: agent-session-sync
description: Export, redact, encrypt and sync agent session transcripts to a private Git repository, so other machines and other agents can recall earlier work. Use when the user asks to sync or archive a session, or to recall what was decided on another machine.
---

# agent-session-sync

把会话记录变成**可跨机器、跨 Agent 检索的记忆**：导出为统一 JSONL → 脱敏 → 按 `visibility` 分流（加密或明文）→ 推到 Git 仓库 → 别处拉取检索。

## 什么时候用

- 用户说「同步这个会话」「上传会话」「把这次讨论存一下」
- 用户说「上次那个问题怎么解决的」「在另一台机器上我们怎么弄的」
- 需要把某个应用的会话交给别的 Agent 继续用
- 用户说「连完整日志一起传」「把 raw 也存了」→ 导出时用 `raw`（默认是 `surface`）

## 核心概念

| 概念 | 说明 |
| --- | --- |
| `sid` | `<app>/<machine>/<native_id>`，全局唯一，指针锚点 |
| `mode` | `surface`（当前可见对话，默认）/ `raw`（完整事件日志，按需） |
| `visibility` | `private`（默认，age 加密）/ `plain`（明文但已脱敏） |
| 索引分片 | `data/<machine>-<app>/index.jsonl`，一行一会话，不含正文 |

## 命令

工具装好后（`~/.memsync/bin/memsync.cmd`）：

```
memsync push [--dry-run] [--no-push] [--only <sid前缀>] [--visibility private|plain]
memsync pull
memsync rebuild [--commit] [--push]   # 重建摘要层
memsync import --app workbuddy [--list|--all|--session <id>] [--visibility private|plain]
memsync sync [--app workbuddy] [--dry-run] [--no-push]   # 不填 --app 时只推送
memsync redact --dry-run <file>...      # 看会命中哪些规则（不改文件）
memsync schema check <file>.jsonl       # 校验 v1 格式
memsync hook pre-commit                 # 钩子入口（手动调用）
```

- **推送前默认先 `--dry-run`**，确认要写的路径、字节数、脱敏命中。
- `push` 会自动 `git add data/`、提交、推送；被拒会 `pull --rebase` 重试 3 次。
- 提交时用 `--no-verify`：钩子要经 `sh`，在受限环境里跑不了；`push` 已在进程内做了等价校验（schema + 脱敏 + 解密回验）。

## 检索（MCP）

`memsync mcp` 以 stdio 跑一个**只读** MCP server，暴露三个工具：

- `memory_search(query, app?, machine?, since?, until?, limit?)` —— 只读索引，返回候选会话 + 指针
- `memory_recall(sid, turn?, window?, max_chars?)` —— 按需解密，返回 turn ± window 的消息
- `memory_status()` —— 会话数、最后提交、是否落后上游
- `memory_digest(month?, query?, limit?)` —— 读摘要条目（每会话一行，最便宜）

DSH：`install.ps1 -InstallMcpBundle` 生成带真实路径的 `mcp-bundle` patch，装进 profile 后工具名是 `mcp__memsync__memory_search` 这种。
其他 Agent：在各自的 MCP 配置里加一条 stdio server，命令为 `python <tool>/mcp_server.py`。

raw 会话的 `memory_recall` 返回「每步一行」的时间线（turn/step/用户输入/工具/结果/重试），不会把事件流原样吐出来；指针是 `#seqN-M`。

写操作（push）刻意**不**暴露给 MCP：上传永远是显式的人工动作。

## 铁律

1. **默认 `private`。** 只有确认这条会话没碰过凭据、内网系统、客户资料，才用 `plain`。
2. **永不把口令/token 写进对话**，只写引用（「用你密码管理器里的那条」）。脱敏是兜底，不是许可。
3. **不写回应用自己的存储**：导出只读。
4. **私钥只在各机器本地**（`~/.memsync/age/key.txt`），绝不入仓库；丢了就解不开历史。
5. **raw 默认只导一次**（约 10 MB）：要更新加 `--force`，别每次同步都覆盖。
6. **只上传自己应用的会话**：DSH 只传 DSH，WorkBuddy 只传 WorkBuddy；跨应用导出必须由用户明确委托（「你替我把 X 传了」）。

## 各 Agent 怎么接

| Agent | 导出 | 触发 | 检索 |
| --- | --- | --- | --- |
| DSH | 装 `plugin/`（Host 插件，工具 `memory_export`） | 用户说「同步」→ 调 `memory_export` → `memsync push` | 已可用（`mcp__memsync__*`） |
| WorkBuddy | 自带：`memsync import --app workbuddy`（读 `~/.workbuddy`） | 命令行 / 定时 | 已可用 |
| Kimi 桌面版 | 会话在服务端，本地无正文 → 暂不支持 | — | — |
| 其它 | 自己写导出器，产出 `docs/schema/v1.md` 的 JSONL 到 `~/.memsync/staging/<app>/<machine>/...` | 同上 | 已可用（MCP） |

### WorkBuddy：由它自己上传

在 WorkBuddy 的会话里执行（它带 Bash 工具；不能执行就由用户在终端手动跑）：

```
memsync.cmd import --app workbuddy --list                        # 看有哪些会话
memsync.cmd sync --app workbuddy --visibility private            # 导出全部 + 推送
memsync.cmd import --app workbuddy --session <id> --visibility private
memsync.cmd push --visibility private                             # 只推送已导出的
```

数据来自 `~/.workbuddy/workbuddy.db`（元数据）+ `~/.workbuddy/projects/<cwd>/<session-id>.jsonl`（事件），只读。

规矩：**WorkBuddy 的记录只由 WorkBuddy 上传**。DSH 不代跑 `--app workbuddy`，除非用户明确委托（「你替我把 X 传了」）。

导出器最小实现：列出会话 → 取标题/时间/消息 → 写 `*.jsonl` + 同名 `.index.json`（字段见 `docs/schema/v1.md`）。

## 细节文档

- `docs/schema/v1.md`：记录格式与不变量
- `docs/age-install.md`：age 安装、密钥、多收件人
- `CHANGELOG.md`：版本记录 + **各 Agent 的适应性改动**（接入时请补一行）
- `README.md`：架构与安装