import Foundation
import AppKit
import SwiftUI

@MainActor
final class Backend {
    private var process: Process?
    private var input: FileHandle?
    private var pending: [String: CheckedContinuation<Data, Error>] = [:]
    private var timeoutTasks: [String: Task<Void, Never>] = [:]
    private var generation = UUID()
    let dataDirectory: URL
    var onFailure: ((String) -> Void)?

    init() {
        let override = ProcessInfo.processInfo.environment["LOCALLENS_DATA"]
        dataDirectory = override.map { URL(fileURLWithPath: $0) }
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/LocalLens")
    }

    func start() throws {
        if process?.isRunning == true { return }
        let resources = Bundle.main.resourceURL!
        let configURL = resources.appendingPathComponent("runtime.json")
        guard let data = try? Data(contentsOf: configURL),
              let config = try JSONSerialization.jsonObject(with: data) as? [String: String],
              let python = config["python"], FileManager.default.isExecutableFile(atPath: python) else {
            throw RPCFailure(message: "Python環境が見つかりません。リポジトリの Setup.command を実行してください。")
        }
        try FileManager.default.createDirectory(at: dataDirectory, withIntermediateDirectories: true)
        let task = Process()
        let stdin = Pipe(), stdout = Pipe()
        task.executableURL = URL(fileURLWithPath: python)
        task.arguments = ["-u", resources.appendingPathComponent("backend/service.py").path, "--data", dataDirectory.path]
        var env = ProcessInfo.processInfo.environment
        env["HF_HUB_OFFLINE"] = "1"
        env["TRANSFORMERS_OFFLINE"] = "1"
        env["TOKENIZERS_PARALLELISM"] = "false"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        task.environment = env
        task.standardInput = stdin
        task.standardOutput = stdout
        let logURL = dataDirectory.appendingPathComponent("worker.log")
        if !FileManager.default.fileExists(atPath: logURL.path) { FileManager.default.createFile(atPath: logURL.path, contents: nil) }
        let log = try FileHandle(forWritingTo: logURL)
        try log.seekToEnd()
        task.standardError = log
        let token = UUID()
        generation = token
        task.terminationHandler = { [weak self] task in
            Task { @MainActor in
                guard let self, self.generation == token else { return }
                self.failAll("処理エンジンが終了しました（\(task.terminationStatus)）。設定から再起動できます。")
            }
        }
        try task.run()
        process = task
        input = stdin.fileHandleForWriting
        let handle = stdout.fileHandleForReading
        DispatchQueue(label: "LocalLens.rpc-read", qos: .userInitiated).async { [weak self] in
            var buffer = Data()
            while true {
                let chunk = handle.availableData
                if chunk.isEmpty { break }
                buffer.append(chunk)
                while let end = buffer.firstIndex(of: 10) {
                    let line = Data(buffer[..<end])
                    buffer.removeSubrange(...end)
                    Task { @MainActor [weak self] in
                        guard let self, self.generation == token else { return }
                        self.receive(line)
                    }
                }
            }
        }
    }

    func request(_ method: String, _ params: [String: Any] = [:]) async throws -> Data {
        guard process?.isRunning == true, let input else { throw RPCFailure(message: "処理エンジンに接続できません") }
        let id = UUID().uuidString
        var payload = try JSONSerialization.data(withJSONObject: ["id": id, "method": method, "params": params])
        payload.append(10)
        return try await withCheckedThrowingContinuation { continuation in
            pending[id] = continuation
            timeoutTasks[id] = Task { @MainActor [weak self] in
                let seconds: UInt64 = ["execute_operation", "undo_operation", "preview_operation"].contains(method) ? 3600 : 180
                try? await Task.sleep(nanoseconds: seconds * 1_000_000_000)
                guard !Task.isCancelled, let self, let continuation = self.pending.removeValue(forKey: id) else { return }
                self.timeoutTasks.removeValue(forKey: id)
                continuation.resume(throwing: RPCFailure(message: "処理の応答がありません。設定からエンジンを再起動してください。"))
            }
            do { try input.write(contentsOf: payload) }
            catch {
                pending.removeValue(forKey: id)
                timeoutTasks.removeValue(forKey: id)?.cancel()
                continuation.resume(throwing: error)
            }
        }
    }

    private func receive(_ data: Data) {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let id = object["id"] as? String, let continuation = pending.removeValue(forKey: id) else { return }
        timeoutTasks.removeValue(forKey: id)?.cancel()
        if let message = object["error"] as? String {
            continuation.resume(throwing: RPCFailure(message: message))
        } else if let result = object["result"], let bytes = try? JSONSerialization.data(withJSONObject: result) {
            continuation.resume(returning: bytes)
        } else { continuation.resume(throwing: RPCFailure(message: "応答を読み込めません")) }
    }

    private func failAll(_ message: String) {
        let saved = pending
        pending.removeAll()
        timeoutTasks.values.forEach { $0.cancel() }
        timeoutTasks.removeAll()
        saved.values.forEach { $0.resume(throwing: RPCFailure(message: message)) }
        onFailure?(message)
    }

    func shutdown() {
        generation = UUID()
        try? input?.close()
        let task = process
        process = nil
        input = nil
        failAll("処理エンジンを終了しました")
        // EOF gives the worker time to commit its current file; interrupted jobs recover on next launch.
        DispatchQueue.global().asyncAfter(deadline: .now() + 8) {
            if task?.isRunning == true { task?.terminate() }
        }
    }

    func restart() throws {
        // Restart must stop the old writer before a new worker starts.
        generation = UUID()
        if process?.isRunning == true { process?.terminate() }
        process?.waitUntilExit()
        process = nil
        failAll("処理エンジンを再起動しました")
        try start()
    }
}

@MainActor
final class AppStore: ObservableObject {
    @Published var status: IndexStatus?
    @Published var items: [FileItem] = []
    @Published var selection: Set<String> = []
    @Published var query = ""
    @Published var mode = "hybrid"
    @Published var kind = ""
    @Published var rootFilter = ""
    @Published var pathFilter = ""
    @Published var extensionFilter = ""
    @Published var dateFilterEnabled = false
    @Published var dateAfter = Calendar.current.date(byAdding: .year, value: -1, to: Date())!
    @Published var dateBefore = Date()
    @Published var collectionFilter: String?
    @Published var imageQuery: String?
    @Published var similarFile: FileItem?
    @Published var searching = false
    @Published var hasSemantic = false
    @Published var error: String?
    @Published var page: SidebarPage = .library
    @Published var inspectorVisible = true
    @Published var searchSeconds: Double = 0
    @Published var operationPreview: OperationPreview?
    @Published var preparingOperation = false
    @Published var operating = false
    @Published var modelChanging = false
    let backend = Backend()
    let decoder: JSONDecoder = { let x = JSONDecoder(); x.keyDecodingStrategy = .convertFromSnakeCase; return x }()
    private var timer: Timer?
    private var refreshing = false
    private var searchGeneration = UUID()
    private var lastIndexCount = -1
    private var lastRevision = -1
    private var lastSearchRefresh = Date.distantPast

    var focused: FileItem? { items.first { selection.contains($0.id) } }
    var activeJobs: [IndexJob] { status?.jobs.filter(\.active) ?? [] }
    var readyCount: Int { status?.counts["ready"] ?? 0 }

    init() {
        backend.onFailure = { [weak self] message in self?.error = message }
        do { try backend.start() }
        catch { self.error = error.localizedDescription }
        Task { await refresh(); await search() }
        timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            Task { @MainActor in await self?.refresh() }
        }
        NotificationCenter.default.addObserver(forName: NSApplication.willTerminateNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.backend.shutdown() }
        }
    }

    func refresh() async {
        guard !refreshing else { return }
        refreshing = true
        defer { refreshing = false }
        do {
            let bytes = try await backend.request("status")
            status = try decoder.decode(IndexStatus.self, from: bytes)
            if (lastIndexCount != readyCount || lastRevision != status?.indexRevision) && !searching && Date().timeIntervalSince(lastSearchRefresh) > 6 {
                lastIndexCount = readyCount
                lastRevision = status?.indexRevision ?? -1
                lastSearchRefresh = Date()
                await search()
            }
        } catch { if !modelChanging { self.error = error.localizedDescription } }
    }

    func search() async {
        let token = UUID()
        searchGeneration = token
        searching = true
        let start = Date()
        var params: [String: Any] = ["query": query, "mode": mode, "limit": 150]
        if !kind.isEmpty { params["kind"] = kind }
        if !rootFilter.isEmpty { params["root_id"] = rootFilter }
        if !pathFilter.isEmpty { params["path_filter"] = pathFilter }
        if !extensionFilter.isEmpty { params["extension"] = extensionFilter.hasPrefix(".") ? extensionFilter.lowercased() : "." + extensionFilter.lowercased() }
        if dateFilterEnabled {
            params["after"] = Calendar.current.startOfDay(for: dateAfter).timeIntervalSince1970
            params["before"] = Calendar.current.date(byAdding: .day, value: 1, to: Calendar.current.startOfDay(for: dateBefore))!.timeIntervalSince1970
        }
        if let collectionFilter { params["collection_id"] = collectionFilter }
        if let imageQuery { params["image_path"] = imageQuery }
        if let similarFile {
            params["similar_file_id"] = similarFile.id
            if let start = similarFile.startSeconds { params["similar_start_seconds"] = start }
        }
        do {
            let bytes = try await backend.request("search", params)
            let response = try decoder.decode(SearchResponse.self, from: bytes)
            guard token == searchGeneration else { return }
            items = response.items
            hasSemantic = response.semantic
            selection.formIntersection(Set(items.map(\.id)))
            searchSeconds = Date().timeIntervalSince(start)
        } catch {
            if token == searchGeneration { self.error = error.localizedDescription }
        }
        if token == searchGeneration { searching = false }
    }

    func action(_ method: String, _ params: [String: Any] = [:]) async {
        do { _ = try await backend.request(method, params); await refresh() }
        catch { self.error = error.localizedDescription }
    }

    func changeModel(_ variant: String) async {
        guard !modelChanging, variant != status?.modelVariant else { return }
        modelChanging = true
        defer { modelChanging = false }
        do {
            _ = try await backend.request("set_model", ["variant": variant])
            searchGeneration = UUID(); searching = false
            try backend.restart()
            error = nil
            await refresh()
            await search()
        } catch { self.error = error.localizedDescription }
    }

    func addFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true; panel.canChooseFiles = false
        panel.allowsMultipleSelection = true
        panel.prompt = "フォルダを登録"
        panel.message = "このフォルダの配下をローカルでインデックス化します。"
        guard panel.runModal() == .OK else { return }
        Task { for url in panel.urls { await action("add_root", ["path": url.path]) } }
    }

    func chooseImageQuery() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.png, .jpeg, .webP, .tiff]
        panel.prompt = "類似画像を探す"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        imageQuery = url.path; similarFile = nil; mode = "semantic"; page = .library
        Task { await search() }
    }

    func findSimilar(_ item: FileItem) {
        similarFile = item; imageQuery = nil; query = ""; mode = "semantic"; page = .library
        Task { await search() }
    }

    func reveal(_ item: FileItem) {
        guard item.available && FileManager.default.fileExists(atPath: item.path) else { error = "元ファイルにアクセスできません。ディスクの接続を確認してください。"; return }
        NSWorkspace.shared.activateFileViewerSelecting([item.url])
    }

    func open(_ item: FileItem) {
        guard item.available && FileManager.default.fileExists(atPath: item.path) else { error = "元ファイルにアクセスできません。"; return }
        NSWorkspace.shared.open(item.url)
    }

    func select(_ item: FileItem) {
        if NSEvent.modifierFlags.contains(.command) {
            if selection.contains(item.id) { selection.remove(item.id) } else { selection.insert(item.id) }
        } else if NSEvent.modifierFlags.contains(.shift), let first = items.firstIndex(where: { selection.contains($0.id) }), let last = items.firstIndex(where: { $0.id == item.id }) {
            selection.formUnion(items[min(first, last)...max(first, last)].map(\.id))
        } else { selection = [item.id] }
    }

    func browse(root: String = "", collection: String? = nil) {
        rootFilter = root; collectionFilter = collection; page = .library
        imageQuery = nil; similarFile = nil
        Task { await search() }
    }

    func prepareOperation(_ kind: String) {
        guard !selection.isEmpty else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true; panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.prompt = "\(kind == "move" ? "移動" : "コピー")先を選択"
        panel.message = "次の画面で変更内容を確認できます。新規フォルダも作成できます。"
        guard panel.runModal() == .OK, let destination = panel.url else { return }
        let ids = Array(selection)
        preparingOperation = true
        Task {
            defer { preparingOperation = false }
            do {
                let bytes = try await backend.request("preview_operation", ["kind": kind, "destination": destination.path, "file_ids": ids])
                operationPreview = try decoder.decode(OperationPreview.self, from: bytes)
            } catch { self.error = error.localizedDescription }
        }
    }

    func executeOperation(_ preview: OperationPreview) async {
        operating = true
        operationPreview = nil
        page = .activity
        defer { operating = false }
        await action("execute_operation", ["id": preview.id])
        await search()
    }
}
