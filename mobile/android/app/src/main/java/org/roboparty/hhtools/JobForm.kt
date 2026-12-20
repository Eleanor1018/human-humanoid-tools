package org.roboparty.hhtools

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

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
    fun selectKind(kind: String) {
        if (kind == draft.kind) return
        val assets = catalog.tasks.first { task -> task.kind == kind }.assets
        edit(
            Draft(
                kind,
                draft.asset.takeIf { asset -> asset in assets } ?: assets.first(),
                catalog.backends.firstOrNull().orEmpty(),
            )
        )
    }
    fun dismiss() {
        if (picker != null) picker = null else if (!model.submitting) model.draft = null
    }
    val state = rememberModalBottomSheetState(
        skipPartiallyExpanded = true,
        confirmValueChange = { !model.submitting },
    )
    ModalBottomSheet(
        onDismissRequest = { if (!model.submitting) model.draft = null },
        sheetState = state,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .imePadding(),
        ) {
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
                ChoiceList(
                    title = selection.title,
                    items = choices,
                    selected = value,
                    back = ::dismiss,
                    label = { if (selection == Picker.KIND) taskTitle(it) else it },
                    inSheet = true,
                ) {
                    when (selection) {
                        Picker.KIND -> selectKind(it)
                        Picker.ASSET -> edit(draft.copy(asset = it))
                        Picker.BACKEND -> edit(draft.copy(backend = it))
                    }
                    picker = null
                }
                return@Column
            }
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(start = 24.dp, end = 12.dp, bottom = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("新建任务", Modifier.weight(1f), style = MaterialTheme.typography.titleLarge)
                if (!busy) {
                    IconButton(onClick = ::dismiss) {
                        Icon(Icons.Outlined.Close, contentDescription = "关闭")
                    }
                }
            }
            Column(
                modifier = Modifier
                    .weight(1f, fill = false)
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 24.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                SegmentedChipSelector(
                    title = "任务类型",
                    options = catalog.tasks.map { it.kind },
                    selected = draft.kind,
                    enabled = !busy,
                    label = ::taskTitle,
                    onPickMore = { picker = Picker.KIND },
                    onSelect = ::selectKind,
                )
                PickerField("资产", draft.asset, enabled = !busy) {
                    picker = Picker.ASSET
                }
                when (draft.kind) {
                    "inspect", "prepare" -> Unit
                    "retarget" -> {
                        if (catalog.backends.isNotEmpty()) {
                            SegmentedChipSelector(
                                title = "后端",
                                options = catalog.backends,
                                selected = draft.backend,
                                enabled = !busy,
                                onPickMore = { picker = Picker.BACKEND },
                                onSelect = { edit(draft.copy(backend = it)) },
                            )
                        }
                        if (allowsFrameLimit(draft.backend)) {
                            InputField(
                                title = "帧数上限",
                                value = draft.frameLimit,
                                onChange = { edit(draft.copy(frameLimit = it)) },
                                placeholder = "全部帧",
                                type = KeyboardType.Number,
                                enabled = !busy,
                            )
                        }
                    }
                    "train", "evaluate" -> {
                        val train = draft.kind == "train"
                        if (train) {
                            InputField(
                                title = "迭代轮数",
                                value = draft.iterations,
                                onChange = { edit(draft.copy(iterations = it)) },
                                type = KeyboardType.Number,
                                enabled = !busy,
                            )
                            InputField(
                                title = "环境数",
                                value = draft.envs,
                                onChange = { edit(draft.copy(envs = it)) },
                                type = KeyboardType.Number,
                                enabled = !busy,
                            )
                        }
                        InputField(
                            title = if (train) "续训检查点" else "检查点",
                            value = draft.checkpoint,
                            onChange = { edit(draft.copy(checkpoint = it)) },
                            placeholder = if (train) "可选" else "必填",
                            enabled = !busy,
                        )
                        InputField(
                            title = "随机种子",
                            value = draft.seed,
                            onChange = { edit(draft.copy(seed = it)) },
                            type = KeyboardType.Number,
                            enabled = !busy,
                        )
                        if (!train) {
                            ListItem(
                                modifier = Modifier
                                    .clip(MaterialTheme.shapes.small)
                                    .clickable(enabled = !busy) {
                                        edit(draft.copy(record = !draft.record))
                                    },
                                headlineContent = { Text("录制回放") },
                                trailingContent = {
                                    Switch(
                                        checked = draft.record,
                                        onCheckedChange = { edit(draft.copy(record = it)) },
                                        enabled = !busy,
                                    )
                                },
                                colors = ListItemDefaults.colors(containerColor = Color.Transparent),
                            )
                        }
                    }
                    else -> OutlinedTextField(
                        value = draft.custom,
                        onValueChange = { edit(draft.copy(custom = it)) },
                        modifier = Modifier.fillMaxWidth(),
                        enabled = !busy,
                        minLines = 3,
                        label = { Text("参数 JSON") },
                    )
                }
                Notice(model.submissionError)
            }
            Box(Modifier.padding(horizontal = 24.dp, vertical = 16.dp)) {
                PrimaryButton("提交任务", busy = busy, onClick = model::submit)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
private fun SegmentedChipSelector(
    title: String,
    options: List<String>,
    selected: String,
    enabled: Boolean,
    label: (String) -> String = { it },
    onPickMore: () -> Unit,
    onSelect: (String) -> Unit,
) {
    if (options.size > 8) {
        PickerField(title, label(selected), enabled = enabled, onClick = onPickMore)
        return
    }
    Column(
        modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = title,
            style = MaterialTheme.typography.labelLarge,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        if (options.size in 2..3 && options.all { label(it).length <= 10 }) {
            SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                options.forEachIndexed { index, option ->
                    SegmentedButton(
                        selected = option == selected,
                        onClick = { onSelect(option) },
                        shape = SegmentedButtonDefaults.itemShape(index = index, count = options.size),
                        enabled = enabled,
                    ) {
                        Text(label(option), maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        } else {
            FlowRow(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                options.forEach { option ->
                    val isSelected = option == selected
                    FilterChip(
                        selected = isSelected,
                        onClick = { onSelect(option) },
                        enabled = enabled,
                        label = { Text(label(option), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                        leadingIcon = if (isSelected) {
                            {
                                Icon(
                                    Icons.Outlined.Check,
                                    contentDescription = null,
                                    modifier = Modifier.size(FilterChipDefaults.IconSize),
                                )
                            }
                        } else {
                            null
                        },
                    )
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChoiceList(
    title: String,
    items: List<String>,
    selected: String,
    back: () -> Unit,
    label: (String) -> String = { it },
    inSheet: Boolean = false,
    choose: (String) -> Unit,
) {
    BackHandler(onBack = back)
    if (inSheet) {
        Column(Modifier.fillMaxWidth()) {
            TopAppBar(
                title = { Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                navigationIcon = {
                    IconButton(onClick = back) {
                        Icon(Icons.AutoMirrored.Outlined.ArrowBack, contentDescription = "返回")
                    }
                },
                windowInsets = WindowInsets(0),
                colors = TopAppBarDefaults.topAppBarColors(containerColor = Color.Transparent),
            )
            ChoiceListContent(
                title = title,
                items = items,
                selected = selected,
                label = label,
                choose = choose,
                listModifier = Modifier.fillMaxWidth().heightIn(min = 230.dp, max = 480.dp),
                contentPadding = PaddingValues(bottom = 16.dp),
            )
        }
    } else {
        Scaffold(
            contentWindowInsets = WindowInsets.safeDrawing,
            topBar = {
                TopAppBar(
                    title = { Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                    navigationIcon = {
                        IconButton(onClick = back) {
                            Icon(Icons.AutoMirrored.Outlined.ArrowBack, contentDescription = "返回")
                        }
                    },
                    windowInsets = TopAppBarDefaults.windowInsets.union(
                        WindowInsets.displayCutout.only(WindowInsetsSides.Horizontal)
                    ),
                )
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
                ChoiceListContent(
                    title = title,
                    items = items,
                    selected = selected,
                    label = label,
                    choose = choose,
                    listModifier = Modifier.widthIn(max = 720.dp).fillMaxWidth().weight(1f),
                    contentPadding = PaddingValues(bottom = innerPadding.calculateBottomPadding()),
                )
            }
        }
    }
}

@Composable
private fun ColumnScope.ChoiceListContent(
    title: String,
    items: List<String>,
    selected: String,
    label: (String) -> String,
    choose: (String) -> Unit,
    listModifier: Modifier,
    contentPadding: PaddingValues,
) {
    var query by remember { mutableStateOf("") }
    if (items.size > 8) {
        OutlinedTextField(
            value = query,
            onValueChange = { query = it },
            modifier = Modifier
                .widthIn(max = 720.dp)
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 8.dp),
            singleLine = true,
            label = { Text("搜索") },
            placeholder = { Text(title) },
            leadingIcon = { Icon(Icons.Outlined.Search, contentDescription = null) },
            trailingIcon = if (query.isNotEmpty()) {
                {
                    IconButton(onClick = { query = "" }) {
                        Icon(Icons.Outlined.Close, contentDescription = "清除")
                    }
                }
            } else {
                null
            },
        )
    }
    val matches = remember(items, query) {
        if (query.isBlank()) items else items.filter { label(it).contains(query.trim(), ignoreCase = true) }
    }
    LazyColumn(
        modifier = listModifier,
        contentPadding = contentPadding,
    ) {
        if (matches.isEmpty()) {
            item {
                Text(
                    text = "无匹配结果",
                    modifier = Modifier.padding(24.dp),
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        items(matches) { id ->
            val isSelected = id == selected
            ListItem(
                modifier = Modifier.clickable { choose(id) },
                headlineContent = { Text(label(id)) },
                trailingContent = if (isSelected) {
                    {
                        Icon(
                            Icons.Outlined.Check,
                            contentDescription = "已选",
                            tint = MaterialTheme.colorScheme.primary,
                        )
                    }
                } else {
                    null
                },
                colors = ListItemDefaults.colors(
                    containerColor = if (isSelected) {
                        MaterialTheme.colorScheme.secondaryContainer.copy(alpha = 0.45f)
                    } else {
                        Color.Transparent
                    },
                ),
            )
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        }
    }
}
