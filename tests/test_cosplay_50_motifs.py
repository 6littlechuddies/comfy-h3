import importlib.util
import os
import sys
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRV_PATH = os.path.join(REPO, "scripts", "studio_server.py")


def _load_server():
    if "aiohttp" not in sys.modules:
        class _WebStub(types.ModuleType):
            middleware = staticmethod(lambda f: f)
            def __getattr__(self, name):
                return object
        ah = types.ModuleType("aiohttp")
        ah.web = _WebStub("aiohttp.web")
        ah.ClientSession = object
        ah.ClientTimeout = lambda *a, **k: None
        ah.WSMsgType = types.SimpleNamespace(TEXT=1, CLOSED=2, ERROR=3)
        ah.FormData = object
        sys.modules["aiohttp"] = ah
        sys.modules["aiohttp.web"] = ah.web
    spec = importlib.util.spec_from_file_location("studio_server_mod", SRV_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["studio_server_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


LIVE_50_COSPLAYS = [
    "ahry", "amelie", "arle", "asune", "bernie", "brigid", "bubbles", "camila",
    "cantara", "coca", "dell", "felicity", "fiona", "gwena", "gwennie", "harley",
    "huta", "kafra", "kaisa", "kasene", "larissa", "lucan", "lumi", "lupe",
    "makina", "marianne", "mavi", "mika", "mirka", "namiko", "natasha", "nicolette",
    "nox", "oleane", "ori", "pau", "peachie", "pola", "pura", "rangi",
    "robyn", "rova", "ruki", "sabra", "somra", "sylke", "tiva", "tohsake",
    "tsuna", "vera",
]

EXPECTED_RECASTS = {"asune", "mika", "ori", "rangi", "somra", "tiva", "tsuna"}


def test_all_50_live_cosplays_curated_no_dupes():
    srv = _load_server()
    assert len(LIVE_50_COSPLAYS) == 50
    assert len(set(LIVE_50_COSPLAYS)) == 50
    for slug in LIVE_50_COSPLAYS:
        assert slug in srv._WAVE_COSPLAY_MOTIFS, f"Missing curated motif entry: {slug}"
        entry = srv._WAVE_COSPLAY_MOTIFS[slug]
        assert entry.get("ethnicity", "").strip(), f"Empty ethnicity for {slug}"
        assert entry.get("keep_always", "").strip(), f"Empty keep_always for {slug}"
        assert entry.get("costume_kink", "").strip(), f"Empty costume_kink for {slug}"


def test_ethnicity_priority_ignores_generic_skin_fillers():
    srv = _load_server()
    # Generic state fillers like 'fair skin' / 'pale skin' must NOT shadow curated ethnicities
    for slug, filler, expected in [
        ("somra", "fair skin", "Mexican Latina"),
        ("lupe", "pale skin", "Japanese"),
        ("tsuna", "fair skin", "Japanese"),
        ("ori", "fair skin", "Japanese"),
        ("tohsake", "fair skin", "Japanese"),
        ("mirka", "Black", "dark-skinned Black athletic"),
        ("ahry", "East Asian", "Korean"),
        ("huta", "East Asian", "Chinese East Asian"),
    ]:
        out = srv._wave_extract_motifs({"name": slug.title(), "ethnicity": filler}, slug)
        assert out["ethnicity"] == expected, f"{slug}: got {out['ethnicity']!r}, expected {expected!r}"

    # Per-character explicit motifs.ethnicity override still wins
    ov = srv._wave_extract_motifs({"name": "Somra", "ethnicity": "fair skin", "motifs": {"ethnicity": "Colombian Latina"}}, "somra")
    assert ov["ethnicity"] == "Colombian Latina"


def test_recast_targets_complete():
    srv = _load_server()
    actual_recasts = {
        slug for slug in LIVE_50_COSPLAYS
        if srv._WAVE_COSPLAY_MOTIFS[slug].get("recast_ethnicity", "").strip()
    }
    assert actual_recasts == EXPECTED_RECASTS, f"Recast set mismatch: {actual_recasts ^ EXPECTED_RECASTS}"


def test_neutral_cutout_preserves_pushed_up_sunglasses_and_motifs():
    srv = _load_server()
    env = {"unets": {}, "loras": {}}
    for slug, needle in [
        ("coca", "aviator sunglasses pushed up"),
        ("ori", "orange-tinted sunglasses pushed up"),
        ("arle", "black eyepatch with red cross"),
        ("mirka", "tall white rabbit ears"),
        ("pau", "red devil horns"),
    ]:
        dna = srv._wave_classify_dna({"name": slug.title(), "source": "Cosplay", "ethnicity": "fair skin"}, True, None)
        g = srv._wave_neutral_cutout_graph("cut.png", slug, dna, env)
        prompt = g["12"]["inputs"]["prompt"]
        assert needle in prompt.lower(), f"{slug} neutral cutout missing {needle!r}: {prompt}"


def test_motifs_or_headband_token_expands_safely():
    srv = _load_server()
    pau_dna = srv._wave_classify_dna({"name": "Pau", "source": "Cosplay of Power"}, True, None)
    filled_cos = srv._wave_fill_tokens("wearing {motifs_or_headband} and stockings", pau_dna)
    assert "red devil horns" in filled_cos.lower()
    assert "bunny ears headband" not in filled_cos.lower()

    reg_dna = srv._wave_classify_dna({"name": "Celia", "bio": "Warm modern woman"}, True, None)
    filled_reg = srv._wave_fill_tokens("wearing {motifs_or_headband} and stockings", reg_dna)
    assert "cute black bunny ears headband" in filled_reg.lower()


if __name__ == "__main__":
    test_all_50_live_cosplays_curated_no_dupes()
    test_ethnicity_priority_ignores_generic_skin_fillers()
    test_recast_targets_complete()
    test_neutral_cutout_preserves_pushed_up_sunglasses_and_motifs()
    test_motifs_or_headband_token_expands_safely()
    print("ALL 5 COSPLAY-50 MOTIF & ETHNICITY TESTS PASSED!")
