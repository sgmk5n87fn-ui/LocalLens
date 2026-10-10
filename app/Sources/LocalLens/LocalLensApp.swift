import SwiftUI
import AppKit
import UniformTypeIdentifiers

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
        for window in NSApp.windows { window.isRestorable = false; window.disableSnapshotRestoration() }
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

@main
struct LocalLensApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var store = AppStore()
    var body: some Scene {
        WindowGroup {
            ContentView().id(store.sessionID).environmentObject(store)
                .frame(minWidth: 1000, minHeight: 680)
                .onAppear {
                    for window in NSApp.windows { window.isRestorable = false; window.disableSnapshotRestoration() }
                }
                .onDisappear { store.backend.shutdown() }
        }
        .defaultSize(width: 1380, height: 880)
        .commands {
            CommandGroup(after: .newItem) {
                Button("フォルダを登録…") { store.addFolder() }.keyboardShortcut("o", modifiers: [.command, .shift])
                Button("画像から検索…") { store.chooseImageQuery() }
            }
            CommandGroup(after: .textEditing) {
                Button("検索結果をすべて選択") { store.selection = Set(store.items.map(\.id)) }.keyboardShortcut("a")
                Button("Finderで表示") { if let item = store.focused { store.reveal(item) } }.keyboardShortcut("r")
            }
        }
    }
}

struct ContentView: View {
    @EnvironmentObject var store: AppStore
    @State private var collectionName = ""
    @State private var showCollection = false
    var body: some View {
        NavigationSplitView {
            SidebarView()
                .navigationSplitViewColumnWidth(min: 210, ideal: 230, max: 280)
        } detail: {
            VStack(spacing: 0) {
                if let error = store.error {
                    HStack {
                        Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                        Text(error).font(.callout).textSelection(.enabled)
                        Spacer()
                        Button { store.error = nil } label: { Image(systemName: "xmark") }.buttonStyle(.plain)
                    }.padding(12).background(.orange.opacity(0.12))
                }
                if store.isSecret && !store.vaultUnlocked {
                    VaultGateView()
                } else {
                    switch store.page {
                    case .library: LibraryView(showCollection: $showCollection)
                    case .folders: FoldersView()
                    case .activity: ActivityView()
                    case .settings: SettingsView()
                    }
                }
            }
        }
        .tint(Color(red: 0.25, green: 0.43, blue: 0.81))
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                HStack(spacing: 12) {
                    if store.isSecret {
                        Text("シークレット").font(.caption.bold()).foregroundStyle(.purple)
                        Button("通常に戻る") { Task { await store.leaveSecret() } }
                            .disabled(store.sessionChanging)
                            .accessibilityLabel("通常モードに戻る")
                        Button { Task { await store.lockVault() } } label: {
                            Label(store.vaultUnlocked ? "ロック" : "ロック中", systemImage: store.vaultUnlocked ? "lock.open" : "lock.fill")
                        }.disabled(!store.vaultUnlocked).keyboardShortcut("l", modifiers: [.command, .shift])
                            .accessibilityLabel(store.vaultUnlocked ? "シークレットをロック" : "シークレットはロック中")
                    } else {
                        Button { Task { await store.enterSecret() } } label: { Label("シークレット", systemImage: "lock") }
                            .disabled(store.sessionChanging || store.modelChanging || store.operating || store.preparingOperation)
                    }
                }
            }
        }
        .sheet(isPresented: $showCollection) {
            VStack(alignment: .leading, spacing: 18) {
                Label("仮想コレクションに保存", systemImage: "square.stack").font(.title2.bold())
                Text("選択中の\(store.selection.count)件をまとめます。元のフォルダ構造はそのままです。")
                    .foregroundStyle(.secondary)
                TextField("コレクション名", text: $collectionName).textFieldStyle(.roundedBorder)
                HStack {
                    Spacer()
                    Button("キャンセル") { showCollection = false }.keyboardShortcut(.cancelAction)
                    Button("保存") {
                        let ids = Array(store.selection)
                        let name = collectionName
                        Task { await store.action("save_collection", ["name": name, "file_ids": ids]) }
                        collectionName = ""; showCollection = false
                    }.buttonStyle(.borderedProminent).disabled(collectionName.trimmingCharacters(in: .whitespaces).isEmpty)
                        .keyboardShortcut(.defaultAction)
                }
            }.padding(28).frame(width: 440)
        }
        .sheet(item: $store.operationPreview) { preview in
            OperationPreviewView(preview: preview).environmentObject(store)
        }
        .sheet(isPresented: $store.showPasswordChange) { VaultPasswordChangeView() }
    }
}

struct SidebarView: View {
    @EnvironmentObject var store: AppStore
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 11) {
                Image(systemName: "square.stack.3d.up.fill")
                    .font(.title2).foregroundStyle(.tint)
                VStack(alignment: .leading, spacing: 3) {
                    Text("LocalLens").font(.title3.bold())
                    Text("あなたのファイルを、横断検索").font(.system(size: 10)).foregroundStyle(.secondary)
                }
            }.padding(.horizontal, 18).padding(.top, 22).padding(.bottom, 24)
            ScrollView {
                VStack(alignment: .leading, spacing: 5) {
                    nav("すべてのファイル", "square.grid.2x2", .library) { store.browse() }
                    nav("登録フォルダ", "folder", .folders)
                    nav("インデックス処理", "waveform.path", .activity)
                    Text("登録フォルダ").font(.caption).foregroundStyle(.secondary).padding(.top, 24).padding(.horizontal, 12)
                    ForEach(store.status?.roots ?? []) { root in
                        Button { store.browse(root: root.id) } label: {
                            HStack(spacing: 9) {
                                Image(systemName: root.path.hasPrefix("/Volumes/") ? "externaldrive" : "folder")
                                Text(root.name).lineLimit(1)
                                Spacer(minLength: 0)
                                Circle().fill(root.online ? Color.green : Color.orange).frame(width: 6, height: 6)
                            }.padding(.vertical, 8).padding(.horizontal, 12)
                                .background(store.page == .library && store.rootFilter == root.id ? Color.accentColor.opacity(0.12) : .clear, in: RoundedRectangle(cornerRadius: 7))
                        }.buttonStyle(.plain).help(root.path + " · " + root.statusLabel)
                    }
                    Button { store.addFolder() } label: { Label("フォルダを追加", systemImage: "plus").font(.callout).foregroundStyle(.secondary).padding(12) }
                        .buttonStyle(.plain)
                    Text("コレクション").font(.caption).foregroundStyle(.secondary).padding(.top, 18).padding(.horizontal, 12)
                    ForEach(store.status?.collections ?? []) { collection in
                        Button { store.browse(collection: collection.id) } label: {
                            HStack {
                                Image(systemName: "square.stack")
                                Text(collection.name).lineLimit(1)
                                Spacer(); Text("\(collection.fileCount)").font(.caption).foregroundStyle(.secondary)
                            }.padding(10)
                                .background(store.collectionFilter == collection.id ? Color.accentColor.opacity(0.12) : .clear, in: RoundedRectangle(cornerRadius: 7))
                        }.buttonStyle(.plain)
                        .contextMenu {
                            Button("コレクションを削除", role: .destructive) {
                                Task { await store.action("delete_collection", ["id": collection.id]); store.browse() }
                            }
                        }
                    }
                    if store.status?.collections.isEmpty != false {
                        Text("検索結果を選択して保存できます").font(.caption).foregroundStyle(.tertiary).padding(12)
                    }
                }.padding(.horizontal, 10)
            }
            .disabled(!store.canRead || store.sessionChanging)
            Divider().padding(.horizontal, 14)
            VStack(alignment: .leading, spacing: 9) {
                HStack { Circle().fill(.green).frame(width: 6, height: 6); Text("ローカル処理").font(.caption); Spacer(); Text("\(store.readyCount)件").font(.caption.monospacedDigit()).foregroundStyle(.secondary) }
                if let job = store.activeJobs.first {
                    Text("\(job.label) · \(job.completed) / \(job.discovered)").font(.caption).foregroundStyle(.secondary)
                    ProgressView(value: Double(job.completed), total: Double(max(1, job.discovered))).controlSize(.small)
                }
                nav("設定", "gearshape", .settings)
            }.padding(14)
        }.background(Color(nsColor: .windowBackgroundColor))
    }
    func nav(_ text: String, _ icon: String, _ page: SidebarPage, action: (() -> Void)? = nil) -> some View {
        Button {
            if let action { action() } else { store.page = page }
        } label: {
            HStack(spacing: 10) { Image(systemName: icon).frame(width: 18); Text(text); Spacer() }
                .padding(.horizontal, 12).padding(.vertical, 10)
                .foregroundStyle(store.page == page ? Color.accentColor : Color.primary)
                .background(store.page == page && (page != .library || (store.rootFilter.isEmpty && store.collectionFilter == nil)) ? Color.accentColor.opacity(0.12) : .clear,
                            in: RoundedRectangle(cornerRadius: 7))
        }.buttonStyle(.plain)
    }
}

struct LibraryView: View {
    @EnvironmentObject var store: AppStore
    @Binding var showCollection: Bool
    @State private var showFilters = false
    @FocusState private var searchFocused: Bool
    var title: String {
        if let id = store.collectionFilter { return store.status?.collections.first { $0.id == id }?.name ?? "コレクション" }
        if !store.rootFilter.isEmpty { return store.status?.roots.first { $0.id == store.rootFilter }?.name ?? "ライブラリ" }
        return "すべてのファイル"
    }
    var body: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 18) {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(title).font(.system(size: 25, weight: .semibold))
                        Text("フォルダを越えて、意味から見つける").font(.callout).foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button { store.chooseImageQuery() } label: { Label("画像から検索", systemImage: "photo.badge.magnifyingglass") }
                    Button { store.inspectorVisible.toggle() } label: { Image(systemName: "sidebar.right") }.help("プレビューの表示を切り替え")
                }
                HStack(spacing: 12) {
                    Image(systemName: "magnifyingglass").font(.title3).foregroundStyle(.secondary)
                    TextField("例：海辺の風景、猫のイラスト、企画のメモ", text: $store.query)
                        .textFieldStyle(.plain).font(.system(size: 16)).focused($searchFocused)
                        .onSubmit { store.imageQuery = nil; store.similarFile = nil; Task { await store.search() } }
                    if store.searching { ProgressView().controlSize(.small) }
                    if !store.query.isEmpty {
                        Button { store.query = ""; Task { await store.search() } } label: { Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary) }.buttonStyle(.plain)
                    }
                    Button("検索") { store.imageQuery = nil; store.similarFile = nil; Task { await store.search() } }
                        .buttonStyle(.borderedProminent).disabled(store.searching)
                }.padding(14).background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
                    .overlay(RoundedRectangle(cornerRadius: 12).stroke(.quaternary))
                HStack(spacing: 14) {
                    Picker("検索方法", selection: $store.mode) {
                        Text("意味 ＋ 名前").tag("hybrid")
                        Text("意味検索").tag("semantic")
                        Text("名前・パス").tag("filename")
                    }.pickerStyle(.segmented).frame(width: 310)
                    Picker("形式", selection: $store.kind) {
                        Text("すべての形式").tag("")
                        Text("画像").tag("image")
                        Text("テキスト").tag("text")
                        Text("PDF").tag("pdf")
                        Text("動画").tag("video")
                        Text("音声").tag("audio")
                    }.labelsHidden().frame(width: 140)
                    Button { showFilters.toggle() } label: { Label("絞り込み", systemImage: "line.3.horizontal.decrease") }
                        .popover(isPresented: $showFilters) { FilterView().environmentObject(store) }
                    Spacer()
                }
                if let source = store.imageQuery ?? store.similarFile?.name {
                    HStack {
                        Label("類似検索：\(URL(fileURLWithPath: source).lastPathComponent)", systemImage: "sparkle.magnifyingglass").font(.callout)
                        Button { store.imageQuery = nil; store.similarFile = nil; Task { await store.search() } } label: { Image(systemName: "xmark.circle.fill") }.buttonStyle(.plain)
                    }.foregroundStyle(.tint)
                }
            }.padding(24)
            Divider()
            HStack(spacing: 0) {
                VStack(spacing: 0) {
                    HStack {
                        Text("\(store.items.count)件\(store.items.count == 150 ? "（上位150件）" : "")").font(.callout).foregroundStyle(.secondary)
                        if store.hasSemantic { Text("· 類似度順").font(.caption).foregroundStyle(.secondary) }
                        Spacer()
                        if !store.selection.isEmpty {
                            Text("\(store.selection.count)件選択").font(.callout)
                            if store.preparingOperation { ProgressView().controlSize(.small) }
                            Menu("整理") {
                                Button("移動…") { store.prepareOperation("move") }
                                Button("コピー…") { store.prepareOperation("copy") }
                            }.menuStyle(.borderlessButton).fixedSize().disabled(store.preparingOperation || store.operating)
                            Button { showCollection = true } label: { Label("保存", systemImage: "folder.badge.plus") }
                        }
                    }.padding(.horizontal, 24).padding(.vertical, 12)
                    if store.items.isEmpty {
                        Spacer()
                        Image(systemName: store.status?.roots.isEmpty == false ? "magnifyingglass" : "folder.badge.plus").font(.system(size: 44)).foregroundStyle(.tertiary)
                        Text(store.status?.roots.isEmpty == false ? "該当するファイルがありません" : "最初のフォルダを登録しましょう").font(.title3).padding(.top, 12)
                        Text("登録したフォルダだけを、このMacで処理します。").foregroundStyle(.secondary).padding(.top, 3)
                        Button("フォルダを登録…") { store.addFolder() }.buttonStyle(.borderedProminent).padding(.top, 14)
                        Spacer()
                    } else {
                        ScrollView {
                            LazyVGrid(columns: [GridItem(.adaptive(minimum: 180, maximum: 250), spacing: 16)], spacing: 16) {
                                ForEach(store.items) { item in FileCard(item: item) }
                            }.padding(.horizontal, 24).padding(.bottom, 24)
                        }
                    }
                }
                if store.inspectorVisible {
                    Divider()
                    InspectorView().frame(width: 310)
                }
            }
            Divider()
            HStack {
                Image(systemName: "lock.shield").font(.caption)
                Text("ファイル内容はこのMacの外へ送信されません").font(.caption)
                Spacer()
                Text("\(store.status?.segmentCount ?? 0)部分 · \(store.searchSeconds, specifier: "%.2f")秒").font(.caption.monospacedDigit())
            }.foregroundStyle(.secondary).padding(.horizontal, 24).padding(.vertical, 9)
        }
        .background(Color(nsColor: .controlBackgroundColor).opacity(0.35))
        .onChange(of: store.kind) { _, _ in Task { await store.search() } }
        .onChange(of: store.mode) { _, _ in Task { await store.search() } }
        .onAppear { searchFocused = true }
    }
}

struct FilterView: View {
    @EnvironmentObject var store: AppStore
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("検索を絞り込む").font(.headline)
            Picker("登録フォルダ", selection: $store.rootFilter) {
                Text("すべて").tag("")
                ForEach(store.status?.roots ?? []) { root in Text(root.name).tag(root.id) }
            }
            TextField("パスに含む文字", text: $store.pathFilter)
            TextField("拡張子（例：png）", text: $store.extensionFilter)
            Toggle("更新日で絞り込む", isOn: $store.dateFilterEnabled)
            if store.dateFilterEnabled {
                DatePicker("開始", selection: $store.dateAfter, displayedComponents: .date)
                DatePicker("終了", selection: $store.dateBefore, displayedComponents: .date)
            }
            HStack {
                Button("リセット") {
                    store.rootFilter = ""; store.pathFilter = ""; store.extensionFilter = ""; store.dateFilterEnabled = false
                    Task { await store.search() }
                }
                Spacer()
                Button("適用") { Task { await store.search() } }.buttonStyle(.borderedProminent)
            }
        }.textFieldStyle(.roundedBorder).padding(22).frame(width: 320)
    }
}

struct FileCard: View {
    @EnvironmentObject var store: AppStore
    let item: FileItem
    var selected: Bool { store.selection.contains(item.id) }
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ZStack(alignment: .bottomLeading) {
                ThumbnailView(path: item.thumbnail, icon: item.icon)
                    .frame(height: 138).frame(maxWidth: .infinity).clipped()
                if !item.available {
                    Label("オフライン", systemImage: "externaldrive.badge.xmark").font(.system(size: 10, weight: .medium))
                        .padding(5).background(.regularMaterial, in: Capsule()).padding(8)
                } else if let start = item.startSeconds {
                    Text("\(formatTime(start)) – \(formatTime(item.endSeconds ?? start))").font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .padding(5).background(.regularMaterial, in: Capsule()).padding(8)
                }
                if selected {
                    VStack { HStack { Spacer(); Image(systemName: "checkmark.circle.fill").foregroundStyle(.white, Color.accentColor).font(.title3) }; Spacer() }.padding(8)
                }
            }.background(Color(nsColor: .underPageBackgroundColor))
            VStack(alignment: .leading, spacing: 6) {
                Text(item.name).font(.system(size: 12, weight: .medium)).lineLimit(2).frame(height: 32, alignment: .topLeading)
                HStack {
                    Text(item.rootName).font(.system(size: 10)).lineLimit(1)
                    Spacer(minLength: 2)
                    if store.hasSemantic { Text("\(item.score, specifier: "%.3f")").font(.system(size: 10, design: .monospaced)) }
                    else { Text(item.kindLabel).font(.system(size: 10)) }
                }.foregroundStyle(.secondary)
            }.padding(11)
        }
        .background(Color(nsColor: .textBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(selected ? Color.accentColor : Color.primary.opacity(0.08), lineWidth: selected ? 2 : 1))
        .contentShape(Rectangle())
        .onTapGesture(count: 2) { store.open(item) }
        .onTapGesture { store.select(item) }
        .contextMenu {
            Button("Finderで表示") { store.reveal(item) }.disabled(!item.available)
            Button("開く") { store.open(item) }.disabled(!item.available)
            Button("類似ファイルを探す") { store.findSimilar(item) }.disabled(!["ready","detached"].contains(item.status))
            Button("パスをコピー") { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(item.path, forType: .string) }
        }
        .help(item.path)
    }
}

struct ThumbnailView: View {
    @EnvironmentObject var store: AppStore
    let path: String?
    let icon: String
    @State private var image: NSImage?
    var body: some View {
        Group {
            if let image { Image(nsImage: image).resizable().scaledToFit() }
            else { Image(systemName: icon).font(.system(size: 36)).foregroundStyle(.tertiary).frame(maxWidth: .infinity, maxHeight: .infinity) }
        }.task(id: "\(store.sessionID):\(path ?? "")") {
            image = nil
            guard let path else { image = nil; return }
            let session = store.sessionID
            let data: Data?
            if path.hasPrefix("vault:") { data = await store.thumbnailData(path) }
            else { data = await Task.detached(priority: .utility) { try? Data(contentsOf: URL(fileURLWithPath: path)) }.value }
            if !Task.isCancelled, session == store.sessionID, store.canRead, let data { image = NSImage(data: data) }
        }
    }
}

func formatTime(_ seconds: Double) -> String {
    let value = max(0, Int(seconds))
    return String(format: "%d:%02d", value / 60, value % 60)
}
