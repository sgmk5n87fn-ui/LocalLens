#!/bin/zsh
set -euo pipefail
cd "${0:A:h}"
if [[ ! -d dist/LocalLens.app ]]; then
  zsh scripts/build_app.sh
fi
open dist/LocalLens.app
