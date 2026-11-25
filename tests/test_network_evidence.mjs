import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import { networkEvidence } from "../skills/js-analysis/scripts/network_evidence.mjs";
const start = (n, id, url = "https://example.test/") =>
  n.event({
    method: "Network.requestWillBeSent",
    params: { requestId: id, request: { url }, type: "Document", loaderId: "l" },
  });
const finish = (n, id) =>
  n.event({
    method: "Network.loadingFinished",
    params: { requestId: id, encodedDataLength: 3, timestamp: 1 },
  });
test("body evidence preserves binary bytes and decoded text representation", async () => {
  const out = await fs.mkdtemp(os.tmpdir() + "/bw-network-");
  try {
    const n = networkEvidence(out);
    n.bind({
      call: async (m, p) =>
        p.requestId === "binary"
          ? { body: "AP8B", base64Encoded: true }
          : { body: "中文", base64Encoded: false },
    });
    start(n, "binary");
    finish(n, "binary");
    start(n, "text");
    finish(n, "text");
    const r = await n.finish();
    assert.equal(r.errors.length, 0);
    assert.deepEqual(
      [...(await fs.readFile(out + "/" + r.bodies.find((b) => b.requestId === "binary").file))],
      [0, 255, 1]
    );
    assert.equal(r.bodies.find((b) => b.requestId === "text").byteLength, 6);
  } finally {
    await fs.rm(out, { recursive: true, force: true });
  }
});
test("request ID advancing while body is read cannot label later bytes as earlier hop", async () => {
  const out = await fs.mkdtemp(os.tmpdir() + "/bw-network-");
  try {
    let resolve;
    const n = networkEvidence(out);
    n.bind({ call: () => new Promise((r) => (resolve = r)) });
    start(n, "r");
    finish(n, "r");
    start(n, "r", "https://example.test/next");
    resolve({ body: "new" });
    const r = await n.finish();
    assert.equal(r.bodies.length, 0);
    assert.match(r.errors[0].reason, /advanced/);
  } finally {
    await fs.rm(out, { recursive: true, force: true });
  }
});
test("oversized responses and body limits are explicit; finish stops new work", async () => {
  const out = await fs.mkdtemp(os.tmpdir() + "/bw-network-");
  try {
    let calls = 0;
    const n = networkEvidence(out);
    n.bind({
      call: async () => {
        calls++;
        return { body: "x" };
      },
    });
    start(n, "big");
    n.event({
      method: "Network.loadingFinished",
      params: { requestId: "big", encodedDataLength: 3 * 1024 * 1024 },
    });
    const r = await n.finish();
    assert.equal(calls, 0);
    assert.equal(r.errors[0].reason, "encoded-body-size-limit");
    start(n, "late");
    finish(n, "late");
    assert.equal(calls, 0);
  } finally {
    await fs.rm(out, { recursive: true, force: true });
  }
});
