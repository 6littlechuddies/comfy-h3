#!/usr/bin/env python3
"""Zero-downtime Hero Banner Wave CLI for H3 Studio.

Eliminates startup downtime & GPU VRAM thrashing while keeping 100% identical visual quality:
  1. `sync-dna`   — Runs OFFLINE (0 GPU) to cache UrGF adult (21+) character DNA & cover refs locally.
  2. `set-preset` — Switches a rental to `banners_fast` (skips 70 GB H3 Video download, prioritizes banner weights).
  3. `run`        — Executes a banner wave JSON:
       - Uses server-side `POST /studio-api/banners/wave` automatically when available (zero HTTP hops, multi-GPU WS).
       - Falls back cleanly on older rentals to the exact same split-UNET + pre-queued + CPU YuNet pipeline:
           * Persistent cutout reuse in `kept/characters/<id>/cutout.png` (0.0s after first run!)
           * Stage 1: Pre-queued pure BSS_DesireX2 Pass 1 (1408x704, zero Stock Krea swap)
           * Stage 2: Local CPU OpenCV YuNet face boxes (~10ms/img, 0 VRAM eviction; SAM 3 fallback only on misses)
           * Stage 3: Pre-queued Fused Stock Krea Pass 2 (2112x1056) + 1024px Feathered Face Lock (1 UNET load!)
           * Stage 4: Pre-queued Anime grouped by UNET (JANIMA 2.9B then Hoseki BF16) with COMBO-safe 4x-AnimeSharp.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from PIL import Image, ImageDraw

DEFAULT_AUTH_USER = "admin"
DEFAULT_AUTH_PASS = "123"
DEFAULT_DNA_PATH = os.path.expanduser("~/.h3/characters_dna.json")
DEFAULT_YUNET_PATH = os.path.expanduser("~/.h3/face_detection_yunet_2023mar.onnx")
YUNET_URLS = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
)

KREA_UNET = "krea2_turbo_fp8_scaled.safetensors"
DESIREX_UNET = "civitai/BSS_DesireX2_INT8_ConvRot.safetensors"
KREA_CLIP = "qwen3VL4BAbliteratedComfyui_v10_full_fp8.safetensors"
KREA_VAE = "qwen_image_vae.safetensors"
ID_V2 = "Krea2/krea2_identity_edit_v2.safetensors"
LENOVO = "civitai/lenovo_krea2.safetensors"
SNAP_V2 = "civitai/RealisticSnapshotKrea2V2.safetensors"
SAM3_CKPT = "sam3.1_multiplex_fp16.safetensors"
ANIMA_CLIP = "qwen_3_06b_base.safetensors"
ANIMA_UP = "4x-AnimeSharp.pth"
DEFAULT_ANIME_NEG = (
    "worst quality, low quality, score_1, score_2, score_3, blurry, dark, underexposed, muddy shadows, gloomy, "
    "bad anatomy, bad hands, extra digits, missing fingers, deformed face, watermark, signature, text, logo, speech bubble, "
    "split screen, multiple views, 2girls, duplicate, nude, naked, nipples, areola, pussy, explicit, nsfw, topless, see-through, loli, child, underage, 3d"
)


def combo_options(spec) -> list[str]:
    """Extract option strings from legacy ComfyUI `[[...]]` or V3 `['COMBO', {'options': [...]}]`."""
    if not isinstance(spec, list) or not spec:
        return []
    if isinstance(spec[0], list):
        return [str(x) for x in spec[0]]
    if spec[0] == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict) and isinstance(spec[1].get("options"), list):
        return [str(x) for x in spec[1]["options"]]
    return []


def resolve_asset(want: str, avail: list[str]) -> str | None:
    if not want:
        return None
    low = want.replace("\\", "/").lower()
    by_low = {a.replace("\\", "/").lower(): a for a in avail}
    if low in by_low:
        return by_low[low]
    base = low.split("/")[-1]
    for k, v in by_low.items():
        if k.split("/")[-1] == base:
            return v
    return None


class StudioClient:
    def __init__(self, base_url: str, user: str = DEFAULT_AUTH_USER, password: str = DEFAULT_AUTH_PASS):
        url = base_url.strip().rstrip("/")
        if url.endswith("/studio"):
            url = url[:-7]
        if url.startswith("https://"):
            print("[WARN] Vast.ai H3 Studio uses http:// (auto_https off); switching to http://", flush=True)
            url = "http://" + url[8:]
        self.base = url
        self.auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

    def req_json(self, path: str, method: str = "GET", body: dict | None = None, timeout: int = 60):
        data = json.dumps(body).encode("utf-8") if body is not None else (b"" if method == "POST" else None)
        hdrs = {"Authorization": self.auth}
        if body is not None:
            hdrs["Content-Type"] = "application/json"
        r = urllib.request.Request(self.base + path, data=data, headers=hdrs, method=method)
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def req_bytes(self, path: str, timeout: int = 60) -> bytes:
        r = urllib.request.Request(self.base + path, headers={"Authorization": self.auth})
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.read()

    def to_input(self, ref: dict) -> str:
        return self.req_json("/studio-api/to-input", "POST", ref)["name"]

    def upload_input(self, im: Image.Image, filename: str) -> str:
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        raw = buf.getvalue()
        boundary = "----H3BannerWaveBoundary741852"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'
            f"Content-Type: image/png\r\n\r\n"
        ).encode("utf-8") + raw + (
            f"\r\n--{boundary}\r\n"
            f'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        req = urllib.request.Request(
            self.base + "/upload/image",
            data=body,
            headers={"Authorization": self.auth, "Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))["name"]

    def fetch_img(self, ref: dict) -> Image.Image:
        qs = urllib.parse.urlencode({
            "filename": ref["filename"],
            "subfolder": ref.get("subfolder", ""),
            "type": ref.get("type", "output"),
        })
        return Image.open(io.BytesIO(self.req_bytes(f"/view?{qs}"))).convert("RGB")

    def kept_exists(self, rel_path: str) -> bool:
        try:
            r = urllib.request.Request(self.base + f"/studio-api/kept/{rel_path}", headers={"Authorization": self.auth}, method="HEAD")
            with urllib.request.urlopen(r, timeout=8) as resp:
                return resp.status == 200
        except Exception:
            try:
                sub, fn = os.path.split(rel_path)
                qs = urllib.parse.urlencode({"filename": fn, "subfolder": sub, "type": "kept"})
                r = urllib.request.Request(self.base + f"/view?{qs}", headers={"Authorization": self.auth}, method="HEAD")
                with urllib.request.urlopen(r, timeout=8) as resp:
                    return resp.status == 200
            except Exception:
                return False

    def keep_ref(self, src_ref: dict, dest_rel: str) -> dict:
        return self.req_json("/studio-api/keep", "POST", {"from": src_ref, "path": dest_rel})

    def queue_batch(self, items: list[tuple[str, dict]], client_id: str) -> list[tuple[str, str]]:
        """Submit ALL prompts in a batch up-front so ComfyUI's GPU queue NEVER hits 0 between images."""
        queued = []
        for label, graph in items:
            pid = self.req_json("/prompt", "POST", {"prompt": graph, "client_id": client_id})["prompt_id"]
            queued.append((label, pid))
        return queued

    def wait_batch(self, queued: list[tuple[str, str]], timeout: int = 900) -> dict[str, dict]:
        """Wait for all pre-queued prompt_ids with tight 0.35s polling (zero GPU stall since all jobs are queued)."""
        t0 = time.time()
        pending = {pid: label for label, pid in queued}
        done: dict[str, dict] = {}
        while pending and (time.time() - t0 < timeout):
            hist = self.req_json("/history")
            finished_now = []
            for pid, label in pending.items():
                if pid in hist:
                    entry = hist[pid]
                    if (entry.get("status") or {}).get("status_str") == "error":
                        raise RuntimeError(f"{label} ComfyUI error: {entry.get('status')}")
                    done[label] = entry.get("outputs") or {}
                    finished_now.append(pid)
                    print(f"  [DONE {label}] +{time.time()-t0:.1f}s", flush=True)
            for pid in finished_now:
                pending.pop(pid, None)
            if pending:
                time.sleep(0.35)
        if pending:
            raise TimeoutError(f"Timed out waiting for: {list(pending.values())}")
        return done


def first_img(outs: dict) -> dict:
    for v in outs.values():
        if v.get("images"):
            return v["images"][0]
    raise RuntimeError(f"No image in outputs: {outs}")


def first_text(outs: dict) -> str:
    for v in outs.values():
        t = v.get("text")
        if t:
            return t[0] if isinstance(t, list) else str(t)
    return ""


def parse_sam3_boxes(text: str) -> list[dict]:
    out = []
    for m in re.finditer(r"\{[^{}]*\}", text or ""):
        vals = {}
        for k in ("x", "y", "width", "height", "score"):
            km = re.search(rf"""["']?{k}["']?\s*:\s*(-?\d+(?:\.\d+)?)""", m.group(0))
            if km:
                vals[k] = float(km.group(1))
        if all(k in vals for k in ("x", "y", "width", "height")) and vals["width"] > 8 and vals["height"] > 8:
            vals.setdefault("score", 1.0)
            out.append(vals)
    out.sort(key=lambda b: b["width"] * b["height"], reverse=True)
    return out


def ensure_yunet(path: str = DEFAULT_YUNET_PATH) -> str:
    if os.path.isfile(path) and os.path.getsize(path) > 50_000:
        return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    for url in YUNET_URLS:
        try:
            urllib.request.urlretrieve(url, tmp)
            if os.path.getsize(tmp) > 50_000:
                os.replace(tmp, path)
                return path
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
    raise RuntimeError("Could not download OpenCV YuNet ONNX model")


class CpuFaceDetector:
    def __init__(self, model_path: str = DEFAULT_YUNET_PATH):
        import cv2  # noqa: PLC0415
        self._cv2 = cv2
        mp = ensure_yunet(model_path)
        self._det = cv2.FaceDetectorYN.create(mp, "", (704, 352), score_threshold=0.35, nms_threshold=0.3, top_k=5000)

    def detect(self, im: Image.Image, target_size: tuple[int, int] | None = None, min_score: float = 0.50) -> list[dict]:
        import numpy as np  # noqa: PLC0415
        cv2 = self._cv2
        rgb = im.convert("RGB")
        W, H = rgb.size
        tw, th = target_size or (W, H)
        scale = min(1.0, 704.0 / max(1, max(W, H)))
        dw, dh = max(32, int(round(W * scale))), max(32, int(round(H * scale)))
        bgr = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)
        small = cv2.resize(bgr, (dw, dh), interpolation=cv2.INTER_AREA) if scale < 1.0 else bgr
        self._det.setInputSize((dw, dh))
        _, faces = self._det.detect(small)
        boxes = []
        if faces is not None and len(faces) > 0:
            sx, sy = float(tw) / float(dw), float(th) / float(dh)
            for row in faces:
                sc = float(row[-1])
                if sc < min_score:
                    continue
                bx = max(0.0, float(row[0]) * sx)
                by = max(0.0, float(row[1]) * sy)
                bw = min(float(tw) - bx, float(row[2]) * sx)
                bh = min(float(th) - by, float(row[3]) * sy)
                if bw > 8.0 and bh > 8.0:
                    boxes.append({"x": round(bx, 2), "y": round(by, 2), "width": round(bw, 2), "height": round(bh, 2), "score": round(sc, 4)})
            boxes.sort(key=lambda b: b["width"] * b["height"] * b["score"], reverse=True)
        return boxes


def fg_ratio(im: Image.Image) -> float:
    rgb = im.convert("RGB")
    pixels = rgb.get_flattened_data() if hasattr(rgb, "get_flattened_data") else rgb.getdata()
    fg = sum(1 for r, g, b in pixels if abs(r - 128) > 6 or abs(g - 128) > 6 or abs(b - 128) > 6)
    return fg / max(1, rgb.width * rgb.height)


def warm_violet_hair(im: Image.Image) -> tuple[Image.Image, int]:
    out = im.convert("RGB").copy()
    px = out.load()
    W, H = out.size
    y0, y1 = int(H * 0.05), int(H * 0.94)
    changed = 0
    for y in range(y0, y1):
        for x in range(W):
            r, g, b = px[x, y]
            if abs(r - 128) <= 6 and abs(g - 128) <= 6 and abs(b - 128) <= 6:
                continue
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            if lum > 158:
                continue
            if y < int(H * 0.14) and b > 140 and g > r + 10:
                continue
            if r > 155 and r - g > 45:
                continue
            if b > g + 4 and b >= r - 18 and lum < 148:
                vs = min(1.0, max(0.0, (b - g) / 45.0))
                nr = min(255, int(round(r + 16 * vs + 6)))
                ng = min(255, int(round(g + 9 * vs + 3)))
                nb = max(0, int(round(b - 28 * vs - 8)))
                if nb > ng:
                    nb = max(0, ng - 6)
                if ng > nr:
                    ng = max(0, nr - 5)
                px[x, y] = (nr, ng, nb)
                changed += 1
    return out, changed


def face_window(box: dict, W: int, H: int, mult: float = 2.15) -> tuple[int, int, int, int]:
    side = int(round(min(min(W, H), max(256, max(float(box["width"]), float(box["height"])) * mult))))
    side = max(256, (side // 16) * 16)
    rx = int(round(min(max(0.0, float(box["x"]) + float(box["width"]) / 2.0 - side / 2.0), float(W - side))))
    ry = int(round(min(max(0.0, float(box["y"]) + float(box["height"]) / 2.0 - side / 2.0), float(H - side))))
    return rx, ry, side, max(12, int(round(side * 0.14)))


def build_desirex_p1_graph(cut_inp: str, prompt: str, seed: int, prefix: str, ref_boost: float = 1.34) -> dict:
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": DESIREX_UNET, "weight_dtype": "default"}},
        "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": ID_V2, "strength_model": 1.0}},
        "30": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["2", 0], "lora_name": SNAP_V2, "strength_model": 0.35}},
        "3": {"class_type": "ModelAttentionBackend", "inputs": {"model": ["30", 0], "attention": "comfy kitchen attention"}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": KREA_CLIP, "type": "krea2", "device": "default"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": KREA_VAE}},
        "6": {"class_type": "LoadImage", "inputs": {"image": cut_inp}},
        "7": {"class_type": "EmptyImage", "inputs": {"width": 1408, "height": 704, "batch_size": 1, "color": 16777215}},
        "8": {"class_type": "VAEEncode", "inputs": {"pixels": ["7", 0], "vae": ["5", 0]}},
        "9": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["6", 0], "upscale_method": "lanczos", "megapixels": 0.75, "resolution_steps": 16}},
        "10": {"class_type": "VAEEncode", "inputs": {"pixels": ["9", 0], "vae": ["5", 0]}},
        "11": {"class_type": "Krea2EditModelPatch", "inputs": {"model": ["3", 0], "source_latent": ["8", 0], "ref_boost": ref_boost, "ref_boost_a": 1.0, "fit_mode": "fit", "vae": ["5", 0], "source_image": ["7", 0], "target_latent": ["8", 0], "source_latent_b": ["10", 0], "source_image_b": ["9", 0], "ref_position": "beside (right of target)", "ref_position_a": "aligned (trained)"}},
        "12": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": prompt, "grounding_px": 768, "system_prompt": "", "image": ["7", 0], "image_b": ["9", 0]}},
        "13": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": "", "grounding_px": 768, "system_prompt": "", "image": ["7", 0], "image_b": ["9", 0]}},
        "14": {"class_type": "KSampler", "inputs": {"model": ["11", 0], "seed": seed, "steps": 8, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "positive": ["12", 0], "negative": ["13", 0], "latent_image": ["8", 0], "denoise": 1.0}},
        "15": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["5", 0]}},
        "16": {"class_type": "SaveImage", "inputs": {"images": ["15", 0], "filename_prefix": prefix}},
    }


def build_stock_p2_facelock_graph(
    p1_inp: str, cut_inp: str, p2_prompt: str, p2_lora: str, face_box: dict | None, seed: int, prefix: str
) -> dict:
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": KREA_UNET, "weight_dtype": "default"}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": KREA_CLIP, "type": "krea2", "device": "default"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": KREA_VAE}},
        "6": {"class_type": "LoadImage", "inputs": {"image": p1_inp}},
        "16": {"class_type": "ImageScaleBy", "inputs": {"image": ["6", 0], "upscale_method": "lanczos", "scale_by": 1.5}},
        "17": {"class_type": "VAEEncode", "inputs": {"pixels": ["16", 0], "vae": ["5", 0]}},
        "50": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": p2_lora, "strength_model": 0.35}},
        "19": {"class_type": "ModelAttentionBackend", "inputs": {"model": ["50", 0], "attention": "comfy kitchen attention"}},
        "20": {"class_type": "CLIPTextEncode", "inputs": {"text": p2_prompt, "clip": ["4", 0]}},
        "21": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["20", 0]}},
        "22": {"class_type": "KSampler", "inputs": {"model": ["19", 0], "seed": seed + 7, "steps": 4, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "positive": ["20", 0], "negative": ["21", 0], "latent_image": ["17", 0], "denoise": 0.18}},
        "23": {"class_type": "VAEDecode", "inputs": {"samples": ["22", 0], "vae": ["5", 0]}},
    }
    if not face_box:
        g["42"] = {"class_type": "SaveImage", "inputs": {"images": ["23", 0], "filename_prefix": prefix}}
        return g
    rx, ry, side, f = face_window(face_box, 2112, 1056, mult=2.15)
    g.update({
        "24": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": ID_V2, "strength_model": 1.0}},
        "25": {"class_type": "ModelAttentionBackend", "inputs": {"model": ["24", 0], "attention": "comfy kitchen attention"}},
        "26": {"class_type": "LoadImage", "inputs": {"image": cut_inp}},
        "27": {"class_type": "ImageCrop", "inputs": {"image": ["23", 0], "width": side, "height": side, "x": rx, "y": ry}},
        "28": {"class_type": "ImageScale", "inputs": {"image": ["27", 0], "upscale_method": "lanczos", "width": 1024, "height": 1024, "crop": "disabled"}},
        "29": {"class_type": "VAEEncode", "inputs": {"pixels": ["28", 0], "vae": ["5", 0]}},
        "30": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["26", 0], "upscale_method": "lanczos", "megapixels": 0.75, "resolution_steps": 16}},
        "31": {"class_type": "VAEEncode", "inputs": {"pixels": ["30", 0], "vae": ["5", 0]}},
        "32": {"class_type": "Krea2EditModelPatch", "inputs": {"model": ["25", 0], "source_latent": ["29", 0], "ref_boost": 1.55, "ref_boost_a": 1.0, "fit_mode": "fit", "vae": ["5", 0], "source_image": ["28", 0], "target_latent": ["29", 0], "source_latent_b": ["31", 0], "source_image_b": ["30", 0], "ref_position": "beside (right of target)", "ref_position_a": "aligned (trained)"}},
        "33": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": "Preserve the exact bright luminous lighting, specular highlights, camera angle, framing, hair flow, and expression of the cropped portrait while locking the exact facial identity, eyes, eyebrows, nose, lips, makeup, freckles, and natural skin texture directly from the reference image.", "grounding_px": 768, "system_prompt": "", "image": ["28", 0], "image_b": ["30", 0]}},
        "34": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": "", "grounding_px": 768, "system_prompt": "", "image": ["28", 0], "image_b": ["30", 0]}},
        "35": {"class_type": "KSampler", "inputs": {"model": ["32", 0], "seed": seed + 31, "steps": 8, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "positive": ["33", 0], "negative": ["34", 0], "latent_image": ["29", 0], "denoise": 0.42}},
        "36": {"class_type": "VAEDecode", "inputs": {"samples": ["35", 0], "vae": ["5", 0]}},
        "37": {"class_type": "ImageScale", "inputs": {"image": ["36", 0], "upscale_method": "lanczos", "width": side, "height": side, "crop": "disabled"}},
        "38": {"class_type": "SolidMask", "inputs": {"value": 1.0, "width": side, "height": side}},
        "39": {"class_type": "FeatherMask", "inputs": {"mask": ["38", 0], "left": f, "top": f, "right": f, "bottom": f}},
        "40": {"class_type": "ImageCompositeMasked", "inputs": {"destination": ["23", 0], "source": ["37", 0], "x": rx, "y": ry, "resize_source": False, "mask": ["39", 0]}},
        "42": {"class_type": "SaveImage", "inputs": {"images": ["40", 0], "filename_prefix": prefix}},
    })
    return g


def build_anime_graph(unet: str, loras: list, pos: str, neg: str, seed: int, prefix: str, steps: int = 24, upscaler: str | None = ANIMA_UP) -> dict:
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": ANIMA_CLIP, "type": "stable_diffusion", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": KREA_VAE}},
    }
    model, clip = ["1", 0], ["2", 0]
    nid = 30
    for ln, ls in loras or []:
        g[str(nid)] = {"class_type": "LoraLoader", "inputs": {"model": model, "clip": clip, "lora_name": ln, "strength_model": float(ls), "strength_clip": float(ls)}}
        model, clip = [str(nid), 0], [str(nid), 1]
        nid += 1
    g["4"] = {"class_type": "ModelAttentionBackend", "inputs": {"model": model, "attention": "comfy kitchen attention"}}
    model = ["4", 0]
    g.update({
        "10": {"class_type": "CLIPTextEncode", "inputs": {"text": pos, "clip": clip}},
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": neg or DEFAULT_ANIME_NEG, "clip": clip}},
        "12": {"class_type": "EmptyLatentImage", "inputs": {"width": 1408, "height": 704, "batch_size": 1}},
        "13": {"class_type": "KSampler", "inputs": {"model": model, "seed": seed, "steps": steps, "cfg": 4.0, "sampler_name": "er_sde", "scheduler": "simple", "positive": ["10", 0], "negative": ["11", 0], "latent_image": ["12", 0], "denoise": 1.0}},
        "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["3", 0]}},
    })
    if upscaler:
        g["15"] = {"class_type": "UpscaleModelLoader", "inputs": {"model_name": upscaler}}
        g["16"] = {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["15", 0], "image": ["14", 0]}}
        g["17"] = {"class_type": "ImageScale", "inputs": {"image": ["16", 0], "upscale_method": "lanczos", "width": 2112, "height": 1056, "crop": "disabled"}}
    else:
        g["17"] = {"class_type": "ImageScale", "inputs": {"image": ["14", 0], "upscale_method": "lanczos", "width": 2112, "height": 1056, "crop": "disabled"}}
    g.update({
        "18": {"class_type": "VAEEncode", "inputs": {"pixels": ["17", 0], "vae": ["3", 0]}},
        "19": {"class_type": "KSampler", "inputs": {"model": model, "seed": seed + 7, "steps": 10, "cfg": 4.0, "sampler_name": "er_sde", "scheduler": "simple", "positive": ["10", 0], "negative": ["11", 0], "latent_image": ["18", 0], "denoise": 0.36}},
        "20": {"class_type": "VAEDecode", "inputs": {"samples": ["19", 0], "vae": ["3", 0]}},
        "24": {"class_type": "SaveImage", "inputs": {"images": ["20", 0], "filename_prefix": prefix}},
    })
    return g


def draw_crop_guides(im: Image.Image) -> Image.Image:
    out = im.copy().convert("RGBA")
    W, H = out.size
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for x in range(int(W * 0.42)):
        alpha = int(180 * max(0.0, 1.0 - x / (W * 0.42)) ** 1.4)
        d.line([(x, 0), (x, H)], fill=(8, 9, 14, alpha))
    d.line([(int(W * 0.36), 0), (int(W * 0.36), H)], fill=(255, 110, 180, 210), width=2)
    d.text((10, 8), "CSS SCRIM + TEXT 36%", fill=(255, 175, 220, 245))
    strip_h = int(round(W / 2.4))
    if strip_h < H:
        top_y = int(round((H - strip_h) * 0.30))
        d.rectangle([2, top_y, W - 3, top_y + strip_h], outline=(0, 235, 255, 240), width=3)
        d.text((W - 120, top_y + 5), "DESKTOP 2.4:1", fill=(0, 245, 255, 255))
    mob_w = int(round(H * 0.80))
    mx1 = max(0, min(W - mob_w, int(round(W * 0.72 - mob_w / 2))))
    d.rectangle([mx1, 3, mx1 + mob_w, H - 4], outline=(255, 205, 55, 225), width=3)
    d.text((mx1 + 6, H - 20), "MOBILE 4:5", fill=(255, 220, 80, 255))
    return Image.alpha_composite(out, ov).convert("RGB")


def save_grid(tiles: list[tuple[str, Image.Image]], out_path: str, title: str, guides: bool):
    if not tiles:
        return
    cols = 2
    rows = (len(tiles) + cols - 1) // cols
    tw, th, pad, hdr = 760, 380, 10, 32
    canvas = Image.new("RGB", (cols * (tw + pad) + pad, rows * (th + hdr + pad) + pad + 36), (14, 16, 22))
    d = ImageDraw.Draw(canvas)
    d.text((pad, 10), title, fill=(242, 246, 255))
    for i, (lbl, im) in enumerate(tiles):
        r, c = divmod(i, cols)
        x, y = pad + c * (tw + pad), 36 + pad + r * (th + hdr + pad)
        d.rectangle([x, y, x + tw, y + hdr - 3], fill=(28, 32, 44))
        d.text((x + 8, y + 8), lbl, fill=(245, 248, 255))
        im_r = im.resize((tw, th), Image.Resampling.LANCZOS)
        if guides:
            im_r = draw_crop_guides(im_r)
        canvas.paste(im_r, (x, y + hdr))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    canvas.save(out_path, "JPEG", quality=92)
    print(f"[SAVED] {out_path}", flush=True)


def cmd_sync_dna(args):
    """Offline command (0 GPU): cache all adult (21+) UrGF characters + optional cover thumbnails locally."""
    t0 = time.time()
    req = urllib.request.Request(
        "https://api.urgf.ai/api/query",
        data=json.dumps({"path": "characters:listPublic", "args": {}, "format": "json"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    chars = data.get("value", data) if isinstance(data, dict) else data
    out = {}
    for c in chars:
        age = c.get("age")
        if not isinstance(age, (int, float)) or age < 21:
            continue
        slug = str(c.get("slug") or c.get("name") or "").strip().lower()
        if not slug:
            continue
        out[slug] = {
            "name": c.get("name"),
            "slug": slug,
            "age": age,
            "category": c.get("category"),
            "tags": c.get("tags") or [],
            "blurb": c.get("blurb") or "",
            "tagline": c.get("tagline") or "",
            "about": c.get("about") or {},
            "portraitUrl": c.get("portraitUrl") or c.get("previewUrl") or "",
            "chatCount": c.get("chatCount") or 0,
        }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"synced_at": int(time.time()), "count": len(out), "characters": out}, fh, indent=2)
    os.replace(tmp, args.out)
    print(f"Synced {len(out)} adult (21+) UrGF characters to {args.out} in {time.time()-t0:.1f}s (0 GPU used).", flush=True)


def cmd_set_preset(args):
    client = StudioClient(args.url, args.user, args.password)
    res = client.req_json("/studio-api/downloads/preset", "POST", {"preset": args.preset})
    print("Preset set:", json.dumps(res), flush=True)
    if args.preset == "banners_fast":
        # On older rentals that don't have banners_fast yet, also explicitly defer video & prioritize anime + banner models
        try:
            client.req_json("/studio-api/downloads/later", "POST", {"group": "video", "later": True})
            client.req_json("/studio-api/downloads/later", "POST", {"group": "anime", "next": True})
            client.req_json("/studio-api/loras/fetch-missing", "POST", {"names": ["civitai/lenovo_krea2.safetensors", "civitai/RealisticSnapshotKrea2V2.safetensors", "civitai/S1_Dramatic_Lighting_Anima_V1.safetensors"]})
        except Exception as e:
            print(f"  (extra queue hints skipped: {e})", flush=True)


def run_direct_zero_thrash(client: StudioClient, manifest: dict, out_dir: str | None = None) -> dict:
    """Zero-thrash client fallback that runs cleanly on ANY H3 Studio rental today with 100% identical quality."""
    t0 = time.time()
    wave_name = manifest.get("wave_name") or f"wave_{int(time.time())}"
    out_sub = str(manifest.get("output_subfolder") or f"studio/hero_banners/{wave_name}").strip("/")
    items = manifest.get("items") or []
    krea_items = [it for it in items if str(it.get("bucket") or "realistic").lower() != "anime"]
    anime_items = [it for it in items if str(it.get("bucket") or "").lower() == "anime"]
    timings: dict[str, float] = {}
    results: dict[str, dict] = {}

    loras = combo_options(client.req_json("/object_info/LoraLoader")["LoraLoader"]["input"]["required"]["lora_name"])
    upscalers = combo_options(client.req_json("/object_info/UpscaleModelLoader")["UpscaleModelLoader"]["input"]["required"]["model_name"])
    p2_lora = resolve_asset(LENOVO, loras) or resolve_asset(SNAP_V2, loras) or SNAP_V2
    anime_up = resolve_asset(ANIMA_UP, upscalers) or resolve_asset("RealESRGAN_x4plus_anime_6B.pth", upscalers)
    print(f"[ENV] p2_lora={p2_lora} | anime_up={anime_up}", flush=True)

    # --- STAGE 0: PERSISTENT CUTOUT CACHE (kept/characters/<id>/cutout.png) ---
    if krea_items:
        t_s0 = time.time()
        need_cut = []
        cut_inputs: dict[str, str] = {}
        for it in krea_items:
            slug = it["slug"]
            cid = str(it.get("char_id") or "").strip()
            want_neut = bool(it.get("neutral_pose"))
            cand_fn = "cutout_neutral.png" if want_neut else "cutout.png"
            if cid and not manifest.get("force_cutouts") and client.kept_exists(f"characters/{cid}/{cand_fn}"):
                cut_inputs[slug] = client.to_input({"filename": cand_fn, "subfolder": f"characters/{cid}", "type": "kept"})
                print(f"  [CUTOUT CACHE HIT] {slug} -> kept/characters/{cid}/{cand_fn} (0.0s)", flush=True)
            else:
                need_cut.append(it)

        if need_cut:
            print(f"=== STAGE 0: PRE-QUEUED BIREFNET CUTOUTS ({len(need_cut)}) ===", flush=True)
            cut_batch = []
            for it in need_cut:
                cid = str(it.get("char_id") or "").strip()
                ref = it.get("ref") or {"filename": "front.png", "subfolder": f"characters/{cid}", "type": "kept"}
                base_inp = client.to_input(ref)
                g = {
                    "1": {"class_type": "LoadImage", "inputs": {"image": base_inp}},
                    "2": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["1", 0], "upscale_method": "lanczos", "megapixels": 0.78, "resolution_steps": 16}},
                    "3": {"class_type": "BiRefNetRMBG", "inputs": {"image": ["2", 0], "model": "BiRefNet-HR-matting", "sensitivity": 1, "mask_blur": 0, "mask_offset": 0, "invert_output": False, "refine_foreground": True, "unload_model": False, "background": "Color", "background_color": "#808080"}},
                    "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": f"studio/_work/bw_cut_{it['slug']}"}},
                }
                cut_batch.append((it["slug"], g))
            cut_outs = client.wait_batch(client.queue_batch(cut_batch, f"bw-cut-{wave_name}"))
            for it in need_cut:
                slug = it["slug"]
                cid = str(it.get("char_id") or "").strip()
                ref = first_img(cut_outs[slug])
                im = client.fetch_img(ref)
                r_fg = fg_ratio(im)
                assert r_fg >= 0.12, f"Gate 1 failed for {slug}: fg_ratio={r_fg:.3f}"
                if it.get("warm_violet_hair"):
                    im, nchg = warm_violet_hair(im)
                    inp_name = client.upload_input(im, f"bw_cut_{slug}_warm.png")
                    cut_inputs[slug] = inp_name
                    if cid:
                        try:
                            client.keep_ref({"filename": inp_name, "subfolder": "", "type": "input"}, f"characters/{cid}/cutout.png")
                        except Exception:
                            pass
                    print(f"  [WARMED & CACHED] {slug} ({nchg}px, fg={r_fg*100:.0f}%)", flush=True)
                else:
                    if cid:
                        try:
                            kept_ref = client.keep_ref(ref, f"characters/{cid}/cutout.png")
                            cut_inputs[slug] = client.to_input(kept_ref)
                        except Exception:
                            cut_inputs[slug] = client.to_input(ref)
                    else:
                        cut_inputs[slug] = client.to_input(ref)
        timings["stage0_cutouts_s"] = round(time.time() - t_s0, 2)

        # --- STAGE 1: PRE-QUEUED PURE DESIREX2 PASS 1 (1408x704, ZERO STOCK KREA SWAP!) ---
        print(f"=== STAGE 1: PRE-QUEUED PURE DESIREX2 PASS 1 ({len(krea_items)} imgs, 0 UNET swaps) ===", flush=True)
        t_s1 = time.time()
        p1_batch = []
        for it in krea_items:
            slug = it["slug"]
            g = build_desirex_p1_graph(
                cut_inputs[slug], it["prompt"], int(it["seed"]),
                f"studio/_work/bw_p1_{wave_name}_{slug}", ref_boost=float(it.get("ref_boost") or 1.34),
            )
            p1_batch.append((f"p1:{slug}", g))
        p1_outs = client.wait_batch(client.queue_batch(p1_batch, f"bw-p1-{wave_name}"))
        p1_refs = {it["slug"]: first_img(p1_outs[f"p1:{it['slug']}"]) for it in krea_items}
        timings["stage1_desirex_p1_s"] = round(time.time() - t_s1, 2)

        # --- STAGE 2: CPU YUNET FACE DETECTION (~10ms/img, ZERO VRAM EVICTION!) ---
        print(f"=== STAGE 2: CPU YUNET FACE SCAN ({len(krea_items)} imgs, 0 VRAM eviction) ===", flush=True)
        t_s2 = time.time()
        det = CpuFaceDetector()
        face_boxes: dict[str, dict | None] = {}
        p1_inputs: dict[str, str] = {}
        missed = []
        for it in krea_items:
            slug = it["slug"]
            ref = p1_refs[slug]
            p1_inputs[slug] = client.to_input(ref)
            im_p1 = client.fetch_img(ref)
            boxes = det.detect(im_p1, target_size=(2112, 1056), min_score=0.50)
            if boxes:
                face_boxes[slug] = boxes[0]
                print(f"  [CPU YUNET {slug}] box={boxes[0]}", flush=True)
            else:
                face_boxes[slug] = None
                missed.append(it)
        if missed and manifest.get("allow_sam3_fallback", True):
            print(f"  [SAM3 FALLBACK] {len(missed)} miss(es)", flush=True)
            fb_batch = []
            for it in missed:
                slug = it["slug"]
                fb_batch.append((f"sam3:{slug}", {
                    "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": SAM3_CKPT}},
                    "2": {"class_type": "LoadImage", "inputs": {"image": p1_inputs[slug]}},
                    "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "woman face", "clip": ["1", 1]}},
                    "4": {"class_type": "SAM3_Detect", "inputs": {"model": ["1", 0], "image": ["2", 0], "conditioning": ["3", 0], "threshold": 0.35, "refine_iterations": 1, "individual_masks": False}},
                    "5": {"class_type": "PreviewAny", "inputs": {"source": ["4", 1]}},
                }))
            fb_outs = client.wait_batch(client.queue_batch(fb_batch, f"bw-sam3-{wave_name}"))
            for it in missed:
                slug = it["slug"]
                sb = [b for b in parse_sam3_boxes(first_text(fb_outs[f"sam3:{slug}"])) if b["score"] >= 0.35]
                if sb:
                    b = sb[0]
                    face_boxes[slug] = {"x": round(b["x"] * 1.5, 2), "y": round(b["y"] * 1.5, 2), "width": round(b["width"] * 1.5, 2), "height": round(b["height"] * 1.5, 2), "score": b["score"]}
        timings["stage2_cpu_face_s"] = round(time.time() - t_s2, 2)

        # --- STAGE 3: PRE-QUEUED FUSED STOCK KREA PASS 2 (2112x1056) + 1024PX FACE LOCK (1 UNET LOAD!) ---
        print(f"=== STAGE 3: PRE-QUEUED FUSED STOCK KREA P2 + FACE LOCK ({len(krea_items)} imgs, 1 UNET load) ===", flush=True)
        t_s3 = time.time()
        p2_batch = []
        for it in krea_items:
            slug = it["slug"]
            fname = it.get("filename") or f"{slug}_banner"
            g = build_stock_p2_facelock_graph(
                p1_inputs[slug], cut_inputs[slug], it.get("p2_prompt") or it["prompt"],
                p2_lora, face_boxes.get(slug), int(it["seed"]), f"{out_sub}/{fname}",
            )
            p2_batch.append((f"fin:{slug}", g))
        p2_outs = client.wait_batch(client.queue_batch(p2_batch, f"bw-p2-{wave_name}"))
        for it in krea_items:
            slug = it["slug"]
            results[slug] = {"bucket": it.get("bucket", "realistic"), "label": it.get("label", slug), "ref": first_img(p2_outs[f"fin:{slug}"]), "face_box": face_boxes.get(slug)}
        timings["stage3_fused_p2_lock_s"] = round(time.time() - t_s3, 2)

    # --- STAGE 4: PRE-QUEUED ANIME GROUPED BY UNET ---
    if anime_items:
        print(f"=== STAGE 4: PRE-QUEUED ANIME BANNERS ({len(anime_items)} imgs, upscaler={anime_up}) ===", flush=True)
        t_s4 = time.time()
        by_unet: dict[str, list[dict]] = {}
        for it in anime_items:
            by_unet.setdefault(str(it.get("unet") or "civitai/JANIMA29b_V1.1_bf16.safetensors"), []).append(it)
        a_batch = []
        for unet_name, grp in by_unet.items():
            for it in grp:
                slug = it["slug"]
                fname = it.get("filename") or f"{slug}_anime"
                g = build_anime_graph(
                    unet_name, it.get("loras") or [], it.get("positive") or it.get("prompt") or "",
                    it.get("negative") or DEFAULT_ANIME_NEG, int(it["seed"]), f"{out_sub}/{fname}",
                    steps=int(it.get("steps") or (28 if "janima" in unet_name.lower() else 24)), upscaler=anime_up,
                )
                a_batch.append((f"anime:{slug}", g))
        a_outs = client.wait_batch(client.queue_batch(a_batch, f"bw-anime-{wave_name}"))
        for it in anime_items:
            slug = it["slug"]
            results[slug] = {"bucket": "anime", "label": it.get("label", slug), "ref": first_img(a_outs[f"anime:{slug}"])}
        timings["stage4_anime_s"] = round(time.time() - t_s4, 2)

    timings["total_s"] = round(time.time() - t0, 2)
    print(f"\n=== TIMINGS SUMMARY ===\n{json.dumps(timings, indent=2)}", flush=True)

    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        for bkt in ("realistic", "cosplay", "anime"):
            tiles = [(v["label"], client.fetch_img(v["ref"])) for v in results.values() if v["bucket"] == bkt]
            if tiles:
                save_grid(tiles, os.path.join(out_dir, f"qa_{wave_name}_{bkt}.jpg"), f"{wave_name} · {bkt.title()} · Clean 2112x1056", False)
                save_grid(tiles, os.path.join(out_dir, f"qa_{wave_name}_{bkt}_guides.jpg"), f"{wave_name} · {bkt.title()} · CSS Scrim + Crop Guides", True)
        with open(os.path.join(out_dir, f"{wave_name}_results.json"), "w", encoding="utf-8") as fh:
            json.dump({"timings": timings, "results": results}, fh, indent=2)

    return {"timings": timings, "results": results}


def cmd_run(args):
    manifest = json.load(open(args.manifest, encoding="utf-8"))
    client = StudioClient(args.url, args.user, args.password)
    if not args.direct:
        try:
            resp = client.req_json("/studio-api/banners/wave", "POST", manifest, timeout=30)
            rid = resp["id"]
            print(f"[SERVER-SIDE BANNER WAVE] started id={rid} (0 HTTP hops between stages!)", flush=True)
            last_det = ""
            while True:
                st = client.req_json(f"/studio-api/banners/wave/{rid}")
                det = f"{st.get('stage')} · {st.get('stage_detail')}"
                if det != last_det:
                    print(f"  {det}", flush=True)
                    last_det = det
                if st.get("status") in ("done", "error", "cancelled"):
                    print("Server timings:", json.dumps(st.get("timings"), indent=2), flush=True)
                    if args.out_dir and st.get("sheets"):
                        os.makedirs(args.out_dir, exist_ok=True)
                        for bkt, refs in st["sheets"].items():
                            for kind, ref in refs.items():
                                raw = client.req_bytes(f"/view?{urllib.parse.urlencode(ref)}")
                                dst = os.path.join(args.out_dir, ref["filename"])
                                open(dst, "wb").write(raw)
                                print(f"  [SHEET] {dst}", flush=True)
                    if st.get("status") != "done":
                        sys.exit(f"Banner wave ended with status={st.get('status')}: {st.get('error')}")
                    return
                time.sleep(1.0)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            print("[INFO] Server does not have /studio-api/banners/wave yet -> using direct zero-thrash client path!", flush=True)
    run_direct_zero_thrash(client, manifest, out_dir=args.out_dir)


def main():
    ap = argparse.ArgumentParser(description="Zero-downtime Hero Banner Wave CLI for H3 Studio")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_dna = sub.add_parser("sync-dna", help="Offline (0 GPU): cache all adult 21+ UrGF character DNA locally")
    p_dna.add_argument("--out", default=DEFAULT_DNA_PATH)
    p_dna.set_defaults(func=cmd_sync_dna)

    p_pre = sub.add_parser("set-preset", help="Switch a running rental to banners_fast (skips 70 GB video)")
    p_pre.add_argument("--url", required=True)
    p_pre.add_argument("--preset", default="banners_fast")
    p_pre.add_argument("--user", default=DEFAULT_AUTH_USER)
    p_pre.add_argument("--password", default=DEFAULT_AUTH_PASS)
    p_pre.set_defaults(func=cmd_set_preset)

    p_run = sub.add_parser("run", help="Run a zero-thrash banner wave manifest JSON")
    p_run.add_argument("--url", required=True)
    p_run.add_argument("--manifest", required=True)
    p_run.add_argument("--out-dir", default="")
    p_run.add_argument("--direct", action="store_true", help="Force direct client path even if server endpoint exists")
    p_run.add_argument("--user", default=DEFAULT_AUTH_USER)
    p_run.add_argument("--password", default=DEFAULT_AUTH_PASS)
    p_run.set_defaults(func=cmd_run)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
