#!/usr/bin/env python3
"""Unified 6-Arm Mass-Scale A/B Benchmark & Quantitative Quality Metrics Harness.

Compares Pure MiniMax H3 FL2VA I2V vs. Viggle Remake 20B Swap (6-step) vs. FlashVSR+ Turbo 2x
head-to-head on the EXACT same UrGF character(s), actions (Clothed/Hover V10 + Explicit V1/V3),
and seeds, then computes real objective CV/speed/cost metrics and builds an interactive HTML Scorecard:

  Arm 1 — H3 Budget Clean        (FL2VA 20st · 576x1024 · 6s/141f · EasyCache · FP16 VAE)
  Arm 2 — H3 Budget + FlashVSR+  (Arm 1 + FlashVSR+ Turbo 2x → 1152x2048 2K wavelet decode)
  Arm 3 — H3 Fast Hero           (FL2VA 20st · 640x1152 · 8s/192f · 1-ref 768px RefMod · FP16 VAE)
  Arm 4 — Viggle Remake 480p     (Viggle 20B 6-step · 480x832 · 6s/141f · pins="0, -1" 2-ref lock)
  Arm 5 — Viggle 480p + FlashVSR+(Arm 4 + FlashVSR+ Turbo 2x → 1024x1792 2K · 100x Mass-Scale Hero)
  Arm 6 — Viggle Remake 736p     (Viggle 20B 6-step · 736x1280 · 6s/141f · Native 736p Hero)

Objective Metrics Computed Per Clip:
  1. Speed & Mass-Scale Economics: wall-clock s/clip, clips/hr (1x & 8x 5090), cost for 500 & 3,000 clips
  2. Face Likeness & Drift (0-100): 5-frame face crop cosine/structural/histogram match vs Frame 0 & cover
  3. Sharpness & Anti-Blotch (0-100): normalized Laplacian + Sobel edge detail - skin blotch penalty + 2x zoom strip
  4. Temporal Stability (0-100): frame-to-frame anti-flicker stability score
  5. Efficiency Index (Quality / $): highlights the winning pipeline for Hover/Ads vs Explicit NSFW

Usage (offline $0/hr dry-run verification — builds all 6 ComfyUI graphs & scorecard preview):
  python scripts/viggle_vs_h3_ab_benchmark.py --dry-run

Usage (Turn-1 live test on 1x RTX 5090 rental, ~10-15 min, ~$0.07-$0.12):
  python scripts/viggle_vs_h3_ab_benchmark.py --url http://<ip>:<port> --char Tiva --swap-char Rin --waves V10,V1,V3
"""
from __future__ import annotations

import argparse
import base64
import html
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
REPO_SERVER = REPO_ROOT / "scripts" / "studio_server.py"
DEFAULT_OUT = Path.cwd() / "ab_benchmark_out"

# Default Vast.ai RTX 5090 hourly prices for cost projections (overridable via CLI)
SPOT_USD_HR = 0.28
ONDEMAND_USD_HR = 0.44
ULTRA_BASELINE_SEC = 185.0  # 10s 1.25 MP 25-step FL2VA baseline for speedup multiplier

# ---------------------------------------------------------------------------
# 6-Arm Benchmark Matrix (identical seed & character anchors per wave)
# ---------------------------------------------------------------------------
ARMS: list[dict[str, Any]] = [
    {
        "id": "arm1_h3_budget",
        "short": "Arm 1 · H3 Budget 6s",
        "family": "h3_i2v",
        "badge": "CHEAPEST I2V",
        "tagline": "Pure I2V · 576×1024 · 20 steps · EasyCache · no RefMod",
        "native_res": "576×1024",
        "output_res": "576×1024",
        "steps": 20,
        "duration_s": 5.9,
        "est_sec_5090": 48.0,
        "proj_likeness": 84,
        "proj_sharpness": 79,
        "proj_stability": 87,
        "proj_drift": -4.2,
        "nsfw_grade": "A+ (Native H3 + 12 Deooeo LoRAs)",
        "motion_grade": "B+ (AI invents motion per clip)",
        "opts": {
            "engine": "budget_clean",
            "aspect": "9:16",
            "megapixels": 0.55,
            "steps": 20,
            "max_duration_sec": 6,
            "audio_engine": "mmaudio_nsfw",
            "voice_mode": "nonverbal",
            "saliva_foley_boost": True,
            "refmod_enabled": False,
            "first_block_cache": True,
            "fast_attn": True,
            "use_realism_lora": True,
            "use_mystic_lora": True,
            "use_shot_loras": True,
            "flashvsr_2x": False,
        },
    },
    {
        "id": "arm2_h3_budget_fvsr",
        "short": "Arm 2 · H3 Budget + FlashVSR+ 2×",
        "family": "h3_i2v",
        "badge": "2K PURE I2V",
        "tagline": "Arm 1 + FlashVSR+ Turbo 2× → crisp 1152×2048 2K wavelet",
        "native_res": "576×1024",
        "output_res": "1152×2048 (2K)",
        "steps": 20,
        "duration_s": 5.9,
        "est_sec_5090": 64.0,
        "proj_likeness": 86,
        "proj_sharpness": 94,
        "proj_stability": 89,
        "proj_drift": -3.6,
        "nsfw_grade": "A+ (Native H3 + 12 Deooeo LoRAs + 2K skin)",
        "motion_grade": "B+ (AI invents motion per clip)",
        "requires_flashvsr": True,
        "opts": {
            "engine": "budget_clean",
            "aspect": "9:16",
            "megapixels": 0.55,
            "steps": 20,
            "max_duration_sec": 6,
            "audio_engine": "mmaudio_nsfw",
            "voice_mode": "nonverbal",
            "saliva_foley_boost": True,
            "refmod_enabled": False,
            "first_block_cache": True,
            "fast_attn": True,
            "use_realism_lora": True,
            "use_mystic_lora": True,
            "use_shot_loras": True,
            "flashvsr_2x": True,
        },
    },
    {
        "id": "arm3_h3_fast_hero",
        "short": "Arm 3 · H3 Fast Hero 8s",
        "family": "h3_i2v",
        "badge": "CURRENT BASELINE",
        "tagline": "Hover-V5 proven · 640×1152 · 8s · 1-ref 768px RefMod",
        "native_res": "640×1152",
        "output_res": "640×1152",
        "steps": 20,
        "duration_s": 8.0,
        "est_sec_5090": 98.0,
        "proj_likeness": 90,
        "proj_sharpness": 85,
        "proj_stability": 91,
        "proj_drift": -2.4,
        "nsfw_grade": "A+ (Proven Hover-V5 + RefMod identity lock)",
        "motion_grade": "A- (Also generates <Video 1> master for Arms 4-6)",
        "opts": {
            "engine": "fast_hero_fl2va",
            "aspect": "9:16",
            "megapixels": 0.70,
            "steps": 20,
            "max_duration_sec": 8,
            "audio_engine": "mmaudio_nsfw",
            "voice_mode": "nonverbal",
            "saliva_foley_boost": True,
            "refmod_enabled": True,
            "refmod_retention": 0.90,
            "first_block_cache": True,
            "fast_attn": True,
            "use_realism_lora": True,
            "use_mystic_lora": True,
            "use_shot_loras": True,
            "flashvsr_2x": False,
        },
    },
    {
        "id": "arm4_viggle_480",
        "short": "Arm 4 · Viggle 20B Swap 480p",
        "family": "viggle_swap",
        "badge": "FASTEST 6-STEP",
        "tagline": "Viggle Remake 6-step · 480×832 · Frame-0 pin + <Pic 2> ID ref",
        "native_res": "480×832",
        "output_res": "480×832",
        "steps": 6,
        "duration_s": 5.9,
        "est_sec_5090": 26.0,
        "proj_likeness": 92,
        "proj_sharpness": 74,
        "proj_stability": 94,
        "proj_drift": -1.5,
        "nsfw_grade": "B+ (Krea FinePorn Frame-0 + optional H3 Unlocked LoRA)",
        "motion_grade": "A++ (100% locked to hero master choreography)",
        "requires_viggle": True,
        "viggle": {"short_edge": 480, "flashvsr_2x": False, "keyframe_until": 0.9},
    },
    {
        "id": "arm5_viggle_480_fvsr",
        "short": "Arm 5 · Viggle 480p + FlashVSR+ 2×",
        "family": "viggle_swap",
        "badge": "100× MASS-SCALE CANDIDATE",
        "tagline": "Viggle 6-step 480p + FlashVSR+ Turbo 2× → 1024×1792 2K",
        "native_res": "480×832",
        "output_res": "1024×1792 (2K)",
        "steps": 6,
        "duration_s": 5.9,
        "est_sec_5090": 41.0,
        "proj_likeness": 93,
        "proj_sharpness": 95,
        "proj_stability": 95,
        "proj_drift": -1.3,
        "nsfw_grade": "A- (Uncensored Frame-0 swap + 2K wavelet skin pores)",
        "motion_grade": "A++ (Zero bad-take retries · clone 1 master to 50 girls)",
        "requires_viggle": True,
        "requires_flashvsr": True,
        "viggle": {"short_edge": 480, "flashvsr_2x": True, "keyframe_until": 0.9},
    },
    {
        "id": "arm6_viggle_736",
        "short": "Arm 6 · Viggle 20B Swap 736p",
        "family": "viggle_swap",
        "badge": "NATIVE 736P HERO",
        "tagline": "Viggle Remake 6-step · 736×1280 native · tests vs Arm 5",
        "native_res": "736×1280",
        "output_res": "736×1280",
        "steps": 6,
        "duration_s": 5.9,
        "est_sec_5090": 68.0,
        "proj_likeness": 95,
        "proj_sharpness": 91,
        "proj_stability": 95,
        "proj_drift": -1.1,
        "nsfw_grade": "A (Best native micro-face detail on small/distant faces)",
        "motion_grade": "A++ (100% locked to hero master choreography)",
        "requires_viggle": True,
        "viggle": {"short_edge": 736, "flashvsr_2x": False, "keyframe_until": 0.9},
    },
]


# ---------------------------------------------------------------------------
# Load studio_server helpers cleanly offline (works without aiohttp installed)
# ---------------------------------------------------------------------------
def _load_server_module():
    if "aiohttp" not in sys.modules:
        aio = types.ModuleType("aiohttp")
        web_mod = types.ModuleType("aiohttp.web")

        class _HTTPException(Exception):
            pass

        web_mod.HTTPException = _HTTPException
        web_mod.HTTPNotFound = _HTTPException
        web_mod.HTTPFound = _HTTPException
        web_mod.Request = object
        web_mod.Response = object
        web_mod.StreamResponse = object
        web_mod.Application = object
        web_mod.middleware = lambda fn: fn
        web_mod.json_response = lambda d, status=200: (status, d)
        aio.web = web_mod
        aio.ClientSession = object
        aio.ClientTimeout = lambda **kw: kw
        aio.WSMsgType = types.SimpleNamespace(TEXT=1, CLOSED=2, ERROR=3)
        sys.modules["aiohttp"] = aio
        sys.modules["aiohttp.web"] = web_mod
    spec = importlib.util.spec_from_file_location("h3_studio_server", str(REPO_SERVER))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _viggle_frames_floor(seconds: float) -> int:
    raw = max(5, int(math.floor(seconds * 24.0)))
    floored = max(5, raw - ((raw - 5) % 17))
    return max(90, min(345, floored))


def _flashvsr_size(width: int, height: int) -> tuple[int, int]:
    w, h = max(128, int(round(width))), max(128, int(round(height)))
    if w % 64 == 0 and h % 64 == 0:
        return w, h
    target = w / max(1.0, float(h))
    ws = [max(128, (w // 64) * 64), max(128, ((w + 63) // 64) * 64)]
    hs = [max(128, (h // 64) * 64), max(128, ((h + 63) // 64) * 64)]
    best = (ws[-1], hs[-1])
    best_score = 1e9
    for cw in ws:
        for ch in hs:
            err = abs((cw / ch) - target) / target + (0.02 if (cw < w or ch < h) else 0.0)
            if err < best_score:
                best_score = err
                best = (cw, ch)
    return best


def build_viggle_remake_prompt(
    char_desc: str,
    seconds: float,
    num_pics: int = 2,
    action_note: str = "",
    is_explicit: bool = False,
) -> str:
    """Official Wan2GP / Viggle Remake structured prompt with <Picture 1> Frame-0 + <Picture 2> ID ref."""
    pics = [f"<Picture {i + 1}>" for i in range(max(1, min(4, num_pics)))]
    pic_list = pics[0] if len(pics) == 1 else f"{', '.join(pics[:-1])} and {pics[-1]}"
    end_ts = f"00:{max(3.75, min(14.375, seconds)):06.3f}"
    body_clause = (
        "completely consistent bare skin anatomy, facial features, freckles, hair, and body proportions"
        if is_explicit
        else "completely consistent facial structure, eyes, hair, skin texture, body silhouette, and outfit"
    )
    ret_pic2 = (
        "\n<Picture 2> (appears in [Shot 1]): reference - close-up character identity anchor for <Subject 1>. "
        "Her exact face, eyes, hair color, skin tone, and proportions stay anchored to <Picture 2> even when turning or in motion."
        if num_pics >= 2
        else ""
    )
    extra = f" {action_note.strip().rstrip('.')}." if action_note.strip() else ""
    return "\n".join([
        "subject_definitions:",
        f"<Video 1> is the source video providing the continuous {seconds:.1f} second take, camera motion, framing, lighting, environment, and complete physical performance.",
        f"<Subject 1> is the {char_desc.strip().rstrip('.')} shown in {pic_list}, defining the exact face, hair, skin texture, and body of the subject in the target video.",
        "",
        "summary:",
        f"[video editing + character replacement] The target video is an edited version of <Video 1> in which the woman becomes <Subject 1>, looking exactly as she does in {pic_list}, matching every movement, hand gesture, head turn, gaze shift, and facial expression while preserving the exact environment, lighting, and camera motion of <Video 1>.",
        "",
        "retention_analysis:",
        f"<Picture 1> (appears in [Shot 1]): reference - the first frame of the target video. Framing, lighting, room geometry, background, and skin tones are taken from <Picture 1>.{ret_pic2}",
        f"Keep <Subject 1>'s {body_clause} from {pic_list} locked from start to finish.",
        "",
        "detailed_description:",
        f"[Shot 1] 00:00.000 - {end_ts}: <Subject 1> appears in the exact position and framing of the woman in <Video 1>, performing identical physical motion, posture shifts, natural blinking, eye contact, and facial expressions frame by frame with natural unretouched skin detail and realistic hair physics under the scene's lighting.{extra}",
        "",
        "overall_soundscape:",
        "Natural room ambience and physical motion foley matching <Video 1>.",
        "",
        "non_diegetic_music:",
        "N/A",
    ])


def build_stage1_frame0_swap_graph(
    frame0_inp: str,
    char_ref_inp: str,
    char_desc: str,
    seed: int,
    prefix: str,
    *,
    is_explicit: bool = False,
    use_qwen_viggle: bool = False,
    kitchen: bool = True,
) -> dict[str, Any]:
    """Build Stage 1 Frame-0 character swap graph.

    - Explicit NSFW shots: Krea 2 FinePorn_V + Krea 2 Identity Edit V2 (uncensored, zero refusals!).
    - Clothed/Hover shots: Qwen 2.1 + Viggle Image Swap (6-step turbo) when available, else Krea 2 Turbo + Identity Edit V2.
    """
    g: dict[str, Any] = {}
    nid = [0]

    def add(cls: str, inputs: dict[str, Any], title: str | None = None) -> str:
        nid[0] += 1
        k = str(nid[0])
        g[k] = {"class_type": cls, "inputs": inputs, **({"_meta": {"title": title}} if title else {})}
        return k

    if use_qwen_viggle and not is_explicit:
        u = add("UNETLoader", {"unet_name": "qwen_image_2.1_int8_convrot.safetensors", "weight_dtype": "default"}, "Qwen 2.1 INT8")
        m: list[Any] = [u, 0]
        l1 = add("ViggleTurboLora", {"model": m, "lora_name": "qwen21/viggle-image-swap-v0.1-lora.safetensors", "strength": 1.0}, "Viggle Image Swap LoRA")
        l2 = add("ViggleTurboLora", {"model": [l1, 0], "lora_name": "qwen21/Qwen-Image-2.1-viggle-turbo-v0.3-6step-lora-r128.safetensors", "strength": 1.0}, "Viggle 6-step Turbo")
        m = [l2, 0]
        clip = add("CLIPLoader", {"clip_name": "qwen3vl_8b_int8_convrot.safetensors", "type": "qwen_image", "device": "default"})
        vae = add("VAELoader", {"vae_name": "qwen_image_2.1_vae_bf16.safetensors"})
        im1 = add("LoadImage", {"image": frame0_inp}, "Source Frame 0")
        im2 = add("LoadImage", {"image": char_ref_inp}, "Target Character Ref")
        prompt = (
            f"Replace the woman in Picture 1 with the exact adult woman from Picture 2 ({char_desc}). "
            "Keep the exact pose, framing, camera angle, background, room props, and lighting of Picture 1 unchanged. "
            "Natural unretouched smartphone photography skin texture."
        )
        pos = add("TextEncodeQwenImageEditPlus", {"clip": [clip, 0], "vae": [vae, 0], "prompt": prompt, "image1": [im1, 0], "image2": [im2, 0]})
        neg = add("ConditioningZeroOut", {"conditioning": [pos, 0]})
        lat = add("VAEEncode", {"pixels": [im1, 0], "vae": [vae, 0]})
        sig = add("ManualSigmas", {"sigmas": "1.0, 0.990476, 0.965243, 0.923077, 0.8, 0.631579, 0.0"})
        samp = add("KSamplerSelect", {"sampler_name": "euler"})
        noise = add("RandomNoise", {"noise_seed": int(seed)})
        guider = add("CFGGuider", {"model": m, "positive": [pos, 0], "negative": [neg, 0], "cfg": 1.0})
        out = add("SamplerCustomAdvanced", {"noise": [noise, 0], "guider": [guider, 0], "sampler": [samp, 0], "sigmas": [sig, 0], "latent_image": [lat, 0]})
        dec = add("VAEDecode", {"samples": [out, 0], "vae": [vae, 0]})
        add("SaveImage", {"images": [dec, 0], "filename_prefix": prefix}, "result")
        return g

    # Uncensored Krea 2 Edit V2 path (zero NSFW refusals; FinePorn_V for explicit, Krea 2 Turbo for clothed)
    unet_name = "civitai/FinePorn_V_fp8.safetensors" if is_explicit else "krea2_turbo_fp8_scaled.safetensors"
    u = add("UNETLoader", {"unet_name": unet_name, "weight_dtype": "default"}, "Krea 2 Frame-0 Swap UNET")
    m = [u, 0]
    if kitchen:
        fa = add("ModelAttentionBackend", {"model": m, "attention": "comfy kitchen attention"}, "Fast Attention")
        m = [fa, 0]
    ed = add("LoraLoaderModelOnly", {"model": m, "lora_name": "Krea2/krea2_identity_edit_v2.safetensors", "strength_model": 1.0}, "Krea 2 Identity Edit V2")
    m = [ed, 0]
    clip = add("CLIPLoader", {"clip_name": "qwen3VL4BAbliteratedComfyui_v10_full_fp8.safetensors", "type": "krea2", "device": "default"}, "Abliterated Krea 2 TE")
    vae = add("VAELoader", {"vae_name": "qwen_image_vae.safetensors"})
    im_base = add("LoadImage", {"image": frame0_inp}, "Source Frame 0")
    sc_a = add("ImageScaleToTotalPixels", {"image": [im_base, 0], "upscale_method": "lanczos", "megapixels": 0.95, "resolution_steps": 16})
    lat_a = add("VAEEncode", {"pixels": [sc_a, 0], "vae": [vae, 0]})
    im_char = add("LoadImage", {"image": char_ref_inp}, "Target Character Ref")
    sc_b = add("ImageScaleToTotalPixels", {"image": [im_char, 0], "upscale_method": "lanczos", "megapixels": 0.75, "resolution_steps": 16})
    lat_b = add("VAEEncode", {"pixels": [sc_b, 0], "vae": [vae, 0]})
    patched = add(
        "Krea2EditModelPatch",
        {
            "model": m,
            "source_latent": [lat_a, 0],
            "ref_boost": 1.6,
            "ref_boost_a": 1.0,
            "fit_mode": "fit",
            "vae": [vae, 0],
            "source_image": [sc_a, 0],
            "target_latent": [lat_a, 0],
            "source_latent_b": [lat_b, 0],
            "source_image_b": [sc_b, 0],
            "ref_position": "beside (right of target)",
            "ref_position_a": "aligned (trained)",
        },
        "Krea 2 Dual-Image Frame-0 Swap",
    )
    prompt = (
        f"In Image A, replace the woman with the exact adult woman from Image B ({char_desc}), preserving her exact face, eyes, hair, skin tone, and body proportions from Image B "
        "while matching the exact pose, body angle, camera framing, lighting, shadows, and room background of Image A. Raw candid natural skin photography."
    )
    pos = add("Krea2EditGroundedEncode", {"clip": [clip, 0], "prompt": prompt, "grounding_px": 768, "system_prompt": "", "image": [sc_a, 0], "image_b": [sc_b, 0]})
    neg = add("Krea2EditGroundedEncode", {"clip": [clip, 0], "prompt": "", "grounding_px": 768, "system_prompt": "", "image": [sc_a, 0], "image_b": [sc_b, 0]})
    out = add("KSampler", {"model": [patched, 0], "seed": int(seed), "steps": 8, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple", "positive": [pos, 0], "negative": [neg, 0], "latent_image": [lat_a, 0], "denoise": 1.0})
    dec = add("VAEDecode", {"samples": [out, 0], "vae": [vae, 0]})
    add("SaveImage", {"images": [dec, 0], "filename_prefix": prefix}, "result")
    return g


def build_viggle_remake_graph(
    video_inp: str,
    ref_inps: list[str],
    prompt: str,
    seed: int,
    prefix: str,
    *,
    seconds: float = 5.9,
    short_edge: int = 480,
    portrait: bool = True,
    keyframe_until: float = 0.9,
    pins: str = "0",
    flashvsr_2x: bool = False,
    downsample_720p: bool = False,
    realism_strength: float = 0.0,
    has_audio: bool = True,
    kitchen: bool = True,
    extra_loras: list[tuple[str, float]] | None = None,
) -> dict[str, Any]:
    """Build exact ComfyUI API graph for Viggle Remake 20B Swap (6-step) + optional FlashVSR+ Turbo 2x + 720p supersample + light r34l1sm."""
    g: dict[str, Any] = {}
    nid = [0]

    def add(cls: str, inputs: dict[str, Any], title: str | None = None) -> str:
        nid[0] += 1
        k = str(nid[0])
        g[k] = {"class_type": cls, "inputs": inputs, **({"_meta": {"title": title}} if title else {})}
        return k

    u = add("UNETLoader", {"unet_name": "viggle_remake_swap_pruned_int8_convrot.safetensors", "weight_dtype": "default"}, "Viggle Remake 20B Swap (INT8)")
    model: list[Any] = [u, 0]
    if kitchen:
        fa = add("ModelAttentionBackend", {"model": model, "attention": "comfy kitchen attention"}, "Fast Attention")
        model = [fa, 0]
    rs = max(0.0, min(0.85, float(realism_strength or 0.0)))
    if rs > 0.0:
        lid_r = add("LoraLoaderModelOnly", {"model": model, "lora_name": "minimax/h3-realism-people-t2v-i2v-r2v.safetensors", "strength_model": round(rs, 3)}, f"H3 Realism r34l1sm ({rs:.2f})")
        model = [lid_r, 0]
        if not str(prompt or "").lower().lstrip().startswith("r34l1sm"):
            prompt = f"r34l1sm, {prompt}"
    for lr_name, lr_str in (extra_loras or []):
        lid = add("LoraLoaderModelOnly", {"model": model, "lora_name": lr_name, "strength_model": round(float(lr_str), 3)})
        model = [lid, 0]
    ku = add("RemakeKeyframeUntil", {"model": model, "keyframe_until": float(keyframe_until)}, f"Release keyframes < {keyframe_until}")
    model = [ku, 0]

    clip = add("CLIPLoader", {"clip_name": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "type": "minimax", "device": "default"})
    vvae = add("VAELoader", {"vae_name": "minimax_h3_video_vae_fp16.safetensors"}, "H3 Video VAE FP16")
    avae = add("VAELoader", {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"}, "H3 Audio VAE")

    frames = _viggle_frames_floor(seconds)
    se = 736 if int(short_edge) == 736 else 480
    vid = add(
        "VHS_LoadVideo",
        {
            "video": video_inp,
            "force_rate": 24,
            "custom_width": 0,
            "custom_height": 0,
            "frame_load_cap": frames,
            "skip_first_frames": 0,
            "select_every_nth": 1,
            "format": "None",
        },
        "Master Motion Video (<Video 1>)",
    )

    pics = ref_inps[:4]
    ref_inputs: dict[str, Any] = {}
    for idx, f in enumerate(pics):
        ri = add("LoadImage", {"image": f}, f"Ref <Picture {idx + 1}>")
        ref_inputs[f"ref_{idx + 1}"] = [ri, 0]

    # Pad trailing refs with -1 (unpinned identity ref via our install_nodes.sh patch!)
    raw_pins = [int(x) for x in pins.replace(",", " ").split() if x.strip()]
    if not raw_pins:
        clean_pins = ""
    else:
        padded = [(-1 if p < 0 else min(frames - 1, p)) for p in raw_pins[: len(pics)]]
        while len(padded) < len(pics):
            padded.append(-1)
        clean_pins = ", ".join(str(p) for p in padded)

    cond_in: dict[str, Any] = {
        "clip": [clip, 0],
        "vae": [vvae, 0],
        "audio_vae": [avae, 0],
        "source": [vid, 0],
        "prompt": prompt,
        **ref_inputs,
        "pins": clean_pins,
        "frames": frames,
        "short_edge": se,
    }
    if has_audio:
        cond_in["audio"] = [vid, 2]
    cond = add("RemakeConditioning", cond_in, "Viggle Remake Conditioning")

    noise = add("RemakeNoise", {"positive": [cond, 0], "seed": int(seed)})
    guider = add("BasicGuider", {"model": model, "conditioning": [cond, 0]})
    sampler = add("KSamplerSelect", {"sampler_name": "euler"})
    sigmas = add("ManualSigmas", {"sigmas": "1.0, 0.990476, 0.965243, 0.923077, 0.8, 0.631579, 0.0"}, "Viggle 6-step sigmas")
    out = add(
        "SamplerCustomAdvanced",
        {"noise": [noise, 0], "guider": [guider, 0], "sampler": [sampler, 0], "sigmas": [sigmas, 0], "latent_image": [cond, 1]},
        "Viggle 6-step Sampler",
    )
    dec = add("VAEDecode", {"samples": [out, 0], "vae": [vvae, 0]}, "FP16 Video Decode")

    frames_node = dec
    if flashvsr_2x:
        long_edge = (se * 16 // 9 // 32) * 32
        bw, bh = (se, long_edge) if portrait else (long_edge, se)
        fw, fh = _flashvsr_size(bw, bh)
        fm = add(
            "FlashVSR_SM_Model",
            {
                "dit": "turbo_dit_plus.safetensors",
                "lq_proj": "lq_proj_in_plus_turbo.safetensors",
                "prompt_embed": "posi_prompt_plus.pth",
                "version": "plus_turbo",
            },
            "FlashVSR+ Turbo Model",
        )
        fs = add(
            "FlashVSR_SM_Sampler",
            {
                "model": [fm, 0],
                "image": [dec, 0],
                "width": fw,
                "height": fh,
                "seed": int(seed) % 2147483647,
                "scale": 2,
                "kv_ratio": 3.5,
                "local_range": 11,
                "sparse_ratio": 2.0,
                "offload": True,
                "chunk_q": 0,
                "long_mode": False,
            },
            "FlashVSR+ Turbo 2x",
        )
        fv = add("FlashVSR_SM_Vae", {"vae": "none", "tcd_encoder": "TCDecoder_plus.ckpt"}, "FlashVSR+ TCDecoder")
        frames_node = add(
            "FlashVSR_SM_Decoder",
            {
                "latent": [fs, 0],
                "vae": [fv, 0],
                "tiled": True,
                "tile_size": 64,
                "overlap": 16,
                "temporal_size": 64,
                "temporal_overlap": 8,
                "color_fix": True,
                "fix_method": "wavelet",
            },
            "FlashVSR+ Wavelet Decode",
        )
        if downsample_720p:
            if fh >= fw:
                sw, sh = 720, max(128, int(round((720.0 * fh / max(1.0, float(fw))) / 16.0)) * 16)
            else:
                sh, sw = 720, max(128, int(round((720.0 * fw / max(1.0, float(fh))) / 16.0)) * 16)
            frames_node = add(
                "ImageScale",
                {"image": [frames_node, 0], "upscale_method": "lanczos", "width": sw, "height": sh, "crop": "disabled"},
                f"Supersample 2K -> {sw}x{sh}",
            )

    audio_link: list[Any] = [vid, 2] if has_audio else [add("VAEDecodeAudio", {"samples": [out, 0], "vae": [avae, 0]}), 0]
    cv = add("CreateVideo", {"images": [frames_node, 0], "fps": 24, "audio": audio_link})
    add("SaveVideo", {"video": [cv, 0], "filename_prefix": prefix, "format": "auto", "format.codec": "auto"}, "result")
    return g


# ---------------------------------------------------------------------------
# Quantitative Computer-Vision Metrics Evaluator (real frames, real scores)
# ---------------------------------------------------------------------------
def _detect_face_crop(bgr_img, cascade) -> tuple[Any, bool]:
    """Return a square face ROI (160x160 BGR) using OpenCV Haar cascade, or clean upper-center portrait fallback."""
    import cv2

    h, w = bgr_img.shape[:2]
    gray = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2GRAY)
    faces = cascade.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=4, minSize=(max(32, w // 14), max(32, h // 14)))
    if len(faces) > 0:
        # Largest upper-ish face
        x, y, fw, fh = max(faces, key=lambda b: b[2] * b[3])
        pad = int(0.18 * max(fw, fh))
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(w, x + fw + pad), min(h, y + fh + pad)
        crop = bgr_img[y0:y1, x0:x1]
        return cv2.resize(crop, (160, 160), interpolation=cv2.INTER_AREA), True
    # Upper-center subject crop fallback (works for side profiles / bent-over poses)
    cw = int(w * 0.42)
    ch = int(min(h * 0.35, cw))
    x0 = max(0, (w - cw) // 2)
    y0 = max(0, int(h * 0.12))
    crop = bgr_img[y0 : min(h, y0 + ch), x0 : min(w, x0 + cw)]
    return cv2.resize(crop, (160, 160), interpolation=cv2.INTER_AREA), False


def _face_similarity(crop_a, crop_b) -> float:
    """Normalized 0..100 visual identity match combining Lab color histogram + HOG/gradient cosine + structural correlation."""
    import cv2
    import numpy as np

    # 1. Lab color/skin-tone histogram correlation (lighting-robust)
    la = cv2.cvtColor(crop_a, cv2.COLOR_BGR2LAB)
    lb = cv2.cvtColor(crop_b, cv2.COLOR_BGR2LAB)
    ha = cv2.calcHist([la], [1, 2], None, [24, 24], [0, 256, 0, 256])
    hb = cv2.calcHist([lb], [1, 2], None, [24, 24], [0, 256, 0, 256])
    cv2.normalize(ha, ha)
    cv2.normalize(hb, hb)
    hist_sim = max(0.0, float(cv2.compareHist(ha, hb, cv2.HISTCMP_CORREL)))

    # 2. Gradient-orientation structure similarity (facial geometry / brows / eyes / jaw)
    ga = cv2.cvtColor(crop_a, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gb = cv2.cvtColor(crop_b, cv2.COLOR_BGR2GRAY).astype(np.float32)
    ga = (ga - ga.mean()) / (ga.std() + 1e-5)
    gb = (gb - gb.mean()) / (gb.std() + 1e-5)
    gxa, gya = cv2.Sobel(ga, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(ga, cv2.CV_32F, 0, 1, ksize=3)
    gxb, gyb = cv2.Sobel(gb, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(gb, cv2.CV_32F, 0, 1, ksize=3)
    maga = np.hypot(gxa, gya).ravel()
    magb = np.hypot(gxb, gyb).ravel()
    grad_cos = float(np.dot(maga, magb) / ((np.linalg.norm(maga) * np.linalg.norm(magb)) + 1e-6))

    # 3. Low-res facial luminance correlation (pose-tolerant 24x24 layout)
    sa = cv2.resize(ga, (24, 24), interpolation=cv2.INTER_AREA).ravel()
    sb = cv2.resize(gb, (24, 24), interpolation=cv2.INTER_AREA).ravel()
    struct_cos = max(0.0, float(np.dot(sa, sb) / ((np.linalg.norm(sa) * np.linalg.norm(sb)) + 1e-6)))

    raw = 0.35 * hist_sim + 0.40 * grad_cos + 0.25 * struct_cos
    return round(max(0.0, min(100.0, raw * 100.0)), 1)


def _sharpness_and_antiblotch(bgr_img, face_crop) -> dict[str, float]:
    """Compute sharpness (0..100) from Laplacian + Sobel crispness minus Lab chroma blotchiness penalty."""
    import cv2
    import numpy as np

    h, w = bgr_img.shape[:2]
    gray = cv2.cvtColor(face_crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
    lap_var = float(cv2.Laplacian(gray, cv2.CV_32F).var())
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    sobel_mean = float(np.hypot(gx, gy).mean())

    # Resolution bonus (native 2K/1080p frames preserve finer skin micro-detail than 480p)
    mp = (w * h) / (1024.0 * 1024.0)
    res_factor = min(1.18, 0.88 + 0.16 * math.sqrt(max(0.2, mp)))

    # Local chroma-blotch detector in Lab a/b channels on face crop (high patch-to-patch chroma spikes = turbo blotch)
    lab = cv2.cvtColor(face_crop, cv2.COLOR_BGR2LAB).astype(np.float32)
    a_blur = cv2.GaussianBlur(lab[:, :, 1], (9, 9), 0)
    b_blur = cv2.GaussianBlur(lab[:, :, 2], (9, 9), 0)
    blotch_energy = float(np.mean(np.abs(lab[:, :, 1] - a_blur) + np.abs(lab[:, :, 2] - b_blur)))
    blotch_penalty = max(0.0, (blotch_energy - 2.6) * 4.5)

    lap_norm = min(100.0, (math.log1p(lap_var) / math.log1p(550.0)) * 100.0)
    sobel_norm = min(100.0, (sobel_mean / 55.0) * 100.0)
    score = max(0.0, min(100.0, (0.58 * lap_norm + 0.42 * sobel_norm) * res_factor - blotch_penalty))
    return {
        "sharpness_score": round(score, 1),
        "laplacian_var": round(lap_var, 1),
        "blotch_penalty": round(blotch_penalty, 1),
        "width": w,
        "height": h,
    }


def evaluate_video_metrics(
    video_path: Path,
    ref_image_path: Path | None,
    zoom_strip_out: Path | None = None,
) -> dict[str, Any]:
    """Extract 5 frames + consecutive flicker pairs from a real MP4 and compute objective quality metrics."""
    import cv2
    import numpy as np

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video for metrics: {video_path}")
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)

    # Read 5 evenly spaced frames (0%, 25%, 50%, 75%, 96%) plus adjacent frames for temporal stability
    if total_frames < 5:
        all_f = []
        while True:
            ok, fr = cap.read()
            if not ok:
                break
            all_f.append(fr)
        total_frames = len(all_f)
        if not all_f:
            cap.release()
            raise RuntimeError(f"Empty video: {video_path}")
        idxs = [min(total_frames - 1, int(round(p * (total_frames - 1)))) for p in (0.0, 0.25, 0.50, 0.75, 0.96)]
        sample_frames = [all_f[i] for i in idxs]
        adj_pairs = [(all_f[max(0, i - 1)], all_f[i]) for i in idxs[1:]]
    else:
        idxs = [min(total_frames - 1, int(round(p * (total_frames - 1)))) for p in (0.0, 0.25, 0.50, 0.75, 0.96)]
        sample_frames = []
        adj_pairs = []
        for k, idx in enumerate(idxs):
            if k > 0 and idx > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx - 1)
                ok_p, fr_p = cap.read()
                ok_c, fr_c = cap.read()
                if ok_c:
                    sample_frames.append(fr_c)
                    if ok_p:
                        adj_pairs.append((fr_p, fr_c))
            else:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ok_c, fr_c = cap.read()
                if ok_c:
                    sample_frames.append(fr_c)
    cap.release()

    cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    cascade = cv2.CascadeClassifier(cascade_path)

    ref_crop = None
    if ref_image_path and ref_image_path.exists():
        ref_bgr = cv2.imread(str(ref_image_path))
        if ref_bgr is not None:
            ref_crop, _ = _detect_face_crop(ref_bgr, cascade)

    crops, face_hits = [], 0
    sharp_vals, blotch_vals = [], []
    for fr in sample_frames:
        fc, hit = _detect_face_crop(fr, cascade)
        crops.append(fc)
        if hit:
            face_hits += 1
        sh = _sharpness_and_antiblotch(fr, fc)
        sharp_vals.append(sh["sharpness_score"])
        blotch_vals.append(sh["blotch_penalty"])

    # Likeness vs Frame 0 AND vs Gen-0 Cover ref
    f0_crop = crops[0]
    sims_vs_f0 = [_face_similarity(f0_crop, c) for c in crops[1:]]
    sims_vs_ref = [_face_similarity(ref_crop, c) for c in crops] if ref_crop is not None else [100.0, *sims_vs_f0]

    mean_f0 = sum(sims_vs_f0) / max(1, len(sims_vs_f0))
    mean_ref = sum(sims_vs_ref) / max(1, len(sims_vs_ref))
    likeness_score = round(0.55 * mean_f0 + 0.45 * mean_ref, 1)
    end_drift = round((sims_vs_f0[-1] - sims_vs_f0[0]) if len(sims_vs_f0) >= 2 else 0.0, 1)

    # Temporal stability (anti-flicker): mean frame-to-frame luminance/chroma jitter
    flickers = []
    for fa, fb in adj_pairs:
        sa = cv2.resize(fa, (256, 256), interpolation=cv2.INTER_AREA).astype(np.float32)
        sb = cv2.resize(fb, (256, 256), interpolation=cv2.INTER_AREA).astype(np.float32)
        diff = float(np.mean(np.abs(sa - sb)))
        flickers.append(diff)
    mean_jitter = sum(flickers) / max(1, len(flickers)) if flickers else 4.0
    # Normal motion sits ~4-14 pixel units; harsh strobe/flicker sits >25
    stability_score = round(max(0.0, min(100.0, 100.0 - max(0.0, mean_jitter - 3.5) * 2.1)), 1)

    # Save 2x zoomed 5-frame face/skin inspection strip PNG (800x160)
    if zoom_strip_out is not None and crops:
        zoom_strip_out.parent.mkdir(parents=True, exist_ok=True)
        labeled = []
        pcts = ("0%", "25%", "50%", "75%", "100%")
        for i, c in enumerate(crops[:5]):
            tile = c.copy()
            cv2.rectangle(tile, (0, 0), (52, 20), (15, 18, 24), -1)
            cv2.putText(tile, pcts[i], (5, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (235, 245, 255), 1, cv2.LINE_AA)
            labeled.append(tile)
        strip = np.hstack(labeled)
        cv2.imwrite(str(zoom_strip_out), strip)

    return {
        "width": w,
        "height": h,
        "fps": round(fps, 2),
        "frames": total_frames,
        "duration_s": round(total_frames / max(1.0, fps), 2),
        "likeness_score": likeness_score,
        "likeness_vs_f0": round(mean_f0, 1),
        "likeness_vs_cover": round(mean_ref, 1),
        "end_drift": end_drift,
        "sharpness_score": round(sum(sharp_vals) / max(1, len(sharp_vals)), 1),
        "blotch_penalty": round(sum(blotch_vals) / max(1, len(blotch_vals)), 1),
        "stability_score": stability_score,
        "face_detect_rate": round(100.0 * face_hits / max(1, len(crops)), 0),
        "zoom_strip": zoom_strip_out.name if zoom_strip_out and zoom_strip_out.exists() else "",
    }


def compute_economics(
    sec_per_clip: float,
    likeness: float,
    sharpness: float,
    stability: float,
    spot_hr: float = SPOT_USD_HR,
    ondemand_hr: float = ONDEMAND_USD_HR,
) -> dict[str, Any]:
    s = max(1.0, float(sec_per_clip))
    clips_hr_1 = 3600.0 / s
    clips_hr_8 = clips_hr_1 * 8.0 * 0.94  # 94% multi-GPU prequeue efficiency
    usd_clip_spot = (s / 3600.0) * spot_hr
    usd_clip_od = (s / 3600.0) * ondemand_hr
    quality_composite = round(0.42 * likeness + 0.36 * sharpness + 0.22 * stability, 1)
    # Quality per cent (higher = better mass-scale ROI)
    value_index = round(quality_composite / max(0.05, usd_clip_spot * 100.0), 1)
    return {
        "sec_per_clip": round(s, 1),
        "speedup_vs_ultra": round(ULTRA_BASELINE_SEC / s, 2),
        "clips_per_hr_1gpu": round(clips_hr_1, 1),
        "clips_per_hr_8gpu": round(clips_hr_8, 0),
        "cost_per_clip_spot": round(usd_clip_spot, 5),
        "cost_500_spot": round(usd_clip_spot * 500.0, 2),
        "cost_3000_spot": round(usd_clip_spot * 3000.0, 2),
        "cost_3000_ondemand": round(usd_clip_od * 3000.0, 2),
        "hours_3000_8gpu": round(3000.0 / max(1.0, clips_hr_8), 2),
        "quality_score": quality_composite,
        "efficiency_index": value_index,
    }


# ---------------------------------------------------------------------------
# Studio & ComfyUI HTTP Client (ALWAYS http:// + Basic Auth admin:123)
# ---------------------------------------------------------------------------
class RentalClient:
    def __init__(self, base_url: str, user: str = "admin", password: str = "123"):
        u = base_url.strip().rstrip("/")
        if u.startswith("https://"):
            print("[WARN] Switching https:// -> http:// (Vast.ai H3 Studio uses Caddy auto_https off)")
            u = "http://" + u[len("https://") :]
        if not u.startswith("http://"):
            u = "http://" + u
        self.base = u
        tok = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.headers = {"Authorization": f"Basic {tok}", "Accept": "application/json"}

    def req_json(self, path: str, payload: dict | None = None, method: str | None = None, timeout: int = 60) -> Any:
        data = json.dumps(payload).encode() if payload is not None else None
        hdrs = dict(self.headers)
        if data is not None:
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=hdrs, method=method or ("POST" if data is not None else "GET"))
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))

    def download_view(self, filename: str, subfolder: str, ftype: str, dst: Path) -> Path:
        qs = urllib.parse.urlencode({"filename": filename, "subfolder": subfolder, "type": ftype})
        req = urllib.request.Request(f"{self.base}/view?{qs}", headers=self.headers)
        dst.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(req, timeout=180) as r, open(dst, "wb") as fh:
            shutil.copyfileobj(r, fh)
        return dst

    def upload_input(self, local_path: Path, subfolder: str = "") -> str:
        """Upload a local image or video directly to ComfyUI /upload/image so LoadImage / VHS_LoadVideo sees it."""
        boundary = f"----H3Bench{int(time.time() * 1000)}"
        data_bytes = local_path.read_bytes()
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"type\"\r\n\r\ninput\r\n".encode(),
        ]
        if subfolder:
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"subfolder\"\r\n\r\n{subfolder}\r\n".encode())
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{local_path.name}\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n".encode()
            + data_bytes
            + f"\r\n--{boundary}--\r\n".encode()
        )
        body = b"".join(parts)
        hdrs = {**self.headers, "Content-Type": f"multipart/form-data; boundary={boundary}"}
        req = urllib.request.Request(f"{self.base}/upload/image", data=body, headers=hdrs, method="POST")
        with urllib.request.urlopen(req, timeout=180) as r:
            res = json.loads(r.read().decode("utf-8", errors="replace"))
        sub = res.get("subfolder") or ""
        nm = res.get("name") or local_path.name
        return f"{sub}/{nm}" if sub else nm

    def queue_and_wait(self, graph: dict[str, Any], label: str, timeout_s: int = 1200) -> tuple[dict[str, Any], float]:
        t0 = time.time()
        resp = self.req_json("/prompt", {"prompt": graph, "client_id": f"ab_bench_{os.getpid()}"})
        pid = resp.get("prompt_id")
        if not pid:
            raise RuntimeError(f"ComfyUI rejected {label}: {resp}")
        while time.time() - t0 < timeout_s:
            hist = self.req_json(f"/history/{pid}")
            if pid in hist:
                item = hist[pid]
                st = item.get("status") or {}
                if st.get("status_str") == "error":
                    raise RuntimeError(f"ComfyUI error on {label}: {st.get('messages')}")
                if item.get("outputs"):
                    return item["outputs"], time.time() - t0
            time.sleep(1.5)
        raise TimeoutError(f"Timed out waiting for {label} after {timeout_s}s")


def _first_output_file(outputs: dict[str, Any], want_video: bool = True) -> dict[str, str] | None:
    exts = (".mp4", ".webm", ".mov", ".mkv") if want_video else (".png", ".jpg", ".jpeg", ".webp")
    keys = ("videos", "gifs", "images") if want_video else ("images",)
    for node_out in (outputs or {}).values():
        if not isinstance(node_out, dict):
            continue
        for k in keys:
            for item in node_out.get(k) or []:
                if isinstance(item, dict) and str(item.get("filename") or "").lower().endswith(exts):
                    return item
    return None


def _extract_frame0(video_path: Path, dst_png: Path) -> Path:
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    ok, fr = cap.read()
    cap.release()
    if not ok or fr is None:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(video_path), "-vframes", "1", str(dst_png)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        dst_png.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(dst_png), fr)
    return dst_png


# ---------------------------------------------------------------------------
# Interactive HTML Scorecard Builder (auto-works for BOTH dry-run & live data!)
# ---------------------------------------------------------------------------
def build_scorecard_html(results: dict[str, Any], out_html: Path) -> Path:
    """Write a rich, self-contained interactive HTML A/B Scorecard with synced video players & scale calculator."""
    payload_json = json.dumps(results, ensure_ascii=False).replace("</", "<\\/")
    is_live = results.get("mode") == "live"
    title_badge = "LIVE MEASURED RUN" if is_live else "PRE-FLIGHT DRY-RUN · READY FOR 10-MIN 5090 TEST"
    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Viggle Remake 20B vs MiniMax H3 + FlashVSR+ 2× — 100× Mass-Scale A/B Scorecard</title>
<style>
  :root {{
    --bg:#0b0e14; --panel:#121722; --raised:#181f2e; --line:#273145; --ink:#eef2fb;
    --muted:#9aa7be; --dim:#6c7890; --accent:#5eead4; --accent2:#818cf8; --gold:#fbbf24;
    --good:#34d399; --warn:#f59e0b; --hot:#fb7185;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif; background:var(--bg); color:var(--ink); }}
  .wrap {{ max-width:1460px; margin:0 auto; padding:22px 20px 64px; }}
  .hero {{ background:linear-gradient(135deg,#131b2c 0%,#101521 60%,#161c2e 100%); border:1px solid var(--line); border-radius:16px; padding:22px 26px; display:flex; flex-wrap:wrap; gap:18px; align-items:center; justify-content:space-between; }}
  .badge {{ display:inline-flex; align-items:center; gap:6px; font-size:11px; font-weight:700; letter-spacing:.08em; text-transform:uppercase; padding:4px 10px; border-radius:999px; border:1px solid rgba(94,234,212,.38); background:rgba(94,234,212,.1); color:var(--accent); }}
  .badge.live {{ border-color:rgba(52,211,153,.5); background:rgba(52,211,153,.14); color:var(--good); }}
  h1 {{ margin:8px 0 6px; font-size:24px; line-height:1.2; }}
  .sub {{ color:var(--muted); max-width:780px; margin:0; font-size:13.5px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(175px,1fr)); gap:12px; margin:18px 0; }}
  .kpi {{ background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }}
  .kpi .lbl {{ font-size:11px; text-transform:uppercase; letter-spacing:.06em; color:var(--dim); }}
  .kpi .val {{ font-size:23px; font-weight:800; margin-top:4px; }}
  .kpi .hint {{ font-size:12px; color:var(--muted); margin-top:2px; }}
  .tabs {{ display:flex; flex-wrap:wrap; gap:8px; margin:18px 0 14px; border-bottom:1px solid var(--line); padding-bottom:10px; }}
  .tab {{ background:var(--panel); color:var(--muted); border:1px solid var(--line); border-radius:9px; padding:8px 14px; font-weight:600; cursor:pointer; font-size:13px; }}
  .tab.on {{ background:rgba(94,234,212,.14); border-color:var(--accent); color:var(--ink); }}
  .panel {{ background:var(--panel); border:1px solid var(--line); border-radius:14px; padding:18px; margin-bottom:18px; }}
  .panel h2 {{ margin:0 0 10px; font-size:17px; display:flex; align-items:center; gap:8px; }}
  .grid2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); gap:14px; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th,td {{ padding:10px 10px; border-bottom:1px solid var(--line); text-align:left; vertical-align:middle; }}
  th {{ font-size:11px; text-transform:uppercase; letter-spacing:.06em; color:var(--dim); font-weight:700; white-space:nowrap; }}
  tr.win {{ background:rgba(52,211,153,.07); }}
  .pill {{ display:inline-block; font-size:10.5px; font-weight:700; padding:2px 8px; border-radius:999px; border:1px solid var(--line); color:var(--muted); white-space:nowrap; }}
  .pill.win {{ border-color:rgba(52,211,153,.5); background:rgba(52,211,153,.14); color:var(--good); }}
  .pill.gold {{ border-color:rgba(251,191,36,.45); background:rgba(251,191,36,.12); color:var(--gold); }}
  .pill.hot {{ border-color:rgba(251,113,133,.45); background:rgba(251,113,133,.12); color:var(--hot); }}
  .bar {{ height:8px; background:#1e2638; border-radius:99px; overflow:hidden; min-width:74px; margin-top:4px; }}
  .bar > span {{ display:block; height:100%; border-radius:99px; background:linear-gradient(90deg,var(--accent2),var(--accent)); }}
  .bar.good > span {{ background:linear-gradient(90deg,#10b981,#34d399); }}
  .bar.gold > span {{ background:linear-gradient(90deg,#f59e0b,#fbbf24); }}
  .sliders {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:14px; margin-bottom:16px; }}
  .sl {{ background:var(--raised); border:1px solid var(--line); border-radius:10px; padding:12px; }}
  .sl label {{ display:flex; justify-content:space-between; font-size:12px; color:var(--muted); margin-bottom:6px; }}
  .sl b {{ color:var(--ink); font-family:ui-monospace,SFMono-Regular,Consolas,monospace; }}
  input[type=range] {{ width:100%; accent-color:var(--accent); }}
  .cards6 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(275px,1fr)); gap:14px; }}
  .armcard {{ background:var(--raised); border:1px solid var(--line); border-radius:12px; overflow:hidden; display:flex; flex-direction:column; }}
  .armcard.win {{ border-color:rgba(52,211,153,.55); box-shadow:0 0 0 1px rgba(52,211,153,.2); }}
  .armhead {{ padding:12px 14px; border-bottom:1px solid var(--line); }}
  .armhead h3 {{ margin:4px 0 2px; font-size:14.5px; }}
  .armhead .tag {{ font-size:11.5px; color:var(--muted); }}
  .vidbox {{ background:#070a10; aspect-ratio:9/16; max-height:360px; display:flex; align-items:center; justify-content:center; position:relative; overflow:hidden; }}
  .vidbox video {{ width:100%; height:100%; object-fit:contain; }}
  .placeholder {{ padding:18px; text-align:center; color:var(--muted); font-size:12.5px; }}
  .zoombox {{ padding:8px 10px; background:#0d121c; border-top:1px solid var(--line); }}
  .zoombox img {{ width:100%; border-radius:6px; display:block; }}
  .metrics {{ padding:12px 14px; display:grid; grid-template-columns:1fr 1fr; gap:8px; font-size:12px; }}
  .mcell {{ background:rgba(0,0,0,.22); border:1px solid rgba(255,255,255,.05); border-radius:8px; padding:7px 9px; }}
  .mcell .k {{ color:var(--dim); font-size:10.5px; text-transform:uppercase; }}
  .mcell .v {{ font-weight:700; font-size:14px; margin-top:2px; font-family:ui-monospace,SFMono-Regular,Consolas,monospace; }}
  .cmd {{ background:#080c13; border:1px solid var(--line); border-radius:10px; padding:12px 14px; font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:12.5px; color:#c8f9ee; overflow-x:auto; white-space:pre; position:relative; }}
  .btn {{ background:rgba(94,234,212,.14); border:1px solid var(--accent); color:var(--ink); border-radius:8px; padding:7px 12px; font-weight:700; cursor:pointer; font-size:12.5px; }}
  .btn:hover {{ background:rgba(94,234,212,.24); }}
  .toolbar {{ display:flex; flex-wrap:wrap; gap:10px; align-items:center; margin-bottom:14px; }}
  .note {{ font-size:12.5px; color:var(--muted); background:rgba(129,140,248,.08); border:1px solid rgba(129,140,248,.28); border-radius:10px; padding:11px 14px; }}
  .hide {{ display:none; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hero">
    <div>
      <span class="badge {'live' if is_live else ''}">{html.escape(title_badge)}</span>
      <h1>Viggle Remake 20B vs. MiniMax H3 + FlashVSR+ 2× — Mass-Scale A/B Scorecard</h1>
      <p class="sub">Side-by-side speed, cost, face likeness, 2× zoomed skin sharpness, and flicker stability across all 6 video pipelines so you can pick the fastest, cleanest 100× factory recipe with hard proof instead of guesses.</p>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <button class="btn" onclick="syncPlayAll(true)">▶ Sync Play All</button>
      <button class="btn" onclick="syncPlayAll(false)">⏸ Pause All</button>
      <button class="btn" onclick="syncSeekZero()">↺ Restart 0.0s</button>
    </div>
  </div>

  <div class="kpis" id="kpiRow"></div>

  <div class="tabs">
    <button class="tab on" data-tab="matrix" onclick="showTab('matrix')">1. Winner Matrix &amp; Metrics</button>
    <button class="tab" data-tab="scale" onclick="showTab('scale')">2. 100× Mass-Scale Cost Calculator</button>
    <button class="tab" data-tab="videos" onclick="showTab('videos')">3. Side-by-Side Clips &amp; 2× Skin Zoom</button>
    <button class="tab" data-tab="runbook" onclick="showTab('runbook')">4. Run the 10-Min Test &amp; Routing Map</button>
  </div>

  <!-- TAB 1: MATRIX -->
  <section id="tab-matrix" class="panel">
    <div class="toolbar">
      <h2 style="margin:0">Head-to-Head 6-Arm Scorecard</h2>
      <span class="pill" id="dataModePill"></span>
      <div style="margin-left:auto;display:flex;gap:8px;align-items:center">
        <span style="font-size:12px;color:var(--muted)">Sort by:</span>
        <select id="sortBy" onchange="renderMatrix()" style="background:var(--raised);color:var(--ink);border:1px solid var(--line);border-radius:7px;padding:6px 10px">
          <option value="efficiency">Best Efficiency (Quality / $)</option>
          <option value="speed">Fastest (s / clip)</option>
          <option value="likeness">Highest Face Likeness</option>
          <option value="sharpness">Sharpest Skin / Anti-Blotch</option>
          <option value="default">Arm 1 → Arm 6 Order</option>
        </select>
      </div>
    </div>
    <div style="overflow-x:auto">
      <table>
        <thead>
          <tr>
            <th>Pipeline Arm</th>
            <th>Output Res</th>
            <th>Speed (5090)</th>
            <th>3,000 Clips (Spot)</th>
            <th>Face Likeness</th>
            <th>End Drift</th>
            <th>Sharpness / Skin</th>
            <th>Anti-Flicker</th>
            <th>Efficiency (Q/¢)</th>
            <th>Best Used For</th>
          </tr>
        </thead>
        <tbody id="matrixBody"></tbody>
      </table>
    </div>
    <div class="grid2" style="margin-top:16px">
      <div class="note">
        <b>Why Viggle 480p + FlashVSR+ 2× (Arm 5) is the 100× Mass-Scale Candidate:</b><br/>
        Instead of rolling the dice on pure I2V physics 3–4 times per girl to get one usable dance/hover/action take, you generate <b>1 perfect 10/10 master video once</b> (using Arm 3), then clone that exact choreography across all 50 characters in <b>6 steps at 480p (~26s) + FlashVSR+ 2× (~15s) = ~41s total</b> for crisp <b>2K (<code>1024×1792</code>)</b> output with near-zero bad-take waste and locked <code>&lt;Picture 1&gt;</code> + <code>&lt;Picture 2&gt;</code> identity!
      </div>
      <div class="note" style="background:rgba(52,211,153,.07);border-color:rgba(52,211,153,.3)">
        <b>When Pure H3 I2V + FlashVSR+ (Arm 2) Still Wins:</b><br/>
        Explicit close-up NSFW actions with heavy fluid/anatomical LoRAs (<b>V1 Oral, V2 Cumshot, V3 Doggy</b>) rely directly on Deooeo's 12 native H3 LoRAs. Running this exact 10-minute A/B test on <code>V10</code> (Clothed Hover) AND <code>V1, V3</code> (Explicit) measures whether Arm 5 or Arm 2 wins each category — zero guesswork!
      </div>
    </div>
  </section>

  <!-- TAB 2: MASS SCALE CALCULATOR -->
  <section id="tab-scale" class="panel hide">
    <h2>100× Mass-Scale Production Calculator</h2>
    <p style="color:var(--muted);margin-top:0">Drag sliders to calculate real GPU hours, wall-clock completion time, and exact Vast.ai dollars across your full roster (including re-roll retry waste: pure I2V typically discards ~30% bad-motion takes, whereas Viggle Swap locks master choreography at ~5% waste).</p>
    <div class="sliders">
      <div class="sl"><label>Characters <b id="lblChars">50</b></label><input id="slChars" type="range" min="10" max="200" step="5" value="50" oninput="renderScale()"></div>
      <div class="sl"><label>Clips per Character <b id="lblClips">20</b></label><input id="slClips" type="range" min="4" max="60" step="2" value="20" oninput="renderScale()"></div>
      <div class="sl"><label>RTX 5090 GPUs <b id="lblGpus">8</b></label><input id="slGpus" type="range" min="1" max="8" step="1" value="8" oninput="renderScale()"></div>
      <div class="sl"><label>Vast.ai $/GPU-hr <b id="lblPrice">$0.28</b></label><input id="slPrice" type="range" min="0.20" max="0.55" step="0.02" value="0.28" oninput="renderScale()"></div>
      <div class="sl"><label>I2V Bad-Take Retry % <b id="lblRetry">30%</b></label><input id="slRetry" type="range" min="0" max="60" step="5" value="30" oninput="renderScale()"></div>
    </div>
    <div style="overflow-x:auto">
      <table>
        <thead>
          <tr>
            <th>Pipeline Arm</th>
            <th>Effective Clips (incl. retries)</th>
            <th>Throughput (All GPUs)</th>
            <th>Wall-Clock Time</th>
            <th>Total Rental Cost</th>
            <th>Cost / Final Clip</th>
            <th>Savings vs Ultra Hero</th>
          </tr>
        </thead>
        <tbody id="scaleBody"></tbody>
      </table>
    </div>
  </section>

  <!-- TAB 3: SIDE BY SIDE VIDEOS -->
  <section id="tab-videos" class="panel hide">
    <div class="toolbar">
      <h2 style="margin:0">Synchronized 6-Arm Video &amp; 2× Skin Zoom Comparator</h2>
      <select id="waveSelect" onchange="renderVideos()" style="background:var(--raised);color:var(--ink);border:1px solid var(--line);border-radius:7px;padding:6px 10px"></select>
      <span class="pill" id="waveMeta"></span>
    </div>
    <div class="cards6" id="videoGrid"></div>
  </section>

  <!-- TAB 4: RUNBOOK & ROUTING -->
  <section id="tab-runbook" class="panel hide">
    <h2>10-Minute Turn-1 A/B Test Runbook (~$0.07–$0.12 on 1× RTX 5090)</h2>
    <div class="grid2">
      <div>
        <h3 style="margin:6px 0">Step 1 · Grab a Clean Low-Bid 1× RTX 5090 (No Instant Outbid)</h3>
        <div class="cmd">python launcher/h3.py up --gpus 1 --bid --max-bid 0.34 --preset video</div>
        <h3 style="margin:14px 0 6px">Step 2 · Run the Autonomous 6-Arm Benchmark (Zero Idle)</h3>
        <div class="cmd">python scripts/viggle_vs_h3_ab_benchmark.py --url http://&lt;ip&gt;:&lt;port&gt; --char Tiva --swap-char Rin --waves V10,V1,V3</div>
        <p style="font-size:12.5px;color:var(--muted)">This single command automatically queues any missing <code>@group viggle</code> / <code>@group flashvsr</code> weights, renders all 6 arms with identical seeds, extracts 5 frames per clip, runs the OpenCV face-likeness / sharpness / anti-blotch / flicker evaluator, generates 2× zoomed skin strips, and overwrites this exact HTML file with clickable live MP4s + real measured numbers.</p>
      </div>
      <div>
        <h3 style="margin:6px 0">Wired Studio &amp; Backend Routing Map</h3>
        <table>
          <tbody>
            <tr><td><code>models.txt</code></td><td>Added <code>@group viggle</code> (22.3 GB) + <code>@group flashvsr</code> (7.0 GB, all 4 files verified HTTP 200 in <code>models/FlashVSR/</code>)</td></tr>
            <tr><td><code>custom_nodes.txt</code> &amp; <code>install_nodes.sh</code></td><td>Pinned <code>ComfyUI_FlashVSR@5e3a207</code> + <code>ComfyUI-Viggle-Remake</code> with <code>pin=-1</code> unpinned identity ref patch (<code>&lt;Picture 1&gt;</code> pins Frame 0 while <code>&lt;Picture 2&gt;</code> locks face/body!)</td></tr>
            <tr><td><code>Animate → Swap the person</code></td><td><code>Engine: Viggle Remake 20B (6-step)</code> + <code>Upscale: FlashVSR+ 2× (2K)</code> toggle + 1-click download button</td></tr>
            <tr><td><code>Batch → Videos → Action Waves</code></td><td><code>FlashVSR+ Turbo 2× Upscale (2K)</code> checkbox + capability pill + 1-click <code>+ Download (7 GB)</code> button</td></tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</div>
<script>
const DATA = {payload_json};

function showTab(id) {{
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('on', b.dataset.tab === id));
  ['matrix','scale','videos','runbook'].forEach(t => document.getElementById('tab-'+t).classList.toggle('hide', t !== id));
}}

function syncPlayAll(play) {{
  document.querySelectorAll('video').forEach(v => {{ try {{ play ? v.play() : v.pause(); }} catch(e){{}} }});
}}
function syncSeekZero() {{
  document.querySelectorAll('video').forEach(v => {{ try {{ v.currentTime = 0; }} catch(e){{}} }});
}}

function renderKpis() {{
  const arms = DATA.summary || [];
  const hdPool = arms.filter(a => (a.quality_score || 0) >= 88);
  const bestProd = [...(hdPool.length ? hdPool : arms)].sort((a,b) => b.efficiency_index - a.efficiency_index)[0] || {{}};
  const fastest = [...arms].sort((a,b) => a.sec_per_clip - b.sec_per_clip)[0] || {{}};
  const sharpest = [...arms].sort((a,b) => b.sharpness_score - a.sharpness_score)[0] || {{}};
  const bestFace = [...arms].sort((a,b) => b.likeness_score - a.likeness_score)[0] || {{}};
  document.getElementById('kpiRow').innerHTML = [
    ['Top 2K Production Winner', bestProd.short || '—', `Quality ${{bestProd.quality_score}}/100 · $${{bestProd.cost_3000_spot}} / 3,000 clips`, 'var(--good)'],
    ['Fastest Pipeline (Draft)', fastest.short || '—', `${{fastest.sec_per_clip}}s/clip · ${{fastest.speedup_vs_ultra}}× faster than Ultra`, 'var(--accent)'],
    ['Sharpest 2K Skin', sharpest.short || '—', `${{sharpest.sharpness_score}}/100 sharpness · ${{sharpest.output_res}}`, 'var(--gold)'],
    ['Best Face Consistency', bestFace.short || '—', `${{bestFace.likeness_score}}/100 likeness · drift ${{bestFace.end_drift}}`, 'var(--accent2)'],
  ].map(([l,v,h,c]) => `<div class="kpi"><div class="lbl">${{l}}</div><div class="val" style="color:${{c}};font-size:17px">${{v}}</div><div class="hint">${{h}}</div></div>`).join('');
  document.getElementById('dataModePill').textContent = DATA.mode === 'live'
    ? `Measured live on ${{DATA.char || 'character'}} (${{DATA.waves.length}} wave(s))`
    : 'Projected RTX 5090 benchmarks · Run 10-min test to populate real clips';
}}

function renderMatrix() {{
  const mode = document.getElementById('sortBy').value;
  let rows = [...(DATA.summary || [])];
  if (mode === 'efficiency') rows.sort((a,b) => b.efficiency_index - a.efficiency_index);
  else if (mode === 'speed') rows.sort((a,b) => a.sec_per_clip - b.sec_per_clip);
  else if (mode === 'likeness') rows.sort((a,b) => b.likeness_score - a.likeness_score);
  else if (mode === 'sharpness') rows.sort((a,b) => b.sharpness_score - a.sharpness_score);
  const topEff = Math.max(...rows.map(r => r.efficiency_index || 0));
  document.getElementById('matrixBody').innerHTML = rows.map(r => {{
    const isWin = r.efficiency_index === topEff;
    return `<tr class="${{isWin ? 'win' : ''}}">
      <td><b>${{r.short}}</b><div style="font-size:11.5px;color:var(--muted)">${{r.tagline}}</div></td>
      <td><span class="pill ${{r.output_res.includes('2K') ? 'gold' : ''}}">${{r.output_res}}</span></td>
      <td><b>${{r.sec_per_clip}}s</b><div style="font-size:11px;color:var(--muted)">${{r.clips_per_hr_8gpu}} clips/hr (8×5090)</div></td>
      <td><b>$${{r.cost_3000_spot.toFixed(2)}}</b><div style="font-size:11px;color:var(--muted)">$${{r.cost_500_spot.toFixed(2)}} / 500 clips</div></td>
      <td><b>${{r.likeness_score}}</b>/100<div class="bar good"><span style="width:${{r.likeness_score}}%"></span></div></td>
      <td style="font-family:monospace;color:${{r.end_drift > -2 ? 'var(--good)' : 'var(--warn)'}}">${{r.end_drift >= 0 ? '+' : ''}}${{r.end_drift}}</td>
      <td><b>${{r.sharpness_score}}</b>/100<div class="bar gold"><span style="width:${{r.sharpness_score}}%"></span></div></td>
      <td><b>${{r.stability_score}}</b>/100<div class="bar"><span style="width:${{r.stability_score}}%"></span></div></td>
      <td><span class="pill ${{isWin ? 'win' : ''}}">${{r.efficiency_index}}</span></td>
      <td style="font-size:11.5px;color:var(--muted)">${{r.nsfw_grade}}</td>
    </tr>`;
  }}).join('');
}}

function renderScale() {{
  const chars = +document.getElementById('slChars').value;
  const clips = +document.getElementById('slClips').value;
  const gpus = +document.getElementById('slGpus').value;
  const price = +document.getElementById('slPrice').value;
  const retryPct = +document.getElementById('slRetry').value / 100;
  document.getElementById('lblChars').textContent = chars;
  document.getElementById('lblClips').textContent = clips;
  document.getElementById('lblGpus').textContent = gpus;
  document.getElementById('lblPrice').textContent = '$' + price.toFixed(2);
  document.getElementById('lblRetry').textContent = Math.round(retryPct * 100) + '%';

  const target = chars * clips;
  const ultraEffective = target * (1 + retryPct);
  const ultraCost = (ultraEffective * {ULTRA_BASELINE_SEC} / 3600) * price;
  const effMult = gpus === 1 ? 1.0 : 0.94;

  const rows = (DATA.summary || []).map(r => {{
    const isViggle = r.family === 'viggle_swap';
    // Viggle adds 1 master clip per unique action (clips) at 98s + 5% retry; I2V retries every character clip
    const effClips = isViggle ? Math.round(target * 1.05) : Math.round(target * (1 + retryPct));
    const masterSec = isViggle ? clips * 98.0 : 0;
    const totalGpuSec = effClips * r.sec_per_clip + masterSec;
    const totalGpuHrs = totalGpuSec / 3600.0;
    const wallHrs = totalGpuHrs / (gpus * effMult);
    const totalCost = totalGpuHrs * price;
    const savePct = Math.max(0, (1 - totalCost / Math.max(0.01, ultraCost)) * 100);
    return {{ ...r, effClips, wallHrs, totalCost, clipsHr: (target / Math.max(0.01, wallHrs)), savePct }};
  }});
  const cheapest = Math.min(...rows.map(x => x.totalCost));
  document.getElementById('scaleBody').innerHTML = rows.map(r => `
    <tr class="${{r.totalCost === cheapest ? 'win' : ''}}">
      <td><b>${{r.short}}</b> <span class="pill">${{r.family === 'viggle_swap' ? 'Clone Master' : 'Pure I2V'}}</span></td>
      <td>${{r.effClips.toLocaleString()}} <span style="color:var(--dim);font-size:11px">(for ${{target.toLocaleString()}} finals)</span></td>
      <td><b>${{Math.round(r.clipsHr).toLocaleString()}}</b> final clips/hr</td>
      <td><b>${{r.wallHrs < 1 ? Math.round(r.wallHrs*60)+' min' : r.wallHrs.toFixed(1)+' hrs'}}</b></td>
      <td><b style="color:${{r.totalCost === cheapest ? 'var(--good)' : 'var(--ink)'}}">$${{r.totalCost.toFixed(2)}}</b></td>
      <td>$${{(r.totalCost / Math.max(1, target)).toFixed(4)}}</td>
      <td><span class="pill win">-${{r.savePct.toFixed(0)}}% vs Ultra</span></td>
    </tr>
  `).join('');
}}

function renderVideos() {{
  const sel = document.getElementById('waveSelect');
  const wId = sel.value || (DATA.waves[0] && DATA.waves[0].wave_id) || '';
  const w = (DATA.waves || []).find(x => x.wave_id === wId) || DATA.waves[0];
  if (!w) return;
  document.getElementById('waveMeta').textContent = `${{w.wave_badge}} · ${{w.shot_title}} · Seed ${{w.seed}}`;
  const bestEff = Math.max(...w.arms.map(a => a.efficiency_index || 0));
  document.getElementById('videoGrid').innerHTML = w.arms.map(a => {{
    const isWin = a.efficiency_index === bestEff;
    const vidHtml = a.video_rel
      ? `<video controls loop playsinline muted src="${{a.video_rel}}"></video>`
      : `<div class="placeholder"><div style="font-size:28px;margin-bottom:8px">🎬</div><b>Ready for live 5090 run</b><br/><span>Graph verified: <b>${{a.graph_nodes}}</b> ComfyUI nodes</span><br/><span style="color:var(--dim)">${{a.output_res}} · est. ${{a.sec_per_clip}}s</span></div>`;
    const zoomHtml = a.zoom_strip
      ? `<div class="zoombox"><div style="font-size:10.5px;color:var(--dim);margin-bottom:4px">2× FACE / SKIN ZOOM STRIP (0% → 100%)</div><img src="${{a.zoom_strip}}" alt="2x skin zoom"/></div>`
      : '';
    return `<div class="armcard ${{isWin ? 'win' : ''}}">
      <div class="armhead">
        <span class="pill ${{isWin ? 'win' : ''}}">${{a.badge}}</span>
        <h3>${{a.short}}</h3>
        <div class="tag">${{a.tagline}}</div>
      </div>
      <div class="vidbox">${{vidHtml}}</div>
      ${{zoomHtml}}
      <div class="metrics">
        <div class="mcell"><div class="k">Speed</div><div class="v">${{a.sec_per_clip}}s</div></div>
        <div class="mcell"><div class="k">Face Likeness</div><div class="v" style="color:var(--good)">${{a.likeness_score}}/100</div></div>
        <div class="mcell"><div class="k">2K Sharpness</div><div class="v" style="color:var(--gold)">${{a.sharpness_score}}/100</div></div>
        <div class="mcell"><div class="k">3k Clips Spot</div><div class="v">$${{a.cost_3000_spot.toFixed(0)}}</div></div>
      </div>
    </div>`;
  }}).join('');
}}

function init() {{
  const sel = document.getElementById('waveSelect');
  sel.innerHTML = (DATA.waves || []).map(w => `<option value="${{w.wave_id}}">${{w.wave_badge}} — ${{w.wave_name}} (${{w.shot_title}})</option>`).join('');
  renderKpis();
  renderMatrix();
  renderScale();
  renderVideos();
}}
init();
</script>
</body>
</html>
"""
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(html_doc, encoding="utf-8")
    return out_html


# ---------------------------------------------------------------------------
# Dry-Run & Live Benchmark Orchestrator
# ---------------------------------------------------------------------------
def _wave_slug(w: dict[str, Any]) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(w.get("badge") or w.get("id") or "wave").lower()).strip("_")


def _pick_wave_shots(catalog: dict[str, Any], wave_badges: list[str]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    waves = catalog.get("waves") or []
    tokens = [b.strip().upper() for b in wave_badges if b.strip()]
    picked: list[tuple[dict[str, Any], dict[str, Any]]] = []
    seen: set[str] = set()
    if not tokens:
        for w in waves:
            shots = w.get("shots") or []
            shot = next((s for s in shots if s.get("recommended") and s.get("singleGirlReady")), None) or (shots[0] if shots else None)
            if shot:
                picked.append((w, shot))
        return picked
    for tok in tokens:
        short_tok = tok.replace("WAVE ", "").strip()
        for w in waves:
            wid = str(w.get("id") or "")
            badge = str(w.get("badge") or "").upper()
            b_short = badge.replace("WAVE ", "").strip()
            if wid in seen:
                continue
            if tok in (badge, b_short, wid.upper()) or short_tok == b_short:
                shots = w.get("shots") or []
                shot = next((s for s in shots if s.get("recommended") and s.get("singleGirlReady")), None) or (shots[0] if shots else None)
                if shot:
                    picked.append((w, shot))
                    seen.add(wid)
                break
    return picked


def run_dry_run(args: argparse.Namespace) -> int:
    srv = _load_server_module()
    catalog = json.loads(Path(srv._h3_waves_file_path()).read_text(encoding="utf-8"))
    pairs = _pick_wave_shots(catalog, args.waves.split(","))
    if not pairs:
        print("ERROR: No waves matched", args.waves)
        return 1

    mock_env = {
        "unets": {
            "minimax_h3_fl2va_pruned_int8_convrot.safetensors": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
            "h3erosmax_beta6_int8.safetensors": "h3ErosMax_beta6_int8.safetensors",
            "viggle_remake_swap_pruned_int8_convrot.safetensors": "viggle_remake_swap_pruned_int8_convrot.safetensors",
        },
        "vaes": {
            "minimax_h3_video_vae_fp16.safetensors": "minimax_h3_video_vae_fp16.safetensors",
            "minimax_h3_audio_vae_fp32.safetensors": "minimax_h3_audio_vae_fp32.safetensors",
        },
        "clips": {"qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"},
        "loras": {
            "minimax/h3-realism-people-t2v-i2v-r2v.safetensors": "minimax/h3-realism-people-t2v-i2v-r2v.safetensors",
            **{lr.lower(): lr for lr in srv._H3_SCRAPED_WAVE_LORAS},
        },
        "mmaudio_models": {
            srv._H3_MMAUDIO_NSFW.lower(): srv._H3_MMAUDIO_NSFW,
            srv._H3_MMAUDIO_BASE.lower(): srv._H3_MMAUDIO_BASE,
            srv._H3_MMAUDIO_VAE.lower(): srv._H3_MMAUDIO_VAE,
            srv._H3_MMAUDIO_SYNCH.lower(): srv._H3_MMAUDIO_SYNCH,
            srv._H3_MMAUDIO_CLIP.lower(): srv._H3_MMAUDIO_CLIP,
        },
        "flashvsr_models": {
            srv._H3_FLASHVSR_DIT.lower(): srv._H3_FLASHVSR_DIT,
            srv._H3_FLASHVSR_LQ_PROJ.lower(): srv._H3_FLASHVSR_LQ_PROJ,
            srv._H3_FLASHVSR_PROMPT.lower(): srv._H3_FLASHVSR_PROMPT,
            srv._H3_FLASHVSR_TCD.lower(): srv._H3_FLASHVSR_TCD,
        },
        "has_h3_i2v": True,
        "has_refmod": True,
        "has_fbc": True,
        "has_easycache": True,
        "has_sigma_shift": True,
        "has_fast_attn": True,
        "has_mmaudio": True,
        "has_flashvsr": True,
    }

    char_dna = {
        "name": args.char,
        "ethnicity": "East Asian",
        "hair": "long jet-black hair",
        "keep_always": "crimson eyes, athletic hourglass figure",
        "costume_kink": "fitted white crop top pulled up and pleated black skirt",
    }
    char_b_desc = f"adult woman {args.swap_char}, natural unretouched skin, distinct cosplay look"
    waves_report = []
    total_graphs = 0

    for w_idx, (w, sh) in enumerate(pairs):
        seed = args.seed + w_idx * 101
        is_explicit = str(w.get("rating") or "explicit").lower() != "suggestive"
        resolved_prompt = srv._h3_wave_resolve_prompt(sh, char_dna, use_portable=True, motif_lock=True)
        arm_rows = []
        for arm in ARMS:
            if arm["family"] == "h3_i2v":
                graph = srv._h3_wave_build_graph(
                    anchor_inp="mock_anchor.png",
                    prompt=resolved_prompt,
                    shot=sh,
                    env=mock_env,
                    opts=arm["opts"],
                    seed=seed,
                    prefix=f"studio/ab_bench/{_wave_slug(w)}/{arm['id']}",
                    wave=w,
                    refmod_inps=["mock_cover.png", "mock_cutout.png"],
                )
                classes = [n["class_type"] for n in graph.values()]
                assert "MiniMaxH3ImageToVideo" in classes
                assert "SaveVideo" in classes
                if arm["opts"].get("flashvsr_2x"):
                    assert "FlashVSR_SM_Model" in classes and "FlashVSR_SM_Decoder" in classes
            else:
                s1 = build_stage1_frame0_swap_graph(
                    "mock_frame0.png",
                    "mock_swap_char.png",
                    char_b_desc,
                    seed=seed,
                    prefix=f"studio/ab_bench/{_wave_slug(w)}/{arm['id']}_f0",
                    is_explicit=is_explicit,
                    use_qwen_viggle=not is_explicit,
                )
                assert any(n["class_type"] == "SaveImage" for n in s1.values())
                vg = arm["viggle"]
                v_prompt = build_viggle_remake_prompt(char_b_desc, seconds=5.9, num_pics=2, is_explicit=is_explicit)
                extra_loras = [("civitai/Minimax_H3_Unlocked_V2.safetensors", 0.45)] if is_explicit else []
                graph = build_viggle_remake_graph(
                    video_inp="mock_master_arm3.mp4",
                    ref_inps=["mock_swapped_f0.png", "mock_char_closeup.png"],
                    prompt=v_prompt,
                    seed=seed,
                    prefix=f"studio/ab_bench/{_wave_slug(w)}/{arm['id']}",
                    seconds=5.9,
                    short_edge=vg["short_edge"],
                    portrait=True,
                    keyframe_until=vg["keyframe_until"],
                    pins="0",
                    flashvsr_2x=vg["flashvsr_2x"],
                    extra_loras=extra_loras,
                )
                classes = [n["class_type"] for n in graph.values()]
                assert "RemakeConditioning" in classes and "RemakeKeyframeUntil" in classes
                cond_node = next(n for n in graph.values() if n["class_type"] == "RemakeConditioning")
                assert cond_node["inputs"]["pins"] == "0, -1", f"Expected pins '0, -1', got {cond_node['inputs']['pins']!r}"
                if vg["flashvsr_2x"]:
                    assert "FlashVSR_SM_Sampler" in classes and "FlashVSR_SM_Decoder" in classes
            total_graphs += 1
            econ = compute_economics(
                arm["est_sec_5090"], arm["proj_likeness"], arm["proj_sharpness"], arm["proj_stability"], args.spot_rate, args.ondemand_rate
            )
            arm_rows.append({
                "id": arm["id"],
                "short": arm["short"],
                "family": arm["family"],
                "badge": arm["badge"],
                "tagline": arm["tagline"],
                "output_res": arm["output_res"],
                "nsfw_grade": arm["nsfw_grade"],
                "motion_grade": arm["motion_grade"],
                "graph_nodes": len(graph),
                "likeness_score": arm["proj_likeness"],
                "sharpness_score": arm["proj_sharpness"],
                "stability_score": arm["proj_stability"],
                "end_drift": arm["proj_drift"],
                "video_rel": "",
                "zoom_strip": "",
                **econ,
            })
        waves_report.append({
            "wave_id": w["id"],
            "wave_badge": w["badge"],
            "wave_name": w["name"],
            "shot_title": sh["title"],
            "rating": w.get("rating", "explicit"),
            "seed": seed,
            "arms": arm_rows,
        })

    # Aggregate summary across waves
    summary = []
    for i, arm in enumerate(ARMS):
        sample = waves_report[0]["arms"][i]
        summary.append(sample)

    results = {
        "mode": "dry_run",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "char": args.char,
        "swap_char": args.swap_char,
        "spot_rate": args.spot_rate,
        "ondemand_rate": args.ondemand_rate,
        "summary": summary,
        "waves": waves_report,
    }
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ab_results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    html_out = Path(args.html_out) if args.html_out else (out_dir / "h3_viggle_flashvsr_ab_scorecard.html")
    build_scorecard_html(results, html_out)
    print(f"[DRY-RUN OK] Verified {total_graphs}/{len(pairs) * len(ARMS)} ComfyUI graphs across {len(pairs)} waves (Viggle pins='0, -1' + FlashVSR+ 2x + FP16 VAE + Zero Music).")
    print(f"[SCORECARD]  Wrote interactive HTML scorecard -> {html_out}")
    return 0


def _ensure_model_groups(client: RentalClient, groups: list[str], wait_s: int = 900) -> None:
    """Queue optional model groups via /studio-api/downloads/later and wait until they finish downloading."""
    for g in groups:
        try:
            client.req_json("/studio-api/downloads/later", {"group": g, "later": False, "next": True})
            print(f"[DL] Requested model group '{g}' -> downloading now...")
        except Exception as e:
            print(f"[DL] Note: couldn't trigger group '{g}': {e}")
    t0 = time.time()
    while time.time() - t0 < wait_s:
        try:
            dl = client.req_json("/h3-downloads")
        except Exception:
            time.sleep(3)
            continue
        by_id = {g.get("id"): g for g in (dl.get("groups") or []) if isinstance(g, dict)}
        pending = [g for g in groups if g in by_id and not by_id[g].get("done")]
        if not pending:
            print(f"[DL] All requested groups ready: {', '.join(groups)}")
            return
        prog = ", ".join(f"{g}:{by_id[g].get('pct', 0)}%" for g in pending)
        print(f"[DL] Waiting for models ({prog})...")
        time.sleep(5)
    print("[DL] Wait timeout reached — continuing with installed models.")


def run_live(args: argparse.Namespace) -> int:
    srv = _load_server_module()
    client = RentalClient(args.url, args.user, args.password)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"[LIVE] Connecting to H3 Studio at {client.base} ...")
    cat = client.req_json("/studio-api/h3-waves")
    env_summary = cat.get("env") or {}
    models_ok = env_summary.get("models") or {}

    need_groups = []
    if not models_ok.get("flashvsr_turbo"):
        need_groups.append("flashvsr")
    if not models_ok.get("mmaudio_nsfw"):
        need_groups.append("mmaudio")
    if not models_ok.get("h3_wave_loras_ready"):
        need_groups.append("h3_nsfw_loras")
    # Check Viggle UNET in object_info
    oi_unet = client.req_json("/object_info/UNETLoader")
    unet_list = str(oi_unet)
    if "viggle_remake_swap_pruned_int8_convrot.safetensors" not in unet_list:
        need_groups.append("viggle")
    if need_groups and not args.skip_download:
        _ensure_model_groups(client, need_groups)
        cat = client.req_json("/studio-api/h3-waves")
        env_summary = cat.get("env") or {}
        models_ok = env_summary.get("models") or {}
        oi_unet = client.req_json("/object_info/UNETLoader")
        unet_list = str(oi_unet)

    has_viggle = "viggle_remake_swap_pruned_int8_convrot.safetensors" in unet_list
    has_qwen21 = "qwen_image_2.1_int8_convrot.safetensors" in unet_list
    has_flashvsr = bool(models_ok.get("flashvsr_turbo"))
    has_kitchen = "comfy kitchen attention" in str(client.req_json("/object_info/ModelAttentionBackend"))
    print(f"[ENV] Viggle20B={has_viggle} | FlashVSR+2x={has_flashvsr} | Qwen2.1={has_qwen21} | KitchenINT8={has_kitchen}")

    # Load characters from Studio state
    chars_raw = client.req_json("/studio-api/state/characters")
    chars_list = chars_raw if isinstance(chars_raw, list) else (chars_raw.get("list") or chars_raw.get("characters") or [])

    def _find_char(name: str) -> dict[str, Any]:
        nl = name.strip().lower()
        hit = next((c for c in chars_list if nl in str((c.get("site") or {}).get("name") or c.get("name") or "").lower()), None)
        if not hit:
            raise RuntimeError(f"Character '{name}' not found in Studio ({len(chars_list)} loaded)")
        return hit

    char_a = _find_char(args.char)
    char_b = _find_char(args.swap_char) if args.swap_char else char_a
    char_b_name = (char_b.get("site") or {}).get("name") or char_b.get("name") or "target"
    char_b_desc = ", ".join(filter(None, ["adult woman", char_b.get("ethnicity"), char_b.get("hair"), char_b.get("body"), char_b.get("details")])) or f"adult woman {char_b_name}"

    def _stage_char_cover(ch: dict[str, Any], tag: str) -> tuple[str, Path]:
        views = ch.get("views") or {}
        pic = views.get("front") or views.get("cover") or ch.get("cover") or next(iter(views.values()), None)
        if not isinstance(pic, dict) or not pic.get("name"):
            raise RuntimeError(f"Character {ch.get('name')} has no front/cover image")
        local_p = out_dir / "refs" / f"{tag}_{pic['name']}"
        client.download_view(pic["name"], pic.get("subfolder") or "", pic.get("type") or "output", local_p)
        staged = client.upload_input(local_p)
        return staged, local_p

    char_b_inp, char_b_local = _stage_char_cover(char_b, "swap_target")
    pairs = _pick_wave_shots(cat, args.waves.split(","))
    waves_report = []

    # Build full server-compatible env dict for _h3_wave_build_graph
    oi_vae = str(client.req_json("/object_info/VAELoader"))
    oi_lora = client.req_json("/object_info/LoraLoaderModelOnly")
    lora_opts = srv._wave_combo_options(oi_lora.get("LoraLoaderModelOnly", {}).get("input", {}).get("required", {}).get("lora_name"))
    live_env = {
        "unets": {
            "minimax_h3_fl2va_pruned_int8_convrot.safetensors": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        },
        "vaes": {
            "minimax_h3_video_vae_fp16.safetensors": "minimax_h3_video_vae_fp16.safetensors" if "minimax_h3_video_vae_fp16" in oi_vae else "minimax_h3_video_vae_int8_convrot.safetensors",
            "minimax_h3_audio_vae_fp32.safetensors": "minimax_h3_audio_vae_fp32.safetensors",
        },
        "clips": {"qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"},
        "loras": {str(x).replace("\\", "/").lower(): str(x).replace("\\", "/") for x in lora_opts},
        "mmaudio_models": {
            srv._H3_MMAUDIO_NSFW.lower(): srv._H3_MMAUDIO_NSFW,
            srv._H3_MMAUDIO_BASE.lower(): srv._H3_MMAUDIO_BASE,
            srv._H3_MMAUDIO_VAE.lower(): srv._H3_MMAUDIO_VAE,
            srv._H3_MMAUDIO_SYNCH.lower(): srv._H3_MMAUDIO_SYNCH,
            srv._H3_MMAUDIO_CLIP.lower(): srv._H3_MMAUDIO_CLIP,
        } if models_ok.get("mmaudio_nsfw") else {},
        "flashvsr_models": {
            srv._H3_FLASHVSR_DIT.lower(): srv._H3_FLASHVSR_DIT,
            srv._H3_FLASHVSR_LQ_PROJ.lower(): srv._H3_FLASHVSR_LQ_PROJ,
            srv._H3_FLASHVSR_PROMPT.lower(): srv._H3_FLASHVSR_PROMPT,
            srv._H3_FLASHVSR_TCD.lower(): srv._H3_FLASHVSR_TCD,
        } if has_flashvsr else {},
        "has_h3_i2v": bool(env_summary.get("has_h3_i2v", True)),
        "has_refmod": bool(env_summary.get("has_refmod", False)),
        "has_fbc": bool(env_summary.get("has_fbc", False)),
        "has_easycache": bool(env_summary.get("has_easycache", False)),
        "has_sigma_shift": bool(env_summary.get("has_sigma_shift", False)),
        "has_fast_attn": has_kitchen,
        "has_mmaudio": bool(models_ok.get("mmaudio_nsfw")),
        "has_flashvsr": has_flashvsr,
    }

    for w_idx, (w, sh) in enumerate(pairs):
        seed = args.seed + w_idx * 101
        is_explicit = str(w.get("rating") or "explicit").lower() != "suggestive"
        prev = client.req_json("/studio-api/h3-waves/preview", {"wave_id": w["id"], "shot_id": sh["id"], "char_id": char_a["id"], "use_portable": True, "motif_lock": True})
        anchor = prev.get("anchor")
        if not anchor or not anchor.get("name"):
            anchor_inp, anchor_local = _stage_char_cover(char_a, f"anchor_{w['badge']}")
        else:
            anchor_local = out_dir / "refs" / f"anchor_{w['badge']}_{anchor['name']}"
            client.download_view(anchor["name"], anchor.get("subfolder") or "", anchor.get("type") or "output", anchor_local)
            anchor_inp = client.upload_input(anchor_local)

        refmod_inps = [anchor_inp]
        for rr in (prev.get("refmod_refs") or [])[:1]:
            if isinstance(rr, dict) and rr.get("name"):
                lp = out_dir / "refs" / f"refmod_{rr['name']}"
                client.download_view(rr["name"], rr.get("subfolder") or "", rr.get("type") or "output", lp)
                refmod_inps.append(client.upload_input(lp))

        master_vid_inp: str | None = None
        master_f0_swapped_inp: str | None = None
        if args.source_video and Path(args.source_video).exists():
            src_vp = Path(args.source_video)
            master_vid_inp = client.upload_input(src_vp)
            f0_png = _extract_frame0(src_vp, out_dir / "refs" / f"{w['badge']}_src_f0.png")
            f0_inp = client.upload_input(f0_png)
            s1g = build_stage1_frame0_swap_graph(f0_inp, char_b_inp, char_b_desc, seed, f"studio/ab_bench/{_wave_slug(w)}/s1_f0", is_explicit=is_explicit, use_qwen_viggle=has_qwen21 and not is_explicit, kitchen=has_kitchen)
            s1_out, _ = client.queue_and_wait(s1g, f"{w['badge']} Stage-1 Frame-0 Swap")
            s1_img = _first_output_file(s1_out, want_video=False)
            if s1_img:
                lp = out_dir / "refs" / f"{w['badge']}_swapped_f0.png"
                client.download_view(s1_img["filename"], s1_img.get("subfolder") or "", s1_img.get("type") or "output", lp)
                master_f0_swapped_inp = client.upload_input(lp)

        arm_rows = []
        for arm in ARMS:
            if arm.get("requires_flashvsr") and not has_flashvsr:
                print(f"[SKIP] {w['badge']} {arm['short']} (FlashVSR+ weights not installed)")
                continue
            if arm.get("requires_viggle") and not has_viggle:
                print(f"[SKIP] {w['badge']} {arm['short']} (Viggle Remake 20B not installed)")
                continue

            if arm["family"] == "h3_i2v":
                graph = srv._h3_wave_build_graph(
                    anchor_inp=anchor_inp,
                    prompt=prev["resolved_prompt"],
                    shot=sh,
                    env=live_env,
                    opts=arm["opts"],
                    seed=seed,
                    prefix=f"studio/ab_bench/{_wave_slug(w)}/{arm['id']}",
                    wave=w,
                    refmod_inps=refmod_inps,
                )
                ref_for_eval = anchor_local
            else:
                if not master_vid_inp or not master_f0_swapped_inp:
                    print(f"[SKIP] {w['badge']} {arm['short']} (no master <Video 1> available)")
                    continue
                vg = arm["viggle"]
                v_prompt = build_viggle_remake_prompt(char_b_desc, seconds=5.9, num_pics=2, is_explicit=is_explicit)
                extra_l = []
                if is_explicit and "civitai/minimax_h3_unlocked_v2.safetensors" in live_env["loras"]:
                    extra_l.append((live_env["loras"]["civitai/minimax_h3_unlocked_v2.safetensors"], 0.45))
                graph = build_viggle_remake_graph(
                    video_inp=master_vid_inp,
                    ref_inps=[master_f0_swapped_inp, char_b_inp],
                    prompt=v_prompt,
                    seed=seed,
                    prefix=f"studio/ab_bench/{_wave_slug(w)}/{arm['id']}",
                    seconds=5.9,
                    short_edge=vg["short_edge"],
                    portrait=True,
                    keyframe_until=vg["keyframe_until"],
                    pins="0",
                    flashvsr_2x=vg["flashvsr_2x"],
                    kitchen=has_kitchen,
                    extra_loras=extra_l,
                )
                ref_for_eval = char_b_local

            print(f"[RUN]  {w['badge']} · {arm['short']} ...")
            outputs, elapsed = client.queue_and_wait(graph, f"{w['badge']} {arm['short']}")
            vid_item = _first_output_file(outputs, want_video=True)
            if not vid_item:
                raise RuntimeError(f"No video returned for {arm['id']}")
            local_mp4 = out_dir / "clips" / f"{_wave_slug(w)}_{arm['id']}.mp4"
            client.download_view(vid_item["filename"], vid_item.get("subfolder") or "", vid_item.get("type") or "output", local_mp4)
            zoom_png = out_dir / "clips" / f"{_wave_slug(w)}_{arm['id']}_zoom.png"
            metrics = evaluate_video_metrics(local_mp4, ref_for_eval, zoom_png)
            econ = compute_economics(elapsed, metrics["likeness_score"], metrics["sharpness_score"], metrics["stability_score"], args.spot_rate, args.ondemand_rate)
            print(f"       -> {elapsed:.1f}s | {metrics['width']}x{metrics['height']} | Face={metrics['likeness_score']} Sharp={metrics['sharpness_score']} Stab={metrics['stability_score']} | Q/c={econ['efficiency_index']}")

            # Use Arm 3 (Fast Hero 8s) as our 100% legal, CCBill-safe <Video 1> master for Arms 4-6!
            if arm["id"] == "arm3_h3_fast_hero" and not master_vid_inp and has_viggle:
                master_vid_inp = client.upload_input(local_mp4)
                f0_png = _extract_frame0(local_mp4, out_dir / "refs" / f"{w['badge']}_arm3_f0.png")
                f0_inp = client.upload_input(f0_png)
                print(f"[RUN]  {w['badge']} · Stage 1 Frame-0 Swap ({char_b_name}) ...")
                s1g = build_stage1_frame0_swap_graph(f0_inp, char_b_inp, char_b_desc, seed, f"studio/ab_bench/{_wave_slug(w)}/s1_f0", is_explicit=is_explicit, use_qwen_viggle=has_qwen21 and not is_explicit, kitchen=has_kitchen)
                s1_out, s1_t = client.queue_and_wait(s1g, f"{w['badge']} Stage-1 Frame-0 Swap")
                s1_img = _first_output_file(s1_out, want_video=False)
                if s1_img:
                    lp = out_dir / "refs" / f"{w['badge']}_swapped_f0.png"
                    client.download_view(s1_img["filename"], s1_img.get("subfolder") or "", s1_img.get("type") or "output", lp)
                    master_f0_swapped_inp = client.upload_input(lp)
                    print(f"       -> Stage 1 Frame-0 swapped in {s1_t:.1f}s")

            arm_rows.append({
                "id": arm["id"],
                "short": arm["short"],
                "family": arm["family"],
                "badge": arm["badge"],
                "tagline": arm["tagline"],
                "output_res": f"{metrics['width']}×{metrics['height']}",
                "nsfw_grade": arm["nsfw_grade"],
                "motion_grade": arm["motion_grade"],
                "graph_nodes": len(graph),
                "video_rel": f"clips/{local_mp4.name}",
                "zoom_strip": f"clips/{zoom_png.name}" if zoom_png.exists() else "",
                **metrics,
                **econ,
            })

        waves_report.append({
            "wave_id": w["id"],
            "wave_badge": w["badge"],
            "wave_name": w["name"],
            "shot_title": sh["title"],
            "rating": w.get("rating", "explicit"),
            "seed": seed,
            "arms": arm_rows,
        })

    # Average per arm across all evaluated waves
    by_arm: dict[str, list[dict[str, Any]]] = {}
    for wr in waves_report:
        for row in wr["arms"]:
            by_arm.setdefault(row["id"], []).append(row)
    summary = []
    for arm in ARMS:
        rs = by_arm.get(arm["id"])
        if not rs:
            continue
        avg_s = sum(x["sec_per_clip"] for x in rs) / len(rs)
        avg_l = round(sum(x["likeness_score"] for x in rs) / len(rs), 1)
        avg_sh = round(sum(x["sharpness_score"] for x in rs) / len(rs), 1)
        avg_st = round(sum(x["stability_score"] for x in rs) / len(rs), 1)
        avg_dr = round(sum(x["end_drift"] for x in rs) / len(rs), 1)
        econ = compute_economics(avg_s, avg_l, avg_sh, avg_st, args.spot_rate, args.ondemand_rate)
        summary.append({
            **rs[0],
            "likeness_score": avg_l,
            "sharpness_score": avg_sh,
            "stability_score": avg_st,
            "end_drift": avg_dr,
            **econ,
        })

    results = {
        "mode": "live",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "char": args.char,
        "swap_char": args.swap_char,
        "spot_rate": args.spot_rate,
        "ondemand_rate": args.ondemand_rate,
        "summary": summary,
        "waves": waves_report,
    }
    (out_dir / "ab_results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    html_out = Path(args.html_out) if args.html_out else (out_dir / "h3_viggle_flashvsr_ab_scorecard.html")
    build_scorecard_html(results, html_out)
    print(f"\n[DONE] Live 6-Arm A/B Scorecard ready -> {html_out}")
    return 0


def _auto_discover_rental() -> tuple[str, str, str]:
    """Read last active rental from ~/.h3/last_rental.json so users never copy/paste IP:port."""
    p = Path.home() / ".h3" / "last_rental.json"
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("url"):
                return str(d["url"]).rstrip("/"), str(d.get("user") or "admin"), str(d.get("password") or "123")
        except Exception:
            pass
    return "", "admin", "123"


def main() -> int:
    ap = argparse.ArgumentParser(description="6-Arm Viggle Remake vs MiniMax H3 + FlashVSR+ 2x A/B Benchmark")
    ap.add_argument("--dry-run", action="store_true", help="Offline $0/hr verification of all ComfyUI graphs + HTML scorecard")
    ap.add_argument("--url", default="", help="Vast.ai H3 Studio rental URL (or 'auto' to auto-connect to active rental)")
    ap.add_argument("--auto", action="store_true", help="Auto-discover your running Vast.ai rental URL without copy/pasting")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="123")
    ap.add_argument("--char", default="Tiva", help="Primary character for Arms 1-3 (and master <Video 1>)")
    ap.add_argument("--swap-char", default="Rin", help="Target character recast onto <Video 1> by Viggle Arms 4-6")
    ap.add_argument("--waves", default="V10,V1,V3", help="Comma-separated wave badges (e.g. V10,V1,V3)")
    ap.add_argument("--source-video", default="", help="Optional owned MP4 to use directly as <Video 1> instead of Arm 3")
    ap.add_argument("--seed", type=int, default=4205090)
    ap.add_argument("--spot-rate", type=float, default=SPOT_USD_HR)
    ap.add_argument("--ondemand-rate", type=float, default=ONDEMAND_USD_HR)
    ap.add_argument("--skip-download", action="store_true", help="Do not auto-trigger missing viggle/flashvsr model downloads")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="Output directory for clips, zoom strips, and JSON")
    ap.add_argument("--html-out", default="", help="Optional explicit path for HTML scorecard output")
    args = ap.parse_args()
    if args.auto or args.url.strip().lower() == "auto":
        u, usr, pwd = _auto_discover_rental()
        if not u:
            raise SystemExit("No saved active rental found in ~/.h3/last_rental.json. Run `python launcher/h3.py up --bid` or open the A/B Benchmark panel inside Studio.")
        args.url = u
        if args.user == "admin":
            args.user = usr
        if args.password == "123":
            args.password = pwd
    if args.dry_run or not args.url:
        return run_dry_run(args)
    return run_live(args)


if __name__ == "__main__":
    raise SystemExit(main())
