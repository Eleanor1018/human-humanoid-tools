import SwiftUI

struct NewJob: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    let workspace: Workspace
    let onCreated: (Job) -> Void
    @State private var draft: JobDraft
    @State private var error: String?
    @State private var busy = false

    init(workspace: Workspace, onCreated: @escaping (Job) -> Void) {
        self.workspace = workspace
        self.onCreated = onCreated
        _draft = State(initialValue: JobDraft(catalog: workspace.catalog))
    }

    private var assets: [String] { workspace.catalog.assets(for: draft.kind) }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Picker("任务类型", selection: $draft.kind) {
                        ForEach(workspace.catalog.availableTasks) { task in
                            Text(taskTitle(task.kind)).tag(task.kind)
                        }
                    }
                    .onChange(of: draft.kind) {
                        draft.asset = assets.first ?? ""
                        draft.custom = "{}"
                        error = nil
                    }
                    NavigationLink {
                        AssetPicker(assets: assets, selection: $draft.asset)
                    } label: {
                        LabeledContent("资产", value: draft.asset)
                    }
                }
                options
                if let error {
                    Section {
                        Text(error)
                            .foregroundStyle(.red)
                    }
                }
            }
            .formStyle(.grouped)
            .scrollDismissesKeyboard(.interactively)
            .autocorrectionDisabled()
            .textInputAutocapitalization(.never)
            .disabled(busy)
            .interactiveDismissDisabled(busy)
            .navigationTitle("新建任务")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                        .disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    if busy {
                        ProgressView()
                    } else {
                        Button("提交") { Task { await submit() } }
                            .disabled(draft.asset.isEmpty)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var options: some View {
        switch draft.kind {
        case "inspect", "prepare": EmptyView()
        case "retarget":
            Section {
                if let backends = workspace.catalog.backends, !backends.isEmpty {
                    Picker("后端", selection: $draft.backend) {
                        ForEach(backends, id: \.self) { Text($0).tag($0) }
                    }
                }
                if draft.allowsFrameLimit {
                    entry("帧数上限", $draft.frames, prompt: "全部帧").keyboardType(.numberPad)
                }
            }
        case "train":
            Section {
                entry("迭代轮数", $draft.iterations).keyboardType(.numberPad)
                entry("环境数", $draft.environments).keyboardType(.numberPad)
                entry("随机种子", $draft.seed).keyboardType(.numberPad)
                entry("续训检查点", $draft.resume, prompt: "可选")
            }
        case "evaluate":
            Section {
                entry("检查点", $draft.checkpoint, prompt: "检查点 ID")
                entry("随机种子", $draft.seed).keyboardType(.numberPad)
                Toggle("录制回放", isOn: $draft.record)
            }
        default:
            Section("参数（JSON）") {
                TextEditor(text: $draft.custom)
                    .font(.body.monospaced())
                    .frame(minHeight: 130)
            }
        }
    }

    private func entry(_ title: String, _ value: Binding<String>, prompt: String = "") -> some View {
        LabeledContent(title) {
            TextField(title, text: value, prompt: Text(prompt))
                .multilineTextAlignment(dynamicTypeSize.isAccessibilitySize ? .leading : .trailing)
        }
    }

    private func submit() async {
        guard !busy else { return }
        busy = true
        error = nil
        defer { busy = false }
        do {
            let submission = try draft.submission(in: workspace.catalog)
            let created = try await workspace.client.submit(submission)
            onCreated(created)
            dismiss()
        } catch { self.error = errorMessage(error) }
    }
}

private struct AssetPicker: View {
    @Environment(\.dismiss) private var dismiss
    let assets: [String]
    @Binding var selection: String
    @State private var query = ""

    private var filtered: [String] {
        assets.filter { query.isEmpty || $0.localizedCaseInsensitiveContains(query) }
    }

    var body: some View {
        List {
            if !filtered.isEmpty {
                Section {
                    ForEach(filtered, id: \.self) { id in
                        Button {
                            selection = id
                            dismiss()
                        } label: {
                            HStack {
                                Text(id)
                                    .foregroundStyle(.primary)
                                Spacer()
                                if id == selection {
                                    Image(systemName: "checkmark")
                                        .fontWeight(.semibold)
                                        .foregroundStyle(.tint)
                                        .accessibilityHidden(true)
                                }
                            }
                        }
                        .accessibilityAddTraits(id == selection ? .isSelected : AccessibilityTraits())
                    }
                }
            }
        }
        .listStyle(.insetGrouped)
        .overlay {
            if filtered.isEmpty && !query.isEmpty {
                ContentUnavailableView.search(text: query)
            }
        }
        .searchable(text: $query, prompt: "搜索资产")
        .navigationTitle("资产")
        .navigationBarTitleDisplayMode(.inline)
    }
}
