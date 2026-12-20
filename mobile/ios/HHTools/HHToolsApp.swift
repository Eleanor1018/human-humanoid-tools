import SwiftUI

@main
struct HHToolsApp: App {
    @Environment(\.scenePhase) private var phase
    @State private var session: Workspace?
    @State private var expired = false

    var body: some Scene {
        WindowGroup {
            Group {
                if let session {
                    JobList(workspace: session) { disconnect() }
                } else {
                    ConnectView(expired: $expired) { workspace in
                        workspace.client.onExpiry = {
                            disconnect()
                            expired = true
                        }
                        session = workspace
                    }
                }
            }
            .preferredColorScheme(.light)
            .tint(.blue)
            .environment(\.locale, Locale(identifier: "zh-Hans"))
            .overlay {
                if phase != .active {
                    Color.white.ignoresSafeArea().overlay { Image("Robot").resizable().frame(width: 75, height: 75).clipShape(.rect(cornerRadius: 17)) }
                }
            }
        }
    }

    private func disconnect() {
        session?.client.onExpiry = nil
        session?.client.close()
        session = nil
    }
}

struct Workspace {
    let server: String
    let client: RemoteClient
    let catalog: Catalog
}

private struct ConnectView: View {
    enum Field { case server, token }

    @Binding var expired: Bool
    let onConnected: (Workspace) -> Void
    @State private var server = ""
    @State private var token = ""
    @State private var busy = false
    @State private var message: String?
    @FocusState private var focus: Field?

    var body: some View {
        ScrollView {
            VStack(spacing: 32) {
                VStack(spacing: 12) {
                    Image("Robot").resizable().frame(width: 84, height: 84).clipShape(.rect(cornerRadius: 19)).accessibilityHidden(true)
                    Text("HHTools").font(.largeTitle.bold())
                }
                VStack(spacing: 0) {
                    HStack(spacing: 14) {
                        Image(systemName: "server.rack").frame(width: 24).foregroundStyle(.secondary)
                        TextField("服务器地址", text: $server)
                            .keyboardType(.URL).focused($focus, equals: .server)
                            .submitLabel(.next).onSubmit { focus = .token }
                            .accessibilityLabel("服务器地址")
                    }
                    .frame(minHeight: 58)
                    Divider().padding(.leading, 38)
                    HStack(spacing: 14) {
                        Image(systemName: "key").frame(width: 24).foregroundStyle(.secondary)
                        SecureField("访问令牌", text: $token)
                            .privacySensitive().focused($focus, equals: .token)
                            .submitLabel(.go).onSubmit { connect() }
                    }
                    .frame(minHeight: 58)
                }
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .padding(.horizontal, 16)
                .background(Color(.secondarySystemBackground), in: .rect(cornerRadius: 18))
                .disabled(busy)
                VStack(spacing: 15) {
                    Button(action: connect) {
                        Group {
                            if busy { ProgressView().tint(.white) }
                            else { Text("连接工作区").font(.headline) }
                        }
                        .frame(maxWidth: .infinity, minHeight: 34)
                    }
                    .buttonStyle(.borderedProminent).controlSize(.large).buttonBorderShape(.capsule)
                    .disabled(busy || server.isEmpty || token.isEmpty)
                    if let error = message ?? (expired ? "访问令牌已过期，请重新连接" : nil) {
                        Text(error).font(.subheadline).foregroundStyle(.red)
                    }
                }
            }
            .frame(maxWidth: 420)
            .padding(.horizontal, 26)
            .padding(.vertical, 45)
            .containerRelativeFrame(.vertical) { height, _ in max(360, height * 0.88) }
            .frame(maxWidth: .infinity)
        }
        .scrollDismissesKeyboard(.interactively)
        .scrollBounceBehavior(.basedOnSize)
    }

    private func connect() {
        guard !busy, !token.isEmpty, !server.isEmpty else { return }
        focus = nil
        busy = true
        expired = false
        message = nil
        Task {
            defer { busy = false }
            var pending: RemoteClient?
            do {
                let address = server.trimmingCharacters(in: .whitespacesAndNewlines)
                let client = try RemoteClient(server: address, token: token.trimmingCharacters(in: .whitespacesAndNewlines))
                pending = client
                let catalog = try await client.catalog()
                token = ""
                onConnected(Workspace(server: address, client: client, catalog: catalog))
            } catch {
                pending?.close()
                message = errorMessage(error)
            }
        }
    }
}

struct AccountView: View {
    @Environment(\.dismiss) private var dismiss
    let workspace: Workspace
    let signOut: () -> Void

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    LabeledContent("账户", value: workspace.catalog.subject)
                    LabeledContent("项目", value: workspace.catalog.project)
                    LabeledContent("服务器", value: workspace.server)
                }
                Section {
                    Button("退出登录", role: .destructive) {
                        dismiss()
                        signOut()
                    }
                }
            }
            .navigationTitle("工作区")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("完成") { dismiss() } }
            }
        }
        .presentationDetents([.medium, .large])
    }
}
