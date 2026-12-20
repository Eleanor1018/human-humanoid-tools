package org.roboparty.hhtools

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ExitToApp
import androidx.compose.material.icons.automirrored.outlined.List
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.AccountCircle
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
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

    val scrollBehavior = TopAppBarDefaults.pinnedScrollBehavior()
    val expandedFab by remember { derivedStateOf { scroll.firstVisibleItemIndex == 0 } }
    val jobs = pageJobs
    val hasPages = page > 0 || (jobs?.size ?: 0) > PAGE_SIZE

    Scaffold(
        modifier = Modifier.nestedScroll(scrollBehavior.nestedScrollConnection),
        contentWindowInsets = WindowInsets.systemBars.union(WindowInsets.displayCutout),
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text("任务", maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text(
                            text = catalog.project,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                },
                actions = {
                    if (catalog.rtc) {
                        TextButton(onClick = { player = true }) {
                            Icon(
                                Icons.Filled.PlayArrow,
                                contentDescription = null,
                                modifier = Modifier.size(ButtonDefaults.IconSize),
                            )
                            Spacer(Modifier.width(4.dp))
                            Text("回放")
                        }
                    }
                    IconButton(onClick = { account = true }) {
                        Icon(Icons.Outlined.AccountCircle, contentDescription = "账户")
                    }
                },
                windowInsets = TopAppBarDefaults.windowInsets.union(
                    WindowInsets.displayCutout.only(WindowInsetsSides.Horizontal)
                ),
                scrollBehavior = scrollBehavior,
            )
        },
        floatingActionButton = {
            if (catalog.tasks.isNotEmpty()) {
                ExtendedFloatingActionButton(
                    onClick = ::create,
                    expanded = expandedFab,
                    icon = {
                        Icon(
                            Icons.Outlined.Add,
                            contentDescription = if (expandedFab) null else "新建任务",
                        )
                    },
                    text = { Text("新建任务") },
                )
            }
        },
        bottomBar = {
            if (hasPages) {
                Surface(tonalElevation = 2.dp) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .windowInsetsPadding(
                                WindowInsets.navigationBars.union(
                                    WindowInsets.displayCutout.only(WindowInsetsSides.Horizontal)
                                )
                            )
                            .padding(horizontal = 16.dp, vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        TextButton(onClick = { model.page-- }, enabled = page > 0) { Text("上一页") }
                        Text(
                            text = "第 ${page + 1} 页",
                            style = MaterialTheme.typography.labelLarge,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        TextButton(
                            onClick = { model.page++ },
                            enabled = (jobs?.size ?: 0) > PAGE_SIZE,
                        ) { Text("下一页") }
                    }
                }
            }
        },
    ) { innerPadding ->
        val layoutDirection = LocalLayoutDirection.current
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(
                    top = innerPadding.calculateTopPadding(),
                    start = innerPadding.calculateStartPadding(layoutDirection),
                    end = innerPadding.calculateEndPadding(layoutDirection),
                ),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            if (loadingFailed) {
                Retry(
                    retry = { refresh++ },
                    modifier = Modifier
                        .widthIn(max = 720.dp)
                        .padding(horizontal = 16.dp, vertical = 8.dp),
                )
            }
            if (jobs == null && !loadingFailed) {
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth()
                        .padding(bottom = innerPadding.calculateBottomPadding()),
                    contentAlignment = Alignment.Center,
                ) {
                    CircularProgressIndicator()
                }
            }
            if (jobs != null) {
                PullToRefreshBox(
                    refreshing,
                    onRefresh = { refreshing = true; refresh++ },
                    modifier = Modifier.weight(1f).fillMaxWidth(),
                ) {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize(),
                        state = scroll,
                        horizontalAlignment = Alignment.CenterHorizontally,
                        contentPadding = PaddingValues(
                            bottom = innerPadding.calculateBottomPadding() +
                                if (catalog.tasks.isNotEmpty()) 88.dp else 16.dp,
                        ),
                    ) {
                        items(jobs.take(PAGE_SIZE), key = { it.id }) { item ->
                            JobRow(item, Modifier.widthIn(max = 720.dp)) { model.selected = item }
                        }
                        if (jobs.isEmpty()) item {
                            Column(
                                modifier = Modifier
                                    .fillParentMaxSize()
                                    .padding(horizontal = 24.dp, vertical = 48.dp),
                                verticalArrangement = Arrangement.Center,
                                horizontalAlignment = Alignment.CenterHorizontally,
                            ) {
                                Icon(
                                    painterResource(R.drawable.tray),
                                    contentDescription = null,
                                    modifier = Modifier.size(48.dp),
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                                Spacer(Modifier.height(12.dp))
                                Text(
                                    text = "暂无任务",
                                    style = MaterialTheme.typography.titleMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                                if (catalog.tasks.isNotEmpty()) {
                                    Spacer(Modifier.height(16.dp))
                                    FilledTonalButton(onClick = ::create) {
                                        Icon(
                                            Icons.Outlined.Add,
                                            contentDescription = null,
                                            modifier = Modifier.size(ButtonDefaults.IconSize),
                                        )
                                        Spacer(Modifier.width(ButtonDefaults.IconSpacing))
                                        Text("新建任务")
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    if (account) {
        ModalBottomSheet(onDismissRequest = { account = false }) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .navigationBarsPadding()
                    .padding(bottom = 24.dp),
            ) {
                Text(
                    text = "账户",
                    style = MaterialTheme.typography.titleLarge,
                    modifier = Modifier.padding(horizontal = 24.dp, vertical = 8.dp),
                )
                DetailRow("用户", catalog.subject)
                HorizontalDivider(
                    modifier = Modifier.padding(horizontal = 16.dp),
                    color = MaterialTheme.colorScheme.outlineVariant,
                )
                DetailRow("项目", catalog.project)
                HorizontalDivider(
                    modifier = Modifier.padding(horizontal = 16.dp),
                    color = MaterialTheme.colorScheme.outlineVariant,
                )
                DetailRow("服务器", api.origin)
                Spacer(Modifier.height(16.dp))
                OutlinedButton(
                    onClick = { model.signOut() },
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 24.dp)
                        .heightIn(min = 48.dp),
                    colors = ButtonDefaults.outlinedButtonColors(
                        contentColor = MaterialTheme.colorScheme.error,
                    ),
                ) {
                    Icon(
                        Icons.AutoMirrored.Outlined.ExitToApp,
                        contentDescription = null,
                        modifier = Modifier.size(ButtonDefaults.IconSize),
                    )
                    Spacer(Modifier.width(ButtonDefaults.IconSpacing))
                    Text("退出登录")
                }
            }
        }
    }
    model.draft?.let { JobForm(model, it, catalog) }
}

@Composable
fun Retry(retry: () -> Unit, modifier: Modifier = Modifier) {
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = MaterialTheme.shapes.small,
        color = MaterialTheme.colorScheme.errorContainer,
        contentColor = MaterialTheme.colorScheme.onErrorContainer,
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(start = 16.dp, end = 8.dp, top = 4.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = "刷新失败",
                style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.weight(1f),
            )
            TextButton(
                onClick = retry,
                colors = ButtonDefaults.textButtonColors(
                    contentColor = MaterialTheme.colorScheme.onErrorContainer,
                ),
            ) { Text("重试") }
        }
    }
}

@Composable
fun Status(job: RemoteJob) {
    val scheme = MaterialTheme.colorScheme
    val semantic = MaterialTheme.semanticColors
    val (label, container, content) = when (job.status) {
        "succeeded" -> Triple("已完成", semantic.successContainer, semantic.onSuccessContainer)
        "queued" -> Triple("排队中", scheme.surfaceContainerHigh, scheme.onSurfaceVariant)
        "running" -> Triple("运行中", scheme.primaryContainer, scheme.onPrimaryContainer)
        "cancelling" -> Triple("取消中", scheme.surfaceContainerHigh, scheme.onSurfaceVariant)
        "cancelled" -> Triple("已取消", scheme.surfaceContainerHigh, scheme.onSurfaceVariant)
        "lost" -> Triple("失联", scheme.errorContainer, scheme.onErrorContainer)
        "failed" -> Triple("失败", scheme.errorContainer, scheme.onErrorContainer)
        else -> Triple(job.status, scheme.surfaceContainerHigh, scheme.onSurfaceVariant)
    }
    Surface(
        shape = MaterialTheme.shapes.small,
        color = container,
        contentColor = content,
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.labelMedium,
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp),
        )
    }
}

@Composable
private fun JobRow(job: RemoteJob, modifier: Modifier = Modifier, select: () -> Unit) {
    Column(modifier.fillMaxWidth()) {
        ListItem(
            modifier = Modifier.clickable(onClick = select),
            leadingContent = {
                Surface(
                    modifier = Modifier.size(40.dp),
                    shape = CircleShape,
                    color = MaterialTheme.colorScheme.secondaryContainer,
                    contentColor = MaterialTheme.colorScheme.onSecondaryContainer,
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        if (job.kind == "retarget" || job.kind == "train") {
                            Icon(
                                painterResource(R.drawable.ic_launcher_foreground),
                                contentDescription = null,
                                modifier = Modifier.size(36.dp),
                            )
                        } else {
                            val icon = when (job.kind) {
                                "inspect" -> Icons.Outlined.Search
                                "evaluate" -> Icons.Outlined.CheckCircle
                                else -> Icons.AutoMirrored.Outlined.List
                            }
                            Icon(icon, contentDescription = null, modifier = Modifier.size(22.dp))
                        }
                    }
                }
            },
            headlineContent = {
                Text(job.asset, maxLines = 1, overflow = TextOverflow.Ellipsis)
            },
            supportingContent = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        "${taskTitle(job.kind)} · ${date(job.created)}",
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (job.status == "running") {
                        LinearProgressIndicator(
                            progress = { job.progress },
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                }
            },
            trailingContent = { Status(job) },
        )
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    }
}
