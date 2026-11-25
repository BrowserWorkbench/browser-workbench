/* Explicit probe: no persistent hooks, no network, no browser globals installed. */
(function collectWorkbenchEnvironment(includeState = false) {
  const errors = [];
  function read(path, fn) {
    try {
      const value = fn();
      if (value === undefined) return { unavailable: "undefined" };
      return value;
    } catch (error) {
      errors.push({ path, error: String(error) });
      return { unavailable: "error" };
    }
  }
  function fields(root, object, names) {
    const result = {};
    for (const name of names) result[name] = read(root + "." + name, () => object[name]);
    return result;
  }
  function descriptor(object, key) {
    let owner = object,
      depth = 0;
    while (owner && depth < 12) {
      const d = Object.getOwnPropertyDescriptor(owner, key);
      if (d)
        return {
          ownerDepth: depth,
          configurable: d.configurable,
          enumerable: d.enumerable,
          kind: "value" in d ? "data" : "accessor",
          writable: d.writable ?? null,
          getter: d.get ? Function.prototype.toString.call(d.get) : null,
          setter: d.set ? Function.prototype.toString.call(d.set) : null,
          valueType: "value" in d ? typeof d.value : null,
        };
      owner = Object.getPrototypeOf(owner);
      depth++;
    }
    return { unavailable: "missing descriptor" };
  }
  const facts = {
    navigator: fields("navigator", navigator, [
      "userAgent",
      "appVersion",
      "platform",
      "vendor",
      "language",
      "languages",
      "hardwareConcurrency",
      "deviceMemory",
      "maxTouchPoints",
      "webdriver",
      "cookieEnabled",
    ]),
    screen: fields("screen", screen, [
      "width",
      "height",
      "availWidth",
      "availHeight",
      "colorDepth",
      "pixelDepth",
    ]),
    window: fields("window", window, [
      "innerWidth",
      "innerHeight",
      "outerWidth",
      "outerHeight",
      "devicePixelRatio",
      "isSecureContext",
    ]),
    document: fields("document", document, ["compatMode", "characterSet", "visibilityState"]),
    timezone: read("timezone", () => Intl.DateTimeFormat().resolvedOptions().timeZone),
    plugins: read("navigator.plugins", () =>
      Array.from(navigator.plugins, (p) => ({
        name: p.name,
        filename: p.filename,
        mimeTypes: Array.from(p, (m) => ({ type: m.type, suffixes: m.suffixes })),
      }))
    ),
    userAgentData: read("navigator.userAgentData", () =>
      navigator.userAgentData
        ? {
            brands: Array.from(navigator.userAgentData.brands, (b) => ({
              brand: b.brand,
              version: b.version,
            })),
            mobile: navigator.userAgentData.mobile,
            platform: navigator.userAgentData.platform,
          }
        : undefined
    ),
    canvas: read("canvas", () => {
      const canvas = document.createElement("canvas");
      canvas.width = 220;
      canvas.height = 50;
      const ctx = canvas.getContext("2d");
      if (!ctx) return { unavailable: "2d context" };
      ctx.font = "14px sans-serif";
      ctx.fillStyle = "#126";
      ctx.fillText("Workbench 中文 😀", 4, 24);
      return {
        dataURL: canvas.toDataURL(),
        measuredWidth: ctx.measureText("Workbench 中文 😀").width,
      };
    }),
    webgl: read("webgl", () => {
      // A different canvas is necessary after selecting a 2D context.
      const canvas = document.createElement("canvas");
      const gl = canvas.getContext("webgl");
      if (!gl) return { unavailable: "webgl context" };
      const debug = gl.getExtension("WEBGL_debug_renderer_info");
      const data = {
        vendor: gl.getParameter(gl.VENDOR),
        renderer: gl.getParameter(gl.RENDERER),
        version: gl.getParameter(gl.VERSION),
        unmaskedVendor: debug ? gl.getParameter(debug.UNMASKED_VENDOR_WEBGL) : null,
        unmaskedRenderer: debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : null,
      };
      gl.getExtension("WEBGL_lose_context")?.loseContext();
      return data;
    }),
  };
  const descriptors = {};
  for (const [name, object, keys] of [
    ["navigator", navigator, ["userAgent", "webdriver", "plugins"]],
    ["document", document, ["cookie", "all"]],
    ["window", window, ["localStorage", "fetch"]],
  ]) {
    for (const key of keys)
      descriptors[name + "." + key] = read("descriptor." + name + "." + key, () =>
        descriptor(object, key)
      );
  }
  const result = {
    schema: 1,
    collectedAt: new Date().toISOString(),
    url: location.href,
    origin: location.origin,
    facts,
    descriptors,
    errors,
    scope: "current document; selected surfaces only",
  };
  if (includeState) {
    function storage(kind) {
      return read(kind, () => {
        const store = window[kind],
          out = Object.create(null);
        for (let i = 0; i < store.length; i++) {
          const key = store.key(i);
          out[key] = store.getItem(key);
        }
        return out;
      });
    }
    result.state = {
      origin: location.origin,
      url: location.href,
      timing: "capture-time",
      documentCookie: read("document.cookie", () => document.cookie),
      localStorage: storage("localStorage"),
      sessionStorage: storage("sessionStorage"),
    };
  }
  return result;
});
