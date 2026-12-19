import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { useLocale, useLocaleText } from "@/LocaleProvider";
import { type Artifact, type RemoteClient, type RemoteJob } from "./client";
import { kindName } from "./NewJob";

export const panel = "min-w-0 rounded-lg border border-border-subtle bg-surface";
export const heading = "text-sm font-semibold text-foreground";

export function Status({ job }: { job: RemoteJob }) {
  const t = useLocaleText();
  const states = {
    queued: [t("Queued", "排队中"), "text-muted-foreground"],
    running: [t("Running", "运行中"), "text-primary"],
    cancelling: [t("Cancelling", "正在取消"), "text-warning"],
    cancelled: [t("Cancelled", "已取消"), "text-muted-foreground"],
    lost: [t("Lease lost", "租约超时"), "text-warning"],
    failed: [t("Failed", "失败"), "text-danger"],
    succeeded: [t("Completed", "已完成"), "text-success"],
  };
  const [title, color] = states[job.status];
  return (
    <span className={`inline-flex shrink-0 items-center gap-1.5 text-xs font-medium ${color}`}>
      <span className="size-1.5 rounded-full bg-current" aria-hidden="true" />
      {title}
    </span>
  );
}

function FileRow({ file, client, jobId, allowed }: {
  allowed: boolean;
  file: Artifact;
  client: RemoteClient;
  jobId: string;
}) {
  const t = useLocaleText();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const link = useRef<string | null>(null);
  useEffect(() => () => {
    if (link.current) URL.revokeObjectURL(link.current);
  }, []);

  async function download() {
    setBusy(true);
    setError(false);
    try {
      const blob = await client.download(jobId, file);
      const anchor = document.createElement("a");
      const href = URL.createObjectURL(blob);
      link.current = href;
      anchor.href = href;
      anchor.download = file.id;
      document.body.append(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(href), 30000);
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }

  const size = file.size_bytes;
  const sizeLabel = size >= 1048576 ? (size / 1048576).toFixed(1) + " MiB"
    : size >= 1024 ? (size / 1024).toFixed(1) + " KiB" : size + " B";
  return (
    <li className="grid gap-1 border-t border-border-subtle py-2.5 last:pb-0">
      <div className="flex min-w-0 items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="font-medium wrap-anywhere">{file.id}</div>
          <div className="text-xs text-muted-foreground tabular-nums">{sizeLabel}</div>
        </div>
        {allowed && (
          <Button className="min-h-10 shrink-0" disabled={busy} onClick={download} aria-label={t("Download ", "下载 ") + file.id}>
            {busy ? t("Saving…", "保存中…") : t("Download", "下载")}
          </Button>
        )}
      </div>
      <details className="text-xs text-muted-foreground">
        <summary className="cursor-pointer">SHA-256</summary>
        <code className="block pt-1 break-all select-all">{file.sha256}</code>
      </details>
      {error && <p role="alert" className="text-xs text-danger">{t("Download failed or incomplete.", "下载失败或文件不完整。")}</p>}
    </li>
  );
}

export function JobSummary({ job }: { job: RemoteJob }) {
  const t = useLocaleText();
  return (
    <div className="grid min-w-0 gap-2 px-3 py-3 sm:px-4">
      <header>
        <div className="flex items-center justify-between gap-2">
          <h2 className="min-w-0 text-base font-semibold wrap-anywhere">{kindName(job.kind, t)} · {job.asset_id}</h2>
          <Status job={job} />
        </div>
      </header>
      {(job.status === "running" || job.status === "cancelling") && (
        <div className="grid gap-1.5 text-xs text-muted-foreground">
          <div className="flex justify-between gap-2">
            <span className="wrap-anywhere">{job.stage === "verifying" ? t("Verifying", "正在校验") : job.stage ?? t("Progress", "进度")}</span>
            <span className="tabular-nums">{(job.progress * 100).toFixed(1)}%</span>
          </div>
          <progress max={1} value={job.progress} aria-label={t("Progress", "进度")} className="h-1.5 w-full overflow-hidden rounded-full accent-primary" />
        </div>
      )}
      {job.error_code && <p role="alert" className="text-sm wrap-anywhere text-danger">{job.error_code}</p>}
      {job.status === "lost" && (
        <p className="text-sm text-warning">{t(
          "Worker contact expired. Verify that execution has stopped before retrying.",
          "节点已失联。请确认原进程已经停止，再考虑重试。",
        )}</p>
      )}
    </div>
  );
}

export function JobDetails({ job, client, downloads, onChanged }: {
  downloads: string[];
  job: RemoteJob;
  client: RemoteClient;
  onChanged: (job: RemoteJob) => void;
}) {
  const t = useLocaleText();
  const locale = useLocale();
  const [cancel, setCancel] = useState<"idle" | "confirm" | "busy" | "error">("idle");
  const canCancel = job.status === "running" || job.status === "queued";
  const metrics = Object.entries(job.metrics);
  const formatDate = (seconds: number) => new Date(seconds * 1000).toLocaleString(locale, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });

  async function requestCancel() {
    setCancel("busy");
    try {
      onChanged(await client.cancel(job.id));
      setCancel("idle");
    } catch {
      setCancel("error");
    }
  }

  const facts = [
    [t("Worker", "节点"), job.worker_id ?? "—"],
    [t("Resource", "计算资源"), job.resource ?? "—"],
    [t("Submitted", "提交时间"), formatDate(job.created_at)],
    [t("Updated", "更新时间"), formatDate(job.updated_at)],
  ];

  return (
    <section className="grid min-w-0 gap-3 p-3 sm:p-4" aria-label={t("Job details", "任务详情")}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <h3 className={heading}>{t("Job details", "任务详情")}</h3>
        <code className="text-xs break-all text-muted-foreground select-all">{job.id}</code>
      </div>
      <dl className="grid min-w-0 grid-cols-2 gap-3 xl:grid-cols-4">
        {facts.map(([label, value]) => (
          <div className="min-w-0" key={label}>
            <dt className="text-xs text-muted-foreground">{label}</dt>
            <dd className="mt-1 text-[13px] wrap-anywhere tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
      {!!metrics.length && (
        <dl className="grid min-w-0 grid-cols-2 gap-3 rounded-md bg-muted p-3 sm:grid-cols-3">
          {metrics.map(([key, value]) => (
            <div key={key}>
              <dt className="text-xs wrap-anywhere text-muted-foreground">{key}</dt>
              <dd title={String(value)} className="mt-1 text-base font-semibold wrap-anywhere tabular-nums">
                {value.toLocaleString(locale, { maximumSignificantDigits: 6 })}
              </dd>
            </div>
          ))}
        </dl>
      )}
      {!!Object.keys(job.options).length && (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer">{t("Job options", "任务参数")}</summary>
          <pre className="mt-2 rounded-md bg-muted p-3 break-all whitespace-pre-wrap">{JSON.stringify(job.options, null, 2)}</pre>
        </details>
      )}
      {!!job.artifacts.length && (
        <div className="grid gap-2">
          <h3 className={heading}>{t("Artifacts", "产物")} · {job.artifacts.length}</h3>
          <ul>{job.artifacts.map((file) => (
            <FileRow key={file.id} file={file} client={client} jobId={job.id} allowed={downloads.includes(file.id)} />
          ))}</ul>
        </div>
      )}
      {canCancel && (
        <div className="flex flex-wrap items-center gap-2">
          {cancel === "confirm" ? (
            <>
              <span className="text-xs">{t("Cancel this job?", "确定取消此任务？")}</span>
              <Button className="min-h-10" onClick={() => setCancel("idle")}>{t("Keep job", "保留任务")}</Button>
              <Button className="min-h-10" variant="danger" onClick={requestCancel}>{t("Confirm cancel", "确认取消")}</Button>
            </>
          ) : (
            <Button className="min-h-10" variant="dangerOutline" disabled={cancel === "busy"} onClick={() => setCancel("confirm")}>
              {t("Cancel job", "取消任务")}
            </Button>
          )}
          {cancel === "error" && <span role="alert" className="text-xs text-danger">{t("Could not cancel.", "取消失败。")}</span>}
        </div>
      )}
    </section>
  );
}
