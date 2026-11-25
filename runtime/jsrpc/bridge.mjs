// Original Browser Workbench code, MIT. The upstream JsRpc binary remains GPL-3.0.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { pathToFileURL } from "node:url";

const ROOT = process.env.WORKBENCH_RPC_DATA || "/data/rpc";
const CORE = "http://127.0.0.1:12080";
const CDP = "http://127.0.0.1:9222";
const LIMIT = 1024 * 1024;
export class RpcFault extends Error {
  constructor(code, message, status = 400) {
    super(message);
    this.code = code;
    this.status = status;
  }
}
export function failure(error) {
  return {
    ok: false,
    error: {
      code: error.code || "RpcError",
      message: String(error.message || error).slice(0, 1000),
    },
  };
}
export function actionName(name) {
  if (typeof name !== "string" || !/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(name))
    throw new RpcFault(
      "InvalidAction",
      "action names must start with a letter and contain at most 64 letters, digits, dots, dashes or underscores"
    );
  return name;
}
function equal(a, b) {
  const x = Buffer.from(a || ""),
    y = Buffer.from(b || "");
  return x.length === y.length && crypto.timingSafeEqual(x, y);
}
export function callToken(secret, client, name) {
  return crypto
    .createHmac("sha256", secret)
    .update(JSON.stringify([client, name]))
    .digest("base64url");
}
function writeJSON(file, data) {
  const temporary = file + "." + crypto.randomUUID() + ".tmp";
  fs.writeFileSync(temporary, JSON.stringify(data, null, 2) + "\n", { mode: 0o600 });
  fs.renameSync(temporary, file);
}
async function jsonFetch(url, options = {}, timeout = 5000) {
  const response = await fetch(url, { ...options, signal: AbortSignal.timeout(timeout) });
  if (!response.ok)
    throw new RpcFault(
      "UpstreamUnavailable",
      "RPC/browser service returned " + response.status,
      503
    );
  return response.json();
}
async function openSocket(url) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(url);
    const timer = setTimeout(() => {
      ws.close();
      reject(new RpcFault("ConnectionTimeout", "WebSocket connection timed out", 504));
    }, 5000);
    ws.addEventListener(
      "open",
      () => {
        clearTimeout(timer);
        resolve(ws);
      },
      { once: true }
    );
    ws.addEventListener(
      "error",
      () => {
        clearTimeout(timer);
        reject(new RpcFault("ConnectionFailed", "WebSocket connection failed", 503));
      },
      { once: true }
    );
  });
}
class CdpConnection {
  constructor(ws) {
    this.ws = ws;
    this.next = 0;
    this.pending = new Map();
    this.contexts = new Map();
    this.onInvalidate = () => {};
    ws.addEventListener("message", (event) => {
      let m;
      try {
        m = JSON.parse(event.data);
      } catch {
        return;
      }
      if (m.id) {
        const p = this.pending.get(m.id);
        if (p) {
          this.pending.delete(m.id);
          clearTimeout(p.timer);
          m.error ? p.reject(new RpcFault("CdpError", m.error.message, 409)) : p.resolve(m.result);
        }
      } else {
        if (m.method === "Runtime.executionContextCreated")
          this.contexts.set(m.params.context.uniqueId, m.params.context);
        if (m.method === "Runtime.executionContextDestroyed") {
          this.contexts.delete(m.params.executionContextUniqueId);
          this.onInvalidate(m.method, m.params);
        }
        if (m.method === "Runtime.executionContextsCleared") {
          this.contexts.clear();
          this.onInvalidate(m.method, m.params);
        }
        if (m.method === "Page.frameNavigated" || m.method === "Page.navigatedWithinDocument")
          this.onInvalidate(m.method, m.params);
      }
    });
    ws.addEventListener("close", () => {
      for (const p of this.pending.values()) {
        clearTimeout(p.timer);
        p.reject(new RpcFault("PageDisconnected", "page connection closed", 409));
      }
      this.pending.clear();
      this.onInvalidate("closed", {});
    });
  }
  request(method, params = {}, timeout = 5000) {
    if (this.ws.readyState !== WebSocket.OPEN)
      return Promise.reject(new RpcFault("PageDisconnected", "page connection closed", 409));
    const id = ++this.next;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(
          new RpcFault(
            "CdpTimeout",
            "stopped waiting for the page; JavaScript may still be running",
            504
          )
        );
      }, timeout);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async evaluate(binding, expression, timeout = 5000) {
    const result = await this.request(
      "Runtime.evaluate",
      { expression, uniqueContextId: binding.context_id, returnByValue: true, awaitPromise: true },
      timeout
    );
    if (result.exceptionDetails)
      throw new RpcFault(
        "PageEvaluationError",
        result.exceptionDetails.exception?.description || result.exceptionDetails.text,
        409
      );
    return result.result?.value;
  }
  close() {
    this.ws.close();
  }
}

// The page receives only its own namespace and action code, never a management token.
export function invocationExpression(binding, action, params) {
  return `(async () => {
    const state = globalThis[Symbol.for(${JSON.stringify(binding.namespace)})];
    if (!state) return JSON.stringify({ok:false,error:{code:"BindingLost",message:"page binding is no longer present"}});
    try {
      const fn = state.actions[${JSON.stringify(action)}];
      if (typeof fn !== "function") throw new Error("registered action is missing");
      const value = await fn.call(state.actions, ${JSON.stringify(params)});
      return JSON.stringify({ok:true,result:value === undefined ? null : value,value_type:value === undefined ? "undefined" : "json"},
        (key, item) => { if (typeof item === "bigint" || typeof item === "function" || typeof item === "symbol" ||
          (typeof item === "number" && !Number.isFinite(item))) throw new TypeError("action result is not JSON-compatible"); return item; });
    } catch (error) {
      return JSON.stringify({ok:false,error:{code:"ActionError",message:String(error && error.message || error).slice(0,1000)}});
    }
  })()`;
}

export class Broker {
  constructor(root = ROOT) {
    this.root = root;
    this.access = JSON.parse(fs.readFileSync(path.join(root, "access.json"), "utf8"));
    this.bindings = new Map();
    this.attachQueue = Promise.resolve();
    try {
      for (const saved of JSON.parse(fs.readFileSync(path.join(root, "bindings.json"), "utf8")))
        this.bindings.set(saved.client_id, {
          ...saved,
          state: "stale",
          reason: "service restarted; attach explicitly",
        });
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
    }
    this.persist();
  }
  publicBinding(b) {
    const {
      client_id,
      target_id,
      frame_id,
      context_id,
      url,
      actions,
      state,
      reason,
      created_at,
      source_sha256,
    } = b;
    return {
      client_id,
      target_id,
      frame_id,
      context_id,
      url,
      actions,
      state,
      reason,
      created_at,
      source_sha256,
      transport: "cdp-bridge",
    };
  }
  persist() {
    writeJSON(
      path.join(this.root, "bindings.json"),
      [...this.bindings.values()].map((b) => this.publicBinding(b))
    );
  }
  clients() {
    return [...this.bindings.values()].map((b) => this.publicBinding(b));
  }
  async coreReady() {
    try {
      await jsonFetch(CORE + "/list", {}, 1500);
      return true;
    } catch {
      return false;
    }
  }
  async status() {
    return {
      ok: true,
      version: process.env.WORKBENCH_JSRPC_VERSION || null,
      service: (await this.coreReady()) ? "running" : "unavailable",
      clients: this.clients(),
      data: this.root,
      transport: "cdp-bridge",
    };
  }
  async targets() {
    const targets = await jsonFetch(CDP + "/json/list");
    return {
      ok: true,
      targets: targets
        .filter((t) => t.type === "page" || t.type === "iframe")
        .map((t) => ({ target_id: t.id, type: t.type, title: t.title, url: t.url })),
    };
  }
  invalidate(b, reason) {
    if (b.state === "detached" || b.state === "stale") return;
    b.state = "stale";
    b.reason = reason;
    b.rpc?.close();
    b.cdp?.close();
    this.persist();
  }
  selected(id) {
    const b = this.bindings.get(id);
    if (!b || b.state !== "ready")
      throw new RpcFault(
        "BindingUnavailable",
        "select a ready client; refresh/navigation/restart requires explicit attach",
        409
      );
    return b;
  }
  serial(b, operation) {
    const result = (b.queue || Promise.resolve()).then(() => {
      this.selected(b.client_id);
      return operation();
    });
    b.queue = result.catch(() => {});
    return result;
  }
  attach(args) {
    const result = this.attachQueue.then(() => this.attachOne(args));
    this.attachQueue = result.catch(() => {});
    return result;
  }
  async attachOne({ target_id, frame_id }) {
    if (typeof target_id !== "string" || !target_id)
      throw new RpcFault("TargetRequired", "select an exact target_id");
    if (!(await this.coreReady())) throw new RpcFault("ServiceStopped", "start JsRpc first", 409);
    const targets = await jsonFetch(CDP + "/json/list");
    const target = targets.find((t) => t.id === target_id && ["page", "iframe"].includes(t.type));
    if (!target)
      throw new RpcFault("TargetMissing", "the selected browser target does not exist", 409);
    const url = new URL(target.webSocketDebuggerUrl);
    if (!["127.0.0.1", "localhost"].includes(url.hostname) || url.port !== "9222")
      throw new RpcFault("InvalidCdpEndpoint", "browser returned an unexpected CDP endpoint");
    const cdp = new CdpConnection(await openSocket(url.href));
    let b;
    try {
      await cdp.request("Page.enable");
      await cdp.request("Runtime.enable");
      const tree = await cdp.request("Page.getFrameTree");
      const frames = [];
      function visit(node) {
        frames.push(node.frame);
        for (const child of node.childFrames || []) visit(child);
      }
      visit(tree.frameTree);
      const frame = frames.find((f) => f.id === (frame_id || tree.frameTree.frame.id));
      const context = [...cdp.contexts.values()].find(
        (c) => c.auxData?.isDefault && c.auxData.frameId === frame?.id
      );
      if (!frame || !context?.uniqueId)
        throw new RpcFault(
          "ContextMissing",
          "frame has no default execution context in this CDP target; select its owning target",
          409
        );
      const existing = [...this.bindings.values()].find(
        (b) => b.state === "ready" && b.target_id === target_id && b.context_id === context.uniqueId
      );
      if (existing) {
        cdp.close();
        return { ok: true, reused: true, binding: this.publicBinding(existing) };
      }
      const client = "rpc-" + crypto.randomUUID();
      b = {
        client_id: client,
        target_id,
        frame_id: frame.id,
        context_id: context.uniqueId,
        url: frame.url,
        actions: [],
        state: "attaching",
        created_at: new Date().toISOString(),
        namespace: "BrowserWorkbench.JsRpc." + client,
        cdp,
      };
      await cdp.evaluate(
        b,
        `Object.defineProperty(globalThis, Symbol.for(${JSON.stringify(b.namespace)}),
        {value:{actions:Object.create(null)},configurable:true}); true`
      );
      cdp.onInvalidate = (method, p) => {
        if (
          method === "Runtime.executionContextDestroyed" &&
          p.executionContextUniqueId !== b.context_id &&
          p.executionContextId !== context.id
        )
          return;
        if (method === "Page.frameNavigated" && p.frame?.id !== b.frame_id) return;
        if (method === "Page.navigatedWithinDocument" && p.frameId !== b.frame_id) return;
        this.invalidate(b, "page context changed or disconnected");
      };
      this.bindings.set(client, b);
      const ws = await openSocket(
        "ws://127.0.0.1:12080/ws?" +
          new URLSearchParams({ group: this.access.group, clientId: client })
      );
      b.rpc = ws;
      ws.addEventListener("message", (event) => {
        this.message(b, event.data).catch(() => this.invalidate(b, "RPC delivery failed"));
      });
      ws.addEventListener("close", () => {
        if (b.state !== "detached") this.invalidate(b, "RPC service disconnected");
      });
      if (!cdp.contexts.has(b.context_id) || cdp.ws.readyState !== WebSocket.OPEN)
        throw new RpcFault("ContextChanged", "page changed during attachment", 409);
      b.state = "ready";
      this.reportActions(b);
      this.persist();
      return { ok: true, reused: false, binding: this.publicBinding(b) };
    } catch (error) {
      if (b) await this.detach(b.client_id);
      else cdp.close();
      throw error;
    }
  }
  reportActions(b) {
    if (b.rpc?.readyState === WebSocket.OPEN)
      b.rpc.send(
        JSON.stringify({
          action: "_registerActions",
          message_id: "",
          response_data: JSON.stringify(b.actions),
        })
      );
  }
  async register({ client_id, source }) {
    const b = this.selected(client_id);
    if (typeof source !== "string" || Buffer.byteLength(source) > LIMIT)
      throw new RpcFault("InvalidSource", "provide an action object expression, at most 1 MiB");
    return this.serial(b, async () => {
      const expression = `(() => {
        const state=globalThis[Symbol.for(${JSON.stringify(b.namespace)})];
        if(!state) throw new Error("page binding lost");
        const actions=(${source}
        );
        if(!actions || typeof actions!=="object" || Array.isArray(actions)) throw new Error("source must evaluate to an object of functions");
        const keys=Object.keys(actions);
        if(!keys.length || keys.some(k=>!/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(k) || typeof actions[k]!=="function"))
          throw new Error("invalid action name or value");
        state.actions=actions; return keys.sort();
      })()`;
      let names;
      try {
        names = await b.cdp.evaluate(b, expression);
      } catch (error) {
        if (error.code === "CdpTimeout")
          this.invalidate(b, "registration timed out; page execution may continue");
        throw error;
      }
      this.selected(client_id);
      b.actions = names;
      b.source_sha256 = crypto.createHash("sha256").update(source).digest("hex");
      fs.writeFileSync(path.join(this.root, "actions", client_id + ".js"), source, { mode: 0o600 });
      this.reportActions(b);
      this.persist();
      return { ok: true, binding: this.publicBinding(b) };
    });
  }
  async message(b, data) {
    const m = JSON.parse(data);
    if (m.registerId) return;
    if (!m.message_id || !m.action) return;
    let result;
    try {
      const p = JSON.parse(m.param);
      if (
        b.state !== "ready" ||
        !b.active ||
        b.active.id !== p.call_id ||
        b.active.name !== m.action
      )
        throw new RpcFault(
          "UnrequestedCall",
          "this bridge accepts only a matching authenticated request"
        );
      result = JSON.parse(
        await b.cdp.evaluate(b, invocationExpression(b, m.action, p.params), b.active.timeout)
      );
    } catch (error) {
      result = failure(error);
    }
    if (b.rpc?.readyState === WebSocket.OPEN)
      b.rpc.send(
        JSON.stringify({
          action: m.action,
          message_id: m.message_id,
          response_data: JSON.stringify(result),
        })
      );
  }
  async call({ client_id, name, params = {}, timeout = 15 }) {
    actionName(name);
    if (!Number.isFinite(timeout) || timeout < 1 || timeout > 25)
      throw new RpcFault("InvalidTimeout", "timeout must be 1–25 seconds");
    const b = this.selected(client_id);
    return this.serial(b, async () => {
      if (!b.actions.includes(name))
        throw new RpcFault("ActionMissing", "register this action before calling it", 409);
      const id = crypto.randomUUID(),
        started = Date.now();
      b.active = { id, name, timeout: timeout * 1000 };
      let result;
      try {
        const answer = await jsonFetch(
          CORE + "/go",
          {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: new URLSearchParams({
              group: this.access.group,
              clientId: client_id,
              action: name,
              param: JSON.stringify({ call_id: id, params }),
            }),
          },
          (timeout + 2) * 1000
        );
        if (answer.clientId !== client_id || answer.group !== this.access.group)
          throw new RpcFault("ResponseMismatch", "upstream replied for a different client");
        try {
          result = JSON.parse(answer.data);
        } catch {
          throw new RpcFault(
            "InvalidRpcResponse",
            "upstream did not return a result envelope; execution may still be running",
            504
          );
        }
        if (typeof result?.ok !== "boolean")
          throw new RpcFault("InvalidRpcResponse", "invalid result envelope");
      } catch (error) {
        result = failure(error);
        this.invalidate(b, "call delivery uncertain; explicit reattachment required");
      } finally {
        delete b.active;
      }
      if (result.error?.code === "CdpTimeout")
        this.invalidate(b, "call timed out; JavaScript may still be running");
      const record = {
        ...result,
        call_id: id,
        client_id,
        name,
        target_id: b.target_id,
        url: b.url,
        elapsed_ms: Date.now() - started,
        transport: "cdp-bridge",
        container_path: path.join(this.root, "results", id + ".json"),
      };
      writeJSON(record.container_path, record);
      return record;
    });
  }
  async detach(client_id) {
    const b = this.bindings.get(client_id);
    if (!b) throw new RpcFault("ClientMissing", "unknown client", 404);
    b.state = "detached";
    b.reason = "explicit detach";
    b.rpc?.close();
    try {
      if (b.cdp && b.namespace)
        await b.cdp.evaluate(
          b,
          `delete globalThis[Symbol.for(${JSON.stringify(b.namespace)})]`,
          1000
        );
    } catch {
      /* A navigated/closed page has already discarded its namespace. */
    }
    b.cdp?.close();
    this.persist();
    return { ok: true, binding: this.publicBinding(b) };
  }
  async detachAll() {
    await Promise.all(
      [...this.bindings.values()].filter((b) => b.cdp).map((b) => this.detach(b.client_id))
    );
    return { ok: true };
  }
}

async function bodyJSON(req) {
  if (!(req.headers["content-type"] || "").toLowerCase().startsWith("application/json"))
    throw new RpcFault("ContentType", "application/json is required", 415);
  let size = 0;
  const chunks = [];
  for await (const chunk of req) {
    size += chunk.length;
    if (size > LIMIT) throw new RpcFault("BodyTooLarge", "request exceeds 1 MiB", 413);
    chunks.push(chunk);
  }
  const value = JSON.parse(Buffer.concat(chunks).toString());
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new RpcFault("InvalidBody", "expected an object");
  return value;
}
export function createServer(broker) {
  return http.createServer(async (req, res) => {
    res.setHeader("Content-Type", "application/json; charset=utf-8");
    res.setHeader("Cache-Control", "no-store");
    try {
      const route = new URL(req.url, "http://localhost").pathname;
      const supplied = (req.headers.authorization || "").replace(/^Bearer /, "");
      const admin = equal(supplied, broker.access.token);
      if (!supplied || (!admin && !(route === "/call" && req.method === "POST")))
        throw new RpcFault("Unauthorized", "RPC credentials are required", 401);
      if (req.headers.origin && new URL(req.headers.origin).host !== req.headers.host)
        throw new RpcFault("OriginMismatch", "cross-origin control is not allowed", 403);
      let output;
      if (req.method === "GET" && admin) {
        if (route === "/status") output = await broker.status();
        else if (route === "/clients") output = { ok: true, clients: broker.clients() };
        else if (route === "/targets") output = await broker.targets();
      } else if (req.method === "POST") {
        const args = await bodyJSON(req);
        if (!admin && !equal(supplied, callToken(broker.access.token, args.client_id, args.name)))
          throw new RpcFault("Unauthorized", "token does not authorize this client/action", 401);
        if (route === "/call") output = await broker.call(args);
        else if (admin && route === "/attach") output = await broker.attach(args);
        else if (admin && route === "/register") output = await broker.register(args);
        else if (admin && route === "/detach") output = await broker.detach(args.client_id);
        else if (admin && route === "/detach-all") output = await broker.detachAll();
        else if (admin && route === "/export-credentials") {
          const b = broker.selected(args.client_id);
          actionName(args.name);
          if (!b.actions.includes(args.name))
            throw new RpcFault("ActionMissing", "action is not registered", 409);
          output = {
            ok: true,
            client_id: args.client_id,
            name: args.name,
            permission: "call-only",
            token: callToken(broker.access.token, args.client_id, args.name),
          };
        }
      }
      if (!output) throw new RpcFault("NotFound", "RPC endpoint does not exist", 404);
      res.end(JSON.stringify(output));
    } catch (error) {
      res.statusCode = error.status || 400;
      res.end(JSON.stringify(failure(error)));
    }
  });
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.umask(0o077);
  const broker = new Broker();
  const server = createServer(broker);
  server.requestTimeout = 10000;
  server.headersTimeout = 10000;
  server.listen(12081, "127.0.0.1", () => console.log("JsRpc function export ready on loopback"));
  const shutdown = async () => {
    server.close();
    await broker.detachAll();
    process.exit(0);
  };
  process.on("SIGTERM", shutdown);
  process.on("SIGINT", shutdown);
}
