package org.roboparty.hhtools

import android.content.Context
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import java.io.IOException
import java.nio.ByteBuffer
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeout
import org.json.JSONArray
import org.json.JSONObject
import org.webrtc.DataChannel
import org.webrtc.DefaultVideoDecoderFactory
import org.webrtc.EglBase
import org.webrtc.IceCandidate
import org.webrtc.MediaConstraints
import org.webrtc.MediaStream
import org.webrtc.MediaStreamTrack
import org.webrtc.PeerConnection
import org.webrtc.PeerConnectionFactory
import org.webrtc.RendererCommon
import org.webrtc.RtpTransceiver
import org.webrtc.SdpObserver
import org.webrtc.SessionDescription
import org.webrtc.SurfaceViewRenderer
import org.webrtc.VideoTrack

data class Pose(
    val frame: Int, val frames: Int, val fps: Double, val paused: Boolean,
    val azimuth: Float, val elevation: Float, val zoom: Float,
) {
    companion object {
        fun parse(value: String): Pose = with(JSONObject(value)) {
            Pose(
                getInt("frame"), getInt("frames"), getDouble("fps"), getBoolean("paused"),
                getDouble("azimuth").toFloat(), getDouble("elevation").toFloat(),
                getDouble("zoom").toFloat(),
            ).also {
                require(it.frame in 0 until it.frames && it.fps > 0 && it.fps.isFinite())
                require(it.azimuth in -360f..360f && it.elevation in -85f..85f && it.zoom in 0.25f..4f)
            }
        }
    }
}

private fun servers(config: JSONObject) = config.getJSONArray("iceServers").mapObjects { item ->
    val urls = when (val raw = item.get("urls")) {
        is JSONArray -> raw.strings()
        is String -> listOf(raw)
        else -> throw IOException()
    }
    require(urls.isNotEmpty() && urls.all { it.substringBefore(':') in listOf("stun", "stuns", "turn", "turns") })
    PeerConnection.IceServer.builder(urls)
        .setUsername(item.optString("username"))
        .setPassword(item.optString("credential"))
        .createIceServer()
}

private suspend fun sdp(start: (SdpObserver) -> Unit): SessionDescription? =
    suspendCancellableCoroutine { result ->
        start(object : SdpObserver {
            override fun onCreateSuccess(description: SessionDescription) = result.resume(description)
            override fun onSetSuccess() = result.resume(null)
            override fun onCreateFailure(reason: String) = result.resumeWithException(IOException())
            override fun onSetFailure(reason: String) = result.resumeWithException(IOException())
        })
    }

/** All native lifetimes belong to one foreground playback coroutine. */
class ReplayStream(private val client: Remote, context: Context) {
    val view = SurfaceViewRenderer(context)
    private val gathered = CompletableDeferred<Unit>()
    private val messages = Channel<String>(Channel.CONFLATED)
    private var pending = JSONObject()
    var appReady by mutableStateOf(false)
        private set
    private var isApp = false
    private val pointer = ArrayDeque<JSONObject>()

    fun touch(type: String, x: Float, y: Float) {
        if (!appReady) return
        if (type == "move" && pointer.lastOrNull()?.optString("type") == type) pointer.removeLast()
        if (pointer.size >= 64) {
            messages.close(IOException())
            return
        }
        pointer.addLast(JSONObject().put("type", type)
            .put("x", x.coerceIn(0f, 1f)).put("y", y.coerceIn(0f, 1f)))
    }

    private fun receive(message: String, onPose: (Pose) -> Unit) {
        if (isApp) {
            require(JSONObject(message).getBoolean("ready"))
            appReady = true
        } else {
            onPose(Pose.parse(message))
        }
    }

    fun send(vararg fields: Pair<String, Any>) {
        fields.forEach { (name, value) -> pending.put(name, value) }
    }

    private val connectionEvents = object : PeerConnection.Observer {
        override fun onSignalingChange(state: PeerConnection.SignalingState) = Unit
        override fun onIceConnectionChange(state: PeerConnection.IceConnectionState) = Unit
        override fun onIceConnectionReceivingChange(receiving: Boolean) = Unit
        override fun onIceCandidate(candidate: IceCandidate) = Unit
        override fun onIceCandidatesRemoved(candidates: Array<out IceCandidate>) = Unit
        override fun onAddStream(stream: MediaStream) = Unit
        override fun onRemoveStream(stream: MediaStream) = Unit
        override fun onDataChannel(channel: DataChannel) = Unit
        override fun onRenegotiationNeeded() = Unit

        override fun onConnectionChange(state: PeerConnection.PeerConnectionState) {
            when (state) {
                PeerConnection.PeerConnectionState.FAILED,
                PeerConnection.PeerConnectionState.DISCONNECTED,
                PeerConnection.PeerConnectionState.CLOSED -> messages.close(IOException())
                else -> Unit
            }
        }

        override fun onIceGatheringChange(state: PeerConnection.IceGatheringState) {
            if (state == PeerConnection.IceGatheringState.COMPLETE) gathered.complete(Unit)
        }
    }

    private val controls = object : DataChannel.Observer {
        override fun onStateChange() = Unit
        override fun onBufferedAmountChange(amount: Long) = Unit
        override fun onMessage(buffer: DataChannel.Buffer) {
            if (buffer.binary || buffer.data.remaining() > 2048) {
                messages.close(IOException())
                return
            }
            val bytes = ByteArray(buffer.data.remaining())
            buffer.data.get(bytes)
            messages.trySend(bytes.decodeToString())
        }
    }

    private suspend fun listen(channel: DataChannel, onPose: (Pose) -> Unit): Unit = coroutineScope {
        fun transmit(message: String): Boolean {
            if (channel.state() == DataChannel.State.CLOSED) throw IOException()
            if (channel.state() != DataChannel.State.OPEN || channel.bufferedAmount() >= 16384) return false
            return channel.send(DataChannel.Buffer(ByteBuffer.wrap(message.encodeToByteArray()), false))
        }
        launch {
            while (isActive) {
                delay(10_000)
                transmit("ping")
            }
        }
        launch {
            while (isActive) {
                delay(33)
                while (pointer.isNotEmpty() && transmit(pointer.first().toString())) {
                    pointer.removeFirst()
                }
                if (pending.length() > 0 && transmit(pending.toString())) pending = JSONObject()
            }
        }
        while (isActive) {
            receive(withTimeout(15_000) { messages.receive() }, onPose)
        }
    }

    suspend fun play(scene: String, config: JSONObject, onPose: (Pose) -> Unit) {
        isApp = scene.startsWith("app-")
        val ice = servers(config)
        val context = view.context.applicationContext
        PeerConnectionFactory.initialize(PeerConnectionFactory.InitializationOptions.builder(context)
            .setEnableInternalTracer(false).createInitializationOptions())
        val egl = EglBase.create()
        var factory: PeerConnectionFactory? = null
        var peer: PeerConnection? = null
        var control: DataChannel? = null
        var track: VideoTrack? = null
        var sessionId: String? = null
        try {
            view.init(egl.eglBaseContext, null)
            view.setScalingType(RendererCommon.ScalingType.SCALE_ASPECT_FIT)
            factory = PeerConnectionFactory.builder()
                .setVideoDecoderFactory(DefaultVideoDecoderFactory(egl.eglBaseContext))
                .createPeerConnectionFactory()
            val rtc = PeerConnection.RTCConfiguration(ice).apply {
                sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN
            }
            val pc = checkNotNull(factory.createPeerConnection(rtc, connectionEvents))
            peer = pc
            pc.setAudioPlayout(false)
            pc.setAudioRecording(false)
            pc.addTransceiver(MediaStreamTrack.MediaType.MEDIA_TYPE_VIDEO,
                RtpTransceiver.RtpTransceiverInit(RtpTransceiver.RtpTransceiverDirection.RECV_ONLY))
            control = pc.createDataChannel("control", DataChannel.Init())
            control.registerObserver(controls)
            withTimeout(45_000) {
                val offer = checkNotNull(sdp { pc.createOffer(it, MediaConstraints()) })
                sdp { pc.setLocalDescription(it, offer) }
                withTimeout(12_000) { gathered.await() }
                val answer = client.offer(scene, pc.localDescription.description)
                sessionId = answer.getString("id")
                require(answer.getString("type") == "answer")
                val description = SessionDescription(SessionDescription.Type.ANSWER, answer.getString("sdp"))
                sdp { pc.setRemoteDescription(it, description) }
                val video = pc.receivers.mapNotNull { it.track() as? VideoTrack }.single()
                track = video
                video.addSink(view)
                receive(messages.receive(), onPose)
            }
            listen(control, onPose)
        } finally {
            sessionId?.let(client::release)
            messages.close()
            track?.removeSink(view)
            control?.unregisterObserver()
            control?.close()
            control?.dispose()
            peer?.dispose()
            factory?.dispose()
            view.release()
            egl.release()
        }
    }
}
