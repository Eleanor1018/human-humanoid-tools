package org.roboparty.hhtools

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private enum class Picker(val title: String) {
    KIND("任务类型"), ASSET("资产"), BACKEND("后端"),
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun JobForm(model: WorkspaceModel, draft: Draft, catalog: Catalog) {
    var picker by remember { mutableStateOf<Picker?>(null) }
    val busy = model.submitting
    val current = catalog.tasks.first { it.kind == draft.kind }
    fun edit(next: Draft) {
        if (!model.submitting) {
            model.draft = next
            model.submissionError = null
        }
    }
    fun dismiss() {
        if (picker != null) picker = null else if (!model.submitting) model.draft = null
    }
    val state = rememberModalBottomSheetState(skipPartiallyExpanded = true,
        confirmValueChange = { !model.submitting })
    ModalBottomSheet(onDismissRequest = { if (!model.submitting) model.draft = null },
        sheetState = state, containerColor = Color.White) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 22.dp).padding(bottom = 24.dp)) {
            val selection = picker
            if (selection != null) {
                val choices = when (selection) {
                    Picker.KIND -> catalog.tasks.map { it.kind }
                    Picker.ASSET -> current.assets
                    Picker.BACKEND -> catalog.backends
                }
                val value = when (selection) {
                    Picker.KIND -> draft.kind
                    Picker.ASSET -> draft.asset
                    Picker.BACKEND -> draft.backend
                }
                ChoiceList(selection.title, choices, value, ::dismiss,
                    label = { if (selection == Picker.KIND) taskTitle(it) else it },
                ) {
                    edit(when (selection) {
                        Picker.KIND -> {
                            val assets = catalog.tasks.first { task -> task.kind == it }.assets
                            Draft(it, draft.asset.takeIf { asset -> asset in assets } ?: assets.first(),
                                catalog.backends.firstOrNull().orEmpty())
                        }
                        Picker.ASSET -> draft.copy(asset = it)
                        Picker.BACKEND -> draft.copy(backend = it)
                    })
                    picker = null
                }
                return@Column
            }
            Row(Modifier.fillMaxWidth().padding(bottom = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("新建任务", Modifier.weight(1f), fontSize = 25.sp, fontWeight = FontWeight.Bold)
                if (!busy) RoundAction(Icons.Outlined.Close, "关闭", onClick = ::dismiss)
            }
            Column(Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState())) {
                Group {
                    Fact("任务类型", taskTitle(draft.kind)) { if (!busy) picker = Picker.KIND }
                    DividerLine()
                    Fact("资产", draft.asset) { if (!busy) picker = Picker.ASSET }
                }
                Spacer(Modifier.height(14.dp))
                when (draft.kind) {
                    "inspect", "prepare" -> Unit
                    "retarget" -> Group {
                        if (catalog.backends.isNotEmpty()) {
                            Fact("后端", draft.backend) { if (!busy) picker = Picker.BACKEND }
                            if (allowsFrameLimit(draft.backend)) DividerLine()
                        }
                        if (allowsFrameLimit(draft.backend)) {
                            Entry("帧数上限", draft.frameLimit, { edit(draft.copy(frameLimit = it)) },
                                "全部帧", KeyboardType.Number, !busy)
                        }
                    }
                    "train", "evaluate" -> Group {
                        val train = draft.kind == "train"
                        if (train) {
                            Entry("迭代轮数", draft.iterations, { edit(draft.copy(iterations = it)) },
                                type = KeyboardType.Number, enabled = !busy)
                            DividerLine()
                            Entry("环境数", draft.envs, { edit(draft.copy(envs = it)) },
                                type = KeyboardType.Number, enabled = !busy)
                            DividerLine()
                        }
                        Entry(if (train) "续训检查点" else "检查点", draft.checkpoint,
                            { edit(draft.copy(checkpoint = it)) }, if (train) "可选" else "必填",
                            enabled = !busy)
                        DividerLine()
                        Entry("随机种子", draft.seed, { edit(draft.copy(seed = it)) },
                            type = KeyboardType.Number, enabled = !busy)
                        if (!train) {
                            DividerLine()
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text("录制回放", Modifier.weight(1f))
                                Switch(draft.record, { edit(draft.copy(record = it)) }, enabled = !busy)
                            }
                        }
                    }
                    else -> OutlinedTextField(draft.custom, { edit(draft.copy(custom = it)) },
                        Modifier.fillMaxWidth(), enabled = !busy, minLines = 3, label = { Text("参数 JSON") })
                }
                Notice(model.submissionError)
            }
            Spacer(Modifier.height(14.dp))
            Primary("提交任务", busy, onClick = model::submit)
        }
    }
}

@Composable
fun ChoiceList(
    title: String, items: List<String>, selected: String, back: () -> Unit,
    label: (String) -> String = { it }, choose: (String) -> Unit,
) {
    BackHandler(onBack = back)
    TopBar(title, back)
    var query by remember { mutableStateOf("") }
    if (items.size > 8) {
        Group { Entry("搜索", query, { query = it }, title) }
    }
    val matches = remember(items, query) {
        if (query.isBlank()) items else items.filter { label(it).contains(query.trim(), ignoreCase = true) }
    }
    LazyColumn(Modifier.fillMaxWidth().heightIn(min = 230.dp, max = 480.dp)) {
        if (matches.isEmpty()) item { Text("无匹配结果", Modifier.padding(20.dp), color = Muted) }
        items(matches) { id ->
            Row(Modifier.fillMaxWidth().clickable { choose(id) }.heightIn(min = 52.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Text(label(id), Modifier.weight(1f).padding(vertical = 9.dp), fontSize = 17.sp)
                if (id == selected) Icon(Icons.Outlined.Check, "已选", tint = Blue)
            }
            DividerLine()
        }
    }
}
