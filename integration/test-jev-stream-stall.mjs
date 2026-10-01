import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";

const router = process.argv[2];
if (!router) throw new Error("usage: node test-jev-stream-stall.mjs ROUTER_CHECKOUT");
const source = await readFile(join(router, "src/router.mjs"), "utf8");
assert.match(source, /maxPreludeMs: EMPTY_COMPLETION_PRELUDE_MS,[\s\S]{0,450}maxStreamStallMs: canonicalProviderId\(route\.provider\) === "grok-oauth"\s*\? GROK_STREAM_STALL_MS\s*: isJevRoute\(route\) \? 240_000 : EMPTY_COMPLETION_PRELUDE_MS,/);
const { EmptyCompletionGuard } = await import(pathToFileURL(join(router, "src/empty-completion-guard.mjs")));

const reasoning = 'event: response.reasoning_text.delta\ndata: {"type":"response.reasoning_text.delta","delta":"thinking"}\n\n';
const completed = 'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"done"}\n\nevent: response.completed\ndata: {"type":"response.completed","response":{"id":"r1","output":[]}}\n\n';

async function stalledGuard(stallMs, pauseMs) {
  const guard = new EmptyCompletionGuard("text/event-stream", {
    maxPreludeMs: 30,
    maxStreamStallMs: stallMs,
  });
  const chunks = [];
  const errors = [];
  guard.on("data", (chunk) => chunks.push(chunk.toString("utf8")));
  guard.on("error", (error) => errors.push(error));
  guard.write(reasoning);
  await delay(pauseMs);
  if (errors.length) return { chunks, errors, guard };
  guard.end(completed);
  await new Promise((resolve, reject) => {
    guard.once("end", resolve);
    guard.once("error", reject);
  });
  return { chunks, errors, guard };
}

// Scaled boundary checks: Jev survives a pause longer than the ordinary
// provider limit; that ordinary limit and a finite Jev limit remain active.
const jev = await stalledGuard(240, 80);
assert.equal(jev.errors.length, 0);
assert.match(jev.chunks.join(""), /response\.completed/);
const ordinary = await stalledGuard(30, 80);
assert.equal(ordinary.errors[0]?.code, "EMPTY_COMPLETION_PRELUDE_LIMIT");
const bounded = await stalledGuard(100, 140);
assert.equal(bounded.errors[0]?.code, "EMPTY_COMPLETION_PRELUDE_LIMIT");
console.log("PASS Jev stall bound is scoped, permits >30s-equivalent silence, and remains finite");
