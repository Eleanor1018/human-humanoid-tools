import { ApiError, requestJson, type Fetcher } from "@/lib/api";

export const API = "/api/remote/v1";
export const PAGE = 20;

export interface RemoteCatalog {
  project: string;
  subject: string;
  rtc: boolean;
  replay: boolean;
  downloads: string[];
  tasks: { kind: string; assets: string[] }[];
  backends?: string[];
}

export interface Submission {
  kind: string;
  asset_id: string;
  options: Record<string, unknown>;
}

export interface Artifact {
  id: string;
  size_bytes: number;
  sha256: string;
}

export interface RemoteJob extends Submission {
  id: string;
  status: "queued" | "running" | "cancelling" | "cancelled" | "lost" | "succeeded" | "failed";
  worker_id: string | null;
  resource: string | null;
  stage: string | null;
  metrics: Record<string, number>;
  progress: number;
  created_at: number;
  updated_at: number;
  error_code: string | null;
  artifacts: Artifact[];
  cancel_requested: boolean;
}

export function allowsFrameLimit(backend: string) {
  return !backend || backend === "frax" || backend === "newton";
}

export function readSubmission(form: FormData): Submission {
  const value = (key: string) => String(form.get(key) ?? "").trim();
  const kind = value("kind");
  const asset_id = value("asset");
  const options: Record<string, unknown> = {};
  switch (kind) {
    case "inspect":
    case "prepare":
      break;
    case "retarget": {
      const backend = value("backend");
      if (backend) options.backend = backend;
      if (allowsFrameLimit(backend) && value("limit_frames")) {
        options.limit_frames = Number(value("limit_frames"));
      }
      break;
    }
    case "train":
      options.iterations = Number(value("iterations"));
      options.num_envs = Number(value("num_envs"));
      options.seed = Number(value("seed"));
      if (value("resume")) options.resume = value("resume");
      break;
    case "evaluate":
      options.checkpoint = value("checkpoint");
      options.seed = Number(value("seed"));
      options.record = form.has("record");
      break;
    default: {
      const custom = JSON.parse(value("options") || "{}");
      if (!custom || Array.isArray(custom) || typeof custom !== "object") {
        throw new Error("Options must be a JSON object");
      }
      return { kind, asset_id, options: custom };
    }
  }
  return { kind, asset_id, options };
}

export function replayId(catalog: RemoteCatalog, job?: RemoteJob) {
  if (catalog.replay && job?.status === "succeeded" && job.artifacts.some((a) => a.id === "motion.npz")) {
    return "job-" + job.id;
  }
  return undefined;
}

/** One workspace, one in-memory credential, one cancellation scope. */
export function createClient(token: string, onExpired: () => void, transport: Fetcher = fetch) {
  const lifetime = new AbortController();
  const attempts = new Map<string, string>();
  const downloads = new Set<string>();

  async function authorized(input: string, init: RequestInit = {}) {
    if (!input.startsWith(API + "/")) throw new Error("Invalid remote endpoint");
    const headers = new Headers(init.headers);
    headers.set("Authorization", "Bearer " + token);
    const signals = [AbortSignal.timeout(input.includes("/artifacts/") ? 600000 : 30000)];
    if (init.signal) signals.push(init.signal);
    // RTC cleanup may run as React removes the old workspace after sign-out.
    const releasing = init.method === "DELETE" && init.keepalive;
    if (!releasing) signals.push(lifetime.signal);
    const response = await transport(input, {
      ...init, headers, cache: "no-store", mode: "same-origin", redirect: "error",
      signal: AbortSignal.any(signals),
    });
    if (response.status === 401 && !lifetime.signal.aborted && !releasing) onExpired();
    return response;
  }

  function json<T>(path: string, init: RequestInit = {}) {
    return requestJson<T>(API + path, init, (url, opts) => authorized(String(url), opts));
  }

  const jobPath = (id: string) => "/jobs/" + encodeURIComponent(id);
  return {
    authorized,
    close: () => { lifetime.abort(); attempts.clear(); downloads.clear(); },
    async catalog() {
      const result = await json<RemoteCatalog>("/catalog");
      downloads.clear();
      for (const id of result.downloads ?? []) downloads.add(id);
      return result;
    },
    list: (page: number, signal: AbortSignal) =>
      json<{ jobs: RemoteJob[] }>(`/jobs?limit=${PAGE + 1}&offset=${PAGE * page}`, { signal }),
    get: (id: string, signal: AbortSignal) => json<RemoteJob>(jobPath(id), { signal }),
    cancel: (id: string) => json<RemoteJob>(jobPath(id) + "/cancel", { method: "POST" }),
    async submit(submission: Submission) {
      const body = JSON.stringify(submission);
      const key = attempts.get(body) ?? crypto.randomUUID();
      // Keep the same key after a lost HTTP response, even if the dialog is reopened.
      attempts.set(body, key);
      const job = await json<RemoteJob>("/jobs", {
        method: "POST", body,
        headers: { "Content-Type": "application/json", "Idempotency-Key": key },
      });
      attempts.delete(body);
      return job;
    },
    async download(job: string, artifact: Artifact) {
      if (!downloads.has(artifact.id)) throw new ApiError("Download unavailable", 403);
      const path = API + jobPath(job) + "/artifacts/" + encodeURIComponent(artifact.id);
      const response = await authorized(path);
      if (!response.ok) throw new ApiError("Download failed", response.status);
      const blob = await response.blob();
      if (blob.size !== artifact.size_bytes || lifetime.signal.aborted) {
        throw new Error("Incomplete download");
      }
      const digest = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
      const hash = Array.from(new Uint8Array(digest), (n) => n.toString(16).padStart(2, "0")).join("");
      if (hash !== artifact.sha256 || lifetime.signal.aborted) {
        throw new Error("Download verification failed");
      }
      return blob;
    },
  };
}

export type RemoteClient = ReturnType<typeof createClient>;
