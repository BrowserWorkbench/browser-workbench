/** Inspect an existing CDP target without launching or closing its browser. */
import fs from "node:fs/promises";
import path from "node:path";
import { createHash } from "node:crypto";
import { createCDP, parseOptions, save } from "./cdp_client.mjs";
const [action, ...args] = process.argv.slice(2);
const options = parseOptions(args);
const { get, connect, endpoint } = createCDP(
  options.endpoint,
  Number(options["timeout-ms"] ?? 10000)
);

async function main() {
  if (!["targets", "eval", "scripts", "source", "locations"].includes(action))
    throw Error("Action: targets | eval | scripts | source | locations");
  const version = await get("/json/version");
  const targets = await get("/json/list");
  const brief = (target) => ({
    id: target.id,
    type: target.type,
    title: target.title,
    url: target.url,
  });
  if (action === "targets")
    return { endpoint: endpoint.origin, browser: version.Browser, targets: targets.map(brief) };
  if (!options.target) throw Error("--target must be an exact ID from targets");
  const target = targets.find((t) => t.id === options.target);
  if (!target?.webSocketDebuggerUrl)
    throw Error("Target is missing or has no attach endpoint; list targets again");
  const scripts = new Map();
  const client = await connect(target.webSocketDebuggerUrl, (event) => {
    if (event.method === "Debugger.scriptParsed") {
      const p = event.params;
      scripts.set(p.scriptId, {
        scriptId: p.scriptId,
        url: p.url,
        hash: p.hash,
        executionContextId: p.executionContextId,
        language: p.scriptLanguage,
      });
    }
  });
  try {
    const identity = { endpoint: endpoint.origin, target: brief(target) };
    if (action === "eval") {
      if (!options.file) throw Error("--file must contain a bounded JS expression for this target");
      const expression = await fs.readFile(options.file, "utf8");
      const result = await client.call("Runtime.evaluate", {
        expression,
        returnByValue: true,
        awaitPromise: true,
      });
      if (result.exceptionDetails) throw Error(JSON.stringify(result.exceptionDetails));
      return { ...identity, result: result.result };
    }
    await client.call("Debugger.enable");
    if (action === "scripts") return { ...identity, scripts: [...scripts.values()] };
    if (!options["script-id"]) throw Error("source/locations requires --script-id");
    const metadata = scripts.get(options["script-id"]);
    if (!metadata)
      throw Error("Script ID is stale or belongs to another target; list scripts again");
    if (metadata.language === "WebAssembly")
      throw Error("WASM target: export original module bytes with a bytecode/network tool");
    if (action === "locations") {
      const line = Number(options.line ?? 0),
        endLine = Number(options["end-line"] ?? line + 200);
      if (
        !Number.isSafeInteger(line) ||
        !Number.isSafeInteger(endLine) ||
        line < 0 ||
        endLine <= line ||
        endLine > line + 500
      )
        throw Error("Require 0 <= line < end-line <= line+500");
      const result = await client.call("Debugger.getPossibleBreakpoints", {
        start: { scriptId: metadata.scriptId, lineNumber: line, columnNumber: 0 },
        end: { scriptId: metadata.scriptId, lineNumber: endLine, columnNumber: 0 },
      });
      return { ...identity, script: metadata, locations: result.locations };
    }
    if (!options.out) throw Error("source requires --out");
    const result = await client.call("Debugger.getScriptSource", {
      scriptId: options["script-id"],
    });
    if (typeof result.scriptSource !== "string" || result.bytecode !== undefined)
      throw Error("No JS source returned; use a WASM bytecode tool for binary modules");
    await save(options.out, result.scriptSource);
    return {
      ...identity,
      script: metadata,
      path: path.resolve(options.out),
      sha256: createHash("sha256").update(result.scriptSource).digest("hex"),
    };
  } finally {
    client.close();
  }
}

try {
  const result = await main();
  const text = JSON.stringify({ ok: true, ...result }, null, 2) + "\n";
  if (options.output) await save(options.output, text);
  process.stdout.write(text);
} catch (error) {
  process.stderr.write(JSON.stringify({ ok: false, error: error.message }) + "\n");
  process.exitCode = 1;
}
