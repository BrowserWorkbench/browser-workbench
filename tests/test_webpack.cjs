const { test } = require("node:test"),
  assert = require("node:assert/strict"),
  fs = require("node:fs"),
  os = require("node:os"),
  path = require("node:path"),
  vm = require("node:vm");
const { scan, pack, verify } = require("../skills/js-analysis/scripts/ast/webpack.cjs");
function fixture(sources, fn) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "bw-webpack-"));
  try {
    const refs = sources.map((s, i) => {
      fs.writeFileSync(path.join(root, i + ".js"), s);
      return { file: i + ".js" };
    });
    fs.writeFileSync(path.join(root, "sources.json"), JSON.stringify(refs));
    const index = scan(path.join(root, "sources.json"), path.join(root, "scan"));
    return fn(root, index);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}
function build(root, spec) {
  fs.writeFileSync(
    path.join(root, "spec.json"),
    JSON.stringify({ schema: 1, entry: "1", initialChunks: ["main"], ...spec })
  );
  return pack(path.join(root, "scan"), path.join(root, "spec.json"), path.join(root, "package"));
}
test("dependency closure preserves ESM getters, cyclic cache and excludes unrelated factories", () =>
  fixture(
    [
      `self.webpackChunk.push([["main"],{
 1:(m,e,r)=>{r.r(e);r.d(e,{value:()=>r(2).value+1});},
 2:(m,e,r)=>{e.value=7;e.cycle=r(1);},
 99:()=>{throw Error('unrelated');}
}]);`,
    ],
    (root, index) => {
      assert.equal(index.modules.length, 3);
      const report = build(root, {});
      assert.equal(report.status, "assembled");
      assert.deepEqual(
        report.includedModules.map((m) => m.id),
        ["1", "2"]
      );
      const ctx = vm.createContext({});
      vm.runInContext(fs.readFileSync(path.join(root, "package/bundle.js"), "utf8"), ctx);
      assert.equal(vm.runInContext("__workbenchWebpack.entry.value", ctx), 8);
      assert.equal(
        vm.runInContext("__workbenchWebpack.require(2).cycle===__workbenchWebpack.entry", ctx),
        true
      );
    }
  ));
test("captured lazy chunk executes runtime initialization before selected factory", () =>
  fixture(
    [
      `self.webpackChunk.push([["main"],{1:(m,e,r)=>{e.value=()=>r.e("lazy").then(r.bind(r,2));}}]);`,
      `self.webpackChunk.push([["lazy"],{2:(m,e,r)=>{m.exports=globalThis.seed;},3:(m)=>{globalThis.seed=19;}},r=>r(3)]);`,
    ],
    async (root) => {
      const report = build(root, {});
      assert.equal(report.status, "assembled");
      const ctx = vm.createContext({});
      vm.runInContext(fs.readFileSync(path.join(root, "package/bundle.js"), "utf8"), ctx);
      assert.equal(await vm.runInContext("__workbenchWebpack.entry.value()", ctx), 19);
    }
  ));
test("missing modules, dynamic require and escaped lexical bindings remain blocked", () =>
  fixture(
    [`const secret=1;self.webpackChunk.push([["main"],{1:(m,e,r)=>{e.run=id=>r(id)+secret;}}]);`],
    (root) => {
      const r = build(root, {});
      assert.equal(r.status, "blocked");
      assert.ok(r.issues.some((i) => i.kind === "dynamic-require"));
      assert.ok(r.issues.some((i) => i.kind === "closure-binding-not-extracted"));
      assert.throws(
        () => vm.runInNewContext(fs.readFileSync(path.join(root, "package/bundle.js"), "utf8")),
        /blocked/
      );
    }
  ));
test("same module ID from differing builds requires explicit selection", () =>
  fixture(
    [`self.w.push([["main"],{1:m=>m.exports=1}]);`, `self.w.push([["other"],{1:m=>m.exports=2}]);`],
    (root) => {
      assert.equal(build(root, {}).status, "blocked");
    }
  ));
test("module factories never run during extraction and package hashes detect edits", () =>
  fixture([`globalThis.shouldNotRun();self.w.push([["main"],{1:m=>m.exports=1}]);`], (root) => {
    build(root, {});
    assert.equal(
      verify(path.join(root, "package"), "workbench-webpack-package").status,
      "assembled"
    );
    fs.appendFileSync(path.join(root, "package/bundle.js"), "bad");
    assert.throws(
      () => verify(path.join(root, "package"), "workbench-webpack-package"),
      /hash mismatch/
    );
  }));
test("Webpack classic bootstrap needs explicit initialization evidence", () =>
  fixture(
    [
      `(function(modules){function r(id){return modules[id](0,{},r);}r(0);})([function(m,e,r){m.exports=3;}]);`,
    ],
    (root, index) => {
      assert.equal(index.modules.length, 1);
      assert.ok(
        build(root, { entry: "0", initialChunks: ["bootstrap:0"] }).issues.some(
          (i) => i.kind === "bootstrap-initialization-not-specified"
        )
      );
    }
  ));
test("unsupported runtime helper and arrow lexical arguments do not become placeholder stubs", () =>
  fixture([`self.w.push([["main"],{1:(m,e,r)=>{r.a(m,()=>arguments[0]);}}]);`], (root) => {
    const r = build(root, {});
    assert.ok(r.issues.some((i) => i.kind === "unsupported-runtime-helper"));
    assert.ok(r.issues.some((i) => i.kind === "lexical-arguments"));
  }));
