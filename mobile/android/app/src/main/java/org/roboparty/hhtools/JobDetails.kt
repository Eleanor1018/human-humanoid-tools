package org.roboparty.hhtools

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.withResumed
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun Details(
    api: Remote, catalog: Catalog, job: RemoteJob, loadingFailed: Boolean,
    onBack: () -> Unit, onReplay: () -> Unit, onRefresh: () -> Unit, onChange: (RemoteJob) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var confirming by remember { mutableStateOf(false) }
    var cancelling by remember { mutableStateOf(false) }
    var cancelError by remember { mutableStateOf<String?>(null) }
    val scrollBehavior = TopAppBarDefaults.pinnedScrollBehavior()

    Scaffold(
        modifier = Modifier.nestedScroll(scrollBehavior.nestedScrollConnection),
        contentWindowInsets = WindowInsets.systemBars.union(WindowInsets.displayCutout),
        topBar = {
            TopAppBar(
                title = { Text("任务详情", maxLines = 1, overflow = TextOverflow.Ellipsis) },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Outlined.ArrowBack, contentDescription = "返回")
                    }
                },
                actions = {
                    IconButton(onClick = onRefresh) {
                        Icon(Icons.Outlined.Refresh, contentDescription = "刷新")
                    }
                },
                windowInsets = TopAppBarDefaults.windowInsets.union(
                    WindowInsets.displayCutout.only(WindowInsetsSides.Horizontal)
                ),
                scrollBehavior = scrollBehavior,
            )
        },
    ) { innerPadding ->
        val layoutDirection = LocalLayoutDirection.current
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(
                    top = innerPadding.calculateTopPadding(),
                    start = innerPadding.calculateStartPadding(layoutDirection),
                    end = innerPadding.calculateEndPadding(layoutDirection),
                ),
            contentAlignment = Alignment.TopCenter,
        ) {
            Column(
                modifier = Modifier
                    .widthIn(max = 720.dp)
                    .fillMaxSize()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp)
                    .padding(top = 12.dp, bottom = innerPadding.calculateBottomPadding() + 28.dp),
            ) {
                if (loadingFailed) {
                    Retry(onRefresh, modifier = Modifier.padding(bottom = 12.dp))
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = taskTitle(job.kind),
                        modifier = Modifier.weight(1f),
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Status(job)
                }
                SelectionContainer {
                    Text(
                        text = job.asset,
                        modifier = Modifier.padding(top = 6.dp, bottom = 12.dp),
                        style = MaterialTheme.typography.headlineSmall,
                    )
                }
                if (job.status == "running" || job.status == "cancelling") {
                    SectionCard {
                        Column(
                            modifier = Modifier.fillMaxWidth().padding(16.dp),
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    text = if (job.stage == "verifying") "校验中" else job.stage ?: "进度",
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                                Text(
                                    text = "%.1f%%".format(job.progress * 100),
                                    style = MaterialTheme.typography.titleSmall,
                                )
                            }
                            LinearProgressIndicator(
                                progress = { job.progress },
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                    }
                }
                if (job.scene(catalog) != null) {
                    Spacer(Modifier.height(12.dp))
                    PrimaryButton("查看回放", icon = Icons.Filled.PlayArrow, onClick = onReplay)
                }
                Notice(job.error)
                if (job.status == "lost") Notice("节点失联，重试前请确认原任务已停止")
                if (job.files.isNotEmpty()) {
                    SectionHeader("文件")
                    SectionCard {
                        job.files.forEachIndexed { index, file ->
                            if (index > 0) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                            key(file.id) {
                                FileRow(
                                    api,
                                    job,
                                    file,
                                    job.status == "succeeded" && file.id in catalog.downloads,
                                )
                            }
                        }
                    }
                }
                if (job.metrics.isNotEmpty()) {
                    SectionHeader("指标")
                    SectionCard {
                        job.metrics.entries.forEachIndexed { index, (name, value) ->
                            if (index > 0) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                            ListItem(
                                headlineContent = { Text(name) },
                                trailingContent = {
                                    Text(
                                        text = "%.6g".format(value),
                                        style = MaterialTheme.typography.bodyLarge,
                                        fontFamily = FontFamily.Monospace,
                                    )
                                },
                                colors = ListItemDefaults.colors(containerColor = Color.Transparent),
                            )
                        }
                    }
                }
                SectionHeader("执行信息")
                SectionCard {
                    DetailRow("任务 ID", job.id, selectable = true)
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    DetailRow("节点", job.worker ?: "—")
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    DetailRow("计算资源", job.resource ?: "—")
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    DetailRow("提交时间", date(job.created))
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    DetailRow("更新时间", date(job.updated))
                }
                if (job.options != null) {
                    SectionHeader("参数")
                    SectionCard {
                        SelectionContainer {
                            Text(
                                text = job.options,
                                modifier = Modifier.fillMaxWidth().padding(16.dp),
                                fontFamily = FontFamily.Monospace,
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                    }
                }
                if (job.cancellable) {
                    Spacer(Modifier.height(20.dp))
                    OutlinedButton(
                        onClick = { confirming = true },
                        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                        enabled = !cancelling,
                        colors = ButtonDefaults.outlinedButtonColors(
                            contentColor = MaterialTheme.colorScheme.error,
                        ),
                    ) {
                        Text(if (cancelling) "取消中…" else "取消任务")
                    }
                    Notice(cancelError)
                    if (confirming) AlertDialog(
                        onDismissRequest = { confirming = false },
                        title = { Text("取消此任务？") },
                        text = { Text(job.asset) },
                        dismissButton = {
                            TextButton({ confirming = false }) { Text("保留任务") }
                        },
                        confirmButton = {
                            TextButton(
                                onClick = {
                                    confirming = false
                                    cancelling = true
                                    cancelError = null
                                    scope.launch {
                                        try {
                                            onChange(api.cancel(job.id))
                                            onRefresh()
                                        } catch (e: CancellationException) {
                                            throw e
                                        } catch (_: Exception) {
                                            cancelError = "取消失败，请刷新后重试"
                                        } finally {
                                            cancelling = false
                                        }
                                    }
                                },
                                colors = ButtonDefaults.textButtonColors(
                                    contentColor = MaterialTheme.colorScheme.error,
                                ),
                            ) { Text("确认取消") }
                        },
                    )
                }
            }
        }
    }
}

private fun sizeLabel(bytes: Long) = when {
    bytes >= 1048576 -> "%.1f MiB".format(bytes / 1048576.0)
    bytes >= 1024 -> "%.1f KiB".format(bytes / 1024.0)
    else -> "$bytes B"
}

@Composable
private fun FileRow(api: Remote, job: RemoteJob, file: Artifact, allowed: Boolean) {
    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val scope = rememberCoroutineScope()
    var showHash by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var saved by remember { mutableStateOf(false) }
    var result by remember { mutableStateOf<CompletableDeferred<Uri?>?>(null) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) {
        result?.complete(it)
    }
    Column(Modifier.fillMaxWidth()) {
        ListItem(
            modifier = Modifier.clickable { showHash = !showHash },
            headlineContent = { Text(file.id) },
            supportingContent = {
                Text(
                    text = sizeLabel(file.bytes) + if (saved) " · 已保存" else " · SHA-256",
                    color = if (saved) {
                        MaterialTheme.semanticColors.success
                    } else {
                        MaterialTheme.colorScheme.onSurfaceVariant
                    },
                )
            },
            trailingContent = {
                if (result != null) {
                    CircularProgressIndicator(Modifier.size(24.dp), strokeWidth = 2.dp)
                } else if (allowed) {
                    FilledTonalIconButton(onClick = {
                        if (result != null) return@FilledTonalIconButton
                        error = null
                        saved = false
                        val destination = CompletableDeferred<Uri?>()
                        result = destination
                        scope.launch {
                            try {
                                val temp = api.download(job, file, context.cacheDir)
                                try {
                                    lifecycle.withResumed { picker.launch(file.id) }
                                    val uri = destination.await() ?: return@launch
                                    check(uri.scheme == "content")
                                    withContext(Dispatchers.IO) {
                                        checkNotNull(context.contentResolver.openOutputStream(uri, "wt")).use { output ->
                                            temp.inputStream().use { source ->
                                                val buffer = ByteArray(65536)
                                                while (true) {
                                                    ensureActive()
                                                    val n = source.read(buffer)
                                                    if (n < 0) break
                                                    output.write(buffer, 0, n)
                                                }
                                            }
                                        }
                                    }
                                    saved = true
                                } finally {
                                    temp.delete()
                                }
                            } catch (e: CancellationException) {
                                throw e
                            } catch (_: IntegrityFailure) {
                                error = "文件校验失败"
                            } catch (_: Exception) {
                                error = "保存失败，请检查网络和可用空间"
                            } finally {
                                result = null
                            }
                        }
                    }) {
                        Icon(painterResource(R.drawable.download), "下载 ${file.id}")
                    }
                }
            },
            colors = ListItemDefaults.colors(containerColor = Color.Transparent),
        )
        if (showHash) {
            SelectionContainer {
                Text(
                    text = file.sha256,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodySmall,
                    fontFamily = FontFamily.Monospace,
                    modifier = Modifier.padding(start = 16.dp, end = 16.dp, bottom = 12.dp),
                )
            }
        }
        if (error != null) {
            Notice(
                message = error,
                modifier = Modifier.padding(start = 16.dp, end = 16.dp, bottom = 12.dp),
            )
        }
    }
}
