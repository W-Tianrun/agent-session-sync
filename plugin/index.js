// DSH memsync 导出插件（M1）。
// 只做一件事：把会话导成 memsync v1 的规范化 JSONL，写进本机暂存目录。
// 不加密、不 commit、不 push —— 那些属于 memsync CLI 的职责。

import os from "node:os";
import path from "node:path";
import { mkdir, readFile, rename, writeFile } from "node:fs/promises";

import {
  buildRawRecords,
  buildSessionRecord,
  buildSurfaceRecords,
  machineId,
  sanitizeId,
  sha256,
  toIso,
  toJsonl,
} from "./lib/normalize.js";

const APP_ID = "dsh";

export const inject = ["tools", "sessionQuery", "skills"];

function stagingRoot() {
  return process.env.MEMSYNC_STAGING || path.join(os.homedir(), ".memsync", "staging");
}

async function readAppVersion() {
  const installDir = process.env.DSH_INSTALL_DIR;
  if (!installDir) return undefined;
  try {
    const manifest = JSON.parse(await readFile(path.join(installDir, "package.json"), "utf8"));
    return typeof manifest.version === "string" ? manifest.version : undefined;
  } catch {
    return undefined;
  }
}

async function writeAtomic(file, text) {
  const temp = `${file}.tmp`;
  await writeFile(temp, text, "utf8");
  await rename(temp, file);
}

async function exportOne(sessionQuery, sessionId, mode, appVersion, visibility) {
  const observation = await sessionQuery.readTitleSnapshot(sessionId);
  const header = observation.session;
  const title = observation.title?.title ?? "";
  const snapshot =
    mode === "raw" ? await sessionQuery.readSession(sessionId) : await sessionQuery.readSurface(sessionId);

  const machine = machineId();
  const sid = `${APP_ID}/${machine}/${sanitizeId(header.id)}`;
  const built = mode === "raw" ? buildRawRecords({ sid, snapshot }) : buildSurfaceRecords({ sid, snapshot });

  const session = buildSessionRecord({
    app: APP_ID,
    machine,
    header,
    title,
    mode,
    visibility,
    counts: built.counts,
    files: built.files ?? [],
    appVersion,
  });

  const lastEventTime = (snapshot.events ?? []).reduce(
    (max, event) => Math.max(max, Number(event?.time) || 0),
    0,
  );
  if (lastEventTime > 0) session.updated_at = toIso(lastEventTime);

  const draft = toJsonl([session, ...built.records]);
  const digest = sha256(draft);
  session.sha256 = digest;
  const jsonl = toJsonl([session, ...built.records]);

  const created = new Date(header.createdAt || Date.now());
  const year = String(created.getUTCFullYear());
  const month = String(created.getUTCMonth() + 1).padStart(2, "0");
  const base = sanitizeId(header.id);
  const stagingDir = path.join(stagingRoot(), APP_ID, machine, year, month);
  await mkdir(stagingDir, { recursive: true });

  const file = path.join(stagingDir, `${base}.${mode}.${session.visibility}.jsonl`);
  await writeAtomic(file, jsonl);

  const bytes = Buffer.byteLength(jsonl, "utf8");
  const targetName =
    session.visibility === "plain"
      ? `${base}.${mode}.plain.jsonl`
      : `${base}.${mode}.jsonl.age`;

  const indexLine = {
    sid,
    app: APP_ID,
    machine,
    title,
    created_at: session.created_at,
    updated_at: session.updated_at,
    mode,
    visibility: session.visibility,
    counts: built.counts,
    topics: [],
    path: `data/${machine}-${APP_ID}/sessions/${year}/${month}/${targetName}`,
    bytes,
    sha256: digest,
  };
  await writeAtomic(
    path.join(stagingDir, `${base}.${mode}.${session.visibility}.index.json`),
    JSON.stringify(indexLine) + "\n",
  );

  return { sid, mode, visibility: session.visibility, file, bytes, sha256: digest };
}

const SKILL_CONTENT = `# memory-sync

把本会话导出到记忆仓库，并检索别处同步来的会话。

## 什么时候用

- 用户说「同步这个会话 / 存档一下 / 存进记忆仓库」→ 调 memory_export（默认 surface），然后跑 memsync push
- 用户说「同步全部日志 / 完整日志 / 连 raw 一起传」→ memory_export 传 mode 为 raw
- 用户问「上次那个问题怎么解决的」→ 用 MCP 的 memory_search / memory_recall

## 步骤

1. 判断 visibility：碰过凭据、内网系统、客户资料 → private（默认，加密）；确认干净才 plain。
2. 调 memory_export：mode 默认 surface；只有用户明确要完整日志时才传 raw。
3. 跑 memsync.cmd push（脱敏 → 加密/明文 → 提交 → 推送）。
4. 回报：写出的文件、脱敏命中、是否推送成功。

## 铁律

- 永不把口令/token 写进对话，只写引用。
- raw 体积约为 surface 的 10 倍以上，只在用户明确要求时才传；默认只导一次，更新要加 --force。
- 上传永远由用户显式触发；MCP 只读。
- 只上传本应用（DSH）的会话；其它应用（WorkBuddy 等）的记录由它们自己上传，除非用户明确委托。
`;

export function apply(ctx) {
  ctx.effect(() =>
    ctx.tools.register({
      name: "memory_export",
      description:
        "Export DSH sessions as normalized JSONL (memsync schema v1) into the local staging folder. " +
        "It writes local files only: no encryption, no git commit, no push. " +
        "Use it when the user asks to sync or archive a session; report the returned paths and any errors. " +
        "Set visibility=private (the default) when the session touched credentials, internal systems or customer data; " +
        "choose plain only when you are sure it holds none of those.",
      parameters: {
        type: "object",
        properties: {
          session_id: {
            type: "string",
            description: "Session id to export. Defaults to the current session.",
          },
          mode: {
            type: "string",
            enum: ["surface", "raw"],
            description:
              "surface exports the visible conversation (default); raw exports the complete event log.",
          },
          all: {
            type: "boolean",
            description: "Export every session in the corpus instead of one. Defaults to false.",
          },
          visibility: {
            type: "string",
            enum: ["private", "plain"],
            description:
              "private stores an encrypted body (default); plain stores a redacted plaintext body. Prefer private.",
          },
        },
        additionalProperties: false,
      },
      output: {
        schema: {
          type: "object",
          properties: {
            staging: { type: "string" },
            written: { type: "array", items: { type: "object" } },
            errors: { type: "array", items: { type: "object" } },
          },
          additionalProperties: false,
        },
        render(_args, value) {
          const lines = [`staging: ${value.staging}`];
          for (const item of value.written ?? []) {
            lines.push(`  ok  ${item.sid} (${item.mode}/${item.visibility}, ${item.bytes} B)`);
          }
          for (const item of value.errors ?? []) {
            lines.push(`  err ${item.session_id}: ${item.message}`);
          }
          if (!(value.written ?? []).length && !(value.errors ?? []).length) lines.push("  没有可导出的会话");
          return [{ type: "text", text: lines.join("\n") }];
        },
      },
      async execute(args, exec) {
        const sessionQuery = ctx.sessionQuery;
        const mode = args.mode === "raw" ? "raw" : "surface";
        const visibility = args.visibility === "plain" ? "plain" : "private";
        const appVersion = await readAppVersion();
        const sessionIds = [];

        if (args.all) {
          for (const record of await sessionQuery.listSessions(exec.signal)) {
            sessionIds.push(record.header.id);
          }
        } else {
          const id = args.session_id || exec.agent?.id;
          if (!id) {
            return {
              staging: stagingRoot(),
              written: [],
              errors: [{ session_id: "", message: "没有可用的会话 id" }],
            };
          }
          sessionIds.push(id);
        }

        const written = [];
        const errors = [];
        for (const sessionId of sessionIds) {
          try {
            written.push(await exportOne(sessionQuery, sessionId, mode, appVersion, visibility));
          } catch (error) {
            errors.push({ session_id: String(sessionId), message: String(error?.message ?? error) });
          }
        }
        return { staging: stagingRoot(), written, errors };
      },
    }),
  );

  // 运行时技能：不依赖各机器的技能目录约定，装好插件就能被 Agent 看到
  ctx.effect(() =>
    ctx.skills.register({
      name: "memory-sync",
      source: "runtime",
      description:
        "Export this session to the memory repo (surface by default; raw only when the user explicitly asks for the full log), " +
        "then recall sessions synced from other machines and agents.",
      whenToUse: "用户要把当前会话同步/存档到记忆仓库，或要查其它机器、其它应用同步来的会话时。",
      content: SKILL_CONTENT,
    }),
  );
}
