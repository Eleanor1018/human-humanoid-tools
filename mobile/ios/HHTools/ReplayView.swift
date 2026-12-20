import SwiftUI
import WebRTC

struct ReplayView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var phase
    @Environment(\.verticalSizeClass) private var verticalSizeClass
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    let client: RemoteClient
    var jobScene: String?
    var asset: String?
    @StateObject private var session = ReplaySession()
    @State private var config: SceneConfig?
    @State private var scene = ""
    @State private var message: String?
    @State private var origin: Pose?
    @State private var initialZoom: Double?
    @State private var retries = 0

    var body: some View {
        NavigationStack {
            Group {
                if let config {
                    if !scene.isEmpty {
                        replayContent(config)
                    } else {
                        ContentUnavailableView("暂无场景", systemImage: "play.rectangle")
                    }
                } else if let message {
                    ContentUnavailableView {
                        Label(message, systemImage: "wifi.exclamationmark")
                    } actions: {
                        Button("重试") { retries += 1 }
                    }
                } else {
                    ProgressView()
                }
            }
            .navigationTitle("动作回放")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") {
                        disconnect()
                        dismiss()
                    }
                }
            }
        }
        .task(id: retries) {
            message = nil
            do {
                let settings = try await client.scenes()
                guard !Task.isCancelled, phase == .active else { return }
                config = settings
                scene = jobScene ?? settings.choices.first ?? ""
                if jobScene != nil { session.start(client: client, config: settings, scene: scene) }
            } catch { message = errorMessage(error) }
        }
        // A suspended scene may skip a SwiftUI update. Stop synchronously on
        // the lifecycle notifications, before the system freezes rendering.
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.willResignActiveNotification)) { _ in
            if session.pose != nil || session.appReady { disconnect() }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)) { _ in
            disconnect()
        }
        .onChange(of: phase) {
            if phase == .active && config == nil && message == nil { retries += 1 }
        }
        .onChange(of: touching) {
            if !touching && pressed {
                session.touch("reset", point: .zero, size: CGSize(width: 1, height: 1))
                pressed = false
            }
        }
        .onDisappear { disconnect() }
    }

    private func disconnect() {
        origin = nil
        initialZoom = nil
        session.stop()
    }

    @ViewBuilder
    private func replayContent(_ config: SceneConfig) -> some View {
        let layout = verticalSizeClass == .compact
            ? AnyLayout(HStackLayout(spacing: 0))
            : AnyLayout(VStackLayout(spacing: 0))

        layout {
            stage
                .frame(maxWidth: verticalSizeClass == .compact ? .infinity : 640)
                .padding(.horizontal)
                .padding(.top, 12)
                .padding(.bottom, verticalSizeClass == .compact ? 12 : 0)
            Form {
                if asset != nil || !config.choices.isEmpty {
                    Section {
                        if let asset {
                            Text(asset)
                                .font(.headline)
                                .textSelection(.enabled)
                        } else {
                            Picker("场景", selection: $scene) {
                                ForEach(config.choices, id: \.self) {
                                    Text($0.hasPrefix("app-") ? String($0.dropFirst(4)) : $0).tag($0)
                                }
                            }
                            .disabled(session.active)
                        }
                    }
                }
                if let pose = session.pose {
                    Section {
                        controls(pose)
                    }
                }
                Section {
                    if session.active {
                        Button(session.pose != nil || session.appReady ? "断开连接" : "取消连接", role: .destructive) {
                            disconnect()
                        }
                    } else {
                        Button("播放", systemImage: "play.fill") {
                            session.start(client: client, config: config, scene: scene)
                        }
                    }
                } footer: {
                    if let error = session.error {
                        Text(error)
                            .foregroundStyle(.red)
                    }
                }
            }
            .formStyle(.grouped)
        }
        .background(Color(.systemGroupedBackground).ignoresSafeArea())
    }

    private var stage: some View {
        Rectangle()
            .fill(Color(.secondarySystemGroupedBackground))
            .aspectRatio(16 / 9, contentMode: .fit)
            .overlay {
                if let track = session.track {
                    VideoSurface(track: track)
                        .id(ObjectIdentifier(track))
                        .overlay {
                            if session.appReady {
                                GeometryReader { geometry in
                                    Color.clear
                                        .contentShape(Rectangle())
                                        .gesture(applicationTouch(size: geometry.size))
                                }
                            } else {
                                Color.clear
                                    .contentShape(Rectangle())
                                    .gesture(orbit.simultaneously(with: pinch))
                            }
                        }
                } else if session.active {
                    ProgressView()
                } else {
                    Image(systemName: "figure.run")
                        .font(.largeTitle)
                        .foregroundStyle(.tertiary)
                        .accessibilityHidden(true)
                }
            }
            .clipShape(.rect(cornerRadius: 10, style: .continuous))
            .accessibilityLabel("动作画面")
    }

    @GestureState private var touching = false
    @State private var pressed = false

    private func applicationTouch(size: CGSize) -> some Gesture {
        DragGesture(minimumDistance: 0)
            .updating($touching) { _, state, _ in state = true }
            .onChanged { event in
                if !pressed {
                    session.touch("down", point: event.startLocation, size: size)
                    pressed = true
                }
                session.touch("move", point: event.location, size: size)
            }
            .onEnded { event in
                session.touch("up", point: event.location, size: size)
                pressed = false
            }
    }

    private var orbit: some Gesture {
        DragGesture(minimumDistance: 4)
            .onChanged { gesture in
                if origin == nil { origin = session.pose }
                guard let origin else { return }
                let a = origin.azimuth + gesture.translation.width * 0.6
                let elevation = min(85, max(-85, origin.elevation + gesture.translation.height * 0.4))
                session.update(Control(azimuth: a.truncatingRemainder(dividingBy: 360), elevation: elevation))
            }
            .onEnded { _ in origin = nil }
    }

    private var pinch: some Gesture {
        MagnifyGesture()
            .onChanged { gesture in
                if initialZoom == nil { initialZoom = session.pose?.zoom }
                guard let initialZoom else { return }
                session.update(Control(zoom: min(4, max(0.25, initialZoom * gesture.magnification))))
            }
            .onEnded { _ in initialZoom = nil }
    }

    @ViewBuilder
    private func controls(_ pose: Pose) -> some View {
        VStack(spacing: 8) {
            HStack(spacing: 12) {
                Button {
                    session.update(Control(paused: !pose.paused))
                } label: {
                    Image(systemName: pose.paused ? "play.fill" : "pause.fill")
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.borderless)
                .accessibilityLabel(pose.paused ? "播放" : "暂停")
                Slider(
                    value: Binding(
                        get: { Double(pose.frame) },
                        set: { frame in
                            session.update(Control(frame: Int(frame.rounded()), paused: true))
                        }
                    ),
                    in: 0...Double(max(1, pose.frames - 1)),
                    step: 1
                )
                .disabled(pose.frames == 1)
                .accessibilityLabel("帧")
            }
            if dynamicTypeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 2) {
                    Text("\(pose.frame + 1) / \(pose.frames) 帧")
                    Text(String(format: "%.2f s", Double(pose.frame) / pose.fps))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .font(.footnote.monospacedDigit())
                .foregroundStyle(.secondary)
            } else {
                HStack {
                    Text("\(pose.frame + 1) / \(pose.frames) 帧")
                    Spacer()
                    Text(String(format: "%.2f s", Double(pose.frame) / pose.fps))
                }
                .font(.footnote.monospacedDigit())
                .foregroundStyle(.secondary)
            }
        }
        Slider(
            value: Binding(
                get: { pose.zoom },
                set: { session.update(Control(zoom: $0)) }
            ),
            in: 0.25...4,
            step: 0.05
        ) {
            Text("缩放")
        } minimumValueLabel: {
            Image(systemName: "minus.magnifyingglass")
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
        } maximumValueLabel: {
            Image(systemName: "plus.magnifyingglass")
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
        }
        .accessibilityLabel("缩放")
        Button("重置视角", systemImage: "arrow.counterclockwise") {
            session.update(Control(azimuth: 115, elevation: -12, zoom: 1))
        }
    }
}

private struct VideoSurface: UIViewRepresentable {
    let track: RTCVideoTrack

    func makeCoordinator() -> RTCVideoTrack { track }
    func makeUIView(context: Context) -> RTCMTLVideoView {
        let view = RTCMTLVideoView(frame: .zero)
        view.videoContentMode = .scaleAspectFit
        track.add(view)
        return view
    }
    func updateUIView(_ view: RTCMTLVideoView, context: Context) {}
    static func dismantleUIView(_ view: RTCMTLVideoView, coordinator: RTCVideoTrack) {
        coordinator.remove(view)
    }
}
