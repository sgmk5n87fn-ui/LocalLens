import Foundation

struct RootFolder: Decodable, Identifiable {
    let id: String
    let path: String
    let name: String
    let status: String
    let fileCount: Int
    let indexedCount: Int?
    let lastScan: Double?
    let error: String?
    var online: Bool { status == "online" }
    var statusLabel: String {
        switch status {
        case "online": return "接続中"
        case "offline": return "オフライン"
        default: return "アクセス不可"
        }
    }
}

struct IndexJob: Decodable, Identifiable {
    let id: String
    let rootId: String?
    let state: String
    let phase: String
    let discovered: Int
    let completed: Int
    let reused: Int
    let errors: Int
    let current: String?
    let started: Double?
    let error: String?
    var active: Bool { ["queued", "running", "paused"].contains(state) }
    var label: String {
        switch state {
        case "completed": return "完了"
        case "running": return "処理中"
        case "paused": return "一時停止"
        case "queued": return "待機中"
        case "cancelled": return "キャンセル済み"
        case "offline": return "オフライン"
        case "partial": return "一部未完了"
        default: return "失敗"
        }
    }
}

struct FileItem: Decodable, Identifiable, Hashable {
    let id: String
    let rootId: String
    let path: String
    let name: String
    let kind: String
    let status: String
    let size: Int64
    let modified: Double?
    let rootName: String
    let rootStatus: String
    let thumbnail: String?
    let duration: Double?
    let score: Double
    let snippet: String
    let page: Int?
    let startSeconds: Double?
    let endSeconds: Double?
    let available: Bool
    let error: String?
    var url: URL { URL(fileURLWithPath: path) }
    var kindLabel: String {
        switch kind {
        case "image": return "画像"
        case "video": return "動画"
        case "text": return "テキスト"
        case "pdf": return "PDF"
        case "audio": return "音声"
        default: return "ファイル"
        }
    }
    var icon: String {
        switch kind {
        case "image": return "photo"
        case "video": return "film"
        case "pdf": return "doc.richtext"
        case "audio": return "waveform"
        default: return "doc.text"
        }
    }
}

struct VirtualCollection: Decodable, Identifiable {
    let id: String
    let name: String
    let fileCount: Int
}

struct FileIssue: Decodable, Identifiable {
    let id: String
    let path: String
    let error: String?
    let status: String
}

struct IndexStatus: Decodable {
    let roots: [RootFolder]
    let jobs: [IndexJob]
    let collections: [VirtualCollection]
    let counts: [String: Int]
    let modelState: String
    let modelError: String?
    let model: String
    let modelVariant: String?
    let indexPath: String
    let indexRevision: Int
    let segmentCount: Int
    let errors: [FileIssue]
    let operations: [FileOperation]
}

struct VaultInfo: Decodable { let exists: Bool; let unlocked: Bool }
struct ThumbnailResponse: Decodable { let data: String }

struct FileOperation: Decodable, Identifiable {
    let id: String
    let kind: String
    let state: String
    let created: Double
    let error: String?
    var label: String {
        switch state {
        case "completed": return "完了"
        case "undone": return "元に戻しました"
        case "running": return "実行中"
        case "undoing": return "Undo中"
        case "interrupted", "undo_interrupted": return "中断"
        default: return "失敗"
        }
    }
}

struct OperationFile: Decodable, Identifiable {
    let id: String
    let name: String
    let source: String
    let destination: String
    let size: Int64
    let crossVolume: Bool
}

struct OperationPreview: Decodable, Identifiable {
    let id: String
    let kind: String
    let items: [OperationFile]
    let state: String
}

struct SearchResponse: Decodable {
    let items: [FileItem]
    let semantic: Bool
    let model: String
}

enum SidebarPage: String { case library, folders, activity, settings }

struct RPCFailure: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}
