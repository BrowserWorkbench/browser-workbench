function workbenchWebpack(packets, config) {
  "use strict";
  if (Object.hasOwn(globalThis, "__workbenchWebpack"))
    throw Error("Workbench Webpack runtime already exists");
  const factories = Object.create(null),
    cache = Object.create(null),
    loaded = new Set(),
    loading = new Set(),
    trace = [];
  let dropped = 0;
  const record = (row) => {
    if (trace.length < 2000) trace.push(row);
    else dropped++;
  };
  function require(id) {
    id = String(id);
    if (Object.hasOwn(cache, id)) return cache[id].exports;
    if (!Object.hasOwn(factories, id)) throw Error("Unloaded or uncaptured Webpack module: " + id);
    const module = { id, loaded: false, exports: {} };
    cache[id] = module;
    record({ kind: "module-start", id });
    try {
      factories[id].call(module.exports, module, module.exports, require);
      module.loaded = true;
      record({ kind: "module-end", id });
      return module.exports;
    } catch (e) {
      delete cache[id];
      record({ kind: "module-throw", id });
      throw e;
    }
  }
  require.o = (obj, name) => Object.prototype.hasOwnProperty.call(obj, name);
  require.d = (exports, definition, getter) => {
    // Webpack 5 object getters and Webpack 4 (name, getter) forms.
    if (typeof definition === "string") definition = { [definition]: getter };
    for (const key of Object.keys(definition))
      if (!require.o(exports, key))
        Object.defineProperty(exports, key, { enumerable: true, get: definition[key] });
  };
  require.r = (exports) => {
    if (typeof Symbol !== "undefined" && Symbol.toStringTag)
      Object.defineProperty(exports, Symbol.toStringTag, { value: "Module" });
    Object.defineProperty(exports, "__esModule", { value: true });
  };
  require.n = (module) => {
    const getter = module && module.__esModule ? () => module.default : () => module;
    require.d(getter, { a: getter });
    return getter;
  };
  require.g = globalThis;
  require.p = config.publicPath;
  function load(chunk) {
    chunk = String(chunk);
    const matches = Object.entries(packets).filter(([, p]) => p.ids.includes(chunk));
    if (matches.length !== 1) throw Error("Missing or ambiguous captured chunk: " + chunk);
    const [id, packet] = matches[0];
    if (loaded.has(id)) return;
    if (loading.has(id)) throw Error("Recursive chunk runtime initialization: " + id);
    loading.add(id);
    record({ kind: "chunk-start", id, chunk });
    try {
      for (const [mid, factory] of Object.entries(packet.modules)) {
        if (Object.hasOwn(factories, mid) && factories[mid] !== factory)
          throw Error("Module replacement is not supported: " + mid);
        factories[mid] = factory;
      }
      if (packet.runtime) packet.runtime(require);
      loaded.add(id);
      record({ kind: "chunk-end", id, chunk });
    } finally {
      loading.delete(id);
    }
  }
  require.e = (id) => Promise.resolve().then(() => load(id));
  const controller = {
    require,
    trace,
    coverage: () => ({
      observed: [
        ...new Set(trace.filter((r) => r.kind === "module-end").map((r) => "module:" + r.id)),
      ],
      unknown: [],
      complete: dropped === 0,
    }),
    loss: () => dropped,
  };
  Object.defineProperty(globalThis, "__workbenchWebpack", {
    value: controller,
    configurable: true,
  });
  for (const id of config.initialChunks) load(id);
  for (const id of config.initialize) require(id);
  controller.entry = require(config.entry);
  return controller;
}
