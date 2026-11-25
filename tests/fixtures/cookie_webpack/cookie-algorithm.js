globalThis.cookieSign = function (seed) {
  let n = 2166136261;
  for (const c of seed) n = Math.imul(n ^ c.charCodeAt(0), 16777619);
  return "v1." + seed + "." + ((n ^ 7) >>> 0);
};
