import XCTest
@testable import HHTools

final class RemoteTests: XCTestCase {
    private var catalog: Catalog {
        Catalog(project: "project", subject: "subject", tasks: [
            .init(kind: "retarget", assets: ["motion"]), .init(kind: "inspect", assets: ["motion"]),
            .init(kind: "train", assets: ["set"]), .init(kind: "evaluate", assets: ["set"])
        ], downloads: ["motion.npz"], backends: ["frax", "gmr"], rtc: true, replay: true)
    }

    @MainActor
    func testOnlyOriginAndValidToken() throws {
        let token = UUID().uuidString
        for invalid in ["http://example.org", "https://host/a", "https://host?secret=bad",
                        "https://user@host", "https://host#fragment", "https://host:70000"] {
            XCTAssertThrowsError(try RemoteClient(server: invalid, token: token))
        }
        XCTAssertThrowsError(try RemoteClient(server: "https://example.org", token: "bad\r\n"))
        try RemoteClient(server: "https://example.org:443/", token: token).close()
    }

    func testRegisteredAssetsAndBackends() throws {
        var draft = JobDraft(catalog: catalog)
        draft.frames = "90"
        XCTAssertEqual(try draft.submission(in: catalog).options,
                       ["backend": .string("frax"), "limit_frames": .integer(90)])
        draft.backend = "gmr"
        XCTAssertEqual(try draft.submission(in: catalog).options, ["backend": .string("gmr")])
        draft.backend = "other"
        XCTAssertThrowsError(try draft.submission(in: catalog))
        draft.kind = "inspect"
        XCTAssertEqual(try draft.submission(in: catalog).options, [:])
        draft.asset = "other"
        XCTAssertThrowsError(try draft.submission(in: catalog))
    }

    func testTrainingAndEvaluationOptions() throws {
        var draft = JobDraft(catalog: catalog)
        draft.kind = "train"
        draft.asset = "set"
        XCTAssertEqual(try draft.submission(in: catalog).options,
                       ["iterations": .integer(1500), "num_envs": .integer(2048), "seed": .integer(0)])
        draft.resume = "../path"
        XCTAssertThrowsError(try draft.submission(in: catalog))
        draft.kind = "evaluate"
        XCTAssertThrowsError(try draft.submission(in: catalog))
        draft.checkpoint = "policy-1"
        draft.record = true
        XCTAssertEqual(try draft.submission(in: catalog).options,
                       ["checkpoint": .string("policy-1"), "seed": .integer(0), "record": .bool(true)])
    }

    func testDownloadIntegrity() async throws {
        let expected = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        let file = Artifact(id: "motion.npz", size_bytes: 3, sha256: expected)
        for payload in ["abc", "ab", "abd", "abcd"] {
            let url = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
            try Data(payload.utf8).write(to: url)
            do {
                let result = try await VerifiedFile.check(temp: url, artifact: file)
                defer { result.remove() }
                XCTAssertEqual(payload, "abc")
                XCTAssertEqual(try Data(contentsOf: result.url), Data("abc".utf8))
            } catch RemoteError.integrity { XCTAssertNotEqual(payload, "abc") }
            XCTAssertFalse(FileManager.default.fileExists(atPath: url.path))
        }
    }

    func testControlCoalescing() throws {
        var command = Control(frame: 0, paused: true)
        command.merge(Control(frame: 2, zoom: 4))
        command.merge(Control(elevation: -85))
        let data = try JSONEncoder().encode(command)
        let fields = try JSONDecoder().decode([String: JSONValue].self, from: data)
        XCTAssertEqual(fields, ["frame": .integer(2), "paused": .bool(true), "zoom": .integer(4), "elevation": .integer(-85)])
        XCTAssertFalse(Pose(frame: 1, frames: 1, fps: 30, paused: true, azimuth: 1, elevation: 0, zoom: 1).valid)
    }

    func testStreamChoices() throws {
        let raw = #"{"scenes":["demo"],"applications":["Lab"],"iceServers":[]}"#
        let config = try JSONDecoder().decode(SceneConfig.self, from: Data(raw.utf8))
        XCTAssertEqual(config.choices, ["app-Lab", "demo"])
    }

    func testBothIceURLRepresentations() throws {
        let raw = #"{"scenes":["demo"],"iceServers":[{"urls":"stun:a"},{"urls":["turn:b","turns:c"]}]}"#
        let config = try JSONDecoder().decode(SceneConfig.self, from: Data(raw.utf8))
        XCTAssertEqual(config.iceServers.map(\.urls), [["stun:a"], ["turn:b", "turns:c"]])
    }
}
