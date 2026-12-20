import { useEffect, useRef, useState } from "react";

import { useLocale, useLocaleText } from "@/LocaleProvider";
import { type Artifact, type RemoteClient, type RemoteJob } from "./client";
import {
  IconAlertCircle,
  IconCheck,
  IconChevronDown,
  IconCopy,
  IconDownload,
  IconFile,
  IconStopCircle,
} from "./icons";
import {
  formatBytes,
  formatTimestamp,
  kindName,
  stageLabel,
  statusLabel,
} from "./remoteUi";
import "./forms-details.css";

function useCopyToClipboard(resetKey?: string) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(() => {
    setCopied(false);
    if (timer.current !== null) {
      window.clearTimeout(timer.current);
      timer.current = null;
    }
  }, [resetKey]);

  useEffect(() => {
    return () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    };
  }, []);

  async function copy(text: string) {
    let ok = false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch {
      ok = false;
    }
    if (!ok) {
      const el = document.createElement("textarea");
      el.value = text;
      el.readOnly = true;
      el.style.position = "fixed";
      el.style.opacity = "0";
      el.style.pointerEvents = "none";
      document.body.append(el);
      el.select();
      try {
        ok = document.execCommand("copy");
      } catch {
        ok = false;
      }
      el.remove();
    }
    if (!ok) return;
    setCopied(true);
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      setCopied(false);
      timer.current = null;
    }, 1800);
  }

  return { copied, copy };
}

function CopyButton({
  value,
  label,
  copiedLabel,
  showText = false,
}: {
  value: string;
  label: string;
  copiedLabel: string;
  showText?: boolean;
}) {
  const { copied, copy } = useCopyToClipboard(value);
  return (
    <>
      <button
        type="button"
        className={`rm-copy-btn${showText ? "" : " rm-copy-btn--icon"}${copied ? " is-copied" : ""}`}
        onClick={() => void copy(value)}
        aria-label={label}
        title={copied ? copiedLabel : label}
      >
        {copied ? <IconCheck size={13} /> : <IconCopy size={13} />}
        {showText && <span>{copied ? copiedLabel : label}</span>}
      </button>
      <span className="rm-sr-only" aria-live="polite">
        {copied ? copiedLabel : ""}
      </span>
    </>
  );
}

export function Status({
  job,
  compact,
}: {
  job: RemoteJob;
  compact?: boolean;
}) {
  const t = useLocaleText();
  const label = statusLabel(job.status, t);
  return (
    <span
      className={`rm-status rm-status--${job.status}${compact ? " rm-status--compact" : ""}`}
    >
      <span className="rm-status-dot" aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}

export function JobSummary({ job }: { job: RemoteJob }) {
  const t = useLocaleText();
  const { copied, copy } = useCopyToClipboard(job.id);
  const active = job.status === "running" || job.status === "cancelling";
  const progress = Number.isFinite(job.progress)
    ? Math.max(0, Math.min(1, job.progress))
    : 0;
  const pct = (progress * 100).toFixed(1);

  return (
    <header className="rm-summary">
      <div className="rm-summary-row">
        <h2 className="rm-summary-title">
          <span>{kindName(job.kind, t)}</span>
          <span className="rm-summary-sep" aria-hidden="true">
            ·
          </span>
          <span className="rm-summary-asset">{job.asset_id}</span>
        </h2>

        <div className="rm-summary-meta">
          <Status job={job} />
          <button
            type="button"
            className={`rm-id-chip${copied ? " is-copied" : ""}`}
            onClick={() => void copy(job.id)}
            aria-label={t("Copy job ID", "复制任务 ID")}
            title={copied ? t("Copied", "已复制") : job.id}
          >
            <span>{job.id.slice(0, 8)}</span>
            {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
          </button>
          <span className="rm-sr-only" aria-live="polite">
            {copied ? t("Copied", "已复制") : ""}
          </span>
        </div>
      </div>

      {active && (
        <div
          className={`rm-progress${job.status === "cancelling" ? " rm-progress--cancelling" : ""}`}
        >
          <div className="rm-progress-header">
            <span className="rm-progress-stage">{stageLabel(job.stage, t)}</span>
            <span className="rm-progress-pct">{pct}%</span>
          </div>
          <div
            className="rm-progress-track"
            role="progressbar"
            aria-label={t("Progress", "进度")}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(progress * 100)}
            aria-valuetext={`${pct}%`}
          >
            <div
              className="rm-progress-fill"
              style={{ width: `${progress * 100}%` }}
            />
          </div>
        </div>
      )}

      {job.error_code && (
        <div role="alert" className="rm-alert rm-summary-banner">
          <IconAlertCircle size={15} className="rm-alert-icon" />
          <span className="rm-summary-banner-text">{job.error_code}</span>
        </div>
      )}

      {job.status === "lost" && (
        <div role="status" className="rm-alert rm-alert--warn rm-summary-banner">
          <IconAlertCircle size={15} className="rm-alert-icon" />
          <span className="rm-summary-banner-text">
            {t("Lease lost", "节点租约已超时")}
          </span>
        </div>
      )}
    </header>
  );
}

function ArtifactRow({
  file,
  client,
  jobId,
  allowed,
}: {
  allowed: boolean;
  file: Artifact;
  client: RemoteClient;
  jobId: string;
}) {
  const t = useLocaleText();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const mounted = useRef(true);
  const pendingUrls = useRef<Map<string, number>>(new Map());

  useEffect(() => {
    mounted.current = true;
    const urls = pendingUrls.current;
    return () => {
      mounted.current = false;
      for (const [href, timerId] of urls) {
        window.clearTimeout(timerId);
        URL.revokeObjectURL(href);
      }
      urls.clear();
    };
  }, []);

  async function download() {
    if (busy) return;
    setBusy(true);
    setError(false);
    try {
      const blob = await client.download(jobId, file);
      const href = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = href;
      anchor.download = file.id;
      document.body.append(anchor);
      anchor.click();
      anchor.remove();
      const timerId = window.setTimeout(() => {
        URL.revokeObjectURL(href);
        pendingUrls.current.delete(href);
      }, 30000);
      pendingUrls.current.set(href, timerId);
    } catch {
      if (mounted.current) setError(true);
    } finally {
      if (mounted.current) setBusy(false);
    }
  }

  return (
    <li className="rm-artifact-row">
      <div className="rm-artifact-main">
        <div className="rm-artifact-info">
          <span className="rm-artifact-icon" aria-hidden="true">
            <IconFile size={15} />
          </span>
          <div className="rm-artifact-text">
            <span className="rm-artifact-name">{file.id}</span>
            <span className="rm-artifact-size">{formatBytes(file.size_bytes)}</span>
          </div>
        </div>

        {allowed && (
          <button
            type="button"
            className="rm-btn rm-btn-compact rm-artifact-dl"
            disabled={busy}
            onClick={() => void download()}
            aria-label={t("Download ", "下载 ") + file.id}
          >
            {busy ? (
              <span className="rm-spinner" aria-hidden="true" />
            ) : (
              <IconDownload size={14} />
            )}
            <span>{busy ? t("Saving…", "保存中…") : t("Download", "下载")}</span>
          </button>
        )}
      </div>

      <details className="rm-disclosure rm-digest-disclosure">
        <summary className="rm-disclosure-summary">
          <IconChevronDown size={13} className="rm-disclosure-chevron" />
          <span>SHA-256</span>
        </summary>
        <div className="rm-digest-body">
          <code className="rm-digest-code">{file.sha256}</code>
          <CopyButton
            value={file.sha256}
            label={t("Copy SHA-256", "复制 SHA-256")}
            copiedLabel={t("Copied", "已复制")}
          />
        </div>
      </details>

      {error && (
        <div role="alert" className="rm-artifact-error">
          <IconAlertCircle size={13} />
          <span>{t("Download failed", "下载失败")}</span>
        </div>
      )}
    </li>
  );
}

export function JobDetails({
  job,
  client,
  downloads,
  onChanged,
}: {
  downloads: string[];
  job: RemoteJob;
  client: RemoteClient;
  onChanged: (job: RemoteJob) => void;
}) {
  const t = useLocaleText();
  const locale = useLocale();
  const mounted = useRef(true);
  const [cancel, setCancel] = useState<"idle" | "confirm" | "busy" | "error">("idle");

  const canCancel = !job.cancel_requested && (job.status === "running" || job.status === "queued");
  const metrics = Object.entries(job.metrics);
  const hasOptions = Object.keys(job.options).length > 0;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    if (!canCancel && cancel !== "idle") setCancel("idle");
  }, [canCancel, cancel]);

  async function requestCancel() {
    if (cancel === "busy") return;
    setCancel("busy");
    try {
      const updated = await client.cancel(job.id);
      if (!mounted.current) return;
      onChanged(updated);
      setCancel("idle");
    } catch {
      if (mounted.current) setCancel("error");
    }
  }

  const facts: readonly [string, string, boolean][] = [
    [t("Worker", "节点"), job.worker_id ?? "—", !job.worker_id],
    [t("Resource", "计算资源"), job.resource ?? "—", !job.resource],
    [t("Submitted", "提交时间"), formatTimestamp(job.created_at, locale), false],
    [t("Updated", "更新时间"), formatTimestamp(job.updated_at, locale), false],
  ];

  return (
    <section
      className="rm-inspector"
      aria-label={t("Details", "详情")}
    >
      <div className="rm-inspector-section">
        <div className="rm-inspector-header">
          <div className="rm-inspector-title-group">
            <h3 className="rm-inspector-heading">{t("Details", "详情")}</h3>
            <div className="rm-inspector-id-row">
              <code className="rm-inspector-id">{job.id}</code>
              <CopyButton
                value={job.id}
                label={t("Copy", "复制")}
                copiedLabel={t("Copied", "已复制")}
                showText
              />
            </div>
          </div>

          {canCancel && (
            <div className="rm-cancel-wrap">
              <div className="rm-cancel-actions">
                {cancel === "confirm" || cancel === "busy" ? (
                  <>
                    <button
                      type="button"
                      className="rm-btn rm-btn-ghost rm-btn-compact"
                      disabled={cancel === "busy"}
                      onClick={() => setCancel("idle")}
                    >
                      {t("Keep", "保留")}
                    </button>
                    <button
                      type="button"
                      className="rm-btn rm-btn-danger rm-btn-compact"
                      disabled={cancel === "busy"}
                      onClick={() => void requestCancel()}
                    >
                      {cancel === "busy" && (
                        <span className="rm-spinner" aria-hidden="true" />
                      )}
                      <span>{t("Confirm cancel", "确认取消")}</span>
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    className="rm-btn rm-btn-danger-ghost rm-btn-compact"
                    onClick={() => setCancel("confirm")}
                  >
                    <IconStopCircle size={14} />
                    <span>{t("Cancel job", "取消任务")}</span>
                  </button>
                )}
              </div>
              {cancel === "error" && (
                <span role="alert" className="rm-cancel-error">
                  <IconAlertCircle size={13} />
                  <span>{t("Cancel failed", "取消失败")}</span>
                </span>
              )}
            </div>
          )}
        </div>

        <dl className="rm-meta-grid">
          {facts.map(([label, value, muted]) => (
            <div className="rm-meta-item" key={label}>
              <dt className="rm-meta-label">{label}</dt>
              <dd
                className={`rm-meta-value${muted ? " rm-meta-value--muted" : ""}`}
              >
                {value}
              </dd>
            </div>
          ))}
        </dl>
      </div>

      {metrics.length > 0 && (
        <div className="rm-inspector-section">
          <h3 className="rm-inspector-heading">{t("Metrics", "指标")}</h3>
          <dl className="rm-metrics-grid">
            {metrics.map(([key, value]) => (
              <div className="rm-metric-item" key={key}>
                <dt className="rm-metric-key">{key}</dt>
                <dd className="rm-metric-val" title={String(value)}>
                  {value.toLocaleString(locale, {
                    maximumSignificantDigits: 6,
                  })}
                </dd>
              </div>
            ))}
          </dl>
        </div>
      )}

      {job.artifacts.length > 0 && (
        <div className="rm-inspector-section">
          <div className="rm-inspector-heading-row">
            <h3 className="rm-inspector-heading">{t("Artifacts", "产物")}</h3>
            <span className="rm-count-pill">{job.artifacts.length}</span>
          </div>
          <ul className="rm-artifact-list">
            {job.artifacts.map((file) => (
              <ArtifactRow
                key={file.id}
                file={file}
                client={client}
                jobId={job.id}
                allowed={downloads.includes(file.id)}
              />
            ))}
          </ul>
        </div>
      )}

      {hasOptions && (
        <div className="rm-inspector-section">
          <details className="rm-disclosure rm-options-disclosure">
            <summary className="rm-disclosure-summary rm-options-summary">
              <IconChevronDown size={14} className="rm-disclosure-chevron" />
              <span>{t("Options", "任务参数")}</span>
            </summary>
            <pre className="rm-options-pre">
              <code>{JSON.stringify(job.options, null, 2)}</code>
            </pre>
          </details>
        </div>
      )}
    </section>
  );
}
