import fs from "node:fs/promises";
import path from "node:path";
import { createHash } from "node:crypto";
import { parseOptions, save } from "./cdp_client.mjs";
import { openTarget } from "./target_session.mjs";
const o = parseOptions(process.argv.slice(2));
let client;
try {
  if (
    Object.keys(o).some((k) => !["endpoint", "target", "ids", "out"].includes(k)) ||
    !o.endpoint ||
    !o.target ||
    !o.ids ||
    !o.out
  )
    throw Error("Require --endpoint --target --ids script-ids.json --out NEW_DIRECTORY");
  const ids = JSON.parse(await fs.readFile(o.ids, "utf8"));
  if (
    !Array.isArray(ids) ||
    !ids.length ||
    ids.length > 64 ||
    ids.some((id) => typeof id !== "string") ||
    new Set(ids).size !== ids.length
  )
    throw Error("Select 1..64 exact unique script IDs");
  const scripts = new Map();
  let session;
  client = await openTarget(o.endpoint, o.target, ({ method, params: p, sessionId }) => {
    if (session && sessionId !== session) return;
    if (method === "Debugger.scriptParsed") scripts.set(p.scriptId, p);
  });
  session = client.sessionId;
  await client.call("Debugger.enable", { maxScriptsCacheSize: 32 * 1024 * 1024 });
  for (const id of ids)
    if (!scripts.has(id) || scripts.get(id).scriptLanguage === "WebAssembly")
      throw Error("Missing/non-JS script ID: " + id);
  await fs.mkdir(o.out, { mode: 0o700 });
  const sources = [];
  let total = 0;
  for (const [i, id] of ids.entries()) {
    const meta = scripts.get(id),
      r = await client.call("Debugger.getScriptSource", { scriptId: id });
    if (typeof r.scriptSource !== "string" || r.bytecode) throw Error("JS source unavailable");
    const bytes = Buffer.from(r.scriptSource);
    if (bytes.length > 8 * 1024 * 1024 || (total += bytes.length) > 32 * 1024 * 1024)
      throw Error("Source byte budget exceeded");
    const file = String(i).padStart(3, "0") + ".js";
    await save(path.join(o.out, file), bytes);
    sources.push({
      file,
      url: meta.url,
      scriptId: id,
      contextId: meta.executionContextId,
      targetId: o.target,
      sha256: createHash("sha256").update(bytes).digest("hex"),
      cdpHash: meta.hash,
    });
  }
  await save(
    path.join(o.out, "sources.json"),
    JSON.stringify(
      {
        schema: 1,
        endpoint: o.endpoint,
        target: o.target,
        collectedAt: new Date().toISOString(),
        order: "analyst-provided script ID order; not inferred execution order",
        sources,
      },
      null,
      2
    ) + "\n"
  );
  console.log(JSON.stringify({ ok: true, sources: sources.length, output: path.resolve(o.out) }));
} catch (e) {
  console.error(e.message);
  process.exitCode = 2;
} finally {
  client?.close();
}
