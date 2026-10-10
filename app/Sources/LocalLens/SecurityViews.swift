import SwiftUI

struct VaultGateView: View {
    @EnvironmentObject var store: AppStore
    @State private var password = ""
    @State private var confirmation = ""
    @FocusState private var focused: Bool
    var body: some View {
        VStack(spacing: 18) {
            Image(systemName: "lock.shield.fill").font(.system(size: 46)).foregroundStyle(.purple)
            Text(store.vaultExists ? "シークレットはロックされています" : "シークレットを作成").font(.title2.bold())
            Text(store.vaultExists ? "パスワードで解除すると、秘密側の検索とインデックス処理を再開します。" : "通常とは別の索引へ保存します。登録するフォルダは、解除後に選択してください。")
                .foregroundStyle(.secondary).multilineTextAlignment(.center)
            SecureField("パスワード", text: $password).textFieldStyle(.roundedBorder).focused($focused).onSubmit { submit() }
            if !store.vaultExists {
                SecureField("パスワードを再入力", text: $confirmation).textFieldStyle(.roundedBorder).onSubmit { submit() }
                Text("4文字以上（数字だけの4桁も可）。パスワードを忘れると、この索引とコレクションは解除できません。")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let error = store.vaultError { Text(error).font(.callout).foregroundStyle(.orange) }
            if store.sessionChanging { ProgressView("処理中…") }
            Button(store.vaultExists ? "解除" : "作成して解除") { submit() }
                .buttonStyle(.borderedProminent).disabled(store.sessionChanging || password.isEmpty || (!store.vaultExists && (password.count < 4 || password != confirmation)))
            Text("サムネイルを含むアプリ内の保存情報を暗号化します。元ファイルは変更しません。")
                .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.center)
        }.frame(maxWidth: 390).padding(40).frame(maxWidth: .infinity, maxHeight: .infinity)
            .onAppear { focused = true }
            .onDisappear { password = ""; confirmation = "" }
    }
    private func submit() {
        guard !store.sessionChanging, !password.isEmpty, store.vaultExists || (password.count >= 4 && password == confirmation) else { return }
        let value = password; let create = !store.vaultExists
        password = ""; confirmation = ""
        Task { _ = await store.unlockVault(password: value, create: create) }
    }
}

struct VaultPasswordChangeView: View {
    @EnvironmentObject var store: AppStore
    @State private var password = ""
    @State private var confirmation = ""
    @State private var busy = false
    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            Label("パスワードを変更", systemImage: "key").font(.title2.bold())
            SecureField("新しいパスワード（4文字以上）", text: $password)
            SecureField("新しいパスワードを再入力", text: $confirmation)
            Text("変更後はロックされます。新しいパスワードで解除してください。")
                .font(.callout).foregroundStyle(.secondary)
            if let error = store.vaultError { Text(error).foregroundStyle(.orange) }
            HStack {
                Spacer()
                Button("キャンセル") { store.showPasswordChange = false }.keyboardShortcut(.cancelAction)
                Button("変更") {
                    let value = password; password = ""; confirmation = ""; busy = true
                    Task { _ = await store.changeVaultPassword(value); busy = false }
                }.buttonStyle(.borderedProminent).disabled(busy || password.count < 4 || password != confirmation)
            }
        }.textFieldStyle(.roundedBorder).padding(28).frame(width: 440)
    }
}
