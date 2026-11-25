import { sign } from "./sign";
export async function signAsync(text) {
  const { factor } = await import(/* webpackChunkName: "lazy" */ "./lazy");
  return sign(text) * factor;
}
