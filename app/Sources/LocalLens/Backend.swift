import Foundation
import AppKit
import SwiftUI
import Darwin

@MainActor
final class Backend {
    private var process: Process?
    private var input: FileHandle?
    private var pending: [String: CheckedContinuation<Data, Error>] = [:]
    private var timeoutTasks: [String: Task<Void, Never>] = [:]
    private var generation = UUID()
    let dataDirectory: URL
    private(set) var secret = false
    var onFailure: ((String) -> Void)?

    init() {
        let configURL = Bundle.main.resourceURL?.appendingPathComponent("runtime.json")
        let config = configURL.flatMap { try? Data(contentsOf: $0) }
            .flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: String] }
        let override = ProcessInfo.processInfo.environment["LOCALLENS_DATA"] ?? config?["data"]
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
        task.arguments = ["-u", resources.appendingPathComponent("backend/service.py").path, "--data", dataDirectory.path] + (secret ? ["--secret"] : [])
        var env = ProcessInfo.processInfo.environment
        env["HF_HUB_OFFLINE"] = "1"
        env["TRANSFORMERS_OFFLINE"] = "1"
        env["TOKENIZERS_PARALLELISM"] = "false"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        task.environment = env
        task.standardInput = stdin
        task.standardOutput = stdout
        if secret {
            task.standardError = FileHandle.nullDevice
        } else {
            let logURL = dataDirectory.appendingPathComponent("worker.log")
            if !FileManager.default.fileExists(atPath: logURL.path) { FileManager.default.createFile(atPath: logURL.path, contents: nil) }
            let log = try FileHandle(forWritingTo: logURL)
            try log.seekToEnd()
            task.standardError = log
        }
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

    private func terminate(_ task: Process) {
        if task.isRunning {
            if kill(-task.processIdentifier, SIGTERM) != 0 { task.terminate() }
        }
    }

    func shutdown() {
        generation = UUID()
        try? input?.close()
        let task = process
        process = nil
        input = nil
        failAll("処理エンジンを終了しました")
        if secret, let task { terminate(task); return }
        // EOF gives the worker time to commit its current file; interrupted jobs recover on next launch.
        DispatchQueue.global().asyncAfter(deadline: .now() + 8) {
            if task?.isRunning == true { task?.terminate() }
        }
    }

    func restart(secret nextSecret: Bool? = nil) async throws {
        // Restart must stop the old writer before a new worker starts.
        generation = UUID()
        let old = process
        if let old {
            terminate(old)
            await withCheckedContinuation { continuation in
                DispatchQueue.global().async {
                    old.waitUntilExit()
                    continuation.resume()
                }
            }
        }
        process = nil
        input = nil
        failAll("処理エンジンを再起動しました")
        if let nextSecret { secret = nextSecret }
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
    @Published var isSecret = false
    @Published var vaultUnlocked = false
    @Published var vaultExists = false
    @Published var sessionChanging = false
    @Published var sessionID = UUID()
    @Published var vaultError: String?
    @Published var showPasswordChange = false
    let backend = Backend()
    let decoder: JSONDecoder = { let x = JSONDecoder(); x.keyDecodingStrategy = .convertFromSnakeCase; return x }()
    private var timer: Timer?
    private var refreshing = false
    private var searchGeneration = UUID()
    private var lastIndexCount = -1
    private var lastRevision = -1
    private var lastSearchRefresh = Date.distantPast
    private var lastInteraction = Date()
    private var lockAfterTransition = false
    private var eventMonitor: Any?
    var canRead: Bool { !isSecret || vaultUnlocked }

    var focused: FileItem? { items.first { selection.contains($0.id) } }
    var activeJobs: [IndexJob] { status?.jobs.filter(\.active) ?? [] }
    var readyCount: Int { status?.counts["ready"] ?? 0 }

    init() {
        backend.onFailure = { [weak self] message in self?.error = message }
        do { try backend.start() }
        catch { self.error = error.localizedDescription }
        Task { await refresh(); await search() }
        timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                if self.isSecret && self.vaultUnlocked && Date().timeIntervalSince(self.lastInteraction) >= 300 {
                    await self.lockVault()
                } else { await self.refresh() }
            }
        }
        eventMonitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .mouseMoved, .leftMouseDown, .rightMouseDown, .scrollWheel]) { [weak self] event in
            self?.lastInteraction = Date(); return event
        }
        let workspace = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.willSleepNotification, NSWorkspace.screensDidSleepNotification, NSWorkspace.sessionDidResignActiveNotification] {
            workspace.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in await self?.lockVault() }
            }
        }
        DistributedNotificationCenter.default().addObserver(forName: NSNotification.Name("com.apple.screenIsLocked"), object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in await self?.lockVault() }
        }
        NotificationCenter.default.addObserver(forName: NSApplication.willTerminateNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.backend.shutdown() }
        }
    }

    func refresh() async {
        guard canRead, !refreshing else { return }
        let session = sessionID
        refreshing = true
        defer { refreshing = false }
        do {
            let bytes = try await backend.request("status")
            guard session == sessionID, canRead else { return }
            status = try decoder.decode(IndexStatus.self, from: bytes)
            if (lastIndexCount != readyCount || lastRevision != status?.indexRevision) && !searching && Date().timeIntervalSince(lastSearchRefresh) > 6 {
                lastIndexCount = readyCount
                lastRevision = status?.indexRevision ?? -1
                lastSearchRefresh = Date()
                await search()
            }
        } catch { if session == sessionID && !modelChanging && !sessionChanging { self.error = error.localizedDescription } }
    }

    func search() async {
        guard canRead else { return }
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
        guard canRead, !sessionChanging else { return }
        let session = sessionID
        do {
            _ = try await backend.request(method, params)
            if session == sessionID { await refresh() }
        } catch { if session == sessionID { self.error = error.localizedDescription } }
    }

    func changeModel(_ variant: String) async {
        guard canRead, !sessionChanging, !modelChanging, variant != status?.modelVariant else { return }
        let session = sessionID
        modelChanging = true
        defer { modelChanging = false }
        do {
            _ = try await backend.request("set_model", ["variant": variant])
            guard session == sessionID else { return }
            searchGeneration = UUID(); searching = false
            if isSecret { await lockVault(); return }
            try await backend.restart()
            error = nil
            await refresh()
            await search()
        } catch { if session == sessionID { self.error = error.localizedDescription } }
    }

    private func clearSession() {
        sessionID = UUID(); searchGeneration = UUID()
        status = nil; items = []; selection = []
        query = ""; mode = "hybrid"; kind = ""; rootFilter = ""; pathFilter = ""; extensionFilter = ""
        collectionFilter = nil; imageQuery = nil; similarFile = nil; dateFilterEnabled = false
        error = nil; vaultError = nil; searching = false; hasSemantic = false; searchSeconds = 0
        operationPreview = nil; preparingOperation = false; showPasswordChange = false
        page = .library; lastIndexCount = -1; lastRevision = -1
    }

    func enterSecret() async {
        guard !sessionChanging, !modelChanging, !operating, !preparingOperation else { return }
        sessionChanging = true; isSecret = true; vaultUnlocked = false; lockAfterTransition = false
        clearSession()
        do {
            try await backend.restart(secret: true)
            let info = try decoder.decode(VaultInfo.self, from: await backend.request("vault_info"))
            vaultExists = info.exists; error = nil
        } catch { vaultError = error.localizedDescription }
        sessionChanging = false
        if lockAfterTransition { await lockVault() }
    }

    func unlockVault(password: String, create: Bool) async -> Bool {
        guard isSecret, !sessionChanging, !vaultUnlocked else { return false }
        sessionChanging = true; vaultError = nil; lockAfterTransition = false
        var succeeded = false
        do {
            _ = try await backend.request("vault_unlock", ["password": password, "create": create])
            vaultExists = true
            if !lockAfterTransition {
                vaultUnlocked = true; lastInteraction = Date(); succeeded = true
                await refresh(); await search()
            }
        } catch { if !lockAfterTransition { vaultError = error.localizedDescription } }
        sessionChanging = false
        if lockAfterTransition { await lockVault(); succeeded = false }
        return succeeded
    }

    func lockVault() async {
        guard isSecret else { return }
        vaultUnlocked = false; clearSession()
        if sessionChanging { lockAfterTransition = true; return }
        sessionChanging = true
        do { try await backend.restart(secret: true); error = nil }
        catch { vaultError = error.localizedDescription }
        sessionChanging = false; lockAfterTransition = false
    }

    func leaveSecret() async {
        guard !sessionChanging else { return }
        sessionChanging = true; vaultUnlocked = false; clearSession()
        do {
            try await backend.restart(secret: false)
            isSecret = false; error = nil
            await refresh(); await search()
        } catch { vaultError = error.localizedDescription }
        sessionChanging = false; lockAfterTransition = false
    }

    func changeVaultPassword(_ password: String) async -> Bool {
        guard isSecret, vaultUnlocked, !sessionChanging else { return false }
        let session = sessionID
        do {
            _ = try await backend.request("vault_change_password", ["password": password])
            guard session == sessionID else { return false }
            await lockVault(); return true
        } catch { if session == sessionID { vaultError = error.localizedDescription }; return false }
    }

    func thumbnailData(_ key: String) async -> Data? {
        guard canRead else { return nil }
        let session = sessionID
        do {
            let response = try decoder.decode(ThumbnailResponse.self, from: await backend.request("thumbnail", ["key": key]))
            guard session == sessionID, canRead else { return nil }
            return Data(base64Encoded: response.data)
        } catch { return nil }
    }

    func restartEngine() async {
        if isSecret { await lockVault(); return }
        guard !sessionChanging, !modelChanging else { return }
        sessionChanging = true
        defer { sessionChanging = false }
        do { try await backend.restart(); error = nil; await refresh(); await search() }
        catch { self.error = error.localizedDescription }
    }

    func addFolder() {
        guard canRead, !sessionChanging else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true; panel.canChooseFiles = false
        panel.allowsMultipleSelection = true
        panel.prompt = "フォルダを登録"
        panel.message = isSecret ? "シークレット専用の索引へ登録します。通常側への登録は自動解除されません。登録先はご自身で選択してください。" : "通常モードの索引へ登録します。このフォルダの配下をローカルでインデックス化します。"
        guard panel.runModal() == .OK else { return }
        Task { for url in panel.urls { await action("add_root", ["path": url.path]) } }
    }

    func chooseImageQuery() {
        guard canRead, !sessionChanging else { return }
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.png, .jpeg, .webP, .tiff]
        panel.prompt = "類似画像を探す"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        imageQuery = url.path; similarFile = nil; mode = "semantic"; page = .library
        Task { await search() }
    }

    func findSimilar(_ item: FileItem) {
        guard canRead, !sessionChanging else { return }
        similarFile = item; imageQuery = nil; query = ""; mode = "semantic"; page = .library
        Task { await search() }
    }

    func reveal(_ item: FileItem) {
        guard canRead else { return }
        guard item.available && FileManager.default.fileExists(atPath: item.path) else { error = "元ファイルにアクセスできません。ディスクの接続を確認してください。"; return }
        NSWorkspace.shared.activateFileViewerSelecting([item.url])
    }

    func open(_ item: FileItem) {
        guard canRead else { return }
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
        guard canRead, !sessionChanging else { return }
        rootFilter = root; collectionFilter = collection; page = .library
        imageQuery = nil; similarFile = nil
        Task { await search() }
    }

    func prepareOperation(_ kind: String) {
        guard canRead, !sessionChanging, !selection.isEmpty else { return }
        let session = sessionID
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
                guard session == sessionID else { return }
                operationPreview = try decoder.decode(OperationPreview.self, from: bytes)
            } catch { if session == sessionID { self.error = error.localizedDescription } }
        }
    }

    func executeOperation(_ preview: OperationPreview) async {
        let session = sessionID
        operating = true
        operationPreview = nil
        page = .activity
        defer { operating = false }
        await action("execute_operation", ["id": preview.id])
        if session == sessionID { await search() }
    }
}
