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

export const inject = ["tools", "sessionQuery"];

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
}
