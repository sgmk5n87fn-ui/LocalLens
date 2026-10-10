# LocalLens

好きなフォルダ構造を保ちながら、Macと外付けSSDのファイルを意味で検索するローカルmacOSアプリ。

## 起動

開発環境を構築済みのこのMacでは **Launch.command** をダブルクリック、または `dist/LocalLens.app` を開いてください。初回セットアップは **Setup.command**（モデルと依存関係のダウンロードを行います）。Apple Silicon / macOS 14以上 / Xcodeの開発ツール / uv / Python 3.12が必要です。

フォルダを登録 → インデックス完了を待つ → 日本語で検索 → 結果を選択 → プレビュー / Finderで表示。⌘クリック・Shiftクリックで複数選択し、仮想コレクションに保存できます。画像を選んで類似画像・動画を検索することもできます。

## 実装

- SwiftUIのネイティブUI、AppKit/Finder、PDFKit/Quick Look、動画・音声の区間シーク
- EmbeddingGemma 2 / MLX、ローカル画像・日本語テキスト・PDF・動画・音声区間
- 設定画面でBF16 / 4bitを切替。モデルごとのEmbeddingを保持して自動再処理し、以前のモデルへ戻すと保存済みベクトルを再利用
- SQLite WAL、内容ハッシュによる再利用、部分ベクトル、集中サムネイルキャッシュ
- 登録ルート単位のスキャン、変更監視＋定期整合性確認、オフライン索引
- 一時停止・再開・キャンセル、エラー記録、再試行、再起動復旧
- 意味/名前検索、形式・パス・拡張子・更新日・ルート・コレクションの絞り込み
- 移動・コピーのプレビュー、同名衝突拒否、操作履歴、移動のUndo、SSD間の検証済みコピーと復旧データ保持

## 保存先

`~/Library/Application Support/LocalLens/` に `index.sqlite3`、`thumbnails/`、`worker.log` を保存します。モデルはHugging Faceのローカルキャッシュです。通常起動はオフライン。ファイル内容をアップロードする処理はありません。

## 開発・検証

```sh
zsh scripts/build_app.sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python scripts/probe_model.py
.venv/bin/python scripts/validate_precision.py --variant bf16 --output docs/bf16-probe.json
```

`scripts/validate_real_data.py` は今回明示的に許可された3フォルダを登録・索引化する検証専用スクリプトです。通常のアプリはユーザーが登録したフォルダだけを処理します。

設計は [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)、進捗は [docs/PLAN.md](docs/PLAN.md)、実測結果は [docs/VALIDATION.md](docs/VALIDATION.md) に記録します。

## 制限

開発用.appはこのリポジトリのPython仮想環境を参照します。リポジトリの移動後は再ビルドが必要です。一般配布向けのPythonランタイム同梱・公証は未実装です。Setup.commandは4bitとBF16の両モデルを取得します。モデル切替はインデックス処理・ファイル操作の完了後に利用できます。

動画は12秒区間の4フレームを比較するため、ウインクなどの短い動作を保証しません。音声は15秒区間で処理し、ローカルのffmpegが必要です。検索の類似度は確率ではありません。PDFのOCR、コピーのUndo、一般配布、100万件規模の性能検証・ANN化は未実装です。BF16と4bitの検索品質の比較、実音声の検索品質は追加評価が必要です。

SSD間の移動は元ディスクの `.LocalLens-Recovery/` に復旧コピーを残します。Undo時も移動先のコピーを復旧フォルダへ退避するため、容量は自動解放しません。これらの復旧データを自動削除する処理はありません。中断したコピーの一時データは `.locallens-stage-*` に保持される場合があります。移動先が登録外の場合は既存Embeddingで検索でき、自動追跡は移動先を登録すると再開します。
