// Small original module: imported bump, memory write, grow, i64 identity, trap.
export function fixtureBytes() {
  const u = (n) => {
    const a = [];
    do {
      let b = n & 127;
      n >>>= 7;
      a.push(b | (n ? 128 : 0));
    } while (n);
    return a;
  };
  const str = (s) => [...u(s.length), ...Buffer.from(s)],
    vec = (rows) => [...u(rows.length), ...rows.flat()];
  const section = (id, data) => [id, ...u(data.length), ...data];
  const types = vec([
    [0x60, 1, 0x7f, 1, 0x7f],
    [0x60, 1, 0x7e, 1, 0x7e],
  ]);
  const imports = vec([[...str("env"), ...str("bump"), 0, 0]]);
  const exports = vec(
    [
      ["run", 0, 1],
      ["grow", 0, 2],
      ["identity64", 0, 3],
      ["trap", 0, 4],
      ["memory", 2, 0],
    ].map(([s, k, i]) => [...str(s), k, i])
  );
  const bodies = [
    [0, 0x41, 0, 0x20, 0, 0x36, 2, 0, 0x20, 0, 0x10, 0, 0x0b],
    [0, 0x20, 0, 0x40, 0, 0x0b],
    [0, 0x20, 0, 0x0b],
    [0, 0, 0x0b],
  ].map((b) => [...u(b.length), ...b]);
  return Buffer.from([
    0,
    97,
    115,
    109,
    1,
    0,
    0,
    0,
    ...section(1, types),
    ...section(2, imports),
    ...section(3, vec([[0], [0], [1], [0]])),
    ...section(5, vec([[1, 1, 3]])),
    ...section(7, exports),
    ...section(10, vec(bodies)),
  ]);
}
