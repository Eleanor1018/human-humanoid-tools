import { useEffect, useRef, useState } from "react";

import { fieldClass } from "@/components/Field";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import {
  loadRtcConfig,
  RtcClient,
  type RtcConfig,
  type RtcControl,
  type RtcFetcher,
  type RtcPose,
} from "./RtcClient";

interface RtcPlayerProps {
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

export function RtcPlayer({
  baseUrl = "/api/rtc",
  jobScene,
  jobLabel,
  fetcher = fetch,
  locale = "en",
}: RtcPlayerProps) {
  const t = (en: string, zh: string) => locale === "en" ? en : zh;
  const url = baseUrl.replace(/\/$/, "");
  const video = useRef<HTMLVideoElement>(null);
  const client = useRef<RtcClient | null>(null);
  const drag = useRef<Orbit | null>(null);
  const [config, setConfig] = useState<RtcConfig>();
  const [scene, setScene] = useState("");
  const [pose, setPose] = useState<RtcPose>();
  const [connecting, setConnecting] = useState(false);
  const [retry, setRetry] = useState(0);
  const [error, setError] = useState<"config" | "offline" | "busy" | "unavailable" | "missing">();

  // A host may inline its request wrapper. Preserve the active stream across renders.
  const request = useRef(fetcher);
  request.current = fetcher;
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
    void loadRtcConfig(url, request.current, controller.signal).then((settings) => {
      if (controller.signal.aborted) return;
      const scenes = jobScene && !settings.scenes.includes(jobScene)
        ? [jobScene, ...settings.scenes]
        : settings.scenes;
      setConfig({ ...settings, scenes });
      setScene(jobScene || scenes[0] || "");
    }).catch(() => {
      if (!controller.signal.aborted) setError("config");
    }).finally(() => window.clearTimeout(timer));
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      client.current?.close();
      client.current = null;
    };
  }, [url, jobScene, retry]);

  function disconnect() {
    client.current?.close();
    client.current = null;
    drag.current = null;
    setPose(undefined);
    setConnecting(false);
  }

  async function connect() {
    if (!video.current || !config || !scene || client.current) return;
    setError(undefined);
    setConnecting(true);
    const session = new RtcClient(url, request.current, video.current, (next) => {
      setPose(next);
      setConnecting(false);
    }, () => {
      disconnect();
      setError("offline");
    });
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

  const messages = {
    config: t("Could not load replay scenes.", "无法加载回放场景。"),
    offline: t("WebRTC disconnected. Check network access or TURN.", "WebRTC 已断开，请检查网络或 TURN。"),
    missing: t("Replay is unavailable for this project or job.", "此项目或任务暂无可用回放。"),
    busy: t("All replay slots are in use. Try again shortly.", "回放名额已满，请稍后重试。"),
    unavailable: t("The server could not render this scene.", "服务器未能渲染此场景。"),
  };
  function sceneLabel(id: string) {
    if (id !== jobScene) return id;
    const asset = jobLabel || t("Job replay", "任务回放");
    return asset + " · " + id.replace(/^job-/, "").slice(0, 8);
  }

  return (
    <section className="grid min-w-0 gap-2 text-xs text-foreground" aria-label={t("MuJoCo replay", "MuJoCo 回放")}>
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex min-w-0 flex-1 items-center gap-2">
          <span className="shrink-0 font-medium">{t("Scene", "场景")}</span>
          <select
            className={fieldClass + " min-h-10 truncate"}
            value={scene}
            disabled={connecting || !!pose || !scene}
            onChange={(e) => setScene(e.currentTarget.value)}
          >
            {config?.scenes.map((name) => <option key={name} value={name}>{sceneLabel(name)}</option>)}
          </select>
        </label>
        {connecting || pose ? (
          <Button className="min-h-10" onClick={disconnect}>
            {connecting ? t("Cancel", "取消") : t("Disconnect", "断开")}
          </Button>
        ) : error === "config" ? (
          <Button className="min-h-10" onClick={() => setRetry(retry + 1)}>{t("Retry", "重试")}</Button>
        ) : (
          <Button variant="primary" className="min-h-10" disabled={!scene} onClick={connect}>
            {t("Connect", "连接")}
          </Button>
        )}
      </div>
      {error && <p role="alert" className="text-danger">{messages[error]}</p>}
      {config && !config.scenes.length && <p>{t("No scenes available for this project.", "本项目暂无可用场景。")}</p>}
      <div className="relative mx-auto aspect-video w-full overflow-hidden md:max-h-[max(220px,calc(100dvh-350px))] rounded-lg bg-stage-canvas">
        <video
          ref={video}
          autoPlay
          playsInline
          muted
          aria-label={t("MuJoCo replay", "MuJoCo 回放")}
          className={"h-full w-full object-contain " + (pose ? "touch-none cursor-grab active:cursor-grabbing" : "")}
          onPointerDown={(e) => {
            if (!pose || !e.isPrimary) return;
            drag.current = { x: e.clientX, y: e.clientY, azimuth: pose.azimuth, elevation: pose.elevation };
            e.currentTarget.setPointerCapture(e.pointerId);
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
          onLostPointerCapture={() => { drag.current = null; }}
        />
        {!pose && (
          <div role="status" className="pointer-events-none absolute inset-0 grid place-items-center text-muted-foreground">
            {connecting ? t("Connecting…", "正在连接…") : t("MuJoCo replay", "MuJoCo 回放")}
          </div>
        )}
      </div>
      {pose && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <Button className="min-h-10" variant="primary" onClick={() => update({ paused: !pose.paused })}>
              {pose.paused ? t("Play", "播放") : t("Pause", "暂停")}
            </Button>
            <input
              type="range"
              min={0}
              max={pose.frames - 1}
              value={pose.frame}
              className="h-10 min-w-16 flex-1 accent-primary"
              aria-label={t("Frame", "帧")}
              onChange={(e) => update({ frame: e.currentTarget.valueAsNumber, paused: true })}
            />
            <span className="text-muted-foreground tabular-nums">
              {pose.frame + 1} / {pose.frames} · {(pose.frame / pose.fps).toFixed(2)} s
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex min-w-32 flex-1 items-center gap-2">
              {t("Zoom", "缩放")}
              <input
                type="range"
                min={0.25}
                max={4}
                step={0.05}
                value={pose.zoom}
                className="h-10 min-w-12 flex-1 accent-primary"
                onChange={(e) => update({ zoom: e.currentTarget.valueAsNumber })}
              />
            </label>
            <Button className="min-h-10" onClick={() => update({ azimuth: 115, elevation: -12, zoom: 1 })}>
              {t("Reset view", "重置视角")}
            </Button>
          </div>
          <p className="text-muted-foreground">{t("Drag to orbit. Scrub to pause on a pose.", "拖动画面旋转视角，拖动进度条暂停在指定姿态。")}</p>
        </>
      )}
    </section>
  );
}
