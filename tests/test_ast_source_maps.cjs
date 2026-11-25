const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs"),
  os = require("node:os"),
  path = require("node:path");
const { spawnSync } = require("node:child_process");
const ast = path.resolve(__dirname, "../skills/js-analysis/scripts/ast");

test("patched Babel rejects source maps outside the input package", () => {
  const babel = require(path.join(ast, "node_modules/@babel/core"));
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "bw-babel-map-"));
  const map = path.join(root, "private.map"),
    project = path.join(root, "project");
  const read = fs.readFileSync;
  let reads = 0;
  try {
    fs.mkdirSync(project);
    fs.writeFileSync(path.join(project, "package.json"), "{}");
    fs.writeFileSync(
      map,
      JSON.stringify({
        version: 3,
        sources: ["private.js"],
        names: [],
        mappings: "AAAA",
        sourcesContent: ["private source map sentinel"],
      })
    );
    fs.readFileSync = function (file, ...args) {
      if (typeof file === "string" && path.resolve(file) === map) reads++;
      return read.call(this, file, ...args);
    };
    for (const url of [map, "../private.map"]) {
      const result = babel.transformSync(`const answer=42;\n//# sourceMappingURL=${url}`, {
        filename: path.join(project, "input.js"),
        root: project,
        configFile: false,
        babelrc: false,
        sourceMaps: true,
      });
      assert.match(result.code, /42/);
      assert.ok(!JSON.stringify(result.map).includes("private source map sentinel"));
    }
    assert.equal(reads, 0, "sourceMappingURL triggered a local file read");
  } finally {
    fs.readFileSync = read;
    fs.rmSync(root, { recursive: true, force: true });
  }
});

for (const tool of ["pipeline", "scan_antidebug", "webpack"])
  test(`${tool} never reads a captured script's external source map`, () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "bw-source-map-"));
    try {
      const map = path.join(root, "private.map"),
        marker = path.join(root, "map-read"),
        hook = path.join(root, "observe.cjs");
      const input = path.join(root, "input.js"),
        out = path.join(root, "out");
      fs.writeFileSync(
        map,
        JSON.stringify({
          version: 3,
          sources: ["private.js"],
          names: [],
          mappings: "AAAA",
          sourcesContent: ["private source map sentinel"],
        })
      );
      // Observe actual filesystem access in the CLI and inherited worker processes.
      // Checking output alone misses reads whose errors Babel silently swallows.
      fs.writeFileSync(
        hook,
        `const fs=require('node:fs'),path=require('node:path');
const read=fs.readFileSync;
fs.readFileSync=function(file,...args){
 if(typeof file==='string'&&path.resolve(file)===${JSON.stringify(map)})fs.writeFileSync(${JSON.stringify(marker)},'read');
 return read.call(this,file,...args);
};`
      );
      fs.writeFileSync(
        input,
        `self.webpackChunk.push([["main"],{1:m=>{debugger;m.exports=6*7;}}]);\n//# sourceMappingURL=${map}\n`
      );
      fs.writeFileSync(path.join(root, "sources.json"), JSON.stringify([{ file: "input.js" }]));
      const args =
        tool === "pipeline"
          ? ["--input", input, "--out", out]
          : tool === "scan_antidebug"
            ? ["--input", input, "--output", out]
            : ["scan", "--sources", path.join(root, "sources.json"), "--out", out];
      const result = spawnSync(process.execPath, [path.join(ast, tool + ".cjs"), ...args], {
        cwd: root,
        encoding: "utf8",
        timeout: 30000,
        env: { ...process.env, NODE_OPTIONS: `--require=${hook}` },
      });
      assert.equal(result.status, 0, result.stderr);
      assert.equal(fs.existsSync(marker), false, "sourceMappingURL triggered a local file read");
      if (tool === "pipeline")
        assert.match(fs.readFileSync(path.join(out, "final.js"), "utf8"), /42/);
      if (tool === "scan_antidebug")
        assert.ok(
          JSON.parse(fs.readFileSync(out)).candidates.some((c) => c.kind === "debugger-statement")
        );
      if (tool === "webpack")
        assert.equal(JSON.parse(fs.readFileSync(path.join(out, "report.json"))).modules.length, 1);
    } finally {
      fs.rmSync(root, { recursive: true, force: true });
    }
  });
