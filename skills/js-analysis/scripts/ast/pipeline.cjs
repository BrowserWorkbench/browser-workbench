/* Original conservative transforms. Never evaluates input code or decoder calls. */
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const { spawnSync } = require("node:child_process");
const babel = require("@babel/core");
const t = babel.types;
// Captured scripts are untrusted: never follow their sourceMappingURL comments.
const parse = (source) =>
  babel.parseSync(source, {
    configFile: false,
    babelrc: false,
    inputSourceMap: false,
    sourceType: "unambiguous",
    parserOpts: { plugins: ["jsx"] },
  });
const generate = (ast) =>
  babel.transformFromAstSync(ast, null, {
    configFile: false,
    babelrc: false,
    inputSourceMap: false,
    ast: false,
    code: true,
    comments: true,
  }).code + "\n";
const hash = (source) => crypto.createHash("sha256").update(source).digest("hex");

function literal(node) {
  if (t.isStringLiteral(node) || t.isBooleanLiteral(node) || t.isNumericLiteral(node))
    return { ok: true, value: node.value };
  if (t.isNullLiteral(node)) return { ok: true, value: null };
  return { ok: false };
}
function valueNode(value) {
  if (typeof value === "number" && (!Number.isFinite(value) || Object.is(value, -0))) return null;
  if (typeof value === "string" && value.length > 16384) return null;
  return t.valueToNode(value);
}
function fold(node) {
  const a = literal(node.left ?? node.argument),
    b = literal(node.right);
  if (t.isUnaryExpression(node) && a.ok) {
    switch (node.operator) {
      case "!":
        return valueNode(!a.value);
      case "+":
        return valueNode(+a.value);
      case "-":
        return valueNode(-a.value);
      case "~":
        return valueNode(~a.value);
      default:
        return null;
    }
  }
  if (!a.ok || !b.ok) return null;
  let value;
  switch (node.operator) {
    case "+":
      value = a.value + b.value;
      break;
    case "-":
      value = a.value - b.value;
      break;
    case "*":
      value = a.value * b.value;
      break;
    case "/":
      value = a.value / b.value;
      break;
    case "%":
      value = a.value % b.value;
      break;
    case "^":
      value = a.value ^ b.value;
      break;
    case "|":
      value = a.value | b.value;
      break;
    case "&":
      value = a.value & b.value;
      break;
    case "<<":
      value = a.value << b.value;
      break;
    case ">>":
      value = a.value >> b.value;
      break;
    case ">>>":
      value = a.value >>> b.value;
      break;
    case "===":
      value = a.value === b.value;
      break;
    case "!==":
      value = a.value !== b.value;
      break;
    case "<":
      value = a.value < b.value;
      break;
    case ">":
      value = a.value > b.value;
      break;
    case "<=":
      value = a.value <= b.value;
      break;
    case ">=":
      value = a.value >= b.value;
      break;
    default:
      return null;
  }
  return valueNode(value);
}
function hazards(ast) {
  const found = [];
  babel.traverse(ast, {
    WithStatement() {
      found.push("with");
    },
    CallExpression(p) {
      if (t.isIdentifier(p.node.callee, { name: "eval" })) found.push("direct-eval");
    },
  });
  return [...new Set(found)];
}
function declarations(node) {
  let unsafe = false;
  if (node)
    t.traverseFast(node, (n) => {
      if (t.isFunctionDeclaration(n) || (t.isVariableDeclaration(n) && n.kind === "var"))
        unsafe = true;
    });
  return unsafe;
}
function transform(source, pass) {
  const ast = parse(source),
    blocked = hazards(ast);
  let changes = 0;
  // Dynamic scope can observe bindings and even rewritten source. Preserve it.
  if (pass !== "format" && blocked.length) return { code: source, changes, skipped: blocked };
  if (pass === "fold")
    babel.traverse(ast, {
      "UnaryExpression|BinaryExpression": {
        exit(p) {
          const n = fold(p.node);
          if (n) {
            p.replaceWith(n);
            changes++;
          }
        },
      },
    });
  if (pass === "inline")
    babel.traverse(ast, {
      VariableDeclarator(p) {
        if (!t.isIdentifier(p.node.id) || !literal(p.node.init).ok || p.parent.kind !== "const")
          return;
        if (p.parentPath.parentPath.isExportNamedDeclaration()) return;
        const binding = p.scope.getBinding(p.node.id.name);
        if (!binding?.constant) return;
        const block = p.findParent((x) => x.isBlockStatement() || x.isProgram());
        for (const ref of binding.referencePaths) {
          // Keep TDZ, closure timing, assignment targets and different lexical blocks intact.
          if (ref.node.start <= p.node.end || ref.getFunctionParent() !== p.getFunctionParent())
            continue;
          if (ref.findParent((x) => x.isBlockStatement() || x.isProgram()) !== block) continue;
          if (!ref.isReferencedIdentifier() || ref.parentPath.isExportSpecifier()) continue;
          if (ref.parentPath.isUnaryExpression({ operator: "delete" })) continue;
          if (ref.parentPath.isObjectProperty() && ref.parent.shorthand)
            ref.parent.shorthand = false;
          ref.replaceWith(t.cloneNode(p.node.init));
          changes++;
        }
      },
    });
  if (pass === "branches")
    babel.traverse(ast, {
      ConditionalExpression: {
        exit(p) {
          const test = literal(p.node.test);
          if (test.ok) {
            p.replaceWith(test.value ? p.node.consequent : p.node.alternate);
            changes++;
          }
        },
      },
      IfStatement: {
        exit(p) {
          const test = literal(p.node.test);
          if (!test.ok) return;
          // Removing an unreachable branch can remove var/function hoisting.
          if (declarations(p.node.consequent) || declarations(p.node.alternate)) return;
          p.replaceWith((test.value ? p.node.consequent : p.node.alternate) || t.emptyStatement());
          changes++;
        },
      },
    });
  const code = generate(ast);
  parse(code);
  return { code, changes, skipped: blocked };
}
function metrics(source) {
  const ast = parse(source);
  const counts = {
    stringLiterals: 0,
    computedMembers: 0,
    switches: 0,
    loops: 0,
    debuggers: 0,
    obfuscatedIdentifiers: 0,
  };
  babel.traverse(ast, {
    StringLiteral() {
      counts.stringLiterals++;
    },
    MemberExpression(p) {
      if (p.node.computed) counts.computedMembers++;
    },
    SwitchStatement() {
      counts.switches++;
    },
    Loop() {
      counts.loops++;
    },
    DebuggerStatement() {
      counts.debuggers++;
    },
    Identifier(p) {
      if (/^_0x[\da-f]+$/i.test(p.node.name)) counts.obfuscatedIdentifiers++;
    },
  });
  return counts;
}
function options(args) {
  const out = {};
  for (let i = 0; i < args.length; i += 2) {
    if (!args[i]?.startsWith("--") || args[i + 1] === undefined)
      throw Error("Expected --key value");
    out[args[i].slice(2)] = args[i + 1];
  }
  return out;
}
function main() {
  const o = options(process.argv.slice(2));
  if (o.worker) {
    const result = transform(fs.readFileSync(o.input, "utf8"), o.worker);
    fs.writeFileSync(o.output, result.code, { flag: "wx" });
    delete result.code;
    process.stdout.write(JSON.stringify(result));
    return;
  }
  if (!o.input || !o.out) throw Error("--input FILE --out NEW_DIRECTORY are required");
  const timeout = Number(o["timeout-ms"] ?? 20000);
  if (!Number.isFinite(timeout) || timeout < 1) throw Error("Invalid timeout");
  const passes = (o.passes ?? "format,inline,fold,branches,fold").split(",");
  if (passes.some((p) => !["format", "inline", "fold", "branches"].includes(p)))
    throw Error("Passes: format,inline,fold,branches");
  const source = fs.readFileSync(o.input, "utf8");
  if (Buffer.byteLength(source) > 8 * 1024 * 1024)
    throw Error("Input exceeds 8 MiB; extract a relevant slice");
  parse(source);
  fs.mkdirSync(o.out, { recursive: false, mode: 0o700 });
  let current = path.join(o.out, "00_original.js");
  fs.writeFileSync(current, source, { flag: "wx" });
  const report = {
    status: "ok",
    inputSha256: hash(source),
    before: metrics(source),
    steps: [],
    semanticValidation: "unproven: compare behavior with iv8/browser checkpoints",
    hints: {
      stringTable: /\[\s*['"]/.test(source) && /\[[^\]]+\]/.test(source),
      dispatcher: /switch\s*\(/.test(source),
      obfuscatedNames: /\b_0x[\da-f]+/i.test(source),
    },
    unsupported: [
      "arbitrary decoder execution",
      "general control-flow flattening",
      "automatic JSVMP devirtualization",
    ],
  };
  for (let i = 0; i < passes.length; i++) {
    const output = path.join(o.out, `${String(i + 1).padStart(2, "0")}_${passes[i]}.js`),
      start = Date.now();
    const result = spawnSync(
      process.execPath,
      [__filename, "--worker", passes[i], "--input", current, "--output", output],
      { encoding: "utf8", timeout, maxBuffer: 1024 * 1024 }
    );
    const step = {
      pass: passes[i],
      durationMs: Date.now() - start,
      status:
        result.error?.code === "ETIMEDOUT" ? "timeout" : result.status === 0 ? "ok" : "failed",
    };
    if (step.status !== "ok") {
      step.error = result.error?.message || result.stderr;
      report.steps.push(step);
      report.status = step.status;
      break;
    }
    Object.assign(step, JSON.parse(result.stdout), {
      file: path.basename(output),
      sha256: hash(fs.readFileSync(output)),
    });
    report.steps.push(step);
    current = output;
  }
  fs.copyFileSync(current, path.join(o.out, "final.js"), fs.constants.COPYFILE_EXCL);
  report.after = metrics(fs.readFileSync(current, "utf8"));
  report.lastGoodFile = path.basename(current);
  fs.writeFileSync(path.join(o.out, "report.json"), JSON.stringify(report, null, 2) + "\n", {
    flag: "wx",
  });
  process.stdout.write(
    JSON.stringify({
      status: report.status,
      output: path.resolve(o.out),
      lastGoodFile: report.lastGoodFile,
    }) + "\n"
  );
  if (report.status !== "ok") process.exitCode = 1;
}
try {
  main();
} catch (error) {
  process.stderr.write(JSON.stringify({ ok: false, error: error.message }) + "\n");
  process.exitCode = 1;
}
