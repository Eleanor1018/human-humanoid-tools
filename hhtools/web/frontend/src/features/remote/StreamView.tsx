import { useEffect, useId, useRef, useState } from "react";

import {
  IconAlertCircle,
  IconChevronLeft,
  IconMaximize,
  IconMinimize,
  IconPlay,
  IconUnplug,
} from "./icons";
import "./stream.css";

export interface StreamViewProps {
  instances: string[];
  locale: "en" | "zh-CN";
  start: (
    id: string,
    video: HTMLVideoElement,
    onError: () => void,
  ) => Promise<() => void>;
  onBack: () => void;
}

type StreamStatus = "idle" | "connecting" | "connected";

function releaseSession(
  cleanupRef: { current: (() => void) | null },
  videoRef: { readonly current: HTMLVideoElement | null },
) {
  const cleanup = cleanupRef.current;
  cleanupRef.current = null;
  if (cleanup) {
    try {
      cleanup();
    } catch {
      // Keep teardown resilient if transport cleanup throws.
    }
  }
  const video = videoRef.current;
  if (video && video.srcObject !== null) {
    video.srcObject = null;
  }
}

export default function StreamView({
  instances,
  locale,
  start,
  onBack,
}: StreamViewProps) {
  const t = (en: string, zh: string) => (locale === "en" ? en : zh);
  const selectId = useId();
  const rootRef = useRef<HTMLElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const cleanupRef = useRef<(() => void) | null>(null);
  const generationRef = useRef<number>(0);
  const phaseRef = useRef<StreamStatus>("idle");
  const unmountedRef = useRef<boolean>(false);

  const [selectedInput, setSelectedInput] = useState<string>(
    () => instances[0] ?? "",
  );
  const [activeInstance, setActiveInstance] = useState<string>("");
  const [status, setStatus] = useState<StreamStatus>("idle");
  const [error, setError] = useState<boolean>(false);
  const [fullscreen, setFullscreen] = useState<boolean>(false);

  const canFullscreen =
    typeof document !== "undefined" && Boolean(document.fullscreenEnabled);

  const selected =
    status !== "idle"
      ? activeInstance
      : instances.includes(selectedInput)
        ? selectedInput
        : (instances[0] ?? "");

  const options =
    status !== "idle" && activeInstance && !instances.includes(activeInstance)
      ? [activeInstance, ...instances]
      : instances;

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      generationRef.current += 1;
      phaseRef.current = "idle";
      releaseSession(cleanupRef, videoRef);
    };
  }, []);

  useEffect(() => {
    if (!canFullscreen) return;
    function syncFullscreen() {
      setFullscreen(
        Boolean(rootRef.current && document.fullscreenElement === rootRef.current),
      );
    }
    document.addEventListener("fullscreenchange", syncFullscreen);
    return () => document.removeEventListener("fullscreenchange", syncFullscreen);
  }, [canFullscreen]);

  async function handleConnect() {
    const video = videoRef.current;
    if (phaseRef.current !== "idle" || !selected || !video) return;
    const targetId = selected;
    const gen = ++generationRef.current;
    phaseRef.current = "connecting";
    setActiveInstance(targetId);
    setStatus("connecting");
    setError(false);

    const onStreamError = () => {
      if (unmountedRef.current || generationRef.current !== gen) return;
      generationRef.current += 1;
      phaseRef.current = "idle";
      releaseSession(cleanupRef, videoRef);
      setActiveInstance("");
      setStatus("idle");
      setError(true);
    };

    let cleanup: () => void;
    try {
      cleanup = await start(targetId, video, onStreamError);
    } catch {
      if (unmountedRef.current || generationRef.current !== gen) return;
      generationRef.current += 1;
      phaseRef.current = "idle";
      releaseSession(cleanupRef, videoRef);
      setActiveInstance("");
      setStatus("idle");
      setError(true);
      return;
    }

    if (unmountedRef.current || generationRef.current !== gen) {
      try {
        cleanup();
      } catch {
        // Ignore late cleanup failure.
      }
      return;
    }

    cleanupRef.current = cleanup;
    phaseRef.current = "connected";
    setStatus("connected");
    setError(false);
    videoRef.current?.focus({ preventScroll: true });
  }

  function handleDisconnect() {
    generationRef.current += 1;
    phaseRef.current = "idle";
    releaseSession(cleanupRef, videoRef);
    setActiveInstance("");
    setStatus("idle");
    setError(false);
  }

  function handleBack() {
    generationRef.current += 1;
    phaseRef.current = "idle";
    releaseSession(cleanupRef, videoRef);
    if (
      typeof document !== "undefined" &&
      document.fullscreenElement === rootRef.current
    ) {
      void document.exitFullscreen().catch(() => {});
    }
    setActiveInstance("");
    setStatus("idle");
    setError(false);
    onBack();
  }

  async function toggleFullscreen() {
    const target = rootRef.current;
    if (!canFullscreen || !target) return;
    try {
      if (document.fullscreenElement === target) {
        await document.exitFullscreen();
      } else {
        await target.requestFullscreen();
      }
    } catch {
      // Ignore rejected fullscreen transitions.
    }
  }

  return (
    <section
      ref={rootRef}
      className="sv-root"
      data-state={status}
      data-fullscreen={fullscreen ? "true" : undefined}
      aria-label={t("Remote stream", "远程流")}
    >
      <header className="sv-toolbar">
        <div className="sv-toolbar-group sv-toolbar-group--left">
          <button
            type="button"
            className="sv-btn sv-btn--ghost"
            onClick={handleBack}
            aria-label={t("Back", "返回")}
            title={t("Back", "返回")}
          >
            <IconChevronLeft size={15} />
            <span className="sv-back-label">{t("Back", "返回")}</span>
          </button>

          <label className="sv-sr-only" htmlFor={selectId}>
            {t("Instance", "实例")}
          </label>
          <select
            id={selectId}
            className="sv-select"
            aria-label={t("Instance", "实例")}
            value={selected}
            disabled={status !== "idle" || options.length === 0}
            onChange={(e) => {
              setSelectedInput(e.currentTarget.value);
              setError(false);
            }}
          >
            {options.length > 0 ? (
              options.map((id) => (
                <option key={id} value={id}>
                  {id}
                </option>
              ))
            ) : (
              <option value="">{t("No instances", "无实例")}</option>
            )}
          </select>

          {status === "idle" ? (
            <button
              type="button"
              className="sv-btn sv-btn--primary"
              disabled={!selected}
              onClick={() => void handleConnect()}
            >
              <IconPlay size={13} />
              <span>{t("Connect", "连接")}</span>
            </button>
          ) : (
            <button
              type="button"
              className="sv-btn"
              onClick={handleDisconnect}
            >
              <IconUnplug size={13} />
              <span>{t("Disconnect", "断开")}</span>
            </button>
          )}
        </div>

        <div className="sv-toolbar-group sv-toolbar-group--right">
          {status === "connecting" && (
            <span className="sv-status" role="status">
              <span className="sv-spinner" aria-hidden="true" />
              <span>{t("Connecting…", "连接中…")}</span>
            </span>
          )}

          {error && status === "idle" && (
            <span className="sv-error" role="alert">
              <IconAlertCircle size={13} />
              <span>{t("Connection failed", "连接失败")}</span>
            </span>
          )}

          <button
            type="button"
            className="sv-icon-btn"
            disabled={!canFullscreen}
            aria-label={
              fullscreen
                ? t("Exit fullscreen", "退出全屏")
                : t("Fullscreen", "全屏")
            }
            aria-pressed={fullscreen}
            title={
              fullscreen
                ? t("Exit fullscreen", "退出全屏")
                : t("Fullscreen", "全屏")
            }
            onClick={() => void toggleFullscreen()}
          >
            {fullscreen ? (
              <IconMinimize size={15} />
            ) : (
              <IconMaximize size={15} />
            )}
          </button>
        </div>
      </header>

      <div className="sv-viewport">
        <video
          ref={videoRef}
          className="sv-video"
          muted
          playsInline
          autoPlay
          tabIndex={0}
          aria-label={t("Remote stream", "远程流")}
        />
      </div>
    </section>
  );
}
