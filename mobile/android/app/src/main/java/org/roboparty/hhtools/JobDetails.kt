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
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.withResumed
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
fun Details(
    api: Remote, catalog: Catalog, job: RemoteJob, loadingFailed: Boolean,
    onBack: () -> Unit, onReplay: () -> Unit, onRefresh: () -> Unit, onChange: (RemoteJob) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var confirming by remember { mutableStateOf(false) }
    var cancelling by remember { mutableStateOf(false) }
    var cancelError by remember { mutableStateOf<String?>(null) }

    Column {
        TopBar("任务详情", onBack) {
            RoundAction(Icons.Outlined.Refresh, "刷新", onClick = onRefresh)
        }
        Column(Modifier.verticalScroll(rememberScrollState()).padding(bottom = 32.dp)) {
            if (loadingFailed) Retry(onRefresh)
            Spacer(Modifier.height(16.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(taskTitle(job.kind), Modifier.weight(1f), color = Muted)
                Status(job)
            }
            SelectionContainer {
                Text(job.asset, Modifier.padding(vertical = 8.dp), fontWeight = FontWeight.Bold,
                    fontSize = 27.sp, lineHeight = 34.sp)
            }
            if (job.status == "running" || job.status == "cancelling") {
                LinearProgressIndicator({ job.progress }, Modifier.fillMaxWidth().height(5.dp))
                Fact(if (job.stage == "verifying") "校验中" else job.stage ?: "进度",
                    "%.1f%%".format(job.progress * 100))
            }
            if (job.scene(catalog) != null) {
                Spacer(Modifier.height(12.dp))
                Primary("查看回放", onClick = onReplay)
            }
            Notice(job.error)
            if (job.status == "lost") Notice("节点失联，重试前请确认原任务已停止")
            if (job.files.isNotEmpty()) {
                Section("文件")
                Group {
                    job.files.forEachIndexed { index, file ->
                        if (index > 0) DividerLine()
                        key(file.id) {
                            FileRow(api, job, file, job.status == "succeeded" && file.id in catalog.downloads)
                        }
                    }
                }
            }
            if (job.metrics.isNotEmpty()) {
                Section("指标")
                Group { job.metrics.forEach { (name, value) -> Fact(name, "%.6g".format(value)) } }
            }
            Section("执行信息")
            Group {
                SelectionContainer { Fact("任务 ID", job.id) }
                DividerLine()
                Fact("节点", job.worker ?: "—")
                DividerLine()
                Fact("计算资源", job.resource ?: "—")
                DividerLine()
                Fact("提交时间", date(job.created))
                DividerLine()
                Fact("更新时间", date(job.updated))
            }
            if (job.options != null) {
                Section("参数")
                Group {
                    SelectionContainer {
                        Text(job.options, Modifier.padding(vertical = 12.dp),
                            fontFamily = FontFamily.Monospace, fontSize = 14.sp)
                    }
                }
            }
            if (job.cancellable) {
                Spacer(Modifier.height(15.dp))
                TextButton({ confirming = true }, Modifier.fillMaxWidth(), enabled = !cancelling) {
                    Text(if (cancelling) "取消中…" else "取消任务", color = Red, fontSize = 16.sp)
                }
                Notice(cancelError)
                if (confirming) AlertDialog(
                    onDismissRequest = { confirming = false },
                    title = { Text("取消此任务？") },
                    text = { Text(job.asset) },
                    dismissButton = { TextButton({ confirming = false }) { Text("保留任务") } },
                    confirmButton = {
                        TextButton({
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
                        }) { Text("确认取消", color = Red) }
                    },
                )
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
    Column(Modifier.padding(vertical = 9.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).clickable { showHash = !showHash }.padding(vertical = 6.dp)) {
                Text(file.id, fontWeight = FontWeight.Medium)
                Text(sizeLabel(file.bytes) + if (saved) " · 已保存" else " · SHA-256",
                    color = if (saved) Green else Muted, fontSize = 13.sp)
            }
            if (result != null) {
                CircularProgressIndicator(Modifier.size(24.dp), strokeWidth = 2.dp)
            } else if (allowed) IconButton({
                if (result != null) return@IconButton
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
            }) { Icon(painterResource(R.drawable.download), "下载 ${file.id}", tint = Blue) }
        }
        if (showHash) SelectionContainer {
            Text(file.sha256, color = Muted, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
        }
        Notice(error)
    }
}
