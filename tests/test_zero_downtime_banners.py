"""Unit tests for Zero-Downtime Banner Pipeline:
- banners_fast preset & CivitAI rank ordering in downloader.py
- Persistent kept/characters/<id>/cutout*.png cache + front.png staleness invalidation + QA purge
- CPU OpenCV YuNet face detection (zero GPU VRAM eviction) + SAM 3 fallback on 0-box misses
- Zero-thrash split-UNET DesireX2 P1 graph + Fused single-UNET Stock Krea P2+FaceLock graph + COMBO-safe Anime upscaler
"""
import asyncio
import json
import os
import pathlib
import sys
import tempfile
import time
import types
from unittest import mock

# Stub aiohttp if not installed locally
try:
    import aiohttp  # noqa: F401
except ModuleNotFoundError:
    _aio = types.ModuleType("aiohttp")
    _web = types.ModuleType("aiohttp.web")
    _web.HTTPException = Exception
    _web.HTTPBadRequest = Exception
    _web.HTTPNotFound = Exception
    _web.HTTPBadGateway = Exception
    _web.HTTPFound = Exception
    _web.middleware = lambda f: f
    _web.json_response = lambda data, status=200: {"data": data, "status": status}
    _aio.web = _web
    _aio.ClientSession = object
    _aio.ClientTimeout = lambda **kw: None
    sys.modules["aiohttp"] = _aio
    sys.modules["aiohttp.web"] = _web

TMP = tempfile.mkdtemp(prefix="h3-banners-test-")
os.environ["COMFY_DIR"] = TMP
os.environ["H3_STATE"] = os.path.join(TMP, "state")
os.environ["H3_KEPT"] = os.path.join(TMP, "kept")
os.environ["H3_WORK"] = os.path.join(TMP, "work")
os.environ["H3_RUN"] = os.path.join(TMP, "run")
os.environ["H3_MODELS"] = os.path.join(TMP, "models")
os.environ["PROTON_LAZY"] = "1"

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = str(ROOT / "scripts")
sys.path.insert(0, SCRIPTS_DIR)
import studio_server as ss  # noqa: E402
import downloader as dl  # noqa: E402
import banner_wave as bw  # noqa: E402


def test_1_banners_fast_preset_and_models_txt():
    assert "banners_fast" in dl.PRESETS
    groups = dl.PRESETS["banners_fast"]["groups"]
    assert groups == ["image", "krea_te", "kedit2", "anime"]
    assert "video" not in groups
    assert "video" not in dl.FOLLOW.get("banners_fast", [])
    assert "writer" not in groups
    assert "sam" not in groups

    # Verify models.txt contains YuNet ONNX under @group image
    dl.MODELS_TXT = str(ROOT / "models.txt")
    parsed = dl.parse()
    img_g = next(g for g in parsed if g["id"] == "image")
    assert any(f["name"] == "face_detection_yunet_2023mar.onnx" and f["sub"] == "facedetect" for f in img_g["files"])

    # Verify CivitAI library ranking under banners_fast puts DesireX2/Hoseki/JANIMA & banner LoRAs first
    os.makedirs(dl.STATE_DIR, exist_ok=True)
    with open(os.path.join(dl.STATE_DIR, "models.json"), "w") as f:
        json.dump({
            "civitai/FinePorn_V_fp8.safetensors": {"version_id": 1, "folder": "diffusion_models"},
            "civitai/BSS_DesireX2_INT8_ConvRot.safetensors": {"version_id": 2, "folder": "diffusion_models"},
            "civitai/Hoseki_LustrousMix_animaBaseV1_v1.safetensors": {"version_id": 3, "folder": "diffusion_models"},
            "civitai/JANIMA29b_V1.1_bf16.safetensors": {"version_id": 4, "folder": "diffusion_models"},
        }, f)
    with open(os.path.join(dl.STATE_DIR, "loras.json"), "w") as f:
        json.dump({
            "civitai/random_extra.safetensors": {"version_id": 10},
            "civitai/lenovo_krea2.safetensors": {"version_id": 11},
            "civitai/RealisticSnapshotKrea2V2.safetensors": {"version_id": 12},
            "civitai/S1_Dramatic_Lighting_Anima_V1.safetensors": {"version_id": 13},
        }, f)
    with mock.patch.object(dl, "preset_id", return_value="banners_fast"):
        parsed_b = dl.parse()
    lib = next(g for g in parsed_b if g["id"] == "library")
    names = [f["name"].lower() for f in lib["files"]]
    # Top 3 must be the 3 banner checkpoints
    assert set(names[:3]) == {
        "bss_desirex2_int8_convrot.safetensors",
        "hoseki_lustrousmix_animabasev1_v1.safetensors",
        "janima29b_v1.1_bf16.safetensors",
    }
    # Next 3 must be the 3 banner LoRAs
    assert set(names[3:6]) == {
        "lenovo_krea2.safetensors",
        "realisticsnapshotkrea2v2.safetensors",
        "s1_dramatic_lighting_anima_v1.safetensors",
    }


def test_2_persistent_kept_cutout_cache_and_invalidation():
    cid = "char_test_01"
    cdir = os.path.join(ss.KEPT, "characters", cid)
    os.makedirs(cdir, exist_ok=True)
    front_p = os.path.join(cdir, "front.png")
    with open(front_p, "wb") as f:
        f.write(b"\x89PNG" + b"A" * 4096)

    # Create a source cutout in OUTPUT/studio/_work
    work_dir = os.path.join(ss.OUTPUT, "studio", "_work")
    os.makedirs(work_dir, exist_ok=True)
    src_cut = os.path.join(work_dir, "wave_cut_testchar_00001_.png")
    with open(src_cut, "wb") as f:
        f.write(b"\x89PNG" + b"B" * 4096)

    saved = ss._kept_cutout_save(cid, {"filename": "wave_cut_testchar_00001_.png", "subfolder": "studio/_work", "type": "output"}, "cutout")
    assert saved == {"filename": "cutout.png", "subfolder": f"characters/{cid}", "type": "kept"}

    # Remove ephemeral studio/_work copy — kept/ cache MUST still hit (0.0s across rentals!)
    os.remove(src_cut)
    hit_cut, hit_nude = ss._wave_find_cached_cutouts("testchar", want_neutral=False, needs_nude=False, char_id=cid)
    assert hit_cut is not None and hit_cut["type"] == "kept" and hit_cut["filename"] == "cutout.png"
    assert hit_nude is None

    # If front.png becomes newer than cutout.png, cache must auto-invalidate!
    cut_p = os.path.join(cdir, "cutout.png")
    old_t = time.time() - 300
    os.utime(cut_p, (old_t, old_t))
    now_t = time.time()
    os.utime(front_p, (now_t, now_t))
    stale_hit, _ = ss._kept_cutout_find(cid, want_neutral=False, needs_nude=False)
    assert stale_hit is None

    # Restore fresh mtime, then verify QA purge removes kept/ cutouts too
    os.utime(cut_p, (now_t + 5, now_t + 5))
    assert ss._kept_cutout_find(cid)[0] is not None
    purged = ss._qa_purge_cached_cutouts("testchar", char_id=cid)
    assert purged >= 1
    assert not os.path.exists(cut_p)


def test_3_zero_thrash_split_unet_and_fused_graphs():
    env = {
        "unets": {
            "krea2_turbo_fp8_scaled.safetensors": "krea2_turbo_fp8_scaled.safetensors",
            "civitai/bss_desirex2_int8_convrot.safetensors": "civitai/BSS_DesireX2_INT8_ConvRot.safetensors",
            "civitai/janima29b_v1.1_bf16.safetensors": "civitai/JANIMA29b_V1.1_bf16.safetensors",
        },
        "loras": {
            "krea2/krea2_identity_edit_v2.safetensors": "Krea2/krea2_identity_edit_v2.safetensors",
            "civitai/realisticsnapshotkrea2v2.safetensors": "civitai/RealisticSnapshotKrea2V2.safetensors",
            "civitai/lenovo_krea2.safetensors": "civitai/lenovo_krea2.safetensors",
            "civitai/s1_dramatic_lighting_anima_v1.safetensors": "civitai/S1_Dramatic_Lighting_Anima_V1.safetensors",
        },
        "upscalers": {
            "4x-animesharp.pth": "4x-AnimeSharp.pth",
        },
    }

    # 1. Stage 1 DesireX2 Pass 1 must load ONLY DesireX2 (ZERO Stock Krea node -> zero per-image UNET swap!)
    g1 = ss._banner_desirex_p1_graph("cut_rin.png", "bright prompt", 81001, "studio/_work/p1_rin", env)
    unet_nodes_1 = [n["inputs"]["unet_name"] for n in g1.values() if n["class_type"] == "UNETLoader"]
    assert unet_nodes_1 == ["civitai/BSS_DesireX2_INT8_ConvRot.safetensors"]
    assert g1["7"]["inputs"]["width"] == 1408 and g1["7"]["inputs"]["height"] == 704
    assert g1["14"]["inputs"]["steps"] == 8

    # 2. Stage 3 Fused Stock Krea Pass 2 + 1024px Face Lock must load ONLY ONE Stock Krea UNET shared by both branches!
    box = {"x": 1080.0, "y": 200.0, "width": 340.0, "height": 420.0, "score": 0.92}
    g3 = ss._banner_stock_p2_facelock_graph("p1_rin.png", "cut_rin.png", "p2 prompt", box, 81001, "studio/hero_banners/v2/rin", env)
    unet_nodes_3 = [n["inputs"]["unet_name"] for n in g3.values() if n["class_type"] == "UNETLoader"]
    assert unet_nodes_3 == ["krea2_turbo_fp8_scaled.safetensors"]
    assert g3["22"]["inputs"]["steps"] == 4 and g3["22"]["inputs"]["denoise"] == 0.18
    assert g3["28"]["inputs"]["width"] == 1024 and g3["28"]["inputs"]["height"] == 1024
    assert g3["35"]["inputs"]["steps"] == 8 and g3["35"]["inputs"]["denoise"] == 0.42
    assert g3["32"]["inputs"]["ref_boost"] == 1.55
    assert g3["40"]["class_type"] == "ImageCompositeMasked"

    # 3. Stage 4 Anime must resolve 4x-AnimeSharp.pth cleanly
    ga = ss._banner_anime_graph(
        "civitai/JANIMA29b_V1.1_bf16.safetensors",
        [["civitai/S1_Dramatic_Lighting_Anima_V1.safetensors", 0.40]],
        "bright anime", "", 89001, "studio/hero_banners/v2/jodie", env, steps=28,
    )
    assert ga["15"]["inputs"]["model_name"] == "4x-AnimeSharp.pth"
    assert ga["17"]["inputs"]["width"] == 2112 and ga["17"]["inputs"]["height"] == 1056
    assert ga["19"]["inputs"]["steps"] == 10 and ga["19"]["inputs"]["denoise"] == 0.36

    # 4. COMBO option extraction in banner_wave CLI
    assert bw.combo_options(["COMBO", {"multiselect": False, "options": ["4x-AnimeSharp.pth"]}]) == ["4x-AnimeSharp.pth"]
    assert bw.combo_options([["a.pth", "b.pth"]]) == ["a.pth", "b.pth"]


def test_4_cpu_first_face_detect_skips_sam3_and_falls_back_on_miss():
    from PIL import Image
    out_dir = os.path.join(ss.OUTPUT, "studio", "_work")
    os.makedirs(out_dir, exist_ok=True)
    img_p = os.path.join(out_dir, "sample_face.png")
    Image.new("RGB", (1408, 704), (180, 170, 160)).save(img_p)
    ref = {"filename": "sample_face.png", "subfolder": "studio/_work", "type": "output"}

    async def _run():
        # Case A: CPU hits -> ZERO ComfyUI/SAM 3 calls!
        fake_boxes = [{"x": 800.0, "y": 120.0, "width": 260.0, "height": 300.0, "score": 0.91}]
        with mock.patch.object(ss, "_detect_faces_cpu", return_value=(1408, 704, fake_boxes, "yunet_cpu")), \
             mock.patch.object(ss, "_wave_to_input_local", return_value="sample_face.png"), \
             mock.patch.object(ss, "_wave_queue_and_wait", new=mock.AsyncMock()) as m_sam3:
            inp, W, H, boxes = await ss._wave_sam3_detect_one(None, {"cancelled": False}, ref, allow_cpu=True)
            assert inp == "sample_face.png" and (W, H) == (1408, 704)
            assert boxes == fake_boxes
            assert m_sam3.await_count == 0

        # Case B: CPU returns 0 boxes -> seamlessly falls back to SAM 3!
        sam3_out = {"5": {"text": ['[{"x": 810, "y": 115, "width": 250, "height": 310, "score": 0.88}]']}}
        with mock.patch.object(ss, "_detect_faces_cpu", return_value=(1408, 704, [], "yunet_cpu")), \
             mock.patch.object(ss, "_wave_to_input_local", return_value="sample_face.png"), \
             mock.patch.object(ss, "_wave_queue_and_wait", new=mock.AsyncMock(return_value=sam3_out)) as m_sam3:
            _, _, _, boxes2 = await ss._wave_sam3_detect_one(None, {"cancelled": False}, ref, allow_cpu=True)
            assert m_sam3.await_count == 1
            assert len(boxes2) == 1 and boxes2[0]["x"] == 810.0

    asyncio.run(_run())


def test_5_violet_hair_warmer_preserves_bg_and_warms_violet_pixels():
    from PIL import Image
    p = os.path.join(TMP, "rin_synth.png")
    im = Image.new("RGB", (200, 300), (128, 128, 128))
    # Draw synthetic dark violet-cast hair patch in mid-region
    for y in range(40, 220):
        for x in range(50, 150):
            im.putpixel((x, y), (70, 50, 115))
    im.save(p)
    assert ss._cutout_fg_ratio(p) > 0.20
    _, changed = ss._warm_violet_hair_cutout(p, p, auto_only=False)
    assert changed == 180 * 100
    with Image.open(p) as warmed:
        # Background untouched
        assert warmed.getpixel((5, 5)) == (128, 128, 128)
        # Hair shifted to warm chestnut (R >= G >= B)
        r, g, b = warmed.getpixel((100, 100))
        assert r >= g >= b and b < 80
