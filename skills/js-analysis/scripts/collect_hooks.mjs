import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { randomUUID, createHash } from "node:crypto";
import { createCDP, parseOptions, save } from "./cdp_client.mjs";
import { validateTargets, createPointTracker } from "./trace_points.mjs";
import { networkEvidence } from "./network_evidence.mjs";

const asset = new URL("../assets/install_hooks.js", import.meta.url);
const hash = (text) => createHash("sha256").update(text).digest("hex");
function options(args) {
  const o = parseOptions(args);
  const allowed = [
    "endpoint",
    "target",
    "out",
    "seconds",
    "config",
    "navigate",
    "probe",
    "lease",
    "output",
    "network-evidence",
  ];
  for (const key of Object.keys(o))
    if (!allowed.includes(key)) throw Error("Unknown option: " + key);
  return o;
}
function validateConfig(input = {}) {
  const c = {
    surfaces: [],
    functions: [],
    points: [],
    settlePromises: false,
    maxEvents: 2000,
    maxString: 1024,
    maxBytes: 256,
    ...input,
  };
  for (const k of Object.keys(c))
    if (
      ![
        "surfaces",
        "functions",
        "points",
        "settlePromises",
        "maxEvents",
        "maxString",
        "maxBytes",
      ].includes(k)
    )
      throw Error("Unknown config field: " + k);
  if (
    !Array.isArray(c.surfaces) ||
    new Set(c.surfaces).size !== c.surfaces.length ||
    c.surfaces.some(
      (s) => !["fetch", "xhr", "cookie", "crypto", "websocket", "worker", "errors"].includes(s)
    )
  )
    throw Error("Invalid surfaces");
  if (typeof c.settlePromises !== "boolean") throw Error("settlePromises must be boolean");
  for (const [key, max] of [
    ["maxEvents", 20000],
    ["maxString", 4096],
    ["maxBytes", 2048],
  ])
    if (!Number.isInteger(c[key]) || c[key] < 1 || c[key] > max) throw Error("Invalid " + key);
  return validateTargets(c);
}
async function attach(endpoint, target, events) {
  const cdp = createCDP(endpoint);
  const pages = (await cdp.get("/json/list")).filter((t) => t.type === "page" && t.id === target);
  if (pages.length !== 1) throw Error("Exact existing page target required");
  return cdp.connect(pages[0].webSocketDebuggerUrl, events);
}
async function evaluate(client, expression, contextId) {
  const r = await client.call("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
    ...(contextId === undefined ? {} : { contextId }),
  });
  if (r.exceptionDetails)
    throw Error("Page evaluation failed: " + JSON.stringify(r.exceptionDetails).slice(0, 1200));
  return r.result;
}
async function cleanup(client, lease, contexts) {
  const result = { script: null, breakpoints: [], realms: [], binding: null, errors: [] };
  for (const breakpointId of lease.breakpoints || []) {
    try {
      await client.call("Debugger.removeBreakpoint", { breakpointId });
      result.breakpoints.push({ breakpointId, removed: true });
    } catch (e) {
      result.errors.push("removeBreakpoint: " + e.message);
    }
  }
  if (!lease.key) return { ...result, ok: !result.errors.length };
  if (lease.scriptId) {
    try {
      await client.call("Page.removeScriptToEvaluateOnNewDocument", { identifier: lease.scriptId });
      result.script = "removed";
    } catch (e) {
      result.errors.push("removeScript: " + e.message);
      result.script = "unconfirmed";
    }
  }
  // Default main worlds only. All frames receive the binding, only the top frame hooks.
  for (const [id, info] of [...contexts]) {
    if (!info.auxData?.isDefault) continue;
    try {
      const expression = `(() => { const k=${JSON.stringify(lease.key)}, b=${JSON.stringify(lease.binding)};
        const owner=Object.getOwnPropertyDescriptor(globalThis,'__browserWorkbenchHookOwner_v1')?.value;
        const c=Object.getOwnPropertyDescriptor(globalThis,k)?.value || (owner?.runId===${JSON.stringify(lease.runId)} ? owner : undefined);
        if (c && c.runId!==${JSON.stringify(lease.runId)}) throw Error('Hook owner changed');
        const r=c ? c.restore() : {absent:true, conflicts:[]};
        r.bindingDeleted=delete globalThis[b]; return r; })()`;
      const r = (await evaluate(client, expression, id)).value;
      result.realms.push({ contextId: id, frameId: info.auxData?.frameId, ...r });
    } catch (e) {
      if (contexts.has(id)) result.errors.push("context " + id + ": " + e.message);
    }
  }
  try {
    await client.call("Runtime.removeBinding", { name: lease.binding });
    result.binding = "removed";
  } catch (e) {
    result.errors.push("removeBinding: " + e.message);
  }
  result.ok =
    !result.errors.length &&
    result.realms.length > 0 &&
    result.realms.every((r) => !r.conflicts?.length && r.bindingDeleted);
  return result;
}
async function collect(o) {
  if (!o.endpoint || !o.target || !o.out || o.lease || o.output)
    throw Error("collect requires --endpoint --target --out");
  const seconds = Number(o.seconds ?? 15);
  if (!Number.isFinite(seconds) || seconds < 1 || seconds > 300)
    throw Error("seconds must be 1..300");
  if (o.navigate && !["http:", "https:"].includes(new URL(o.navigate).protocol))
    throw Error("navigate requires http(s) URL");
  const config = validateConfig(o.config ? JSON.parse(await fs.readFile(o.config, "utf8")) : {});
  if (o["network-evidence"] && !["true", "false"].includes(o["network-evidence"]))
    throw Error("network-evidence must be true or false");
  const network = o["network-evidence"] === "true" ? networkEvidence(o.out) : null;
  const source = await fs.readFile(asset, "utf8");
  const probe = o.probe ? await fs.readFile(o.probe, "utf8") : null;
  if (probe !== null && Buffer.byteLength(probe) > 65536) throw Error("Probe maximum is 64 KiB");
  await fs.mkdir(path.dirname(path.resolve(o.out)), { recursive: true });
  await fs.mkdir(o.out, { mode: 0o700 });
  const runId = randomUUID(),
    contexts = new Map(),
    events = [];
  const lease = {
    schema: 1,
    runId,
    endpoint: o.endpoint,
    target: o.target,
    expiresAt: Date.now() + (seconds + 30) * 1000,
  };
  if (config.surfaces.length || config.functions.length || config.points.length) {
    lease.key = "__bw_hooks_" + runId.replaceAll("-", "");
    lease.binding = lease.key + "_emit";
  }
  lease.breakpoints = [];
  const leasePath = path.join(o.out, "lease.json");
  async function persistLease() {
    await fs.writeFile(leasePath + ".tmp", JSON.stringify(lease, null, 2) + "\n", { mode: 0o600 });
    await fs.rename(leasePath + ".tmp", leasePath);
  }
  await persistLease();
  const report = {
    schema: 1,
    kind: "workbench-hook-capture",
    runId,
    endpoint: o.endpoint,
    target: o.target,
    config,
    startedAt: new Date().toISOString(),
    sourceSHA256: hash(source),
    probeSHA256: probe === null ? null : hash(probe),
    coverage: {
      hooks: "top-frame main world; selected APIs/functions/points only",
      network: "events on attached page target",
      debuggerEnabled: config.points.length > 0,
      exceptions:
        "CDP where delivered; current CloakBrowser can suppress these events. Opt-in errors surface observes page error/unhandledrejection.",
      workers: "postMessage send boundary only; no worker internals",
      bodies: "no response stream consumption",
    },
    events,
    counters: { received: 0, dropped: 0, oversized: 0, invalidBinding: 0, navigationGaps: 0 },
    cleanup: null,
  };
  let client, failure, timer, stopped;
  let armed = false,
    closing = false,
    contextTasks = Promise.resolve();
  const transports = new Map();
  function contextGone(id) {
    if (transports.get(id) === "pending") report.counters.navigationGaps++;
    transports.delete(id);
    contexts.delete(id);
  }
  const stop = new Promise((resolve) => {
    stopped = resolve;
  });
  const interrupt = (signal) => stopped(signal);
  process.once("SIGINT", interrupt);
  process.once("SIGTERM", interrupt);
  function record(event) {
    report.counters.received++;
    if (events.length >= config.maxEvents) {
      report.counters.dropped++;
      return;
    }
    const text = JSON.stringify(event);
    if (text.length > 65536) {
      report.counters.oversized++;
      events.push({
        index: events.length,
        elapsedMs: Date.now() - start,
        method: event.method,
        omitted: "oversized",
      });
      return;
    }
    events.push({ index: events.length, elapsedMs: Date.now() - start, ...event });
  }
  const start = Date.now();
  const tracker = createPointTracker(config.points, record);
  try {
    client = await attach(o.endpoint, o.target, (message) => {
      const { method, params: p = {} } = message;
      network?.event(message);
      if (config.points.length) tracker.event(message);
      if (method === "Debugger.paused") {
        report.unexpectedPause = {
          reason: p.reason,
          hitBreakpoints: p.hitBreakpoints,
          locations: p.callFrames
            ?.slice(0, 8)
            .map((f) => ({ functionName: f.functionName, location: f.location })),
        };
        record({ method, data: report.unexpectedPause });
        stopped("unexpected-pause");
      }
      if (method === "Runtime.executionContextCreated") {
        const info = p.context,
          id = info.id;
        contexts.set(id, info);
        if (
          armed &&
          lease.key &&
          info.auxData?.isDefault &&
          info.auxData.frameId === report.before.id
        ) {
          transports.set(id, "pending");
          contextTasks = contextTasks.then(async () => {
            if (closing || !contexts.has(id)) return;
            try {
              await client.call("Runtime.addBinding", {
                name: lease.binding,
                executionContextId: id,
              });
              const result = (
                await evaluate(client, `globalThis[${JSON.stringify(lease.key)}]?.flush()`, id)
              ).value;
              if (result?.transport === "binding") transports.set(id, "binding");
            } catch {
              if (contexts.has(id)) report.counters.invalidBinding++;
            }
          });
        }
      }
      if (method === "Runtime.executionContextDestroyed") contextGone(p.executionContextId);
      if (method === "Runtime.executionContextsCleared")
        for (const id of [...contexts.keys()]) contextGone(id);
      if (method === "Runtime.bindingCalled" && p.name === lease.binding) {
        try {
          if (p.payload.length > 32768) throw Error("oversized binding");
          const row = JSON.parse(p.payload);
          if (row.runId !== runId || typeof row.kind !== "string")
            throw Error("wrong binding record");
          transports.set(p.executionContextId, "binding");
          record({ method: "Workbench.hook", contextId: p.executionContextId, data: row });
        } catch {
          report.counters.invalidBinding++;
        }
      } else if (
        [
          "Network.requestWillBeSent",
          "Network.requestWillBeSentExtraInfo",
          "Network.responseReceived",
          "Network.loadingFailed",
          "Network.loadingFinished",
          "Network.responseReceivedExtraInfo",
          "Runtime.exceptionThrown",
          "Page.frameNavigated",
          "Page.loadEventFired",
        ].includes(method)
      ) {
        record({ method, data: p });
      }
    });
    network?.bind(client);
    await client.call("Runtime.enable");
    await client.call("Page.enable");
    await client.call("Network.enable", { maxPostDataSize: 4096 });
    report.before = (await client.call("Page.getFrameTree")).frameTree.frame;
    if (lease.key) {
      await client.call("Runtime.addBinding", { name: lease.binding });
      const injection = `(${source})(JSON.parse(${JSON.stringify(JSON.stringify({ ...config, ...lease }))}))`;
      lease.scriptId = (
        await client.call("Page.addScriptToEvaluateOnNewDocument", { source: injection })
      ).identifier;
      await persistLease();
      armed = true;
      // Navigating next: install before page scripts. Otherwise attach to this existing realm now.
      if (!o.navigate) report.currentInstallation = (await evaluate(client, injection)).value;
      if (config.points.length) await tracker.install(client, lease.key, lease, persistLease);
    }
    if (report.unexpectedPause)
      throw Error(
        "Unexpected debugger pause; navigation was not sent. Coordinate the existing debugger before continuing."
      );
    if (o.navigate) {
      const r = await client.call("Page.navigate", { url: o.navigate });
      if (r.errorText || r.isDownload) throw Error("Navigation failed: " + JSON.stringify(r));
    }
    console.log(
      JSON.stringify({
        status: "collecting",
        runId,
        target: o.target,
        lease: path.resolve(leasePath),
        seconds,
      })
    );
    timer = setTimeout(() => stopped("duration"), seconds * 1000);
    report.stopReason = await stop;
    if (report.unexpectedPause)
      throw Error(
        "Unexpected debugger pause; no resume/reset command was sent. Coordinate the existing debugger before continuing."
      );
    await contextTasks;
    if (probe !== null) {
      const before = (await client.call("Page.getFrameTree")).frameTree.frame;
      const result = await evaluate(client, probe);
      const after = (await client.call("Page.getFrameTree")).frameTree.frame;
      if (before.id !== after.id || before.loaderId !== after.loaderId || before.url !== after.url)
        throw Error("Page changed during checkpoint probe");
      const encoded = JSON.stringify(result);
      if (encoded.length > 1048576) throw Error("Checkpoint probe output exceeds 1 MiB");
      report.probe = { frame: after, result };
    }
    report.after = (await client.call("Page.getFrameTree")).frameTree.frame;
    if (
      !lease.key &&
      (await evaluate(client, "Object.hasOwn(globalThis,'__browserWorkbenchHookOwner_v1')")).value
    )
      throw Error("Baseline contains another Workbench hook; finish that collection first");
  } catch (e) {
    failure = e;
    report.error = e.message;
  } finally {
    clearTimeout(timer);
    closing = true;
    await contextTasks;
    if (client) {
      if (network) report.networkEvidence = await network.finish();
      try {
        report.cleanup = await cleanup(client, lease, contexts);
      } catch (e) {
        report.cleanup = { ok: false, errors: [e.message] };
      }
      client.close();
    }
    process.removeListener("SIGINT", interrupt);
    process.removeListener("SIGTERM", interrupt);
    report.finishedAt = new Date().toISOString();
    report.pointTracking = tracker.summary();
    const pointErrors = events.filter(
      (e) => e.method === "Workbench.hook" && e.data.kind === "point-error"
    );
    report.pointTracking.captureErrors = pointErrors;
    report.pointTracking.unobserved = config.points
      .filter(
        (p) =>
          !events.some(
            (e) =>
              e.method === "Workbench.hook" && e.data.kind === "point" && e.data.pointId === p.id
          )
      )
      .map((p) => p.id);
    report.lossDetected =
      Object.entries(report.counters).some(([key, n]) => key !== "received" && n > 0) ||
      events.some((e) => ["overflow", "oversized"].includes(e.data?.kind)) ||
      !!report.cleanup?.realms?.some((r) => r.dropped || r.failed || r.pendingLost);
    const installs = events.filter(
      (e) => e.method === "Workbench.hook" && e.data.kind === "installed"
    );
    report.hookInstallationObserved = installs.length > 0;
    report.ok =
      !failure &&
      !!report.cleanup?.ok &&
      (!lease.key || report.hookInstallationObserved) &&
      !report.pointTracking.shifted.length &&
      !pointErrors.length;
    await save(path.join(o.out, "capture.json"), JSON.stringify(report, null, 2) + "\n");
  }
  console.log(
    JSON.stringify({
      ok: report.ok,
      lossDetected: report.lossDetected,
      output: path.resolve(o.out),
      cleanup: report.cleanup?.ok,
    })
  );
  return report.ok ? 0 : 2;
}
async function recover(o) {
  if (!o.lease || !o.output || Object.keys(o).some((k) => !["lease", "output"].includes(k)))
    throw Error("cleanup requires only --lease and --output");
  const lease = JSON.parse(await fs.readFile(o.lease, "utf8"));
  if (
    lease.schema !== 1 ||
    typeof lease.runId !== "string" ||
    (lease.key && lease.key !== "__bw_hooks_" + lease.runId.replaceAll("-", "")) ||
    (lease.key && lease.binding !== lease.key + "_emit") ||
    (lease.breakpoints &&
      (!Array.isArray(lease.breakpoints) || lease.breakpoints.some((id) => typeof id !== "string")))
  )
    throw Error("Invalid lease");
  const contexts = new Map();
  const client = await attach(lease.endpoint, lease.target, ({ method, params: p }) => {
    if (method === "Runtime.executionContextCreated") contexts.set(p.context.id, p.context);
    if (method === "Runtime.executionContextDestroyed") contexts.delete(p.executionContextId);
    if (method === "Runtime.executionContextsCleared") contexts.clear();
  });
  try {
    await client.call("Runtime.enable");
    await client.call("Page.enable");
    if (lease.breakpoints?.length) await client.call("Debugger.enable");
    const r = await cleanup(client, lease, contexts);
    await save(o.output, JSON.stringify(r, null, 2) + "\n");
    console.log(JSON.stringify(r));
    return r.ok ? 0 : 2;
  } finally {
    client.close();
  }
}
export { validateConfig };
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const [command, ...args] = process.argv.slice(2),
      o = options(args);
    if (command === "collect") process.exitCode = await collect(o);
    else if (command === "cleanup") process.exitCode = await recover(o);
    else throw Error("Use collect or cleanup; see references/hooks-and-diagnostics.md");
  } catch (e) {
    console.error(e.message);
    process.exitCode = 2;
  }
}
