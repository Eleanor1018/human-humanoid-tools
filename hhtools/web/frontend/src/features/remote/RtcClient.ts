import { requestJson } from "@/lib/api";

export type RtcFetcher = (input: string, init?: RequestInit) => Promise<Response>;

export interface RtcConfig {
  scenes: string[];
  iceServers: RTCIceServer[];
}

export interface RtcPose {
  frame: number;
  frames: number;
  fps: number;
  paused: boolean;
  azimuth: number;
  elevation: number;
  zoom: number;
}

export type RtcControl = Partial<Omit<RtcPose, "frames" | "fps">>;

export function loadRtcConfig(url: string, fetcher: RtcFetcher, signal: AbortSignal) {
  return requestJson<RtcConfig>(
    url + "/config",
    { cache: "no-store", signal },
    (input, init) => fetcher(String(input), init),
  );
}

function gatherIce(pc: RTCPeerConnection, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    function finish() {
      window.clearTimeout(timer);
      pc.removeEventListener("icegatheringstatechange", check);
      signal.removeEventListener("abort", finish);
      if (!signal.aborted && pc.iceGatheringState === "complete") resolve();
      else reject(new Error("ICE gathering interrupted"));
    }
    function check() {
      if (pc.iceGatheringState === "complete" || signal.aborted) finish();
    }
    const timer = window.setTimeout(finish, 12000);
    signal.addEventListener("abort", finish);
    pc.addEventListener("icegatheringstatechange", check);
    check();
  });
}

/** Own all resources for one click, including an offer that has not completed yet. */
export class RtcClient {
  private pc?: RTCPeerConnection;
  private media?: MediaStream;
  private channel?: RTCDataChannel;
  private id?: string;
  private controller = new AbortController();
  private heartbeat?: number;
  private timeout?: number;
  private flush?: number;
  private pending: RtcControl = {};

  constructor(
    private url: string,
    private fetcher: RtcFetcher,
    private video: HTMLVideoElement,
    private onPose: (pose: RtcPose) => void,
    private onFailure: () => void,
  ) {}

  private fail = () => {
    if (!this.controller.signal.aborted) {
      this.close();
      this.onFailure();
    }
  };

  async connect(config: RtcConfig, scene: string) {
    const { signal } = this.controller;
    const pc = this.pc = new RTCPeerConnection({ iceServers: config.iceServers });
    this.timeout = window.setTimeout(this.fail, 45000);
    pc.onconnectionstatechange = () => {
      if (["failed", "disconnected", "closed"].includes(pc.connectionState)) this.fail();
    };
    pc.ontrack = ({ track }) => {
      if (signal.aborted) return;
      this.media = new MediaStream([track]);
      this.video.srcObject = this.media;
      void this.video.play().catch(this.fail);
      track.onended = this.fail;
    };
    pc.addTransceiver("video", { direction: "recvonly" });
    const channel = this.channel = pc.createDataChannel("control");
    channel.onclose = this.fail;
    channel.onerror = this.fail;
    channel.onopen = () => {
      if (signal.aborted) return;
      this.heartbeat = window.setInterval(() => {
        if (channel.readyState === "open" && channel.bufferedAmount < 16384) channel.send("ping");
      }, 10000);
    };
    channel.onmessage = ({ data }) => {
      if (signal.aborted) return;
      try {
        const pose: RtcPose = JSON.parse(data);
        window.clearTimeout(this.timeout);
        this.timeout = window.setTimeout(this.fail, 15000);
        this.onPose(pose);
      } catch {
        this.fail();
      }
    };

    await pc.setLocalDescription(await pc.createOffer());
    await gatherIce(pc, signal);
    if (signal.aborted) return;
    // Once submitted, collect even a late session ID so it can be released.
    const answer = await requestJson<RTCSessionDescriptionInit & { id: string }>(
      this.url + "/offer",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ scene, type: "offer", sdp: pc.localDescription?.sdp }),
        signal: AbortSignal.timeout(30000),
      },
      (input, init) => this.fetcher(String(input), init),
    );
    this.id = answer.id;
    if (signal.aborted) {
      this.release();
      return;
    }
    await pc.setRemoteDescription({ type: answer.type, sdp: answer.sdp });
  }

  /** Coalesce high-rate pointer and slider events without dropping the final position. */
  send(control: RtcControl) {
    if (this.channel?.readyState !== "open") return;
    Object.assign(this.pending, control);
    if (this.flush !== undefined) return;
    this.flush = window.setTimeout(() => {
      this.flush = undefined;
      const channel = this.channel;
      if (channel?.readyState !== "open") return;
      if (channel.bufferedAmount >= 16384) {
        this.send({});
        return;
      }
      channel.send(JSON.stringify(this.pending));
      this.pending = {};
    }, 33);
  }

  input(message: object) {
    const channel = this.channel;
    if (channel?.readyState !== "open") return;
    if (channel.bufferedAmount > 65536) return this.fail();
    channel.send(JSON.stringify(message));
  }

  private release() {
    if (!this.id) return;
    const url = this.url + "/sessions/" + encodeURIComponent(this.id);
    this.id = undefined;
    void this.fetcher(url, { method: "DELETE", keepalive: true }).catch(() => {});
  }

  close() {
    if (this.controller.signal.aborted) return;
    this.controller.abort();
    window.clearInterval(this.heartbeat);
    window.clearTimeout(this.timeout);
    window.clearTimeout(this.flush);
    this.channel?.close();
    this.pc?.close();
    if (this.video.srcObject === this.media) this.video.srcObject = null;
    this.release();
  }
}
