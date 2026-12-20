import CryptoKit
import Foundation
import UIKit

enum RemoteError: LocalizedError {
    case invalid(String)
    case http(Int)
    case integrity
    case noReceipt
    case stream

    var errorDescription: String? {
        switch self {
        case .invalid(let message): message
        case .http(401): "访问令牌无效或已过期"
        case .http(403): "没有访问权限"
        case .http(404): "资源不存在或已移除"
        case .http(409): "资源状态已变化，请刷新"
        case .http(413): "超出服务器大小限制"
        case .http(422): "请检查资产与任务参数"
        case .http(429): "服务繁忙，请稍后重试"
        case .http(let code): "请求失败（\(code)）"
        case .integrity: "文件大小或 SHA-256 校验失败"
        case .noReceipt: "未收到回执。请用相同参数重试，以找回任务。"
        case .stream: "回放已断开，请重试"
        }
    }
}

func errorMessage(_ error: Error) -> String {
    if let error = error as? RemoteError { return error.localizedDescription }
    if error is DecodingError { return "无法读取服务器响应" }
    return "无法连接，请检查服务器地址和网络"
}

private final class NoRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

struct VerifiedFile: Identifiable {
    let id = UUID()
    let url: URL

    func remove() {
        try? FileManager.default.removeItem(at: url.deletingLastPathComponent())
    }

    // Hash a chunk at a time, outside the main actor. Never export an unverified URL.
    static func check(temp: URL, artifact: Artifact) async throws -> Self {
        let manager = FileManager.default
        defer { try? manager.removeItem(at: temp) }
        guard validName(artifact.id) else { throw RemoteError.integrity }
        let source = try FileHandle(forReadingFrom: temp)
        defer { try? source.close() }
        var digest = SHA256()
        var size: Int64 = 0
        while let bytes = try source.read(upToCount: 1_048_576), !bytes.isEmpty {
            try Task.checkCancellation()
            size += Int64(bytes.count)
            guard size <= artifact.size_bytes else { throw RemoteError.integrity }
            digest.update(data: bytes)
        }
        guard size == artifact.size_bytes,
              digest.finalize().map({ String(format: "%02x", $0) }).joined() == artifact.sha256 else {
            throw RemoteError.integrity
        }
        let folder = manager.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        try manager.createDirectory(at: folder, withIntermediateDirectories: false)
        let file = VerifiedFile(url: folder.appending(path: artifact.id))
        do {
            try manager.moveItem(at: temp, to: file.url)
            try manager.setAttributes([.protectionKey: FileProtectionType.complete], ofItemAtPath: file.url.path)
            return file
        } catch {
            file.remove()
            throw error
        }
    }
}

// iOS may suspend an app as soon as it enters the background. Ask only for the
// finite time needed to finish an in-flight offer or its authenticated teardown.
@MainActor
private final class SignalingLease {
    private var id = UIBackgroundTaskIdentifier.invalid

    init() {
        id = UIApplication.shared.beginBackgroundTask(withName: "HHTools replay") { [weak self] in
            self?.end()
        }
    }

    func end() {
        guard id != .invalid else { return }
        UIApplication.shared.endBackgroundTask(id)
        id = .invalid
    }
}

@MainActor
final class RemoteClient {
    private let endpoint: URL
    private let transport: URLSession
    private var credential: String
    private var releases: [UUID: () -> Void] = [:]
    private var attempts: [Data: String] = [:]
    private var allowedDownloads: Set<String> = []
    private(set) var closed = false
    var onExpiry: (() -> Void)?

    init(server: String, token: String, configuration: URLSessionConfiguration = .ephemeral) throws {
        guard let parts = URLComponents(string: server),
              let host = parts.host, !host.isEmpty,
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              ["", "/"].contains(parts.percentEncodedPath),
              (1...65535).contains(parts.port ?? 443),
              let origin = parts.url else { throw RemoteError.invalid("请输入服务器根地址") }
        var allowed = parts.scheme?.lowercased() == "https"
        #if DEBUG && targetEnvironment(simulator)
        allowed = allowed || (parts.scheme == "http" && ["localhost", "127.0.0.1", "[::1]"].contains(host))
        #endif
        guard allowed else { throw RemoteError.invalid("请使用 HTTPS 地址") }
        guard token.wholeMatch(of: /[A-Za-z0-9_-]{32,256}/) != nil else {
            throw RemoteError.invalid("请检查访问令牌")
        }
        endpoint = origin.appending(path: "api/remote/v1", directoryHint: .isDirectory)
        credential = token
        configuration.urlCache = nil
        configuration.httpCookieStorage = nil
        configuration.urlCredentialStorage = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.timeoutIntervalForResource = 600
        transport = URLSession(configuration: configuration, delegate: NoRedirects(), delegateQueue: nil)
    }

    func close() {
        for key in Array(releases.keys) { release(key) }
        closed = true
        credential = ""
        attempts.removeAll()
        transport.invalidateAndCancel()
    }

    private func request(_ path: [String], method: String = "GET", query: [URLQueryItem] = [],
                         body: Data? = nil, key: String? = nil) throws -> URLRequest {
        guard !closed else { throw CancellationError() }
        guard path.allSatisfy(validName) else { throw RemoteError.invalid("无效的资源 ID") }
        var url = endpoint.appending(path: path.joined(separator: "/"), directoryHint: .notDirectory)
        if !query.isEmpty { url.append(queryItems: query) }
        var request = URLRequest(url: url, timeoutInterval: 30)
        request.httpMethod = method
        request.httpBody = body
        request.setValue("Bearer " + credential, forHTTPHeaderField: "Authorization")
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        if body != nil { request.setValue("application/json", forHTTPHeaderField: "Content-Type") }
        if let key { request.setValue(key, forHTTPHeaderField: "Idempotency-Key") }
        return request
    }

    private func check(_ response: URLResponse) throws {
        guard !closed else { throw CancellationError() }
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 { onExpiry?() }
        guard (200..<300).contains(code) else { throw RemoteError.http(code) }
    }

    private func json<T: Decodable>(_ request: URLRequest) async throws -> T {
        let (data, response) = try await transport.data(for: request)
        try check(response)
        return try JSONDecoder().decode(T.self, from: data)
    }

    func catalog() async throws -> Catalog {
        let catalog: Catalog = try await json(request(["catalog"]))
        allowedDownloads = Set(catalog.downloads)
        return catalog
    }

    static let pageSize = 20

    func list(page: Int) async throws -> [Job] {
        struct Result: Decodable { let jobs: [Job] }
        let result: Result = try await json(request(["jobs"], query: [
            .init(name: "limit", value: String(Self.pageSize + 1)),
            .init(name: "offset", value: String(Self.pageSize * page))
        ]))
        return result.jobs
    }

    func job(_ id: String) async throws -> Job { try await json(request(["jobs", id])) }

    func cancel(_ id: String) async throws -> Job {
        try await json(request(["jobs", id, "cancel"], method: "POST"))
    }

    func submit(_ submission: Submission) async throws -> Job {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        let data = try encoder.encode(submission)
        let key = attempts[data] ?? UUID().uuidString
        attempts[data] = key
        do {
            let job: Job = try await json(request(["jobs"], method: "POST", body: data, key: key))
            attempts[data] = nil
            return job
        } catch RemoteError.http(let code) where code < 500 {
            if code == 429 { throw RemoteError.invalid("队列已满，请稍后重试") }
            throw RemoteError.http(code)
        } catch { throw RemoteError.noReceipt }
    }

    func download(job: Job, file: Artifact) async throws -> VerifiedFile {
        guard job.status == .succeeded, allowedDownloads.contains(file.id),
              job.artifacts.contains(where: { $0.id == file.id && $0.sha256 == file.sha256 && $0.size_bytes == file.size_bytes })
        else { throw RemoteError.http(403) }
        var req = try request(["jobs", job.id, "artifacts", file.id])
        req.timeoutInterval = 600
        let (temp, response) = try await transport.download(for: req)
        defer { try? FileManager.default.removeItem(at: temp) }
        try check(response)
        let result = try await VerifiedFile.check(temp: temp, artifact: file)
        if closed || Task.isCancelled {
            result.remove()
            throw CancellationError()
        }
        return result
    }

    func scenes() async throws -> SceneConfig {
        var req = try request(["rtc", "config"])
        req.timeoutInterval = 12
        return try await json(req)
    }

    private func release(_ key: UUID) {
        releases.removeValue(forKey: key)?()
    }

    // An in-flight offer can allocate a server slot after the sheet has disappeared.
    // Keep its response and the matching DELETE independent of workspace cancellation.
    func offer(scene: String, sdp: String) async throws -> (Answer, () -> Void) {
        let data = try JSONEncoder().encode(["scene": scene, "sdp": sdp, "type": "offer"])
        let offer = try request(["rtc", "offer"], method: "POST", body: data)
        var cleanup = try request(["rtc", "sessions"], method: "DELETE")
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        config.timeoutIntervalForResource = 35
        let lease = SignalingLease()
        defer { lease.end() }
        let signaling = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        do {
            let (payload, response) = try await signaling.data(for: offer)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if code == 401 && !closed { onExpiry?() }
            guard (200..<300).contains(code) else { throw RemoteError.http(code) }
            let answer = try JSONDecoder().decode(Answer.self, from: payload)
            guard validName(answer.id) else { throw RemoteError.stream }
            cleanup.url?.append(path: answer.id)
            cleanup.timeoutInterval = 10
            let key = UUID()
            releases[key] = {
                let teardown = SignalingLease()
                signaling.dataTask(with: cleanup) { _, _, _ in
                    signaling.finishTasksAndInvalidate()
                    Task { @MainActor in teardown.end() }
                }.resume()
            }
            if closed { release(key) }
            return (answer, { self.release(key) })
        } catch {
            signaling.invalidateAndCancel()
            throw error
        }
    }
}
