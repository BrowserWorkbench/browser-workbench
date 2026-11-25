const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");
const { spawnSync } = require("node:child_process");
const pipeline = path.join(__dirname, "../skills/js-analysis/scripts/ast/pipeline.cjs");
function run(source, extra = []) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "wb-ast-"));
  const input = path.join(root, "input.js"),
    out = path.join(root, "out");
  fs.writeFileSync(input, source);
  const p = spawnSync(process.execPath, [pipeline, "--input", input, "--out", out, ...extra], {
    encoding: "utf8",
    timeout: 30000,
  });
  return {
    root,
    out,
    p,
    cleanup() {
      fs.rmSync(root, { recursive: true });
    },
  };
}
function observe(source) {
  const context = vm.createContext({});
  vm.runInContext(source, context, { timeout: 500 });
  return JSON.stringify(context.result);
}
test("folds pure literals, preserves shorthand and hoisting/TDZ behavior", () => {
  const source = `const key='hello';
 function calc(){const a=6;const b=7;return a*b;}
 function tdz(){try {return x;} catch(e){return e.name;} const x=1;}
 if(false){var hoisted=1;}
 globalThis.result={calc:calc(),shorthand:{key},hoisted:('hoisted' in globalThis),tdz:tdz(),minusZero:Object.is(-0,-0),order:[]};
 if(true){result.order.push('first');}else{result.order.push('wrong');}
 result.order.push(false?'wrong':'last');`;
  const task = run(source);
  try {
    assert.equal(task.p.status, 0, task.p.stderr);
    const transformed = fs.readFileSync(path.join(task.out, "final.js"), "utf8");
    assert.equal(observe(transformed), observe(source));
    assert.match(transformed, /return 42/);
    const report = JSON.parse(fs.readFileSync(path.join(task.out, "report.json")));
    assert.equal(report.status, "ok");
    assert.ok(report.steps.some((s) => s.changes > 0));
    assert.match(report.semanticValidation, /unproven/);
  } finally {
    task.cleanup();
  }
});
test("direct eval prevents binding rewrites", () => {
  const source = `function f(){const hidden=17;return eval('hidden');}globalThis.result=f();`;
  const task = run(source);
  try {
    assert.equal(task.p.status, 0, task.p.stderr);
    assert.equal(
      observe(fs.readFileSync(path.join(task.out, "final.js"), "utf8")),
      observe(source)
    );
    const report = JSON.parse(fs.readFileSync(path.join(task.out, "report.json")));
    assert.ok(
      report.steps
        .filter((s) => s.pass !== "format")
        .every((s) => s.skipped.includes("direct-eval"))
    );
  } finally {
    task.cleanup();
  }
});
test("input code is never executed by transformation", () => {
  const source = `globalThis.result = (()=>{throw Error('must not execute');})();`;
  const task = run(source);
  try {
    assert.equal(task.p.status, 0, task.p.stderr);
  } finally {
    task.cleanup();
  }
});
test("timeout is a failing exit with original last-good artifact", () => {
  const task = run("globalThis.result=42;", ["--timeout-ms", "1"]);
  try {
    assert.equal(task.p.status, 1);
    const report = JSON.parse(fs.readFileSync(path.join(task.out, "report.json")));
    assert.equal(report.status, "timeout");
    assert.equal(report.lastGoodFile, "00_original.js");
  } finally {
    task.cleanup();
  }
});
