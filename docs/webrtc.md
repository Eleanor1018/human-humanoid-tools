# WebRTC in HHTools

## Stream a full HHTools instance

The interaction follows the [NVIDIA Isaac Sim livestream client model](https://docs.isaacsim.omniverse.nvidia.com/latest/installation/manual_livestream_clients.html).
A remote machine runs the application. One viewer at a time receives its
video and sends input back. A separate signaling service authenticates the
viewer. Disconnecting releases the stream and leaves queue workers alone.

HHTools uses its own signaling and WebRTC data channel. NVIDIA clients and
the Omniverse streaming SDK have a different wire protocol. This implementation
captures a sandboxed Chromium page at 1280 × 720 and passes frames to aiortc
on demand with a 24 fps ceiling. Rendering and software encoding can limit
frame rate. There is no NVENC dependency or hardware acceleration guarantee.

**Access boundary.** Streaming grants interactive access to everything the
dedicated WebUI account can do, including access to its assets, local paths
and jobs. A project token controls admission. Per-task allowlists in the
remote queue do not restrict actions inside that WebUI. Use a separate OS
account or container with only the intended files and permissions. Only
enable this mode for trusted project members. Use the replay viewer below for
read-only inspection. Keep the WebUI on loopback and expose only the
authenticated workspace through private HTTPS.

Start from the [local workspace setup](remote.md#run-locally). Install the
extras together before installing optional adapters.

```sh
uv sync --locked --extra web --extra stream --extra retarget --extra workspace-agent
.venv/bin/python -m playwright install chromium
.venv/bin/hhtools web --host 127.0.0.1 --port 18209 --source assets/motions
```

Merge this configuration into the controller's existing `rtc` object,
preserving any replay scenes, session limits and relay configuration. The
port belongs to the dedicated local WebUI. The controller and WebUI must
share the same loopback network.

```json
{
  "applications": {
    "HHTools": {"project": "research", "port": 18209, "channel": "chromium"}
  }
}
```

Use `"channel":"chrome"` for an installed Chrome. Run Chromium under an
unprivileged account with sandbox support. Launch one controller process
for the instance with `.venv/bin/hhtools remote serve .cache/lab/server.json`.
Assign a distinct port per instance. A single controller enforces exclusivity.

- In the browser, sign in and select **Stream → HHTools → Connect**. Click
  the video for keyboard focus. Pointer, wheel and keyboard events return
  over the ordered `control` data channel. Fullscreen is local to the client.
- In the native player select the application by name. Taps and single-finger
  drags operate the remote cursor. Use a browser when keyboard input is needed.
- `GET /api/remote/v1/rtc/config` lists allowed application names. Prefix the
  name with `app-` when posting the receive-only offer. The server publishes
  readiness and dimensions. It sends no microphone or host desktop stream.
  New viewers get HTTP 409 for a busy instance or 429 at the global limit.
- Disconnect sends a session DELETE and closes the ephemeral browser context.
  The dedicated WebUI process stays up. Browser-local state can reset on the
  next connection. For remote networks see [network and access](#network-and-access).

## MuJoCo replay


Select a completed retarget job on a computer or phone. Open **Motion preview**,
select its `job-…` scene and press **Connect**. Drag the picture to orbit, use
**Zoom** for distance and drag the timeline to pause on a specific pose. The
player shows the frame number and original clip time. **Disconnect** releases
the viewer. It leaves worker jobs running.

For a robot-only MJCF, the viewer adds a half-metre reference grid and lighting
to the rendered scene. Ground height is shown at world Z = 0. The grid creates
no contacts or collisions. Resetting the view fits the projected robot bounds.

The controller reads a verified motion, evaluates each pose with `mj_forward`
and streams rendered frames. The player controls only the replay timeline and
camera. A running training job reports progress and metrics over HTTP. The
viewer does not stream the trainer’s desktop or send hardware commands.

## Configure a scene

Install the optional renderer on the controller.

```bash
uv sync --extra rtc
uv run --extra rtc hhtools remote serve /absolute/path/workspace.json
```

Merge the following fields into an existing [remote workspace](./remote-control.md)
configuration. Keep the database, artifact root, credentials and existing task
permissions. Substitute real paths readable by the controller.

```json
{
  "projects": {
    "lab": {
      "tasks": {"retarget": ["clip01"]},
      "replay_xml": "/srv/models/robot.xml"
    }
  },
  "rtc": {
    "scenes": {
      "demo": {"projects": ["lab"]},
      "walk": {
        "projects": ["lab"],
        "xml": "/srv/models/robot.xml",
        "trajectory": "/srv/motions/walk.npz"
      }
    },
    "max_sessions": 2,
    "ice_servers": []
  }
}
```

- `demo` uses a built-in articulated model and needs no asset files. Each real
  scene pairs an operator-managed MJCF with a trusted robot NPZ. The XML may
  reference mesh files, so keep its asset tree together.
- `replay_xml` enables project job previews. The controller checks ownership,
  successful completion, byte count and SHA-256 of `motion.npz`, then hands the
  same immutable bytes to the renderer. The `job-` prefix is reserved.
  Omitting `replay_xml` leaves the configured static scenes available.
- On headless Linux set `MUJOCO_GL=osmesa` for a configured software renderer
  or `MUJOCO_GL=egl` for an assigned graphics device before launching Python.
  Each viewer owns one render thread through cleanup, as required by the
  [MuJoCo rendering API](https://mujoco.readthedocs.io/en/stable/python.html#rendering).

## Data contract

| Field | Expected value |
| --- | --- |
| `joint_q` | Finite real array `[frames, 7 + joint_count]` with XYZ, root quaternion and scalar joint positions |
| `dof_names` | Unique string names for the scalar columns, matching every MJCF hinge and slide joint |
| `root_quat_format` | Scalar `xyzw` or `wxyz`. The loader normalizes and writes MuJoCo `wxyz` |
| `sample_rate` or `fps` | Positive Hz up to 1000. Both values must agree if present |

The model needs one leading free root. Each joint maps by name to its
`jnt_qposadr`. Use the matching model variant, including hand joints when the
file contains them. The loader rejects pickled arrays, zero root orientations
and mismatched names. A clip is limited to 300,000 frames and 512 qpos columns.
The archive, uncompressed contents and float64 pose buffer each have a 128 MiB
limit. Real-time playback skips display frames when necessary while preserving
the original clip clock. Pausing and seeking can display every individual pose.

## Network and access

Use one controller process behind authenticated HTTPS for remote browsers.
The API serves the page and signaling under the same origin. HTTP forwarding
alone does not create a route for media. With an empty ICE list, both peers
use local candidates without a public STUN service. For separate networks,
configure an approved TURN relay and make its transport reachable by both
peers. A typical `ice_servers` entry follows the browser format.

```json
{"urls":"turn:relay.example.org:3478?transport=udp","username":"temporary-user","credential":"temporary-password"}
```

Use short-lived, scoped credentials. Every authenticated viewer receives the
configured ICE entries, so keep relay administration secrets out of this list.
The browser requests receive-only video and opens a `control` data channel.
It never needs camera or microphone permission. This follows the
[aiortc signaling example](https://github.com/aiortc/aiortc/tree/main/examples/server)
and the [WebRTC browser API](https://www.w3.org/TR/webrtc/).

All routes below require a user bearer under `/api/remote/v1/rtc`.

| Request | Result |
| --- | --- |
| `GET /config` | Authorized static scene IDs and `iceServers` |
| `POST /offer` | Send `{type:"offer",sdp,scene}` after ICE gathering. Receive `{type:"answer",sdp,id}` |
| `DELETE /sessions/{id}` | Close a session owned by the same project and subject |

The data channel accepts `ping` and JSON controls such as
`{"frame":0,"paused":true,"azimuth":115,"elevation":-12,"zoom":1}`.
Frames are zero-based on the wire. Azimuth spans −360 to 360 degrees,
elevation −85 to 85 degrees and zoom 0.25 to 4. The server sends the current
view plus `frames`, `fps` and `paused` at up to 10 Hz. Playback is 640 × 360 at
up to 30 fps. Each session keeps at most one render request in flight and
coalesces repeated paused frames. A viewer closes on peer failure, control
channel closure, 45 seconds without client messages, credential expiry or one
hour, whichever occurs first.

## Verify locally

```bash
uv run --extra dev --extra rtc pytest -q tests/test_rtc.py
cd hhtools/web/frontend
npm run typecheck
node --experimental-strip-types --test tests/remote.test.ts
```

The loopback test exchanges actual SDP, decodes video and checks that seeking
and zooming change the pixels. Headless Linux needs a configured GL backend to
run the rendering tests. A successful loopback proves local rendering and
transport. Test a phone on the intended network separately to verify TURN and
firewall routing.
