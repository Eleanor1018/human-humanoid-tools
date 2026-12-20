import SwiftUI

struct JobDetail: View {
    let workspace: Workspace
    let id: String
    let onChanged: (Job) -> Void
    @Environment(\.scenePhase) private var phase
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @State private var job: Job?
    @State private var updateError: String?
    @State private var actionError: String?
    @State private var showCancel = false
    @State private var cancelling = false
    @State private var replay = false
    @State private var downloadID: String?
    @State private var exported: VerifiedFile?
    @State private var download: Task<Void, Never>?

    init(workspace: Workspace, id: String, initial: Job?, onChanged: @escaping (Job) -> Void) {
        self.workspace = workspace
        self.id = id
        self.onChanged = onChanged
        _job = State(initialValue: initial)
    }

    var body: some View {
        List {
            if let updateError {
                Section {
                    Button { Task { await refresh() } } label: {
                        Label(updateError, systemImage: "arrow.clockwise")
                    }
                }
            }
            if let job {
                Section {
                    VStack(alignment: .leading, spacing: 10) {
                        Text(job.asset_id)
                            .font(.title2.bold())
                            .textSelection(.enabled)
                        if dynamicTypeSize.isAccessibilitySize {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(taskTitle(job.kind))
                                    .foregroundStyle(.secondary)
                                Status(job: job)
                            }
                        } else {
                            HStack(alignment: .firstTextBaseline) {
                                Text(taskTitle(job.kind))
                                    .foregroundStyle(.secondary)
                                Spacer()
                                Status(job: job)
                            }
                        }
                        if job.status == .running || job.status == .cancelling {
                            ProgressView(value: job.progress)
                            if dynamicTypeSize.isAccessibilitySize {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(job.stage == "verifying" ? "正在校验" : (job.stage ?? "进度"))
                                    Text(job.progress, format: .percent.precision(.fractionLength(1)))
                                        .monospacedDigit()
                                }
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                            } else {
                                HStack {
                                    Text(job.stage == "verifying" ? "正在校验" : (job.stage ?? "进度"))
                                    Spacer()
                                    Text(job.progress, format: .percent.precision(.fractionLength(1)))
                                        .monospacedDigit()
                                }
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                            }
                        }
                        if let error = job.error_code {
                            Text(error)
                                .foregroundStyle(.red)
                        }
                    }
                    .padding(.vertical, 4)
                    if let scene = workspace.catalog.scene(for: job) {
                        Button("播放动作", systemImage: "play.fill") { replay = true }
                            .sheet(isPresented: $replay) {
                                ReplayView(client: workspace.client, jobScene: scene, asset: job.asset_id)
                            }
                    }
                }
                if let actionError {
                    Section {
                        Text(actionError)
                            .foregroundStyle(.red)
                    }
                }
                if !job.artifacts.isEmpty {
                    Section("文件") {
                        ForEach(job.artifacts) { file in fileRow(job, file) }
                    }
                }
                if !job.metrics.isEmpty {
                    Section("指标") {
                        ForEach(job.metrics.keys.sorted(), id: \.self) { key in
                            if let value = job.metrics[key] {
                                LabeledContent(key, value: value.formatted(.number.precision(.significantDigits(1...6))))
                                    .monospacedDigit()
                            }
                        }
                    }
                }
                Section("任务信息") {
                    LabeledContent("任务 ID", value: job.id)
                        .textSelection(.enabled)
                    LabeledContent("节点", value: job.worker_id ?? "—")
                    LabeledContent("计算资源", value: job.resource ?? "—")
                    LabeledContent("提交时间", value: timestamp(job.created_at))
                        .monospacedDigit()
                    LabeledContent("更新时间", value: timestamp(job.updated_at))
                        .monospacedDigit()
                    if !job.options.isEmpty {
                        DisclosureGroup("参数") {
                            ForEach(job.options.keys.sorted(), id: \.self) { key in
                                LabeledContent(key, value: job.options[key]?.label ?? "")
                            }
                        }
                    }
                }
                if job.cancellable {
                    Section {
                        Button("取消任务", role: .destructive) { showCancel = true }
                            .disabled(cancelling)
                    }
                }
            }
        }
        .listStyle(.insetGrouped)
        .overlay {
            if job == nil && updateError == nil {
                ProgressView()
            }
        }
        .confirmationDialog("确定取消此任务？", isPresented: $showCancel, titleVisibility: .visible) {
            Button("取消任务", role: .destructive) { Task { await cancel() } }
            Button("保留任务", role: .cancel) {}
        }
        .navigationTitle("任务详情")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await refresh() }
        .task(id: phase) {
            guard phase == .active else { return }
            repeat {
                await refresh()
                guard job?.status.active ?? true else { break }
                try? await Task.sleep(for: .seconds(3))
            } while !Task.isCancelled
        }
        .sheet(item: $exported) { file in
            ExportPicker(url: file.url).onDisappear { file.remove() }
        }
        .onDisappear { download?.cancel() }
    }

    private func timestamp(_ seconds: TimeInterval) -> String {
        Date(timeIntervalSince1970: seconds).formatted(date: .abbreviated, time: .standard)
    }

    private func fileRow(_ job: Job, _ file: Artifact) -> some View {
        DisclosureGroup {
            VStack(alignment: .leading, spacing: 4) {
                Text("SHA-256")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Text(file.sha256)
                    .font(.footnote.monospaced())
                    .textSelection(.enabled)
            }
        } label: {
            HStack {
                VStack(alignment: .leading, spacing: 4) {
                    Text(file.id)
                    Text(ByteCountFormatter.string(fromByteCount: file.size_bytes, countStyle: .file))
                        .foregroundStyle(.secondary)
                        .font(.footnote)
                }
                Spacer()
                if job.status == .succeeded && workspace.catalog.downloads.contains(file.id) {
                    if downloadID == file.id {
                        ProgressView()
                    } else {
                        Button { save(job, file) } label: {
                            Image(systemName: "square.and.arrow.down")
                                .frame(minWidth: 44, minHeight: 44)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.borderless)
                        .accessibilityLabel("保存 \(file.id)")
                        .disabled(downloadID != nil)
                    }
                }
            }
        }
    }

    private func save(_ job: Job, _ file: Artifact) {
        guard downloadID == nil else { return }
        downloadID = file.id
        actionError = nil
        download = Task {
            defer { downloadID = nil }
            do {
                exported = try await workspace.client.download(job: job, file: file)
            } catch {
                if !Task.isCancelled { actionError = errorMessage(error) }
            }
        }
    }

    private func accept(_ fresh: Job) {
        guard fresh.id == id, fresh.updated_at >= (job?.updated_at ?? 0) else { return }
        job = fresh
        updateError = nil
        onChanged(fresh)
    }

    private func refresh() async {
        do {
            let fresh = try await workspace.client.job(id)
            if !Task.isCancelled { accept(fresh) }
        } catch {
            if !Task.isCancelled { updateError = errorMessage(error) }
        }
    }

    private func cancel() async {
        cancelling = true
        actionError = nil
        defer { cancelling = false }
        do { accept(try await workspace.client.cancel(id)) }
        catch { actionError = errorMessage(error) }
    }
}

private struct ExportPicker: UIViewControllerRepresentable {
    let url: URL
    func makeUIViewController(context: Context) -> UIDocumentPickerViewController {
        UIDocumentPickerViewController(forExporting: [url], asCopy: true)
    }
    func updateUIViewController(_ controller: UIDocumentPickerViewController, context: Context) {}
}
