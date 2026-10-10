import SwiftUI
import AppKit
import Quartz
import AVKit
import PDFKit

struct InspectorView: View {
    @EnvironmentObject var store: AppStore
    var body: some View {
        if let item = store.focused {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    HStack { Text("プレビュー").font(.headline); Spacer(); Text(item.kindLabel).font(.caption).foregroundStyle(.secondary) }
                    if ["video","audio"].contains(item.kind) && item.available {
                        MoviePreview(item: item).frame(height: 200).id(item.id + "\(item.startSeconds ?? 0)")
                    } else if item.kind == "image" {
                        ThumbnailView(path: item.thumbnail, icon: item.icon).frame(height: 210).frame(maxWidth: .infinity)
                    } else if item.kind == "pdf" && item.available {
                        PDFPreview(url: item.url, page: item.page).frame(height: 260).id(item.path)
                    } else if item.kind == "text" && item.available {
                        TextFilePreview(url: item.url).frame(maxHeight: 230)
                    } else if item.available && !store.isSecret {
                        QuickLookPreview(url: item.url).frame(height: 230).id(item.path)
                    } else {
                        ThumbnailView(path: item.thumbnail, icon: item.icon).frame(height: 160).frame(maxWidth: .infinity)
                    }
                    Text(item.name).font(.headline).textSelection(.enabled)
                    if !item.available {
                        Label("ディスクを接続すると元ファイルを開けます。", systemImage: "externaldrive.badge.xmark")
                            .font(.callout).foregroundStyle(.orange)
                    }
                    HStack {
                        Button { store.open(item) } label: { Label("開く", systemImage: "arrow.up.forward.app") }
                        Button { store.reveal(item) } label: { Label("Finder", systemImage: "folder") }
                    }.disabled(!item.available)
                    Button { store.findSimilar(item) } label: { Label("類似ファイルを探す", systemImage: "sparkle.magnifyingglass") }
                        .disabled(!["ready","detached"].contains(item.status))
                    if item.status == "detached" {
                        Text("登録外へ移動しました。保存済みEmbeddingで検索できます。自動更新するには移動先を登録してください。").font(.caption).foregroundStyle(.orange)
                    }
                    Divider()
                    detail("フォルダ", item.rootName)
                    detail("サイズ", ByteCountFormatter.string(fromByteCount: item.size, countStyle: .file))
                    if let modified = item.modified { detail("更新日", Date(timeIntervalSince1970: modified).formatted(date: .abbreviated, time: .shortened)) }
                    if store.hasSemantic { detail("類似度", String(format: "%.4f", item.score)) }
                    if let page = item.page { detail("該当ページ", "\(page)") }
                    if let start = item.startSeconds { detail("該当区間", "\(formatTime(start)) – \(formatTime(item.endSeconds ?? start))") }
                    if let duration = item.duration { detail("長さ", formatTime(duration)) }
                    Text("パス").font(.caption).foregroundStyle(.secondary)
                    Text(item.path).font(.system(size: 11)).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    if !item.snippet.isEmpty {
                        Divider()
                        Text("一致した部分").font(.caption).foregroundStyle(.secondary)
                        Text(item.snippet).font(.callout).textSelection(.enabled)
                    }
                    if let error = item.error { Text(error).font(.caption).foregroundStyle(.orange) }
                    if item.kind == "video" { Text("12秒区間のフレームを比較しています。短い動作を見逃す場合があります。").font(.caption).foregroundStyle(.secondary) }
                }.padding(20)
            }.background(Color(nsColor: .textBackgroundColor).opacity(0.6))
        } else {
            VStack(spacing: 12) {
                Image(systemName: "doc.viewfinder").font(.system(size: 36)).foregroundStyle(.tertiary)
                Text("ファイルを選択").font(.headline)
                Text("プレビューと詳細を表示します\n⌘クリックで複数選択").font(.callout).foregroundStyle(.secondary).multilineTextAlignment(.center)
            }.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
    func detail(_ label: String, _ value: String) -> some View {
        HStack(alignment: .top) { Text(label).foregroundStyle(.secondary); Spacer(); Text(value).multilineTextAlignment(.trailing).textSelection(.enabled) }.font(.caption)
    }
}

struct QuickLookPreview: NSViewRepresentable {
    let url: URL
    func makeNSView(context: Context) -> QLPreviewView { QLPreviewView(frame: .zero, style: .normal)! }
    func updateNSView(_ view: QLPreviewView, context: Context) {
        view.previewItem = url as NSURL
        view.autostarts = false
    }
}

struct PDFPreview: NSViewRepresentable {
    let url: URL
    let page: Int?
    func makeNSView(context: Context) -> PDFView {
        let view = PDFView()
        view.autoScales = true
        view.displayMode = .singlePage
        view.backgroundColor = .clear
        view.document = PDFDocument(url: url)
        return view
    }
    func updateNSView(_ view: PDFView, context: Context) {
        if view.document?.documentURL != url { view.document = PDFDocument(url: url) }
        if let page, let target = view.document?.page(at: page - 1) { view.go(to: target) }
    }
}

struct TextFilePreview: View {
    let url: URL
    @State private var text = "読込中…"
    var body: some View {
        ScrollView { Text(text).font(.system(size: 12, design: .monospaced)).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading).padding(10) }
            .background(Color(nsColor: .underPageBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
            .task(id: url) {
                let result = await Task.detached(priority: .utility) {
                    guard let handle = try? FileHandle(forReadingFrom: url) else { return "ファイルを読み込めません" }
                    defer { try? handle.close() }
                    guard let bytes = try? handle.read(upToCount: 16 * 1024) else { return "ファイルを読み込めません" }
                    return String(data: bytes, encoding: .utf8) ?? String(data: bytes, encoding: .utf16) ?? String(data: bytes, encoding: .shiftJIS) ?? "テキストを表示できません"
                }.value
                if !Task.isCancelled { text = result }
            }
    }
}

struct MoviePreview: View {
    let item: FileItem
    @State private var player: AVPlayer?
    @State private var playing = false
    var body: some View {
        VStack(spacing: 8) {
            NativePlayerView(player: player)
            HStack {
                Button {
                    if playing { player?.pause() } else { player?.play() }
                    playing.toggle()
                } label: { Label(playing ? "一時停止" : "再生", systemImage: playing ? "pause.fill" : "play.fill") }
                Button("区間の先頭") {
                    player?.pause(); playing = false
                    seek()
                }
                Spacer()
                Text("\(formatTime(item.startSeconds ?? 0))から").font(.caption).foregroundStyle(.secondary)
            }
        }.onAppear {
            player = AVPlayer(url: item.url)
            seek()
        }.onDisappear { player?.pause(); player = nil }
    }
    private func seek() {
        player?.seek(to: CMTime(seconds: item.startSeconds ?? 0, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero)
    }
}

struct NativePlayerView: NSViewRepresentable {
    let player: AVPlayer?
    func makeNSView(context: Context) -> AVPlayerView {
        let view = AVPlayerView()
        view.controlsStyle = .inline
        view.videoGravity = .resizeAspect
        view.player = player
        return view
    }
    func updateNSView(_ view: AVPlayerView, context: Context) {
        if view.player !== player { view.player = player }
    }
    static func dismantleNSView(_ view: AVPlayerView, coordinator: ()) {
        view.player?.pause()
        view.player = nil
    }
}

struct FoldersView: View {
    @EnvironmentObject var store: AppStore
    @State private var removing: RootFolder?
    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            HStack {
                VStack(alignment: .leading, spacing: 8) {
                    Text("登録フォルダ").font(.largeTitle.bold())
                    Text("選択したフォルダの配下だけを処理します。").foregroundStyle(.secondary)
                }
                Spacer()
                Button { store.addFolder() } label: { Label("フォルダを登録", systemImage: "plus") }.buttonStyle(.borderedProminent)
            }
            ScrollView {
                VStack(spacing: 14) {
                    ForEach(store.status?.roots ?? []) { root in
                        HStack(alignment: .top, spacing: 16) {
                            Image(systemName: root.path.hasPrefix("/Volumes/") ? "externaldrive.fill" : "folder.fill").font(.system(size: 28)).foregroundStyle(.tint)
                            VStack(alignment: .leading, spacing: 7) {
                                HStack { Text(root.name).font(.headline); Label(root.statusLabel, systemImage: root.online ? "checkmark.circle.fill" : "circle.dashed").font(.caption).foregroundStyle(root.online ? .green : .orange) }
                                Text(root.path).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                                Text("\(root.indexedCount ?? 0)件インデックス済み / \(root.fileCount)件検出").font(.caption)
                                if let scan = root.lastScan { Text("最終確認：\(Date(timeIntervalSince1970: scan).formatted())").font(.caption).foregroundStyle(.secondary) }
                                if let error = root.error { Text(error).font(.caption).foregroundStyle(.orange) }
                            }
                            Spacer()
                            Button("検索") { store.browse(root: root.id) }
                            Button("再スキャン") { Task { await store.action("rescan", ["id": root.id]) } }.disabled(!root.online)
                            Button { removing = root } label: { Image(systemName: "minus.circle") }.help("登録を解除")
                        }.padding(20).background(.background, in: RoundedRectangle(cornerRadius: 12))
                    }
                }
            }
            Label("ディスクが外れていても、保存済みの検索情報とサムネイルを利用できます。", systemImage: "externaldrive")
                .font(.callout).foregroundStyle(.secondary)
        }.padding(30)
        .alert("フォルダの登録を解除", isPresented: Binding(get: { removing != nil }, set: { if !$0 { removing = nil } })) {
            Button("キャンセル", role: .cancel) { removing = nil }
            Button("登録解除", role: .destructive) {
                if let root = removing { Task { await store.action("remove_root", ["id": root.id]); await store.search() } }
                removing = nil
            }
        } message: { Text("このフォルダの検索インデックスを解除します。元ファイルは保持されます。") }
    }
}

struct ActivityView: View {
    @EnvironmentObject var store: AppStore
    @State private var undoTarget: FileOperation?
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                HStack {
                    Text("インデックス処理").font(.largeTitle.bold())
                    Spacer()
                    Button("すべて再スキャン") { Task { for root in store.status?.roots ?? [] { await store.action("rescan", ["id": root.id]) } } }
                }
                HStack(spacing: 16) {
                    metric("インデックス済み", "\(store.readyCount)", "doc.on.doc")
                    metric("検索可能な部分", "\(store.status?.segmentCount ?? 0)", "square.stack.3d.up")
                    metric("エラー", "\(store.status?.counts["error"] ?? 0)", "exclamationmark.triangle")
                }
                if store.operating { HStack { ProgressView().controlSize(.small); Text("ファイル操作中…元ファイルと操作履歴を保護しています。") }.font(.callout) }
                if let operations = store.status?.operations, !operations.isEmpty {
                    Text("ファイル操作履歴").font(.headline)
                    ForEach(operations) { operation in
                        VStack(alignment: .leading, spacing: 7) {
                            HStack {
                                Label(operation.kind == "move" ? "移動" : "コピー", systemImage: operation.kind == "move" ? "folder" : "doc.on.doc")
                                Text(operation.label).foregroundStyle(.secondary)
                                Text(Date(timeIntervalSince1970: operation.created).formatted()).font(.caption).foregroundStyle(.secondary)
                                Spacer()
                                if operation.kind == "move" && ["completed","undo_failed","undo_interrupted"].contains(operation.state) {
                                    Button("元に戻す") { undoTarget = operation }.disabled(store.operating)
                                } else if ["failed","interrupted"].contains(operation.state) {
                                    Button("再試行") { Task { store.operating = true; await store.action("execute_operation", ["id": operation.id]); store.operating = false } }.disabled(store.operating)
                                }
                            }
                            if let error = operation.error { Text(error).font(.caption).foregroundStyle(.orange).textSelection(.enabled) }
                        }.padding(15).background(.background, in: RoundedRectangle(cornerRadius: 10))
                    }
                }
                ForEach(store.status?.jobs ?? []) { job in
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text(store.status?.roots.first { $0.id == job.rootId }?.name ?? "フォルダ").font(.headline)
                            Text(job.label).font(.caption).foregroundStyle(.secondary)
                            Spacer()
                            if job.active {
                                Button(job.state == "paused" ? "再開" : "一時停止") { Task { await store.action("control", ["id": job.id, "action": job.state == "paused" ? "resume" : "pause"]) } }
                                Button("キャンセル") { Task { await store.action("control", ["id": job.id, "action": "cancel"]) } }
                            } else if let id = job.rootId, ["failed", "partial", "cancelled", "offline"].contains(job.state) {
                                Button("再試行") { Task { await store.action("rescan", ["id": id]) } }
                            }
                        }
                        ProgressView(value: Double(job.completed), total: Double(max(job.discovered, 1)))
                        HStack { Text("\(job.phase) · \(job.completed) / \(job.discovered)件"); Spacer(); Text("再利用 \(job.reused) · エラー \(job.errors)") }.font(.caption).foregroundStyle(.secondary)
                        if let path = job.current { Text(path).font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle) }
                        if let error = job.error { Text(error).font(.caption).foregroundStyle(.orange).textSelection(.enabled) }
                    }.padding(20).background(.background, in: RoundedRectangle(cornerRadius: 12))
                }
                if let issues = store.status?.errors, !issues.isEmpty {
                    Text("処理できなかったファイル（最大100件）").font(.headline)
                    ForEach(issues) { issue in
                        VStack(alignment: .leading, spacing: 5) {
                            Text(issue.path).font(.caption).textSelection(.enabled)
                            Text(issue.error ?? "不明なエラー").font(.caption).foregroundStyle(.secondary)
                        }.padding(10)
                    }
                }
            }.padding(30)
        }
        .alert("移動を元に戻しますか？", isPresented: Binding(get: { undoTarget != nil }, set: { if !$0 { undoTarget = nil } })) {
            Button("キャンセル", role: .cancel) { undoTarget = nil }
            Button("元に戻す") {
                if let target = undoTarget { Task { store.operating = true; await store.action("undo_operation", ["id": target.id]); store.operating = false; await store.search() } }
                undoTarget = nil
            }
        } message: { Text("移動先の内容と元の場所を確認し、衝突や変更があれば中止します。SSD間の操作には両方のディスクが必要です。") }
    }
    func metric(_ label: String, _ value: String, _ icon: String) -> some View {
        VStack(alignment: .leading, spacing: 12) { Label(label, systemImage: icon).font(.caption).foregroundStyle(.secondary); Text(value).font(.system(size: 30, weight: .semibold, design: .rounded)) }
            .frame(maxWidth: .infinity, alignment: .leading).padding(20).background(.background, in: RoundedRectangle(cornerRadius: 12))
    }
}

struct SettingsView: View {
    @EnvironmentObject var store: AppStore
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                Text("設定").font(.largeTitle.bold())
                GroupBox {
                    VStack(alignment: .leading, spacing: 14) {
                        Label("EmbeddingGemma 2", systemImage: "cpu").font(.title3.bold())
                        Picker("モデル精度", selection: Binding(get: { store.status?.modelVariant ?? "4bit" }, set: { variant in Task { await store.changeModel(variant) } })) {
                            Text("BF16（量子化なし）").tag("bf16")
                            Text("4bit（省メモリ）").tag("4bit")
                        }.pickerStyle(.segmented)
                            .disabled(store.status == nil || store.modelChanging || store.operating || !store.activeJobs.isEmpty)
                        Text("MLX · \((store.status?.modelVariant ?? "4bit").uppercased()) · 768次元 · テキスト / 画像 / 動画 / 音声").foregroundStyle(.secondary)
                        if store.modelChanging { ProgressView("モデルを切替中…") }
                        Text(store.status?.modelState ?? "接続待機中").font(.callout)
                        if let error = store.status?.modelError { Text(error).foregroundStyle(.orange).textSelection(.enabled) }
                        Button("モデルを読み込む") { Task { await store.action("load_model") } }.disabled(store.modelChanging)
                        Text("切替後は登録フォルダを自動再処理します。元ファイルと以前のEmbeddingは保持し、異なる精度のベクトルを混ぜません。未導入のモデルはSetup.commandで取得してください。").font(.caption).foregroundStyle(.secondary)
                        if !store.activeJobs.isEmpty { Text("処理の完了またはキャンセル後にモデルを切り替えられます。").font(.caption).foregroundStyle(.secondary) }
                        if store.isSecret { Text("モデル切替後はシークレットを再度解除してください。").font(.caption).foregroundStyle(.secondary) }
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(14)
                }
                GroupBox {
                    VStack(alignment: .leading, spacing: 12) {
                        Label("シークレット", systemImage: "lock.shield").font(.headline)
                        Text("秘密側の索引・本文・Embedding・サムネイルを暗号化します。元ファイルの保管場所と、どちらへ登録するかはご自身で管理してください。")
                        Text("画面ロック・スリープ時、またはアプリ内で5分間操作がないと自動ロックします。ロック中は秘密側のインデックス処理を停止します。")
                        if store.isSecret {
                            Button("パスワードを変更…") { store.vaultError = nil; store.showPasswordChange = true }
                        } else {
                            Button("シークレットを開く") { Task { await store.enterSecret() } }
                        }
                    }.font(.callout).frame(maxWidth: .infinity, alignment: .leading).padding(14)
                }
                GroupBox {
                    VStack(alignment: .leading, spacing: 12) {
                        Label("プライバシーと処理範囲", systemImage: "lock.shield").font(.headline)
                        Text("通常起動は完全ローカル。外部通信はセットアップ時の依存関係とモデル取得に限られます。")
                        Text("隠しファイル、シンボリックリンク、アプリパッケージを除外。画像128MB、テキスト16MB、PDF128MB/300ページ、動画2GB/10分、音声256MB/10分まで。")
                        Text("変更通知と90秒ごとの整合性確認で同期します。処理は1ファイルずつ実行し、一時停止は現在の推論の終了後に反映します。")
                        Text("動画は12秒区間ごとに4フレーム、音声は15秒区間を比較します。音声のデコードにはffmpegが必要です。OCRと短い動作の精密認識は未対応です。")
                    }.font(.callout).foregroundStyle(.secondary).frame(maxWidth: .infinity, alignment: .leading).padding(14)
                }
                GroupBox {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("保存先と復旧").font(.headline)
                        Text(store.status?.indexPath ?? store.backend.dataDirectory.path).font(.callout).textSelection(.enabled)
                        HStack {
                            Button("保存先を開く") { NSWorkspace.shared.open(URL(fileURLWithPath: store.status?.indexPath ?? store.backend.dataDirectory.path)) }
                            Button("処理エンジンを再起動") {
                                Task { await store.restartEngine() }
                            }
                        }
                        Text("元ファイルと索引は別管理です。移動はプレビューと衝突確認後に実行します。SSD間の移動では元ディスクに復旧コピーを保持します。コピーのUndoは未対応です。").font(.caption).foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(14)
                }
            }.padding(30).frame(maxWidth: 840, alignment: .leading)
        }.frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct OperationPreviewView: View {
    @EnvironmentObject var store: AppStore
    let preview: OperationPreview
    var verb: String { preview.kind == "move" ? "移動" : "コピー" }
    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            Text("\(preview.items.count)件を\(verb)").font(.title2.bold())
            Text("変更内容を確認してください。同名ファイルは上書きしません。").foregroundStyle(.secondary)
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    ForEach(preview.items) { item in
                        VStack(alignment: .leading, spacing: 5) {
                            Text(item.name).font(.headline)
                            Text(item.source).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                            Label(item.destination, systemImage: "arrow.down.right").font(.caption).textSelection(.enabled)
                        }
                        Divider()
                    }
                }
            }.frame(maxHeight: 290)
            if preview.kind == "move" && preview.items.contains(where: \.crossVolume) {
                Label("SSD間の移動では、元ディスクの .LocalLens-Recovery に復旧コピーを保持します。容量は自動解放しません。", systemImage: "externaldrive")
                    .font(.callout).foregroundStyle(.secondary)
            }
            Text("登録外へ移動したファイルは保存済み情報で検索でき、自動更新は移動先を登録すると有効になります。").font(.caption).foregroundStyle(.secondary)
            HStack {
                Text(ByteCountFormatter.string(fromByteCount: preview.items.reduce(0) { $0 + $1.size }, countStyle: .file)).font(.callout)
                Spacer()
                Button("キャンセル") { store.operationPreview = nil }.keyboardShortcut(.cancelAction)
                Button("\(verb)を実行") { Task { await store.executeOperation(preview) } }.buttonStyle(.borderedProminent)
            }
        }.padding(28).frame(width: 620)
    }
}
