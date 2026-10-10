#!/bin/zsh
set -euo pipefail
cd "${0:A:h}"
if ! command -v uv >/dev/null; then
  print 'uv が必要です。Homebrewで brew install uv を実行してください。'
  exit 1
fi
print '依存関係とモデルを取得します。ファイル内容の送信は行いません。'
if [[ ! -x .venv/bin/python ]]; then
  uv venv --python 3.12 .venv
fi
uv pip install --python .venv/bin/python -r requirements.lock.txt
.venv/bin/python - <<'PY'
import sys
sys.path.insert(0,'backend')
from embedding import MODEL_SPECS
from huggingface_hub import snapshot_download
for model_id,revision in MODEL_SPECS.values():
    print(snapshot_download(model_id,revision=revision))
PY
zsh scripts/build_app.sh
open dist/LocalLens.app
