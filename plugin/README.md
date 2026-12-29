# Memory export（会话记忆导出）

把 DSH 会话导出成 memsync 的规范化 JSONL。**只写本地暂存目录**，不加密、不 commit、不 push —— 那些是 memsync CLI 的职责。

## 工具

`memory_export`，三个参数：

| 参数 | 说明 |
| --- | --- |
| `session_id` | 要导出的会话 id，省略时用当前会话 |
| `mode` | `surface`（默认，当前可见对话）/ `raw`（完整事件日志） |
| `all` | `true` 时导出全部会话 |

## 输出

```
%USERPROFILE%\.memsync\staging\dsh\<machine>\<yyyy>\<mm>\<native_id>.<mode>.jsonl
%USERPROFILE%\.memsync\staging\dsh\<machine>\<yyyy>\<mm>\<native_id>.<mode>.index.json
```

- `.jsonl` 是 schema v1 的明文（`docs/schema/v1.md`），首行是会话元数据，其后是 `msg`/`tool`（surface）或 `event`（raw）。
- `.index.json` 是一行明文索引元数据，`path` 已经指向加密后的仓库路径，供 memsync 直接追加。
- 暂存目录在仓库之外，永远不会被提交；`MEMSYNC_STAGING` 环境变量可改位置。

## 数据来源

只走 DSH 的受支持接口：`ctx.sessionQuery.readTitleSnapshot()` / `readSurface()` / `readSession()` / `listSessions()`。不解析磁盘上的 `session.v4.jsonl.zstd`。

## 限制

- 单条消息截断到头 12 KB + 尾 4 KB；raw 模式下单个事件超过 256 KB 时只保留前 8 KB 预览并标 `truncated`。
- `topics` 目前留空，等摘要层（M3）补。
- 不做去重：同一会话重复导出会覆盖同名暂存文件（sha256 相同即可跳过，由 CLI 判断）。
