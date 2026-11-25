/* Static candidate locations only. Never executes or rewrites the supplied script. */
const fs = require("node:fs");
const crypto = require("node:crypto");
const babel = require("@babel/core");
const { spawnSync } = require("node:child_process");
const t = babel.types;
function scan(source) {
  const ast = babel.parseSync(source, {
    configFile: false,
    babelrc: false,
    inputSourceMap: false,
    sourceType: "unambiguous",
    parserOpts: { plugins: ["jsx"] },
  });
  const candidates = [];
  let seen = 0;
  function add(p, kind) {
    seen++;
    if (candidates.length >= 2000) return;
    const branch = p.findParent(
      (q) => q.isIfStatement() || q.isConditionalExpression() || q.isSwitchStatement()
    );
    candidates.push({
      kind,
      confidence: "syntactic-candidate",
      line: p.node.loc.start.line,
      column: p.node.loc.start.column,
      snippet: source.slice(p.node.start, Math.min(p.node.end, p.node.start + 240)),
      enclosingBranch: branch
        ? {
            line: branch.node.loc.start.line,
            snippet: source.slice(branch.node.start, branch.node.start + 240),
          }
        : null,
    });
  }
  const property = (n) =>
    !n.computed && t.isIdentifier(n.property)
      ? n.property.name
      : t.isStringLiteral(n.property)
        ? n.property.value
        : null;
  babel.traverse(ast, {
    DebuggerStatement(p) {
      add(p, "debugger-statement");
    },
    "CallExpression|NewExpression"(p) {
      const c = p.node.callee;
      if (t.isIdentifier(c) && ["eval", "Function"].includes(c.name)) add(p, "dynamic-code");
      if (t.isMemberExpression(c)) {
        const name = property(c);
        if (name === "toString") add(p, "source-or-value-stringification");
        if (
          name === "now" &&
          t.isIdentifier(c.object) &&
          ["Date", "performance"].includes(c.object.name)
        )
          add(p, "clock-read");
        if (
          name === "constructor" &&
          p.node.arguments.some((a) => t.isStringLiteral(a) && /\bdebugger\b/.test(a.value))
        )
          add(p, "dynamic-debugger-string");
      }
    },
    MemberExpression(p) {
      if (
        ["outerWidth", "innerWidth", "outerHeight", "innerHeight", "webdriver"].includes(
          property(p.node)
        )
      )
        add(p, "environment-or-window-read");
    },
  });
  return {
    schema: 1,
    status: "candidates-only",
    sourceSHA256: crypto.createHash("sha256").update(source).digest("hex"),
    seen,
    dropped: seen - candidates.length,
    candidates,
    limits: [
      "No alias/dataflow resolution or cause proof.",
      "Benign code uses the same APIs; verify the actual consuming branch.",
      "Locations refer to this exact source hash; no bypass patch is generated.",
    ],
  };
}
module.exports = { scan };
if (require.main === module) {
  try {
    if (process.argv[2] === "--worker") {
      const source = fs.readFileSync(0, "utf8");
      if (Buffer.byteLength(source) > 8 * 1024 * 1024) throw Error("Maximum source is 8 MiB");
      process.stdout.write(JSON.stringify(scan(source)));
    } else {
      const args = process.argv.slice(2);
      if (args.length !== 4 || args[0] !== "--input" || args[2] !== "--output")
        throw Error("Use --input source.js --output NEW_FILE.json");
      if (fs.statSync(args[1]).size > 8 * 1024 * 1024) throw Error("Maximum source is 8 MiB");
      const result = spawnSync(process.execPath, [__filename, "--worker"], {
        input: fs.readFileSync(args[1]),
        timeout: 20000,
        maxBuffer: 8 * 1024 * 1024,
        encoding: "utf8",
      });
      if (result.error || result.status !== 0)
        throw Error(result.error?.message || result.stderr || "Scan failed");
      fs.writeFileSync(args[3], result.stdout + "\n", { flag: "wx", mode: 0o600 });
      console.log(JSON.stringify({ status: "candidates-only", output: args[3] }));
    }
  } catch (e) {
    console.error(e.message);
    process.exitCode = 2;
  }
}
