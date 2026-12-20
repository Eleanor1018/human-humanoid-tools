import { RtcClient, loadRtcConfig, type RtcFetcher } from "./RtcClient";
import { API } from "./client";

function bindInput(video: HTMLVideoElement, client: RtcClient) {
  const lifetime = new AbortController();
  const options = { signal: lifetime.signal };
  const send = (message: object) => client.input(message);
  const buttons = ["left", "middle", "right"];
  function point(event: MouseEvent) {
    const bounds = video.getBoundingClientRect();
    const w = Math.min(bounds.width, bounds.height * 16 / 9);
    const h = w * 9 / 16;
    const clamp = (n: number) => Math.max(0, Math.min(1, n));
    return {
      x: clamp((event.clientX - bounds.left - (bounds.width - w) / 2) / w),
      y: clamp((event.clientY - bounds.top - (bounds.height - h) / 2) / h),
    };
  }
  const held = new Map<string, string>();
  const reset = () => { held.clear(); send({ type: "reset" }); };
  video.addEventListener("compositionend", event => {
    if (event.data) send({ type:"text", text:event.data.slice(0,96) });
  }, options);
  window.addEventListener("pagehide", () => client.close(), options);
  video.addEventListener("contextmenu", e => e.preventDefault(), options);
  video.addEventListener("blur", reset, options);
  video.addEventListener("pointercancel", reset, options);
  window.addEventListener("blur", reset, options);
  let lastMove = 0;
  video.addEventListener("pointermove", e => {
    if (e.isPrimary && performance.now() - lastMove > 16) {
      lastMove = performance.now();
      send({ type: "move", ...point(e) });
    }
  }, options);
  for (const type of ["down", "up"] as const) {
    video.addEventListener(type === "down" ? "pointerdown" : "pointerup", e => {
      if (!e.isPrimary || !buttons[e.button]) return;
      e.preventDefault();
      if (type === "down") {
        video.focus();
        video.setPointerCapture(e.pointerId);
      }
      send({ type, button: buttons[e.button], ...point(e) });
    }, options);
    video.addEventListener(type === "down" ? "keydown" : "keyup", e => {
      if (e.isComposing || e.key === "Escape" || e.key === "Tab") return;
      if (type === "up") {
        const key = held.get(e.code);
        held.delete(e.code);
        if (key) {
          e.preventDefault();
          send({type:"keyUp", key});
        }
        return;
      }
      if (e.metaKey || e.ctrlKey) {
        if (!["a","z","y","Control","Meta"].includes(e.key)) return;
      }
      if (e.key.length === 1 && e.key.charCodeAt(0) > 126) {
        if (type === "down") send({type:"text", text:e.key});
        return;
      }
      e.preventDefault();
      const key = held.get(e.code) ?? e.key;
      held.set(e.code, key);
      send({ type: "keyDown", key });
    }, options);
  }
  video.addEventListener("wheel", e => {
    e.preventDefault();
    const scale = (v: number) => Math.min(2048, Math.max(-2048, v * (e.deltaMode ? 16 : 1)));
    send({type:"wheel", ...point(e), dx:scale(e.deltaX), dy:scale(e.deltaY)});
  }, { ...options, passive:false });
  return () => lifetime.abort();
}

export async function startApplication(
  fetcher: RtcFetcher, id: string, video: HTMLVideoElement, onError: () => void,
) {
  const url = API + "/rtc";
  const config = await loadRtcConfig(url, fetcher, AbortSignal.timeout(12000));
  let release = () => {};
  let ready!: () => void;
  let reject!: () => void;
  const connected = new Promise<void>((resolve, fail) => {
    ready = resolve;
    reject = () => fail(new Error("Stream closed"));
  });
  const client = new RtcClient(url, fetcher, video, ready, () => {
    release();
    reject();
    onError();
  });
  try {
    await Promise.all([client.connect(config, "app-" + id), connected]);
    release = bindInput(video, client);
    video.focus();
    return () => { release(); client.close(); };
  } catch (error) {
    client.close();
    throw error;
  }
}
