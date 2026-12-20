import SwiftUI
import WebRTC

struct ReplayView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var phase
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
            ScrollView {
                VStack(spacing: 24) {
                    if let config {
                        if let asset {
                            Text(asset).font(.title2.bold()).lineLimit(2)
                        } else if !config.scenes.isEmpty {
                            Picker("场景", selection: $scene) {
                                ForEach(config.scenes, id: \.self) { Text($0).tag($0) }
                            }
                            .pickerStyle(.menu).disabled(session.active)
                        }
                        if !scene.isEmpty {
                            stage
                            if let pose = session.pose { controls(pose) }
                            if let error = session.error {
                                Text(error).font(.subheadline).foregroundStyle(.red)
                            }
                            if session.active {
                                Button(session.pose == nil ? "取消连接" : "断开连接") { disconnect() }
                                    .foregroundStyle(.secondary)
                            } else {
                                Button("播放", systemImage: "play.fill") {
                                    session.start(client: client, config: config, scene: scene)
                                }
                                .buttonStyle(.borderedProminent).buttonBorderShape(.capsule).controlSize(.large)
                            }
                        } else {
                            ContentUnavailableView("暂无场景", systemImage: "play.rectangle")
                        }
                    } else if let message {
                        ContentUnavailableView {
                            Label(message, systemImage: "wifi.exclamationmark")
                        } actions: {
                            Button("重试") { retries += 1 }
                        }
                    } else { ProgressView() }
                }
                .padding(20)
                .frame(maxWidth: 900)
                .frame(maxWidth: .infinity)
            }
            .scrollBounceBehavior(.basedOnSize)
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
                scene = jobScene ?? settings.scenes.first ?? ""
                if jobScene != nil { session.start(client: client, config: settings, scene: scene) }
            } catch { message = errorMessage(error) }
        }
        // A suspended scene may skip a SwiftUI update. Stop synchronously on
        // the lifecycle notifications, before the system freezes rendering.
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.willResignActiveNotification)) { _ in
            if session.pose != nil { disconnect() }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)) { _ in
            disconnect()
        }
        .onChange(of: phase) {
            if phase == .active && config == nil && message == nil { retries += 1 }
        }
        .onDisappear { disconnect() }
    }

    private func disconnect() {
        origin = nil
        initialZoom = nil
        session.stop()
    }

    private var stage: some View {
        Rectangle()
            .fill(Color(.secondarySystemBackground))
            .aspectRatio(16 / 9, contentMode: .fit)
            .overlay {
                if let track = session.track {
                    VideoSurface(track: track)
                        .id(ObjectIdentifier(track))
                        .contentShape(Rectangle())
                        .gesture(orbit.simultaneously(with: pinch))
                } else if session.active {
                    ProgressView()
                } else {
                    Image(systemName: "figure.run").font(.system(size: 60)).foregroundStyle(.tertiary)
                }
            }
            .clipShape(.rect(cornerRadius: 18))
            .accessibilityLabel("动作画面")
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

    private func controls(_ pose: Pose) -> some View {
        VStack(spacing: 15) {
            HStack {
                Button(pose.paused ? "播放" : "暂停", systemImage: pose.paused ? "play.fill" : "pause.fill") {
                    session.update(Control(paused: !pose.paused))
                }
                .labelStyle(.iconOnly).frame(width: 44, height: 44)
                Slider(value: Binding(get: { Double(pose.frame) }, set: { frame in
                    session.update(Control(frame: Int(frame.rounded()), paused: true))
                }), in: 0...Double(max(1, pose.frames - 1)), step: 1)
                .disabled(pose.frames == 1)
                .accessibilityLabel("帧")
            }
            HStack {
                Text("\(pose.frame + 1) / \(pose.frames) 帧")
                Spacer()
                Text(String(format: "%.2f s", Double(pose.frame) / pose.fps))
            }
            .font(.subheadline.monospacedDigit()).foregroundStyle(.secondary)
            HStack {
                Image(systemName: "magnifyingglass").frame(width: 44).foregroundStyle(.secondary)
                Slider(value: Binding(get: { pose.zoom }, set: { session.update(Control(zoom: $0)) }),
                       in: 0.25...4, step: 0.05)
                    .accessibilityLabel("缩放")
                Button("重置视角", systemImage: "arrow.counterclockwise") {
                    session.update(Control(azimuth: 115, elevation: -12, zoom: 1))
                }
                .labelStyle(.iconOnly).frame(width: 44, height: 44)
            }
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
