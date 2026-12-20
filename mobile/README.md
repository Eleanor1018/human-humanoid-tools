# HHTools on mobile

| Client | UI | Playback | Build |
| --- | --- | --- | --- |
| iPhone and iPad | SwiftUI | WebRTC with Metal | [iOS project](ios/) |
| Android | Kotlin and Jetpack Compose Material 3 | WebRTC with SurfaceViewRenderer | [Android project](android/) |

## Connect

Start a [remote workspace](../docs/remote.md) and give the device its private HTTPS origin, for example `https://motion.example.org`. Enter the researcher's user token in the credential field. The token is kept in memory. A new process requires a fresh sign-in. Keep the worker credential on the worker.

The device needs a route to the controller and a trusted certificate. A phone’s loopback address points to the phone itself. The controller can remain bound to its own loopback interface behind a private HTTPS proxy. For media on restricted networks, configure the controller’s [TURN relay](../docs/webrtc.md#network-and-access).

## Verify a connection

1. Compare the available task types and assets with the project catalog in the browser.
2. Submit a short inspection. Return to the task list from another client using the same project. Check that the completed job is visible and its summary downloads.
3. On a project configured for RP1 playback, open a completed retarget task with a motion artifact. Pause playback, seek to the last frame, then close the player. The controller should release the streaming session.
4. With [application streaming](../docs/webrtc.md#stream-a-full-hhtools-instance) enabled, open the scene picker and select the WebUI. Tap or drag on the video, then disconnect. A browser is required for remote keyboard input.
5. Sign out. Running jobs stay on the worker. Cancellation is a separate action.

The apps use the same [project API](../docs/remote-control.md) and WebRTC signaling routes as the browser. The operator registers assets, solver IDs, and checkpoint IDs before use.
