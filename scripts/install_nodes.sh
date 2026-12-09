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

# Viggle Remake (MiniMax H3 6-step video swap) + Qwen-Image-2.1 Viggle Turbo/Swap runtime LoRA nodes:
# 3 dependency-free .py files fetched directly from Hugging Face (avoids cloning 40+ GB LFS model repos).
echo "==> ComfyUI-Viggle-Remake + viggle_turbo.py (dependency-free HF nodes)"
mkdir -p "$COMFY_DIR/custom_nodes/ComfyUI-Viggle-Remake"
curl -fsSL "https://huggingface.co/Viggle/Viggle-Remake/raw/main/comfyui/ComfyUI-Viggle-Remake/__init__.py" \
  -o "$COMFY_DIR/custom_nodes/ComfyUI-Viggle-Remake/__init__.py"
curl -fsSL "https://huggingface.co/Viggle/Viggle-Remake/raw/main/comfyui/ComfyUI-Viggle-Remake/nodes.py" \
  -o "$COMFY_DIR/custom_nodes/ComfyUI-Viggle-Remake/nodes.py"
curl -fsSL "https://huggingface.co/Viggle/Qwen-Image-2.1-viggle-turbo/raw/main/comfyui/viggle_turbo.py" \
  -o "$COMFY_DIR/custom_nodes/viggle_turbo.py"
# Patch RemakeConditioning so pin=-1 means "unpinned identity reference" (lets <Picture 1> pin Frame 0 while <Picture 2..4>
# reinforce face/body identity without overwriting Frame 0; 100% backwards-compatible with "" and "0").
python - "$COMFY_DIR/custom_nodes/ComfyUI-Viggle-Remake/nodes.py" <<'PY'
import sys
p = sys.argv[1]
src = open(p, encoding="utf-8").read()
old_assert = 'assert all(0 <= p < nf for p in pins), f"pins must be in [0, {nf})"'
new_assert = 'assert all(-1 <= p < nf for p in pins), f"pins must be in [-1, {nf})"'
old_loop = '        for i, (r, p) in enumerate(zip(refs, pins)):\n            if (r.shape[1], r.shape[2]) != (h, w):'
new_loop = '        for i, (r, p) in enumerate(zip(refs, pins)):\n            if p < 0:\n                continue\n            if (r.shape[1], r.shape[2]) != (h, w):'
assert old_assert in src and old_loop in src, "Viggle Remake nodes.py pin schema changed upstream"
open(p, "w", encoding="utf-8").write(src.replace(old_assert, new_assert, 1).replace(old_loop, new_loop, 1))
PY
python -m py_compile \
  "$COMFY_DIR/custom_nodes/ComfyUI-Viggle-Remake/__init__.py" \
  "$COMFY_DIR/custom_nodes/ComfyUI-Viggle-Remake/nodes.py" \
  "$COMFY_DIR/custom_nodes/viggle_turbo.py"

# Optional FlashVSR+ Triton sparse-attention kernel for extra RTX 5090 throughput (non-fatal; PyTorch SDPA fallback works cleanly)
if [[ -d "$COMFY_DIR/custom_nodes/ComfyUI_FlashVSR/operators/flashvsr_attn" ]]; then
  pip install -e "$COMFY_DIR/custom_nodes/ComfyUI_FlashVSR/operators/flashvsr_attn" --no-build-isolation --no-deps \
    || echo "   (flashvsr_attn optional kernel skipped; using native PyTorch SDPA)"
fi

# Some node requirements drag in a different torch; make sure the CUDA 13 build is still in place.
python -c "import torch; assert torch.version.cuda and torch.version.cuda.startswith('13.'), torch.version.cuda; print('torch', torch.__version__, 'cuda', torch.version.cuda)"

# Guard ComfyUI-RMBG against multi-GPU race at image build time (start.sh also keeps an idempotent fallback):
python - "$COMFY_DIR/custom_nodes/ComfyUI-RMBG/py/AILab_BiRefNet.py" <<'PY'
import os, sys
ap = sys.argv[1]
if os.path.isfile(ap):
    a = open(ap, "r", encoding="utf-8").read()
    old = (
        "                with open(model_path, 'r', encoding='utf-8') as f:\n"
        "                    model_content = f.read()\n"
        "                model_content = model_content.replace(\"from .BiRefNet_config\", \"from BiRefNet_config\")\n"
        "                model_content = model_content.replace(\n"
        "                    \"attn = attn.view(B_ // nW, nW, self.num_heads, N, N) + mask.unsqueeze(1).unsqueeze(0)\",\n"
        "                    \"attn = attn.view(B_ // nW, nW, self.num_heads, N, N) + mask.to(attn.dtype).unsqueeze(1).unsqueeze(0)\"\n"
        "                )\n"
        "                with open(model_path, 'w', encoding='utf-8') as f:\n"
        "                    f.write(model_content)"
    )
    new = (
        "                with open(model_path, 'r', encoding='utf-8') as f:\n"
        "                    orig_content = f.read()\n"
        "                model_content = orig_content.replace(\"from .BiRefNet_config\", \"from BiRefNet_config\")\n"
        "                model_content = model_content.replace(\n"
        "                    \"attn = attn.view(B_ // nW, nW, self.num_heads, N, N) + mask.unsqueeze(1).unsqueeze(0)\",\n"
        "                    \"attn = attn.view(B_ // nW, nW, self.num_heads, N, N) + mask.to(attn.dtype).unsqueeze(1).unsqueeze(0)\"\n"
        "                )\n"
        "                if model_content != orig_content and 'class BiRefNet' in model_content:\n"
        "                    tmp_p = f\"{model_path}.{os.getpid()}.tmp\"\n"
        "                    with open(tmp_p, 'w', encoding='utf-8') as f:\n"
        "                        f.write(model_content)\n"
        "                    os.replace(tmp_p, model_path)"
    )
    if old in a:
        open(ap, "w", encoding="utf-8").write(a.replace(old, new, 1))
        print("pre-patched AILab_BiRefNet.py for multi-GPU atomic write")
PY

# Trim caches and bytecode generated during custom node installs to keep the container image lean.
find "${VENV:-/opt/venv}" "$COMFY_DIR/custom_nodes" -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
rm -rf /root/.cache /tmp/pip-* 2>/dev/null || true
