/* Original bounded static Webpack module extraction. Input sources are never executed. */
const fs = require("node:fs"),
  path = require("node:path"),
  crypto = require("node:crypto"),
  { spawnSync } = require("node:child_process");
const babel = require("@babel/core"),
  t = babel.types;
const sha = (x) => crypto.createHash("sha256").update(x).digest("hex");
const parse = (s) =>
  babel.parseSync(s, {
    configFile: false,
    babelrc: false,
    inputSourceMap: false,
    sourceType: "unambiguous",
  });
const json = (p, v) =>
  fs.writeFileSync(p, JSON.stringify(v, null, 2) + "\n", { flag: "wx", mode: 0o600 });
const literal = (n) => (t.isStringLiteral(n) || t.isNumericLiteral(n) ? String(n.value) : null);
const prop = (n) =>
  n.computed ? literal(n.property) : t.isIdentifier(n.property) ? n.property.name : null;
const inside = (binding, node) =>
  binding && binding.path.node.start >= node.start && binding.path.node.end <= node.end;
function analyzeFactory(p, requireIndex) {
  const params = p.get("params"),
    requireName = params[requireIndex]?.isIdentifier() ? params[requireIndex].node.name : null;
  const requireBinding = requireName ? p.scope.getBinding(requireName) : null;
  const deps = new Set(),
    chunks = new Set(),
    helpers = new Set(),
    globals = new Set(),
    closures = new Set(),
    issues = [];
  const isReq = (p) =>
    p?.isIdentifier() && p.scope.getBinding(p.node.name) === requireBinding && requireBinding;
  const add = (set, n, kind, at) => {
    const id = literal(n);
    if (id === null) issues.push({ kind, at });
    else set.add(id);
  };
  p.traverse({
    ReferencedIdentifier(q) {
      if (q.node.name === "arguments") {
        const owner = q.findParent((x) => x.isFunction() && !x.isArrowFunctionExpression());
        if (owner && owner.node.start >= p.node.start) return;
        issues.push({ kind: "lexical-arguments", at: q.node.start });
      }
      const b = q.scope.getBinding(q.node.name);
      if (!b) {
        if (q.node.name !== "undefined") globals.add(q.node.name);
      } else if (!inside(b, p.node)) closures.add(q.node.name);
      if (isReq(q)) {
        const parent = q.parentPath;
        if (!(
          (parent.isCallExpression() && parent.get("callee") === q) ||
          parent.isMemberExpression() ||
          (parent.isCallExpression() &&
            parent.get("callee").isMemberExpression() &&
            prop(parent.node.callee) === "bind")
        ))
          issues.push({ kind: "require-escapes", at: q.node.start });
      }
    },
    MemberExpression(q) {
      if (isReq(q.get("object"))) {
        const name = prop(q.node);
        if (name) helpers.add(name);
        else issues.push({ kind: "dynamic-runtime-property", at: q.node.start });
      }
    },
    CallExpression(q) {
      if (isReq(q.get("callee"))) add(deps, q.node.arguments[0], "dynamic-require", q.node.start);
      if (q.get("callee").isMemberExpression() && isReq(q.get("callee.object"))) {
        const name = prop(q.node.callee);
        if (name === "e") add(chunks, q.node.arguments[0], "dynamic-chunk", q.node.start);
        if (name === "bind") add(deps, q.node.arguments[1], "dynamic-require", q.node.start);
      }
      if (t.isIdentifier(q.node.callee, { name: "eval" }))
        issues.push({ kind: "eval", at: q.node.start });
    },
    ThisExpression(q) {
      if (
        p.isArrowFunctionExpression() &&
        !q.findParent(
          (x) =>
            x !== p &&
            x.isFunction() &&
            !x.isArrowFunctionExpression() &&
            x.node.start >= p.node.start
        )
      )
        issues.push({ kind: "arrow-lexical-this", at: q.node.start });
    },
  });
  if (p.node.async || p.node.generator) issues.push({ kind: "async-or-generator-factory" });
  return {
    requireParameter: requireName,
    dependencies: [...deps],
    chunks: [...chunks],
    helpers: [...helpers],
    globals: [...globals],
    closureBindings: [...closures],
    issues,
  };
}
function scan(sourcesFile, out) {
  const config = JSON.parse(fs.readFileSync(sourcesFile, "utf8")),
    sources = Array.isArray(config) ? config : config.sources;
  if (!Array.isArray(sources) || !sources.length || sources.length > 64)
    throw Error("sources requires 1..64 ordered {file,url?} records");
  fs.mkdirSync(out, { mode: 0o700 });
  fs.mkdirSync(path.join(out, "sources"));
  fs.mkdirSync(path.join(out, "factories"));
  const report = {
    schema: 1,
    kind: "workbench-webpack-scan",
    sources: [],
    packets: [],
    modules: [],
    issues: [],
    execution: "static parse only; input was not executed",
  };
  let total = 0;
  for (let si = 0; si < sources.length; si++) {
    const spec = sources[si],
      file = path.resolve(path.dirname(sourcesFile), spec.file),
      size = fs.statSync(file).size;
    if (size > 8 * 1024 * 1024 || (total += size) > 32 * 1024 * 1024)
      throw Error("Source byte limit: 8 MiB each, 32 MiB total");
    const bytes = fs.readFileSync(file),
      source = bytes.toString("utf8");
    if (spec.sha256 && sha(bytes) !== spec.sha256) throw Error("Source hash mismatch");
    const relative = "sources/" + si + ".js";
    fs.writeFileSync(path.join(out, relative), bytes, { flag: "wx" });
    report.sources.push({
      ...spec,
      file: relative,
      originalFile: file,
      sha256: sha(bytes),
      order: si,
    });
    const ast = parse(source),
      seen = new Set();
    function packet(map, ids, runtime, origin) {
      if (seen.has(map.node.start)) return;
      seen.add(map.node.start);
      const id = "s" + si + "p" + report.packets.length,
        entry = { id, source: si, chunkIds: ids, origin, offset: map.node.start, modules: [] };
      report.packets.push(entry);
      if (runtime && runtime.node) {
        if (runtime.isFunctionExpression() || runtime.isArrowFunctionExpression()) {
          entry.runtime = {
            source: source.slice(runtime.node.start, runtime.node.end),
            ...analyzeFactory(runtime, 0),
          };
        } else
          entry.runtime = {
            issues: [{ kind: "non-function-chunk-runtime", type: runtime.node.type }],
          };
      }
      const properties = map.isObjectExpression() ? map.get("properties") : map.get("elements");
      for (let index = 0; index < properties.length; index++) {
        const property = properties[index];
        if (!property?.node) continue;
        const mid = map.isArrayExpression()
          ? String(index)
          : property.isObjectProperty() && !property.node.computed
            ? (literal(property.node.key) ??
              (t.isIdentifier(property.node.key) ? property.node.key.name : null))
            : null;
        const factory = map.isArrayExpression()
          ? property
          : property.isObjectProperty()
            ? property.get("value")
            : null;
        if (
          mid === null ||
          !factory ||
          !["FunctionExpression", "ArrowFunctionExpression"].includes(factory.node.type)
        ) {
          entry.issue = "module table contains unsupported key/value";
          continue;
        }
        const code = source.slice(factory.node.start, factory.node.end),
          record = id + "m" + entry.modules.length,
          relative = "factories/" + record + ".js";
        fs.writeFileSync(path.join(out, relative), "(" + code + ")\n", { flag: "wx" });
        const info = {
          record,
          id: mid,
          packet: id,
          source: si,
          start: factory.node.start,
          end: factory.node.end,
          line: factory.node.loc.start.line,
          file: relative,
          sha256: sha(code),
          ...analyzeFactory(factory, 2),
        };
        report.modules.push(info);
        entry.modules.push(record);
        if (report.modules.length > 10000) throw Error("Module limit exceeded (10000)");
      }
    }
    babel.traverse(ast, {
      CallExpression(p) {
        const callee = p.get("callee"),
          arg = p.get("arguments")[0];
        if (
          (callee.isFunctionExpression() || callee.isArrowFunctionExpression()) &&
          arg &&
          ["ObjectExpression", "ArrayExpression"].includes(arg.node.type)
        ) {
          const params = callee.get("params"),
            binding = params[0]?.isIdentifier()
              ? callee.scope.getBinding(params[0].node.name)
              : null;
          const refs = binding?.referencePaths || [];
          if (
            refs.some(
              (r) =>
                r.parentPath.isMemberExpression() &&
                r.parent.computed &&
                (r.parentPath.parentPath.isCallExpression() ||
                  r.parentPath.parentPath.isMemberExpression())
            )
          )
            packet(arg, ["bootstrap:" + si], null, "bootstrap-table");
        }
        if (
          !callee.isMemberExpression() ||
          prop(callee.node) !== "push" ||
          !arg?.isArrayExpression()
        )
          return;
        const elements = arg.get("elements");
        if (
          !elements[0]?.isArrayExpression() ||
          !elements[1] ||
          !["ObjectExpression", "ArrayExpression"].includes(elements[1].node.type)
        )
          return;
        const ids = elements[0].node.elements.map(literal);
        if (ids.some((x) => x === null)) return;
        packet(elements[1], ids, elements[2], "jsonp-push");
      },
      VariableDeclarator(p) {
        const init = p.get("init");
        if (
          !p.get("id").isIdentifier() ||
          !init.node ||
          !["ObjectExpression", "ArrayExpression"].includes(init.node.type)
        )
          return;
        const b = p.scope.getBinding(p.node.id.name);
        const tableUse = b?.referencePaths.some(
          (r) =>
            r.parentPath.isMemberExpression() &&
            r.parent.computed &&
            ((r.parentPath.parentPath.isCallExpression() &&
              r.parentPath.parent.callee === r.parent) ||
              (r.parentPath.parentPath.isMemberExpression() &&
                prop(r.parentPath.parent) === "call"))
        );
        if (p.node.id.name === "__webpack_modules__" || tableUse)
          packet(init, ["bootstrap:" + si], null, "bootstrap-table");
      },
    });
  }
  json(path.join(out, "report.json"), report);
  manifest(out, "workbench-webpack-scan");
  return report;
}
function manifest(root, kind) {
  const files = {};
  function walk(dir) {
    for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, ent.name);
      if (ent.isDirectory()) walk(p);
      else files[path.relative(root, p)] = sha(fs.readFileSync(p));
    }
  }
  walk(root);
  json(path.join(root, "manifest.json"), { schema: 1, kind, files });
}
function verify(root, kind) {
  const m = JSON.parse(fs.readFileSync(path.join(root, "manifest.json")));
  if (m.schema !== 1 || m.kind !== kind) throw Error("Invalid manifest");
  const required =
    kind === "workbench-webpack-package"
      ? ["report.json", "bundle.js", "spec.json"]
      : ["report.json"];
  if (!m.files || required.some((f) => !Object.hasOwn(m.files, f)))
    throw Error("Manifest missing required files");
  for (const [file, digest] of Object.entries(m.files)) {
    const full = fs.realpathSync(path.resolve(root, file)),
      rel = path.relative(fs.realpathSync(root), full);
    if (
      path.isAbsolute(file) ||
      rel === ".." ||
      rel.startsWith(".." + path.sep) ||
      sha(fs.readFileSync(full)) !== digest
    )
      throw Error("Unsafe path or hash mismatch: " + file);
  }
  const report = JSON.parse(fs.readFileSync(path.join(root, "report.json"), "utf8"));
  if (kind === "workbench-webpack-scan")
    for (const r of [...report.sources, ...report.modules])
      if (!Object.hasOwn(m.files, r.file)) throw Error("Unhashed source/factory in scan");
  return report;
}
function pack(scanDir, specFile, out) {
  const scan = verify(scanDir, "workbench-webpack-scan"),
    spec = JSON.parse(fs.readFileSync(specFile, "utf8"));
  if (
    spec.schema !== 1 ||
    !["string", "number"].includes(typeof spec.entry) ||
    !Array.isArray(spec.initialChunks) ||
    spec.initialChunks.some((x) => !["string", "number"].includes(typeof x)) ||
    Object.keys(spec).some(
      (k) =>
        ![
          "schema",
          "entry",
          "select",
          "initialChunks",
          "initialize",
          "bootstrapScripts",
          "initializationEvidence",
          "dynamicRequires",
          "dynamicChunks",
          "publicPath",
        ].includes(k)
    )
  )
    throw Error(
      "Spec requires schema, entry and ordered initialChunks; unknown fields are rejected"
    );
  const groups = new Map(),
    selected = new Map(),
    packets = new Map(),
    issues = [],
    warnings = [];
  for (const m of scan.modules) {
    if (!groups.has(m.id)) groups.set(m.id, []);
    groups.get(m.id).push(m);
  }
  const queue = [String(spec.entry), ...(spec.initialize || []).map(String)],
    neededChunks = new Set(spec.initialChunks.map(String));
  const selection = spec.select || {};
  function choose(id) {
    const options = groups.get(id) || [];
    if (!options.length) {
      issues.push({ kind: "missing-module", id });
      return;
    }
    let row;
    if (Object.hasOwn(selection, id)) row = options.find((m) => m.record === selection[id]);
    else if (new Set(options.map((m) => m.sha256)).size === 1) row = options[0];
    if (!row) {
      issues.push({ kind: "ambiguous-module", id, candidates: options.map((m) => m.record) });
      return;
    }
    return row;
  }
  function analyze(info, label) {
    queue.push(...(info.dependencies || []));
    for (const chunk of info.chunks || []) neededChunks.add(chunk);
    for (const name of info.closureBindings || [])
      issues.push({ kind: "closure-binding-not-extracted", owner: label, name });
    for (const issue of info.issues || []) {
      const allow =
        issue.kind === "dynamic-require"
          ? spec.dynamicRequires?.[label]
          : issue.kind === "dynamic-chunk"
            ? spec.dynamicChunks?.[label]
            : null;
      if (
        allow &&
        Array.isArray(allow.ids) &&
        allow.ids.length &&
        typeof allow.evidence === "string" &&
        allow.evidence.trim()
      ) {
        if (issue.kind === "dynamic-require") queue.push(...allow.ids.map(String));
        else for (const id of allow.ids) neededChunks.add(String(id));
        warnings.push({
          kind: issue.kind,
          owner: label,
          scope: "analyst-selected observed allowlist; other inputs unproven",
          ...allow,
        });
      } else issues.push({ ...issue, owner: label });
    }
    for (const helper of info.helpers || [])
      if (!["d", "r", "n", "o", "e", "bind", "g", "p"].includes(helper))
        issues.push({ kind: "unsupported-runtime-helper", owner: label, helper });
    if (info.helpers?.includes("p") && typeof spec.publicPath !== "string")
      issues.push({ kind: "publicPath-required", owner: label });
  }
  let progress = true;
  while (progress) {
    progress = false;
    while (queue.length) {
      const id = queue.shift();
      if (selected.has(id)) continue;
      selected.set(id, null);
      const row = choose(id);
      if (!row) continue;
      selected.set(id, row);
      progress = true;
      analyze(row, id);
      const packet = scan.packets.find((p) => p.id === row.packet);
      if (packet && !packets.has(packet.id)) {
        packets.set(packet.id, packet);
        if (packet.runtime) analyze(packet.runtime, "runtime:" + packet.id);
      }
    }
    for (const chunk of neededChunks) {
      const candidates = scan.packets.filter((p) => p.chunkIds.includes(chunk));
      if (!candidates.length) {
        if (!issues.some((i) => i.kind === "missing-chunk" && i.chunk === chunk))
          issues.push({ kind: "missing-chunk", chunk });
        continue;
      }
      if (candidates.length !== 1) {
        if (!issues.some((i) => i.kind === "ambiguous-chunk" && i.chunk === chunk))
          issues.push({ kind: "ambiguous-chunk", chunk });
        continue;
      }
      const p = candidates[0];
      if (!packets.has(p.id)) {
        packets.set(p.id, p);
        progress = true;
        if (p.runtime) analyze(p.runtime, "runtime:" + p.id);
      }
    }
  }
  for (const p of packets.values())
    if (p.issue) issues.push({ kind: "unsupported-packet", packet: p.id, reason: p.issue });
  const bootstrap = [...packets.values()].filter((p) => p.origin === "bootstrap-table");
  if (
    bootstrap.length &&
    !(typeof spec.initializationEvidence === "string" && spec.initializationEvidence.trim())
  )
    issues.push({
      kind: "bootstrap-initialization-not-specified",
      reason:
        "original bootstrap outside the module table is not replayed; specify observed initialize/bootstrapScripts and initializationEvidence",
    });
  fs.mkdirSync(out, { mode: 0o700 });
  fs.mkdirSync(path.join(out, "evidence"));
  fs.copyFileSync(specFile, path.join(out, "spec.json"));
  for (const [name] of Object.entries(
    JSON.parse(fs.readFileSync(path.join(scanDir, "manifest.json"))).files
  )) {
    const target = path.join(out, "evidence", name);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.copyFileSync(path.join(scanDir, name), target);
  }
  const before = [];
  for (const [i, name] of (spec.bootstrapScripts || []).entries()) {
    const file = path.resolve(path.dirname(specFile), name);
    if (fs.statSync(file).size > 1024 * 1024) throw Error("Bootstrap script exceeds 1 MiB");
    const source = fs.readFileSync(file, "utf8");
    before.push(source);
    fs.writeFileSync(path.join(out, "evidence", "bootstrap-" + i + ".js"), source, { flag: "wx" });
  }
  const records = [...selected.values()].filter(Boolean);
  const report = {
    schema: 1,
    kind: "workbench-webpack-package",
    status: issues.length ? "blocked" : "assembled",
    entry: String(spec.entry),
    includedModules: records.map((m) => ({
      id: m.id,
      record: m.record,
      source: scan.sources[m.source].url || scan.sources[m.source].originalFile,
      sha256: m.sha256,
      dependencies: m.dependencies,
      chunks: m.chunks,
    })),
    packets: [...packets.values()].map((p) => ({
      id: p.id,
      chunkIds: p.chunkIds,
      sourceOrder: p.source,
      origin: p.origin,
      runtimePreserved: !!p.runtime,
    })),
    initialChunks: spec.initialChunks.map(String),
    initialize: (spec.initialize || []).map(String),
    initializationEvidence: spec.initializationEvidence || null,
    requiredGlobals: [...new Set(records.flatMap((m) => m.globals))],
    issues,
    warnings,
    semanticValidation:
      "unproven: compatibility runtime and selected dependency closure require browser/iv8 checkpoint comparison",
    limits: [
      "only captured literal module/chunk relations or explicit observed allowlists",
      "original bootstrap is not automatically replayed",
      "no real network chunk loader; missing modules/chunks throw",
      "factory lexical dependencies and unsupported runtime helpers block packaging",
    ],
  };
  let code;
  if (issues.length)
    code =
      "throw new Error(" +
      JSON.stringify("Webpack package blocked: " + issues.map((i) => i.kind).join(", ")) +
      ");\n";
  else {
    const packetCode = [...packets.values()]
      .map((p) => {
        const modules = records
          .filter((m) => m.packet === p.id)
          .map(
            (m) =>
              "[" +
              JSON.stringify(m.id) +
              "]:" +
              fs.readFileSync(path.join(scanDir, m.file), "utf8")
          )
          .join(",\n");
        return (
          JSON.stringify(p.id) +
          ":{ids:" +
          JSON.stringify(p.chunkIds) +
          ",modules:{" +
          modules +
          "},runtime:" +
          (p.runtime ? "(" + p.runtime.source + ")" : "null") +
          "}"
        );
      })
      .join(",\n");
    const runtime = fs.readFileSync(
      path.join(__dirname, "../../assets/webpack_runtime.js"),
      "utf8"
    );
    code =
      before.join("\n") +
      "\n(" +
      runtime +
      ")({" +
      packetCode +
      "}," +
      JSON.stringify({
        entry: String(spec.entry),
        initialChunks: spec.initialChunks.map(String),
        initialize: (spec.initialize || []).map(String),
        publicPath: spec.publicPath ?? "",
      }) +
      ");\n";
  }
  fs.writeFileSync(path.join(out, "bundle.js"), code, { flag: "wx" });
  json(path.join(out, "report.json"), report);
  manifest(out, "workbench-webpack-package");
  return report;
}
function options(args) {
  const o = {};
  for (let i = 0; i < args.length; i += 2) {
    if (
      !args[i]?.startsWith("--") ||
      args[i + 1] === undefined ||
      Object.hasOwn(o, args[i].slice(2))
    )
      throw Error("Expected unique --key value");
    o[args[i].slice(2)] = args[i + 1];
  }
  return o;
}
if (require.main === module)
  try {
    const [action, ...args] = process.argv.slice(2),
      o = options(args);
    if (!["scan", "pack", "verify", "suite"].includes(action))
      throw Error("Use scan, pack, verify or suite");
    const allowed =
      action === "scan"
        ? ["sources", "out", "worker"]
        : action === "pack"
          ? ["scan", "spec", "out", "worker"]
          : action === "suite"
            ? ["package", "baseline", "driver", "result", "out", "drain"]
            : ["package"];
    if (Object.keys(o).some((k) => !allowed.includes(k))) throw Error("Unknown option");
    if (action === "suite") {
      const report = verify(o.package, "workbench-webpack-package");
      if (report.status !== "assembled") throw Error("Package is blocked");
      const baseline = JSON.parse(fs.readFileSync(o.baseline, "utf8"));
      if (
        !Object.hasOwn(baseline, "input") ||
        !baseline.checkpoints?.length ||
        !o.driver ||
        !o.result
      )
        throw Error("Suite requires browser input/checkpoints, driver and result expression");
      if (o.drain && !["true", "false"].includes(o.drain))
        throw Error("drain must be true or false");
      json(o.out, {
        schema: 1,
        cases: [
          {
            id: "webpack-entry",
            baseline: path.resolve(o.baseline),
            repeat: 2,
            replay: {
              kind: "scripts",
              scripts: [path.resolve(o.package, "bundle.js"), path.resolve(o.driver)],
              input: baseline.input,
              result: o.result,
              drain: o.drain === "true",
              timeout: 20,
            },
          },
        ],
      });
      console.log(
        JSON.stringify({ status: "suite-created", semanticValidation: report.semanticValidation })
      );
    } else if (action === "verify") {
      const report = verify(o.package, "workbench-webpack-package");
      console.log(
        JSON.stringify({ status: report.status, semanticValidation: report.semanticValidation })
      );
      process.exitCode = report.status === "assembled" ? 0 : 2;
    } else if (!o.worker) {
      const result = spawnSync(
        process.execPath,
        [__filename, action, ...args, "--worker", "true"],
        { encoding: "utf8", timeout: 20000, maxBuffer: 1024 * 1024 }
      );
      if (result.error)
        throw Error(
          result.error.code === "ETIMEDOUT"
            ? "Static extraction timed out; partial directory is not a verified package"
            : result.error.message
        );
      process.stdout.write(result.stdout);
      process.stderr.write(result.stderr);
      process.exitCode = result.status === null ? 2 : result.status;
    } else {
      const r =
        action === "scan"
          ? scan(path.resolve(o.sources), o.out)
          : pack(path.resolve(o.scan), path.resolve(o.spec), o.out);
      console.log(
        JSON.stringify({
          status: r.status || "indexed",
          modules: r.modules?.length || r.includedModules?.length,
          issues: r.issues,
        })
      );
      process.exitCode = r.status === "blocked" ? 2 : 0;
    }
  } catch (e) {
    console.error(e.message);
    process.exitCode = 2;
  }
module.exports = { scan, pack, verify, analyzeFactory };
