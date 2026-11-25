import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import {
  actionName,
  Broker,
  invocationExpression,
  callToken,
  createServer,
} from "../runtime/jsrpc/bridge.mjs";

test("status reports the launcher version and keeps an unknown version null", async () => {
  const previous = process.env.WORKBENCH_JSRPC_VERSION;
  const broker = { coreReady: async () => true, clients: () => [], root: "/fixture" };
  try {
    for (const version of ["2.004", "2.005", "", undefined]) {
      if (version === undefined) delete process.env.WORKBENCH_JSRPC_VERSION;
      else process.env.WORKBENCH_JSRPC_VERSION = version;
      const status = await Broker.prototype.status.call(broker);
      assert.equal(status.version, version || null);
      assert.equal(status.service, "running");
    }
  } finally {
    if (previous === undefined) delete process.env.WORKBENCH_JSRPC_VERSION;
    else process.env.WORKBENCH_JSRPC_VERSION = previous;
  }
});

test("export envelopes preserve JSON types, await promises and preserve this", async () => {
  const actions = {
    base: () => 7,
    value: async function (p) {
      return { sum: this.base() + p.n, input: p };
    },
  };
  const context = vm.createContext({});
  context[Symbol.for("test-rpc")] = { actions };
  const result = JSON.parse(
    await vm.runInContext(
      invocationExpression({ namespace: "test-rpc" }, "value", { n: 35 }),
      context
    )
  );
  assert.equal(result.ok, true);
  assert.deepEqual(result.result, { sum: 42, input: { n: 35 } });
  for (const value of [42, false, null, "hello", undefined]) {
    actions.value = () => value;
    const answer = JSON.parse(
      await vm.runInContext(invocationExpression({ namespace: "test-rpc" }, "value", {}), context)
    );
    assert.equal(answer.ok, true);
    assert.equal(answer.result, value === undefined ? null : value);
    assert.equal(answer.value_type, value === undefined ? "undefined" : "json");
  }
});
test("action exceptions and unsupported results do not become successful responses", async () => {
  const context = vm.createContext({});
  const state = { actions: {} };
  context[Symbol.for("test-rpc")] = state;
  for (const fn of [
    () => 1n,
    () => NaN,
    () => {
      throw new Error("fixture error");
    },
    () => {
      const o = {};
      o.self = o;
      return o;
    },
  ]) {
    state.actions.value = fn;
    const answer = JSON.parse(
      await vm.runInContext(invocationExpression({ namespace: "test-rpc" }, "value", {}), context)
    );
    assert.equal(answer.ok, false);
    assert.equal(answer.error.code, "ActionError");
  }
  delete context[Symbol.for("test-rpc")];
  assert.equal(
    JSON.parse(
      await vm.runInContext(invocationExpression({ namespace: "test-rpc" }, "value", {}), context)
    ).error.code,
    "BindingLost"
  );
});
test("action-specific tokens cannot manage pages or invoke another action", async () => {
  let calls = 0;
  const broker = {
    access: { token: "management-fixture-secret" },
    status: async () => ({ ok: true, service: "running" }),
    call: async () => {
      calls++;
      return { ok: true, result: 42 };
    },
  };
  const server = createServer(broker);
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const base = "http://127.0.0.1:" + server.address().port;
  try {
    const token = callToken(broker.access.token, "rpc-one", "value");
    assert.notEqual(token, callToken(broker.access.token, "rpc-two", "value"));
    assert.equal((await fetch(base + "/status")).status, 401);
    assert.equal(
      (await fetch(base + "/status", { headers: { Authorization: "Bearer " + token } })).status,
      401
    );
    const request = (name, origin) =>
      fetch(base + "/call", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: "Bearer " + token,
          ...(origin ? { Origin: origin } : {}),
        },
        body: JSON.stringify({ client_id: "rpc-one", name, params: {} }),
      });
    assert.equal((await request("other")).status, 401);
    assert.equal((await request("value", "https://unrelated.example")).status, 403);
    assert.equal(calls, 0);
    assert.equal((await (await request("value")).json()).result, 42);
    assert.equal(calls, 1);
    assert.equal(
      (
        await fetch(base + "/execjs", {
          method: "POST",
          headers: {
            Authorization: "Bearer " + broker.access.token,
            "Content-Type": "application/json",
          },
          body: "{}",
        })
      ).status,
      404
    );
  } finally {
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
});
test("reserved and ambiguous action names are rejected", () => {
  for (const name of ["_execjs", "", "a/b", null, "a".repeat(65)])
    assert.throws(() => actionName(name));
  assert.equal(actionName("sdk.sign"), "sdk.sign");
});
