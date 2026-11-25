import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseOptions, save } from "./cdp_client.mjs";
import { openTarget, evaluateIn } from "./target_session.mjs";
import {
  inspectBytes,
  captureModule,
  wasmBudget,
  sha256,
  MAX_WASM_BYTES,
} from "./wasm_artifacts.mjs";

const validPath = (p) =>
  Array.isArray(p) &&
  p.length > 0 &&
  p.length <= 16 &&
  p.every((s) => typeof s === "string" && s.length > 0 && s.length <= 256);
export function validateCall(input) {
  const c = { args: [], memory: [], allowShared: false, ...input };
  if (
    Object.keys(c).some(
      (k) => !["instancePath", "export", "args", "memory", "allowShared"].includes(k)
    )
  )
    throw Error("Unknown call config field");
  if (
    !validPath(c.instancePath) ||
    typeof c.export !== "string" ||
    !c.export ||
    c.export.length > 256
  )
    throw Error("instancePath and export required");
  if (
    !Array.isArray(c.args) ||
    c.args.length > 32 ||
    c.args.some(
      (a) =>
        !(typeof a === "number" && Number.isFinite(a)) &&
        !(
          a &&
          Object.keys(a).sort().join(",") === "type,value" &&
          ((a.type === "i64" && typeof a.value === "string" && /^-?\d{1,20}$/.test(a.value)) ||
            (a.type === "number" && ["NaN", "Infinity", "-Infinity", "-0"].includes(a.value)))
        )
    )
  )
    throw Error("args must be numeric WASM values; use {type:i64,value:decimal} for BigInt");
  if (typeof c.allowShared !== "boolean" || !Array.isArray(c.memory) || c.memory.length > 8)
    throw Error("Invalid memory config");
  let total = 0;
  for (const s of c.memory) {
    if (
      !s ||
      Object.keys(s).some((k) => !["path", "export", "offset", "length"].includes(k)) ||
      !!s.path === !!s.export ||
      (s.path && !validPath(s.path)) ||
      (s.export && typeof s.export !== "string") ||
      !Number.isSafeInteger(s.offset) ||
      s.offset < 0 ||
      !Number.isSafeInteger(s.length) ||
      s.length < 1 ||
      s.length > 4096 ||
      !Number.isSafeInteger(s.offset + s.length)
    )
      throw Error("Memory window requires export or path, nonnegative offset and length 1..4096");
    total += s.length;
  }
  if (total > 16384) throw Error("Memory snapshot total exceeds 16 KiB");
  return c;
}
async function disassemble(call, scriptId) {
  const result = await call("Debugger.disassembleWasmModule", { scriptId });
  const lines = [],
    bytecodeOffsets = [];
  let chunk = result.chunk,
    done = false,
    totalBytes = 0;
  while (chunk) {
    let truncated = false;
    for (let i = 0; i < chunk.lines.length; i++) {
      const bytes = Buffer.byteLength(chunk.lines[i]);
      if (lines.length >= 20000 || totalBytes + bytes > 2 * 1024 * 1024) {
        truncated = true;
        break;
      }
      lines.push(chunk.lines[i]);
      bytecodeOffsets.push(chunk.bytecodeOffsets[i]);
      totalBytes += bytes;
    }
    if (truncated) break;
    if (!chunk.lines.length || !result.streamId) {
      done = true;
      break;
    }
    chunk = (await call("Debugger.nextWasmDisassemblyChunk", { streamId: result.streamId })).chunk;
  }
  return {
    lines,
    bytecodeOffsets,
    complete: done,
    totalNumberOfLines: result.totalNumberOfLines,
    functionBodyOffsets: result.functionBodyOffsets,
  };
}
async function main(action, o) {
  if (action === "inspect") {
    if (!o.file || !o.output) throw Error("inspect requires --file --output");
    if ((await fs.stat(o.file)).size > MAX_WASM_BYTES) throw Error("WASM file exceeds 8 MiB");
    const result = await inspectBytes(await fs.readFile(o.file));
    await save(o.output, JSON.stringify(result, null, 2) + "\n");
    return { ok: true, ...result };
  }
  if (!["capture", "call"].includes(action) || !o.endpoint || !o.target || !o.out)
    throw Error("capture/call requires --endpoint --target --out");
  if (o.disassemble && !["true", "false"].includes(o.disassemble))
    throw Error("disassemble must be true or false");
  const config =
    action === "call" ? validateCall(JSON.parse(await fs.readFile(o.config, "utf8"))) : null;
  const scripts = new Map(),
    contexts = new Map();
  let paused = false,
    current;
  const report = {
    schema: 1,
    kind: "workbench-wasm-" + action,
    endpoint: o.endpoint,
    targetId: o.target,
    startedAt: new Date().toISOString(),
  };
  await fs.mkdir(path.dirname(path.resolve(o.out)), { recursive: true });
  await fs.mkdir(o.out, { mode: 0o700 });
  try {
    current = await openTarget(o.endpoint, o.target, (message) => {
      if (current && message.sessionId !== current.sessionId) return;
      const { method, params: p = {} } = message;
      if (method === "Debugger.scriptParsed" && p.scriptLanguage === "WebAssembly")
        scripts.set(p.scriptId, p);
      if (method === "Debugger.paused") paused = true;
      if (method === "Runtime.executionContextCreated") contexts.set(p.context.id, p.context);
      if (method === "Runtime.executionContextDestroyed") contexts.delete(p.executionContextId);
      if (method === "Runtime.executionContextsCleared") contexts.clear();
    });
    report.target = current.target;
    await current.call("Runtime.enable");
    await current.call("Debugger.enable", { maxScriptsCacheSize: 16 * 1024 * 1024 });
    if (action === "capture") {
      const selected = o["script-id"]
        ? [scripts.get(o["script-id"])].filter(Boolean)
        : [...scripts.values()];
      if (!selected.length)
        throw Error(
          "No matching compiled WASM script; list/capture in the correct target after compilation"
        );
      report.modules = [];
      const budget = wasmBudget();
      for (const script of selected) {
        try {
          const row = await captureModule(current.call, script, o.out, budget);
          report.modules.push(row);
          if (o.disassemble === "true")
            try {
              const result = await disassemble(current.call, script.scriptId);
              row.disassembly =
                "wasm/" +
                row.sha256 +
                "-" +
                script.scriptId.replaceAll(/[^a-zA-Z0-9_-]/g, "_") +
                ".disassembly.json";
              await save(path.join(o.out, row.disassembly), JSON.stringify(result, null, 2) + "\n");
              row.disassemblyComplete = result.complete;
            } catch (e) {
              row.disassemblyError = e.message;
            }
        } catch (e) {
          report.modules.push({ scriptId: script.scriptId, error: e.message });
        }
      }
      report.ok = report.modules.every(
        (m) =>
          !m.error &&
          !m.metadataError &&
          (!o.disassemble || o.disassemble === "false" || m.disassemblyComplete)
      );
    } else {
      if (paused) throw Error("Existing debugger pause; no WASM call or resume sent");
      const defaults = [...contexts.values()].filter((c) =>
        ["page", "iframe"].includes(current.target.type)
          ? c.auxData?.isDefault
          : c.auxData?.isDefault !== false
      );
      const candidates = o.context ? defaults.filter((c) => c.uniqueId === o.context) : defaults;
      if (candidates.length !== 1)
        throw Error(
          "Select one live default realm with --context UNIQUE_ID from collect_contexts capture; ambiguous contexts are not guessed"
        );
      const context = candidates[0];
      report.context = {
        id: context.id,
        uniqueId: context.uniqueId,
        origin: context.origin,
        frameId: context.auxData?.frameId,
      };
      const source = await fs.readFile(new URL("../assets/wasm_call.js", import.meta.url), "utf8");
      report.probeSHA256 = sha256(source);
      report.config = config;
      report.observation = await evaluateIn(
        current.call,
        `(${source})(${JSON.stringify(config)})`,
        context,
        2000
      );
      if (!contexts.has(context.id) || contexts.get(context.id).uniqueId !== context.uniqueId)
        throw Error("Context changed during call");
      report.ok =
        !!report.observation &&
        !report.observation.memoryError &&
        report.observation.status === "returned";
    }
  } catch (e) {
    report.ok = false;
    report.error = e.message;
  } finally {
    current?.close();
    report.finishedAt = new Date().toISOString();
    await save(path.join(o.out, "report.json"), JSON.stringify(report, null, 2) + "\n");
  }
  return report;
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url))
  try {
    const [action, ...args] = process.argv.slice(2),
      o = parseOptions(args);
    const allowed =
      action === "inspect"
        ? ["file", "output"]
        : action === "capture"
          ? ["endpoint", "target", "out", "script-id", "disassemble"]
          : ["endpoint", "target", "out", "config", "context"];
    if (Object.keys(o).some((k) => !allowed.includes(k))) throw Error("Unknown option");
    const result = await main(action, o);
    console.log(JSON.stringify(result, null, 2));
    process.exitCode = result.ok ? 0 : 2;
  } catch (e) {
    console.error(e.message);
    process.exitCode = 2;
  }
