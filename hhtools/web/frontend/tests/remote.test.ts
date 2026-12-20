import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import test from "node:test";

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (!specifier.startsWith("@/")) return nextResolve(specifier, context);
    return nextResolve(new URL(`../src/${specifier.slice(2)}.ts`, import.meta.url).href, context);
  },
});

const { API, readSubmission, createClient, replayId } = await import("../src/features/remote/client.ts");

test("remote form emits only options for the selected kind", () => {
  const form = new FormData();
  for (const [key, value] of Object.entries({
    asset: "clip", iterations: "1500", num_envs: "2048", seed: "0", resume: "prev",
    checkpoint: "model", record: "on", options: '{"sampling":2}',
  })) form.set(key, value);
  function options(kind: string) {
    form.set("kind", kind);
    const spec = readSubmission(form);
    assert.equal(spec.kind, kind);
    assert.equal(spec.asset_id, "clip");
    return spec.options;
  }
  assert.deepEqual(options("inspect"), {});
  assert.deepEqual(options("prepare"), {});
  assert.deepEqual(options("retarget"), {});
  form.set("limit_frames", "26");
  assert.deepEqual(options("retarget"), { limit_frames: 26 });
  assert.deepEqual(options("train"), { iterations: 1500, num_envs: 2048, seed: 0, resume: "prev" });
  assert.deepEqual(options("evaluate"), { checkpoint: "model", seed: 0, record: true });
  assert.deepEqual(options("custom"), { sampling: 2 });
  form.set("options", "[]");
  assert.throws(() => options("custom"));
});

test("retarget offers frame limits only with the default, FRAX or Newton backend", () => {
  const form = new FormData();
  form.set("kind", "retarget");
  form.set("asset", "clip");
  form.set("limit_frames", "80");
  assert.deepEqual(readSubmission(form).options, { limit_frames: 80 });
  for (const backend of ["frax", "newton"]) {
    form.set("backend", backend);
    assert.deepEqual(readSubmission(form).options, { backend, limit_frames: 80 });
  }
  form.set("backend", "custom-solver");
  assert.deepEqual(readSubmission(form).options, { backend: "custom-solver" });
  form.set("kind", "prepare");
  assert.deepEqual(readSubmission(form).options, {});
});

test("an uncertain job retains its idempotency key until acknowledged", async () => {
  const keys: string[] = [];
  const client = createClient("cred", () => assert.fail(), async (url, init) => {
    assert.equal(url, API + "/jobs");
    assert.equal(init.method, "POST");
    assert.equal(init.cache, "no-store");
    assert.equal(init.redirect, "error");
    const headers = new Headers(init.headers);
    assert.equal(headers.get("Authorization"), "Bearer cred");
    keys.push(headers.get("Idempotency-Key")!);
    if (keys.length === 1) throw new Error("offline");
    return Response.json({ id: "run1" });
  });
  const job = { kind: "inspect", asset_id: "walk", options: {} };
  await assert.rejects(client.submit(job));
  await client.submit({ ...job, asset_id: "jump" });
  await client.submit(job);
  await client.submit(job);
  assert.match(keys[0], /^[a-f0-9-]{36}$/);
  assert.equal(keys[2], keys[0]);
  assert.notEqual(keys[0], keys[1]);
  assert.notEqual(keys[0], keys[3]);
  await assert.rejects(client.authorized("https://example.invalid/"));
  client.close();
});

test("sign-out cancels pending work and expiry invalidates a session", async () => {
  let expired = false;
  let pending: AbortSignal;
  const client = createClient("cred", () => { expired = true; }, async (_url, init) => {
    pending = init.signal;
    return Response.json({}, { status: 401 });
  });
  await assert.rejects(client.catalog());
  assert.equal(expired, true);
  assert.equal(pending!.aborted, false);
  client.close();
  assert.equal(pending!.aborted, true);
});

test("the server catalog controls artifact downloads and dynamic preview", async () => {
  let count = 0;
  const client = createClient("cred", () => assert.fail(), async (url) => {
    if (url === API + "/catalog") return Response.json({ downloads: ["motion.npz"], rtc: true, replay: true });
    count++;
    assert.equal(url, API + "/jobs/run1/artifacts/motion.npz");
    return new Response("abc");
  });
  const catalog = await client.catalog();
  const motion = { id: "motion.npz", size_bytes: 3, sha256: "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" };
  const job = { id: "run1", artifacts: [motion], status: "succeeded" };
  assert.equal(replayId(catalog, job), "job-run1");
  assert.equal(replayId({ ...catalog, rtc: false }, job), undefined);
  assert.equal(replayId({ ...catalog, replay: false }, job), undefined);
  assert.equal(replayId(catalog, { ...job, status: "running" }), undefined);
  await assert.rejects(client.download(job.id, { ...motion, id: "last.pt" }));
  assert.equal(count, 0);
  assert.equal((await client.download(job.id, motion)).size, 3);
  await assert.rejects(client.download(job.id, { ...motion, size_bytes: 999 }));
  await assert.rejects(client.download(job.id, { ...motion, sha256: "a".repeat(64) }));
  client.close();
});

test("training and replay forms reject incomplete or out-of-range parameters", () => {
  const form = new FormData();
  for (const [name, good, invalid] of [
    ["kind", "train", []],
    ["asset", "dance", ["", "../"]],
    ["iterations", "1500", ["", "NaN", "1.2", "0", "2147483648"]],
    ["num_envs", "2048", ["0", "1048577", "Infinity"]],
    ["seed", "0", ["", "-1", "2147483648"]],
    ["resume", "", [".hidden", "file/path"]],
  ] as const) {
    form.set(name, good);
    if (!invalid.length) continue;
    for (const bad of invalid) {
      form.set(name, bad);
      assert.throws(() => readSubmission(form), { name: "RangeError", message: name });
    }
    form.set(name, good);
  }
  assert.deepEqual(readSubmission(form).options, { iterations: 1500, num_envs: 2048, seed: 0 });
  form.set("kind", "evaluate");
  assert.throws(() => readSubmission(form), /checkpoint/);
  form.set("checkpoint", "best-1.pt");
  assert.equal(readSubmission(form).options.checkpoint, "best-1.pt");
  form.set("kind", "retarget");
  form.set("limit_frames", "-1");
  assert.throws(() => readSubmission(form), /limit_frames/);
  form.set("backend", "custom");
  assert.deepEqual(readSubmission(form).options, { backend: "custom" });
});

test("an in-flight WebRTC offer can still be released after sign-out", async () => {
  const signals: AbortSignal[] = [];
  const client = createClient("cred", () => assert.fail(), async (_, init) => {
    signals.push(init.signal);
    return Response.json({});
  });
  await client.authorized(API + "/rtc/offer", { method: "POST" });
  await client.authorized(API + "/jobs", { method: "POST" });
  client.close();
  await client.authorized(API + "/rtc/sessions/abc", { method: "DELETE", keepalive: true });
  await client.authorized(API + "/rtc/offer", { method: "POST" });
  assert.deepEqual(signals.map(signal => signal.aborted), [false, true, false, true]);
});
