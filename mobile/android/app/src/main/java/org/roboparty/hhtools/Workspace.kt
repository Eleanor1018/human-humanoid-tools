package org.roboparty.hhtools

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Person
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.automirrored.outlined.List
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive

private val dateFormat = DateTimeFormatter.ofPattern("M月d日  HH:mm").withZone(ZoneId.systemDefault())
fun date(timestamp: Long): String = dateFormat.format(Instant.ofEpochMilli(timestamp))

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun Workspace(model: WorkspaceModel, api: Remote, catalog: Catalog) {
    val job = model.selected
    val page = model.page
    val owner = LocalLifecycleOwner.current
    var account by remember { mutableStateOf(false) }
    var player by remember { mutableStateOf(false) }
    var pageJobs by remember(page) { mutableStateOf<List<RemoteJob>?>(null) }
    var loadingFailed by remember(job?.id, page) { mutableStateOf(false) }
    var refresh by remember { mutableIntStateOf(0) }
    var refreshing by remember { mutableStateOf(false) }
    val scroll = rememberLazyListState()
    val modal = account || model.draft != null
    fun create() {
        val task = catalog.tasks.firstOrNull() ?: return
        model.submissionError = null
        model.draft = Draft(task.kind, task.assets.first(), catalog.backends.firstOrNull().orEmpty())
    }
    LaunchedEffect(page) { scroll.scrollToItem(0) }
    LaunchedEffect(owner, api, page, job?.id, refresh, player, modal) {
        if (player || modal) return@LaunchedEffect
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (isActive) {
                try {
                    if (job == null) {
                        pageJobs = api.list(page)
                    } else {
                        val detail = api.detail(job.id)
                        val shown = model.selected
                        if (shown?.id == detail.id && shown.updated <= detail.updated && api === model.client) {
                            model.selected = detail
                        }
                    }
                    loadingFailed = false
                    if (job != null && model.selected?.active == false) break
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    loadingFailed = true
                }
                refreshing = false
                delay(if (loadingFailed) 6000 else if (job == null) 4500 else 2000)
            }
        }
    }

    if (player) {
        ReplayScreen(api, job?.scene(catalog), job?.asset) { player = false }
        return
    }
    if (job != null) {
        BackHandler { model.selected = null }
        key(job.id) {
            Details(api, catalog, job, loadingFailed, onBack = { model.selected = null },
                onReplay = { player = true }, onRefresh = { refresh++ },
                onChange = { if (api === model.client && model.selected?.id == it.id) model.selected = it })
        }
        return
    }

    Column {
        Row(Modifier.fillMaxWidth().heightIn(min = 64.dp), verticalAlignment = Alignment.CenterVertically) {
            RoundAction(Icons.Outlined.Person, "账户") { account = true }
            Text(catalog.project, Modifier.weight(1f).padding(horizontal = 8.dp),
                color = Muted, fontWeight = FontWeight.Medium, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (catalog.tasks.isNotEmpty()) {
                RoundAction(Icons.Outlined.Add, "新建任务", true, ::create)
            }
        }
        Row(Modifier.fillMaxWidth().padding(top = 8.dp, bottom = 18.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text("任务", fontWeight = FontWeight.Bold, fontSize = 34.sp, letterSpacing = (-0.6).sp)
            Spacer(Modifier.weight(1f))
            if (catalog.rtc) TextButton({ player = true }) {
                Icon(Icons.Filled.PlayArrow, null, Modifier.size(19.dp))
                Text("回放", fontSize = 16.sp)
            }
        }
        if (loadingFailed) Retry { refresh++ }
        val jobs = pageJobs
        if (jobs == null && !loadingFailed) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(Modifier.size(27.dp), strokeWidth = 2.5.dp)
            }
        }
        if (jobs != null) {
            PullToRefreshBox(refreshing, onRefresh = { refreshing = true; refresh++ },
                modifier = Modifier.weight(1f)) {
                LazyColumn(Modifier.fillMaxSize(), state = scroll) {
                    items(jobs.take(PAGE_SIZE), key = { it.id }) { item ->
                        JobRow(item) { model.selected = item }
                    }
                    if (jobs.isEmpty()) item {
                        Column(Modifier.fillParentMaxSize(1f).padding(bottom = 100.dp),
                            verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally) {
                            Icon(painterResource(R.drawable.tray), null, Modifier.size(50.dp), tint = Pale)
                            Spacer(Modifier.height(12.dp))
                            Text("暂无任务", color = Muted, fontSize = 17.sp)
                            if (catalog.tasks.isNotEmpty()) {
                                Spacer(Modifier.height(18.dp))
                                Button(::create) { Text("新建任务") }
                            }
                        }
                    }
                }
            }
        }
        if (page > 0 || (jobs?.size ?: 0) > PAGE_SIZE) Row(
            Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            TextButton({ model.page-- }, enabled = page > 0) { Text("上一页") }
            Text("第 ${page + 1} 页", color = Muted)
            TextButton({ model.page++ }, enabled = (jobs?.size ?: 0) > PAGE_SIZE) { Text("下一页") }
        }
    }
    if (account) ModalBottomSheet(onDismissRequest = { account = false }, containerColor = Color.White) {
        Column(Modifier.padding(horizontal = 22.dp).padding(bottom = 24.dp)) {
            Text("账户", fontSize = 26.sp, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(20.dp))
            Group {
                Fact("用户", catalog.subject)
                DividerLine()
                Fact("项目", catalog.project)
                DividerLine()
                Fact("服务器", api.origin)
            }
            Spacer(Modifier.height(16.dp))
            TextButton({ model.signOut() }, Modifier.fillMaxWidth()) {
                Text("退出登录", color = Red, fontSize = 17.sp)
            }
        }
    }
    model.draft?.let { JobForm(model, it, catalog) }
}

@Composable
fun Retry(retry: () -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text("刷新失败", color = Red)
        TextButton(retry) { Text("重试") }
    }
}

@Composable
fun Status(job: RemoteJob) {
    val (label, color) = when (job.status) {
        "succeeded" -> "已完成" to Green
        "queued" -> "排队中" to Muted
        "running" -> "运行中" to Blue
        "cancelling" -> "取消中" to Muted
        "cancelled" -> "已取消" to Muted
        "lost" -> "失联" to Red
        "failed" -> "失败" to Red
        else -> job.status to Muted
    }
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Box(Modifier.size(6.dp).background(color, CircleShape))
        Text(label, fontSize = 13.sp, color = color)
    }
}

@Composable
private fun JobRow(job: RemoteJob, select: () -> Unit) {
    Row(Modifier.fillMaxWidth().clickable(onClick = select).padding(vertical = 17.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(46.dp).background(Fog, RoundedCornerShape(14.dp)), contentAlignment = Alignment.Center) {
            if (job.kind == "retarget" || job.kind == "train") {
                Icon(painterResource(R.drawable.ic_launcher_foreground), null, Modifier.size(44.dp), tint = Ink)
            } else {
                val icon = when (job.kind) {
                    "inspect" -> Icons.Outlined.Search
                    "evaluate" -> Icons.Outlined.CheckCircle
                    else -> Icons.AutoMirrored.Outlined.List
                }
                Icon(icon, null, tint = Ink)
            }
        }
        Spacer(Modifier.width(14.dp))
        Column(Modifier.weight(1f).padding(end = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(job.asset, fontWeight = FontWeight.SemiBold, fontSize = 17.sp, maxLines = 1,
                overflow = TextOverflow.Ellipsis)
            Text("${taskTitle(job.kind)} · ${date(job.created)}", color = Muted, fontSize = 13.sp,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (job.status == "running") LinearProgressIndicator({ job.progress },
                Modifier.fillMaxWidth().height(3.dp), trackColor = Fog)
        }
        Status(job)
        Icon(Icons.AutoMirrored.Outlined.KeyboardArrowRight, null, Modifier.size(20.dp), tint = Pale)
    }
    Box(Modifier.padding(start = 60.dp)) { DividerLine() }
}
