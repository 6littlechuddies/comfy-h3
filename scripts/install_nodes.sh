#!/usr/bin/env bash
# Installs every custom node listed in custom_nodes.txt (runs at image build time).
set -euo pipefail
LIST="$1"
cd "$COMFY_DIR/custom_nodes"

grep -vE '^\s*(#|$)' "$LIST" | while read -r line; do
  repo="${line%@*}"; ref=""
  [[ "$line" == *@* ]] && ref="${line##*@}"
  name="$(basename "$repo" .git)"
  echo "==> $name ${ref:+(@$ref)}"
  git clone --depth 1 "$repo" "$name"
  if [[ -n "$ref" ]]; then (cd "$name" && git fetch --depth 1 origin "$ref" && git checkout FETCH_HEAD); fi
  # one node's extra requirement that won't install (an optional EXR writer, say) doesn't stop the whole image build
  if [[ -f "$name/requirements.txt" ]]; then pip install -r "$name/requirements.txt" || echo "   ($name: its requirements didn't all install, continuing)"; fi
  if [[ -f "$name/install.py" ]]; then (cd "$name" && python install.py) || echo "   (install.py failed, continuing)"; fi
done

# Some node requirements drag in a different torch; make sure the CUDA 13 build is still in place.
python -c "import torch; assert torch.version.cuda and torch.version.cuda.startswith('13.'), torch.version.cuda; print('torch', torch.__version__, 'cuda', torch.version.cuda)"

# Trim caches and bytecode generated during custom node installs to keep the container image lean.
find "${VENV:-/opt/venv}" "$COMFY_DIR/custom_nodes" -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
rm -rf /root/.cache /tmp/pip-* 2>/dev/null || true
