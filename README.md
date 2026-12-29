# agent-session-sync

把不同机器、不同 Agent 桌面端应用的会话记录，汇聚到一个私有 Git 仓库，让任何一台设备、任何一个 Agent 都能检索并回到原文。

**状态**：M0（schema / 脱敏 / 提交闸门）+ M1（DSH 导出插件 / push / pull）已完成并实测；M2（MCP 检索）未开始。

## 它解决什么

- 会话散落在多台机器、多个应用里，问「上次那个问题怎么解决的」只能靠人肉翻。
- 直接把聊天记录丢进 Git，等于把内网信息、凭据、客户资料全公开。
- 想跨 Agent 复用，但每家应用的存储格式都不一样。

做法：**逻辑放在与 Agent 无关的 CLI 里，各 Agent 只放薄壳**；数据统一成 JSONL，Git 只当传输和版本，检索在本地做。

## 数据流

```
应用（DSH / Kimi / WorkBuddy …）
  └─ 导出器 → ~/.memsync/staging/<app>/<machine>/<yyyy>/<mm>/*.jsonl (+ .index.json)
                └─ memsync push
                      ├─ 脱敏（10 条规则，命中即改写并记录 redactions）
                      ├─ visibility=private → age 加密成 *.jsonl.age
                      ├─ visibility=plain   → 脱敏后写 *.plain.jsonl
                      ├─ 追加 data/<machine>-<app>/index.jsonl
                      └─ git add → commit → push
```

## 安装

```powershell
# 1. 工具（复制到 %USERPROFILE%\.memsync\tool，并生成 memsync.cmd）
pwsh -File install.ps1

# 2. 带上提交钩子（可选，建议）
pwsh -File install.ps1 -DataRepo D:\path\to\your-data-repo -InstallHook

# 3. age 与密钥：见 docs/age-install.md
# 4. 把本机公钥登记进数据仓库的 data/machines.json
```

Python 3.9+，无第三方依赖；JS 只用于 DSH 插件（`plugin/`）。

## 目录

```
memsync/          核心 CLI：redact / schema / push / pull / rebuild / hook
  rules/redact.json   脱敏规则（可改，无需动代码）
mcp_server.py     MCP server 入口（只读检索：search / recall / digest / status）
importers/        应用导出器（workbuddy：SQLite 元数据 + JSONL 事件）
plugin/           DSH Host 插件：memory_export（sessionQuery → JSONL）
hooks/pre-commit  提交闸门（拒绝明文正文 / 高危密钥 / 超大文件）
docs/             schema v1、age 安装
tests/            夹具与自检（python -m memsync.selftest）
```

## 检索

`memsync mcp` 启动一个只读 MCP server（stdio）：

- `memory_search` 只读索引（标题/主题/时间），**不解密**
- `memory_recall` 按需解密单个会话，只返回 turn ± window 的消息
- `memory_status` 同步状态

DSH 用 `mcp-bundle/` 接入（`install.ps1 -InstallMcpBundle` 生成真实路径的 patch）；其他 Agent 在各自的 MCP 配置里指向 `mcp_server.py`。

## 设计要点

- **写分区 = (app, machine)**：不同机器写不同文件，会话文件永不冲突；读靠索引，不遍历目录。
- **一个会话一个文件**，文件名带 `<mode>` 和可见性，指针用 `sid + turn/seq`（不用行号）。
- **共享文件一律分片 + 确定性重建**：索引按机器分片，push 时按 `(sid, mode, visibility)` 排序重写。
- **幂等**：内容 sha 未变就跳过；失败不落半成品。
- **分级可见性**：默认加密，只有确认干净才明文——判断错一次就是泄露。

## 安全

- 私钥 `~/.memsync/age/key.txt` 只在各机器本地，ACL 收紧，**必须离线备份**（丢了历史解不开）。
- 仓库私有；`plain` 文件虽然脱敏，仍会暴露内网结构，别把它当公开内容。
- `pre-commit` 是最后一道闸，但它只认「已知形状」——真正的防线是「永不把值写进对话」。

## 常见问题

- **推送被拒**：`push` 会自动 `pull --rebase` 重试；多次失败说明别处有冲突，手工解决。
- **`age` 找不到**：设 `MEMSYNC_AGE`，或装到 `~/.memsync/bin/age.exe`。
- **钩子不生效**：`git config core.hooksPath` 必须是 `.githooks`；在 Git Bash 里跑一次提交确认。
- **想换机器**：装工具 → 生成 age 密钥 → 公钥登记 → `memsync pull`。