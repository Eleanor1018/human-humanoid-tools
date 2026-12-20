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
            .environment(\.locale, Locale(identifier: "zh-Hans"))
            .overlay {
                if phase != .active {
                    Color(.systemBackground)
                        .ignoresSafeArea()
                        .overlay {
                            Image("Robot")
                                .resizable()
                                .scaledToFit()
                                .frame(width: 75, height: 75)
                                .clipShape(.rect(cornerRadius: 17, style: .continuous))
                                .accessibilityHidden(true)
                        }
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
        NavigationStack {
            Form {
                Section {
                    VStack(spacing: 12) {
                        Image("Robot")
                            .resizable()
                            .scaledToFit()
                            .frame(width: 76, height: 76)
                            .clipShape(.rect(cornerRadius: 17, style: .continuous))
                            .accessibilityHidden(true)
                        Text("HHTools")
                            .font(.largeTitle.bold())
                    }
                    .frame(maxWidth: .infinity)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                    .listRowInsets(EdgeInsets(top: 16, leading: 0, bottom: 4, trailing: 0))
                }

                Section {
                    Label {
                        TextField("服务器地址", text: $server)
                            .keyboardType(.URL)
                            .textContentType(.URL)
                            .focused($focus, equals: .server)
                            .submitLabel(.next)
                            .onSubmit { focus = .token }
                            .accessibilityLabel("服务器地址")
                    } icon: {
                        Image(systemName: "server.rack")
                            .foregroundStyle(.secondary)
                            .accessibilityHidden(true)
                    }
                    Label {
                        SecureField("访问令牌", text: $token)
                            .privacySensitive()
                            .focused($focus, equals: .token)
                            .submitLabel(.go)
                            .onSubmit { connect() }
                    } icon: {
                        Image(systemName: "key")
                            .foregroundStyle(.secondary)
                            .accessibilityHidden(true)
                    }
                }
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .disabled(busy)

                Section {
                    Button(action: connect) {
                        if busy {
                            ProgressView()
                                .frame(maxWidth: .infinity)
                        } else {
                            Text("连接工作区")
                                .fontWeight(.semibold)
                                .frame(maxWidth: .infinity)
                        }
                    }
                    .disabled(busy || server.isEmpty || token.isEmpty)
                } footer: {
                    if let error = message ?? (expired ? "访问令牌已过期，请重新连接" : nil) {
                        Text(error)
                            .foregroundStyle(.red)
                    }
                }
            }
            .formStyle(.grouped)
            .scrollDismissesKeyboard(.interactively)
            .navigationBarTitleDisplayMode(.inline)
        }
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
            .formStyle(.grouped)
            .navigationTitle("工作区")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("完成") { dismiss() } }
            }
        }
        .presentationDetents([.medium, .large])
    }
}
