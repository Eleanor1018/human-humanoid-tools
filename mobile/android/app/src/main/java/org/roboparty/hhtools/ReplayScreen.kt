package org.roboparty.hhtools

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.gestures.drag
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.TimeoutCancellationException
import org.json.JSONObject
import kotlin.math.roundToInt

@OptIn(ExperimentalMaterial3Api::class)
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
    fun label(id: String) = if (id == jobScene && asset != null) asset else id.removePrefix("app-")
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
            val apps = result.optJSONArray("applications")?.strings().orEmpty().map { "app-$it" }
            scenes = (listOfNotNull(jobScene) + apps + result.getJSONArray("scenes").strings()).distinct()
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

    if (selecting) {
        ChoiceList("场景", scenes, scene, { selecting = false }, ::label) {
            scene = it
            error = null
            selecting = false
        }
        return
    }

    val stage = remember(api, context) {
        movableContentOf<Modifier> { stageModifier ->
            val active = session
            val currentSettings = settings
            val currentScene = scene
            val currentPose = pose
            val currentError = error
            Box(
                modifier = stageModifier
                    .clip(MaterialTheme.shapes.large)
                    .background(MaterialTheme.colorScheme.surfaceContainerHighest),
                contentAlignment = Alignment.Center,
            ) {
                if (active != null) {
                    key(active) {
                        AndroidView(
                            factory = { active.view },
                            modifier = Modifier
                                .fillMaxSize()
                                .semantics { contentDescription = "动作回放" }
                                .pointerInput(active) {
                                    if (currentScene.startsWith("app-")) {
                                        awaitEachGesture {
                                            val down = awaitFirstDown()
                                            down.consume()
                                            var at = down.position
                                            fun pointer(type: String) {
                                                active.touch(type, at.x / size.width, at.y / size.height)
                                            }
                                            pointer("down")
                                            try {
                                                drag(down.id) {
                                                    at = it.position
                                                    it.consume()
                                                    pointer("move")
                                                }
                                            } finally {
                                                pointer("up")
                                            }
                                        }
                                        return@pointerInput
                                    }
                                    detectTransformGestures { _, pan, zoom, _ ->
                                        val p = pose ?: return@detectTransformGestures
                                        val az = ((p.azimuth + pan.x / density * 0.6f) % 360 + 360) % 360
                                        val el = (p.elevation + pan.y / density * 0.4f).coerceIn(-85f, 85f)
                                        val scale = (p.zoom * zoom).coerceIn(0.25f, 4f)
                                        pose = p.copy(azimuth = az, elevation = el, zoom = scale)
                                        active.send("azimuth" to az, "elevation" to el, "zoom" to scale)
                                    }
                                },
                        )
                    }
                }
                if ((currentSettings == null || active != null) && currentPose == null && active?.appReady != true && currentError == null) {
                    CircularProgressIndicator()
                } else if (active == null && currentScene.isNotEmpty()) {
                    FilledIconButton(
                        onClick = {
                            error = null
                            session = ReplayStream(api, context)
                        },
                        modifier = Modifier.size(64.dp),
                    ) {
                        Icon(Icons.Filled.PlayArrow, contentDescription = "开始回放", modifier = Modifier.size(36.dp))
                    }
                } else if (currentSettings != null && currentScene.isEmpty()) {
                    Text("暂无场景", color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }

    BoxWithConstraints(Modifier.fillMaxSize()) {
        val compact = maxWidth > maxHeight && maxHeight < 500.dp
        Scaffold(
            contentWindowInsets = WindowInsets.systemBars.union(WindowInsets.displayCutout),
            topBar = {
                TopAppBar(
                    title = {
                        Text(
                            text = if (compact && current != null) label(scene) else "回放",
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    },
                    navigationIcon = {
                        IconButton(onClick = onBack) {
                            Icon(Icons.AutoMirrored.Outlined.ArrowBack, contentDescription = "返回")
                        }
                    },
                    actions = {
                        if (session != null) {
                            IconButton(onClick = ::stop) {
                                Icon(Icons.Outlined.Close, contentDescription = "断开回放")
                            }
                        }
                    },
                    windowInsets = TopAppBarDefaults.windowInsets.union(
                        WindowInsets.displayCutout.only(WindowInsetsSides.Horizontal)
                    ),
                )
            },
        ) { innerPadding ->
            val layoutDirection = LocalLayoutDirection.current
            BoxWithConstraints(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(
                        top = innerPadding.calculateTopPadding(),
                        start = innerPadding.calculateStartPadding(layoutDirection),
                        end = innerPadding.calculateEndPadding(layoutDirection),
                    ),
            ) {
                val contentWidth = maxWidth
                val contentHeight = maxHeight
                val contentBottom = innerPadding.calculateBottomPadding()
                val availableHeight = (contentHeight - contentBottom).coerceAtLeast(120.dp)
                val sideBySide = compact && contentWidth >= 520.dp
                val p = pose

                if (sideBySide) {
                    val stageWidth = ((availableHeight - 16.dp).coerceAtLeast(120.dp) * (16f / 9f))
                        .coerceAtMost(((contentWidth - 32.dp) * 0.58f).coerceAtLeast(0.dp))
                    Row(
                        modifier = Modifier
                            .fillMaxSize()
                            .padding(start = 16.dp, end = 16.dp, top = 8.dp, bottom = contentBottom + 8.dp),
                        horizontalArrangement = Arrangement.spacedBy(16.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        stage(Modifier.width(stageWidth).aspectRatio(16f / 9f))
                        Column(
                            modifier = Modifier
                                .weight(1f)
                                .fillMaxHeight()
                                .verticalScroll(rememberScrollState()),
                            verticalArrangement = Arrangement.Center,
                        ) {
                            if (scene.isNotEmpty() && current == null) {
                                if (scenes.size > 1 && session == null) {
                                    PickerField("场景", label(scene)) { selecting = true }
                                } else {
                                    Text(label(scene), style = MaterialTheme.typography.titleMedium)
                                }
                            }
                            Notice(error)
                            if (error != null && settings == null) {
                                TextButton({ attempt++ }) { Text("重试") }
                            }
                            if (p != null && current != null) {
                                ReplayControls(
                                    pose = p,
                                    compact = true,
                                    onPauseToggle = {
                                        current.send("paused" to !p.paused)
                                        pose = p.copy(paused = !p.paused)
                                    },
                                    onFrameChange = { next ->
                                        current.send("frame" to next, "paused" to true)
                                        pose = p.copy(frame = next, paused = true)
                                    },
                                    onZoomChange = { zoom ->
                                        current.send("zoom" to zoom)
                                        pose = p.copy(zoom = zoom)
                                    },
                                    onReset = {
                                        current.send("azimuth" to 115, "elevation" to -12, "zoom" to 1)
                                        pose = p.copy(azimuth = 115f, elevation = -12f, zoom = 1f)
                                    },
                                )
                            }
                        }
                    }
                } else {
                    val stageModifier = if (compact) {
                        val stageWidth = ((availableHeight - 140.dp).coerceAtLeast(120.dp) * (16f / 9f))
                            .coerceAtMost((contentWidth - 32.dp).coerceAtLeast(0.dp))
                        Modifier.width(stageWidth).aspectRatio(16f / 9f)
                    } else {
                        Modifier.fillMaxWidth().aspectRatio(16f / 9f)
                    }
                    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
                        Column(
                            modifier = Modifier
                                .widthIn(max = 720.dp)
                                .fillMaxSize()
                                .verticalScroll(rememberScrollState())
                                .padding(horizontal = 16.dp)
                                .padding(top = if (compact) 4.dp else 12.dp, bottom = contentBottom + 24.dp),
                        ) {
                            if (scene.isNotEmpty() && (!compact || current == null)) {
                                if (scenes.size > 1 && session == null) {
                                    PickerField("场景", label(scene)) { selecting = true }
                                } else {
                                    Text(label(scene), style = MaterialTheme.typography.titleLarge)
                                }
                                Spacer(Modifier.height(12.dp))
                            }
                            stage(stageModifier.align(Alignment.CenterHorizontally))
                            Notice(error)
                            if (error != null && settings == null) {
                                TextButton({ attempt++ }) { Text("重试") }
                            }
                            if (p != null && current != null) {
                                Spacer(Modifier.height(if (compact) 8.dp else 16.dp))
                                ReplayControls(
                                    pose = p,
                                    compact = false,
                                    onPauseToggle = {
                                        current.send("paused" to !p.paused)
                                        pose = p.copy(paused = !p.paused)
                                    },
                                    onFrameChange = { next ->
                                        current.send("frame" to next, "paused" to true)
                                        pose = p.copy(frame = next, paused = true)
                                    },
                                    onZoomChange = { zoom ->
                                        current.send("zoom" to zoom)
                                        pose = p.copy(zoom = zoom)
                                    },
                                    onReset = {
                                        current.send("azimuth" to 115, "elevation" to -12, "zoom" to 1)
                                        pose = p.copy(azimuth = 115f, elevation = -12f, zoom = 1f)
                                    },
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ReplayControls(
    pose: Pose,
    compact: Boolean,
    onPauseToggle: () -> Unit,
    onFrameChange: (Int) -> Unit,
    onZoomChange: (Float) -> Unit,
    onReset: () -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        FilledIconButton(onClick = onPauseToggle) {
            if (pose.paused) {
                Icon(Icons.Filled.PlayArrow, contentDescription = "播放")
            } else {
                Icon(painterResource(R.drawable.pause), contentDescription = "暂停")
            }
        }
        Slider(
            value = pose.frame.toFloat(),
            onValueChange = { onFrameChange(it.roundToInt().coerceIn(0, pose.frames - 1)) },
            modifier = Modifier
                .weight(1f)
                .semantics { contentDescription = "帧" },
            enabled = pose.frames > 1,
            valueRange = 0f..maxOf(1, pose.frames - 1).toFloat(),
        )
    }
    Row(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Text(
            text = "${pose.frame + 1} / ${pose.frames} 帧",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text(
            text = "%.2f 秒".format(pose.frame / pose.fps),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
    Spacer(Modifier.height(if (compact) 8.dp else 16.dp))
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    Spacer(Modifier.height(if (compact) 4.dp else 8.dp))
    if (compact) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text("缩放", style = MaterialTheme.typography.bodyMedium)
            TextButton(onClick = onReset) { Text("重置视角") }
        }
        Slider(
            value = pose.zoom,
            onValueChange = onZoomChange,
            modifier = Modifier
                .fillMaxWidth()
                .semantics { contentDescription = "缩放" },
            valueRange = 0.25f..4f,
        )
    } else {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text("缩放", style = MaterialTheme.typography.bodyMedium)
            Slider(
                value = pose.zoom,
                onValueChange = onZoomChange,
                modifier = Modifier
                    .weight(1f)
                    .semantics { contentDescription = "缩放" },
                valueRange = 0.25f..4f,
            )
            TextButton(onClick = onReset) { Text("重置视角") }
        }
    }
}
