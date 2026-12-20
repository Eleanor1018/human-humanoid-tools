import assert from "node:assert/strict";
import test from "node:test";
import { formatBytes, kindName, jobMatchesFilter } from "../src/features/remote/remoteUi.ts";
import type { RemoteJob } from "../src/features/remote/client.ts";

const zh = (_: string, text: string) => text;
const en = (text: string) => text;
const sample: RemoteJob = {
  id: "run1", asset_id: "Dance", kind: "retarget", status: "succeeded", worker_id: "NodeA",
  resource: "cpu:0", stage: null, metrics: {}, progress: 1, created_at: 0, updated_at: 1,
  error_code: null, cancel_requested: false, artifacts: [], options: { note: "private" },
};

test("workspace filters use status groups and localized task labels", () => {
  for (const [status, group] of Object.entries({
    queued: "active", running: "active", cancelling: "active", lost: "issues",
    failed: "issues", cancelled: "issues", succeeded: "done",
  })) {
    const job = { ...sample, status: status as RemoteJob["status"] };
    for (const filter of ["all", "active", "issues", "done"] as const) {
      assert.equal(jobMatchesFilter(job, filter, "retarget", "重映射", zh), filter === "all" || filter === group);
    }
    assert.equal(jobMatchesFilter(job, "all", "train", "", en), false);
  }
});

test("workspace finds a job by its identity without indexing arbitrary payloads", () => {
  for (const q of [" run1 ", "dance", "Nodea", "CPU:0", "已完成", "RetarGET"]) {
    assert.ok(jobMatchesFilter(sample, "all", "", q, zh), q);
  }
  assert.equal(jobMatchesFilter(sample, "all", "", "private", en), false);
  assert.equal(kindName("clip_stats", en), "clip_stats");
  assert.equal(kindName("constructor", en), "constructor");
  assert.equal(formatBytes(1024), "1.0 KiB");
});
