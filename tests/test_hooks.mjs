import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { validateConfig } from "../skills/js-analysis/scripts/collect_hooks.mjs";
import { condition, createPointTracker } from "../skills/js-analysis/scripts/trace_points.mjs";
const source = fs.readFileSync(
  new URL("../skills/js-analysis/assets/install_hooks.js", import.meta.url),
  "utf8"
);
function realm(config = {}, setup = "") {
  const rows = [],
    timers = new Map();
  let next = 0;
  const ctx = vm.createContext({
    emit: (text) => rows.push(JSON.parse(text)),
    setTimeout: (fn) => {
      timers.set(++next, fn);
      return next;
    },
    clearTimeout: (id) => timers.delete(id),
  });
  vm.runInContext(
    `globalThis.top=globalThis;
    class Document { get cookie(){return this.saved || '';} set cookie(v){this.saved=v;} }
    globalThis.Document=Document;globalThis.document=new Document();
    globalThis.fetch=function(...args){globalThis.last={self:this,args};if(args[0]==='throw')throw failure;return response;};
    globalThis.failure=new Error('original'); globalThis.response=Promise.resolve(new Uint8Array([1,2,255]));
    globalThis.originalFetch=fetch;
    ${setup}`,
    ctx
  );
  const c = {
    ...validateConfig({ surfaces: ["fetch", "cookie"], ...config }),
    runId: "test-run",
    key: "testKey",
    binding: "emit",
    expiresAt: Date.now() + 100000,
  };
  const install = vm.runInContext(source, ctx)(c);
  return { ctx, rows, install, timers, eval: (code) => vm.runInContext(code, ctx) };
}
test("preserves receiver, arguments, original Promise and thrown object; restores descriptors", async () => {
  const r = realm({ settlePromises: true });
  assert.equal(r.eval('fetch.call(document, "a", 2)===response'), true);
  assert.equal(r.eval('last.self===document && last.args.join(",")==="a,2"'), true);
  assert.equal(r.eval('try {fetch("throw");false} catch(e){e===failure}'), true);
  r.eval('document.cookie="token=abc; Path=/"');
  assert.equal(r.eval("document.cookie"), "token=abc; Path=/");
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(r.rows.find((x) => x.kind === "resolve").value.hex, "0102ff");
  assert.ok(r.rows.some((x) => x.kind === "throw" && x.name === "fetch"));
  const result = r.eval("testKey.restore()");
  assert.equal(result.conflicts.length, 0);
  assert.equal(
    r.eval(
      'fetch===originalFetch && !("testKey" in globalThis) && !("__browserWorkbenchHookOwner_v1" in globalThis)'
    ),
    true
  );
  const count = r.rows.length;
  r.eval('fetch("after")');
  assert.equal(r.rows.length, count);
  assert.equal(r.timers.size, 0);
});
test("does not invoke getters/toJSON or retain mutable input objects; records byte bounds", () => {
  const r = realm({ maxBytes: 2 });
  r.eval(
    `globalThis.getters=0;globalThis.body={x:'before', get y(){getters++;return 1;},toJSON(){throw Error('must not call');}};fetch(body);body.x='after';fetch(new Uint8Array([1,2,3]));`
  );
  assert.equal(r.eval("getters"), 0);
  const calls = r.rows.filter((x) => x.kind === "call");
  assert.equal(calls[0].args[0].fields.find(([k]) => k === "x")[1], "before");
  assert.deepEqual(calls[1].args[0], {
    type: "bytes",
    byteLength: 3,
    hex: "0102",
    truncated: true,
  });
});
test("restoration preserves later replacements and unrelated descriptor modifications", () => {
  const r = realm();
  r.eval(
    `globalThis.later=function(){};fetch=later;Object.defineProperty(Document.prototype,'cookie',{get(){return 'later getter';}});`
  );
  const result = r.eval("testKey.restore()");
  assert.deepEqual(Array.from(result.conflicts), ["fetch"]);
  assert.equal(r.eval('fetch===later && document.cookie==="later getter"'), true);
  r.eval('document.cookie="still works"');
  assert.equal(r.eval("document.saved"), "still works");
});
test("bounds records, surfaces install failures, rejects overlapping collectors, expiry restores", () => {
  const r = realm({ maxEvents: 2, surfaces: ["fetch", "crypto"] });
  r.eval("fetch(1);fetch(2);fetch(3)");
  assert.equal(r.rows.filter((x) => ["call", "return"].includes(x.kind)).length, 2);
  assert.equal(r.rows.filter((x) => x.kind === "overflow").length, 1);
  assert.equal(r.eval("testKey.snapshot().dropped"), 4);
  assert.ok(r.install.skipped.length > 0);
  assert.throws(
    () => vm.runInContext(source, r.ctx)({ expiresAt: Date.now() + 10000 }),
    /Another Workbench/
  );
  [...r.timers.values()][0]();
  assert.equal(r.eval("fetch===originalFetch"), true);
});
test("Promise completion observation is opt-in", async () => {
  const r = realm();
  r.eval("fetch(1)");
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(
    r.rows.some((x) => x.kind === "resolve"),
    false
  );
  assert.throws(() => validateConfig({ surfaces: ["everything"] }), /Invalid surfaces/);
  assert.throws(() => validateConfig({ maxEvents: 0 }), /Invalid maxEvents/);
});
test("pre-navigation evidence buffers until a new context binding is attached", () => {
  const r = realm({}, "globalThis.savedEmit=emit;delete globalThis.emit;");
  r.eval('fetch("first-inline-script");document.cookie="early=1"');
  assert.equal(r.rows.length, 0);
  assert.ok(r.eval("testKey.snapshot().pending") > 0);
  r.eval("globalThis.emit=savedEmit;testKey.flush()");
  assert.ok(r.rows.some((x) => x.kind === "call" && x.args[0] === "first-inline-script"));
  assert.equal(r.rows[0].initialTransport, "buffer");
  assert.equal(r.eval("testKey.snapshot().pending"), 0);
  assert.equal(r.eval("testKey.restore().pendingLost"), 0);
});
test("optional error listeners observe without cancellation and are removed", () => {
  const r = realm(
    { surfaces: ["errors"] },
    `globalThis.listeners=new Map();
    globalThis.addEventListener=(name,fn)=>listeners.set(name,fn);
    globalThis.removeEventListener=(name,fn)=>{if(listeners.get(name)===fn)listeners.delete(name);};`
  );
  r.eval(
    `listeners.get('error')({error:new Error('fixture'),message:'fixture',filename:'app.js',lineno:7,preventDefault(){throw Error('must not cancel');}});`
  );
  const error = r.rows.find((e) => e.kind === "page-error");
  assert.equal(error.filename, "app.js");
  assert.equal(error.line, 7);
  assert.equal(r.eval("testKey.restore().conflicts.length"), 0);
  assert.equal(r.eval("listeners.size"), 0);
});
test("selected functions preserve this, metadata, constructor behavior and restoration", () => {
  const r = realm(
    { surfaces: [], functions: [{ id: "sign", path: ["SDK", "sign"] }] },
    `globalThis.SDK={prefix:'x', sign:function sign(value){return this.prefix+value;}};globalThis.originalSign=SDK.sign;`
  );
  assert.equal(r.eval('SDK.sign("a")'), "xa");
  assert.equal(r.eval("SDK.sign.name"), "sign");
  assert.equal(r.eval("SDK.sign.length"), 1);
  assert.equal(r.eval('Object.getPrototypeOf(new SDK.sign("a"))===originalSign.prototype'), true);
  assert.equal(r.rows.filter((e) => e.kind === "call" && e.name === "function:sign").length, 1);
  r.eval("testKey.restore()");
  assert.equal(r.eval("SDK.sign===originalSign"), true);
});
test("function path resolution does not execute accessors", () => {
  const r = realm(
    { surfaces: [], functions: [{ id: "sign", path: ["SDK", "sign"] }] },
    `Object.defineProperty(globalThis,'SDK',{get(){throw Error('do not invoke');}});`
  );
  assert.ok(r.install.skipped.some((x) => x.name === "function:sign"));
});
test("logpoints see lexical arguments/this, return false and record invalid captures explicitly", () => {
  const r = realm({ surfaces: [] });
  const expression = condition("testKey", {
    id: "vm",
    phase: "before",
    capture: "JSON.stringify({pc,opcode,thisValue:this.x,arg:arguments[0]})",
  });
  assert.equal(
    r.eval(`(function(arg){let pc=4,opcode=8;return ${expression}}).call({x:9},3)`),
    false
  );
  assert.deepEqual(r.rows.find((e) => e.kind === "point").value, {
    pc: 4,
    opcode: 8,
    thisValue: 9,
    arg: 3,
  });
  assert.equal(r.eval(`testKey.point('bad','state',()=>'{')`), false);
  assert.ok(r.rows.some((e) => e.kind === "point-error"));
});
test("trace limits avoid running additional capture producers", () => {
  const r = realm({ surfaces: [], maxEvents: 1 });
  r.eval(
    `testKey.point('a','state',()=>'{}');globalThis.called=0;testKey.point('b','state',()=>{called++;return '{}';})`
  );
  assert.equal(r.eval("called"), 0);
  assert.ok(r.rows.some((e) => e.kind === "overflow"));
});
test("point validation rejects duplicate locations and reports shifted resolutions", async () => {
  const point = {
    id: "p",
    scriptHash: "a".repeat(64),
    line: 3,
    column: 2,
    phase: "state",
    capture: '"{}"',
  };
  assert.throws(() => validateConfig({ points: [point, { ...point, id: "q" }] }), /Duplicate/);
  const t = createPointTracker([point], () => {}),
    lease = { breakpoints: [] };
  const calls = [];
  await t.install(
    {
      call: async (method, params) => {
        calls.push(method);
        return method === "Debugger.enable"
          ? {}
          : { breakpointId: "own", locations: [{ scriptId: "1", lineNumber: 4, columnNumber: 0 }] };
      },
    },
    "key",
    lease,
    async () => {}
  );
  assert.deepEqual(lease.breakpoints, ["own"]);
  assert.deepEqual(t.summary().shifted, ["p"]);
  assert.ok(!calls.includes("Debugger.resume") && !calls.includes("Debugger.setBreakpointsActive"));
});
