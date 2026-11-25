import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { fixtureBytes } from "./fixtures/context_wasm/module.mjs";
import { validateContextConfig } from "../skills/js-analysis/scripts/collect_contexts.mjs";
import { validateCall } from "../skills/js-analysis/scripts/wasm_tools.mjs";
import { inspectBytes } from "../skills/js-analysis/scripts/wasm_artifacts.mjs";
const callSource = fs.readFileSync(
  new URL("../skills/js-analysis/assets/wasm_call.js", import.meta.url),
  "utf8"
);
const hookSource = fs.readFileSync(
  new URL("../skills/js-analysis/assets/install_hooks.js", import.meta.url),
  "utf8"
);
function realm() {
  const ctx = vm.createContext({ bytes: fixtureBytes() });
  vm.runInContext(
    "globalThis.app={instance:new WebAssembly.Instance(new WebAssembly.Module(bytes),{env:{bump:n=>n+7}})}",
    ctx
  );
  return {
    ctx,
    call: (c) =>
      vm.runInContext(
        callSource,
        ctx
      )(
        validateCall({
          instancePath: ["app", "instance"],
          export: "run",
          args: [9],
          memory: [{ export: "memory", offset: 0, length: 4 }],
          ...c,
        })
      ),
  };
}
test("WASM metadata extracts native imports/exports without executing imports", async () => {
  const info = await inspectBytes(fixtureBytes());
  assert.deepEqual(info.imports, [{ module: "env", name: "bump", kind: "function" }]);
  assert.ok(info.exports.some((e) => e.name === "memory" && e.kind === "memory"));
  assert.equal(info.sha256.length, 64);
  await assert.rejects(inspectBytes(Buffer.from("not wasm")), /magic|WASM/);
});
test("WASM call observes numeric result and exact little-endian memory changes", () => {
  const r = realm().call({});
  assert.equal(r.status, "returned");
  assert.equal(r.value, 16);
  assert.equal(r.before[0].hex, "00000000");
  assert.equal(r.after[0].hex, "09000000");
});
test("WASM snapshots refresh after grow and retain i64 without precision loss", () => {
  const r = realm();
  const grown = r.call({ export: "grow", args: [1] });
  assert.equal(grown.value, 1);
  assert.equal(grown.before[0].byteLength, 65536);
  assert.equal(grown.after[0].byteLength, 131072);
  const n = "9007199254740993";
  assert.deepEqual(
    JSON.parse(
      JSON.stringify(r.call({ export: "identity64", args: [{ type: "i64", value: n }] }).value)
    ),
    { type: "i64", value: n }
  );
});
test("WASM traps are evidence, and invalid windows fail before executing export", () => {
  const r = realm();
  assert.equal(r.call({ export: "trap" }).status, "threw");
  assert.throws(
    () => r.call({ memory: [{ export: "memory", offset: 65536, length: 1 }] }),
    /out of bounds/
  );
  assert.equal(vm.runInContext("new Uint8Array(app.instance.exports.memory.buffer)[0]", r.ctx), 0);
});
test("WASM paths reject getters and validation rejects oversized or ambiguous memory", () => {
  const r = realm();
  vm.runInContext(
    'Object.defineProperty(globalThis,"bad",{get(){throw Error("getter executed")}})',
    r.ctx
  );
  assert.throws(() => r.call({ instancePath: ["bad"] }), /accessor/);
  assert.throws(
    () =>
      validateCall({
        instancePath: ["x"],
        export: "f",
        memory: [{ export: "m", path: ["m"], offset: 0, length: 1 }],
      }),
    /Memory/
  );
  assert.throws(
    () =>
      validateCall({
        instancePath: ["x"],
        export: "f",
        memory: [{ export: "m", offset: 0, length: 5000 }],
      }),
    /Memory/
  );
});
test("cross-context config requires explicit shared-worker evidence and bounded scopes", () => {
  assert.equal(validateContextConfig({ wasm: true, pauseNewTargets: true }).wasm, true);
  assert.throws(() => validateContextConfig({ extraTargets: [{ targetId: "x" }] }), /evidence/);
  assert.throws(() => validateContextConfig({ maxTargets: 100 }), /limit/);
});
test("worker realm hooks preserve transferable buffers and restore inherited send", () => {
  const rows = [],
    listeners = new Map(),
    ctx = vm.createContext({
      emit: (s) => rows.push(JSON.parse(s)),
      setTimeout: () => 1,
      clearTimeout: () => {},
      listeners,
      structuredClone,
    });
  vm.runInContext(
    `globalThis.addEventListener=(n,f)=>listeners.set(n,f);globalThis.removeEventListener=(n,f)=>{if(listeners.get(n)===f)listeners.delete(n)};
 globalThis.postMessage=function(value,transfer){globalThis.received=structuredClone(value,{transfer});};globalThis.original=postMessage;`,
    ctx
  );
  const c = {
    ...validateContextConfig({ surfaces: ["worker"] }),
    allRealms: true,
    runId: "r",
    key: "k",
    binding: "emit",
    expiresAt: Date.now() + 10000,
  };
  vm.runInContext(hookSource, ctx)(c);
  vm.runInContext(
    "globalThis.buffer=new ArrayBuffer(4);new Uint8Array(buffer)[0]=42;postMessage(buffer,[buffer]);",
    ctx
  );
  assert.equal(vm.runInContext("buffer.byteLength", ctx), 0);
  assert.equal(vm.runInContext("new Uint8Array(received)[0]", ctx), 42);
  assert.ok(rows.some((e) => e.name === "WorkerGlobalScope.postMessage" && e.kind === "call"));
  vm.runInContext("k.restore()", ctx);
  assert.equal(vm.runInContext("postMessage===original", ctx), true);
  assert.equal(listeners.size, 0);
});
test("startup realm without timers installs and schedules expiry when binding flushes later", () => {
  const rows = [],
    ctx = vm.createContext({ emit: (s) => rows.push(JSON.parse(s)) });
  vm.runInContext(
    `globalThis.addEventListener=()=>{};globalThis.removeEventListener=()=>{};
 const proto={fetch(){return 7},postMessage(){}};Object.setPrototypeOf(globalThis,proto);`,
    ctx
  );
  const c = {
    ...validateContextConfig({ surfaces: ["fetch", "worker"] }),
    allRealms: true,
    runId: "r",
    key: "k",
    binding: "emit",
    expiresAt: Date.now() + 10000,
  };
  vm.runInContext(hookSource, ctx)(c);
  assert.equal(vm.runInContext("fetch()", ctx), 7);
  assert.ok(rows.some((e) => e.name === "fetch" && e.kind === "call"));
  vm.runInContext(
    "globalThis.timerCount=0;globalThis.setTimeout=()=>++timerCount;globalThis.clearTimeout=()=>{};k.flush()",
    ctx
  );
  assert.equal(vm.runInContext("timerCount", ctx), 1);
  vm.runInContext("k.restore()", ctx);
  assert.equal(
    vm.runInContext("Object.hasOwn(globalThis,'__browserWorkbenchHookOwner_v1')", ctx),
    false
  );
});
test("simultaneous same-byte modules use one artifact without racing exclusive writes", async () => {
  const { captureModule, wasmBudget } =
    await import("../skills/js-analysis/scripts/wasm_artifacts.mjs");
  const { mkdtemp, rm, readdir } = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const dir = await mkdtemp(tmpdir() + "/bw-wasm-");
  try {
    const budget = wasmBudget(),
      call = async () => ({ bytecode: fixtureBytes().toString("base64") });
    const rows = await Promise.all(
      [1, 2].map((n) => captureModule(call, { scriptId: String(n) }, dir, budget))
    );
    assert.equal(rows[0].sha256, rows[1].sha256);
    assert.equal((await readdir(dir + "/wasm")).length, 1);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
