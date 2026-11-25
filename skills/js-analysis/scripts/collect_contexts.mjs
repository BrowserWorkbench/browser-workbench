import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { randomUUID } from "node:crypto";
import { parseOptions, save } from "./cdp_client.mjs";
import { openBrowser, openTarget, evaluateIn } from "./target_session.mjs";
import { validateConfig as validateHooks } from "./collect_hooks.mjs";
import { captureModule, wasmBudget, sha256 } from "./wasm_artifacts.mjs";

const kinds = ["worker", "iframe"];
export function validateContextConfig(input = {}) {
  const {
    pauseNewTargets = false,
    wasm = false,
    maxTargets = 32,
    maxContexts = 128,
    extraTargets = [],
    ...hooks
  } = input;
  const config = validateHooks(hooks);
  if (config.points.length)
    throw Error(
      "Use collect_hooks for logpoints; cross-context collection does not install breakpoints"
    );
  for (const [k, v] of Object.entries({ pauseNewTargets, wasm }))
    if (typeof v !== "boolean") throw Error(k + " must be boolean");
  if (
    !Number.isInteger(maxTargets) ||
    maxTargets < 1 ||
    maxTargets > 64 ||
    !Number.isInteger(maxContexts) ||
    maxContexts < 1 ||
    maxContexts > 512
  )
    throw Error("Invalid target/context limit");
  if (
    !Array.isArray(extraTargets) ||
    extraTargets.length > 16 ||
    extraTargets.some(
      (t) =>
        !t ||
        typeof t.targetId !== "string" ||
        !t.targetId ||
        typeof t.evidence !== "string" ||
        !t.evidence.trim()
    ) ||
    new Set(extraTargets.map((t) => t.targetId)).size !== extraTargets.length
  )
    throw Error("extraTargets requires unique targetId and relationship evidence");
  return { ...config, pauseNewTargets, wasm, maxTargets, maxContexts, extraTargets };
}
const selected = (entry, context) =>
  ["page", "iframe"].includes(entry.target.type)
    ? context.auxData?.isDefault === true
    : context.auxData?.isDefault !== false;
const filter = [...kinds.map((type) => ({ type })), { exclude: true }];
const restoreExpression = (lease) => `(() => {
 const c=Object.getOwnPropertyDescriptor(globalThis,${JSON.stringify(lease.key)})?.value;
 if(c && c.runId!==${JSON.stringify(lease.runId)}) throw Error('Hook owner changed');
 const r=c?c.restore():{absent:true,conflicts:[]};
 r.bindingDeleted=delete globalThis[${JSON.stringify(lease.binding)}];return r;
})()`;
async function collect(o) {
  if (!o.endpoint || !o.target || !o.out) throw Error("collect requires --endpoint --target --out");
  const seconds = Number(o.seconds ?? 15);
  if (!Number.isFinite(seconds) || seconds < 1 || seconds > 300)
    throw Error("seconds must be 1..300");
  if (o.navigate && !["http:", "https:"].includes(new URL(o.navigate).protocol))
    throw Error("navigate requires http(s)");
  const config = validateContextConfig(
    o.config ? JSON.parse(await fs.readFile(o.config, "utf8")) : {}
  );
  const source = await fs.readFile(new URL("../assets/install_hooks.js", import.meta.url), "utf8");
  await fs.mkdir(path.dirname(path.resolve(o.out)), { recursive: true });
  await fs.mkdir(o.out, { mode: 0o700 });
  const runId = randomUUID(),
    key = "__bw_contexts_" + runId.replaceAll("-", ""),
    binding = key + "_emit";
  const lease = {
    schema: 1,
    kind: "workbench-context-lease",
    runId,
    key,
    binding,
    endpoint: o.endpoint,
    rootTarget: o.target,
    expiresAt: Date.now() + (seconds + 30) * 1000,
    targets: [],
  };
  const report = {
    schema: 1,
    kind: "workbench-context-capture",
    runId,
    endpoint: o.endpoint,
    rootTarget: o.target,
    config,
    sourceSHA256: sha256(source),
    startedAt: new Date().toISOString(),
    targets: lease.targets,
    contexts: [],
    events: [],
    wasm: [],
    errors: [],
    gaps: [],
    cleanup: [],
    counters: { received: 0, dropped: 0, oversized: 0, invalidBinding: 0 },
    coverage: {
      scope:
        "root default worlds, recursively related dedicated workers/OOPIFs, exact explicit shared/service workers",
      debuggerEnabled: true,
      messages:
        "send/receive observations; payload equality and timing are candidate links, not causal proof",
      early: config.pauseNewTargets
        ? "own new related targets held at startup until injection"
        : "existing targets and new contexts can execute before injection",
      wasm: config.wasm
        ? "compiled modules reported by CDP; no JS promise/exports replacement"
        : "disabled",
    },
  };
  const entries = new Map(),
    pending = new Set(),
    budget = wasmBudget();
  let client,
    stopping = false,
    stopResolve,
    timer,
    failure,
    scheduledWasm = 0;
  const stop = new Promise((resolve) => {
    stopResolve = resolve;
  });
  const signal = () => stopResolve("signal");
  process.once("SIGINT", signal);
  process.once("SIGTERM", signal);
  let writes = Promise.resolve();
  const persist = () => {
    writes = writes.then(async () => {
      await fs.writeFile(path.join(o.out, "lease.json.tmp"), JSON.stringify(lease, null, 2), {
        mode: 0o600,
      });
      await fs.rename(path.join(o.out, "lease.json.tmp"), path.join(o.out, "lease.json"));
    });
    return writes;
  };
  const addError = (where, e) => {
    report.errors.push({ where, error: e.message });
  };
  function record(entry, method, data, contextId) {
    report.counters.received++;
    if (report.events.length >= config.maxEvents) {
      report.counters.dropped++;
      return;
    }
    if (JSON.stringify(data).length > 65536) {
      report.counters.oversized++;
      return;
    }
    const context = entry?.contexts.get(contextId);
    report.events.push({
      index: report.events.length,
      at: Date.now(),
      targetId: entry?.target.targetId,
      sessionId: entry?.id,
      contextId,
      uniqueContextId: context?.uniqueId,
      frameId: context?.auxData?.frameId,
      method,
      data,
    });
  }
  function task(entry, fn) {
    const p = entry.chain.then(fn).catch((e) => {
      if (!entry.detached) addError(entry.target.targetId, e);
    });
    entry.chain = p;
    pending.add(p);
    p.finally(() => pending.delete(p));
    return p;
  }
  async function drain() {
    while (pending.size) await Promise.all([...pending]);
    await writes;
  }
  async function install(entry, context) {
    if (stopping || entry.detached || !entry.contexts.has(context.id) || !selected(entry, context))
      return;
    if (entry.paused) throw Error("Target is paused by a debugger; injection skipped");
    await entry.call("Runtime.addBinding", { name: binding, executionContextId: context.id });
    const injection = `(() => {const existing=Object.getOwnPropertyDescriptor(globalThis,${JSON.stringify(key)})?.value;
      if(existing?.runId===${JSON.stringify(runId)}){existing.flush();return existing.snapshot();}
      return (${source})(${JSON.stringify({ ...config, runId, key, binding, expiresAt: lease.expiresAt, allRealms: true })});})()`;
    const result = await evaluateIn(entry.call, injection, context);
    context.observation.installation = result;
    if (typeof result?.skipped === "string")
      report.gaps.push({
        targetId: entry.target.targetId,
        contextId: context.id,
        reason: result.skipped,
      });
  }
  async function setup(entry) {
    try {
      await entry.call("Runtime.enable");
      await entry.call("Debugger.enable", { maxScriptsCacheSize: 16 * 1024 * 1024 });
      if (entry.paused) throw Error("Existing debugger pause; no navigation or resume sent");
      if (["page", "iframe"].includes(entry.target.type)) {
        await entry.call("Page.enable");
        const injection = `(() => {const c=Object.getOwnPropertyDescriptor(globalThis,${JSON.stringify(key)})?.value;if(c?.runId===${JSON.stringify(runId)})return c.flush();return (${source})(${JSON.stringify({ ...config, runId, key, binding, expiresAt: lease.expiresAt, allRealms: true })});})()`;
        entry.lease.scriptId = (
          await entry.call("Page.addScriptToEvaluateOnNewDocument", { source: injection })
        ).identifier;
        await persist();
      }
      try {
        await entry.call("Network.enable", { maxPostDataSize: 4096 });
      } catch (e) {
        entry.lease.networkUnavailable = e.message;
      }
      for (const context of entry.contexts.values()) await install(entry, context);
      entry.initialized = true;
      // Target support differs for worker agents. A failed recursive subscription is a coverage gap.
      try {
        await entry.call("Target.setAutoAttach", {
          autoAttach: true,
          waitForDebuggerOnStart: config.pauseNewTargets,
          flatten: true,
          filter,
        });
        entry.auto = true;
      } catch (e) {
        report.gaps.push({
          targetId: entry.target.targetId,
          reason: "recursive-autoattach-unavailable",
          detail: e.message,
        });
      }
    } finally {
      if (entry.waiting && !entry.released && !entry.detached) {
        await entry.call("Runtime.runIfWaitingForDebugger");
        entry.released = true;
        entry.lease.startupReleased = true;
        for (const c of entry.contexts.values())
          if (!entry.paused)
            await evaluateIn(entry.call, `globalThis[${JSON.stringify(key)}]?.flush()`, c);
      }
    }
  }
  function handle(message) {
    const { method, params: p = {}, sessionId } = message;
    if (method === "Target.attachedToTarget") {
      const parent = entries.get(sessionId),
        explicit = config.extraTargets.find((x) => x.targetId === p.targetInfo.targetId);
      const root = p.targetInfo.targetId === o.target;
      if (entries.has(p.sessionId)) return;
      const accept = root || explicit || (parent && kinds.includes(p.targetInfo.type));
      const entry = {
        id: p.sessionId,
        target: p.targetInfo,
        parent: parent?.target.targetId,
        contexts: new Map(),
        chain: Promise.resolve(),
        waiting: p.waitingForDebugger,
        call: (m, args) => client.call(m, args, p.sessionId),
      };
      if (!accept || entries.size >= config.maxTargets || stopping) {
        report.gaps.push({
          targetId: p.targetInfo.targetId,
          reason: stopping ? "arrived-during-cleanup" : !accept ? "out-of-scope" : "target-limit",
        });
        if (entries.size >= config.maxTargets) stopResolve("target-limit");
        task(entry, async () => {
          if (entry.waiting) await entry.call("Runtime.runIfWaitingForDebugger");
          await client.call("Target.detachFromTarget", { sessionId: p.sessionId });
        });
        return;
      }
      entry.lease = {
        targetId: p.targetInfo.targetId,
        type: p.targetInfo.type,
        url: p.targetInfo.url,
        sessionId: p.sessionId,
        parentTargetId: entry.parent,
        relationship: root ? "selected-root" : explicit ? explicit.evidence : "CDP related target",
        waitingForDebugger: p.waitingForDebugger,
      };
      entries.set(entry.id, entry);
      lease.targets.push(entry.lease);
      task(entry, async () => {
        await persist();
        await setup(entry);
      });
      return;
    }
    if (method === "Target.detachedFromTarget") {
      const e = entries.get(p.sessionId);
      if (e) {
        e.detached = true;
        e.lease.detached = true;
        for (const c of e.contexts.values()) c.observation.ended = true;
      }
      return;
    }
    const entry = entries.get(sessionId);
    if (!entry) return;
    if (method === "Debugger.paused") {
      entry.paused = true;
      report.unexpectedPause = {
        targetId: entry.target.targetId,
        reason: p.reason,
        hitBreakpoints: p.hitBreakpoints,
      };
      stopResolve("unexpected-pause");
    }
    if (method === "Debugger.resumed") entry.paused = false;
    if (method === "Runtime.executionContextCreated") {
      const c = p.context;
      if (!selected(entry, c)) return;
      if (report.contexts.length >= config.maxContexts) {
        report.gaps.push({ targetId: entry.target.targetId, reason: "context-limit" });
        stopResolve("context-limit");
        return;
      }
      c.observation = {
        targetId: entry.target.targetId,
        sessionId,
        contextId: c.id,
        uniqueId: c.uniqueId,
        origin: c.origin,
        name: c.name,
        frameId: c.auxData?.frameId,
      };
      report.contexts.push(c.observation);
      entry.contexts.set(c.id, c);
      if (entry.initialized) task(entry, () => install(entry, c));
    }
    if (
      ["Runtime.executionContextDestroyed", "Runtime.executionContextsCleared"].includes(method)
    ) {
      const ids = method.endsWith("Cleared") ? [...entry.contexts.keys()] : [p.executionContextId];
      for (const id of ids) {
        const c = entry.contexts.get(id);
        if (c) {
          c.observation.ended = true;
          if (!c.observation.installation)
            report.gaps.push({
              targetId: entry.target.targetId,
              contextId: id,
              reason: "context-ended-before-injection",
            });
        }
        entry.contexts.delete(id);
      }
    }
    if (method === "Runtime.bindingCalled" && p.name === binding) {
      try {
        if (p.payload.length > 32768) throw Error("oversized");
        const row = JSON.parse(p.payload);
        if (row.runId !== runId) throw Error("wrong run");
        record(entry, "Workbench.hook", row, p.executionContextId);
      } catch {
        report.counters.invalidBinding++;
      }
    } else if (
      [
        "Network.requestWillBeSent",
        "Network.responseReceived",
        "Network.loadingFailed",
        "Runtime.exceptionThrown",
        "Page.frameNavigated",
        "ServiceWorker.workerVersionUpdated",
      ].includes(method)
    )
      record(entry, method, p);
    if (method === "Debugger.scriptParsed" && config.wasm && p.scriptLanguage === "WebAssembly") {
      if (++scheduledWasm > budget.maxModules) {
        if (scheduledWasm === budget.maxModules + 1)
          report.gaps.push({ reason: "wasm-module-limit" });
        stopResolve("wasm-module-limit");
        return;
      }
      task(entry, async () => {
        try {
          report.wasm.push({
            ...(await captureModule(entry.call, p, o.out, budget)),
            targetId: entry.target.targetId,
            sessionId,
          });
        } catch (e) {
          report.wasm.push({
            targetId: entry.target.targetId,
            scriptId: p.scriptId,
            error: e.message,
          });
          report.gaps.push({
            targetId: entry.target.targetId,
            reason: "wasm-capture-failed",
            detail: e.message,
          });
        }
      });
    }
  }
  try {
    await persist();
    ({ client } = await openBrowser(o.endpoint, handle));
    report.inventory = (await client.call("Target.getTargets")).targetInfos;
    if (!report.inventory.some((t) => t.targetId === o.target && t.type === "page"))
      throw Error("Root must be an exact existing page target");
    for (const spec of config.extraTargets)
      if (
        !report.inventory.some(
          (t) =>
            t.targetId === spec.targetId && ["service_worker", "shared_worker"].includes(t.type)
        )
      )
        throw Error("Explicit extra target must be an existing service/shared worker");
    const rootId = (
      await client.call("Target.attachToTarget", { targetId: o.target, flatten: true })
    ).sessionId;
    await drain();
    const root = entries.get(rootId);
    if (!root?.initialized || root.paused || report.errors.length)
      throw Error("Root initialization failed; navigation not sent");
    try {
      await root.call("ServiceWorker.enable");
    } catch (e) {
      report.serviceWorkerDiscoveryError = e.message;
    }
    for (const spec of config.extraTargets) {
      await client.call("Target.attachToTarget", { targetId: spec.targetId, flatten: true });
      await drain();
    }
    if (report.unexpectedPause || report.errors.length)
      throw Error("Target setup failed or paused; navigation not sent");
    if (o.navigate) {
      const r = await root.call("Page.navigate", { url: o.navigate });
      if (r.errorText || r.isDownload) throw Error("Navigation failed: " + JSON.stringify(r));
    }
    console.log(
      JSON.stringify({
        status: "collecting",
        runId,
        lease: path.resolve(o.out, "lease.json"),
        seconds,
      })
    );
    timer = setTimeout(() => stopResolve("duration"), seconds * 1000);
    report.stopReason = await stop;
    if (report.unexpectedPause)
      throw Error("Unexpected debugger pause; no Debugger.resume/reset sent");
  } catch (e) {
    failure = e;
    addError("collect", e);
  } finally {
    clearTimeout(timer);
    stopping = true;
    await drain();
    // Restore before detaching auto-attached children. Never disable another client's Debugger or breakpoints.
    for (const entry of [...entries.values()].reverse()) {
      const result = { targetId: entry.target.targetId, realms: [], errors: [] };
      report.cleanup.push(result);
      if (entry.detached) {
        result.detached = true;
        continue;
      }
      if (entry.lease.scriptId)
        try {
          await entry.call("Page.removeScriptToEvaluateOnNewDocument", {
            identifier: entry.lease.scriptId,
          });
          result.scriptRemoved = true;
        } catch (e) {
          result.errors.push(e.message);
        }
      for (const c of entry.contexts.values())
        try {
          result.realms.push({
            contextId: c.id,
            ...(await evaluateIn(entry.call, restoreExpression(lease), c)),
          });
        } catch (e) {
          if (entry.contexts.has(c.id)) result.errors.push(e.message);
        }
      try {
        await entry.call("Runtime.removeBinding", { name: binding });
      } catch (e) {
        result.errors.push(e.message);
      }
      if (entry.waiting && !entry.released)
        try {
          await entry.call("Runtime.runIfWaitingForDebugger");
          entry.released = true;
        } catch (e) {
          result.errors.push(e.message);
        }
    }
    for (const entry of [...entries.values()].reverse())
      if (entry.auto && !entry.detached)
        try {
          await entry.call("Target.setAutoAttach", {
            autoAttach: false,
            waitForDebuggerOnStart: false,
            flatten: true,
          });
        } catch (e) {
          addError("disable-own-autoattach", e);
        }
    await drain();
    client?.close();
    process.removeListener("SIGINT", signal);
    process.removeListener("SIGTERM", signal);
    report.finishedAt = new Date().toISOString();
    report.lossDetected =
      Object.entries(report.counters).some(([k, n]) => k !== "received" && n > 0) ||
      report.events.some((e) => ["overflow", "oversized"].includes(e.data?.kind)) ||
      report.cleanup.some((c) => c.realms.some((r) => r.dropped || r.failed || r.pendingLost));
    report.ok =
      !failure &&
      !report.errors.length &&
      !report.lossDetected &&
      !report.cleanup.some(
        (c) => c.errors.length || c.realms.some((r) => r.conflicts?.length || !r.bindingDeleted)
      );
    report.status = report.ok && !report.gaps.length ? "observed" : "unproven";
    await persist();
    await save(path.join(o.out, "capture.json"), JSON.stringify(report, null, 2) + "\n");
  }
  console.log(
    JSON.stringify({
      ok: report.ok,
      status: report.status,
      targets: report.targets.length,
      modules: report.wasm.length,
      output: path.resolve(o.out),
    })
  );
  return report.status === "observed" ? 0 : 2;
}
async function inventory(o) {
  const { client } = await openBrowser(o.endpoint, () => {});
  try {
    const report = {
      schema: 1,
      endpoint: o.endpoint,
      targets: (await client.call("Target.getTargets")).targetInfos,
    };
    if (o.output) await save(o.output, JSON.stringify(report, null, 2) + "\n");
    console.log(JSON.stringify(report, null, 2));
    return 0;
  } finally {
    client.close();
  }
}
async function recover(o) {
  if (!o.lease || !o.output) throw Error("cleanup requires --lease --output");
  const lease = JSON.parse(await fs.readFile(o.lease, "utf8"));
  if (
    lease.kind !== "workbench-context-lease" ||
    lease.key !== "__bw_contexts_" + lease.runId?.replaceAll("-", "") ||
    lease.binding !== lease.key + "_emit" ||
    !Array.isArray(lease.targets)
  )
    throw Error("Invalid lease");
  const report = {
    runId: lease.runId,
    targets: [],
    note: "Old CDP auto-attach sessions end on disconnect. Restore live realm hooks; absent targets do not prove buffered evidence was collected.",
  };
  for (const target of lease.targets) {
    const contexts = new Map(),
      row = { targetId: target.targetId, realms: [], errors: [] };
    report.targets.push(row);
    let current;
    try {
      current = await openTarget(
        lease.endpoint,
        target.targetId,
        ({ method, params: p, sessionId }) => {
          if (current && sessionId !== current.sessionId) return;
          if (method === "Runtime.executionContextCreated") contexts.set(p.context.id, p.context);
        }
      );
      await current.call("Runtime.enable");
      if (target.scriptId)
        try {
          await current.call("Page.removeScriptToEvaluateOnNewDocument", {
            identifier: target.scriptId,
          });
          row.scriptRemoved = true;
        } catch (e) {
          row.errors.push("Old script removal unconfirmed: " + e.message);
        }
      for (const context of contexts.values())
        if (selected({ target }, context))
          row.realms.push(await evaluateIn(current.call, restoreExpression(lease), context));
    } catch (e) {
      row.errors.push(e.message);
    } finally {
      current?.close();
    }
  }
  report.ok =
    report.targets.length > 0 &&
    report.targets.every(
      (r) =>
        !r.errors.length &&
        r.realms.length &&
        r.realms.every((c) => !c.conflicts?.length && c.bindingDeleted)
    );
  await save(o.output, JSON.stringify(report, null, 2) + "\n");
  console.log(JSON.stringify(report));
  return report.ok ? 0 : 2;
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const [command, ...args] = process.argv.slice(2),
      o = parseOptions(args);
    const allowed =
      command === "collect"
        ? ["endpoint", "target", "out", "config", "seconds", "navigate"]
        : command === "targets"
          ? ["endpoint", "output"]
          : command === "cleanup"
            ? ["lease", "output"]
            : [];
    if (Object.keys(o).some((k) => !allowed.includes(k))) throw Error("Unknown option");
    process.exitCode =
      command === "collect"
        ? await collect(o)
        : command === "targets"
          ? await inventory(o)
          : command === "cleanup"
            ? await recover(o)
            : (() => {
                throw Error("Use targets, collect or cleanup");
              })();
  } catch (e) {
    console.error(e.message);
    process.exitCode = 2;
  }
}
