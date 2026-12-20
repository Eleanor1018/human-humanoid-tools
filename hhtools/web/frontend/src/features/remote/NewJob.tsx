import { useEffect, useRef, useState, type FormEvent } from "react";

import { ApiError } from "@/lib/api";
import { useLocaleText } from "@/LocaleProvider";
import {
  allowsFrameLimit,
  readSubmission,
  type RemoteCatalog,
  type RemoteClient,
  type RemoteJob,
  type Submission,
} from "./client";
import { IconAlertCircle, IconSliders, IconX } from "./icons";
import { kindName } from "./remoteUi";
import "./forms-details.css";

export { kindName } from "./remoteUi";

export interface NewJobProps {
  catalog: RemoteCatalog;
  client: RemoteClient;
  onClose: () => void;
  onCreated: (job: RemoteJob) => void;
}

const IDENTIFIER_PATTERN = "[A-Za-z0-9][A-Za-z0-9_.\\-]{0,127}";
const BUILTIN_KINDS = new Set(["inspect", "prepare", "retarget", "train", "evaluate"]);

export function NewJob({ catalog, client, onCreated, onClose }: NewJobProps) {
  const t = useLocaleText();
  const dialog = useRef<HTMLDialogElement>(null);
  const mounted = useRef(true);
  const pointerDownInside = useRef(false);

  const [kind, setKind] = useState(
    () => catalog.tasks.find((task) => task.assets.length > 0)?.kind ?? "",
  );
  const [backend, setBackend] = useState(() => catalog.backends?.[0] ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const assets = catalog.tasks.find((task) => task.kind === kind)?.assets ?? [];
  const isCustomKind = Boolean(kind) && !BUILTIN_KINDS.has(kind);
  const hasParameters =
    kind === "retarget" || kind === "train" || kind === "evaluate" || isCustomKind;

  useEffect(() => {
    mounted.current = true;
    const el = dialog.current;
    if (el && !el.open) el.showModal();
    return () => {
      mounted.current = false;
      if (el?.open) el.close();
    };
  }, []);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    let submission: Submission;
    try {
      submission = readSubmission(new FormData(e.currentTarget));
    } catch (err) {
      setError(
        err instanceof RangeError
          ? t("Invalid parameter", "参数格式无效")
          : t("Invalid JSON object", "JSON 对象格式无效"),
      );
      return;
    }
    setBusy(true);
    setError("");
    try {
      const job = await client.submit(submission);
      if (mounted.current) onCreated(job);
    } catch (err) {
      if (!mounted.current) return;
      setBusy(false);
      if (err instanceof ApiError && err.status < 500) {
        setError(
          err.status === 429
            ? t("Queue full", "队列已满")
            : t("Submission rejected", "提交被拒绝，请检查参数"),
        );
      } else {
        setError(t("No response — retry unchanged", "未收到回执，保留参数重试"));
      }
    }
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby="rm-new-job-title"
      aria-busy={busy || undefined}
      className="rm-sheet"
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onClose();
      }}
      onPointerDown={(e) => {
        pointerDownInside.current = e.target !== e.currentTarget;
      }}
      onClick={(e) => {
        const startedInside = pointerDownInside.current;
        pointerDownInside.current = false;
        if (!startedInside && e.target === e.currentTarget && !busy) {
          onClose();
        }
      }}
    >
      <form className="rm-sheet-form" onSubmit={submit}>
        <header className="rm-sheet-header">
          <h2 id="rm-new-job-title" className="rm-sheet-title">
            {t("New job", "新建任务")}
          </h2>
          <button
            type="button"
            className="rm-icon-btn rm-sheet-close"
            disabled={busy}
            onClick={onClose}
            aria-label={t("Close", "关闭")}
          >
            <IconX size={16} />
          </button>
        </header>

        <div className="rm-sheet-body">
          <fieldset className="rm-sheet-fieldset" disabled={busy}>
            <div className="rm-form-section">
              <div className="rm-field">
                <label htmlFor="rm-field-kind" className="rm-field-label">
                  {t("Task", "任务类型")}
                </label>
                <select
                  id="rm-field-kind"
                  name="kind"
                  required
                  value={kind}
                  className="rm-select"
                  onChange={(e) => {
                    setKind(e.currentTarget.value);
                    setError("");
                  }}
                >
                  {catalog.tasks.map((task) => (
                    <option
                      key={task.kind}
                      value={task.kind}
                      disabled={!task.assets.length}
                    >
                      {kindName(task.kind, t)}
                    </option>
                  ))}
                </select>
              </div>

              <div className="rm-field">
                <label htmlFor="rm-field-asset" className="rm-field-label">
                  {t("Asset", "资产")}
                </label>
                <select
                  id="rm-field-asset"
                  name="asset"
                  key={kind}
                  required
                  className="rm-select"
                >
                  {assets.map((id) => (
                    <option key={id} value={id}>
                      {id}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {hasParameters && (
              <div key={kind} className="rm-form-section rm-form-section--divided">
                <div className="rm-section-kicker">
                  <IconSliders size={12} />
                  <span>{t("Parameters", "参数")}</span>
                </div>

                {kind === "retarget" && (
                  <>
                    {!!catalog.backends?.length && (
                      <div className="rm-field">
                        <label htmlFor="rm-field-backend" className="rm-field-label">
                          {t("Backend", "重映射后端")}
                        </label>
                        <select
                          id="rm-field-backend"
                          name="backend"
                          required
                          value={backend}
                          className="rm-select"
                          onChange={(e) => {
                            setBackend(e.currentTarget.value);
                            setError("");
                          }}
                        >
                          {catalog.backends.map((id) => (
                            <option key={id} value={id}>
                              {id}
                            </option>
                          ))}
                        </select>
                      </div>
                    )}
                    {allowsFrameLimit(backend) ? (
                      <div className="rm-field">
                        <label htmlFor="rm-field-limit-frames" className="rm-field-label">
                          {t("Frame limit", "帧数上限")}
                        </label>
                        <input
                          id="rm-field-limit-frames"
                          type="number"
                          min={1}
                          name="limit_frames"
                          inputMode="numeric"
                          placeholder={t("All", "全部")}
                          className="rm-input rm-input-num"
                        />
                      </div>
                    ) : (
                      <div className="rm-readonly-row">
                        <span className="rm-field-label">
                          {t("Frame limit", "帧数上限")}
                        </span>
                        <span className="rm-readonly-val">{t("Full", "完整")}</span>
                      </div>
                    )}
                  </>
                )}

                {kind === "train" && (
                  <>
                    <div className="rm-form-grid-2">
                      <div className="rm-field">
                        <label htmlFor="rm-field-iterations" className="rm-field-label">
                          {t("Iterations", "迭代轮数")}
                        </label>
                        <input
                          id="rm-field-iterations"
                          type="number"
                          name="iterations"
                          required
                          min={1}
                          max={2147483647}
                          defaultValue={1500}
                          inputMode="numeric"
                          className="rm-input rm-input-num"
                        />
                      </div>
                      <div className="rm-field">
                        <label htmlFor="rm-field-num-envs" className="rm-field-label">
                          {t("Environments", "环境数")}
                        </label>
                        <input
                          id="rm-field-num-envs"
                          type="number"
                          name="num_envs"
                          required
                          min={1}
                          max={1048576}
                          defaultValue={2048}
                          inputMode="numeric"
                          className="rm-input rm-input-num"
                        />
                      </div>
                    </div>

                    <div className="rm-field">
                      <label htmlFor="rm-field-resume" className="rm-field-label">
                        {t("Resume", "续训检查点")}
                      </label>
                      <input
                        id="rm-field-resume"
                        name="resume"
                        pattern={IDENTIFIER_PATTERN}
                        autoComplete="off"
                        spellCheck={false}
                        placeholder={t("Optional", "可选")}
                        className="rm-input rm-input-mono"
                      />
                    </div>

                    <div className="rm-field">
                      <label htmlFor="rm-field-seed" className="rm-field-label">
                        {t("Seed", "随机种子")}
                      </label>
                      <input
                        id="rm-field-seed"
                        type="number"
                        name="seed"
                        required
                        min={0}
                        max={2147483647}
                        defaultValue={0}
                        inputMode="numeric"
                        className="rm-input rm-input-num"
                      />
                    </div>
                  </>
                )}

                {kind === "evaluate" && (
                  <>
                    <div className="rm-field">
                      <label htmlFor="rm-field-checkpoint" className="rm-field-label">
                        {t("Checkpoint", "检查点")}
                      </label>
                      <input
                        id="rm-field-checkpoint"
                        name="checkpoint"
                        required
                        pattern={IDENTIFIER_PATTERN}
                        autoComplete="off"
                        spellCheck={false}
                        className="rm-input rm-input-mono"
                      />
                    </div>

                    <div className="rm-field">
                      <label htmlFor="rm-field-seed" className="rm-field-label">
                        {t("Seed", "随机种子")}
                      </label>
                      <input
                        id="rm-field-seed"
                        type="number"
                        name="seed"
                        required
                        min={0}
                        max={2147483647}
                        defaultValue={0}
                        inputMode="numeric"
                        className="rm-input rm-input-num"
                      />
                    </div>

                    <label className="rm-switch-row">
                      <span className="rm-switch-label">
                        {t("Record replay", "录制回放")}
                      </span>
                      <span className="rm-switch">
                        <input
                          type="checkbox"
                          name="record"
                          className="rm-switch-input"
                        />
                        <span className="rm-switch-track" aria-hidden="true">
                          <span className="rm-switch-thumb" />
                        </span>
                      </span>
                    </label>
                  </>
                )}

                {isCustomKind && (
                  <div className="rm-field">
                    <label htmlFor="rm-field-options" className="rm-field-label">
                      {t("Options (JSON)", "参数 (JSON)")}
                    </label>
                    <textarea
                      key={kind}
                      id="rm-field-options"
                      name="options"
                      rows={5}
                      defaultValue="{}"
                      spellCheck={false}
                      className="rm-textarea rm-input-mono"
                    />
                  </div>
                )}
              </div>
            )}
          </fieldset>
        </div>

        {error && (
          <div className="rm-sheet-alert-wrap">
            <div role="alert" className="rm-alert rm-sheet-alert">
              <IconAlertCircle size={15} className="rm-alert-icon" />
              <span>{error}</span>
            </div>
          </div>
        )}

        <footer className="rm-sheet-footer">
          <button
            type="button"
            className="rm-btn rm-btn-ghost"
            disabled={busy}
            onClick={onClose}
          >
            {t("Cancel", "取消")}
          </button>
          <button
            type="submit"
            className="rm-btn rm-btn-primary"
            disabled={busy || !assets.length}
          >
            {busy && <span className="rm-spinner" aria-hidden="true" />}
            <span>{busy ? t("Submitting…", "提交中…") : t("Submit", "提交")}</span>
          </button>
        </footer>
      </form>
    </dialog>
  );
}
