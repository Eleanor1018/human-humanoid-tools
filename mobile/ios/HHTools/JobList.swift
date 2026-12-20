import SwiftUI

struct JobList: View {
    enum Sheet: String, Identifiable {
        case account, newJob, scenes
        var id: String { rawValue }
    }

    let workspace: Workspace
    let signOut: () -> Void
    @Environment(\.scenePhase) private var phase
    @State private var sheet: Sheet?
    @State private var jobs: [Job] = []
    @State private var page = 0
    @State private var more = false
    @State private var loaded = false
    @State private var error: String?
    @State private var path: [String] = []
    @State private var receipt: Job?
    @State private var generation = 0

    private var canCreate: Bool { !workspace.catalog.availableTasks.isEmpty }

    var body: some View {
        NavigationStack(path: $path) {
            List {
                if let error {
                    Button { Task { await refresh() } } label: {
                        Label(error, systemImage: "arrow.clockwise").font(.subheadline)
                    }
                }
                ForEach(jobs) { job in
                    NavigationLink(value: job.id) {
                        JobRow(job: job)
                    }
                }
                if page > 0 || more {
                    HStack {
                        Button("上一页") { move(to: page - 1) }.disabled(page == 0)
                        Spacer()
                        Text("第 \(page + 1) 页").font(.subheadline).foregroundStyle(.secondary)
                        Spacer()
                        Button("下一页") { move(to: page + 1) }.disabled(!more)
                    }
                    .buttonStyle(.borderless)
                    .listRowSeparator(.hidden)
                }
            }
            .listStyle(.plain)
            .overlay {
                if jobs.isEmpty && error == nil {
                    if loaded {
                        ContentUnavailableView {
                            Label("暂无任务", systemImage: "tray")
                        } actions: {
                            if canCreate {
                                Button("新建任务") { sheet = .newJob }
                                    .buttonStyle(.borderedProminent).buttonBorderShape(.capsule)
                            }
                        }
                    } else { ProgressView() }
                }
            }
            .navigationTitle("任务")
            .navigationDestination(for: String.self) { id in
                JobDetail(workspace: workspace, id: id, initial: jobs.first { $0.id == id }) { update in
                    if let index = jobs.firstIndex(where: { $0.id == id }) { jobs[index] = update }
                }
            }
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("账户", systemImage: "person.crop.circle") { sheet = .account }
                }
                if workspace.catalog.rtc {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("场景回放", systemImage: "play.rectangle") { sheet = .scenes }
                    }
                }
                if canCreate {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("新建任务", systemImage: "plus") { sheet = .newJob }
                            .foregroundStyle(.blue)
                    }
                }
            }
            .refreshable { await refresh() }
            .task(id: "\(page)-\(phase == .active)-\(path.isEmpty)-\(sheet == nil)") {
                guard phase == .active, path.isEmpty, sheet == nil else { return }
                while !Task.isCancelled {
                    await refresh()
                    try? await Task.sleep(for: .seconds(5))
                }
            }
            .sheet(item: $sheet, onDismiss: showReceipt) { sheet in
                switch sheet {
                case .account: AccountView(workspace: workspace, signOut: signOut)
                case .newJob: NewJob(workspace: workspace) { receipt = $0 }
                case .scenes: ReplayView(client: workspace.client)
                }
            }
        }
    }

    private func move(to page: Int) {
        self.page = page
        jobs = []
        more = false
        loaded = false
        error = nil
    }

    private func showReceipt() {
        guard let receipt else { return }
        generation += 1
        if page != 0 { move(to: 0) }
        jobs.removeAll { $0.id == receipt.id }
        jobs.insert(receipt, at: 0)
        path = [receipt.id]
        self.receipt = nil
    }

    private func refresh() async {
        generation += 1
        let current = generation
        let requested = page
        do {
            let rows = try await workspace.client.list(page: requested)
            guard !Task.isCancelled, current == generation, page == requested else { return }
            jobs = Array(rows.prefix(RemoteClient.pageSize))
            more = rows.count > RemoteClient.pageSize
            loaded = true
            error = nil
        } catch {
            if !Task.isCancelled && current == generation { self.error = errorMessage(error) }
        }
    }
}

struct Status: View {
    let job: Job

    private var color: Color {
        switch job.status {
        case .running: .blue
        case .failed: .red
        case .lost, .cancelling: .orange
        default: .secondary
        }
    }

    var body: some View {
        HStack(spacing: 4) {
            if job.status == .succeeded { Image(systemName: "checkmark.circle") }
            Text(job.status.title)
        }
        .font(.subheadline)
        .foregroundStyle(color)
        .fixedSize()
    }
}

private struct JobRow: View {
    let job: Job

    private var icon: String {
        switch job.kind {
        case "inspect": "magnifyingglass"
        case "retarget": "figure.run"
        case "train": "waveform.path.ecg"
        case "evaluate": "chart.bar"
        case "prepare": "square.stack.3d.up"
        default: "tray"
        }
    }

    var body: some View {
        HStack(spacing: 14) {
            Image(systemName: icon)
                .font(.title3).foregroundStyle(.secondary)
                .frame(width: 44, height: 44)
                .background(Color(.secondarySystemBackground), in: .rect(cornerRadius: 13))
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(job.asset_id).font(.headline).lineLimit(1).truncationMode(.middle)
                    Spacer(minLength: 4)
                    Status(job: job)
                }
                HStack(spacing: 6) {
                    Text(taskTitle(job.kind)).lineLimit(1)
                    Text("·")
                    Text(Date(timeIntervalSince1970: job.created_at), format: .dateTime.month().day().hour().minute())
                    if job.status == .running {
                        Spacer()
                        Text(job.progress, format: .percent.precision(.fractionLength(0))).monospacedDigit()
                    }
                }
                .font(.caption).foregroundStyle(.secondary)
                if job.status == .running { ProgressView(value: job.progress) }
            }
        }
        .padding(.vertical, 7)
    }
}
