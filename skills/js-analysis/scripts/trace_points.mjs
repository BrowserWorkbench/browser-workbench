// Scoped conditional breakpoints. Always return false; never resume or reset other breakpoints.
export function validateTargets(config) {
  const id = (value) => typeof value === "string" && /^[A-Za-z0-9_.-]{1,80}$/.test(value);
  for (const field of ["functions", "points"])
    if (!Array.isArray(config[field]) || config[field].length > 32)
      throw Error(field + " must be an array of at most 32 entries");
  const ids = new Set(),
    paths = new Set(),
    positions = new Set();
  for (const f of config.functions) {
    if (
      !f ||
      Object.keys(f).some((k) => !["id", "path"].includes(k)) ||
      !id(f.id) ||
      !Array.isArray(f.path) ||
      !f.path.length ||
      f.path.length > 8 ||
      f.path.some((k) => typeof k !== "string" || !k || k.length > 128)
    )
      throw Error("Invalid function target");
    if (ids.has(f.id) || paths.has(JSON.stringify(f.path)))
      throw Error("Duplicate function target");
    ids.add(f.id);
    paths.add(JSON.stringify(f.path));
  }
  for (const p of config.points) {
    if (
      !p ||
      Object.keys(p).some(
        (k) => !["id", "scriptHash", "line", "column", "phase", "capture"].includes(k)
      ) ||
      !id(p.id) ||
      !/^[a-fA-F0-9]{64}$/.test(p.scriptHash) ||
      !Number.isSafeInteger(p.line) ||
      p.line < 0 ||
      !Number.isSafeInteger(p.column) ||
      p.column < 0 ||
      !["entry", "return", "before", "after", "sink", "state"].includes(p.phase) ||
      typeof p.capture !== "string" ||
      !p.capture ||
      p.capture.length > 8192
    )
      throw Error("Invalid trace point");
    const pos = JSON.stringify([p.scriptHash.toLowerCase(), p.line, p.column]);
    if (ids.has(p.id) || positions.has(pos)) throw Error("Duplicate trace point");
    ids.add(p.id);
    positions.add(pos);
  }
  return config;
}
export function condition(key, point) {
  // Producer is an arrow: preserve the observed frame's lexical this/arguments.
  return `(()=>{try { globalThis[${JSON.stringify(key)}]?.point(${JSON.stringify(point.id)},${JSON.stringify(point.phase)},()=>(${point.capture})); } catch {} return false; })()`;
}
export function createPointTracker(points, record) {
  const ids = new Map(),
    scripts = new Map(),
    resolutions = [],
    early = [];
  function resolved(id, location) {
    const p = ids.get(id);
    if (!p) {
      if (early.length < 1024) early.push([id, location]);
      return;
    }
    const row = {
      pointId: p.id,
      breakpointId: id,
      requested: { lineNumber: p.line, columnNumber: p.column },
      actual: location,
      exact: location.lineNumber === p.line && location.columnNumber === p.column,
    };
    if (resolutions.length < 4096) resolutions.push(row);
    record({ method: "Workbench.pointResolved", data: row });
  }
  return {
    event({ method, params: p }) {
      if (
        method === "Debugger.scriptParsed" &&
        points.some((x) => x.scriptHash.toLowerCase() === p.hash.toLowerCase())
      ) {
        if (scripts.size < 1024)
          scripts.set(p.scriptId, {
            scriptId: p.scriptId,
            url: p.url,
            hash: p.hash,
            executionContextId: p.executionContextId,
          });
        for (const r of p.resolvedBreakpoints || []) resolved(r.breakpointId, r.location);
      }
      if (method === "Debugger.breakpointResolved") resolved(p.breakpointId, p.location);
    },
    async install(client, key, lease, persist) {
      await client.call("Debugger.enable");
      for (const p of points) {
        const result = await client.call("Debugger.setBreakpointByUrl", {
          scriptHash: p.scriptHash,
          lineNumber: p.line,
          columnNumber: p.column,
          condition: condition(key, p),
        });
        ids.set(result.breakpointId, p);
        lease.breakpoints.push(result.breakpointId);
        await persist();
        for (const location of result.locations || []) resolved(result.breakpointId, location);
        for (const [id, location] of early.splice(0))
          if (ids.has(id)) resolved(id, location);
          else early.push([id, location]);
      }
    },
    summary() {
      return {
        points,
        scripts: [...scripts.values()],
        resolutions,
        unresolved: points
          .filter((p) => !resolutions.some((r) => r.pointId === p.id))
          .map((p) => p.id),
        shifted: resolutions.filter((r) => !r.exact).map((r) => r.pointId),
      };
    },
  };
}
