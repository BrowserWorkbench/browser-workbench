/* Opt-in template. Load before the instrumented code; creates one named global.
 * Caller selects scalar state and serializes it explicitly, so no live VM objects
 * are retained or recursively traversed by this recorder. Not an automatic hook.
 */
function createWorkbenchTrace(limit = 2000, maxPayloadChars = 16384) {
  if (
    !Number.isSafeInteger(limit) ||
    limit < 1 ||
    limit > 100000 ||
    !Number.isSafeInteger(maxPayloadChars) ||
    maxPayloadChars < 1 ||
    maxPayloadChars > 1048576
  ) {
    throw new RangeError("Invalid trace limits");
  }
  const rows = [];
  let seen = 0,
    dropped = 0,
    invalid = 0,
    oversized = 0;
  return Object.freeze({
    record(name, jsonText) {
      const seq = seen++;
      if (rows.length >= limit) {
        dropped++;
        return false;
      }
      if (typeof name !== "string" || !name || name.length > 256 || typeof jsonText !== "string") {
        invalid++;
        return false;
      }
      if (jsonText.length > maxPayloadChars) {
        oversized++;
        return false;
      }
      try {
        JSON.parse(jsonText); // Validate now; store immutable text, not mutable objects.
        rows.push({ seq, name, jsonText });
        return true;
      } catch {
        invalid++;
        return false;
      }
    },
    snapshot() {
      return {
        limit,
        maxPayloadChars,
        seen,
        dropped,
        invalid,
        oversized,
        complete: dropped === 0 && invalid === 0 && oversized === 0,
        records: rows.map(({ seq, name, jsonText }) => ({
          seq,
          name,
          value: JSON.parse(jsonText),
        })),
      };
    },
  });
}
