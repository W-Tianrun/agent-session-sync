// 会话归一化：把 DSH 的 surface / raw 快照转成 memsync v1 记录（见 docs/schema/v1.md）。
// 纯函数，不碰文件系统，便于用假数据单测。

import { createHash } from "node:crypto";
import os from "node:os";

export const TEXT_HEAD = 12 * 1024;
export const TEXT_TAIL = 4 * 1024;
export const RAW_EVENT_MAX = 256 * 1024;

export function machineId() {
  const raw = String(process.env.MEMSYNC_MACHINE || os.hostname() || "unknown").toLowerCase();
  const cleaned = raw.replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  return cleaned || "unknown";
}

export function sanitizeId(value) {
  return String(value == null ? "" : value).replace(/[^A-Za-z0-9._-]/g, "_");
}

export function toIso(value) {
  let ms;
  if (typeof value === "number" && Number.isFinite(value)) {
    ms = value > 1e12 ? value : value > 1e9 ? value * 1000 : Date.now();
  } else if (typeof value === "string") {
    const parsed = Date.parse(value);
    ms = Number.isFinite(parsed) ? parsed : Date.now();
  } else {
    ms = Date.now();
  }
  return new Date(ms).toISOString();
}

export function blocksToText(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  const parts = [];
  for (const block of content) {
    if (!block || typeof block !== "object") continue;
    if (block.type === "text") parts.push(block.text ?? "");
    else if (block.type === "image") parts.push("[image]");
    else if (block.type === "file") parts.push(`[file: ${block.attachment?.name ?? "unknown"}]`);
  }
  return parts.join("\n").trim();
}

export function toolCallsOf(content) {
  if (!Array.isArray(content)) return [];
  const calls = [];
  for (const block of content) {
    if (!block || block.type !== "tool-call") continue;
    calls.push({
      id: String(block.id ?? ""),
      name: String(block.name ?? "tool"),
      arguments: typeof block.arguments === "string" ? block.arguments : safeJson(block.arguments),
    });
  }
  return calls;
}

export function clipText(text, head = TEXT_HEAD, tail = TEXT_TAIL) {
  const value = typeof text === "string" ? text : "";
  if (value.length <= head + tail) return { text: value, truncated: false };
  const removed = value.length - head - tail;
  return {
    text: `${value.slice(0, head)}\n…[truncated ${removed} chars]…\n${value.slice(-tail)}`,
    truncated: true,
  };
}

export function safeJson(value) {
  try {
    return JSON.stringify(value);
  } catch {
    return JSON.stringify({ unserializable: true });
  }
}

export function sha256(text) {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

export function toJsonl(records) {
  return records.map((record) => JSON.stringify(record)).join("\n") + "\n";
}

function collectFiles(argsText, files) {
  if (typeof argsText !== "string" || files.size >= 50) return;
  try {
    const parsed = JSON.parse(argsText);
    if (!parsed || typeof parsed !== "object") return;
    for (const key of ["path", "file_path", "filePath", "notebook_path"]) {
      const value = parsed[key];
      if (typeof value === "string" && value) files.add(value);
    }
  } catch {
    // 参数不是完整 JSON（截断或语法错误），忽略
  }
}

export function normalizeVisibility(value) {
  return value === "plain" ? "plain" : "private";
}

export function buildSessionRecord({
  app,
  machine,
  header,
  title,
  mode,
  visibility,
  counts,
  files,
  appVersion,
}) {
  const record = {
    v: 1,
    type: "session",
    sid: `${app}/${machine}/${sanitizeId(header.id)}`,
    app,
    machine,
    native_id: String(header.id ?? ""),
    title: title ?? "",
    created_at: toIso(header.createdAt),
    updated_at: toIso(header.createdAt),
    cwd: header.cwd ?? null,
    parent_sid: header.parentSession ? `${app}/${machine}/${sanitizeId(header.parentSession)}` : null,
    mode,
    visibility: normalizeVisibility(visibility),
    counts,
    topics: [],
    files: files ?? [],
    redactions: [],
    sha256: "",
  };
  if (appVersion) record.app_version = appVersion;
  if (header.agentPreset) record.preset = header.agentPreset;
  if (header.origin) record.origin = header.origin;
  return record;
}

export function buildSurfaceRecords({ sid, snapshot }) {
  const records = [];
  let seq = 0;
  let turn = 1;
  let sawUser = false;
  let msgs = 0;
  let tools = 0;
  const seenCalls = new Map();
  const files = new Set();
  const nextSeq = () => (seq += 1);

  for (const event of snapshot?.events ?? []) {
    const data = event?.data ?? {};
    if (event.type === "user/message") {
      if (sawUser) turn += 1;
      sawUser = true;
      const clipped = clipText(blocksToText(data.content));
      records.push({
        v: 1,
        type: "msg",
        sid,
        turn,
        seq: nextSeq(),
        ts: toIso(event.time),
        role: "user",
        text: clipped.text,
      });
      if (clipped.truncated) records[records.length - 1].truncated = true;
      msgs += 1;
      continue;
    }

    if (event.type === "assistant/message") {
      const clipped = clipText(blocksToText(data.content));
      records.push({
        v: 1,
        type: "msg",
        sid,
        turn,
        seq: nextSeq(),
        ts: toIso(event.time),
        role: "assistant",
        text: clipped.text,
      });
      if (clipped.truncated) records[records.length - 1].truncated = true;
      msgs += 1;
      for (const call of toolCallsOf(data.content)) {
        const args = clipText(call.arguments);
        const record = {
          v: 1,
          type: "tool",
          sid,
          turn,
          seq: nextSeq(),
          ts: toIso(event.time),
          name: call.name,
          args: args.text,
        };
        if (args.truncated) record.truncated = true;
        records.push(record);
        if (call.id) seenCalls.set(call.id, record);
        collectFiles(call.arguments, files);
        tools += 1;
      }
      continue;
    }

    if (event.type === "tool/result") {
      const message = data.message ?? {};
      const result = clipText(blocksToText(message.content));
      const target = seenCalls.get(String(message.toolCallId ?? ""));
      if (target) {
        target.result = result.text;
        target.ok = !message.isError;
        if (result.truncated) target.truncated = true;
      } else {
        records.push({
          v: 1,
          type: "tool",
          sid,
          turn,
          seq: nextSeq(),
          ts: toIso(event.time),
          name: "unknown",
          result: result.text,
          ok: !message.isError,
        });
        tools += 1;
      }
      continue;
    }
    // system/message、developer/message 与其余事件不进 surface 正文
  }

  return { records, counts: { turns: sawUser ? turn : 0, msgs, tools }, files: [...files] };
}

export function buildRawRecords({ sid, snapshot }) {
  const records = [];
  let seq = 0;
  let msgs = 0;
  let tools = 0;
  let turns = 0;

  for (const event of snapshot?.events ?? []) {
    const serialized = safeJson(event.data ?? null);
    let payload = event.data ?? null;
    let truncated = false;
    if (serialized.length > RAW_EVENT_MAX) {
      payload = { truncated: true, bytes: serialized.length, preview: serialized.slice(0, 8 * 1024) };
      truncated = true;
    }
    const record = {
      v: 1,
      type: "event",
      sid,
      seq: (seq += 1),
      ts: toIso(event.time),
      event: String(event.type ?? "unknown"),
      data: payload,
    };
    if (truncated) record.truncated = true;
    records.push(record);
    if (event.type === "user/message") turns += 1;
    if (event.type === "user/message" || event.type === "assistant/message") msgs += 1;
    if (event.type === "tool/call" || event.type === "tool/result") tools += 1;
  }

  return { records, counts: { turns, msgs, tools }, files: [] };
}