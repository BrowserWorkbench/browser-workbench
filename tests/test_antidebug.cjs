const { test } = require("node:test");
const assert = require("node:assert/strict");
const { scan } = require("../skills/js-analysis/scripts/ast/scan_antidebug.cjs");
test("candidate locations use exact source and include consuming branch without claiming a cause", () => {
  const source =
    'if (performance.now() > 100) { debugger; }\nconst f = Function("debugger");\nwindow.outerWidth; f.toString();';
  const r = scan(source);
  assert.equal(r.status, "candidates-only");
  const stop = r.candidates.find((c) => c.kind === "debugger-statement");
  assert.equal(stop.line, 1);
  assert.equal(stop.enclosingBranch.line, 1);
  assert.equal(r.candidates.find((c) => c.kind === "dynamic-code").line, 2);
  assert.equal(r.sourceSHA256.length, 64);
});
test("debugger words in ordinary strings/comments are not executable debugger statements", () => {
  const r = scan('// debugger\nconst word="debugger";');
  assert.equal(r.candidates.length, 0);
});
test("bounded candidates explicitly report losses", () => {
  const r = scan("debugger;".repeat(2100));
  assert.equal(r.candidates.length, 2000);
  assert.equal(r.dropped, 100);
});
