import Foundation

struct Catalog: Decodable {
    struct TaskType: Decodable, Identifiable {
        let kind: String
        let assets: [String]
        var id: String { kind }
    }

    let project: String
    let subject: String
    let tasks: [TaskType]
    let downloads: [String]
    let backends: [String]?
    let rtc: Bool
    let replay: Bool

    var availableTasks: [TaskType] { tasks.filter { !$0.assets.isEmpty } }

    func assets(for kind: String) -> [String] {
        tasks.first { $0.kind == kind }?.assets ?? []
    }

    func scene(for job: Job) -> String? {
        guard rtc, replay, job.status == .succeeded,
              job.artifacts.contains(where: { $0.id == "motion.npz" }) else { return nil }
        return "job-" + job.id
    }
}

struct Artifact: Decodable, Identifiable {
    let id: String
    let size_bytes: Int64
    let sha256: String
}

enum JobStatus: String, Decodable {
    case queued, running, cancelling, cancelled, lost, succeeded, failed

    var title: String {
        switch self {
        case .queued: "排队中"
        case .running: "运行中"
        case .cancelling: "正在取消"
        case .cancelled: "已取消"
        case .lost: "节点失联"
        case .succeeded: "已完成"
        case .failed: "失败"
        }
    }

    var active: Bool { self == .running || self == .queued || self == .cancelling }
}

func taskTitle(_ kind: String) -> String {
    ["inspect": "检查", "retarget": "重映射", "prepare": "预处理", "train": "训练", "evaluate": "评测"][kind] ?? kind
}

struct Job: Decodable, Identifiable {
    let id: String
    let kind: String
    let asset_id: String
    let options: [String: JSONValue]
    let status: JobStatus
    let worker_id: String?
    let resource: String?
    let stage: String?
    let metrics: [String: Double]
    let progress: Double
    let created_at: TimeInterval
    let updated_at: TimeInterval
    let error_code: String?
    let artifacts: [Artifact]
    let cancel_requested: Bool

    var cancellable: Bool { !cancel_requested && (status == .queued || status == .running) }
}

enum JSONValue: Codable, Equatable {
    case string(String), integer(Int), number(Double), bool(Bool), array([Self]), object([String: Self]), null

    init(from decoder: Decoder) throws {
        let value = try decoder.singleValueContainer()
        if value.decodeNil() { self = .null }
        else if let item = try? value.decode(String.self) { self = .string(item) }
        else if let item = try? value.decode(Bool.self) { self = .bool(item) }
        else if let item = try? value.decode(Int.self) { self = .integer(item) }
        else if let item = try? value.decode(Double.self) { self = .number(item) }
        else if let item = try? value.decode([Self].self) { self = .array(item) }
        else { self = .object(try value.decode([String: Self].self)) }
    }

    func encode(to encoder: Encoder) throws {
        var value = encoder.singleValueContainer()
        switch self {
        case .string(let item): try value.encode(item)
        case .integer(let item): try value.encode(item)
        case .number(let item): try value.encode(item)
        case .bool(let item): try value.encode(item)
        case .array(let items): try value.encode(items)
        case .object(let items): try value.encode(items)
        case .null: try value.encodeNil()
        }
    }

    var label: String {
        switch self {
        case .string(let text): text
        case .bool(let value): value ? "是" : "否"
        default: String(decoding: (try? JSONEncoder().encode(self)) ?? Data(), as: UTF8.self)
        }
    }
}

func validName(_ value: String) -> Bool {
    value.wholeMatch(of: /[A-Za-z0-9][A-Za-z0-9_.-]{0,127}/) != nil
}

struct Submission: Encodable {
    let kind: String
    let asset_id: String
    let options: [String: JSONValue]
}

struct JobDraft {
    var kind: String
    var asset: String
    var backend: String
    var frames = ""
    var iterations = "1500"
    var environments = "2048"
    var seed = "0"
    var resume = ""
    var checkpoint = ""
    var record = false
    var custom = "{}"

    init(catalog: Catalog) {
        let task = catalog.availableTasks.first
        kind = task?.kind ?? ""
        asset = task?.assets.first ?? ""
        backend = catalog.backends?.first ?? ""
    }

    var allowsFrameLimit: Bool { ["", "newton", "frax"].contains(backend) }

    func submission(in catalog: Catalog) throws -> Submission {
        guard catalog.assets(for: kind).contains(asset) else { throw RemoteError.invalid("请选择可用资产") }
        var options: [String: JSONValue] = [:]
        func integer(_ key: String, _ value: String, _ label: String, min: Int = 1, max: Int = 2_147_483_647) throws {
            guard let number = Int(value), (min...max).contains(number) else {
                throw RemoteError.invalid("\(label)应在 \(min) 至 \(max) 之间")
            }
            options[key] = .integer(number)
        }

        switch kind {
        case "inspect", "prepare": break
        case "retarget":
            if let backends = catalog.backends, !backends.isEmpty {
                guard backends.contains(backend) else { throw RemoteError.invalid("请选择可用后端") }
                options["backend"] = .string(backend)
            }
            if allowsFrameLimit, !frames.isEmpty { try integer("limit_frames", frames, "帧数上限", max: Int.max) }
        case "train":
            try integer("iterations", iterations, "迭代轮数")
            try integer("num_envs", environments, "环境数", max: 1_048_576)
            try integer("seed", seed, "随机种子", min: 0)
            if !resume.isEmpty {
                guard validName(resume) else { throw RemoteError.invalid("请检查续训检查点 ID") }
                options["resume"] = .string(resume)
            }
        case "evaluate":
            guard validName(checkpoint) else { throw RemoteError.invalid("请填写有效的检查点 ID") }
            try integer("seed", seed, "随机种子", min: 0)
            options["checkpoint"] = .string(checkpoint)
            options["record"] = .bool(record)
        default:
            guard let parsed = try? JSONDecoder().decode([String: JSONValue].self, from: Data(custom.utf8)) else {
                throw RemoteError.invalid("参数应为 JSON 对象")
            }
            options = parsed
        }
        return Submission(kind: kind, asset_id: asset, options: options)
    }
}
