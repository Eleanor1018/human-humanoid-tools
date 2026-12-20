import SwiftUI
import WebRTC

struct SceneConfig: Decodable {
    struct Server: Decodable {
        let urls: [String]
        let username: String?
        let credential: String?

        enum CodingKeys: String, CodingKey { case urls, username, credential }

        init(from decoder: Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            if let single = try? values.decode(String.self, forKey: .urls) { urls = [single] }
            else { urls = try values.decode([String].self, forKey: .urls) }
            username = try values.decodeIfPresent(String.self, forKey: .username)
            credential = try values.decodeIfPresent(String.self, forKey: .credential)
        }
    }

    let scenes: [String]
    let applications: [String]?
    var choices: [String] { (applications ?? []).map { "app-" + $0 } + scenes }
    let iceServers: [Server]
}

struct Answer: Decodable {
    let id: String
    let sdp: String
    let type: String
}

struct Pose: Decodable {
    var frame: Int
    let frames: Int
    let fps: Double
    var paused: Bool
    var azimuth: Double
    var elevation: Double
    var zoom: Double

    var valid: Bool {
        (0..<max(0, frames)).contains(frame) && fps > 0 && (0.25...4).contains(zoom)
            && (-360...360).contains(azimuth) && (-85...85).contains(elevation)
    }
}

struct Control: Encodable {
    var frame: Int?
    var paused: Bool?
    var azimuth: Double?
    var elevation: Double?
    var zoom: Double?

    mutating func merge(_ change: Control) {
        frame = change.frame ?? frame
        paused = change.paused ?? paused
        azimuth = change.azimuth ?? azimuth
        elevation = change.elevation ?? elevation
        zoom = change.zoom ?? zoom
    }
}

@MainActor
final class ReplaySession: NSObject, ObservableObject {
    @Published private(set) var pose: Pose?
    @Published private(set) var track: RTCVideoTrack?
    @Published private(set) var error: String?
    @Published private(set) var active = false
    @Published private(set) var appReady = false
    private var isApp = false
    private struct AppStatus: Decodable { let ready: Bool }
    private struct Pointer: Encodable {
        let type: String
        let x: Double
        let y: Double
    }
    private var peer: RTCPeerConnection?
    private var channel: RTCDataChannel?
    private var release: (() -> Void)?
    private var heartbeat: Task<Void, Never>?
    private var flush: Task<Void, Never>?
    private var pending = Control()
    private var lastMove: Data?
    private var moveTimer: Task<Void, Never>?
    private var deadline = ContinuousClock.now

    private static let factory: RTCPeerConnectionFactory = {
        RTCInitializeSSL()
        return RTCPeerConnectionFactory(encoderFactory: RTCDefaultVideoEncoderFactory(),
                                        decoderFactory: RTCDefaultVideoDecoderFactory())
    }()

    func start(client: RemoteClient, config: SceneConfig, scene: String) {
        guard !active, !client.closed, !scene.isEmpty else { return }
        isApp = scene.hasPrefix("app-")
        active = true
        error = nil
        let settings = RTCConfiguration()
        settings.sdpSemantics = .unifiedPlan
        settings.iceServers = config.iceServers.map {
            RTCIceServer(urlStrings: $0.urls, username: $0.username, credential: $0.credential)
        }
        let constraints = RTCMediaConstraints(mandatoryConstraints: nil, optionalConstraints: nil)
        let video = RTCRtpTransceiverInit()
        video.direction = .recvOnly
        guard let pc = Self.factory.peerConnection(with: settings, constraints: constraints, delegate: self),
              pc.addTransceiver(of: .video, init: video) != nil,
              let control = pc.dataChannel(forLabel: "control", configuration: RTCDataChannelConfiguration()) else {
            fail()
            return
        }
        peer = pc
        channel = control
        control.delegate = self
        deadline = .now + .seconds(45)
        heartbeat = Task { [weak self] in
            var nextPing = ContinuousClock.now + .seconds(10)
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                guard !Task.isCancelled, let self, self.active else { return }
                if .now >= self.deadline || client.closed { self.fail(); return }
                if .now >= nextPing {
                    _ = self.send(Data("ping".utf8))
                    nextPing = .now + .seconds(10)
                }
            }
        }
        // Intentionally unstructured. A late successful offer still needs its DELETE.
        Task {
            do {
                let local = try await pc.offer(for: constraints)
                guard peer === pc else { return }
                try await pc.setLocalDescription(local)
                let limit = ContinuousClock.now + .seconds(12)
                while pc.iceGatheringState != .complete {
                    guard peer === pc else { return }
                    guard .now < limit else { throw RemoteError.stream }
                    try await Task.sleep(for: .milliseconds(60))
                }
                guard peer === pc, let sdp = pc.localDescription?.sdp else { return }
                let (answer, cleanup) = try await client.offer(scene: scene, sdp: sdp)
                guard peer === pc, !client.closed else { cleanup(); return }
                release = cleanup
                guard answer.type == "answer" else { throw RemoteError.stream }
                try await pc.setRemoteDescription(RTCSessionDescription(type: .answer, sdp: answer.sdp))
                guard peer === pc else { return }
                guard let videoTrack = pc.receivers.compactMap({ $0.track as? RTCVideoTrack }).first else {
                    throw RemoteError.stream
                }
                track = videoTrack
            } catch {
                if peer === pc { fail(error) }
            }
        }
    }

    func stop() {
        active = false
        appReady = false
        isApp = false
        release?()
        release = nil
        heartbeat?.cancel()
        heartbeat = nil
        flush?.cancel()
        flush = nil
        pending = Control()
        moveTimer?.cancel()
        moveTimer = nil
        lastMove = nil
        channel?.delegate = nil
        channel?.close()
        channel = nil
        peer?.delegate = nil
        peer?.close()
        peer = nil
        track = nil
        pose = nil
    }

    private func fail(_ reason: Error = RemoteError.stream) {
        stop()
        switch reason as? RemoteError {
        case .http(409): error = "应用正在使用中"
        case .http(429): error = "回放名额已满，请稍后重试"
        case .http(503): error = "此场景暂时无法渲染"
        case .http(404): error = "暂无可用回放"
        default: error = RemoteError.stream.localizedDescription
        }
    }

    private func send(_ bytes: Data) -> Bool {
        guard let channel, channel.readyState == .open, channel.bufferedAmount < 16_384 else { return false }
        return channel.sendData(RTCDataBuffer(data: bytes, isBinary: false))
    }

    func touch(_ type: String, point: CGPoint, size: CGSize) {
        guard appReady, size.width > 0, size.height > 0 else { return }
        let pointer = Pointer(type: type, x: min(1, max(0, point.x / size.width)),
                              y: min(1, max(0, point.y / size.height)))
        guard let data = try? JSONEncoder().encode(pointer) else { return }
        if type == "move" {
            lastMove = data
            guard moveTimer == nil else { return }
            moveTimer = Task { [weak self] in
                try? await Task.sleep(for: .milliseconds(33))
                guard !Task.isCancelled else { return }
                self?.flushMove()
            }
        } else {
            flushMove()
            if !send(data) { fail() }
        }
    }

    private func flushMove() {
        moveTimer?.cancel()
        moveTimer = nil
        if let lastMove { _ = send(lastMove) }
        lastMove = nil
    }

    func update(_ change: Control) {
        guard var current = pose, active else { return }
        current.frame = change.frame ?? current.frame
        current.paused = change.paused ?? current.paused
        current.azimuth = change.azimuth ?? current.azimuth
        current.elevation = change.elevation ?? current.elevation
        current.zoom = change.zoom ?? current.zoom
        guard current.valid else { return }
        pose = current
        pending.merge(change)
        guard flush == nil else { return }
        flush = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(33))
                guard !Task.isCancelled, let self, self.active else { return }
                if let payload = try? JSONEncoder().encode(self.pending), self.send(payload) {
                    self.pending = Control()
                    self.flush = nil
                    return
                }
            }
        }
    }
}

extension ReplaySession: RTCPeerConnectionDelegate, RTCDataChannelDelegate {
    nonisolated func peerConnection(_ pc: RTCPeerConnection, didChange state: RTCPeerConnectionState) {
        guard [.failed, .closed].contains(state) else { return }
        Task { @MainActor in if self.peer === pc { self.fail() } }
    }

    nonisolated func dataChannelDidChangeState(_ channel: RTCDataChannel) {
        guard channel.readyState == .closed else { return }
        Task { @MainActor in if self.channel === channel { self.fail() } }
    }

    nonisolated func dataChannel(_ channel: RTCDataChannel, didReceiveMessageWith buffer: RTCDataBuffer) {
        let bytes = buffer.data
        Task { @MainActor in
            guard self.channel === channel else { return }
            if self.isApp {
                guard (try? JSONDecoder().decode(AppStatus.self, from: bytes))?.ready == true else {
                    self.fail()
                    return
                }
                self.deadline = .now + .seconds(15)
                self.appReady = true
                return
            }
            guard let pose = try? JSONDecoder().decode(Pose.self, from: bytes), pose.valid else {
                self.fail()
                return
            }
            self.deadline = .now + .seconds(15)
            if self.flush == nil { self.pose = pose }
        }
    }

    nonisolated func peerConnection(_ pc: RTCPeerConnection, didChange state: RTCSignalingState) {}
    nonisolated func peerConnection(_ pc: RTCPeerConnection, didAdd stream: RTCMediaStream) {}
    nonisolated func peerConnection(_ pc: RTCPeerConnection, didRemove stream: RTCMediaStream) {}
    nonisolated func peerConnectionShouldNegotiate(_ pc: RTCPeerConnection) {}
    nonisolated func peerConnection(_ pc: RTCPeerConnection, didChange state: RTCIceConnectionState) {}
    nonisolated func peerConnection(_ pc: RTCPeerConnection, didChange state: RTCIceGatheringState) {}
    nonisolated func peerConnection(_ pc: RTCPeerConnection, didGenerate candidate: RTCIceCandidate) {}
    nonisolated func peerConnection(_ pc: RTCPeerConnection, didRemove candidates: [RTCIceCandidate]) {}
    nonisolated func peerConnection(_ pc: RTCPeerConnection, didOpen channel: RTCDataChannel) {}
}
