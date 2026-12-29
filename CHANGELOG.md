# 更新日志

本文件记录两件事：**工具本身的版本变化**，以及**各 Agent 接入时做的适应性改动**（不同 Agent 的导出方式、触发时机、skill 元数据、路径差异等）。

## [0.1.0] - 2026-12-29

首个可用版本，从数据仓库 `dsh-session-sync-selfuse` 的 `skill/` 拆出，成为独立仓库。

- `memsync` CLI：`redact` / `schema check` / `hook pre-commit` / `push` / `pull`
- 脱敏规则 10 条（URL 内嵌密码、GitHub token、PEM 私钥、JWT、Basic/Bearer、age 私钥…），支持 `memsync:allow-secrets` 逃生标记
- 记录格式 v1（`docs/schema/v1.md`）：`session` / `msg` / `tool` / `event`，`mode=surface|raw`、`visibility=private|plain`
- DSH Host 插件 `plugin/`：注册 `memory_export` 工具，走 `sessionQuery.readSurface/readSession/readTitle`
- `push`：脱敏重算 sha → 按可见性分流 → 解密回验 → 确定性重建索引分片 → 提交 → 推送重试
- 提交闸门 `hooks/pre-commit`：`data/sessions` 下只允许 `*.plain.jsonl`（且首行 `visibility=plain`）或 `.jsonl.age`

## 各 Agent 的适应性改动

> 接入本 skill 时，请在这张表里补一行：哪个 Agent、改了什么、为什么。这样下一个人不用重复踩坑。

| 日期 | Agent | 改动 | 原因 |
| --- | --- | --- | --- |
| 2026-12-29 | DSH | 新增 Host 插件 `memory_export`（`plugin/`），导出走 `ctx.sessionQuery` | DSH 有官方会话 API，其它应用没有；不解析磁盘上的 `session.v4.jsonl.zstd` |
| 2026-12-29 | DSH | `push` 提交用 `--no-verify`，改为进程内校验（schema + 脱敏 + 解密回验） | git 钩子需经 `sh` 启动，受限沙箱里不可用 |
| 2026-12-29 | DSH | `machine` 取 `os.hostname()` 归一化（`w00812612-8frfw`） | 便于按机器分片与过滤 |
| — | Kimi | 待接入 | 需要确认会话是否落盘、格式、是否支持 MCP |
| — | WorkBuddy | 待接入 | 同上 |
| — | 其它 | 待接入 | 至少实现：读会话 → 写 `docs/schema/v1.md` 的 JSONL + `.index.json` |

### 接入模板

| 日期 | Agent | 改动 | 原因 |
| --- | --- | --- | --- |
| YYYY-MM-DD | 名称 | 具体改了什么（文件/字段/命令） | 为什么必须改 |

常见需要适配的点：

1. **导出器**：会话存在哪、怎么读、标题/时间/消息结构如何映射到 v1。
2. **触发**：能否执行命令、有无 MCP、是不是只能靠用户手动跑 `memsync push`。
3. **skill 元数据**：`SKILL.md` 的 frontmatter 字段各家不同（本项目用 `name` + `description`），按宿主补 `when_to_use` 等。
4. **路径差异**：`~` 的展开、Windows 反斜杠、大小写敏感。