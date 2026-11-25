import fs from "node:fs/promises";
import path from "node:path";
export async function save(file, text) {
  await fs.mkdir(path.dirname(path.resolve(file)), { recursive: true });
  await fs.writeFile(file, text, { flag: "wx", mode: 0o600 });
}
export function createCDP(endpointText, timeout = 10000) {
  const endpoint = new URL(endpointText);
  if (!Number.isFinite(timeout) || timeout <= 0) throw Error("Invalid timeout");
  if (
    !["http:", "https:"].includes(endpoint.protocol) ||
    !["127.0.0.1", "localhost", "[::1]"].includes(endpoint.hostname)
  )
    throw Error("Use a Workbench loopback endpoint or SSH tunnel");
  async function get(route) {
    const response = await fetch(new URL(route, endpoint), {
      signal: AbortSignal.timeout(timeout),
    });
    if (!response.ok) throw Error(`CDP discovery: HTTP ${response.status}`);
    return response.json();
  }
  async function connect(url, event) {
    const remote = new URL(url);
    if (!["ws:", "wss:"].includes(remote.protocol) || remote.host !== endpoint.host) {
      throw Error(
        "Discovery WebSocket points at a different host/port; check the tunnel or bridge"
      );
    }
    const ws = new WebSocket(url);
    let serial = 0;
    const pending = new Map();
    const fail = (error) => {
      for (const item of pending.values()) {
        clearTimeout(item.timer);
        item.reject(error);
      }
      pending.clear();
    };
    ws.addEventListener("message", ({ data }) => {
      const message = JSON.parse(data);
      if (message.id !== undefined) {
        const item = pending.get(message.id);
        if (!item) return;
        clearTimeout(item.timer);
        pending.delete(message.id);
        if (message.error) item.reject(Error(JSON.stringify(message.error)));
        else item.resolve(message.result);
      } else event(message);
    });
    ws.addEventListener("close", () => fail(Error("CDP disconnected")));
    ws.addEventListener("error", () => fail(Error("CDP WebSocket error")));
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        ws.close();
        reject(Error("CDP connect timeout"));
      }, timeout);
      ws.addEventListener(
        "open",
        () => {
          clearTimeout(timer);
          resolve();
        },
        { once: true }
      );
      ws.addEventListener(
        "error",
        () => {
          clearTimeout(timer);
          reject(Error("CDP connect failed"));
        },
        { once: true }
      );
    });
    return {
      call(method, params = {}, sessionId) {
        return new Promise((resolve, reject) => {
          const id = ++serial;
          const timer = setTimeout(() => {
            pending.delete(id);
            reject(Error(`${method} timed out`));
          }, timeout);
          pending.set(id, { resolve, reject, timer });
          ws.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
        });
      },
      close() {
        ws.close();
      },
    };
  }

  return { get, connect, endpoint };
}
export function parseOptions(args) {
  const options = {};
  for (let i = 0; i < args.length; i += 2) {
    if (!args[i]?.startsWith("--") || args[i + 1] === undefined)
      throw Error("Expected --key value arguments");
    if (Object.hasOwn(options, args[i].slice(2))) throw Error("Duplicate option: " + args[i]);
    options[args[i].slice(2)] = args[i + 1];
  }
  return options;
}
