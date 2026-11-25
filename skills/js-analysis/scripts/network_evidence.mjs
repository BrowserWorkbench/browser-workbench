import path from "node:path";
import { createHash } from "node:crypto";
import { save } from "./cdp_client.mjs";

// Optional body evidence for a bounded page capture. Never consumes page fetch streams.
export function networkEvidence(out) {
  const requests = new Map(),
    tasks = new Set(),
    bodies = [],
    errors = [],
    limits = { maxBodies: 64, maxBodyBytes: 2 * 1024 * 1024, maxTotalBytes: 16 * 1024 * 1024 };
  let started = 0,
    total = 0,
    client,
    accept = true;
  return {
    bind(value) {
      client = value;
    },
    event({ method, params: p = {} }) {
      if (method === "Network.requestWillBeSent") {
        const previous = requests.get(p.requestId);
        requests.set(p.requestId, {
          requestId: p.requestId,
          hop: previous ? previous.hop + 1 : 0,
          url: p.request.url,
          type: p.type,
          loaderId: p.loaderId,
        });
      }
      if (!accept || method !== "Network.loadingFinished") return;
      const item = requests.get(p.requestId);
      if (!item || !["Document", "Script", "XHR", "Fetch"].includes(item.type)) return;
      if (++started > limits.maxBodies) {
        if (started === limits.maxBodies + 1) errors.push({ reason: "body-count-limit" });
        return;
      }
      if (p.encodedDataLength > limits.maxBodyBytes) {
        errors.push({ ...item, reason: "encoded-body-size-limit" });
        return;
      }
      const task = (async () => {
        try {
          const r = await client.call("Network.getResponseBody", { requestId: p.requestId });
          if (typeof r.body !== "string" || r.body.length > limits.maxBodyBytes * 2)
            throw Error("Body unavailable or too large");
          const bytes = Buffer.from(r.body, r.base64Encoded ? "base64" : "utf8");
          if (bytes.length > limits.maxBodyBytes || total + bytes.length > limits.maxTotalBytes)
            throw Error("Body byte budget exceeded");
          if (requests.get(p.requestId) !== item)
            throw Error("Request ID advanced during body retrieval");
          total += bytes.length;
          const file =
            "bodies/" +
            String(bodies.length).padStart(4, "0") +
            "-" +
            createHash("sha256").update(bytes).digest("hex") +
            ".bin";
          // Reserve the row synchronously so concurrent requests have unique paths.
          const row = {
            ...item,
            file,
            sha256: createHash("sha256").update(bytes).digest("hex"),
            byteLength: bytes.length,
            representation: r.base64Encoded
              ? "CDP base64 bytes"
              : "CDP decoded text encoded as UTF-8",
            finishedTimestamp: p.timestamp,
          };
          bodies.push(row);
          await save(path.join(out, file), bytes);
        } catch (e) {
          errors.push({ ...item, reason: e.message });
        }
      })();
      tasks.add(task);
      task.finally(() => tasks.delete(task));
    },
    async finish() {
      accept = false;
      await Promise.all([...tasks]);
      return {
        schema: 1,
        bodies,
        errors,
        limits,
        totalBytes: total,
        scope:
          "selected response bodies on attached page target; redirects and uncaptured bodies remain explicit gaps",
      };
    },
  };
}
