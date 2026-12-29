# 更新日志

本文件记录两件事：**工具本身的版本变化**，以及**各 Agent 接入时做的适应性改动**（不同 Agent 的导出方式、触发时机、skill 元数据、路径差异等）。

## [0.7.0] - 2026-12-29

- `memsync push` 增加 `--force`；**raw 默认只导一次**：目标已存在且内容有变化时跳过并提示，避免每次同步都往 Git 历史里塞一个约 10 MB 的 blob
- 新增 `memsync sync`：一条命令做「导出本机应用（workbuddy）→ 推送」
- 实测：raw 保护生效（仓库没有新增 blob）；`sync --dry-run` 计划正确

## [0.6.0] - 2026-12-29

- 新增 **WorkBuddy 导出器**：`memsync import --app workbuddy [--list | --session <id> | --all] [--visibility private|plain]`
  - 元数据：`~/.workbuddy/workbuddy.db` 的 `sessions` 表
  - 正文：`~/.workbuddy/projects/<cwd>/<session-id>.jsonl`
  - 映射：`message`（`input_text`/`output_text`）→ msg，`function_call`/`function_call_result` → tool，`reasoning` 与 snapshot 跳过；标题优先取 `ai-title`
- 新增 `memsync/hostinfo.py`（机器 id，与 DSH 插件同一规则）
- 修复：`<system-reminder ...>` 带属性时也能剥离；同时去掉 WorkBuddy 的 `<user_query>` 包裹
- 实测：本机 WorkBuddy 3 个会话已导出并推送

## [0.5.1] - 2026-12-29

- 修复：`push` 的脱敏改为**逐字符串字段**进行。之前对 JSONL 整行跑正则，`key_value_secret` 会把 `}`、`]`、`\n` 转义等结构字符一起吃掉，raw 会话首次推送时改坏一行 JSON（被 schema 校验拦下）
- `memory_recall` 新增 `mode` 参数（`surface` 默认 / `raw`），同一 sid 两种粒度并存时按需选择
- raw 时间线收紧：单行压平换行、工具参数/结果限 160 字、整段限 4000 字、空消息不渲染（实测 46 行/上万字符 → 33 行/3.4 KB）
- `memsync push` 结束后自动 `digest.rebuild()`，索引与摘要同一次提交

## [0.5.0] - 2026-12-29

- 新增摘要层 `memsync rebuild`：从索引分片确定性生成
  - `data/digest/shards/<machine>-<app>/<yyyy-mm>.md`（每机器-应用独占）
  - `data/digest/INDEX.md`（合并视图，按月倒序）
- 摘要条目只含元数据：时间 / 应用 / 机器 / 标题 / 计数 / 模式 / 可见性 / 指针
- MCP 新增 `memory_digest(month?, query?, limit?)`：读摘要条目，比 `memory_recall` 便宜
- `memsync rebuild --commit --push`：生成后可直接提交推送

## [0.4.0] - 2026-12-29

- DSH 插件在 `apply` 里用 `ctx.skills.register()` 注册运行时技能 `memory-sync`（`source: runtime`），装好插件就能被 Agent 看到，不依赖各机器的技能目录约定
- `memory_recall` 支持 raw 会话：不再报错，改为返回「每步一行」的时间线（turn / step / 用户输入 / 工具调用 / 结果 / 重试 / token），指针为 `#seqN-M`，上限 60 行
- 新增 `_blocks_text`（内容块 → 文本）与 `MAX_TIMELINE_LINES`

## [0.3.0] - 2026-12-29

- 新增只读 MCP server（`memsync mcp` / `mcp_server.py`）：`memory_search`、`memory_recall`、`memory_status`
- 新增 `mcp-bundle/`（DSH 配置型 bundle）；`install.ps1 -InstallMcpBundle` 生成带真实路径的 `cordis.patch.yml`
- 修复：Windows 下用系统编码（GBK）解码子进程输出，导致解密正文损坏；所有子进程调用改为显式 UTF-8
- 修复：MCP stdio 读写显式 UTF-8，否则中文标题/路径乱码
- `memory_recall` 的 `turns` 改为紧凑结构（count/first/last），避免把几十个 turn 号塞进上下文

## [0.2.0] - 2026-12-29

**破坏性变更：内容目录改为 `<machine>-<app>/`。**

- 正文：`data/<machine>-<app>/sessions/<yyyy>/<mm>/<native>.<mode>.jsonl.age`（或 `.plain.jsonl`）
- 索引：`data/<machine>-<app>/index.jsonl`（不再有 `data/index/shards/`）
- 提交闸门相应调整：`data/` 下的明文只允许 `index.jsonl` 与 `*.plain.jsonl`
- 升级方法：重新 `install.ps1`，再 `memsync push` 一次（按新路径重写并重建索引）；旧目录可删。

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
| 2026-12-29 | DSH | `machine` 取 `os.hostname()` 归一化（形如 `demo-pc`） | 便于按机器分片与过滤 |
| 2026-12-29 | DSH | 内容目录改为 `<machine>-<app>/`（D24），索引与本机正文同目录 | 用户要求按机器-应用分文件夹；索引天然跟着作者走 |
| 2026-12-29 | DSH | 接入 MCP：`mcp-bundle/` 生成 `@deepseek-ai/dsh-mcp-client` 行（stdio），工具名 `mcp__memsync__*` | DSH 用配置型 bundle 接 MCP；其他 Agent 用各自的 MCP 配置指向同一个 `mcp_server.py` |
| 2026-12-29 | DSH | 技能改用运行时注册（`ctx.skills.register`，`source: runtime`） | 各机器技能目录约定不一致，注册进 registry 装好插件即可见 |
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