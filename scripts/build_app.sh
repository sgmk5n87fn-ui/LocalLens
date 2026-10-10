#!/bin/zsh
set -euo pipefail
task_root="${0:A:h:h}"
cd "$task_root"
swift build --package-path app -c release
task_app="$task_root/dist/LocalLens.app"
mkdir -p "$task_app/Contents/MacOS" "$task_app/Contents/Resources"
cp app/.build/release/LocalLens "$task_app/Contents/MacOS/LocalLens"
cp -R backend "$task_app/Contents/Resources/"
find "$task_app/Contents/Resources/backend" -name '__pycache__' -type d -exec rm -rf {} +
"$task_root/.venv/bin/python" - "$task_app" "$task_root/.venv/bin/python" <<'PY'
import json,plistlib,sys
from pathlib import Path
app=Path(sys.argv[1])
(app/'Contents/Resources/runtime.json').write_text(json.dumps({'python':sys.argv[2]}))
info={'CFBundleName':'LocalLens','CFBundleDisplayName':'LocalLens','CFBundleIdentifier':'local.locallens.app',
      'CFBundleExecutable':'LocalLens','CFBundlePackageType':'APPL','CFBundleShortVersionString':'0.1.0',
      'CFBundleVersion':'1','LSMinimumSystemVersion':'14.0','NSHighResolutionCapable':True,
      'NSPrincipalClass':'NSApplication','NSDocumentsFolderUsageDescription':'登録したフォルダをローカル検索するために使用します。',
      'NSDesktopFolderUsageDescription':'登録したフォルダをローカル検索するために使用します。',
      'NSRemovableVolumesUsageDescription':'登録した外付けディスクのフォルダをローカル検索するために使用します。'}
(app/'Contents/Info.plist').write_bytes(plistlib.dumps(info))
PY
codesign --force --sign - "$task_app"
print "Built: $task_app"
