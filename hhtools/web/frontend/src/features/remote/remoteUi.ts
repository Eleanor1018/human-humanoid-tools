import type { WorkspaceLocale } from "@/localization";
import type { RemoteJob } from "./client";

export type Translator = (english: string, chinese: string) => string;

export type StatusFilter = "all" | "active" | "done" | "issues";

export function kindName(kind: string, t: Translator): string {
  const names: Record<string, string> = {
    inspect: t("Inspect", "检查"),
    retarget: t("Retarget", "重映射"),
    prepare: t("Prepare", "预处理"),
    train: t("Train", "训练"),
    evaluate: t("Evaluate", "评测"),
  };
  return Object.hasOwn(names, kind) ? names[kind] : kind;
}

export function statusLabel(status: RemoteJob["status"], t: Translator): string {
  switch (status) {
    case "queued":
      return t("Queued", "排队中");
    case "running":
      return t("Running", "运行中");
    case "cancelling":
      return t("Cancelling", "正在取消");
    case "cancelled":
      return t("Cancelled", "已取消");
    case "lost":
      return t("Lease lost", "租约超时");
    case "failed":
      return t("Failed", "失败");
    case "succeeded":
      return t("Completed", "已完成");
  }
}

export function stageLabel(stage: string | null, t: Translator): string {
  if (!stage) return t("Progress", "进度");
  if (stage === "verifying") return t("Verifying", "正在校验");
  return stage;
}

export function formatShortTime(seconds: number, locale: WorkspaceLocale): string {
  if (!Number.isFinite(seconds)) return "—";
  return new Date(seconds * 1000).toLocaleString(locale, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatTimestamp(seconds: number, locale: WorkspaceLocale): string {
  if (!Number.isFinite(seconds)) return "—";
  return new Date(seconds * 1000).toLocaleString(locale, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes >= 1073741824) return `${(bytes / 1073741824).toFixed(2)} GiB`;
  if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(1)} MiB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${Math.round(bytes)} B`;
}

export function jobMatchesFilter(
  job: RemoteJob,
  statusFilter: StatusFilter,
  kindFilter: string,
  query: string,
  t: Translator,
): boolean {
  if (statusFilter === "active") {
    if (job.status !== "queued" && job.status !== "running" && job.status !== "cancelling") {
      return false;
    }
  } else if (statusFilter === "done") {
    if (job.status !== "succeeded") return false;
  } else if (statusFilter === "issues") {
    if (job.status !== "failed" && job.status !== "lost" && job.status !== "cancelled") {
      return false;
    }
  }

  if (kindFilter && kindFilter !== "all" && job.kind !== kindFilter) {
    return false;
  }

  const needle = query.trim().toLowerCase();
  if (!needle) return true;

  const haystack = [
    job.id,
    job.asset_id,
    job.kind,
    kindName(job.kind, t),
    job.status,
    statusLabel(job.status, t),
    job.worker_id ?? "",
    job.resource ?? "",
    job.error_code ?? "",
  ];
  return haystack.some((part) => part.toLowerCase().includes(needle));
}
