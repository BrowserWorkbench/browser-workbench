(function installWorkbenchHooks(config) {
  "use strict";
  if (!config.allRealms && globalThis !== globalThis.top) return { skipped: "subframe" };
  const O = Object,
    R = Reflect,
    stringify = JSON.stringify.bind(JSON),
    parse = JSON.parse.bind(JSON);
  const apply = R.apply,
    own = O.getOwnPropertyDescriptor,
    define = O.defineProperty;
  const now = Date.now.bind(Date),
    NativeError = Error;
  const guard = "__browserWorkbenchHookOwner_v1";
  if (now() >= config.expiresAt) return { skipped: "expired" };
  if (own(globalThis, guard)) throw new NativeError("Another Workbench hook owns this realm");
  // Some browser builds don't carry Runtime bindings into a new document.
  // Install before business scripts anyway; attach the new context and flush later.
  let send = globalThis[config.binding];
  const pending = [];
  let active = true,
    seen = 0,
    dropped = 0,
    failed = 0,
    serial = 0,
    timer,
    cancelTimer;
  const patches = [],
    listeners = [],
    installed = [],
    skipped = [];
  const objectIds = new WeakMap();
  let nextObject = 0;
  function identity(value) {
    if ((typeof value !== "object" || value === null) && typeof value !== "function") return null;
    if (!objectIds.has(value)) objectIds.set(value, ++nextObject);
    return objectIds.get(value);
  }
  const realm = config.runId + ":" + now() + ":" + Math.random().toString(16).slice(2);
  const bounded = (value) =>
    value.length > config.maxString
      ? {
          type: "string",
          text: value.slice(0, config.maxString),
          length: value.length,
          truncated: true,
        }
      : value;
  function preview(value, depth = 0, visited = new Set()) {
    try {
      if (value === null || typeof value === "boolean") return value;
      if (typeof value === "string") return bounded(value);
      if (typeof value === "number")
        return Number.isFinite(value) && !O.is(value, -0)
          ? value
          : { type: "number", value: O.is(value, -0) ? "-0" : String(value) };
      if (typeof value === "bigint") return { type: "bigint", value: bounded(String(value)) };
      if (typeof value !== "object") return { type: typeof value };
      if (visited.has(value)) return { type: "reference", omitted: "cycle" };
      if (ArrayBuffer.isView(value) || value instanceof ArrayBuffer) {
        const bytes = ArrayBuffer.isView(value)
          ? new Uint8Array(value.buffer, value.byteOffset, value.byteLength)
          : new Uint8Array(value);
        const hex = Array.from(bytes.subarray(0, config.maxBytes), (n) =>
          n.toString(16).padStart(2, "0")
        ).join("");
        return {
          type: "bytes",
          byteLength: bytes.byteLength,
          hex,
          truncated: bytes.byteLength > config.maxBytes,
        };
      }
      const proto = O.getPrototypeOf(value);
      if (value instanceof NativeError) {
        const fields = ["name", "message", "stack"]
          .map((k) => [k, own(value, k)])
          .filter(([, d]) => d && "value" in d);
        return {
          type: "error",
          id: identity(value),
          fields: fields.map(([k, d]) => [
            k,
            typeof d.value === "string" ? bounded(d.value) : { omitted: "non-string" },
          ]),
        };
      }
      if (depth >= 2 || (!Array.isArray(value) && proto !== O.prototype && proto !== null))
        return { type: "object", id: identity(value), omitted: "opaque-or-depth" };
      visited.add(value);
      // Only data descriptors: do not call getters, toJSON, or consume body streams.
      const keys = R.ownKeys(value),
        fields = [];
      for (const key of keys.slice(0, 12)) {
        if (typeof key !== "string") continue;
        const d = own(value, key);
        fields.push([
          bounded(key),
          d && "value" in d ? preview(d.value, depth + 1, visited) : { omitted: "accessor" },
        ]);
      }
      return {
        type: Array.isArray(value) ? "array" : "object",
        fields,
        truncated: keys.length > 12,
      };
    } catch {
      return { omitted: "inspection-failed" };
    }
  }
  function emit(data, control = false) {
    if (!active) return;
    if (!control && ++seen > config.maxEvents) {
      dropped++;
      if (dropped === 1) emit({ kind: "overflow", limit: config.maxEvents }, true);
      return;
    }
    try {
      const row = { runId: config.runId, realm, seq: ++serial, at: now(), ...data };
      let text = stringify(row);
      if (text.length > 32768)
        text = stringify({
          runId: config.runId,
          realm,
          seq: serial,
          at: now(),
          kind: "oversized",
          originalKind: data.kind,
        });
      if (typeof send === "function") send(text);
      else pending.push(text);
    } catch {
      failed++;
    }
  }
  function flush() {
    if (!active) return { active, pending: pending.length };
    scheduleExpiry();
    const binding = globalThis[config.binding];
    if (typeof binding === "function") {
      send = binding;
      while (pending.length) {
        try {
          send(pending.shift());
        } catch {
          failed++;
        }
      }
    }
    return {
      active,
      transport: typeof send === "function" ? "binding" : "buffer",
      pending: pending.length,
    };
  }
  function restore() {
    flush();
    active = false;
    if (cancelTimer) apply(cancelTimer, globalThis, [timer]);
    const restored = [],
      conflicts = [];
    for (const [name, listener, remove, owner = globalThis] of listeners) {
      try {
        apply(remove, owner, [name, listener, false]);
        restored.push("window." + name);
      } catch {
        conflicts.push("window." + name);
      }
    }
    for (const p of patches.slice().reverse()) {
      try {
        const d = own(p.owner, p.key);
        if (!d || d[p.slot] !== p.wrapper) {
          conflicts.push(p.name);
          continue;
        }
        // Retain unrelated descriptor edits (e.g. a later cookie getter hook).
        define(p.owner, p.key, { ...d, [p.slot]: p.original[p.slot] });
        restored.push(p.name);
      } catch {
        conflicts.push(p.name);
      }
    }
    for (const key of [config.key, guard]) {
      if (own(globalThis, key)?.value === controller) {
        try {
          if (!delete globalThis[key]) conflicts.push(key);
        } catch {
          conflicts.push(key);
        }
      } else conflicts.push(key);
    }
    const pendingLost = pending.length;
    pending.length = 0;
    return {
      realm,
      restored,
      conflicts,
      seen,
      dropped,
      failed,
      pendingLost,
      installed,
      skipped,
      active,
    };
  }
  function hook(owner, key, name, slot = "value", methodProxy = false) {
    try {
      const original = owner && own(owner, key),
        fn = original?.[slot];
      if (typeof fn !== "function") {
        skipped.push({ name, reason: "unavailable" });
        return;
      }
      const invoke = function (...args) {
        if (active && now() >= config.expiresAt) restore();
        if (!active) return apply(fn, this, args);
        const callId = ++callSerial;
        let stack;
        try {
          stack = String(new NativeError().stack).slice(0, 4096);
        } catch {
          stack = null;
        }
        let documentURL;
        if (name === "document.cookie")
          try {
            documentURL = globalThis.location.href;
          } catch {}
        emit({
          kind: "call",
          name,
          callId,
          receiver: identity(this),
          args: args.slice(0, 12).map((v) => preview(v)),
          argsTruncated: args.length > 12,
          stack,
          ...(documentURL ? { documentURL } : {}),
        });
        try {
          const result = apply(fn, this, args);
          emit({ kind: "return", name, callId, value: preview(result) });
          if (config.settlePromises && result instanceof Promise) {
            // Return the ORIGINAL promise. Observing rejection still changes handled status.
            try {
              apply(promiseThen, result, [
                (v) => emit({ kind: "resolve", name, callId, value: preview(v) }),
                (e) => emit({ kind: "reject", name, callId, value: preview(e) }),
              ]);
            } catch {}
          }
          return result;
        } catch (error) {
          emit({ kind: "throw", name, callId, value: preview(error) });
          throw error;
        }
      };
      // Proxy preserves method metadata and delegates construction without tracing it.
      const wrapper = methodProxy
        ? new Proxy(fn, {
            apply(target, self, args) {
              return apply(invoke, self, args);
            },
          })
        : invoke;
      define(owner, key, { ...original, [slot]: wrapper });
      patches.push({ owner, key, name, slot, wrapper, original });
      installed.push(name);
    } catch {
      skipped.push({ name, reason: "descriptor-not-writable" });
    }
  }
  function scheduleExpiry() {
    // A newly auto-attached worker may expose timers only after startup is released.
    if (
      timer === undefined &&
      typeof globalThis.setTimeout === "function" &&
      typeof globalThis.clearTimeout === "function"
    ) {
      cancelTimer = globalThis.clearTimeout;
      timer = apply(globalThis.setTimeout, globalThis, [
        restore,
        Math.max(1, config.expiresAt - now()),
      ]);
    }
  }
  function point(id, phase, producer) {
    if (!active) return false;
    if (now() >= config.expiresAt) {
      restore();
      return false;
    }
    if (seen >= config.maxEvents) {
      emit({ kind: "point" });
      return false;
    }
    try {
      const text = producer();
      if (typeof text !== "string" || text.length > 16384)
        throw new NativeError("Point must produce JSON text within 16384 characters");
      emit({ kind: "point", pointId: id, phase, value: parse(text) });
    } catch (error) {
      emit({ kind: "point-error", pointId: id, phase, error: preview(error) });
    }
    return false;
  }
  let callSerial = 0;
  const promiseThen = Promise.prototype.then;
  const controller = O.freeze({
    runId: config.runId,
    restore,
    flush,
    point,
    snapshot: () => ({
      realm,
      active,
      seen,
      dropped,
      failed,
      pending: pending.length,
      installed,
      skipped,
    }),
  });
  define(globalThis, guard, { value: controller, configurable: true });
  define(globalThis, config.key, { value: controller, configurable: true });
  try {
    for (const spec of config.functions || []) {
      let owner = globalThis;
      for (const key of spec.path.slice(0, -1)) {
        const d = owner && own(owner, key);
        owner =
          d && "value" in d && d.value !== null && ["object", "function"].includes(typeof d.value)
            ? d.value
            : null;
      }
      hook(owner, spec.path.at(-1), "function:" + spec.id, "value", true);
    }
    for (const surface of config.surfaces) {
      if (surface === "errors") {
        for (const name of ["error", "unhandledrejection"]) {
          const listener = (event) => {
            try {
              emit({
                kind: "page-error",
                name,
                value: preview(name === "error" ? event.error : event.reason),
                message: typeof event.message === "string" ? bounded(event.message) : null,
                filename: typeof event.filename === "string" ? bounded(event.filename) : null,
                line: typeof event.lineno === "number" ? event.lineno : null,
              });
            } catch {
              failed++;
            }
          };
          try {
            const remove = globalThis.removeEventListener;
            globalThis.addEventListener(name, listener, false);
            listeners.push([name, listener, remove]);
            installed.push("window." + name);
          } catch {
            skipped.push({ name: "window." + name, reason: "listener-unavailable" });
          }
        }
      }
      if (surface === "fetch") {
        let owner = globalThis;
        if (config.allRealms) while (owner && !own(owner, "fetch")) owner = O.getPrototypeOf(owner);
        hook(owner, "fetch", "fetch");
      }
      if (surface === "xhr")
        for (const name of ["open", "setRequestHeader", "send"])
          hook(globalThis.XMLHttpRequest?.prototype, name, "XHR." + name);
      if (surface === "cookie")
        hook(globalThis.Document?.prototype, "cookie", "document.cookie", "set");
      if (surface === "crypto") {
        hook(globalThis.Crypto?.prototype, "getRandomValues", "crypto.getRandomValues");
        for (const name of [
          "digest",
          "encrypt",
          "decrypt",
          "sign",
          "verify",
          "importKey",
          "deriveBits",
          "deriveKey",
        ])
          hook(globalThis.SubtleCrypto?.prototype, name, "crypto.subtle." + name);
      }
      if (surface === "websocket") hook(globalThis.WebSocket?.prototype, "send", "WebSocket.send");
      if (surface === "worker") {
        hook(globalThis.Worker?.prototype, "postMessage", "Worker.postMessage");
        hook(globalThis.MessagePort?.prototype, "postMessage", "MessagePort.postMessage");
        if (config.allRealms) {
          // Window.postMessage is inherited in browsers; worker postMessage is often own.
          if (typeof globalThis.document === "undefined") {
            let owner = globalThis;
            while (owner && !own(owner, "postMessage")) owner = O.getPrototypeOf(owner);
            hook(owner, "postMessage", "WorkerGlobalScope.postMessage");
          }
          const observedPorts = new WeakSet();
          let portCount = 0;
          const listener = (event) => {
            try {
              emit({
                kind: "message-received",
                name: event.type || "message",
                receiver: identity(event.currentTarget),
                value: preview(event.data),
                origin: bounded(event.origin || ""),
                ports: event.ports?.length || 0,
              });
              for (const port of event.ports || []) {
                if (observedPorts.has(port)) continue;
                if (portCount >= 32) {
                  emit({ kind: "overflow", limit: 32, scope: "message-ports" });
                  break;
                }
                observedPorts.add(port);
                portCount++;
                const remove = port.removeEventListener;
                port.addEventListener("message", listener, false);
                listeners.push(["message", listener, remove, port]);
              }
            } catch {
              failed++;
            }
          };
          try {
            const remove = globalThis.removeEventListener;
            globalThis.addEventListener("message", listener, false);
            listeners.push(["message", listener, remove]);
            installed.push("global.message");
            if (typeof globalThis.document === "undefined") {
              globalThis.addEventListener("connect", listener, false);
              listeners.push(["connect", listener, remove]);
              installed.push("global.connect");
            }
          } catch {
            skipped.push({ name: "global.message", reason: "listener-unavailable" });
          }
        }
      }
    }
    scheduleExpiry();
    emit(
      {
        kind: "installed",
        installed,
        skipped,
        initialTransport: typeof send === "function" ? "binding" : "buffer",
      },
      true
    );
    return controller.snapshot();
  } catch (error) {
    restore();
    throw error;
  }
});
