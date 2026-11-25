import fs from "node:fs/promises";
import { createCDP, parseOptions, save } from "./cdp_client.mjs";

async function main() {
  const options = parseOptions(process.argv.slice(2));
  const source = await fs.readFile(
    new URL("../assets/collect_environment.js", import.meta.url),
    "utf8"
  );
  if (options["write-probe"]) {
    await save(options["write-probe"], `(${source})(false)\n`);
    process.stdout.write(JSON.stringify({ ok: true, output: options["write-probe"] }) + "\n");
    return;
  }
  if (!options.target || !options.output) throw Error("--target and --output are required");
  if (options["include-state"] && !["true", "false"].includes(options["include-state"]))
    throw Error("--include-state true|false");
  const state = options["include-state"] === "true";
  const { get, connect, endpoint } = createCDP(
    options.endpoint,
    Number(options["timeout-ms"] ?? 15000)
  );
  const targets = await get("/json/list");
  const target = targets.find((t) => t.id === options.target && t.type === "page");
  if (!target?.webSocketDebuggerUrl) throw Error("Select an exact page target from CDP discovery");
  const client = await connect(target.webSocketDebuggerUrl, () => {});
  try {
    const initialFrame = (await client.call("Page.getFrameTree")).frameTree.frame;
    const response = await client.call("Runtime.evaluate", {
      expression: `(${source})(${state})`,
      returnByValue: true,
    });
    if (response.exceptionDetails) throw Error(JSON.stringify(response.exceptionDetails));
    const data = response.result.value;
    if (!data?.facts || !data?.descriptors)
      throw Error("Environment probe did not return its schema");
    data.binding = { endpoint: endpoint.origin, targetId: target.id };
    if (state) {
      // Cookies applicable to this page URL, preserving CDP domain/path/partition metadata.
      data.state.cookies = (await client.call("Network.getCookies", { urls: [data.url] })).cookies;
      data.state.cookieScope =
        "cookies applicable to captured page URL; not a complete browser cookie jar";
    }
    const identity = await client.call("Runtime.evaluate", {
      expression: "location.href",
      returnByValue: true,
    });
    const finalFrame = (await client.call("Page.getFrameTree")).frameTree.frame;
    if (identity.result.value !== data.url || initialFrame.loaderId !== finalFrame.loaderId)
      throw Error("Page navigated during collection; capture again");
    data.binding.loaderId = finalFrame.loaderId;
    await save(options.output, JSON.stringify(data, null, 2) + "\n");
    process.stdout.write(
      JSON.stringify({
        ok: true,
        output: options.output,
        targetId: target.id,
        includedState: state,
        probeErrors: data.errors.length,
      }) + "\n"
    );
  } finally {
    client.close();
  }
}
main().catch((error) => {
  process.stderr.write(JSON.stringify({ ok: false, error: error.message }) + "\n");
  process.exitCode = 1;
});
