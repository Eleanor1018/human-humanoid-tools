import { useEffect, useRef, useState, type FormEvent } from "react";

import { Field, fieldClass } from "@/components/Field";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { useLocaleText } from "@/LocaleProvider";
import {
  allowsFrameLimit, readSubmission, type RemoteCatalog, type RemoteClient, type RemoteJob,
} from "./client";

export function kindName(kind: string, t: ReturnType<typeof useLocaleText>) {
  const names: Record<string, string> = {
    inspect: t("Inspect", "检查"),
    retarget: t("Retarget", "重映射"),
    prepare: t("Prepare", "预处理"),
    train: t("Train", "训练"),
    evaluate: t("Evaluate", "评测"),
  };
  return Object.hasOwn(names, kind) ? names[kind] : kind;
}

interface NewJobProps {
  catalog: RemoteCatalog;
  client: RemoteClient;
  onClose: () => void;
  onCreated: (job: RemoteJob) => void;
}

const inputClass = fieldClass + " min-h-10 max-sm:text-base";
const identifier = "[A-Za-z0-9][A-Za-z0-9_.\\-]{0,127}";

export function NewJob({ catalog, client, onCreated, onClose }: NewJobProps) {
  const t = useLocaleText();
  const dialog = useRef<HTMLDialogElement>(null);
  const [kind, setKind] = useState(catalog.tasks.find((task) => task.assets.length)?.kind ?? "");
  const [busy, setBusy] = useState(false);
  const [backend, setBackend] = useState(catalog.backends?.[0] ?? "");
  const [error, setError] = useState("");
  const assets = catalog.tasks.find((task) => task.kind === kind)?.assets ?? [];

  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    return () => el.close();
  }, []);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    let submission;
    try {
      submission = readSubmission(new FormData(e.currentTarget));
    } catch {
      setError(t("Enter a valid JSON object.", "请输入有效的 JSON 对象。"));
      return;
    }
    setBusy(true);
    setError("");
    try {
      onCreated(await client.submit(submission));
    } catch (err) {
      setBusy(false);
      if (err instanceof ApiError && err.status < 500) {
        setError(err.status === 429
          ? t("Queue full. Retry when a slot opens.", "队列已满，请稍后重试。")
          : t("Job rejected. Check the asset and options.", "任务被拒绝，请检查资产与参数。"));
      } else {
        setError(t("No receipt. Retry with the same settings to recover this job.", "未收到回执。请保留原参数重试，以找回该任务。"));
      }
    }
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby="new-job-title"
      className="m-auto max-h-[90dvh] w-[min(420px,calc(100%-2rem))] overflow-auto rounded-lg border border-border-subtle bg-surface p-5 text-foreground shadow-xl backdrop:bg-black/30"
      onCancel={(e) => { e.preventDefault(); if (!busy) onClose(); }}
    >
      <form className="grid gap-5" onSubmit={submit}>
        <h2 id="new-job-title" className="text-lg font-semibold">{t("New job", "新建任务")}</h2>
        <fieldset className="grid min-w-0 gap-4" disabled={busy}>
          <Field label={t("Task", "任务类型")}>
            <select
              name="kind" required value={kind} className={inputClass}
              onChange={(e) => { setKind(e.currentTarget.value); setError(""); }}
            >
              {catalog.tasks.map((task) => (
                <option value={task.kind} key={task.kind} disabled={!task.assets.length}>
                  {kindName(task.kind, t)}
                </option>
              ))}
            </select>
          </Field>
          <Field label={t("Asset", "资产")}>
            <select name="asset" key={kind} required className={inputClass}>
              {assets.map((id) => <option key={id} value={id}>{id}</option>)}
            </select>
          </Field>
          {kind === "retarget" && (
            <>
              {!!catalog.backends?.length && (
                <Field label={t("Backend", "重映射后端")}>
                  <select
                    name="backend" required value={backend} className={inputClass}
                    onChange={(e) => setBackend(e.currentTarget.value)}
                  >
                    {catalog.backends.map((id) => <option key={id} value={id}>{id}</option>)}
                  </select>
                </Field>
              )}
              {allowsFrameLimit(backend) ? (
                <Field label={t("Frame limit", "帧数上限")}>
                  <input type="number" min={1} name="limit_frames" placeholder={t("All frames", "全部帧")} className={inputClass} />
                </Field>
              ) : (
                <p className="text-xs text-muted-foreground">{t("This backend uses the full clip.", "该后端使用完整原片。")}</p>
              )}
            </>
          )}
          {kind === "train" && (
            <>
              <div className="grid grid-cols-2 gap-3">
                <Field label={t("Iterations", "迭代轮数")}>
                  <input className={inputClass} type="number" name="iterations" required max={2147483647} min={1} defaultValue={1500} />
                </Field>
                <Field label={t("Environments", "环境数")}>
                  <input className={inputClass} type="number" name="num_envs" required max={1048576} min={1} defaultValue={2048} />
                </Field>
              </div>
              <Field label={t("Resume checkpoint ID (optional)", "续训检查点 ID（可选）")}>
                <input className={inputClass} name="resume" pattern={identifier} autoComplete="off" />
              </Field>
            </>
          )}
          {kind === "evaluate" && (
            <Field label={t("Checkpoint ID", "检查点 ID")}>
              <input className={inputClass} name="checkpoint" required pattern={identifier} autoComplete="off" />
            </Field>
          )}
          {(kind === "train" || kind === "evaluate") && (
            <Field label={t("Seed", "随机种子")}>
              <input className={inputClass} type="number" name="seed" required max={2147483647} min={0} defaultValue={0} />
            </Field>
          )}
          {kind === "evaluate" && (
            <label className="flex min-h-8 items-center gap-2 text-sm">
              <input name="record" type="checkbox" className="size-4 accent-primary" />
              {t("Record replay", "录制回放")}
            </label>
          )}
          {!["inspect", "prepare", "retarget", "train", "evaluate"].includes(kind) && (
            <Field label={t("Options (JSON)", "参数（JSON）")}>
              <textarea key={kind} className={inputClass + " font-mono"} name="options" rows={5} defaultValue="{}" spellCheck={false} />
            </Field>
          )}
        </fieldset>
        {error && <p role="alert" className="text-sm text-danger">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button className="min-h-10" disabled={busy} onClick={onClose}>{t("Cancel", "取消")}</Button>
          <Button variant="primary" className="min-h-10" type="submit" disabled={busy || !assets.length}>
            {busy ? t("Submitting…", "正在提交…") : t("Submit job", "提交任务")}
          </Button>
        </div>
      </form>
    </dialog>
  );
}
