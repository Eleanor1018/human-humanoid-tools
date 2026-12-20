package org.roboparty.hhtools

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.draw.shadow
import androidx.compose.foundation.border
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.TimeoutCancellationException
import org.json.JSONObject
import kotlin.math.roundToInt

@Composable
fun ReplayScreen(api: Remote, jobScene: String?, asset: String?, onBack: () -> Unit) {
    val context = LocalContext.current
    var settings by remember { mutableStateOf<JSONObject?>(null) }
    var scenes by remember { mutableStateOf(emptyList<String>()) }
    var scene by remember { mutableStateOf("") }
    var selecting by remember { mutableStateOf(false) }
    var session by remember { mutableStateOf<ReplayStream?>(null) }
    var pose by remember { mutableStateOf<Pose?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var attempt by remember { mutableIntStateOf(0) }
    fun label(id: String) = if (id == jobScene) asset ?: id else id
    fun stop() {
        session = null
        pose = null
    }
    BackHandler { if (selecting) selecting = false else onBack() }
    LifecycleEventEffect(Lifecycle.Event.ON_STOP) { stop() }
    LaunchedEffect(attempt) {
        error = null
        try {
            val result = api.scenes()
            scenes = (listOfNotNull(jobScene) + result.getJSONArray("scenes").strings()).distinct()
            scene = scenes.firstOrNull().orEmpty()
            settings = result
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            error = "无法加载场景"
        }
    }
    val current = session
    if (current != null) {
        LaunchedEffect(current) {
            try {
                current.play(scene, checkNotNull(settings)) { pose = it }
            } catch (e: Exception) {
                if (e is CancellationException && e !is TimeoutCancellationException) throw e
                if (session === current) {
                    stop()
                    error = when ((e as? ApiFailure)?.status) {
                        429 -> "回放名额已满，请稍后重试"
                        404 -> "此回放不可用"
                        503 -> "场景渲染失败"
                        else -> "回放连接已断开"
                    }
                }
            }
        }
    }
    BoxWithConstraints(Modifier.fillMaxSize()) {
        val compact = maxWidth > maxHeight && maxHeight < 500.dp
        val stageWidth = if (compact) {
            ((maxHeight - 204.dp).coerceAtLeast(120.dp) * (16f / 9f)).coerceAtMost(maxWidth)
        } else maxWidth
        Column(Modifier.fillMaxWidth()) {
            if (selecting) {
                ChoiceList("场景", scenes, scene, { selecting = false }, ::label) {
                    scene = it
                    error = null
                    selecting = false
                }
                return@Column
            }
            TopBar(if (compact && current != null) label(scene) else "回放", onBack) {
                if (session != null) RoundAction(Icons.Outlined.Close, "断开回放") { stop() }
            }
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(top = if (compact) 0.dp else 16.dp, bottom = 28.dp)) {
                if (scene.isNotEmpty() && (!compact || current == null)) {
                    if (scenes.size > 1 && session == null) {
                        Group { Fact("场景", label(scene)) { selecting = true } }
                    } else {
                        Text(label(scene), fontSize = 22.sp, fontWeight = FontWeight.SemiBold)
                    }
                    Spacer(Modifier.height(18.dp))
                }
                Box(Modifier.align(Alignment.CenterHorizontally).width(stageWidth).aspectRatio(16f / 9f).clip(RoundedCornerShape(20.dp))
                    .background(Fog), contentAlignment = Alignment.Center) {
                    if (current != null) {
                        key(current) {
                            AndroidView(factory = { current.view },
                                modifier = Modifier.fillMaxSize().semantics { contentDescription = "动作回放" }
                                    .pointerInput(current) {
                                        detectTransformGestures { _, pan, zoom, _ ->
                                            val p = pose ?: return@detectTransformGestures
                                            val az = ((p.azimuth + pan.x / density * 0.6f) % 360 + 360) % 360
                                            val el = (p.elevation + pan.y / density * 0.4f).coerceIn(-85f, 85f)
                                            val scale = (p.zoom * zoom).coerceIn(0.25f, 4f)
                                            pose = p.copy(azimuth = az, elevation = el, zoom = scale)
                                            current.send("azimuth" to az, "elevation" to el, "zoom" to scale)
                                        }
                                    })
                        }
                    }
                    if ((settings == null || current != null) && pose == null && error == null) {
                        CircularProgressIndicator(Modifier.size(30.dp), strokeWidth = 3.dp)
                    } else if (current == null && scene.isNotEmpty()) {
                        FilledIconButton({
                            error = null
                            session = ReplayStream(api, context)
                        }, Modifier.size(62.dp)) {
                            Icon(Icons.Filled.PlayArrow, "开始回放", Modifier.size(34.dp))
                        }
                    } else if (settings != null && scene.isEmpty()) {
                        Text("暂无场景", color = Muted)
                    }
                }
                Notice(error)
                if (error != null && settings == null) TextButton({ attempt++ }) { Text("重试") }
                val p = pose
                if (p != null && current != null) {
                    Spacer(Modifier.height(if (compact) 4.dp else 14.dp))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        FilledIconButton({
                            current.send("paused" to !p.paused)
                            pose = p.copy(paused = !p.paused)
                        }) {
                            if (p.paused) Icon(Icons.Filled.PlayArrow, "播放")
                            else Icon(painterResource(R.drawable.pause), "暂停", tint = Color.White)
                        }
                        ReplaySlider(p.frame.toFloat(), {
                            val next = it.roundToInt().coerceIn(0, p.frames - 1)
                            current.send("frame" to next, "paused" to true)
                            pose = p.copy(frame = next, paused = true)
                        }, Modifier.weight(1f).semantics { contentDescription = "帧" },
                            enabled = p.frames > 1, valueRange = 0f..maxOf(1, p.frames - 1).toFloat())
                    }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                        Text("${p.frame + 1} / ${p.frames} 帧", color = Muted, fontSize = 14.sp)
                        Text("%.2f 秒".format(p.frame / p.fps), color = Muted, fontSize = 14.sp)
                    }
                    Spacer(Modifier.height(if (compact) 6.dp else 24.dp))
                    DividerLine()
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("缩放")
                        ReplaySlider(p.zoom, {
                            current.send("zoom" to it)
                            pose = p.copy(zoom = it)
                        }, Modifier.weight(1f).semantics { contentDescription = "缩放" }, valueRange = 0.25f..4f)
                        TextButton({
                            current.send("azimuth" to 115, "elevation" to -12, "zoom" to 1)
                            pose = p.copy(azimuth = 115f, elevation = -12f, zoom = 1f)
                        }) { Text("重置视角") }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ReplaySlider(
    value: Float, change: (Float) -> Unit, modifier: Modifier, enabled: Boolean = true,
    valueRange: ClosedFloatingPointRange<Float>,
) {
    Slider(
        value, change, modifier.heightIn(min = 48.dp).padding(horizontal = 10.dp),
        enabled = enabled, valueRange = valueRange,
        interactionSource = remember { MutableInteractionSource() },
        thumb = {
            Box(Modifier.size(25.dp).shadow(3.dp, CircleShape).background(Color.White, CircleShape)
                .border(0.5.dp, Color(0xFFD7DCE3), CircleShape))
        },
        track = { state ->
            val fraction = (state.value - valueRange.start) / (valueRange.endInclusive - valueRange.start)
            Box(Modifier.fillMaxWidth().height(4.dp).clip(CircleShape).background(Color(0xFFE0E5EC))) {
                Box(Modifier.fillMaxWidth(fraction.coerceIn(0f, 1f)).fillMaxHeight().background(Blue))
            }
        },
    )
}
