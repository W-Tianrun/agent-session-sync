// 用假快照验证归一化逻辑，并把结果写成 JSONL 供 Python schema 校验器复查。
// 用法：node skill/plugin/tests/normalize.test.mjs

import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

import {
  buildRawRecords,
  buildSessionRecord,
  buildSurfaceRecords,
  clipText,
  machineId,
  sanitizeId,
  sha256,
  toIso,
  toJsonl,
} from "../lib/normalize.js";

const T0 = 1766000000000;

const surfaceSnapshot = {
  events: [
    {
      type: "user/message",
      seq: 1,
      time: T0,
      data: { content: [{ type: "text", text: "帮我看下代理证书问题" }] },
    },
    {
      type: "assistant/message",
      seq: 2,
      time: T0 + 1000,
      data: {
        content: [
          { type: "text", text: "我先测一条链路。" },
          { type: "tool-call", id: "call-1", name: "pwsh", arguments: '{"command":"ssh -T git@github.com"}' },
        ],
        source: { kind: "model", provider: "demo", model: "demo-model" },
      },
    },
    {
      type: "tool/result",
      seq: 3,
      time: T0 + 2000,
      data: {
        message: {
          role: "tool",
          toolCallId: "call-1",
          content: [{ type: "text", text: "Hi W-Tianrun! You've successfully authenticated" }],
        },
      },
    },
  ],
};

const sid = `dsh/${machineId()}/${sanitizeId("abc-123")}`;
const surface = buildSurfaceRecords({ sid, snapshot: surfaceSnapshot });

assert.equal(surface.counts.turns, 1, "turn 计数应为 1");
assert.equal(surface.counts.msgs, 2, "消息数应为 2");
assert.equal(surface.counts.tools, 1, "工具数应为 1");

const toolRecord = surface.records.find((record) => record.type === "tool");
assert.ok(toolRecord, "应产出一条 tool 记录");
assert.equal(toolRecord.name, "pwsh");
assert.equal(toolRecord.ok, true, "工具结果应标记为成功");
assert.match(toolRecord.result ?? "", /Hi W-Tianrun/);

const seqs = surface.records.map((record) => record.seq);
assert.deepEqual(seqs, [...seqs].sort((a, b) => a - b), "seq 必须递增");
assert.equal(new Set(seqs).size, seqs.length, "seq 不得重复");

const header = {
  id: "abc-123",
  createdAt: T0,
  cwd: "D:\\demo",
  agentPreset: "standard",
};
const sessionRecord = buildSessionRecord({
  app: "dsh",
  machine: machineId(),
  header,
  title: "代理证书排查",
  mode: "surface",
  counts: surface.counts,
  files: surface.files,
  appVersion: "0.3.0-rc.4",
});
assert.equal(sessionRecord.sid, sid);
assert.equal(sessionRecord.mode, "surface");

const draftSurface = toJsonl([sessionRecord, ...surface.records]);
sessionRecord.sha256 = sha256(draftSurface);
const surfaceJsonl = toJsonl([sessionRecord, ...surface.records]);

const raw = buildRawRecords({ sid, snapshot: surfaceSnapshot });
assert.equal(raw.records.length, 3, "raw 应逐事件输出");
assert.ok(raw.records.every((record) => record.type === "event"));
assert.equal(raw.counts.turns, 1);

const rawSession = buildSessionRecord({
  app: "dsh",
  machine: machineId(),
  header,
  title: "代理证书排查",
  mode: "raw",
  counts: raw.counts,
  files: [],
  appVersion: "0.3.0-rc.4",
});
const draftRaw = toJsonl([rawSession, ...raw.records]);
rawSession.sha256 = sha256(draftRaw);
const rawJsonl = toJsonl([rawSession, ...raw.records]);

const plainSession = buildSessionRecord({
  app: "dsh",
  machine: machineId(),
  header,
  title: "代理证书排查（可公开）",
  mode: "surface",
  visibility: "plain",
  counts: surface.counts,
  files: surface.files,
  appVersion: "0.3.0-rc.4",
});
assert.equal(plainSession.visibility, "plain", "plain 应原样保留");
assert.equal(sessionRecord.visibility, "private", "未指定时默认 private");
const draftPlain = toJsonl([plainSession, ...surface.records]);
plainSession.sha256 = sha256(draftPlain);
const plainJsonl = toJsonl([plainSession, ...surface.records]);

const clipped = clipText("x".repeat(20000));
assert.equal(clipped.truncated, true, "超长文本应被截断");
assert.match(clipped.text, /truncated \d+ chars/);
assert.ok(clipped.text.length < 20000, "截断后应比原文短");

assert.equal(toIso(T0), new Date(T0).toISOString());
assert.equal(toIso(Math.floor(T0 / 1000)), new Date(T0).toISOString(), "秒级时间戳应被识别");

const outDir = mkdtempSync(path.join(os.tmpdir(), "memsync-plugin-"));
mkdirSync(outDir, { recursive: true });
writeFileSync(path.join(outDir, "sample-surface.jsonl"), surfaceJsonl, "utf8");
writeFileSync(path.join(outDir, "sample-raw.jsonl"), rawJsonl, "utf8");
writeFileSync(path.join(outDir, "sample-plain.jsonl"), plainJsonl, "utf8");

console.log(`normalize.test OK（machine=${machineId()}）`);
console.log(`out=${outDir}`);
console.log(`surface: ${surfaceJsonl.split("\n").length - 1} 行, ${Buffer.byteLength(surfaceJsonl)} B`);
console.log(`raw: ${rawJsonl.split("\n").length - 1} 行, ${Buffer.byteLength(rawJsonl)} B`);
