import { state } from "./config";
export function sign(text) {
  let n = 2166136261;
  for (const c of text) {
    n = Math.imul(n ^ c.charCodeAt(0), 16777619);
  }
  return (n ^ state.salt) >>> 0;
}
