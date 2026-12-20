import { useEffect, useId, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";

import { ApiError } from "@/lib/api";
import {
  IconAlertCircle,
  IconCube,
  IconMaximize,
  IconMinimize,
  IconPause,
  IconPlay,
  IconRefresh,
  IconRotateCcw,
  IconStepBack,
  IconStepForward,
  IconUnplug,
  IconZoomIn,
  IconZoomOut,
} from "./icons";
import {
  loadRtcConfig,
  RtcClient,
  type RtcConfig,
  type RtcControl,
  type RtcFetcher,
  type RtcPose,
} from "./RtcClient";
import "./player.css";

export interface RtcPlayerProps {
  readonly baseUrl?: string;
  readonly jobScene?: string;
  readonly jobLabel?: string;
  readonly fetcher?: RtcFetcher;
  readonly locale?: "en" | "zh" | "zh-CN";
}

interface Orbit {
  x: number;
  y: number;
  azimuth: number;
  elevation: number;
}

type PlayerError = "config" | "offline" | "busy" | "unavailable" | "missing";

const ZOOM_MIN = 0.25;
const ZOOM_MAX = 4;
const ZOOM_STEP = 0.2;
const DEFAULT_VIEW: RtcControl = { azimuth: 115, elevation: -12, zoom: 1 };

function clampZoom(value: number) {
  return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, value));
}

export function RtcPlayer({
  baseUrl = "/api/rtc",
  jobScene,
  jobLabel,
  fetcher = fetch,
  locale = "en",
}: RtcPlayerProps) {
  const t = (en: string, zh: string) => (locale === "en" ? en : zh);
  const url = baseUrl.replace(/\/$/, "");
  const sceneSelectId = useId();
  const stageRef = useRef<HTMLElement>(null);
  const viewportRef = useRef<HTMLDivElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const client = useRef<RtcClient | null>(null);
  const drag = useRef<Orbit | null>(null);
  const [config, setConfig] = useState<RtcConfig>();
  const scenes = config?.scenes ?? [];
  const choices = jobScene && !scenes.includes(jobScene) ? [jobScene, ...scenes] : scenes;
  const [scene, setScene] = useState("");
  const [pose, setPose] = useState<RtcPose>();
  const [connecting, setConnecting] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [retry, setRetry] = useState(0);
  const [error, setError] = useState<PlayerError>();

  // A host may inline its request wrapper. Preserve the active stream across renders.
  const request = useRef(fetcher);
  request.current = fetcher;

  // Keep latest pose accessible for non-passive pinch-to-zoom listener without re-binding.
  const poseRef = useRef<RtcPose | undefined>(pose);
  poseRef.current = pose;

  const canFullscreen = typeof document !== "undefined" && Boolean(document.fullscreenEnabled);

  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      controller.abort();
      setError("config");
    }, 12000);
    setConfig(undefined);
    setError(undefined);
    setScene("");
    setPose(undefined);
    setConnecting(false);
    setDragging(false);
    void loadRtcConfig(url, request.current, controller.signal)
      .then((settings) => {
        if (controller.signal.aborted) return;
        setConfig(settings);
      })
      .catch(() => {
        if (!controller.signal.aborted) setError("config");
      })
      .finally(() => window.clearTimeout(timer));
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      client.current?.close();
      client.current = null;
      drag.current = null;
    };
  }, [url, retry]);

  // Updating the selected job must not interrupt an unrelated preset being watched.
  useEffect(() => {
    if (!config) return;
    if (client.current && config.scenes.includes(scene)) return;
    if (client.current && scene !== jobScene) disconnect();
    setScene(jobScene || config.scenes[0] || "");
  }, [config, jobScene]);

  useEffect(() => {
    if (!canFullscreen) return;
    function syncFullscreen() {
      setFullscreen(Boolean(stageRef.current && document.fullscreenElement === stageRef.current));
    }
    document.addEventListener("fullscreenchange", syncFullscreen);
    return () => document.removeEventListener("fullscreenchange", syncFullscreen);
  }, [canFullscreen]);

  const active = Boolean(pose);

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!active || !viewport) return;
    function onWheel(e: WheelEvent) {
      if (!e.ctrlKey) return;
      const current = poseRef.current;
      if (!current) return;
      e.preventDefault();
      const delta = Math.max(-60, Math.min(60, e.deltaY));
      const nextZoom = clampZoom(current.zoom * Math.exp(-delta * 0.008));
      if (nextZoom === current.zoom) return;
      poseRef.current = { ...current, zoom: nextZoom };
      client.current?.send({ zoom: nextZoom });
      setPose((p) => p && { ...p, zoom: nextZoom });
    }
    viewport.addEventListener("wheel", onWheel, { passive: false });
    return () => viewport.removeEventListener("wheel", onWheel);
  }, [active]);

  function disconnect() {
    client.current?.close();
    client.current = null;
    drag.current = null;
    setDragging(false);
    setPose(undefined);
    setConnecting(false);
    if (jobScene) setScene(jobScene);
  }

  async function connect() {
    if (!video.current || !config || !scene || client.current) return;
    setError(undefined);
    setConnecting(true);
    const session = new RtcClient(
      url,
      request.current,
      video.current,
      (next) => {
        if (client.current !== session) return;
        setPose(next);
        setConnecting(false);
      },
      () => {
        if (client.current !== session) return;
        disconnect();
        setError("offline");
      },
    );
    client.current = session;
    try {
      await session.connect(config, scene);
    } catch (err) {
      if (client.current !== session) return;
      disconnect();
      const status = err instanceof ApiError ? err.status : 0;
      if (status === 429) setError("busy");
      else if (status === 503) setError("unavailable");
      else if (status === 404) setError("missing");
      else setError("offline");
    }
  }

  function update(change: RtcControl) {
    client.current?.send(change);
    setPose((p) => p && { ...p, ...change });
  }

  async function toggleFullscreen() {
    const target = stageRef.current;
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

  const maxFrame = pose ? Math.max(0, pose.frames - 1) : 0;
  const clampedFrame = pose ? Math.min(maxFrame, Math.max(0, pose.frame)) : 0;
  const framePct = maxFrame > 0 ? (clampedFrame / maxFrame) * 100 : 0;
  const clampedZoom = pose ? clampZoom(pose.zoom) : 1;
  const zoomPct = ((clampedZoom - ZOOM_MIN) / (ZOOM_MAX - ZOOM_MIN)) * 100;
  const elapsedSeconds = pose && pose.fps > 0 ? clampedFrame / pose.fps : 0;

  function stepFrame(delta: number) {
    if (!pose) return;
    const next = Math.min(maxFrame, Math.max(0, clampedFrame + delta));
    update({ frame: next, paused: true });
  }

  function stepZoom(delta: number) {
    if (!pose) return;
    const next = Math.round(clampZoom(clampedZoom + delta) * 100) / 100;
    update({ zoom: next });
  }

  function handleStageKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (!pose || e.metaKey || e.ctrlKey || e.altKey) return;
    switch (e.key) {
      case " ":
      case "k":
      case "K":
        e.preventDefault();
        update({ paused: !pose.paused });
        break;
      case "ArrowLeft":
        e.preventDefault();
        stepFrame(e.shiftKey ? -10 : -1);
        break;
      case "ArrowRight":
        e.preventDefault();
        stepFrame(e.shiftKey ? 10 : 1);
        break;
      case "Home":
        e.preventDefault();
        update({ frame: 0, paused: true });
        break;
      case "End":
        e.preventDefault();
        update({ frame: maxFrame, paused: true });
        break;
      case "r":
      case "R":
        e.preventDefault();
        update(DEFAULT_VIEW);
        break;
      case "+":
      case "=":
        e.preventDefault();
        stepZoom(ZOOM_STEP);
        break;
      case "-":
      case "_":
        e.preventDefault();
        stepZoom(-ZOOM_STEP);
        break;
      case "f":
      case "F":
        if (canFullscreen) {
          e.preventDefault();
          void toggleFullscreen();
        }
        break;
      default:
        break;
    }
  }

  const messages: Record<PlayerError, string> = {
    config: t("Failed to load scenes", "场景加载失败"),
    offline: t("Connection lost", "连接已断开"),
    missing: t("Replay unavailable", "暂无可用回放"),
    busy: t("Replay slots full", "回放名额已满"),
    unavailable: t("Render unavailable", "渲染服务不可用"),
  };

  function sceneLabel(id: string) {
    if (id !== jobScene) return id;
    return jobLabel || t("Job replay", "任务回放");
  }

  const dotVariant = pose
    ? "rm-player-dot--live"
    : connecting
      ? "rm-player-dot--connecting"
      : error
        ? "rm-player-dot--error"
        : "";

  const isLoadingConfig = !config && !error;
  const hasNoScenes = Boolean(config && choices.length === 0);

  return (
    <section
      ref={stageRef}
      className="rm-player"
      data-fullscreen={fullscreen ? "true" : undefined}
      aria-label={t("MuJoCo replay", "MuJoCo 回放")}
    >
      <div className="rm-player-bar">
        <div className="rm-player-scene-group">
          <span className={`rm-player-dot ${dotVariant}`.trim()} aria-hidden="true" />
          <label className="rm-sr-only" htmlFor={sceneSelectId}>
            {t("Scene", "场景")}
          </label>
          <select
            id={sceneSelectId}
            className="rm-select rm-player-select"
            aria-label={t("Scene", "场景")}
            value={scene}
            disabled={connecting || !!pose || !scene}
            onChange={(e) => {
              setScene(e.currentTarget.value);
              setError((current) => (current === "config" ? current : undefined));
            }}
          >
            {choices.length ? (
              choices.map((name) => (
                <option key={name} value={name}>
                  {sceneLabel(name)}
                </option>
              ))
            ) : (
              <option value="">
                {isLoadingConfig
                  ? t("Loading…", "加载中…")
                  : hasNoScenes
                    ? t("No scenes", "暂无场景")
                    : t("Unavailable", "不可用")}
              </option>
            )}
          </select>
        </div>

        <div className="rm-player-actions">
          {connecting ? (
            <button type="button" className="rm-btn rm-player-action" onClick={disconnect}>
              <span>{t("Cancel", "取消")}</span>
            </button>
          ) : pose ? (
            <button type="button" className="rm-btn rm-player-action" onClick={disconnect}>
              <IconUnplug size={15} />
              <span>{t("Disconnect", "断开")}</span>
            </button>
          ) : null}

          {canFullscreen && (
            <button
              type="button"
              className="rm-icon-btn rm-player-icon-btn"
              aria-label={fullscreen ? t("Exit fullscreen", "退出全屏") : t("Fullscreen", "全屏")}
              aria-pressed={fullscreen}
              title={fullscreen ? t("Exit fullscreen", "退出全屏") : t("Fullscreen", "全屏")}
              onClick={() => void toggleFullscreen()}
            >
              {fullscreen ? <IconMinimize size={16} /> : <IconMaximize size={16} />}
            </button>
          )}
        </div>
      </div>

      {error && (
        <div role="alert" className="rm-alert rm-player-alert">
          <IconAlertCircle size={15} className="rm-player-alert-icon" />
          <span className="rm-player-alert-text">{messages[error]}</span>
        </div>
      )}

      <div
        ref={viewportRef}
        className="rm-player-stage"
        tabIndex={pose ? 0 : undefined}
        aria-label={t("MuJoCo replay", "MuJoCo 回放")}
        onKeyDown={handleStageKeyDown}
      >
        <video
          ref={video}
          autoPlay
          playsInline
          muted
          aria-label={t("MuJoCo replay", "MuJoCo 回放")}
          className={
            "rm-player-video" +
            (pose ? " is-interactive" : "") +
            (dragging ? " is-dragging" : "")
          }
          onPointerDown={(e) => {
            if (!pose || !e.isPrimary) return;
            if (e.pointerType === "mouse" && e.button !== 0) return;
            drag.current = {
              x: e.clientX,
              y: e.clientY,
              azimuth: pose.azimuth,
              elevation: pose.elevation,
            };
            setDragging(true);
            e.currentTarget.setPointerCapture(e.pointerId);
            viewportRef.current?.focus({ preventScroll: true });
          }}
          onPointerMove={(e) => {
            const origin = drag.current;
            if (!origin || !e.isPrimary) return;
            const a = origin.azimuth + (e.clientX - origin.x) * 0.6;
            update({
              azimuth: ((a % 360) + 360) % 360,
              elevation: Math.min(85, Math.max(-85, origin.elevation + (e.clientY - origin.y) * 0.4)),
            });
          }}
          onPointerUp={(e) => {
            if (!e.isPrimary) return;
            drag.current = null;
            setDragging(false);
          }}
          onPointerCancel={() => {
            drag.current = null;
            setDragging(false);
          }}
          onLostPointerCapture={() => {
            drag.current = null;
            setDragging(false);
          }}
        />

        {!pose && (
          <div
            className={
              "rm-player-overlay" +
              (isLoadingConfig || connecting || hasNoScenes ? " rm-player-overlay--passive" : "")
            }
          >
            {isLoadingConfig || connecting ? (
              <>
                <span className="rm-spinner" aria-hidden="true" />
                <span role="status" className="rm-player-status-label">
                  {connecting ? t("Connecting…", "正在连接…") : t("Loading…", "加载中…")}
                </span>
              </>
            ) : hasNoScenes ? (
              <>
                <div className="rm-player-emblem" aria-hidden="true">
                  <IconCube size={22} />
                </div>
                <span role="status" className="rm-player-status-label">
                  {t("No scenes", "暂无场景")}
                </span>
              </>
            ) : (
              <>
                {error === "config" ? (
                  <button
                    type="button"
                    className="rm-btn rm-btn-primary rm-player-launch"
                    onClick={() => setRetry((count) => count + 1)}
                  >
                    <IconRefresh size={14} />
                    <span>{t("Retry", "重试")}</span>
                  </button>
                ) : (
                  scene && (
                    <button
                      type="button"
                      className="rm-btn rm-btn-primary rm-player-launch"
                      onClick={() => void connect()}
                    >
                      <IconPlay size={14} />
                      <span>{t("Play", "播放")}</span>
                    </button>
                  )
                )}
              </>
            )}
          </div>
        )}
      </div>

      {pose && (
        <div className="rm-player-dock">
          <div className="rm-player-transport">
            <div className="rm-player-playback">
              <button
                type="button"
                className="rm-btn rm-btn-primary rm-player-play-btn"
                aria-label={pose.paused ? t("Play", "播放") : t("Pause", "暂停")}
                title={pose.paused ? t("Play", "播放") : t("Pause", "暂停")}
                onClick={() => update({ paused: !pose.paused })}
              >
                {pose.paused ? (
                  <IconPlay size={15} className="rm-player-play-icon" />
                ) : (
                  <IconPause size={15} />
                )}
              </button>

              <button
                type="button"
                className="rm-icon-btn rm-player-icon-btn"
                disabled={clampedFrame <= 0}
                aria-label={t("Previous frame", "上一帧")}
                title={t("Previous frame", "上一帧")}
                onClick={() => stepFrame(-1)}
              >
                <IconStepBack size={16} />
              </button>

              <button
                type="button"
                className="rm-icon-btn rm-player-icon-btn"
                disabled={clampedFrame >= maxFrame}
                aria-label={t("Next frame", "下一帧")}
                title={t("Next frame", "下一帧")}
                onClick={() => stepFrame(1)}
              >
                <IconStepForward size={16} />
              </button>
            </div>

            <div className="rm-player-scrubber">
              <input
                type="range"
                className="rm-player-range"
                min={0}
                max={maxFrame}
                value={clampedFrame}
                disabled={maxFrame === 0}
                aria-label={t("Frame", "帧")}
                aria-valuetext={`${pose.frames > 0 ? clampedFrame + 1 : 0} / ${pose.frames}`}
                style={{ "--rm-fill": `${framePct}%` } as CSSProperties}
                onChange={(e) => update({ frame: e.currentTarget.valueAsNumber, paused: true })}
              />
            </div>

            <div className="rm-player-readout">
              <span>
                {pose.frames > 0 ? clampedFrame + 1 : 0} / {pose.frames}
              </span>
              <span className="rm-player-readout-sep" aria-hidden="true">
                ·
              </span>
              <span>{elapsedSeconds.toFixed(2)}s</span>
            </div>
          </div>

          <div className="rm-player-camera">
            <div className="rm-player-zoom-group">
              <button
                type="button"
                className="rm-icon-btn rm-player-icon-btn"
                disabled={clampedZoom <= ZOOM_MIN + 1e-6}
                aria-label={t("Zoom out", "缩小")}
                title={t("Zoom out", "缩小")}
                onClick={() => stepZoom(-ZOOM_STEP)}
              >
                <IconZoomOut size={16} />
              </button>

              <input
                type="range"
                className="rm-player-range rm-player-zoom-range"
                min={ZOOM_MIN}
                max={ZOOM_MAX}
                step={0.05}
                value={clampedZoom}
                aria-label={t("Zoom", "缩放")}
                aria-valuetext={`${Math.round(clampedZoom * 100)}%`}
                style={{ "--rm-fill": `${zoomPct}%` } as CSSProperties}
                onChange={(e) => update({ zoom: clampZoom(e.currentTarget.valueAsNumber) })}
              />

              <button
                type="button"
                className="rm-icon-btn rm-player-icon-btn"
                disabled={clampedZoom >= ZOOM_MAX - 1e-6}
                aria-label={t("Zoom in", "放大")}
                title={t("Zoom in", "放大")}
                onClick={() => stepZoom(ZOOM_STEP)}
              >
                <IconZoomIn size={16} />
              </button>

              <span className="rm-player-zoom-value">{Math.round(clampedZoom * 100)}%</span>
            </div>

            <button
              type="button"
              className="rm-btn rm-btn-ghost rm-player-reset-btn"
              aria-label={t("Reset view", "重置视角")}
              title={t("Reset view", "重置视角")}
              onClick={() => update(DEFAULT_VIEW)}
            >
              <IconRotateCcw size={14} />
              <span className="rm-player-reset-label">{t("Reset view", "重置视角")}</span>
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
