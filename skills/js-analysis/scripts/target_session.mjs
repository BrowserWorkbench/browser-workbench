import { createCDP } from "./cdp_client.mjs";

// Browser endpoint is required for worker targets absent from /json/list.
export async function openBrowser(endpoint, event, timeout = 6000) {
  const cdp = createCDP(endpoint, timeout);
  const version = await cdp.get("/json/version");
  const client = await cdp.connect(version.webSocketDebuggerUrl, event);
  return { client, version };
}
export async function openTarget(endpoint, targetId, event = () => {}) {
  const { client, version } = await openBrowser(endpoint, event);
  try {
    const { targetInfos } = await client.call("Target.getTargets");
    const target = targetInfos.find((t) => t.targetId === targetId);
    if (!target) throw Error("Exact existing target ID required");
    const { sessionId } = await client.call("Target.attachToTarget", { targetId, flatten: true });
    return {
      client,
      target,
      version,
      sessionId,
      call: (method, params) => client.call(method, params, sessionId),
      close: () => client.close(),
    };
  } catch (e) {
    client.close();
    throw e;
  }
}
export async function evaluateIn(call, expression, context, timeout = 2000) {
  const result = await call("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: false,
    timeout,
    ...(context?.uniqueId
      ? { uniqueContextId: context.uniqueId }
      : context?.id !== undefined
        ? { contextId: context.id }
        : {}),
  });
  if (result.exceptionDetails) throw Error(JSON.stringify(result.exceptionDetails).slice(0, 1600));
  return result.result.value;
}
