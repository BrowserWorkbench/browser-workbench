import { createHash } from "node:crypto";
import { Worker } from "node:worker_threads";
import path from "node:path";
import { save } from "./cdp_client.mjs";

export const MAX_WASM_BYTES = 8 * 1024 * 1024;
export const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");
export async function inspectBytes(bytes) {
  if (bytes.length < 8 || bytes.length > MAX_WASM_BYTES)
    throw Error("WASM size must be 8 bytes..8 MiB");
  // Compilation only, in a disposable thread. No instantiation, imports or start function execution.
  const worker = new Worker(
    `const {parentPort,workerData}=require('node:worker_threads');
    try {const m=new WebAssembly.Module(workerData);parentPort.postMessage({ok:true,imports:WebAssembly.Module.imports(m),exports:WebAssembly.Module.exports(m)});}
    catch(e){parentPort.postMessage({ok:false,error:e.message});}`,
    { eval: true, workerData: bytes, resourceLimits: { maxOldGenerationSizeMb: 64 } }
  );
  try {
    const result = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error("WASM metadata compilation timeout")), 5000);
      worker.once("message", (r) => {
        clearTimeout(timer);
        resolve(r);
      });
      worker.once("error", (e) => {
        clearTimeout(timer);
        reject(e);
      });
      worker.once("exit", (code) => {
        clearTimeout(timer);
        reject(Error("WASM inspector exited " + code));
      });
    });
    if (!result.ok) throw Error(result.error);
    return {
      sha256: sha256(bytes),
      byteLength: bytes.length,
      imports: result.imports,
      exports: result.exports,
      execution: "compiled for metadata only; no instance or start function",
    };
  } finally {
    await worker.terminate();
  }
}
export async function captureModule(call, script, out, budget) {
  if (budget.count >= budget.maxModules) throw Error("WASM module count limit");
  budget.count++;
  if (Number.isFinite(script.length) && script.length > budget.maxBytes)
    throw Error("WASM module byte limit");
  const source = await call("Debugger.getScriptSource", { scriptId: script.scriptId });
  if (typeof source.bytecode !== "string" || !source.bytecode.length)
    throw Error("Browser did not return WASM bytecode");
  if (source.bytecode.length > Math.ceil(budget.maxBytes / 3) * 4)
    throw Error("WASM module byte limit");
  const bytes = Buffer.from(source.bytecode, "base64");
  if (bytes.length > budget.maxBytes || budget.total + bytes.length > budget.maxTotalBytes)
    throw Error("WASM byte budget exceeded");
  budget.total += bytes.length;
  const hash = sha256(bytes),
    relative = "wasm/" + hash + ".wasm";
  if (!budget.saved.has(hash)) budget.saved.set(hash, save(path.join(out, relative), bytes));
  await budget.saved.get(hash);
  let metadata;
  try {
    metadata = await inspectBytes(bytes);
  } catch (e) {
    metadata = { sha256: hash, byteLength: bytes.length, metadataError: e.message };
  }
  return {
    ...metadata,
    file: relative,
    scriptId: script.scriptId,
    scriptURL: script.url,
    cdpHash: script.hash,
    contextId: script.executionContextId,
    provenance:
      "Debugger.getScriptSource bytecode; URL is script metadata, not proof of network origin",
  };
}
export function wasmBudget(maxModules = 16, maxBytes = MAX_WASM_BYTES) {
  return {
    count: 0,
    total: 0,
    saved: new Map(),
    maxModules,
    maxBytes,
    maxTotalBytes: 32 * 1024 * 1024,
  };
}
