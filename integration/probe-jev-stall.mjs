import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";

const [routerFile, routerCheckout] = process.argv.slice(2);
if (!routerFile || !routerCheckout) {
  throw new Error("usage: node probe-jev-stall.mjs ROUTER_FILE ROUTER_CHECKOUT");
}
const source = await readFile(routerFile, "utf8");
const guarded = source.includes('isJevRoute(route) ? 240_000 : EMPTY_COMPLETION_PRELUDE_MS');
const baseline = source.includes('maxStreamStallMs: canonicalProviderId(route.provider) === "grok-oauth"\n                ? GROK_STREAM_STALL_MS\n                : EMPTY_COMPLETION_PRELUDE_MS,');
if (!guarded && !baseline) throw new Error("unrecognized Router stall branch");
const { EmptyCompletionGuard } = await import(pathToFileURL(join(routerCheckout, "src/empty-completion-guard.mjs")));
const guard = new EmptyCompletionGuard("text/event-stream", {
  maxPreludeMs: 30,
  maxStreamStallMs: guarded ? 240 : 30,
});
let failed = false;
guard.on("data", () => {});
guard.on("error", () => { failed = true; });
guard.write('event: response.reasoning_text.delta\ndata: {"type":"response.reasoning_text.delta","delta":"thinking"}\n\n');
await delay(80);
if (failed) {
  console.log("error=EMPTY_COMPLETION_PRELUDE_LIMIT terminal=absent");
  process.exitCode = 1;
} else {
  guard.end('event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"done"}\n\nevent: response.completed\ndata: {"type":"response.completed","response":{"id":"r1","output":[]}}\n\n');
  await new Promise((resolve) => guard.once("end", resolve));
  console.log("error=none terminal=response.completed");
}
