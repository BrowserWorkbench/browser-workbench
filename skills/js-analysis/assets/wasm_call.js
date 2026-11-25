(function observeWasmCall(config) {
  "use strict";
  const own = Object.getOwnPropertyDescriptor,
    apply = Reflect.apply;
  function resolve(parts) {
    let current = globalThis;
    for (const part of parts) {
      const d = own(current, part);
      if (!d || !("value" in d)) throw Error("Path missing or accessor: " + part);
      current = d.value;
    }
    return current;
  }
  const instance = resolve(config.instancePath);
  // Use the native getter: exports are immutable, so do not replace them with proxy facades.
  const exports = apply(own(WebAssembly.Instance.prototype, "exports").get, instance, []);
  const fn = own(exports, config.export)?.value;
  if (typeof fn !== "function") throw Error("Selected export is not a function");
  function decode(value) {
    if (typeof value === "number") return value;
    if (value.type === "i64") return BigInt(value.value);
    return { NaN: NaN, Infinity: Infinity, "-Infinity": -Infinity, "-0": -0 }[value.value];
  }
  function encode(value) {
    if (typeof value === "number")
      return Number.isFinite(value) && !Object.is(value, -0)
        ? value
        : { type: "number", value: Object.is(value, -0) ? "-0" : String(value) };
    if (typeof value === "bigint") return { type: "i64", value: String(value) };
    if (Array.isArray(value)) return value.map(encode);
    if (value === undefined) return { type: "undefined" };
    if (value === null) return null;
    return { type: typeof value, omitted: "externref/funcref identity not serialized" };
  }
  const memories = config.memory.map((spec) => ({
    spec,
    memory: spec.path ? resolve(spec.path) : own(exports, spec.export)?.value,
  }));
  function snapshot() {
    return memories.map(({ spec, memory }) => {
      const buffer = apply(own(WebAssembly.Memory.prototype, "buffer").get, memory, []);
      const shared =
        typeof SharedArrayBuffer !== "undefined" && buffer instanceof SharedArrayBuffer;
      if (shared && !config.allowShared)
        throw Error("Shared memory requires allowShared and external synchronization");
      if (spec.offset + spec.length > buffer.byteLength) throw Error("Memory window out of bounds");
      // Acquire a fresh buffer/view each time; memory.grow can detach the previous one.
      const bytes = new Uint8Array(buffer, spec.offset, spec.length);
      return {
        ...spec,
        byteLength: buffer.byteLength,
        shared,
        coherent: !shared,
        hex: Array.from(bytes, (n) => n.toString(16).padStart(2, "0")).join(""),
      };
    });
  }
  const args = config.args.map(decode),
    before = snapshot();
  let value, thrown;
  try {
    value = encode(apply(fn, undefined, args));
  } catch (e) {
    thrown = {
      name: typeof e?.name === "string" ? e.name : "Error",
      message: String(e?.message ?? e).slice(0, 2048),
    };
  }
  let after, memoryError;
  try {
    after = snapshot();
  } catch (e) {
    memoryError = e.message;
  }
  return {
    input: { instancePath: config.instancePath, export: config.export, args: config.args },
    before,
    after,
    memoryError,
    status: thrown ? "threw" : "returned",
    value,
    thrown,
    checkpoints: [
      { name: "wasm-result", value: thrown ? { thrown } : value },
      { name: "memory-after", value: after ?? { error: memoryError } },
    ],
    coverage: { observed: ["export:" + config.export], unknown: [], complete: !memoryError },
    boundary:
      "Explicit single export invocation; changes target state. Not observation of a past business call.",
  };
});
