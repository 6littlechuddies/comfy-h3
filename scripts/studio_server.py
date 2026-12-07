"""H3 Studio helper API (runs next to ComfyUI, reached through Caddy at /studio-api/*).

  GET/PUT /studio-api/state/<name>   remembered settings, presets, timings (JSON files, backed up to B2)
  POST    /studio-api/upload         save a file from your computer into ComfyUI's input folder
  POST    /studio-api/to-input       copy a generated file (output folder) into the input folder
  GET     /studio-api/recent         newest generated files, for the tray
  POST    /studio-api/finish         trim / join / loop / export a video with ffmpeg (background job)
  GET     /studio-api/finish/<id>    job progress + result
  GET     /studio-api/cost           what this rental has cost so far (via the Vast API)
"""
import asyncio, hashlib, html, json, math, os, random, re, shutil, subprocess, tarfile, time, uuid
import aiohttp
from urllib.parse import urlparse, quote, unquote
from aiohttp import web

COMFY_DIR = os.environ.get("COMFY_DIR", "/opt/ComfyUI")
# On your own PC (H3_LOCAL=1, "2 - Start Studio.bat") ComfyUI Desktop keeps its folders elsewhere: each can be set on its own
LOCAL = os.environ.get("H3_LOCAL") == "1"
INPUT = os.environ.get("H3_INPUT") or os.path.join(COMFY_DIR, "input")
OUTPUT = os.environ.get("H3_OUTPUT") or os.path.join(COMFY_DIR, "output")
TEMP = os.environ.get("H3_TEMP") or os.path.join(COMFY_DIR, "temp")
MODELS = os.environ.get("H3_MODELS") or os.path.join(COMFY_DIR, "models")
# ComfyUI empties its temp folder every time it starts (and the watchdog restarts it after a crash), so anything that has
# to outlive that — the Proton login, imports arriving, exports being built, training runs — lives here instead
WORK = os.environ.get("H3_WORK") or os.path.expanduser("~/.h3/work")
os.makedirs(WORK, mode=0o700, exist_ok=True)
STATE = os.environ.get("H3_STATE") or os.path.join(COMFY_DIR, "user", "default", "studio")
PORT = int(os.environ.get("STUDIO_PORT", "18190"))
MEDIA = {"image": (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"),
         "video": (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi"),
         "audio": (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus")}
NAME_OK = re.compile(r"^[a-z0-9_-]{1,40}$")
KEPT = os.path.join(STATE, "kept")  # files that must survive rentals (characters, style previews); backed up with settings
KEPT_PATH_OK = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+){0,4}$")
HTTPS_FILE = "/opt/h3/run/https_url"
LORAS = os.path.join(MODELS, "loras")
LORA_REG = os.path.join(STATE, "loras.json")  # your LoRA library: re-downloaded automatically on every new rental
MODEL_REG = os.path.join(STATE, "models.json")  # your own checkpoints (Krea 2 / Anima fine-tunes…): same, re-downloaded each rental
JOBS: dict[str, dict] = {}
os.makedirs(KEPT, exist_ok=True)


def kind_of(name: str) -> str | None:
    n = name.lower()
    return next((k for k, exts in MEDIA.items() if n.endswith(exts)), None)


def safe_join(root: str, *parts: str) -> str:
    p = os.path.realpath(os.path.join(root, *parts))
    if not p.startswith(os.path.realpath(root) + os.sep):
        raise web.HTTPBadRequest(text="bad path")
    return p


def folder(t: str) -> str:
    roots = {"output": OUTPUT, "input": INPUT, "temp": TEMP, "kept": KEPT}
    if t not in roots:
        raise web.HTTPBadRequest(text="bad type")
    return roots[t]


def probe(path: str) -> dict:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                           capture_output=True, text=True, timeout=30)
        d = json.loads(r.stdout or "{}")
    except Exception:
        return {}
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
    dur = float(d.get("format", {}).get("duration") or 0)
    out = {"duration": round(dur, 3), "has_audio": bool(a)}
    if v:
        out |= {"width": v.get("width"), "height": v.get("height")}
    return out


def unique_input_name(name: str) -> str:
    base, ext = os.path.splitext(re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(name)) or "file")
    cand = f"studio_{base}{ext}"
    i = 1
    while os.path.exists(os.path.join(INPUT, cand)):
        cand = f"studio_{base}_{i}{ext}"; i += 1
    return cand


# ------------------------------------------------------------------ state
async def get_state(req):
    name = req.match_info["name"]
    if not NAME_OK.match(name): raise web.HTTPBadRequest()
    p = os.path.join(STATE, name + ".json")
    if not os.path.exists(p): return web.json_response(None)
    with open(p) as f: return web.json_response(json.load(f))


# when you last changed your work (characters, settings, presets…): backups are named by it, and "newest" means this — not
# when a machine happened to upload. A machine that restored an old copy uploads it with the old time, so it never wins.
STAMP_FILE = os.path.join(STATE, "last_change.txt")
WORK_STATE = {"characters", "scenes", "presets", "scene_presets", "lora_sets", "my_recipes", "settings", "styles", "loras", "models", "pose_blueprints",
              "prefs", "edit_chats", "favorites", "inspo", "wordbank", "site_addr", "site_media", "speed", "plans", "chat_tests", "wave_presets", "qa_fix_queue"}


def last_change() -> float:
    try: return float(open(STAMP_FILE).read().strip() or 0)
    except (OSError, ValueError): return 0.0


def set_last_change(t: float | None = None) -> None:
    os.makedirs(STATE, exist_ok=True)
    with open(STAMP_FILE + ".tmp", "w") as f: f.write(str(t if t is not None else time.time()))
    os.replace(STAMP_FILE + ".tmp", STAMP_FILE)


async def put_state(req):
    name = req.match_info["name"]
    if not NAME_OK.match(name): raise web.HTTPBadRequest()
    data = await req.json()
    p = os.path.join(STATE, name + ".json")
    new = json.dumps(data)
    try: same = open(p).read() == new
    except OSError: same = False
    if same: return web.json_response({"ok": True})  # nothing changed (the Studio re-saves on load): not a change of yours
    with open(p + ".tmp", "w") as f: f.write(new)
    os.replace(p + ".tmp", p)
    if name in WORK_STATE: set_last_change()
    return web.json_response({"ok": True})


# ------------------------------------------------------------------ files
async def delete_output(req):
    """delete one result file (Results → Delete), or {files: [...]} several (Storage → clean up); only inside ComfyUI's
    output folder. Gone for good: also out of the catalog notes and the drive backup's results (a restore would bring
    them back otherwise) — deleted outright, not into the drive's trash."""
    d = await req.json()
    many = d["files"][:5000] if isinstance(d.get("files"), list) else [d]
    meta = _state_json("catalog_meta", {}) or {}
    meta_changed, cloud, n = False, [], 0
    studio_dir = os.path.abspath(os.path.join(OUTPUT, "studio"))
    for f in many:
        if not isinstance(f, dict): continue
        sub, fn = str(f.get("subfolder") or ""), str(f.get("filename") or "")
        if not fn or "/" in fn or fn.startswith("."):
            if len(many) == 1: raise web.HTTPBadRequest(text="bad name")
            continue
        try: p = safe_join(OUTPUT, sub, fn) if sub else safe_join(OUTPUT, fn)
        except web.HTTPException:
            continue
        try: os.remove(p)
        except FileNotFoundError: pass
        n += 1
        if isinstance(meta, dict) and meta.pop(f"{sub}/{fn}", None) is not None: meta_changed = True
        if os.path.abspath(p).startswith(studio_dir + os.sep):
            rel_c = os.path.relpath(os.path.abspath(p), studio_dir).replace(os.sep, "/")
            cloud.append(rel_c)
            CLOUD_DELETED.add(rel_c)
            CLOUD_INDEX.pop(rel_c, None)
            ct = _cloud_thumb_path(rel_c)
            if ct:
                try: os.remove(ct)
                except OSError: pass
    if meta_changed: _state_write("catalog_meta", meta)
    if cloud: _cloud_save_index()
    _CAT["at"] = 0.0
    if cloud and _proton_on():
        folder_ = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
        async def _cloud_delete():
            try:
                await _proton_setup()
                if len(cloud) == 1:
                    await _rclone("deletefile", "--drive-use-trash=false", f"proton:{folder_}/results/{cloud[0]}", timeout=120)
                else:  # one rclone run for the lot
                    lst = os.path.join(STATE, f".delete-{uuid.uuid4().hex[:8]}.txt")
                    os.makedirs(STATE, exist_ok=True)
                    with open(lst, "w") as fh: fh.write("\n".join(cloud))
                    try: await _rclone("delete", "--drive-use-trash=false", "--files-from-raw", lst, f"proton:{folder_}/results", timeout=1800)
                    finally:
                        try: os.remove(lst)
                        except OSError: pass
            except Exception as e:  # noqa: BLE001
                print("!! deleting from the backup:", _redact(str(e))[:200], flush=True)
        _spawn(_cloud_delete())
    return web.json_response({"ok": True, "deleted": n})


async def upload(req):
    reader = await req.multipart()
    field = await reader.next()
    if field is None or field.name != "file": raise web.HTTPBadRequest(text="no file")
    name = unique_input_name(field.filename or "upload")
    if not kind_of(name): raise web.HTTPBadRequest(text="unsupported file type")
    dest = os.path.join(INPUT, name)
    with open(dest, "wb") as f:
        while chunk := await field.read_chunk(1 << 20):
            f.write(chunk)
    if req.query.get("convert") == "wav":  # e.g. a voice clip recorded in the browser (webm/ogg) -> wav
        wav = os.path.splitext(dest)[0] + ".wav"
        p = await asyncio.create_subprocess_exec("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", dest, "-ar", "48000", "-ac", "2", wav)
        await p.wait()
        if p.returncode != 0 or not os.path.exists(wav): raise web.HTTPBadRequest(text="could not convert the recording")
        os.remove(dest); dest = wav; name = os.path.basename(wav)
    return web.json_response({"name": name, "kind": kind_of(name), **(probe(dest) if kind_of(name) != "image" else {})})


async def to_input(req):
    d = await req.json()
    src = safe_join(folder(d.get("type", "output")), d.get("subfolder", ""), d["filename"])
    if d.get("type", "output") == "output": await _cloud_ensure_path(src)
    if not os.path.isfile(src): raise web.HTTPNotFound()
    if d.get("type") == "input" and not d.get("subfolder"):
        name = d["filename"]
    else:
        name = unique_input_name(d["filename"])
        shutil.copy2(src, os.path.join(INPUT, name))
        _remember_input(name, {"type": d.get("type", "output"), "subfolder": d.get("subfolder", ""), "filename": d["filename"]})
    k = kind_of(name)
    return web.json_response({"name": name, "kind": k, **(probe(os.path.join(INPUT, name)) if k != "image" else {})})


def _remember_input(name: str, source: dict):
    """where each input copy came from (kept/…, output/…) — a later rental can make the copy again when a chat, a remix or a
    setting still names it (backups carry this list, not the input folder)"""
    try:
        m = _state_json("input_sources", {}) or {}
        m[name] = source
        if len(m) > 5000: m = dict(list(m.items())[-4000:])
        _state_write("input_sources", m)
    except Exception as e:  # noqa: BLE001
        print("!! input_sources:", e, flush=True)


async def inputs_ensure(req):
    """POST {names} → make missing input files again from where they came from; returns the ones that can't be"""
    d = await req.json()
    names = [n for n in (d.get("names") or []) if isinstance(n, str) and n and "/" not in n and ".." not in n][:64]
    srcs = _state_json("input_sources", {}) or {}
    missing = []
    for n in names:
        dest = os.path.join(INPUT, n)
        if os.path.isfile(dest): continue
        s_ = srcs.get(n)
        try:
            src = safe_join(folder(s_.get("type", "output")), s_.get("subfolder", ""), s_["filename"]) if isinstance(s_, dict) and s_.get("filename") else None
        except web.HTTPException:
            src = None
        if src and not os.path.isfile(src) and isinstance(s_, dict) and s_.get("type", "output") == "output":
            await _cloud_ensure_path(src)
        if src and os.path.isfile(src):
            shutil.copy2(src, dest); continue
        missing.append(n)
    return web.json_response({"missing": missing})


def _public_host(host: str) -> bool:
    """a web address on the internet (not this rental, not a private network) — so a dropped link can't reach inside"""
    import ipaddress, socket
    if os.environ.get("STUDIO_TEST_LOCAL_FETCH") == "1": return True  # tests only
    try:
        for fam, _, _, _, sa in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(sa[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast: return False
        return True
    except (OSError, ValueError):
        return False


async def _read_upto(r, limit: int) -> bytes:
    """the whole body, up to limit+1 bytes (aiohttp's read(n) hands back only what's arrived so far — often just the first chunk)"""
    buf = bytearray()
    async for chunk in r.content.iter_chunked(1 << 16):
        buf += chunk
        if len(buf) > limit: break
    return bytes(buf)


def _image_ok(path: str) -> bool:
    """the file decodes all the way through (not cut short, not a web page saved as .jpg)"""
    try:
        from PIL import Image
        with Image.open(path) as im: im.load()
        return True
    except Exception:  # noqa: BLE001
        return False


async def fetch_image(req):
    """POST {url} → a picture dragged in from another tab (Pinterest, Instagram, any site): the image itself, or the page's
    main picture (og:image) when the link is a page like a Pinterest pin. Saved as an input file."""
    import hashlib, html as _html
    d = await req.json()
    url = str(d.get("url") or "").strip()
    if not re.match(r"^https?://", url, re.I): raise web.HTTPBadRequest(text="That isn't a web link")
    hdrs = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15", "Accept": "image/*,text/html;q=0.9,*/*;q=0.5"}
    fallback = None
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as s:
        for hop in range(4):
            host = urlparse(url).hostname or ""
            if not await asyncio.to_thread(_public_host, host): raise web.HTTPBadRequest(text="That address isn't on the public web")
            async with s.get(url, headers=hdrs, allow_redirects=True, max_redirects=5) as r:
                if r.status != 200:
                    if fallback: url, fallback = fallback, None; continue
                    raise web.HTTPBadGateway(text=f"The site answered {r.status} for that picture")
                ct = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ct.startswith("image/"):
                    body = await _read_upto(r, 30 * 1024 * 1024)
                    if r.content_length and len(body) < r.content_length: raise web.HTTPBadGateway(text="The picture came through cut short — try again")
                    if len(body) > 30 * 1024 * 1024: raise web.HTTPRequestEntityTooLarge(max_size=30 * 1024 * 1024, actual_size=len(body))
                    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif"}.get(ct, ".jpg")
                    name = f"web_{hashlib.sha1(body).hexdigest()[:12]}{ext}"
                    dest = os.path.join(INPUT, name)
                    if not os.path.isfile(dest) or not _image_ok(dest):
                        with open(dest, "wb") as f: f.write(body)
                    if not _image_ok(dest):
                        try: os.remove(dest)
                        except OSError: pass
                        raise web.HTTPBadGateway(text="That picture came through broken (cut short or not really a picture) — try again")
                    if ext in (".webp", ".avif", ".gif"):  # one plain format for every model
                        from PIL import Image
                        png = os.path.splitext(dest)[0] + ".png"
                        try:
                            with Image.open(dest) as im: im.convert("RGB").save(png)
                            name = os.path.basename(png)
                        except Exception: pass  # noqa: BLE001
                    return web.json_response({"name": name, "kind": "image"})
                if ct in ("text/html", "application/xhtml+xml") and hop < 3:
                    page = (await _read_upto(r, 3 * 1024 * 1024)).decode(errors="ignore")
                    m = re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)(?::src)?["\'][^>]+content=["\']([^"\']+)', page, re.I) \
                        or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)', page, re.I)
                    if not m: raise web.HTTPBadRequest(text="That page has no main picture — open the picture itself and drag that")
                    url = _html.unescape(m.group(1))
                    # Pinterest serves smaller sizes in og:image; the original is under /originals/ (when it exists)
                    big = re.sub(r"(i\.pinimg\.com)/\d+x/", r"\1/originals/", url)
                    if big != url: fallback, url = url, big
                    continue
                raise web.HTTPBadRequest(text=f"That link isn't a picture ({ct or 'unknown type'})")
    raise web.HTTPBadRequest(text="Couldn't get a picture from that link")


def _make_board(srcs: list[str], dest: str, height: int = 1024, max_w: int = 3072):
    """several pictures of one character side by side (same height, on the first picture's background) — one picture
    the edit model can look at to see every angle at once"""
    from PIL import Image
    ims = [Image.open(p).convert("RGB") for p in srcs]
    h = height
    scaled = [im.resize((max(1, round(im.width * h / im.height)), h), Image.LANCZOS) for im in ims]
    total = sum(x.width for x in scaled) + 16 * (len(scaled) - 1)
    if total > max_w:  # too wide: shrink everything to fit
        f = max_w / total; h = max(256, round(h * f))
        scaled = [im.resize((max(1, round(im.width * h / im.height)), h), Image.LANCZOS) for im in ims]
        total = sum(x.width for x in scaled) + 16 * (len(scaled) - 1)
    bg = scaled[0].getpixel((2, 2))
    board = Image.new("RGB", (total, h), bg)
    x = 0
    for im in scaled:
        board.paste(im, (x, 0)); x += im.width + 16
    board.save(dest)


async def make_board(req):
    """POST {files: [FileRef…]} → one input picture with all of them side by side (Create: the whole character sheet)"""
    d = await req.json()
    files = [f for f in (d.get("files") or []) if isinstance(f, dict) and f.get("filename")][:9]
    if not files: raise web.HTTPBadRequest(text="no pictures")
    srcs = []
    for f in files:
        p = safe_join(folder(f.get("type", "output")), f.get("subfolder", ""), f["filename"])
        srcs.append(p)
    await _cloud_ensure_many(srcs)
    for f, p in zip(files, srcs):
        if not os.path.isfile(p): raise web.HTTPNotFound(text=f"{f['filename']} not found")
    import hashlib
    key = hashlib.sha1("|".join(f"{p}:{os.path.getmtime(p)}" for p in srcs).encode()).hexdigest()[:12]
    name = f"board_{key}.png"
    dest = os.path.join(INPUT, name)
    if not os.path.isfile(dest): await asyncio.to_thread(_make_board, srcs, dest)
    return web.json_response({"name": name, "kind": "image"})


async def recent(req):
    limit = int(req.query.get("limit", "40"))
    items = []
    seen_rel: set[str] = set()
    studio_root = os.path.join(OUTPUT, "studio")
    for root, _, files in os.walk(studio_root):
        if _CAT_SKIP.search(os.path.relpath(root, OUTPUT).replace(os.sep, "/")): continue
        for fn in files:
            k = kind_of(fn)
            if not k or _WORK_FILE.match(fn): continue
            p = os.path.join(root, fn)
            rel_s = os.path.relpath(p, studio_root).replace(os.sep, "/")
            seen_rel.add(rel_s)
            items.append((os.path.getmtime(p), fn, os.path.relpath(root, OUTPUT).replace(os.sep, "/"), k))
    for rel, meta in _cloud_load_index().items():
        if rel in seen_rel or rel in CLOUD_DELETED or _is_result_junk(rel): continue
        sub_part, fn = (rel.rsplit("/", 1) if "/" in rel else ("", rel))
        sub = f"studio/{sub_part}" if sub_part else "studio"
        k = meta.get("kind") or kind_of(fn)
        if not k: continue
        items.append((float(meta.get("mtime") or 0), fn, sub, k))
    items.sort(reverse=True)
    return web.json_response([{"filename": f, "subfolder": s, "type": "output", "kind": k, "mtime": m} for m, f, s, k in items[:limit]])


# ------------------------------------------------------------------ kept files (survive rentals)
def kept_path(path: str) -> str:
    if not KEPT_PATH_OK.match(path) or ".." in path: raise web.HTTPBadRequest(text="bad path")
    return safe_join(KEPT, path)


async def keep(req):
    set_last_change()
    d = await req.json()
    src_ref, dest = d["from"], kept_path(d["path"])
    src = safe_join(folder(src_ref.get("type", "output")), src_ref.get("subfolder", ""), src_ref["filename"])
    if src_ref.get("type", "output") == "output": await _cloud_ensure_path(src)
    if not os.path.isfile(src): raise web.HTTPNotFound()
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.copy2(src, dest)
    rel = os.path.relpath(dest, KEPT)
    return web.json_response({"filename": os.path.basename(rel), "subfolder": os.path.dirname(rel), "type": "kept"})


async def get_kept(req):
    p = kept_path(req.match_info["path"])
    if not os.path.isfile(p): raise web.HTTPNotFound()
    return web.FileResponse(p, headers={"Cache-Control": "no-cache"})


async def del_kept(req):
    p = kept_path(req.match_info["path"])
    if os.path.isdir(p): shutil.rmtree(p)
    elif os.path.isfile(p): os.remove(p)
    return web.json_response({"ok": True})


async def https_link(req):
    try:
        with open(HTTPS_FILE) as f: url = f.read().strip()
    except OSError:
        url = ""
    return web.json_response({"url": url or None})


# ------------------------------------------------------------------ LoRA library (survives rentals)
def load_reg() -> dict:
    """your LoRA library: file name → details (anything that isn't a proper entry is left out)"""
    try:
        with open(LORA_REG) as f: d = json.load(f)
    except Exception:
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def load_models() -> dict:
    try: return json.load(open(MODEL_REG))
    except (OSError, ValueError): return {}


def save_models(reg: dict):
    with open(MODEL_REG + ".tmp", "w") as f: json.dump(reg, f, indent=1)
    os.replace(MODEL_REG + ".tmp", MODEL_REG)


async def my_models(req):
    """your own checkpoints, by family: [{name, title, version, family, folder, here, downloading, progress, step, problem}]"""
    out = []
    # Check BOTH boot downloader (downloads.json) AND live background/restore fetches (LORA_JOBS) so the UI never lies "(downloading...)"!
    errs: dict = {}
    dl_active: set = set()
    dl_prog: dict = {}
    dl_step: dict = {}
    dl_later: set = set()
    try:
        for f in json.load(open(os.path.join(H3_RUN, "downloads.json"))).get("files") or []:
            bn = os.path.basename(str(f.get("n") or ""))
            if not bn: continue
            if f.get("err"): errs[bn] = str(f["err"])
            st = str(f.get("st") or "")
            if st in ("active", "queued", "stalled", "waiting", "downloading", "checking"):
                dl_active.add(bn)
                tot = f.get("t") or f.get("sz") or 0
                got = f.get("g") if f.get("g") is not None else (f.get("got") or 0)
                if tot: dl_prog[bn] = round(min(1.0, got / max(1, tot)), 3)
                if st == "stalled": dl_step[bn] = "stalled"
                elif st in ("waiting", "queued") and not got: dl_step[bn] = "waiting in queue"
            elif st == "later":
                dl_later.add(bn)
    except (OSError, ValueError): pass
    # Index latest LORA_JOBS entry per version_id / target_rel / filename
    job_by_vid: dict = {}
    job_by_rel: dict = {}
    for j in LORA_JOBS.values():
        if j.get("version_id") is not None: job_by_vid[str(j["version_id"])] = j
        if j.get("target_rel"): job_by_rel[str(j["target_rel"])] = j
        if j.get("name"): job_by_rel[str(j["name"])] = j
    for rel, x in load_models().items():
        here = os.path.isfile(os.path.join(MODELS, x.get("folder", "diffusion_models"), rel))
        bn = os.path.basename(rel)
        vid = str(x.get("version_id")) if x.get("version_id") is not None else ""
        lj = job_by_rel.get(rel) or (job_by_vid.get(vid) if vid else None)
        downloading = False
        progress = None
        step = None
        problem = None
        if not here:
            if lj and lj.get("status") == "running":
                downloading = True
                progress = float(lj.get("progress") or 0.0)
                if lj.get("step"): step = str(lj["step"])
            elif bn in dl_active:
                downloading = True
                if bn in dl_prog: progress = dl_prog[bn]
                if bn in dl_step: step = dl_step[bn]
            elif lj and lj.get("status") == "error" and lj.get("error"):
                problem = str(lj["error"])
            elif errs.get(bn):
                problem = errs[bn]
            elif bn in dl_later:
                step = "paused (Later in Downloads)"
        out.append({"name": rel, "title": x.get("title", rel), "version": x.get("version", ""), "family": x.get("family", "other"),
                    "folder": x.get("folder", "diffusion_models"), "base": x.get("base", ""), "here": here, "model_id": x.get("model_id"), "version_id": x.get("version_id"),
                    **({"downloading": True} if downloading else {}),
                    **({"progress": progress} if progress is not None else {}),
                    **({"step": step} if step else {}),
                    **({"problem": problem} if problem else {})})
    return web.json_response({"items": out})


async def fetch_models(req):
    """POST: start downloading one missing checkpoint ({name}) or all missing checkpoints immediately."""
    try: d = await req.json()
    except Exception: d = {}
    want = str(d.get("name") or "").strip()
    reg = load_models()
    subset = {want: reg[want]} if want and want in reg else reg
    started, skipped = _fetch_missing_models(subset, now=True)
    return web.json_response({"started": started, "skipped": skipped, "key": bool(civitai_token())})


async def forget_model(req):
    d = await req.json(); rel = str(d.get("name") or "")
    reg = load_models()
    x = reg.pop(rel, None)
    if x is None: return web.json_response({"error": "Not in your models"}, status=404)
    save_models(reg)
    _forget("models", rel)
    if d.get("delete"):
        try: os.remove(safe_join(os.path.join(MODELS, x.get("folder", "diffusion_models")), rel))
        except (OSError, web.HTTPException): pass
    return web.json_response({"ok": True})


def save_reg(reg: dict):
    with open(LORA_REG + ".tmp", "w") as f: json.dump(reg, f, indent=1)
    os.replace(LORA_REG + ".tmp", LORA_REG)


def family(base: str) -> str:
    b = (base or "").lower()
    if "anima" in b: return "anima"
    if re.search(r"krea\s*-?\s*2", b): return "krea2"
    if "qwen" in b: return "qwen"
    if "minimax" in b or b.startswith("h3"): return "h3"
    # other video models: their LoRAs don't run here, but their example clips and prompts are worth copying
    if re.search(r"wan\b|wan video|hunyuan|ltx|mochi|cogvideo|\bsvd\b|kling|video", b): return "video"
    if any(k in b for k in ("sdxl", "pony", "illustrious", "noob")): return "sdxl"
    if not b: return "unknown"
    return "other"


def scan_loras() -> list[dict]:
    """every LoRA on disk, with what we know about it (our registry + LoRA Manager's .metadata.json)"""
    reg, changed, out = load_reg(), False, []
    for root, _, files in os.walk(LORAS):
        for fn in files:
            if not fn.endswith((".safetensors", ".pt", ".ckpt")): continue
            rel = os.path.relpath(os.path.join(root, fn), LORAS).replace(os.sep, "/")
            info = reg.get(rel)
            meta_p = os.path.join(root, os.path.splitext(fn)[0] + ".metadata.json")
            if not info and os.path.exists(meta_p):  # downloaded with the LoRA Manager page -> remember it too
                try:
                    m = json.load(open(meta_p))
                    c = m.get("civitai") or {}
                    vid = c.get("id") or m.get("civitai_version_id")
                    if vid:
                        info = {"version_id": int(vid), "model_id": c.get("modelId"), "title": m.get("model_name") or c.get("model", {}).get("name") or fn,
                                "base": m.get("base_model") or c.get("baseModel") or ""}
                        reg[rel] = info; changed = True
                except Exception:
                    pass
            info = info or {}
            guess = "MiniMax H3" if re.search(r"minimax|(^|[_/-])h3", rel, re.I) else "Qwen" if "qwen" in rel.lower() else ""
            out.append({"name": rel, "title": info.get("title") or os.path.splitext(fn)[0], "base": info.get("base") or guess,
                        "family": family(info.get("base") or guess), "trigger": info.get("trigger", ""), "tips": info.get("tips") or {}, "role": ("detail" if (info.get("role") == "character" and REALISM_RE.search(f"{info.get('title') or ''} {rel}")) else info.get("role")) or lora_role(None, info.get("title") or "", rel), "remembered": bool(info.get("version_id") or info.get("backed_up")),
                        "size_mb": round(os.path.getsize(os.path.join(root, fn)) / 1e6)})
    if changed: save_reg(reg)
    return sorted(out, key=lambda x: x["name"].lower())


async def fetch_missing_loras(req):
    """LoRAs a job wanted that aren't here: download the ones your library knows (now, in the background); say which it doesn't"""
    names = [str(x) for x in (await req.json()).get("names", [])][:40]
    reg = load_reg()
    by_base = {os.path.basename(k).lower(): k for k in reg}
    want, unknown = {}, []
    for n in names:
        rel = n.replace("\\", "/")
        key = rel if rel in reg else by_base.get(os.path.basename(rel).lower())
        if key: want[key] = reg[key]
        else: unknown.append(os.path.basename(rel).rsplit(".", 1)[0])
    before = set(LORA_JOBS)
    _fetch_missing_loras(want, now=True)
    started = [k for k in want if not os.path.isfile(os.path.join(LORAS, k))]
    return web.json_response({"downloading": [os.path.basename(k).rsplit(".", 1)[0] for k in started], "unknown": unknown,
                              "jobs": [j for j in LORA_JOBS if j not in before], "key": bool(civitai_token())})

async def list_loras(req):
    return web.json_response(scan_loras())


def civitai_ids(url: str) -> tuple[int | None, int | None]:
    v = re.search(r"modelVersionId=(\d+)", url) or re.search(r"/api/download/models/(\d+)", url) or re.search(r"/model-versions/(\d+)", url)
    m = re.search(r"/models/(\d+)", url)
    return (int(v.group(1)) if v else None), (int(m.group(1)) if m and "/api/download/" not in url else None)


LORA_JOBS: dict[str, dict] = {}
CIVITAI = os.environ.get("STUDIO_CIVITAI_BASE", "https://civitai.com")  # overridable for tests


KEY_FILE = os.path.join(STATE, "civitai_key")


CIVITAI_KEYS_FILE = os.environ.get("CIVITAI_KEYS_FILE") or os.path.expanduser("~/.h3/civitai_keys.txt")
CIVITAI_GOOD: dict = {"key": ""}  # the key that last worked: tried first next time


def civitai_tokens() -> list[str]:
    """every CivitAI key: the template (CIVITAI_TOKEN / CIVITAI_TOKENS / CIVITAI_API_KEY, several separated by commas),
    the one pasted into the Studio, and civitai_keys.txt (or any key file) on your drive. The last one that worked first."""
    raw = ",".join(os.environ.get(n, "") for n in sorted(os.environ) if re.fullmatch(r"CIVITAI_(TOKENS?|API_KEY)(_?\d+)?", n))
    for p in (KEY_FILE, CIVITAI_KEYS_FILE):
        try:
            with open(p) as f: raw += "," + f.read()
        except OSError:
            pass
    out: list[str] = []
    for k in re.split(r"[\s,;]+", raw):
        if re.fullmatch(r"[A-Za-z0-9_-]{20,128}", k or "") and not k.startswith("hf_") and k not in out: out.append(k)
    if CIVITAI_GOOD["key"] in out: out.remove(CIVITAI_GOOD["key"]); out.insert(0, CIVITAI_GOOD["key"])
    return out


def civitai_token() -> str:
    t = civitai_tokens()
    return t[0] if t else ""


def civitai_auth() -> dict:
    token = civitai_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


# ------------------------------------------------------------------ storage page
STORAGE: dict = {"at": 0.0, "drive": None, "busy": False}


def _dir_bytes(path: str) -> tuple[int, int]:
    n = b = 0
    for dp, _, fs in os.walk(path):
        for f in fs:
            try: b += os.lstat(os.path.join(dp, f)).st_size; n += 1
            except OSError: pass
    return b, n


async def _drive_storage() -> dict | None:
    """your drive: how full it is, its trash, the Studio's folder and its exports (rclone; a few seconds)"""
    if not _proton_on(): return None
    folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
    out: dict = {"name": _cloud(), "folder": folder}
    try:
        await _proton_setup()
        (rc1, about), (rc2, size), (rc3, ex), (rc4, top) = await asyncio.gather(
            _rclone("about", "proton:", "--json", timeout=60),
            _rclone("size", f"proton:{folder}", "--json", timeout=120),
            _rclone("lsjson", f"proton:{folder}/exports", timeout=60),
            _rclone("lsjson", f"proton:{folder}", "--files-only", timeout=60))
        def js(t: str, a: str = "{", b: str = "}"):
            try: return json.loads(t[t.index(a): t.rindex(b) + 1])
            except ValueError: return None
        if rc1 == 0 and (a := js(about)): out.update({k: a.get(k) for k in ("total", "used", "trashed", "free")})
        if rc2 == 0 and (z := js(size)): out.update(studio_bytes=z.get("bytes"), studio_files=z.get("count"))
        if rc3 == 0 and isinstance(e := js(ex, "[", "]"), list):
            out["exports"] = sorted(({"name": f.get("Name"), "size": f.get("Size", 0), "when": f.get("ModTime", "")} for f in e if not f.get("IsDir")),
                                    key=lambda f: f["when"], reverse=True)
        if rc4 == 0 and isinstance(tf := js(top, "[", "]"), list):
            top_map = {str(f.get("Name") or ""): int(f.get("Size") or 0) for f in tf if not f.get("IsDir")}
            CLOUD_META["legacy_bundle_bytes"] = top_map.get("results.tar", 0)
            out["legacy_bundle_bytes"] = top_map.get("results.tar", 0)
            out["thumbs_bundle_bytes"] = top_map.get("thumbs.tar", 0)
            out["recent_bundle_bytes"] = top_map.get("recent.tar", 0)
    except Exception as e:  # noqa: BLE001
        out["error"] = _redact(str(e))[:200]
    return out


async def storage(req):
    """GET (?refresh=1) → the rental's disk (models / results / other), results by project, lazy cloud status, and your drive"""
    du = shutil.disk_usage(COMFY_DIR)
    (mb, _), (rb, rn), (ib, _) = await asyncio.gather(*(asyncio.to_thread(_dir_bytes, d) for d in (MODELS, OUTPUT, INPUT)))
    items = await asyncio.to_thread(_catalog_scan)
    proj: dict = {}
    for it in items:
        k = it["folder"] or "Older results"
        if k == "Testing": continue
        p = proj.setdefault(k, {"name": k, "bytes": 0, "count": 0})
        p["bytes"] += it["size"]; p["count"] += 1
    if req.query.get("refresh") or (time.time() - STORAGE["at"] > 300 and not STORAGE["busy"]):
        STORAGE["busy"] = True
        try: STORAGE.update(drive=await _drive_storage(), at=time.time())
        finally: STORAGE["busy"] = False
    lazy = await asyncio.to_thread(_cloud_stats)
    return web.json_response({
        "disk": {"total": du.total, "used": du.used, "free": du.free},
        "models": mb, "results": rb, "results_files": rn, "inputs": ib,
        "projects": sorted(proj.values(), key=lambda p: -p["bytes"]),
        "drive": STORAGE["drive"], "drive_checked": STORAGE["at"],
        "lazy": lazy,
    })


async def storage_act(req):
    """POST {do: "empty-trash" | "prune-exports" | "purge-legacy-bundle" | "purge-drive-work" | "rebuild-thumbs" | "download-all", keep?: n}"""
    d = await req.json()
    if not _proton_on(): raise web.HTTPBadRequest(text="No drive is set up in the template")
    await _proton_setup()
    folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
    act = d.get("do")
    if act == "empty-trash":
        rc, out = await _rclone("cleanup", "proton:", timeout=600)
        if rc: raise web.HTTPBadGateway(text=f"Couldn't empty the trash: {_redact(out)[-200:]}")
        msg = "Your drive's trash is empty"
    elif act == "prune-exports":
        keep = max(1, int(d.get("keep") or 3))
        rc, out = await _rclone("lsjson", f"proton:{folder}/exports", timeout=120)
        try: files = [f for f in json.loads(out[out.index("["): out.rindex("]") + 1]) if not f.get("IsDir") and str(f.get("Name", "")).endswith(".zip")]
        except ValueError: files = []
        files.sort(key=lambda f: f.get("ModTime", ""), reverse=True)
        for f in files[keep:]:
            await _rclone("deletefile", "--drive-use-trash=false", f"proton:{folder}/exports/{f['Name']}", timeout=240)
        msg = f"Deleted {max(0, len(files) - keep)} older export{'s' if len(files) - keep != 1 else ''} — kept the newest {keep}"
    elif act == "purge-legacy-bundle":
        rc, out = await _rclone("deletefile", "--drive-use-trash=false", f"proton:{folder}/results.tar", timeout=300)
        if rc != 0 and "not found" not in out.lower():
            raise web.HTTPBadGateway(text=f"Couldn't delete old results.tar: {_redact(out)[-200:]}")
        freed_gb = round(int(CLOUD_META.get("legacy_bundle_bytes") or 0) / (1 << 30), 2)
        CLOUD_META["legacy_bundle_bytes"] = 0
        msg = f"Deleted old results.tar{f' ({freed_gb} GB freed)' if freed_gb else ''} — Lazy Catalog stays active"
    elif act == "purge-drive-work":
        removed = []
        for sub in ("_work", "_tmp", "tmp", "chat-draft", "Testing"):
            rc, out = await _rclone("purge", "--drive-use-trash=false", f"proton:{folder}/results/{sub}", timeout=600)
            if rc == 0: removed.append(sub)
        msg = (f"Cleaned scratch folders from your drive ({', '.join(removed)})"
               if removed else "No scratch folders (_work / _tmp / Testing) were found on your drive")
    elif act == "rebuild-thumbs":
        res = await _update_lazy_bundles(folder, force=True)
        msg = f"Synced lazy catalog ({res['indexed']} indexed · {res['thumbs_uploaded']} thumbs · {res['recent_uploaded']} recent pics)"
    elif act == "download-all":
        if CLOUD_META.get("downloading_all"):
            msg = "Full local download is already running in the background"
        else:
            _spawn(_cloud_download_all(folder))
            msg = "Downloading all full-res files in the background — watch the bottom-left progress pill"
    else:
        raise web.HTTPBadRequest(text="unknown action")
    STORAGE["at"] = 0.0
    return web.json_response({"ok": True, "message": msg})


async def activity(req):
    """you used the Studio (a click, typing, scrolling): the idle shutdown starts counting again. {hours: 2} = "Keep it on
    for 2 hours" (the mark goes that far into the future). GET: how long until it would shut down."""
    f = os.path.join(os.environ.get("H3_RUN", "/opt/h3/run"), "activity")
    if req.method == "POST":
        try: hours = float((await req.json()).get("hours") or 0)
        except Exception: hours = 0.0  # noqa: BLE001
        until = time.time() + max(0.0, min(hours, 12.0)) * 3600
        try: cur = os.path.getmtime(f)
        except OSError: cur = 0.0
        if until > cur or hours == 0 and cur <= time.time():
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "a"): pass
            os.utime(f, (until, until))
    try: m = os.path.getmtime(f)
    except OSError: m = 0.0
    return web.json_response({"used_at": m, "kept_on_until": m if m > time.time() + 60 else None})


async def client_error(req):
    """a crash in the browser: written to the log so the debug report and Claude on the rental can see it"""
    try:
        d = await req.json()
        print(f"!! Studio page error {str(d.get('text', ''))[:6000]}", flush=True)
    except Exception:  # noqa: BLE001
        pass
    return web.json_response({"ok": True})


CIV_CHECK: dict = {"at": 0.0, "keys": [], "running": False}


async def _civitai_check() -> None:
    """one small request per CivitAI key (your liked LoRAs, 1 item): which keys CivitAI still accepts. Runs in the
    background a minute after start and when the ⋯ menu asks; never touches the downloads. Keys are never shown."""
    if CIV_CHECK["running"]: return
    CIV_CHECK["running"] = True
    try:
        out = []
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            for i, k in enumerate(civitai_tokens(), 1):
                st = None
                try:
                    async with s.get(f"{CIVITAI}/api/v1/models", params={"limit": "1", "favorites": "true"}, headers={"Authorization": f"Bearer {k}"}) as resp:
                        st = resp.status
                except Exception:  # noqa: BLE001
                    pass
                out.append({"n": i, "ok": True if st == 200 else False if st in (401, 403) else None,
                            "why": "" if st == 200 else "CivitAI refused it (expired or deleted?)" if st in (401, 403) else f"couldn't check ({st or 'no answer'})"})
        CIV_CHECK.update(at=time.time(), keys=out)
        bad = [x["n"] for x in out if x["ok"] is False]
        if out: print(f"CivitAI keys: {len(out) - len(bad)} of {len(out)} work" + (f" — key {', '.join(map(str, bad))} refused" if bad else ""), flush=True)
    finally:
        CIV_CHECK["running"] = False


WARM: dict = {"state": "waiting"}


async def _cards(s=None) -> int:
    """how many cards ComfyUI runs on: the multi-card router says (the Studio starts before the cards are counted, so
    H3_CARDS isn't set for it); no router = 1"""
    try:
        own = s is None
        if own: s = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5))
        try:
            async with s.get(f"{COMFY}/h3-router") as r:
                if r.status == 200 and "json" in r.headers.get("Content-Type", ""): return max(1, int((await r.json()).get("cards") or 1))
        finally:
            if own: await s.close()
    except Exception: pass  # noqa: BLE001
    return max(1, int(os.environ.get("H3_CARDS", "1") or 1))


async def _warmup() -> None:
    """Speed-ups → Warm up at start: once Krea 2 is downloaded and ComfyUI is up, one tiny 1-step picture on each card loads
    Krea 2 into it, so your first picture doesn't wait 30–60 s. Off with H3_WARMUP=0 in the template or the switch."""
    if os.environ.get("H3_WARMUP", "1") == "0": WARM["state"] = "off (H3_WARMUP=0)"; return
    run_dir = os.environ.get("H3_RUN", "/opt/h3/run")
    for _ in range(720):  # up to an hour for the first models
        await asyncio.sleep(5)
        if (_state_json("speed", {}) or {}).get("warmup") is False: WARM["state"] = "off (switch)"; return
        try: groups = {g.get("id"): g.get("state") for g in json.load(open(os.path.join(run_dir, "downloads.json"))).get("groups") or []}
        except (OSError, ValueError): continue
        if groups.get("image") == "later": WARM["state"] = "off (the picture model isn't downloaded on this rental)"; return
        if groups.get("image") != "done": continue
        te_dir = os.path.join(os.environ.get("COMFY_DIR", "/opt/ComfyUI"), "models", "text_encoders")
        te = (
            "qwen3VL4BAbliteratedComfyui_v10_full_fp8.safetensors"
            if (groups.get("krea_te") == "done" or os.path.isfile(os.path.join(te_dir, "qwen3VL4BAbliteratedComfyui_v10_full_fp8.safetensors")))
            else "qwen3vl_4b_fp8_scaled.safetensors"
        )
        graph = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "krea2_turbo_fp8_scaled.safetensors", "weight_dtype": "default"}},
            "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": te, "type": "krea2", "device": "default"}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "warm up", "clip": ["2", 0]}},
            "4": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["3", 0]}},
            "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 256, "height": 256, "batch_size": 1}},
            "6": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "seed": 1, "steps": 1, "cfg": 1, "sampler_name": "euler", "scheduler": "simple",
                  "positive": ["3", 0], "negative": ["4", 0], "latent_image": ["5", 0], "denoise": 1}},
            "7": {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["8", 0]}},
            "8": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_vae.safetensors"}},
            "9": {"class_type": "PreviewImage", "inputs": {"images": ["7", 0]}},
        }
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
                async with s.get(f"{COMFY}/system_stats") as r:
                    if r.status != 200: continue
                n = await _cards(s)
                for _ in range(n):  # several cards: the router gives each card one
                    async with s.post(f"{COMFY}/prompt", json={"prompt": graph, "client_id": "h3-warmup"}) as r:
                        if r.status != 200: raise RuntimeError(f"ComfyUI answered {r.status}: {(await r.text())[:200]}")
            WARM["state"] = f"sent to {n} card(s)"
            print(f"Warm-up: Krea 2 loading on {n} card(s)", flush=True)
            return
        except Exception as e:  # noqa: BLE001
            WARM["state"] = f"failed: {_redact(str(e))[:160]}"
            print("!! warm-up:", WARM["state"], flush=True)
            return


async def _civitai_check_later() -> None:
    await asyncio.sleep(60)  # after the drive has brought civitai_keys.txt in
    await _civitai_check()


async def civitai_key(req):
    if req.method == "GET":
        n = len(civitai_tokens())
        src = "template" if (os.environ.get("CIVITAI_TOKEN") or os.environ.get("CIVITAI_TOKENS") or os.environ.get("CIVITAI_API_KEY")) else "studio" if os.path.exists(KEY_FILE) else "drive" if n else None
        if req.query.get("check") and time.time() - CIV_CHECK["at"] > 120: _spawn(_civitai_check())
        return web.json_response({"set": bool(n), "source": src, "count": n, "check": {"at": CIV_CHECK["at"], "keys": CIV_CHECK["keys"]}})
    if req.method == "DELETE":
        if os.path.exists(KEY_FILE): os.remove(KEY_FILE)
        return web.json_response({"ok": True})
    # one key, or several (one per line, or separated by commas): each is tried in turn when CivitAI says no
    keys = [k for k in re.split(r"[\s,;]+", str((await req.json()).get("key", ""))) if k]
    if not keys or not all(re.fullmatch(r"[A-Za-z0-9_-]{16,128}", k) for k in keys): raise web.HTTPBadRequest(text="That doesn't look like a CivitAI API key")
    key = "\n".join(dict.fromkeys(keys))
    os.makedirs(STATE, exist_ok=True)
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f: f.write(key)
    _spawn(_civitai_check())
    # LoRAs CivitAI refused without a key: try them again now
    try: _fetch_missing_loras(load_reg())
    except Exception: pass  # noqa: BLE001
    return web.json_response({"ok": True})


def _explicit(img: dict) -> bool:
    if not isinstance(img, dict): return False
    lvl = img.get("nsfwLevel", img.get("nsfw"))
    if isinstance(lvl, bool): return lvl
    if isinstance(lvl, (int, float)): return lvl >= 4
    return str(lvl) in ("Mature", "X", "XXX", "R")


def _thumb(url: str, w: int = 450) -> str:
    return re.sub(r"/(width=\d+|original=true)(/|$)", f"/width={w}\\2", url) if "image.civitai.com" in url else url


SEARCH_CACHE: dict[str, tuple[float, dict]] = {}
# never offer LoRAs or example prompts that involve minors
MINOR = re.compile(r"\b(loli|lolis|shota|shotacon|lolicon|child|children|kid|kids|toddler|underage|minor|preteen|pre-teen|young girl|young boy|little girl|little boy|elementary|middle school|\d{1,2}\s?(yo|y/o|years? old))\b", re.I)


def _minor_ok(*texts) -> bool:
    for t in texts:
        if not t: continue
        for m in MINOR.finditer(str(t)):
            age = re.match(r"(\d{1,2})", m.group(0))
            if age and int(age.group(1)) >= 18: continue
            return False
    return True


def _strip_html(h: str) -> str:
    t = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", h or "", flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t).replace("\xa0", " ")
    return re.sub(r"\n{3,}", "\n\n", t).strip()


TRIG_RE = re.compile(r"(?:trigger(?:\s*(?:word|words|tag|tags|prompt|phrase))?|activation(?:\s*(?:word|words|tag|tags|token))?|key\s*words?|instance\s*prompt)\s*(?:is|are|=|:|：|-)\s*([^\n]{1,160})", re.I)


def triggers_from(trained: list | None, *descriptions: str) -> str:
    """CivitAI's trained words, or — when the creator left them empty — the trigger words written in the description"""
    words = [w.strip() for w in (trained or []) if w and w.strip()]
    if words: return ", ".join(dict.fromkeys(words))
    for d in descriptions:
        m = TRIG_RE.search(_strip_html(d or ""))
        if not m: continue
        t = re.split(r"(?<=[a-z0-9)\]])\.\s|;|\s{2,}|\s+(?:and|or)\s+(?:use|add|put)\b", m.group(1).strip(), maxsplit=1)[0]
        t = re.sub(r"[`\"“”‘’*_]", "", t).strip(" .,'")
        if 1 < len(t) <= 120 and not re.match(r"(?i)(none|n/?a|not needed|no need|not required|-)$", t): return t
    return ""


_NUM = r"(\d+(?:\.\d+)?)"
TIP_RES = {
    "weight": re.compile(r"(?:recommended|suggested|best|use)?\s*(?:lora\s*)?(?:weight|strength)s?\s*(?:of|is|at|around|between|:|=|-)?\s*" + _NUM + r"(?:\s*(?:-|~|–|to)\s*" + _NUM + r")?", re.I),
    "sampler": re.compile(r"sampler\s*(?:is|:|=|-)\s*([A-Za-z][A-Za-z0-9_+ .]{1,30}?)(?=\s*(?:[,;|\n(]|$|\s{2}|scheduler|steps|cfg))", re.I),
    "scheduler": re.compile(r"(?:scheduler|schedule type)\s*(?:is|:|=|-)\s*([A-Za-z][A-Za-z0-9_ ]{1,20}?)(?=\s*(?:[,;|\n(]|$|\s{2}|steps|cfg))", re.I),
    "cfg": re.compile(r"cfg(?:\s*scale)?\s*(?:is|:|=|-|of|at)?\s*" + _NUM + r"(?:\s*(?:-|~|–|to)\s*" + _NUM + r")?", re.I),
    "steps": re.compile(r"steps\s*(?:is|:|=|-|of|at)?\s*(\d{1,3})(?:\s*(?:-|~|–|to)\s*(\d{1,3}))?", re.I),
    "negative": re.compile(r"negative(?:\s*prompts?)?\s*(?:is|:|=|-)\s*([^\n]{3,300})", re.I),
    "prompt": re.compile(r"(?:recommended|suggested|example|positive)\s+prompts?\s*(?:is|:|=|-)\s*([^\n]{3,300})", re.I),
}


REALISM_RE = re.compile(r"realism|ultra\s*-?real|snapshot|amateur photo|photo\s*-?real|skin texture|candid|iphone|phone photo|analog film|film grain", re.I)


def lora_role(tags: list | None, title: str = "", name: str = "") -> str:
    """what a LoRA does, from its CivitAI tags and name: slider (one attribute, signed strength), character, style, detail,
    concept (pose, clothing, objects…). The Studio's Balance treats them differently: sliders are left alone, the
    character leads, styles and concepts share what's left."""
    t = {str(x).lower() for x in (tags or [])}
    n = f"{title} {name}".lower()
    if "slider" in t or re.search(r"\bslider\b|_slider|slider_", n): return "slider"
    # a realism / photo-look LoRA is often tagged "person" or "influencer" on CivitAI — it's not a character
    if REALISM_RE.search(n): return "detail"
    if t & {"character", "characters", "celebrity", "person", "real person", "influencer"} or re.search(r"\b(character|oc)\b", n): return "character"
    if re.search(r"\b(detail|details|detailer|enhancer|quality|realism|skin texture)\b", n) or t & {"detail", "enhancer", "tool"}: return "detail"
    if t & {"style", "art style", "artstyle", "photography style", "artist"} or re.search(r"\bstyle\b", n): return "style"
    return "concept"


def tips_from(*descriptions: str) -> dict:
    """the creator's usage tips written in a LoRA's description: strength, sampler, scheduler, CFG, steps, negative / suggested prompt"""
    out: dict = {}
    for d in descriptions:
        t = _strip_html(d or "")
        if not t: continue
        for k, rx in TIP_RES.items():
            if k in out: continue
            m = rx.search(t)
            if not m: continue
            if k in ("weight", "cfg", "steps"):
                a = float(m.group(1)); b = float(m.group(2)) if m.lastindex and m.lastindex > 1 and m.group(2) else a
                v = round((a + b) / 2, 2)
                if k == "weight" and not 0.05 <= v <= 2: continue
                if k == "cfg" and not 1 <= v <= 30: continue
                if k == "steps" and not 1 <= v <= 150: continue
                out[k] = int(v) if k == "steps" else v
                if a != b: out[f"{k}_range"] = f"{m.group(1)}–{m.group(2)}"
            else:
                v = re.sub(r"[`\"“”*_]", "", m.group(1)).strip(" .,'")
                if 1 < len(v): out[k] = v[:300]
    if out.get("negative") and not _minor_ok(out["negative"]): out.pop("negative")
    if out.get("prompt") and not _minor_ok(out["prompt"]): out.pop("prompt")
    return out


@web.middleware
async def show_errors(req, handler):
    """an unexpected crash comes back as a readable message (and a traceback in the log) instead of a bare 500"""
    try:
        return await handler(req)
    except (web.HTTPException, asyncio.CancelledError):
        raise
    except Exception as e:  # noqa: BLE001
        import traceback; traceback.print_exc()
        return web.json_response({"error": f"{type(e).__name__}: {e}"[:300]}, status=500)


# CivitAI has two sites: civitai.com (family-friendly only) and civitai.red (everything). Pictures, collections and models
# you've saved that are rated above PG only come back from .red, so ask it first and fall back to .com
def civitai_hosts() -> list[str]:
    if os.environ.get("STUDIO_CIVITAI_BASE"): return [CIVITAI]  # tests
    first = (os.environ.get("CIVITAI_HOST") or "https://civitai.red").rstrip("/")
    return [first] + [h for h in ("https://civitai.com", "https://civitai.red") if h != first]


HOST_OF: dict[str, str] = {}  # path -> the site that answered it


def _page_host() -> str:
    """the CivitAI site your links open on: civitai.red unless CIVITAI_HOST says otherwise"""
    h = civitai_hosts()[0]
    return h if h.startswith("https://civitai.") else "https://civitai.red"


def _is_empty(d) -> bool:
    """an answer with a list in it that has nothing in it (so the other site might know better)"""
    if d is None: return True
    try: d = _trpc_data(d)
    except web.HTTPException: return False
    if isinstance(d, dict):
        for k in ("items", "collections", "data", "results"):
            if isinstance(d.get(k), list): return not d[k]
    return False


async def _civitai_get_from(host: str, path: str):
    last = ""
    for attempt in range(4):  # CivitAI is often briefly busy (503 / 429) or slow: wait a little and ask again
        if attempt: await asyncio.sleep(1.5 * attempt)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as s:
                async with s.get(f"{host}{path}", headers=civitai_auth()) as r:
                    if r.status != 200:
                        last = f"CivitAI said {r.status}"
                        if r.status in (400, 401, 403, 404): return None, last
                        continue
                    return await r.json(content_type=None), ""
        except asyncio.TimeoutError: last = "CivitAI took too long to answer"
        except (aiohttp.ClientError, ValueError) as e: last = f"CivitAI: {type(e).__name__}: {e}"[:200]
    return None, last or "Couldn't reach CivitAI"


async def civitai_get(path: str) -> dict:
    hit = SEARCH_CACHE.get(path)
    if hit and time.time() - hit[0] < 300: return hit[1]
    errs, got, got_host = [], None, None
    for host in civitai_hosts():
        d, err = await _civitai_get_from(host, path)
        if err: errs.append(err); continue
        if got is None: got, got_host = d, host
        if not _is_empty(d): got, got_host = d, host; break
    if got is None:
        raise web.HTTPBadGateway(text=json.dumps({"error": errs[0] if errs else "Couldn't reach CivitAI"}), content_type="application/json")
    SEARCH_CACHE[path] = (time.time(), got); HOST_OF[path] = got_host
    return got


def _lora_item(m: dict, have: set[str]) -> dict | None:
    """one CivitAI model (v1 API shape) as a Browse LoRAs card — None when it's not one we can show (or an odd shape)"""
    try: return _lora_item_(m, have)
    except (AttributeError, TypeError, KeyError, IndexError, ValueError) as e:
        print("!! CivitAI card skipped:", type(e).__name__, e, flush=True)
        return None


def _lora_item_(m: dict, have: set[str]) -> dict | None:
    if not isinstance(m, dict): return None
    vs = [x for x in m.get("modelVersions") or [] if isinstance(x, dict)]
    if not vs or not _minor_ok(m.get("name"), " ".join(t if isinstance(t, str) else str((t or {}).get("name", "")) for t in (m.get("tags") or []))): return None
    v = vs[0]
    files = [x for x in v.get("files") or [] if isinstance(x, dict)]
    f = next((x for x in files if x.get("primary")), files[0] if files else {})
    imgs = [{"url": _thumb(i["url"]), "explicit": _explicit(i), "video": i.get("type") == "video"} for i in (v.get("images") or []) if isinstance(i, dict) and i.get("url")][:4]
    st = m.get("stats") if isinstance(m.get("stats"), dict) else {}
    creator = m.get("creator")
    return {"model_id": m.get("id"), "version_id": v.get("id"), "name": m.get("name", ""), "version": v.get("name", ""),
            "creator": creator.get("username", "") if isinstance(creator, dict) else str(creator or ""), "base": v.get("baseModel", ""), "family": family(v.get("baseModel", "")),
            "trigger": triggers_from(v.get("trainedWords"), v.get("description") or "", m.get("description") or ""), "size_mb": round((f.get("sizeKB") or f.get("sizeKb") or 0) / 1000),
            "downloads": st.get("downloadCount", 0), "likes": st.get("thumbsUpCount", st.get("favoriteCount", 0)), "collected": st.get("collectedCount", 0),
            "images": imgs, "installed": str(v.get("id")) in have, "tags": [t if isinstance(t, str) else str((t or {}).get("name", "")) for t in (m.get("tags") or [])][:6],
            "versions": [{"id": x.get("id"), "name": x.get("name", ""), "base": x.get("baseModel", "")} for x in vs[:12]]}


BASE_OK: dict[str, bool] = {}  # which base-model names CivitAI's search accepts (learned when it refuses one)


ANILIST_Q = """query ($s: String) { Page(perPage: 6) { characters(search: $s) { name { full native alternative } age gender description(asHtml: false)
  image { large } favourites media(perPage: 4, sort: POPULARITY_DESC) { nodes { title { romaji english } } } } } }"""


POSEWEAR = "https://posewear.pages.dev/"
POSEWEAR_FILES = {"pose": "poses.json", "depth": "depths.json", "costume": "costumes.json", "anime": "anime.json", "portrait": "portraits.json",
                  "poses": "poses.json", "depths": "depths.json", "costumes": "costumes.json", "portraits": "portraits.json"}


async def _posewear_paths(s: "aiohttp.ClientSession") -> dict:
    """where the site keeps its lists now: its build gives each one a hashed name (/assets/poses.1a2b3c4d5e.json), named
    in its page and its app script. Found once a day; the old plain names (/poses.json) are the fallback"""
    cache = os.path.join(WORK, "posewear", "paths.json")
    try:
        if time.time() - os.path.getmtime(cache) < 86400:
            with open(cache) as f: return json.load(f)
    except (OSError, ValueError):
        pass
    found: dict = {}
    hdr = {"User-Agent": "Mozilla/5.0 (H3 Studio)"}
    try:
        async with s.get(POSEWEAR, headers=hdr) as r: page = await r.text() if r.status == 200 else ""
        texts = [page]
        for js in re.findall(r'src="(/?assets/app\.[0-9a-f]+\.js)"', page)[:2]:
            async with s.get(POSEWEAR + js.lstrip("/"), headers=hdr) as r:
                if r.status == 200: texts.append(await r.text())
        for t in texts:
            for m in re.finditer(r"/?(assets/(poses|depths|costumes|anime|portraits)\.[0-9a-f]+\.json)", t):
                found[m.group(2) + ".json"] = m.group(1)
    except Exception:  # noqa: BLE001
        pass
    if found:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache, "w") as f: json.dump(found, f)
    return found


async def posewear_list(req):
    """PoseWear's galleries (posewear.pages.dev — MIT index of @giaaibusi's pose / depth pose / outfit galleries and CC0
    portraits): the list as it publishes it, kept for a day. Pictures stay on their sites until you use one."""
    lib = req.match_info["lib"]
    if lib not in POSEWEAR_FILES: return web.json_response({"error": f"No PoseWear list called {lib}"}, status=404)
    plain = POSEWEAR_FILES[lib]
    cache = os.path.join(WORK, "posewear", plain)
    if not (os.path.isfile(cache) and time.time() - os.path.getmtime(cache) < 86400):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as s:
                paths = await _posewear_paths(s)
                body, last = None, ""
                for path in [paths.get(plain), plain]:
                    if not path: continue
                    async with s.get(POSEWEAR + path, headers={"User-Agent": "Mozilla/5.0 (H3 Studio)"}) as r:
                        if r.status == 200: body = await r.read(); break
                        last = f"PoseWear answered {r.status} for {path}"
                if body is None:
                    # the names changed since they were looked up: look again once
                    try: os.remove(os.path.join(WORK, "posewear", "paths.json"))
                    except OSError: pass
                    paths = await _posewear_paths(s)
                    if paths.get(plain):
                        async with s.get(POSEWEAR + paths[plain], headers={"User-Agent": "Mozilla/5.0 (H3 Studio)"}) as r:
                            if r.status == 200: body = await r.read()
                if body is None: raise RuntimeError(last or "PoseWear didn't answer")
            json.loads(body)
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            with open(cache + ".tmp", "wb") as f: f.write(body)
            os.replace(cache + ".tmp", cache)
        except Exception as e:  # noqa: BLE001
            if not os.path.isfile(cache): return web.json_response({"error": f"Couldn't reach PoseWear ({e})"}, status=502)
    with open(cache, "rb") as f: raw = json.loads(f.read())
    return web.json_response({"base": POSEWEAR, "data": raw})


async def posewear_test(req):
    """GET → everything PoseWear needs, checked one by one (for "Test PoseWear" → Copy for Claude): where the site keeps
    its lists, each list (count, a sample item), a thumbnail and a full picture from each site, saving one depth pose
    the way a batch row does (and that it opens), the depth nodes in ComfyUI and the depth models on disk"""
    out: dict = {"site": POSEWEAR}
    hdr = {"User-Agent": "Mozilla/5.0 (H3 Studio)"}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as s:
        try:
            try: os.remove(os.path.join(WORK, "posewear", "paths.json"))
            except OSError: pass
            out["paths"] = await _posewear_paths(s) or "none found on the page — the site changed its layout"
        except Exception as e:  # noqa: BLE001
            out["paths"] = f"error: {e}"
        sample_urls: list = []
        for lib in ("depths", "poses", "costumes", "anime", "portraits"):
            r = await posewear_list(type("R", (), {"match_info": {"lib": lib}})())
            try: d = json.loads(r.body)
            except Exception:  # noqa: BLE001
                out[lib] = {"error": f"not JSON ({r.status})"}; continue
            if r.status != 200 or d.get("error"):
                out[lib] = {"status": r.status, "error": d.get("error")}; continue
            items = d["data"] if isinstance(d["data"], list) else (d["data"] or {}).get("items") or []
            first = items[0] if items else {}
            out[lib] = {"count": len(items), "adult": sum(1 for x in items if isinstance(x, dict) and x.get("a")),
                        "keys": sorted(first.keys()) if isinstance(first, dict) else None,
                        "sample": {k: first.get(k) for k in ("id", "en", "line", "lineEn", "cat", "catEn", "t", "i") if isinstance(first, dict) and k in first}}
            if isinstance(first, dict):
                ang = (first.get("angles") or [{}])[0] if first.get("angles") else first
                for k in ("t", "i"):
                    u = ang.get(k)
                    if u: sample_urls.append((lib, k, u if u.startswith("http") else POSEWEAR + u.lstrip("/")))
        pics = {}
        for lib, k, u in sample_urls[:8]:
            try:
                async with s.get(u, headers=hdr) as r:
                    body = await r.read()
                    pics[f"{lib}.{'thumb' if k == 't' else 'image'}"] = {"url": u, "status": r.status, "type": r.headers.get("Content-Type"), "bytes": len(body)}
            except Exception as e:  # noqa: BLE001
                pics[f"{lib}.{k}"] = {"url": u, "error": str(e)[:200]}
        out["pictures"] = pics
        # a depth pose saved the way a batch row saves it, and opened
        dep = next((u for lib, k, u in sample_urls if lib == "depths" and k == "i"), None)
        if dep:
            try:
                async with s.get(dep, headers=hdr) as r: body = await r.read()
                path = os.path.join(INPUT, "posewear_test" + os.path.splitext(urlparse(dep).path)[1])
                with open(path, "wb") as f: f.write(body)
                out["save_depth"] = {"ok": _image_ok(path), "bytes": len(body)}
            except Exception as e:  # noqa: BLE001
                out["save_depth"] = {"error": str(e)[:200]}
        nodes = {}
        for n in ("Krea2ControlLoRALoader", "Krea2ControlImageEncode", "Krea2ControlApply", "DownloadAndLoadDepthAnythingV2Model", "DepthAnything_V2"):
            try:
                async with s.get(f"{COMFY}/object_info/{n}") as r: nodes[n] = r.status == 200 and n in (await r.json(content_type=None) or {})
            except Exception as e:  # noqa: BLE001
                nodes[n] = f"error: {str(e)[:80]}"
        out["comfy_nodes"] = nodes
    out["models"] = {name: os.path.isfile(os.path.join(MODELS, sub, name)) for sub, name in (("loras", "depth-control-lora.safetensors"), ("depthanything", "depth_anything_v2_vits_fp16.safetensors"))}
    return web.json_response(out)


async def cosplay_lookup(req):
    """GET ?name=&series= → the character from AniList (age, gender, description, official picture, series) for the cosplay
    writer — the best match whose series fits. {found: false} when there's none (games, Western shows: the writer goes on
    what it knows)."""
    name = (req.query.get("name") or "").strip()[:80]
    series = (req.query.get("series") or "").strip().lower()[:80]
    if not name: raise web.HTTPBadRequest(text="no name")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.post("https://graphql.anilist.co", json={"query": ANILIST_Q, "variables": {"s": re.sub(r"\s*\(.*?\)", "", name)}},
                              headers={"Content-Type": "application/json", "Accept": "application/json"}) as r:
                d = await r.json() if r.status == 200 else {}
    except Exception as e:  # noqa: BLE001
        return web.json_response({"found": False, "error": f"couldn't reach AniList ({type(e).__name__})"})
    chars = (((d or {}).get("data") or {}).get("Page") or {}).get("characters") or []
    if not chars: return web.json_response({"found": False})
    def titles(c): return [t for n in ((c.get("media") or {}).get("nodes") or []) for t in ((n.get("title") or {}).get("english"), (n.get("title") or {}).get("romaji")) if t]
    def score(c):
        ts = " ".join(titles(c)).lower()
        words = [w for w in re.findall(r"[a-z0-9]+", series) if len(w) > 2]
        return (sum(w in ts for w in words), c.get("favourites") or 0)
    c = max(chars, key=score)
    if series and score(c)[0] == 0: return web.json_response({"found": False, "error": "no character of that name in that series"})
    desc = re.sub(r"~!.*?!~", "", c.get("description") or "", flags=re.S)  # AniList spoiler blocks out
    desc = re.sub(r"__|\*\*|<[^>]+>", "", desc).strip()[:2500]
    return web.json_response({"found": True, "name": (c.get("name") or {}).get("full"), "age": c.get("age") or "", "gender": c.get("gender") or "",
                              "description": desc, "image": (c.get("image") or {}).get("large"), "series": titles(c)[:4]})


async def civitai_search(req):
    """browse CivitAI LoRAs from inside the Studio: ?q=&base=Illustrious,NoobAI&sort=&period=&cursor="""
    q = req.query
    params = {"types": "LORA", "limit": "24", "sort": q.get("sort") or "Most Downloaded", "period": q.get("period") or "AllTime",
              "nsfw": "true", "primaryFileOnly": "true"}
    if q.get("q"): params["query"] = q["q"]
    if q.get("tag"): params["tag"] = q["tag"]
    if q.get("cursor"): params["cursor"] = q["cursor"]
    if q.get("liked"):
        if not civitai_token(): return web.json_response({"error": "Add your CivitAI key to see the LoRAs you liked (⋯ menu → CivitAI key)"}, status=401)
        params["favorites"] = "true"
    bases = [b for b in (q.get("base") or "").split(",") if b]
    qs = "&".join(f"{k}={quote(v)}" for k, v in params.items()) + "".join(f"&baseModels={quote(b)}" for b in bases)
    hit = SEARCH_CACHE.get(qs)
    if hit and time.time() - hit[0] < 300: return web.json_response(hit[1])
    want = None  # set when CivitAI didn't know a base-model name: filter by family here instead
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as s:
            for attempt in range(4):  # CivitAI often answers 503/429 for a moment: wait and ask again instead of failing
                async with s.get(f"{CIVITAI}/api/v1/models?{qs}", headers=civitai_auth()) as r:
                    status = r.status
                    d = await r.json() if status == 200 else None
                if status not in (429, 500, 502, 503, 504): break
                await asyncio.sleep(1.5 * (attempt + 1))
            if status == 400 and bases:
                # CivitAI refuses the whole search if one base-model name is unknown to it: find out (once) which
                # names it takes and search with those; if none, search without and keep the matching families here
                async def ok(b):
                    if b not in BASE_OK:
                        async with s.get(f"{CIVITAI}/api/v1/models?types=LORA&limit=1&baseModels={quote(b)}", headers=civitai_auth()) as rr:
                            BASE_OK[b] = rr.status == 200
                    return BASE_OK[b]
                good = [b for b in bases if await ok(b)]
                if good and len(good) < len(bases):
                    qs2 = "&".join(f"{k}={quote(v)}" for k, v in params.items()) + "".join(f"&baseModels={quote(b)}" for b in good)
                else:
                    want = {family(b) for b in bases}
                    qs2 = "&".join(f"{k}={quote(v)}" for k, v in params.items())
                async with s.get(f"{CIVITAI}/api/v1/models?{qs2}", headers=civitai_auth()) as r:
                    status = r.status
                    d = await r.json() if status == 200 else None
            if status != 200: return web.json_response({"error": f"CivitAI said {status}"}, status=502)
    except Exception as e:  # noqa: BLE001
        return web.json_response({"error": f"Couldn't reach CivitAI ({type(e).__name__})"}, status=502)
    if want:
        d["items"] = [m for m in d.get("items", []) if (m.get("modelVersions") or [{}])[0].get("baseModel") and family(m["modelVersions"][0]["baseModel"]) in want]
    have = {str(v.get("version_id")) for v in load_reg().values()}
    items = [it for it in (_lora_item(m, have) for m in d.get("items", [])) if it]
    out = {"items": items, "next": (d.get("metadata") or {}).get("nextCursor")}
    SEARCH_CACHE[qs] = (time.time(), out)
    return web.json_response(out)


async def _aria_fetch(url: str, dest: str, size: float, job: dict) -> bool:
    """download one file with aria2c (8 connections), reporting progress into job; False = didn't work, use the plain way"""
    try:
        if os.path.exists(dest): os.remove(dest)
        p = await asyncio.create_subprocess_exec(
            "aria2c", url, "-x", "8", "-s", "8", "-k", "4M", "--file-allocation=none", "--allow-overwrite=true", "--auto-file-renaming=false",
            "--max-tries=5", "--retry-wait=2", "--connect-timeout=20", "--summary-interval=0", "--console-log-level=error",
            "-d", os.path.dirname(dest), "-o", os.path.basename(dest), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        while p.returncode is None:
            try: await asyncio.wait_for(p.wait(), 0.5)
            except asyncio.TimeoutError: pass
            if size and os.path.exists(dest): job["progress"] = round(min(0.99, os.path.getsize(dest) / size), 3)
        return p.returncode == 0 and os.path.exists(dest) and not os.path.exists(dest + ".aria2")
    except Exception:  # noqa: BLE001
        return False


async def _backfill_tips():
    """LoRAs added before usage tips were read: read their creators' tips once, in the background"""
    await asyncio.sleep(20)
    for rel, info in list(load_reg().items()):
        if ("tips" in info and "role" in info) or not info.get("version_id"): continue
        mtags: list = []
        try:
            v = await civitai_get(f"/api/v1/model-versions/{info['version_id']}")
            md = (await civitai_get(f"/api/v1/models/{v['modelId']}")) if v.get("modelId") else {}
            mdesc, mtags = md.get("description") or "", md.get("tags") or []
            tips = tips_from(v.get("description") or "", mdesc)
            trig = info.get("trigger") or triggers_from(v.get("trainedWords"), v.get("description") or "", mdesc)
        except Exception:  # noqa: BLE001
            tips, trig = info.get("tips") or {}, info.get("trigger", "")
        reg = load_reg()
        if rel in reg:
            reg[rel].update(tips=tips, trigger=trig, role=lora_role(mtags, reg[rel].get("title", ""), rel), tags=[str(x) for x in mtags][:12])
            save_reg(reg)
        await asyncio.sleep(1)


_DEST_BUSY: set = set()  # files a lora_job is writing right now


async def lora_job(job: dict, url: str):
    auth = civitai_auth()
    try:
        vid, mid = civitai_ids(url)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_read=120)) as s:
            if not vid and mid:
                d = await civitai_get(f"/api/v1/models/{mid}")
                vid = d["modelVersions"][0]["id"]
            if not vid: raise RuntimeError("That doesn't look like a CivitAI model link")
            # already in the library (e.g. "Send to Animate" on an example of a LoRA you have): nothing to download
            reg0 = load_reg()
            hit = next((k for k, x in reg0.items() if str(x.get("version_id")) == str(vid) and os.path.isfile(os.path.join(LORAS, k))), None)
            if hit:
                job.update(status="done", progress=1.0, name=hit, title=reg0[hit].get("title"), family=family(reg0[hit].get("base", "")), trigger=reg0[hit].get("trigger", ""), tips=reg0[hit].get("tips") or {}, role=reg0[hit].get("role") or lora_role(None, reg0[hit].get("title") or "", hit))
                return
            try: v = await civitai_get(f"/api/v1/model-versions/{vid}")
            except web.HTTPException as e: raise RuntimeError(f"{(json.loads(e.text or '{}').get('error') or 'CivitAI said no')} for that model — if it's an adult model, check your API key in the template (CIVITAI_TOKEN)") from None
            mtype = (v.get("model") or {}).get("type", "LORA").upper()
            is_model = mtype == "CHECKPOINT"
            if not is_model and mtype not in ("LORA", "LOCON", "DORA", "LYCORIS"):
                raise RuntimeError(f"That's a {v['model']['type']} — only LoRAs and checkpoints can be added")
            fam = family(v.get("baseModel", ""))
            files = v.get("files", [])
            if is_model:
                if fam not in ("krea2", "anima", "sdxl"):
                    raise RuntimeError(f"That checkpoint is for {v.get('baseModel') or 'another model'} — the Studio runs Krea 2, Anima and Illustrious/NoobAI")
                files = [x for x in files if str((x.get("metadata") or {}).get("format", "SafeTensor")).lower().startswith("safetensor")] or files
            want_bn = os.path.basename(str(job.get("target_rel") or "")) if is_model else ""
            f = (next((x for x in files if want_bn and re.sub(r"[^A-Za-z0-9._-]+", "_", str(x.get("name") or "")) == want_bn), None)
                 or next((x for x in files if x.get("primary")), (files or [None])[0]))
            if not f: raise RuntimeError("No file on that model version")
            name = re.sub(r"[^A-Za-z0-9._-]+", "_", f["name"])
            if not name.endswith(".safetensors") and is_model: raise RuntimeError("That checkpoint isn't a .safetensors file (GGUF and others aren't supported here)")
            rel = f"civitai/{name}"
            # Krea 2 / Anima / Qwen fine-tunes are the diffusion model alone (Load Diffusion Model); SDXL ones are full checkpoints
            folder = ("checkpoints" if fam == "sdxl" else "diffusion_models") if is_model else "loras"
            dest = os.path.join(MODELS, folder, "civitai", name)
            if is_model and os.path.isfile(dest):
                old_rel = str(job.get("target_rel") or "")
                if old_rel and old_rel != rel:
                    mreg = load_models()
                    if str((mreg.get(old_rel) or {}).get("version_id")) == str(vid):
                        mreg.pop(old_rel, None)
                        mreg.setdefault(rel, {"version_id": vid, "model_id": v.get("modelId"), "title": v["model"]["name"], "version": v.get("name", ""), "base": v.get("baseModel", ""), "family": fam, "folder": folder})
                        save_models(mreg)
                job.update(status="done", progress=1.0, name=rel, kind="model", folder=folder, title=v["model"]["name"], family=fam, trigger="")
                return
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            # one download per file: a second copy of the same download (a restore that ran twice) used to delete the
            # first one's half-written file under it and leave a broken model ("… extends past the end of the file")
            waited = False
            while dest in _DEST_BUSY:
                job.setdefault("title", v["model"]["name"]); waited = True; job["step"] = "waiting: the same file is already downloading"; await asyncio.sleep(2)
            job.pop("step", None)
            if waited and os.path.isfile(dest) and is_model:
                job.update(status="done", progress=1.0, name=rel, kind="model", folder=folder, title=v["model"]["name"], family=fam, trigger="")
                return
            if not (waited and os.path.isfile(dest)):
              _DEST_BUSY.add(dest)
              try:
                job.update(title=v["model"]["name"], base=v.get("baseModel", ""), total_mb=round(f.get("sizeKB", 0) / 1000))
                # the exact file picked above (its own link), on the site that answered, then the other site; a plain version link last
                vhost = HOST_OF.get(f'/api/v1/model-versions/{vid}', CIVITAI)
                path0 = re.sub(r"^https?://[^/]+", "", str(f.get("downloadUrl") or "")) or f"/api/download/models/{vid}"
                cands = []
                for h in [vhost] + [x for x in civitai_hosts() if x != vhost]:
                    for pth in (path0, f"/api/download/models/{vid}" + ("?type=Model&format=SafeTensor" if is_model else ""), f"/api/download/models/{vid}"):
                        if f"{h}{pth}" not in cands: cands.append(f"{h}{pth}")
                loc, dl, statuses = None, cands[0], []
                got_it = False
                # every CivitAI key you have, one after another, when CivitAI says no (401/403) to one
                for key in (civitai_tokens() or [""]):
                    auth = {"Authorization": f"Bearer {key}"} if key else {}
                    for cand in cands:
                        async with s.get(cand, headers=auth, allow_redirects=False) as r:
                            statuses.append(r.status)
                            if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location") and "/login" not in r.headers["Location"]:
                                loc, dl, got_it = r.headers["Location"], cand, True; break
                            if r.status == 200: dl, got_it = cand, True; break
                    if got_it:
                        if key: CIVITAI_GOOD["key"] = key
                        break
                if not got_it:
                    if 401 in statuses or 403 in statuses:
                        raise RuntimeError(f"CivitAI said no to all {len(civitai_tokens())} of your keys for this one — it may be early access / members-only for its creator's supporters, or a key has expired (add more in civitai_keys.txt on your drive)")
                    raise RuntimeError(f"CivitAI wouldn't hand out the file (tried {len(cands)} links: {', '.join(map(str, sorted(set(statuses))))}) — it may be early access or removed")
                target = loc or dl
                # a signed download link: fetch it with 8 connections at once (much faster from CivitAI's storage)
                if loc and shutil.which("aria2c") and await _aria_fetch(loc, dest + ".part", (f.get("sizeKB") or 0) * 1024, job):
                    os.replace(dest + ".part", dest)
                else:
                  async with s.get(target, headers={} if loc else auth) as r:
                    if r.status != 200: raise RuntimeError(f"Download failed ({r.status})")
                    total = int(r.headers.get("Content-Length") or 0)
                    got = 0
                    with open(dest + ".part", "wb") as out:
                        async for chunk in r.content.iter_chunked(1 << 20):
                            out.write(chunk); got += len(chunk)
                            if total: job["progress"] = round(got / total, 3)
                  os.replace(dest + ".part", dest)
              finally:
                _DEST_BUSY.discard(dest)
        trig = triggers_from(v.get("trainedWords"), v.get("description") or "")
        mdesc, mtags = "", []
        if v.get("modelId"):
            try:
                md = await civitai_get(f"/api/v1/models/{v['modelId']}")
                mdesc, mtags = md.get("description") or "", md.get("tags") or []
            except Exception: pass  # noqa: BLE001
        if not trig and mdesc: trig = triggers_from(None, mdesc)
        tips = tips_from(v.get("description") or "", mdesc)
        if is_model:
            mreg = load_models()
            old_rel = str(job.get("target_rel") or "")
            if old_rel and old_rel != rel and str((mreg.get(old_rel) or {}).get("version_id")) == str(vid):
                mreg.pop(old_rel, None)
            mreg[rel] = {"version_id": vid, "model_id": v.get("modelId"), "title": v["model"]["name"], "version": v.get("name", ""), "base": v.get("baseModel", ""), "family": fam, "folder": folder}
            save_models(mreg)
            if not job.get("from_import"): _forget("models", rel, False)  # added again by you: imports may bring it too
            job.update(status="done", progress=1.0, name=rel, kind="model", folder=folder, family=fam, trigger="")
            return
        reg = load_reg()
        role = lora_role(mtags, v["model"]["name"], rel)
        reg[rel] = {"version_id": vid, "model_id": v.get("modelId"), "title": v["model"]["name"], "base": v.get("baseModel", ""), "trigger": trig, "tips": tips,
                    "role": role, "tags": [str(x) for x in mtags][:12]}
        save_reg(reg)
        if not job.get("from_import"): _forget("loras", rel, False)
        job.update(status="done", progress=1.0, name=rel, family=family(v.get("baseModel", "")), trigger=reg[rel]["trigger"], tips=tips, role=role)
    except Exception as e:  # noqa: BLE001
        job.update(status="error", error=str(e)[:400])


async def civitai_model(req):
    mid = int(req.match_info["id"])
    d = await civitai_get(f"/api/v1/models/{mid}")
    have = {str(v.get("version_id")) for v in load_reg().values()}
    vs = []
    for v in d.get("modelVersions") or []:
        f = next((x for x in v.get("files", []) if x.get("primary")), (v.get("files") or [{}])[0])
        vs.append({"id": v.get("id"), "name": v.get("name", ""), "base": v.get("baseModel", ""), "family": family(v.get("baseModel", "")),
                   "trigger": triggers_from(v.get("trainedWords"), v.get("description") or "", d.get("description") or ""), "size_mb": round((f.get("sizeKB") or 0) / 1000),
                   "installed": str(v.get("id")) in have, "created": v.get("createdAt", "")})
    st = d.get("stats") or {}
    return web.json_response({"model_id": mid, "name": d.get("name", ""), "creator": (d.get("creator") or {}).get("username", ""),
                              "description": _strip_html(d.get("description") or "")[:4000], "tags": d.get("tags") or [],
                              "downloads": st.get("downloadCount", 0), "likes": st.get("thumbsUpCount", 0), "versions": vs})


def _weight(meta: dict, vid: int, name: str) -> float | None:
    for r in meta.get("civitaiResources") or []:
        if r.get("modelVersionId") == vid and r.get("weight") is not None: return float(r["weight"])
    loras = [r for r in (meta.get("resources") or []) if str(r.get("type", "")).lower() in ("lora", "locon", "lycoris")]
    for r in loras:
        n = str(r.get("name", "")).lower()
        if n and (n in name.lower() or name.lower() in n) and r.get("weight") is not None: return float(r["weight"])
    if len(loras) == 1 and loras[0].get("weight") is not None: return float(loras[0]["weight"])
    m = re.search(r"<lora:[^:>]+:([\d.]+)>", meta.get("prompt") or "")
    return float(m.group(1)) if m else None


async def _gen_meta(iid: int) -> dict:
    """a picture's own generation data (prompt, sampler, seed…) from CivitAI — {} when it has none, CivitAI won't say, or it's slow"""
    try:
        gen = await asyncio.wait_for(civitai_try("/api/trpc/image.getGenerationData?input=" + quote(json.dumps({"json": {"id": iid, "authed": True}}))), 8)
    except asyncio.TimeoutError:
        return {}
    gd = ((gen or {}).get("result") or {}).get("data") or {}
    gd = gd.get("json", gd) if isinstance(gd, dict) else {}
    meta = gd.get("meta") if isinstance(gd, dict) and isinstance(gd.get("meta"), dict) else {}
    if isinstance(meta.get("meta"), dict): meta = {**meta["meta"], **{k: v for k, v in meta.items() if k != "meta"}}
    # the models and LoRAs the picture was made with (CivitAI's own list), for "what people pair it with"
    if isinstance(gd, dict) and isinstance(gd.get("resources"), list): meta = {**meta, "_resources": gd["resources"]}
    return meta or {}


def _uses(meta: dict, vid: int) -> list[str]:
    """the other LoRAs and the checkpoint a post was made with: ["Some LoRA @0.6", "checkpoint: Krea Muse"]"""
    out: list[str] = []
    for r in meta.get("_resources") or []:
        if not isinstance(r, dict) or vid in (r.get("versionId"), r.get("modelVersionId")): continue
        t = str(r.get("modelType") or r.get("type") or "").lower()
        name = str(r.get("modelName") or r.get("name") or "").strip()
        if not name: continue
        w = r.get("strength")
        if t in ("lora", "locon", "dora"): out.append(name + (" @" + str(w) if w is not None else ""))
        elif t == "checkpoint": out.append("checkpoint: " + name)
    for r in meta.get("resources") or []:
        if isinstance(r, dict) and str(r.get("type", "")).lower() == "lora" and r.get("name"):
            w = r.get("weight")
            out.append(str(r["name"]) + (" @" + str(w) if w is not None else ""))
    return list(dict.fromkeys(out))[:8]


async def civitai_images(req):
    """example pictures for one LoRA version, with the prompt and settings that made them"""
    vid = int(req.query["version"]); name = req.query.get("name", "")
    path = f"/api/v1/images?modelVersionId={vid}&limit=40&nsfw=X&sort={quote('Most Reactions')}"
    if req.query.get("cursor"): path += f"&cursor={quote(req.query['cursor'])}"
    d = await civitai_get(path)
    out = []
    items = d.get("items") or []
    # the list often comes without the prompt (CivitAI keeps it in the picture's own generation data): fetch it for those, a few at a time
    sem = asyncio.Semaphore(6)
    async def fill(i):
        m = i.get("meta") if isinstance(i.get("meta"), dict) else {}
        if m.get("prompt") or not i.get("id"): return m
        async with sem:
            return {**m, **(await _gen_meta(int(i["id"])))}
    metas = await asyncio.gather(*(fill(i) for i in items[:30]), return_exceptions=True)
    for n, i in enumerate(items):
        meta = metas[n] if n < len(metas) and isinstance(metas[n], dict) else (i.get("meta") if isinstance(i.get("meta"), dict) else {})
        prompt = meta.get("prompt") or ""
        if not _minor_ok(prompt): continue
        size = meta.get("Size") or (f"{i.get('width')}x{i.get('height')}" if i.get("width") else "")
        out.append({"id": i.get("id"), "url": _thumb(i.get("url", ""), 900), "thumb": _thumb(i.get("url", ""), 360), "explicit": _explicit(i),
                    "video": i.get("type") == "video", "width": i.get("width"), "height": i.get("height"),
                    "prompt": prompt, "negative": meta.get("negativePrompt") or "", "sampler": meta.get("sampler") or "",
                    "scheduler": meta.get("scheduler") or meta.get("Schedule type") or "", "steps": meta.get("steps"), "cfg": meta.get("cfgScale"),
                    "workflow": bool(meta.get("comfy") or meta.get("workflow")),
                    "seed": meta.get("seed"), "size": size, "weight": _weight(meta, vid, name), "uses": _uses(meta, vid), "reactions": sum((i.get("stats") or {}).get(k, 0) for k in ("likeCount", "heartCount", "laughCount", "cryCount"))})
    return web.json_response({"items": out, "next": (d.get("metadata") or {}).get("nextCursor")})


IMAGE_LINK = re.compile(r"civitai\.(?:com|green|red)/images/(\d+)", re.I)
POST_LINK = re.compile(r"civitai\.(?:com|green|red)/posts/(\d+)", re.I)


def _px(url: str) -> str:
    """a CivitAI picture through this rental (the browser can't always load them directly: blockers, the .red split)"""
    return f"/studio-api/civitai/media?u={quote(url, safe='')}" if url and url.startswith("http") else url


MEDIA_OK = re.compile(r"^https://([a-z0-9-]+\.)*civitai\.(com|red|green)/", re.I)


def _media_ok(u: str) -> bool:
    return bool(MEDIA_OK.match(u)) or bool(os.environ.get("STUDIO_CIVITAI_BASE") and u.startswith("http://127.0.0.1:"))


async def _fetch_pic(u: str, timeout: float = 60) -> tuple[web.Response | None, int]:
    """one CivitAI picture's bytes, trying the other sizes / sites when the first answer fails"""
    tries = [u]
    if re.search(r"/width=\d+", u): tries.append(re.sub(r"/width=\d+", "/original=true", u))
    for a, b in (("image.civitai.com", "image.civitai.red"), ("image.civitai.red", "image.civitai.com")):
        if a in u: tries += [t.replace(a, b) for t in list(tries)]
    last = 0
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
        for t in tries:
            try:
                async with s.get(t, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://civitai.com/"}) as r:
                    last = r.status
                    if r.status != 200: continue
                    body = await r.read()
                    return web.Response(body=body, content_type=(r.headers.get("Content-Type") or "image/jpeg").split(";")[0],
                                        headers={"Cache-Control": "public, max-age=86400"}), 200
            except Exception:  # noqa: BLE001
                continue
    return None, last


async def civitai_media(req):
    """fetch one CivitAI picture for the browser"""
    u = req.query.get("u", "")
    if not _media_ok(u): raise web.HTTPBadRequest(text="not a CivitAI picture")
    resp, last = await _fetch_pic(u)
    if resp: return resp
    raise web.HTTPBadGateway(text=f"CivitAI wouldn't give that picture ({last})")


# A collection only lists each picture's id and file key. Building the picture's address from the key alone doesn't always
# work, so each picture is looked up by id exactly like a pasted link (that works), and the address it gives is remembered.
PIC_URL: dict[int, str] = {}
CF_STATE = {"ok": None, "base": ""}  # does a key-built address load? / the real image-server prefix, learned from a looked-up picture
_PIC_PARTS = re.compile(r"^(https://[^/]+/[^/]+/[0-9a-fA-F-]{20,})/([^/]+)/([^/?]+)")


async def _pic_url(iid: int) -> str:
    """the real address of one CivitAI picture or video, found the same way a pasted link is read"""
    if iid in PIC_URL: return PIC_URL[iid]
    v1 = await civitai_try(f"/api/v1/images?imageId={iid}&nsfw=X&limit=1")
    item = next((i for i in (v1 or {}).get("items") or [] if i.get("id") == iid), None)
    url = str((item or {}).get("url") or "")
    if not url:
        try: one = _trpc_data(await civitai_try("/api/trpc/image.get?input=" + quote(json.dumps({"json": {"id": iid}}))))
        except web.HTTPException: one = None
        if isinstance(one, dict) and one.get("url"): url = _media_url(one, None)
    if url:
        PIC_URL[iid] = url
        m = _PIC_PARTS.match(url)
        if m: CF_STATE["base"] = m.group(1).rsplit("/", 1)[0]
    return url


def _sized(url: str, w: int, video: bool) -> str:
    """the same picture at another width (a still frame for a video)"""
    m = _PIC_PARTS.match(url)
    if not m: return _thumb(url, w) if w else url
    name = m.group(3)
    if video and w: name = re.sub(r"\.(mp4|webm|mov)$", ".jpeg", name, flags=re.I)
    params = (f"anim=false,width={w}" if video else f"width={w}") if w else ("transcode=true,original=true" if video else "original=true")
    return f"{m.group(1)}/{params}/{name}"


async def civitai_pic(req):
    """one picture from a collection, by id (?id=&w=&v=1 for a video&u=the key-built address to try first)"""
    try: iid = int(req.query.get("id", ""))
    except ValueError: raise web.HTTPBadRequest(text="id")
    w = int(req.query.get("w") or 0)
    video = req.query.get("v") == "1"
    hint = req.query.get("u", "")
    if hint and _media_ok(hint) and CF_STATE["ok"] is not False and iid not in PIC_URL:
        resp, _ = await _fetch_pic(hint, timeout=15)
        if resp:
            CF_STATE["ok"] = True
            return resp
        CF_STATE["ok"] = False  # key-built addresses don't load here: look every picture up by id from now on
    url = await _pic_url(iid)
    if not url: raise web.HTTPNotFound(text="CivitAI didn't give this picture's address")
    if not w and video: raise web.HTTPFound(_sized(url, 0, True))  # a whole video: the browser plays it straight from CivitAI
    resp, last = await _fetch_pic(_sized(url, w, video))
    if resp: return resp
    raise web.HTTPBadGateway(text=f"CivitAI wouldn't give that picture ({last})")


def _pic_link(i: dict, w: int) -> str:
    video = i.get("type") == "video"
    return f"/studio-api/civitai/pic?id={int(i['id'])}&w={w}&v={1 if video else 0}&u={quote(_media_url(i, w or None), safe='')}"
# settings that are already shown on their own (everything else in the meta is listed under "More")
META_SHOWN = {"prompt", "extra", "negativePrompt", "sampler", "scheduler", "Schedule type", "steps", "cfgScale", "seed", "Size",
              "resources", "civitaiResources", "hashes", "Model hash", "Model", "comfy", "workflow", "TI hashes", "Lora hashes",
              "additionalResources", "external", "software", "draft", "nsfw", "type"}


async def civitai_try(path: str) -> dict | None:
    try:
        return await civitai_get(path)
    except Exception:  # noqa: BLE001
        return None


def _num(v):
    try:
        f = float(v)
        return int(f) if f.is_integer() else f
    except (TypeError, ValueError):
        return None


async def civitai_image(req):
    """one CivitAI image or video (a civitai.com/images/<id> link, or a /posts/<id> link: its first picture): prompt,
    settings and every resource used"""
    raw = req.query.get("url", "")
    m = IMAGE_LINK.search(raw) or re.fullmatch(r"\s*(\d{3,})\s*", raw)
    pm = POST_LINK.search(raw)
    if not m and pm:  # a post: read its first picture
        pd = await civitai_try(f"/api/v1/images?postId={int(pm.group(1))}&nsfw=X&limit=1")
        first = next(iter((pd or {}).get("items") or []), None)
        if not first or not first.get("id"):
            return web.json_response({"error": "CivitAI didn't list any pictures for that post — it may be private or removed"}, status=404)
        m = re.fullmatch(r"(\d+)", str(first["id"]))
    if not m: return web.json_response({"error": "That isn't a CivitAI picture link — paste one like https://civitai.com/images/12345678 (or civitai.red/images/…, or a /posts/… link)"}, status=400)
    iid = int(m.group(1))
    v1, gen = await asyncio.gather(
        civitai_try(f"/api/v1/images?imageId={iid}&nsfw=X&limit=1"),
        civitai_try("/api/trpc/image.getGenerationData?input=" + quote(json.dumps({"json": {"id": iid, "authed": True}}))))
    if not gen or not (((gen or {}).get("result") or {}).get("data")):
        gen = await civitai_try("/api/trpc/image.getGenerationData?input=" + quote(json.dumps({"json": {"id": iid}}))) or gen
    item = next((i for i in (v1 or {}).get("items") or [] if i.get("id") == iid), None)
    if not item:  # the site's own record of the picture (has its file even when the public list leaves it out)
        one = _trpc_data(await civitai_try("/api/trpc/image.get?input=" + quote(json.dumps({"json": {"id": iid}}))))
        if isinstance(one, dict) and one.get("url"):
            item = {**one, "url": _media_url(one, None if one.get("type") == "video" else 1200)}
    gd = ((gen or {}).get("result") or {}).get("data") or {}
    gd = gd.get("json", gd) if isinstance(gd, dict) else {}
    meta = (item or {}).get("meta") if isinstance((item or {}).get("meta"), dict) else None
    meta = meta or (gd.get("meta") if isinstance(gd.get("meta"), dict) else {}) or {}
    if isinstance(meta.get("meta"), dict): meta = {**meta["meta"], **{k: v for k, v in meta.items() if k != "meta"}}
    if not item and not gd:
        return web.json_response({"error": "CivitAI didn't return that image — it may be private or deleted, or need your API key (⋯ menu → CivitAI key)."}, status=404)
    prompt = meta.get("prompt") or ""
    if not _minor_ok(prompt):
        return web.json_response({"error": "This one can't be used here: its prompt may involve minors."}, status=451)

    # resources: CivitAI's own list first, then what's written in the metadata
    res: list[dict] = []
    for r in gd.get("resources") or []:
        res.append({"version_id": r.get("versionId") or r.get("modelVersionId"), "model_id": r.get("modelId"), "name": r.get("modelName") or r.get("name") or "",
                    "version": r.get("versionName") or "", "type": str(r.get("modelType") or r.get("type") or "").lower(), "base": r.get("baseModel") or "",
                    "weight": _num(r.get("strength") if r.get("strength") is not None else r.get("weight"))})
    if not res:
        for r in meta.get("civitaiResources") or []:
            res.append({"version_id": r.get("modelVersionId"), "model_id": None, "name": "", "version": r.get("modelVersionName") or "",
                        "type": str(r.get("type") or "").lower(), "base": "", "weight": _num(r.get("weight") if r.get("weight") is not None else r.get("strength"))})
        for r in meta.get("resources") or []:
            if not isinstance(r, dict): continue
            res.append({"version_id": None, "model_id": None, "name": r.get("name") or "", "version": "", "type": str(r.get("type") or "").lower(),
                        "base": "", "weight": _num(r.get("weight")), "hash": r.get("hash")})
        for vid in (item or {}).get("modelVersionIds") or []:
            if not any(x.get("version_id") == vid for x in res): res.append({"version_id": vid, "model_id": None, "name": "", "version": "", "type": "", "base": "", "weight": None})
    # fill in names, base model and trigger words from the model-version endpoint (by id, or by file hash)
    async def fill(r: dict):
        path = f"/api/v1/model-versions/{r['version_id']}" if r.get("version_id") else f"/api/v1/model-versions/by-hash/{r['hash']}" if r.get("hash") else None
        if not path: return
        v = await civitai_try(path)
        if not v: return
        r["version_id"] = r.get("version_id") or v.get("id")
        r["model_id"] = r.get("model_id") or v.get("modelId")
        r["name"] = r.get("name") or (v.get("model") or {}).get("name") or ""
        r["version"] = r.get("version") or v.get("name") or ""
        r["type"] = r.get("type") or str((v.get("model") or {}).get("type") or "").lower()
        r["base"] = r.get("base") or v.get("baseModel") or ""
        r["trigger"] = triggers_from(v.get("trainedWords"), v.get("description") or "")
    await asyncio.gather(*(fill(r) for r in res[:14]))
    have = {str(v.get("version_id")): k for k, v in load_reg().items() if v.get("version_id")}
    seen, out_res = set(), []
    for r in res:
        key = r.get("version_id") or r.get("name")
        if not key or key in seen: continue
        seen.add(key)
        t = r.get("type") or ""
        kind = "lora" if t in ("lora", "locon", "lycoris", "dora") else "checkpoint" if t in ("checkpoint", "model") else "embedding" if t in ("embed", "embedding", "textualinversion") else t or "other"
        if kind == "lora" and r.get("weight") is None: r["weight"] = _weight(meta, r.get("version_id") or 0, r.get("name") or "")
        out_res.append({"kind": kind, "model_id": r.get("model_id"), "version_id": r.get("version_id"), "name": r.get("name") or "(unnamed)", "version": r.get("version") or "",
                        "base": r.get("base") or "", "family": family(r.get("base") or ""), "weight": r.get("weight"), "trigger": r.get("trigger") or "",
                        "installed": have.get(str(r.get("version_id"))) if r.get("version_id") else None})
    out_res.sort(key=lambda r: {"checkpoint": 0, "lora": 1}.get(r["kind"], 2))

    url = (item or {}).get("url") or ""
    video = (item or {}).get("type") == "video" or bool(re.search(r"\.(mp4|webm|mov)(\?|$)", url))
    w, h = (item or {}).get("width"), (item or {}).get("height")
    size = meta.get("Size") or (f"{w}x{h}" if w else "")
    base = (item or {}).get("baseModel") or next((r["base"] for r in out_res if r["kind"] == "checkpoint" and r["base"]), "") or next((r["base"] for r in out_res if r["base"]), "")
    more = {k: v for k, v in meta.items() if k not in META_SHOWN and isinstance(v, (str, int, float)) and str(v).strip() and len(str(v)) < 200}
    return web.json_response({
        "id": iid, "page": f"{_page_host()}/images/{iid}", "url": _px(_thumb(url, 1200)) if not video else url, "thumb": _px(_thumb(url, 360)) if url else "",
        "video": video, "width": w, "height": h, "explicit": _explicit(item or {}), "username": (item or {}).get("username") or "",
        "prompt": prompt, "negative": meta.get("negativePrompt") or "", "sampler": meta.get("sampler") or "",
        "scheduler": meta.get("scheduler") or meta.get("Schedule type") or "", "steps": _num(meta.get("steps")), "cfg": _num(meta.get("cfgScale")),
        "seed": _num(meta.get("seed")), "size": size, "base": base, "family": family(base), "process": gd.get("process") or "",
        "comfy": bool(meta.get("comfy") or meta.get("workflow")), "more": more, "resources": out_res,
        "workflow": comfy_summary(_comfy_of(meta)), "workflow_key": (WF_CACHE.__setitem__(f"civitai:{iid}", _comfy_of(meta)) or f"civitai:{iid}") if _comfy_of(meta) else None,
    })


# ------------------------------------------------------------------ your CivitAI collections (needs your API key)
CF_IMAGES = os.environ.get("STUDIO_CIVITAI_IMAGES", "https://image.civitai.com/xG1nkqKTMzGDvpLrqFT7WA")
COLLECTION_LINK = re.compile(r"civitai\.(?:com|green|red)/collections/(\d+)", re.I)


async def civitai_trpc(proc: str, payload: dict):
    """CivitAI's own site API (what civitai.com uses), with your API key — for things the public API doesn't have"""
    if not civitai_token(): raise web.HTTPUnauthorized(text=json.dumps({"error": "Add your CivitAI API key first: ⋯ menu → CivitAI key"}), content_type="application/json")
    path = f"/api/trpc/{proc}?input=" + quote(json.dumps({"json": payload}, separators=(",", ":")))
    try:
        d = await civitai_get(path)
    except web.HTTPException as e:
        why = ""
        try: why = (json.loads(e.text or "{}").get("error") or "")
        except ValueError: pass
        msg = "CivitAI didn't accept your key for this (it needs read access to collections)" if "401" in why or "403" in why else (why or "Couldn't reach CivitAI")
        raise web.HTTPBadGateway(text=json.dumps({"error": msg}), content_type="application/json")
    return _trpc_data(d)


def _trpc_data(d):
    """CivitAI's tRPC answers come in a few shapes (a batch list, a JSON string, {result:{data:{json:…}}}, or the data itself)"""
    for _ in range(4):
        if isinstance(d, str):
            try: d = json.loads(d)
            except ValueError: return None
            continue
        if _looks_flat(d):  # the whole answer as one flat list
            d = _unflatten(d); continue
        if isinstance(d, list) and d and isinstance(d[0], dict) and ("result" in d[0] or "error" in d[0]):
            d = d[0]; continue
        break
    if isinstance(d, dict) and "error" in d and "result" not in d:
        e = d.get("error")
        msg = (((e or {}).get("json") or {}).get("message") if isinstance(e, dict) else str(e)) or "CivitAI refused"
        raise web.HTTPBadGateway(text=json.dumps({"error": f"CivitAI: {msg}"[:300]}), content_type="application/json")
    if isinstance(d, dict) and isinstance(d.get("result"), dict):
        d = d["result"].get("data", d["result"])
    if isinstance(d, dict) and "json" in d:
        d = d["json"]
    if isinstance(d, str):
        try: d = json.loads(d)
        except ValueError: return None
    if _looks_flat(d): d = _unflatten(d)
    return d


def _looks_flat(d) -> bool:
    """CivitAI's newer answers are one flat list where every field is the position of its value in that list
    (the "devalue" format): [{"nextCursor": -1, "items": 1, "source": 208}, [2, 40, …], {"id": 3, "url": 5, …}, 142720337, …]"""
    if not (isinstance(d, list) and len(d) >= 2 and isinstance(d[0], (dict, list)) and d[0]): return False
    vals = list(d[0].values()) if isinstance(d[0], dict) else d[0]
    return all(isinstance(v, int) and not isinstance(v, bool) and -6 <= v < len(d) for v in vals)


def _unflatten(values: list):
    """turn a devalue-style flat list back into the data (positions → values; -1 undefined, -2 hole, -3 NaN, -4/-5 ±inf, -6 -0;
    tagged lists like ["Date", "…"], ["Set", i…], ["Map", k, v…], ["BigInt", "…"])"""
    SPECIAL = {-1: None, -2: None, -3: None, -4: float("inf"), -5: float("-inf"), -6: 0}
    memo: dict[int, object] = {}
    def h(i):
        if not isinstance(i, int) or isinstance(i, bool): return i
        if i in SPECIAL: return SPECIAL[i]
        if i in memo: return memo[i]
        if i < 0 or i >= len(values): return None
        v = values[i]
        if isinstance(v, dict):
            out: dict = {}; memo[i] = out
            for k, x in v.items(): out[k] = h(x)
            return out
        if isinstance(v, list):
            if v and isinstance(v[0], str):
                tag = v[0]
                if tag in ("Date", "RegExp", "BigInt", "Object"): r = (int(v[1]) if tag == "BigInt" and str(v[1]).lstrip("-").isdigit() else v[1]) if len(v) > 1 else None
                elif tag == "Set": r = [h(x) for x in v[1:]]
                elif tag in ("Map", "null"): r = {str(h(v[j])): h(v[j + 1]) for j in range(1, len(v) - 1, 2)} if tag == "Map" else {str(v[j]): h(v[j + 1]) for j in range(1, len(v) - 1, 2)}
                else: r = [h(x) for x in v]
                memo[i] = r; return r
            out_l: list = []; memo[i] = out_l
            out_l.extend(h(x) for x in v)
            return out_l
        return v
    return h(0)


def _items_of(d) -> list:
    """the list of things in an answer: the answer itself, or its items / collections / data list"""
    if isinstance(d, list): return [x for x in d if isinstance(x, dict)]
    if isinstance(d, dict):
        for k in ("items", "collections", "data", "results"):
            if isinstance(d.get(k), list): return [x for x in d[k] if isinstance(x, dict)]
    return []


def _media_url(item: dict, width: int | None) -> str:
    u = str(item.get("url") or "")
    if u.startswith("http"): return _thumb(u, width) if width else u
    video = item.get("type") == "video"
    params = (f"anim=false,width={width}" if video else f"width={width}") if width else ("original=true" if not video else "transcode=true,original=true")
    name = f"{item.get('id', 'image')}.{'jpeg' if (video and width) or not video else 'mp4'}"
    return f"{CF_STATE['base'] or CF_IMAGES}/{u}/{params}/{name}"


async def civitai_collections(req):
    """your own collections on CivitAI (the ones you save posts and pictures into)"""
    d = await civitai_trpc("collection.getAllUser", {"permissions": ["VIEW", "ADD", "MANAGE"], "contributingOnly": True})
    items = _items_of(d)
    if not items and d is not None and not isinstance(d, (list, dict)):
        print("!! CivitAI collections: unexpected answer", type(d).__name__, str(d)[:200], flush=True)
    out = []
    for c in items:
        src = c.get("collection") if isinstance(c.get("collection"), dict) else c
        cid = src.get("id") or c.get("id")
        if not cid: continue
        desc = src.get("description")
        out.append({"id": cid, "name": str(src.get("name") or "Untitled"), "type": str(src.get("type") or "Image"), "description": (desc if isinstance(desc, str) else "")[:200]})
    return web.json_response({"items": out})


LORA_TYPES = {"LORA", "LoCon", "DoRA", "LoRA"}


async def civitai_collection_models(req):
    """the LoRAs saved in one of your model collections, as Browse LoRAs cards (?id=&cursor=)"""
    raw = req.query.get("id", "")
    m = COLLECTION_LINK.search(raw) or re.fullmatch(r"\s*(\d+)\s*", raw)
    if not m: return web.json_response({"error": "Pick a collection"}, status=400)
    payload = {"collectionId": int(m.group(1)), "limit": 24, "sort": "Newest", "period": "AllTime", "browsingLevel": 31}
    if req.query.get("cursor"):
        cur = req.query["cursor"]
        payload["cursor"] = int(cur) if cur.isdigit() else cur
    d = await civitai_trpc("model.getAll", payload) or {}
    ids = [i.get("id") for i in _items_of(d) if i.get("id")]
    # the full details (versions, files, trigger words, examples) come from the regular API, like every other card
    async def one(mid):
        try: return await civitai_get(f"/api/v1/models/{mid}")
        except Exception: return None  # noqa: BLE001
    models = await asyncio.gather(*(one(x) for x in ids))
    have = {str(v.get("version_id")) for v in load_reg().values()}
    items = [it for mm in models if isinstance(mm, dict) and mm.get("type") in LORA_TYPES for it in [_lora_item(mm, have)] if it]
    nxt = d.get("nextCursor") if isinstance(d, dict) else None
    return web.json_response({"items": items, "next": str(nxt) if nxt not in (None, "") else None, "skipped": len(ids) - len(items)})


async def civitai_collection(req):
    """the pictures and videos in one collection (?id= or a civitai.com/collections/… link)"""
    raw = req.query.get("id", "")
    m = COLLECTION_LINK.search(raw) or re.fullmatch(r"\s*(\d+)\s*", raw)
    if not m: return web.json_response({"error": "Pick a collection, or paste a link like https://civitai.com/collections/12345"}, status=400)
    payload = {"collectionId": int(m.group(1)), "limit": 48, "sort": "Newest", "period": "AllTime", "browsingLevel": 31}
    if req.query.get("cursor"):
        cur = req.query["cursor"]
        payload["cursor"] = int(cur) if cur.isdigit() else cur
    try:
        d = await civitai_trpc("image.getInfinite", payload) or {}
    except web.HTTPException:
        d = None
    if not _items_of(d):
        # the public API can list a collection's pictures too
        q = f"/api/v1/images?collectionId={int(m.group(1))}&limit=48&nsfw=X"
        if req.query.get("cursor"): q += f"&cursor={quote(req.query['cursor'])}"
        pub = await civitai_try(q)
        if pub and _items_of(pub):
            d = {"items": _items_of(pub), "nextCursor": (pub.get("metadata") or {}).get("nextCursor") if isinstance(pub.get("metadata"), dict) else None}
        elif d is None:
            raise web.HTTPBadGateway(text=json.dumps({"error": "CivitAI didn't give this collection's pictures — check your key has read access, or that the collection is yours / public"}), content_type="application/json")
    out = []
    for i in _items_of(d):
        try:
            if not isinstance(i, dict) or not i.get("id") or not i.get("url"): continue
            video = i.get("type") == "video"
            out.append({"id": i["id"], "thumb": _pic_link(i, 360), "url": _pic_link(i, 0 if video else 1200), "video": video,
                        "explicit": _explicit(i), "width": i.get("width"), "height": i.get("height"),
                        "has_prompt": i.get("hasPositivePrompt", i.get("hasMeta")), "has_meta": i.get("hasMeta"),
                        # made in ComfyUI = its whole workflow is in the picture (known now when the listing carries the metadata)
                        "has_workflow": (bool(i["meta"].get("comfy") or i["meta"].get("workflow")) if isinstance(i.get("meta"), dict) else (False if i.get("hasMeta") is False else WF_HAS.get(int(i["id"]))))})
        except Exception:  # noqa: BLE001
            continue
    nxt = d.get("nextCursor") if isinstance(d, dict) else None
    return web.json_response({"items": out, "next": str(nxt) if nxt not in (None, "") else None})


async def _collection_raw(cid: int, cursor=None) -> tuple[list, object]:
    """one page of a collection as CivitAI gives it (its own site API first, then the public one) → (items, next cursor)"""
    payload = {"collectionId": cid, "limit": 48, "sort": "Newest", "period": "AllTime", "browsingLevel": 31}
    if cursor not in (None, ""): payload["cursor"] = int(cursor) if str(cursor).isdigit() else cursor
    try: d = await civitai_trpc("image.getInfinite", payload) or {}
    except web.HTTPException: d = None
    if _items_of(d): return _items_of(d), (d.get("nextCursor") if isinstance(d, dict) else None)
    q = f"/api/v1/images?collectionId={cid}&limit=48&nsfw=X" + (f"&cursor={quote(str(cursor))}" if cursor not in (None, "") else "")
    pub = await civitai_try(q)
    if pub and _items_of(pub): return _items_of(pub), ((pub.get("metadata") or {}).get("nextCursor") if isinstance(pub.get("metadata"), dict) else None)
    return [], None


async def civitai_collection_summary(req):
    """What the pictures you saved have in common (?id= or a collection link): the LoRAs they were made with — most used
    first, with the usual strength, ready to add — and the settings they share. Reads up to ~190 pictures' own generation
    data; pictures without any are counted but tell nothing."""
    raw = req.query.get("id", "")
    m = COLLECTION_LINK.search(raw) or re.fullmatch(r"\s*(\d+)\s*", raw)
    if not m: return web.json_response({"error": "Pick a collection, or paste a link like https://civitai.com/collections/12345"}, status=400)
    cid = int(m.group(1))
    items, cursor = [], None
    for _ in range(4):
        page, cursor = await _collection_raw(cid, cursor)
        items += [i for i in page if isinstance(i, dict) and i.get("id")]
        if not page or cursor in (None, ""): break
    if not items:
        raise web.HTTPBadGateway(text=json.dumps({"error": "CivitAI didn't give this collection's pictures — check your key has read access, or that the collection is yours / public"}), content_type="application/json")
    sem = asyncio.Semaphore(6)
    async def meta_of(i):
        mm = i.get("meta") if isinstance(i.get("meta"), dict) else {}
        if mm.get("prompt") or mm.get("civitaiResources") or mm.get("resources") or i.get("hasMeta") is False: return mm
        async with sem: return {**mm, **(await _gen_meta(int(i["id"])))}
    metas = await asyncio.gather(*(meta_of(i) for i in items[:190]), return_exceptions=True)
    by_ver: dict = {}; by_name: dict = {}; samplers: dict = {}; steps: list = []; cfgs: list = []; told = 0
    for mm in metas:
        if not isinstance(mm, dict) or not mm: continue
        if not _minor_ok(mm.get("prompt") or ""): continue
        told += 1
        seen_here = set()
        for r in mm.get("civitaiResources") or []:
            if not isinstance(r, dict) or not r.get("modelVersionId"): continue
            if str(r.get("type") or "").lower() in ("checkpoint", "vae", "embedding", "textualinversion", "upscaler"): continue
            v = int(r["modelVersionId"])
            if v in seen_here: continue
            seen_here.add(v)
            e = by_ver.setdefault(v, {"count": 0, "weights": [], "type": str(r.get("type") or "").lower()})
            e["count"] += 1
            if isinstance(r.get("weight"), (int, float)): e["weights"].append(float(r["weight"]))
        for r in mm.get("resources") or []:
            if not isinstance(r, dict) or str(r.get("type", "")).lower() not in ("lora", "locon", "lycoris") or not r.get("name"): continue
            e = by_name.setdefault(str(r["name"])[:80], {"count": 0, "weights": []}); e["count"] += 1
            if isinstance(r.get("weight"), (int, float)): e["weights"].append(float(r["weight"]))
        for mt in re.finditer(r"<lora:([^:>]+):([\d.]+)>", mm.get("prompt") or ""):
            e = by_name.setdefault(mt.group(1)[:80], {"count": 0, "weights": []}); e["count"] += 1; e["weights"].append(float(mt.group(2)))
        sm = mm.get("sampler")
        if sm: samplers[str(sm)[:40]] = samplers.get(str(sm)[:40], 0) + 1
        for key, dst in (("steps", steps), ("cfgScale", cfgs)):
            try: dst.append(float(mm[key]))
            except (KeyError, TypeError, ValueError): pass
    have = {int(x["version_id"]) for x in load_reg().values() if isinstance(x, dict) and str(x.get("version_id") or "").isdigit()}
    top = sorted(by_ver.items(), key=lambda kv: -kv[1]["count"])[:24]
    async def named(v, e):
        d = await civitai_try(f"/api/v1/model-versions/{v}") or {}
        md = d.get("model") or {}
        if str(md.get("type") or e["type"] or "").upper() not in ("LORA", "LOCON", "DORA", "LYCORIS", ""): return None
        w = e["weights"]
        return {"version_id": v, "model_id": d.get("modelId"), "name": md.get("name") or f"version {v}", "version": d.get("name") or "", "base": d.get("baseModel") or "",
                "family": family(d.get("baseModel") or ""), "count": e["count"], "weight": round(sum(w) / len(w), 2) if w else None, "installed": v in have,
                "nsfw": bool(md.get("nsfw"))}
    loras = [x for x in await asyncio.gather(*(named(v, e) for v, e in top), return_exceptions=True) if isinstance(x, dict)]
    mid = lambda a: sorted(a)[len(a) // 2] if a else None
    return web.json_response({"pictures": len(items), "told": told, "more": cursor not in (None, ""), "loras": loras,
        "by_name": sorted(({"name": n, "count": e["count"], "weight": round(sum(e["weights"]) / len(e["weights"]), 2) if e["weights"] else None} for n, e in by_name.items()), key=lambda x: -x["count"])[:20],
        "samplers": sorted(samplers.items(), key=lambda kv: -kv[1])[:5], "steps": mid(steps), "cfg": mid(cfgs)})


BLUEPRINTS_FILE = os.path.join(STATE, "pose_blueprints.json")
_BP_BOILERPLATE = re.compile(
    r"\b(?:masterpiece|best quality|worst quality|low quality|highres|absurdres|8k|4k|uhd|raw photo|photorealistic|hyperrealistic|score_\d+(?:_up)?|source_\w+|rating_\w+)\b",
    re.I,
)
_BP_LORA_TAG = re.compile(r"<lora:[^>]+>", re.I)
_BP_TAG_RULES = [
    ("mirror", r"\bmirror\b"),
    ("selfie", r"\bselfie\b|holding (?:a )?phone"),
    ("lingerie", r"\blingerie|lace bra|bralette|panties|thong|corset|garter|stockings|thigh[- ]?highs|fishnets\b"),
    ("towel", r"\btowel\b|after shower|damp hair"),
    ("boobs", r"\bboobs|breasts|tits|topless|nipples|cleavage|underboob\b"),
    ("topless", r"\btopless|bare breasts|shirtless|pulling (?:her )?(?:top|shirt) up\b"),
    ("ass", r"\bass\b|butt|glutes|rear view|from behind|bent over|bending over"),
    ("all_fours", r"\ball fours|on all fours|doggy|hands and knees\b"),
    ("doggy", r"\bdoggy|from behind|bent over|arched back\b"),
    ("missionary", r"\bmissionary|lying on (?:her )?back.*legs (?:spread|open|apart)\b"),
    ("spread", r"\bspread(?:ing)? (?:her )?(?:legs|pussy|thighs|cheeks)\b"),
    ("touching", r"\bmasturbat|fingering|touching herself|hand between (?:her )?legs\b"),
    ("nude", r"\bnude|naked|unclothed|completely naked\b"),
    ("kneeling", r"\bkneeling|on (?:her )?knees\b"),
    ("oral_pov", r"\bopen mouth|tongue out|looking up.*pov|pov.*kneeling\b"),
    ("lying_back", r"\blying on (?:her )?back|lying back|reclining\b"),
    ("close_up", r"\bclose[- ]?up|macro|portrait\b"),
    ("full_body", r"\bfull body|head to toe|wide shot\b"),
]


def _load_blueprints() -> dict:
    try:
        with open(BLUEPRINTS_FILE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:  # noqa: BLE001
        d = {}
    if not isinstance(d, dict):
        d = {}
    d.setdefault("blueprints", [])
    d.setdefault("sources", [])
    return d


def _save_blueprints(d: dict):
    os.makedirs(STATE, exist_ok=True)
    with open(BLUEPRINTS_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2, ensure_ascii=False)
    os.replace(BLUEPRINTS_FILE + ".tmp", BLUEPRINTS_FILE)


def _strip_prompt_identity(raw_prompt: str) -> str:
    """Clean raw CivitAI prompt boilerplate and LoRA syntax into a neutral pose/scene seed."""
    cleaned = _BP_LORA_TAG.sub(" ", raw_prompt or "")
    cleaned = _BP_BOILERPLATE.sub(" ", cleaned)
    cleaned = re.sub(r"\(([^():]+):[\d.]+\)", r"\1", cleaned)
    cleaned = re.sub(r"\s*,\s*", ", ", cleaned)
    cleaned = re.sub(r"(,\s*){2,}", ", ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.")
    return cleaned[:420]


def _classify_blueprint(prompt: str, explicit_flag: bool = False) -> tuple[int, str, list[str]]:
    low = prompt.lower()
    tags = [tag for tag, pat in _BP_TAG_RULES if re.search(pat, low)]
    if any(t in tags for t in ("spread", "touching", "missionary", "oral_pov")) or ("nude" in tags and any(t in tags for t in ("doggy", "all_fours", "lying_back"))):
        tier, rating = 4, "explicit"
    elif any(t in tags for t in ("topless", "boobs", "ass", "all_fours", "doggy", "nude")):
        tier, rating = 3, "explicit"
    elif explicit_flag or any(t in tags for t in ("lingerie", "towel")):
        tier, rating = 2, "suggestive"
    else:
        tier, rating = 1, "sfw"
    if "video_ready" not in tags:
        tags.append("video_ready")
    return tier, rating, tags[:6]


def _workflow_recipe_of(mm: dict) -> dict:
    """Extract reusable non-identity ComfyUI/A1111 recipe signals (sampler, steps, cfg, node types)."""
    out: dict = {}
    for k in ("sampler", "steps", "cfgScale", "Size"):
        if mm.get(k) not in (None, ""):
            out[k] = mm[k]
    comfy = _comfy_of(mm)
    if isinstance(comfy, dict):
        out["has_comfy_workflow"] = True
        nodes = comfy.get("prompt") if isinstance(comfy.get("prompt"), dict) else comfy
        if isinstance(nodes, dict):
            node_types = sorted({str(v.get("class_type")) for v in nodes.values() if isinstance(v, dict) and v.get("class_type")})
            if node_types:
                out["node_types"] = node_types[:16]
    return out


async def blueprints_get(_req):
    """Return the saved Undress Roadmap Pose Blueprints library (cloud-synced in pose_blueprints.json)."""
    d = _load_blueprints()
    bps = d.get("blueprints") or []
    by_tier = {str(t): sum(1 for b in bps if int(b.get("tier") or 1) == t) for t in range(1, 6)}
    return web.json_response({"blueprints": bps, "count": len(bps), "by_tier": by_tier, "sources": d.get("sources") or []})


async def blueprints_put(req):
    """Save or merge custom Pose Blueprints (e.g. edited roadmap or Candy reference poses)."""
    body = await req.json()
    if not isinstance(body, dict) or not isinstance(body.get("blueprints"), list):
        return web.json_response({"error": "Expected {blueprints: [...]}"}, status=400)
    d = _load_blueprints()
    mode = str(body.get("mode") or "replace")
    incoming = [b for b in body["blueprints"] if isinstance(b, dict) and _minor_ok(json.dumps(b))]
    if mode == "merge":
        seen = {str(b.get("pose") or "").strip().lower() for b in d["blueprints"]}
        for b in incoming:
            key = str(b.get("pose") or "").strip().lower()
            if key and key not in seen:
                seen.add(key)
                d["blueprints"].append(b)
    else:
        d["blueprints"] = incoming
    _save_blueprints(d)
    return web.json_response({"ok": True, "count": len(d["blueprints"])})


async def civitai_export_blueprints(req):
    """
    Bulk-export a CivitAI saved collection (and/or pasted Candy pose notes) into identity-stripped,
    tier-classified Undress Roadmap Pose Blueprints saved to pose_blueprints.json.
    """
    body = await req.json() if req.can_read_body else {}
    raw = str(body.get("id") or body.get("collection") or req.query.get("id", "")).strip()
    max_items = max(1, min(190, int(body.get("max_items") or 96)))
    candy_notes = str(body.get("candy_examples") or "").strip()
    extracted: list[dict] = []
    source_meta: dict = {"exported_at": int(time.time()), "collection": raw or None, "with_workflow": 0}

    if raw:
        m = COLLECTION_LINK.search(raw) or re.fullmatch(r"\s*(\d+)\s*", raw)
        if not m:
            return web.json_response({"error": "Pick a collection, or paste a link like https://civitai.com/collections/12345"}, status=400)
        cid = int(m.group(1))
        items, cursor = [], None
        for _ in range(4):
            page, cursor = await _collection_raw(cid, cursor)
            items += [i for i in page if isinstance(i, dict) and i.get("id")]
            if not page or cursor in (None, "") or len(items) >= max_items:
                break
        if not items:
            raise web.HTTPBadGateway(text=json.dumps({"error": "CivitAI returned no items for this collection — verify your API key and collection access"}), content_type="application/json")
        sem = asyncio.Semaphore(6)
        async def meta_of(i):
            mm = i.get("meta") if isinstance(i.get("meta"), dict) else {}
            if mm.get("prompt") or i.get("hasMeta") is False:
                return i, mm
            async with sem:
                return i, {**mm, **(await _gen_meta(int(i["id"])))}
        pairs = await asyncio.gather(*(meta_of(i) for i in items[:max_items]), return_exceptions=True)
        for pair in pairs:
            if not isinstance(pair, tuple):
                continue
            item, mm = pair
            if not isinstance(mm, dict):
                continue
            raw_prompt = str(mm.get("prompt") or "").strip()
            if not raw_prompt or not _minor_ok(raw_prompt):
                continue
            pose_seed = _strip_prompt_identity(raw_prompt)
            if len(pose_seed) < 12:
                continue
            tier, rating, tags = _classify_blueprint(pose_seed, _explicit(item))
            recipe = _workflow_recipe_of(mm)
            if recipe.get("has_comfy_workflow"):
                source_meta["with_workflow"] += 1
            extracted.append({
                "id": f"civitai-{item['id']}",
                "source": "civitai",
                "civitai_id": item["id"],
                "title": f"Tier {tier} · {', '.join(tags[:2]).replace('_', ' ').title()}",
                "tier": tier,
                "rating": rating,
                "tags": tags,
                "pose": pose_seed,
                "recipe": recipe,
            })

    if candy_notes:
        for idx, line in enumerate(candy_notes.splitlines(), 1):
            clean = line.strip(" -*•\t")
            if len(clean) < 10 or not _minor_ok(clean):
                continue
            tier, rating, tags = _classify_blueprint(clean, True)
            extracted.append({
                "id": f"candy-{int(time.time())}-{idx}",
                "source": "candy",
                "title": f"Tier {tier} · {', '.join(tags[:2]).replace('_', ' ').title()}",
                "tier": tier,
                "rating": rating,
                "tags": tags,
                "pose": clean[:420],
            })

    d = _load_blueprints()
    seen = {str(b.get("pose") or "").strip().lower() for b in d["blueprints"]}
    added = 0
    for bp in extracted:
        key = bp["pose"].strip().lower()
        if key not in seen:
            seen.add(key)
            d["blueprints"].append(bp)
            added += 1
    source_meta["added"] = added
    source_meta["scanned"] = len(extracted)
    d["sources"] = ([source_meta] + (d.get("sources") or []))[:20]
    _save_blueprints(d)
    by_tier = {str(t): sum(1 for b in d["blueprints"] if int(b.get("tier") or 1) == t) for t in range(1, 6)}
    return web.json_response({"ok": True, "added": added, "total": len(d["blueprints"]), "by_tier": by_tier, "with_workflow": source_meta["with_workflow"], "sample": extracted[:8]})


WF_HAS: dict[int, bool] = {}


async def civitai_workflows(req):
    """GET ?ids=1,2,3 → {id: true/false}: which of these CivitAI pictures carry a ComfyUI workflow (cached)"""
    ids = [int(x) for x in req.query.get("ids", "").split(",") if x.strip().isdigit()][:48]
    todo = [i for i in ids if i not in WF_HAS]
    sem = asyncio.Semaphore(8)

    async def one(iid: int):
        async with sem:
            try:
                d = await asyncio.wait_for(civitai_try(f"/api/v1/images?imageId={iid}&nsfw=X&limit=1"), 10)
                it = next((x for x in (d or {}).get("items") or [] if x.get("id") == iid), None)
                meta = it.get("meta") if isinstance(it, dict) and isinstance(it.get("meta"), dict) else None
                if meta is None: return
                if isinstance(meta.get("meta"), dict): meta = {**meta["meta"], **meta}
                WF_HAS[iid] = bool(meta.get("comfy") or meta.get("workflow"))
            except Exception:  # noqa: BLE001
                pass
    await asyncio.gather(*(one(i) for i in todo))
    return web.json_response({str(i): WF_HAS.get(i) for i in ids})


async def civitai_workflows_zip(req):
    """POST {links: [...]} (CivitAI picture links or ids) → a .zip: per picture its ComfyUI workflow (API + UI form, when it
    has one) and info.json (model, prompt, settings, resources), plus summary.csv — to study or compare workflows"""
    import csv, io, zipfile
    d = await req.json()
    ids: list[int] = []
    for x in d.get("links") or []:
        m = IMAGE_LINK.search(str(x)) or re.fullmatch(r"\s*(\d{3,})\s*", str(x))
        if m and int(m.group(1)) not in ids: ids.append(int(m.group(1)))
    ids = ids[:200]
    if not ids: return web.json_response({"error": "No CivitAI picture links in that"}, status=400)
    sem = asyncio.Semaphore(6)
    rows: list[dict] = []
    buf = io.BytesIO()
    z = zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED)

    async def one(n: int, iid: int):
        async with sem:
            row = {"n": n + 1, "id": iid, "link": f"https://civitai.com/images/{iid}", "workflow": "", "base": "", "nodes": "", "resources": "", "note": ""}
            try:
                v1, gen = await asyncio.gather(
                    asyncio.wait_for(civitai_try(f"/api/v1/images?imageId={iid}&nsfw=X&limit=1"), 15),
                    asyncio.wait_for(civitai_try("/api/trpc/image.getGenerationData?input=" + quote(json.dumps({"json": {"id": iid, "authed": True}}))), 15))
                item = next((i for i in (v1 or {}).get("items") or [] if i.get("id") == iid), None)
                gd = ((gen or {}).get("result") or {}).get("data") or {}
                gd = gd.get("json", gd) if isinstance(gd, dict) else {}
                meta = (item or {}).get("meta") if isinstance((item or {}).get("meta"), dict) else None
                meta = meta or (gd.get("meta") if isinstance(gd.get("meta"), dict) else {}) or {}
                if isinstance(meta.get("meta"), dict): meta = {**meta["meta"], **{k: v for k, v in meta.items() if k != "meta"}}
                if not item and not gd: row["note"] = "CivitAI didn't return it (private, deleted, or needs your key)"; rows.append(row); return
                prompt = meta.get("prompt") or ""
                if not _minor_ok(prompt): row["note"] = "left out: its prompt may involve minors"; rows.append(row); return
                res = [{"name": r.get("modelName") or r.get("name") or "", "version": r.get("versionName") or "", "type": str(r.get("modelType") or r.get("type") or "").lower(),
                        "base": r.get("baseModel") or "", "weight": r.get("strength") if r.get("strength") is not None else r.get("weight"), "version_id": r.get("versionId") or r.get("modelVersionId")}
                       for r in gd.get("resources") or []]
                comfy = _comfy_of(meta)
                folder = f"{n + 1:03d}_{iid}"
                info = {"link": row["link"], "base_model": (item or {}).get("baseModel") or meta.get("baseModel") or "", "prompt": prompt, "negative": meta.get("negativePrompt") or "",
                        "sampler": meta.get("sampler"), "scheduler": meta.get("scheduler"), "steps": meta.get("steps"), "cfg": meta.get("cfgScale"), "seed": meta.get("seed"),
                        "size": meta.get("Size") or (f"{(item or {}).get('width')}x{(item or {}).get('height')}"), "denoise": meta.get("Denoising strength") or meta.get("denoise"),
                        "resources": res or meta.get("civitaiResources") or meta.get("resources") or [], "made_with": "ComfyUI" if comfy else (meta.get("generationProcess") or "")}
                z.writestr(f"{folder}/info.json", json.dumps(info, indent=1))
                if comfy and comfy.get("prompt"): z.writestr(f"{folder}/workflow_api.json", json.dumps(comfy["prompt"], indent=1))
                if comfy and comfy.get("workflow"): z.writestr(f"{folder}/workflow_ui.json", json.dumps(comfy["workflow"], indent=1))
                nodes = sorted({v.get("class_type", "") for v in (comfy or {}).get("prompt", {}).values() if isinstance(v, dict)}) if comfy and comfy.get("prompt") else \
                        sorted({str(nd.get("type", "")) for nd in ((comfy or {}).get("workflow") or {}).get("nodes", []) if isinstance(nd, dict)}) if comfy else []
                row.update(workflow="yes" if comfy else "no", base=info["base_model"], nodes=" ".join(nodes),
                           resources="; ".join(f"{r['type']}:{r['name']} {r['version']} @{r['weight']}" for r in res) if res else "")
            except Exception as e:  # noqa: BLE001
                row["note"] = f"couldn't read it: {e}"
            rows.append(row)
    await asyncio.gather(*(one(n, i) for n, i in enumerate(ids)))
    out = io.StringIO(); w = csv.DictWriter(out, fieldnames=["n", "id", "link", "workflow", "base", "resources", "nodes", "note"]); w.writeheader()
    for r in sorted(rows, key=lambda r: r["n"]): w.writerow(r)
    z.writestr("summary.csv", out.getvalue())
    z.close()
    return web.Response(body=buf.getvalue(), content_type="application/zip", headers={"Content-Disposition": f'attachment; filename="civitai-workflows-{len(ids)}.zip"'})


async def civitai_debug(req):
    """for the Check-everything report: which key is used, which CivitAI sites answer, and what the first collection looks like"""
    if req.query.get("link"):  # one link you pasted: exactly what each attempt answered
        out = {"link": req.query["link"], "read": await _try_read_image(req.query["link"])}
        mm = IMAGE_LINK.search(req.query["link"]) or POST_LINK.search(req.query["link"])
        if mm:
            iid = mm.group(1)
            for h in civitai_hosts():
                d, err = await _civitai_get_from(h, f"/api/v1/images?{'postId' if POST_LINK.search(req.query['link']) else 'imageId'}={iid}&nsfw=X&limit=1")
                out[f"v1 {h}"] = err or f"{len((d or {}).get('items') or [])} item(s)"
        return web.json_response(out)
    out: dict = {"key": "template" if (os.environ.get("CIVITAI_TOKEN") or os.environ.get("CIVITAI_API_KEY")) else "studio" if civitai_token() else "none", "hosts": [], "keys": len(civitai_tokens())}
    for h in civitai_hosts():
        d, err = await _civitai_get_from(h, "/api/v1/models?limit=1&nsfw=true")
        out["hosts"].append({"host": h, "ok": not err, "error": err, "got": len((d or {}).get("items") or []) if isinstance(d, dict) else 0})
    try:
        cols = _items_of(await civitai_trpc("collection.getAllUser", {"permissions": ["VIEW", "ADD", "MANAGE"], "contributingOnly": True}))
        out["collections"] = len(cols)
        for c in cols[:12]:
            src = c.get("collection") if isinstance(c.get("collection"), dict) else c
            if str(src.get("type")) != "Image": continue
            cid = src.get("id") or c.get("id")
            r = await civitai_collection(type("R", (), {"query": {"id": str(cid)}})())
            body = json.loads(r.text)
            its = body.get("items") or []
            try:  # what CivitAI itself answered for that collection (the first picture's fields, trimmed)
                raw = _items_of(await civitai_trpc("image.getInfinite", {"collectionId": int(cid), "limit": 2, "sort": "Newest", "period": "AllTime", "browsingLevel": 31}))
                out["raw_first_item"] = {k: (v if isinstance(v, (int, float, bool)) or v is None else str(v)[:120]) for k, v in (raw[0] if raw else {}).items()}
            except Exception as e:  # noqa: BLE001
                out["raw_first_item"] = f"{type(e).__name__}: {e}"[:200]
            out["sample"] = {"collection": src.get("name"), "id": cid, "items": len(its), "thumb": its[0]["thumb"] if its else None}
            if its:  # the by-id lookup the collection pictures now use
                try: out["sample"]["by_id"] = (await _pic_url(int(its[0]["id"])))[:160] or "no address"
                except Exception as e: out["sample"]["by_id"] = f"{type(e).__name__}: {e}"[:160]  # noqa: BLE001
                out["sample"]["key_built_loads"] = CF_STATE["ok"]
            if its:
                try:
                    from urllib.parse import parse_qs, urlsplit
                    direct = (parse_qs(urlsplit(its[0]["thumb"]).query).get("u") or [its[0]["thumb"]])[0]
                    out["sample"]["thumb_url"] = direct
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
                        async with s.get(direct, headers={"User-Agent": "Mozilla/5.0"}) as rr: out["sample"]["thumb_status"] = rr.status
                except Exception as e:  # noqa: BLE001
                    out["sample"]["thumb_status"] = f"{type(e).__name__}: {e}"[:120]
                out["sample"]["image_read"] = (await _try_read_image(its[0]["id"]))
            break
    except web.HTTPException as e:
        out["collections_error"] = e.text[:200]
    return web.json_response(out)


async def _try_read_image(iid) -> str:
    try:
        r = await civitai_image(type("R", (), {"query": {"url": str(iid)}})())
        return "ok" if r.status == 200 else f"{r.status}: {r.text[:120]}"
    except web.HTTPException as e:
        return f"{e.status}: {(e.text or '')[:120]}"


# ------------------------------------------------------------------ workflow observer: what's inside a picture/video
def _comfy_of(meta: dict) -> dict | None:
    """CivitAI keeps a ComfyUI picture's workflow in meta.comfy (a JSON string or object): {prompt: API graph, workflow: UI graph}"""
    c = meta.get("comfy") or meta.get("workflow")
    if isinstance(c, str):
        try: c = json.loads(c)
        except json.JSONDecodeError: return None
    if not isinstance(c, dict): return None
    if "prompt" in c or "workflow" in c:
        p, w = c.get("prompt"), c.get("workflow")
        if isinstance(p, str):
            try: p = json.loads(p)
            except json.JSONDecodeError: p = None
        if isinstance(w, str):
            try: w = json.loads(w)
            except json.JSONDecodeError: w = None
        return {"prompt": p if isinstance(p, dict) else None, "workflow": w if isinstance(w, dict) else None}
    if all(isinstance(v, dict) and "class_type" in v for v in list(c.values())[:3]): return {"prompt": c, "workflow": None}
    if "nodes" in c: return {"prompt": None, "workflow": c}
    return None


SAMPLERS = ("KSampler", "KSamplerAdvanced", "SamplerCustom", "SamplerCustomAdvanced", "KSampler (Efficient)", "KSamplerSelect", "BasicScheduler", "RandomNoise")


def _graph_from_ui(w: dict) -> dict:
    """a UI workflow (nodes + links) → a rough API-style graph (good enough to read prompts and settings)"""
    links = {l[0]: (l[1], l[2]) for l in w.get("links") or [] if isinstance(l, list) and len(l) >= 3}
    g = {}
    for n in w.get("nodes") or []:
        inputs = {}
        for i in n.get("inputs") or []:
            if i.get("link") in links: inputs[i.get("name")] = [str(links[i["link"]][0]), links[i["link"]][1]]
        vals = n.get("widgets_values")
        if isinstance(vals, list):
            for k, v in zip([i.get("name") for i in n.get("inputs") or [] if i.get("widget")] or [], vals): inputs.setdefault(k, v)
            inputs["_widgets"] = vals
        elif isinstance(vals, dict): inputs.update(vals)
        g[str(n.get("id"))] = {"class_type": n.get("type"), "inputs": inputs, "_meta": {"title": n.get("title") or n.get("type")}}
    return g


def _resolve_text(g: dict, link, depth=0) -> str:
    if isinstance(link, str): return link
    if depth > 6 or not isinstance(link, list) or not link: return ""
    n = g.get(str(link[0])) or {}
    ins = n.get("inputs") or {}
    for k in ("text", "prompt", "string", "value", "text_g", "positive", "string_a", "Text", "STRING"):
        v = ins.get(k)
        if isinstance(v, str) and v.strip(): return v
        if isinstance(v, list): 
            t = _resolve_text(g, v, depth + 1)
            if t: return t
    w = ins.get("_widgets")
    if isinstance(w, list):
        t = next((x for x in w if isinstance(x, str) and len(x) > 12), "")
        if t: return t
    for v in ins.values():
        if isinstance(v, list):
            t = _resolve_text(g, v, depth + 1)
            if t: return t
    return ""


def comfy_summary(c: dict | None) -> dict | None:
    """the important parts of a ComfyUI graph: prompts, sampler settings, models, LoRAs, size — plus a node list"""
    if not c: return None
    g = c.get("prompt") or (_graph_from_ui(c["workflow"]) if c.get("workflow") else {})
    if not g: return None
    out = {"nodes": [], "loras": [], "models": [], "prompt": "", "negative": "", "settings": {}, "has_ui": bool(c.get("workflow")), "has_api": bool(c.get("prompt"))}
    for nid, n in g.items():
        if not isinstance(n, dict): continue
        t = str(n.get("class_type") or ""); ins = n.get("inputs") or {}
        vals = {k: v for k, v in ins.items() if not k.startswith("_") and isinstance(v, (str, int, float, bool)) and len(str(v)) < 120}
        out["nodes"].append({"id": nid, "type": t, "title": (n.get("_meta") or {}).get("title") or t, "values": dict(list(vals.items())[:6])})
        for k in ("ckpt_name", "unet_name", "model_name", "clip_name", "vae_name"):
            if isinstance(ins.get(k), str): out["models"].append({"kind": k.split("_")[0], "name": ins[k]})
        if "lora_name" in ins and isinstance(ins.get("lora_name"), str):
            out["loras"].append({"name": ins["lora_name"], "weight": ins.get("strength_model", ins.get("strength"))})
        for k, v in ins.items():  # rgthree Power Lora Loader: lora_1: {on, lora, strength}
            if isinstance(v, dict) and v.get("lora") and v.get("on", True): out["loras"].append({"name": v["lora"], "weight": v.get("strength")})
        if t in SAMPLERS or "sampler" in t.lower():
            for k, nk in (("steps", "steps"), ("cfg", "cfg"), ("sampler_name", "sampler"), ("scheduler", "scheduler"), ("seed", "seed"), ("noise_seed", "seed"), ("denoise", "denoise")):
                if isinstance(ins.get(k), (int, float, str)) and nk not in out["settings"]: out["settings"][nk] = ins[k]
            if not out["prompt"] and "positive" in ins: out["prompt"] = _resolve_text(g, ins["positive"])
            if not out["negative"] and "negative" in ins: out["negative"] = _resolve_text(g, ins["negative"])
        if t in ("EmptyLatentImage", "EmptySD3LatentImage", "EmptyHunyuanLatentVideo") and "size" not in out["settings"]:
            if isinstance(ins.get("width"), int): out["settings"]["size"] = f"{ins['width']}x{ins.get('height')}"
    if not out["prompt"]:  # e.g. guiders / video graphs: the longest prompt-like text
        texts = sorted([v for n in g.values() if isinstance(n, dict) for k, v in (n.get("inputs") or {}).items() if k in ("text", "prompt") and isinstance(v, str)], key=len, reverse=True)
        out["prompt"] = texts[0] if texts else ""
    out["nodes"] = out["nodes"][:80]
    return out


def parse_a1111(text: str) -> dict:
    """'prompt\nNegative prompt: …\nSteps: 30, Sampler: …' → fields"""
    lines = text.strip().split("\n")
    last = lines[-1] if lines and re.search(r"\bSteps: \d", lines[-1]) else ""
    body = "\n".join(lines[:-1] if last else lines)
    neg = ""
    if "\nNegative prompt:" in "\n" + body:
        body, neg = re.split(r"(?:^|\n)Negative prompt:\s*", body, maxsplit=1)
    kv = dict(re.findall(r'\s*([\w ]+):\s*("(?:\\.|[^"])*"|[^,]*)(?:,|$)', last)) if last else {}
    kv = {k.strip(): v.strip().strip('"') for k, v in kv.items()}
    loras = [{"name": m[0], "weight": float(m[1])} for m in re.findall(r"<lora:([^:>]+):([\d.]+)>", body)]
    for item in (kv.get("Lora hashes") or "").split(","):
        if ":" in item and not any(l["name"] == item.split(":")[0].strip() for l in loras): loras.append({"name": item.split(":")[0].strip(), "weight": None})
    return {"prompt": body.strip(), "negative": neg.strip(), "kv": kv, "loras": loras}


def read_media_meta(path: str) -> dict:
    """the prompt / settings / workflow a file carries: PNG text chunks (A1111 'parameters', ComfyUI 'prompt' + 'workflow'),
    JPEG/WEBP EXIF UserComment, or a video's metadata tags"""
    info: dict = {}
    ext = os.path.splitext(path)[1].lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp"):
        from PIL import Image
        with Image.open(path) as im:
            info = {k: v for k, v in (im.info or {}).items() if isinstance(v, (str, bytes))}
            try:
                exif = im.getexif()
                uc = exif.get_ifd(0x8769).get(0x9286) if exif else None  # UserComment
                if uc:
                    b = uc if isinstance(uc, bytes) else str(uc).encode()
                    t = b[8:].decode("utf-16-be", errors="ignore") if b[:8] == b"UNICODE\x00" else b[8:].decode("utf-8", errors="ignore") if b[:5] == b"ASCII" else b.decode("utf-8", errors="ignore")
                    if t.strip(): info.setdefault("parameters", t.strip("\x00 "))
                desc = exif.get(0x010E) if exif else None  # ImageDescription (some tools put the workflow here)
                if desc: info.setdefault("description", desc)
            except Exception:  # noqa: BLE001
                pass
            size = f"{im.width}x{im.height}"
    else:
        r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path], capture_output=True, text=True, timeout=30)
        d = json.loads(r.stdout or "{}")
        info = {k.lower(): v for k, v in ((d.get("format") or {}).get("tags") or {}).items()}
        v = next((x for x in d.get("streams", []) if x.get("codec_type") == "video"), {})
        size = f"{v.get('width')}x{v.get('height')}" if v else ""
    info = {k: (v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else v) for k, v in info.items()}
    comfy = None
    for key in ("prompt", "workflow", "comment", "description"):
        raw = info.get(key)
        if not isinstance(raw, str) or not raw.lstrip().startswith("{"): continue
        try: j = json.loads(raw)
        except json.JSONDecodeError: continue
        if key == "workflow" or "nodes" in j: comfy = {**(comfy or {}), "workflow": j}
        elif "prompt" in j or "workflow" in j: comfy = _comfy_of(j)
        else: comfy = {**(comfy or {}), "prompt": j}
    summary = comfy_summary(comfy) if comfy else None
    a = parse_a1111(info["parameters"]) if isinstance(info.get("parameters"), str) else None
    st = (summary or {}).get("settings", {})
    kv = (a or {}).get("kv", {})
    reg = load_reg()
    by_file = {os.path.basename(k).rsplit(".", 1)[0].lower(): k for k in reg}
    loras = (a or {}).get("loras") or (summary or {}).get("loras") or []
    res = []
    for l in loras:
        n = os.path.basename(str(l["name"])).rsplit(".", 1)[0]
        hit = by_file.get(n.lower())
        info_ = reg.get(hit, {}) if hit else {}
        res.append({"kind": "lora", "model_id": info_.get("model_id"), "version_id": info_.get("version_id"), "name": info_.get("title") or n, "version": "",
                    "base": info_.get("base", ""), "family": family(info_.get("base", "")) if info_ else "unknown", "weight": l.get("weight"), "trigger": info_.get("trigger", ""), "installed": hit})
    for m in (summary or {}).get("models", [])[:3]:
        if m["kind"] in ("ckpt", "unet"): res.insert(0, {"kind": "checkpoint", "model_id": None, "version_id": None, "name": m["name"], "version": "", "base": "", "family": "unknown", "weight": None, "trigger": "", "installed": None})
    if kv.get("Model"): res.insert(0, {"kind": "checkpoint", "model_id": None, "version_id": None, "name": kv["Model"], "version": "", "base": "", "family": "unknown", "weight": None, "trigger": "", "installed": None})
    def num(x):
        try: f = float(x); return int(f) if f.is_integer() else f
        except (TypeError, ValueError): return None
    return {
        "found": bool(a or summary), "source": "a1111" if a else "comfyui" if summary else None,
        "prompt": (a or {}).get("prompt") or (summary or {}).get("prompt") or "", "negative": (a or {}).get("negative") or (summary or {}).get("negative") or "",
        "sampler": kv.get("Sampler") or str(st.get("sampler") or ""), "scheduler": kv.get("Schedule type") or str(st.get("scheduler") or ""),
        "steps": num(kv.get("Steps") or st.get("steps")), "cfg": num(kv.get("CFG scale") or st.get("cfg")), "seed": num(kv.get("Seed") or st.get("seed")),
        "size": kv.get("Size") or st.get("size") or size, "resources": res, "workflow": summary,
        "more": {k: v for k, v in kv.items() if k not in ("Steps", "Sampler", "Schedule type", "CFG scale", "Seed", "Size", "Model", "Lora hashes") and len(v) < 160},
        "raw_workflow": comfy,
    }


async def media_meta(req):
    """What's inside one of your files (an upload, an output, a tray item)?"""
    d = await req.json()
    src = safe_join(folder(d.get("type", "input")), d.get("subfolder", ""), d["filename"])
    if d.get("type", "input") == "output": await _cloud_ensure_path(src)
    if not os.path.isfile(src): raise web.HTTPNotFound()
    try:
        out = await asyncio.get_running_loop().run_in_executor(None, read_media_meta, src)
    except Exception as e:  # noqa: BLE001
        return web.json_response({"found": False, "error": f"Couldn't read it: {type(e).__name__}"})
    if not _minor_ok(out.get("prompt")): return web.json_response({"found": False, "error": "This one can't be used here: its prompt may involve minors."}, status=451)
    raw = out.pop("raw_workflow", None)
    if raw:
        WF_CACHE[f"file:{d['filename']}"] = raw
        out["workflow_key"] = f"file:{d['filename']}"
    return web.json_response(out)


async def catalog_graph(req):
    """Return the embedded ComfyUI API graph of a picture so the Catalog can remake it in place with a fresh seed."""
    d = await req.json()
    src = safe_join(folder(d.get("type", "output")), d.get("subfolder", ""), d["filename"])
    if d.get("type", "output") == "output": await _cloud_ensure_path(src)
    if not os.path.isfile(src): raise web.HTTPNotFound()
    try:
        out = await asyncio.get_running_loop().run_in_executor(None, read_media_meta, src)
    except Exception as e:  # noqa: BLE001
        return web.json_response({"ok": False, "error": f"Couldn't read it: {type(e).__name__}"})
    if not _minor_ok(out.get("prompt")):
        return web.json_response({"ok": False, "error": "This one can't be remade here: its prompt may involve minors."}, status=451)
    raw = out.get("raw_workflow") or {}
    graph = raw.get("prompt") if isinstance(raw, dict) else None
    missing_inputs = []
    if isinstance(graph, dict):
        inp_dir = folder("input")
        for node in graph.values():
            if isinstance(node, dict) and node.get("class_type") == "LoadImage":
                img = (node.get("inputs") or {}).get("image")
                if isinstance(img, str) and img and not os.path.isfile(os.path.join(inp_dir, img)):
                    missing_inputs.append(img)
    return web.json_response({
        "ok": True,
        "graph": graph if isinstance(graph, dict) else None,
        "prompt": out.get("prompt") or "",
        "missing_inputs": missing_inputs,
    })


WF_CACHE: dict[str, dict] = {}
WORKFLOWS = os.environ.get("H3_WORKFLOWS") or os.path.join(COMFY_DIR, "user", "default", "workflows")


async def workflow_save(req):
    """put a picture's workflow into ComfyUI's Workflows list (so 'Open in ComfyUI' shows it there)"""
    d = await req.json()
    raw = WF_CACHE.get(str(d.get("key")))
    if raw is None and d.get("civitai_id"):
        g = await civitai_try(f"/api/v1/images?imageId={int(d['civitai_id'])}&nsfw=X&limit=1")
        item = next((i for i in (g or {}).get("items") or [] if i.get("id") == int(d["civitai_id"])), None)
        raw = _comfy_of((item or {}).get("meta") or {}) if item else None
    if not raw: raise web.HTTPNotFound(text="No workflow found for this one")
    wf = raw.get("workflow") or raw.get("prompt")
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(d.get("name") or "imported"))[:60] + ".json"
    os.makedirs(WORKFLOWS, exist_ok=True)
    with open(os.path.join(WORKFLOWS, name), "w") as f: json.dump(wf, f)
    return web.json_response({"name": name, "format": "ui" if raw.get("workflow") else "api"})


async def civitai_fetch_media(req):
    """copy a CivitAI image/video into ComfyUI's input folder so it can be a reference"""
    d = await req.json()
    url = str(d.get("url") or "")
    if url.startswith("/studio-api/civitai/media?u="):  # a picture shown through this rental: the real link inside it
        from urllib.parse import parse_qs, urlsplit
        url = (parse_qs(urlsplit(url).query).get("u") or [""])[0]
    if url.startswith("/studio-api/civitai/pic?"):  # a collection picture: its real address, looked up by id
        from urllib.parse import parse_qs, urlsplit
        q = parse_qs(urlsplit(url).query)
        iid = int((q.get("id") or ["0"])[0] or 0)
        url = _sized(await _pic_url(iid), 0, (q.get("v") or ["0"])[0] == "1") if iid else ""
        if not url: raise web.HTTPNotFound(text="CivitAI didn't give this picture's address")
    host = re.match(r"https://([^/]+)/", url)
    test_host = re.match(r"https?://([^/]+)", CIVITAI).group(1) if CIVITAI != "https://civitai.com" else None
    if not host and test_host: host = re.match(r"http://([^/]+)/", url)
    if not host or not (re.search(r"(^|\.)civitai\.(com|red|green)$", host.group(1)) or host.group(1) == test_host): raise web.HTTPBadRequest(text="Only CivitAI media can be fetched")
    url = re.sub(r"/(width=\d+|original=true)(/|$)", "/original=true\\2", url)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as s:
        async with s.get(url) as r:
            if r.status != 200: raise web.HTTPBadGateway(text=f"CivitAI said {r.status}")
            ct = r.headers.get("Content-Type", "")
            ext = ".mp4" if "mp4" in ct else ".webm" if "webm" in ct else ".png" if "png" in ct else ".webp" if "webp" in ct else ".gif" if "gif" in ct else ".jpg"
            name = unique_input_name(f"civitai_{int(d.get('id') or 0)}{ext}")
            dest = os.path.join(INPUT, name)
            size = 0
            with open(dest + ".part", "wb") as f:
                async for chunk in r.content.iter_chunked(1 << 20):
                    size += len(chunk)
                    if size > 1024 ** 3: raise web.HTTPRequestEntityTooLarge(max_size=1024 ** 3, actual_size=size)
                    f.write(chunk)
    os.replace(dest + ".part", dest)
    k = kind_of(name)
    return web.json_response({"name": name, "kind": k, **(probe(dest) if k != "image" else {})})


async def add_lora(req):
    d = await req.json()
    jid = uuid.uuid4().hex[:10]
    LORA_JOBS[jid] = job = {"id": jid, "status": "running", "progress": 0.0}
    _spawn(lora_job(job, d.get("url", "")))
    return web.json_response({"id": jid})


async def lora_job_status(req):
    j = LORA_JOBS.get(req.match_info["id"])
    if not j: raise web.HTTPNotFound()
    return web.json_response(j)


def safetensors_meta(path: str) -> dict:
    """the training notes inside a .safetensors file (base model, trigger phrase) — no need to load the weights"""
    try:
        with open(path, "rb") as f:
            n = int.from_bytes(f.read(8), "little")
            if not 0 < n < 50_000_000: return {}
            return json.loads(f.read(n)).get("__metadata__") or {}
    except Exception:  # noqa: BLE001
        return {}


def meta_base(m: dict) -> str:
    arch = (m.get("modelspec.architecture") or "").lower()
    ver = (m.get("ss_base_model_version") or "").lower()
    both = f"{arch} {ver} {(m.get('ss_sd_model_name') or '').lower()}"
    if "anima" in both: return "Anima"
    if re.search(r"krea\s*-?\s*2", both): return "Krea 2"
    if "qwen" in both: return "Qwen"
    if "illustrious" in both: return "Illustrious"
    if "noob" in both: return "NoobAI"
    if "pony" in both: return "Pony"
    if "xl" in both or "sdxl" in both: return "SDXL 1.0"
    if "minimax" in both or "h3" in arch: return "MiniMax H3"
    return ""


async def _backup_lora(path: str) -> bool:
    """your own LoRA (uploaded or trained here) → your drive's "H3 Studio/loras" (and B2 when the template has it), so a
    new rental gets it back. True when at least one copy landed."""
    ok = False
    if _proton_on():
        await _proton_setup()
        folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
        rc, out = await _rclone("copy", path, f"proton:{folder}/loras", "--retries", "3", timeout=1800)
        if rc == 0: ok = True
        else: print("!! LoRA backup to your drive failed:", _redact(out)[-300:], flush=True)
    if os.environ.get("RCLONE_REMOTE"):
        p = await asyncio.create_subprocess_exec("rclone", "copy", path, f"{os.environ['RCLONE_REMOTE'].rstrip('/')}/_loras",
                                                 stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await p.communicate()
        if p.returncode == 0: ok = True
        else: print("!! LoRA backup to B2 failed:", err.decode(errors="ignore")[-300:], flush=True)
    return ok


async def _restore_lora(rel: str):
    """an uploaded/trained LoRA that isn't on this rental: bring it back from your drive (H3 Studio/loras)"""
    try:
        if not _proton_on(): return
        await _proton_setup()
        folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
        dest_dir = os.path.join(LORAS, os.path.dirname(rel)); os.makedirs(dest_dir, exist_ok=True)
        rc, out = await _rclone("copy", f"proton:{folder}/loras/{os.path.basename(rel)}", dest_dir, "--retries", "3", timeout=3600)
        print(f"LoRA {rel} from your drive: {'back' if rc == 0 and os.path.isfile(os.path.join(LORAS, rel)) else 'not found — ' + _redact(out)[-200:]}", flush=True)
    finally:
        _FETCHING.discard(rel)


async def _backfill_lora_backups():
    """LoRAs trained or uploaded before they were saved to your drive: send the ones still on this rental now"""
    await asyncio.sleep(90)
    try:
        reg = load_reg(); changed = False
        for rel, info in reg.items():
            if not info.get("uploaded") or info.get("on_drive"): continue
            path = os.path.join(LORAS, rel)
            if os.path.isfile(path) and _proton_on() and await _backup_lora(path):
                reg = load_reg(); reg.setdefault(rel, {}).update(backed_up=True, on_drive=True); save_reg(reg); changed = True
        if changed: print("your own LoRAs are on your drive now (H3 Studio/loras)", flush=True)
    except Exception as e:  # noqa: BLE001
        print("!! LoRA backfill:", _redact(str(e))[:200], flush=True)


async def upload_lora(req):
    """your own LoRA file (not on CivitAI): kept in models/loras/uploaded and in your cloud backup, so it comes back on every rental"""
    reader = await req.multipart()
    field = await reader.next()
    if field is None or field.name != "file": raise web.HTTPBadRequest(text="no file")
    fn = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(field.filename or "lora.safetensors"))
    if not fn.lower().endswith(".safetensors"): raise web.HTTPBadRequest(text="LoRAs must be .safetensors files")
    dest_dir = os.path.join(LORAS, "uploaded"); os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, fn)
    size = 0
    with open(dest + ".part", "wb") as f:
        while chunk := await field.read_chunk(1 << 20):
            size += len(chunk)
            if size > 4 * 1024 ** 3: f.close(); os.remove(dest + ".part"); raise web.HTTPRequestEntityTooLarge(max_size=4 * 1024 ** 3, actual_size=size)
            f.write(chunk)
    os.replace(dest + ".part", dest)
    m = safetensors_meta(dest)
    base = meta_base(m)
    trigger = (m.get("modelspec.trigger_phrase") or "").strip()
    title = (m.get("modelspec.title") or m.get("ss_output_name") or os.path.splitext(fn)[0]).strip()
    rel = f"uploaded/{fn}"
    reg = load_reg(); reg[rel] = {"uploaded": True, "title": title, "base": base, "trigger": trigger}; save_reg(reg)
    backed = await _backup_lora(dest)
    if backed:
        reg = load_reg(); reg.setdefault(rel, {}).update(backed_up=True, on_drive=_proton_on()); save_reg(reg)
    return web.json_response({"name": rel, "title": title, "base": base, "family": family(base) if base else "unknown",
                              "trigger": trigger, "backed_up": backed, "size_mb": round(size / 1e6)})


def _forgotten(kind: str) -> set:
    """LoRAs / checkpoints you removed: an import of an older export doesn't bring them back (or download them again)"""
    d = _state_json("forgotten", {}) or {}
    return set((d.get(kind) or []) if isinstance(d, dict) else [])


def _forget(kind: str, name: str, add: bool = True):
    d = _state_json("forgotten", {}) or {}
    d = d if isinstance(d, dict) else {}
    cur = set(d.get(kind) or [])
    (cur.add if add else cur.discard)(name)
    d[kind] = sorted(cur)[-2000:]
    _state_write("forgotten", d)


async def forget_failed(req):
    """POST: take the library entries that won't download (CivitAI refuses them, the version is gone) off your library —
    an older export can bring back LoRAs you'd dropped long ago. GET: just list them."""
    try: files = json.load(open(os.path.join(H3_RUN, "downloads.json"))).get("files") or []
    except (OSError, ValueError): files = []
    bad = {os.path.basename(str(f.get("n") or "")): str(f.get("err") or "") for f in files if f.get("group") == "library" and f.get("st") == "failed"}
    reg, mreg = load_reg(), load_models()
    hit = [("loras", k, reg[k].get("title") or k) for k in reg if os.path.basename(k) in bad and not os.path.isfile(os.path.join(LORAS, k))]
    hit += [("models", k, mreg[k].get("title") or k) for k in mreg if os.path.basename(k) in bad and not os.path.isfile(os.path.join(MODELS, mreg[k].get("folder", "diffusion_models"), k))]
    if req.method == "POST":
        for kind, k, _ in hit:
            (reg if kind == "loras" else mreg).pop(k, None); _forget(kind, k)
        save_reg(reg); save_models(mreg)
    return web.json_response({"items": [{"kind": kind, "name": k, "title": t, "why": bad.get(os.path.basename(k), "")} for kind, k, t in hit], "removed": req.method == "POST"})


async def forget_lora(req):
    d = await req.json()
    reg = load_reg(); reg.pop(d.get("name", ""), None); save_reg(reg)
    if d.get("name"): _forget("loras", str(d["name"]))
    p = safe_join(LORAS, d.get("name", ""))
    if d.get("delete") and os.path.isfile(p): os.remove(p)
    return web.json_response({"ok": True})


# ------------------------------------------------------------------ finish (ffmpeg)
async def run_ff(args: list[str], job: dict, total: float, part: tuple[float, float]):
    """run ffmpeg, mapping its progress into job['progress'] between part[0]..part[1]"""
    proc = await asyncio.create_subprocess_exec("ffmpeg", "-hide_banner", "-y", "-progress", "pipe:1", "-nostats", *args,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    async def watch():
        async for line in proc.stdout:
            m = re.match(rb"out_time_us=(\d+)", line)
            if m and total > 0:
                frac = min(1.0, int(m.group(1)) / 1e6 / total)
                job["progress"] = round(part[0] + (part[1] - part[0]) * frac, 3)
    w = asyncio.create_task(watch())
    err = await proc.stderr.read()
    await proc.wait(); await w
    if proc.returncode != 0:
        raise RuntimeError(err.decode(errors="ignore")[-1500:])


async def finish_job(job: dict, d: dict):
    work = os.path.join(WORK, "studio_finish", job["id"]); os.makedirs(work, exist_ok=True)
    try:
        clips = d["clips"]
        if not clips: raise RuntimeError("no clips")
        await _cloud_ensure_many([safe_join(folder(c.get("type", "output")), c.get("subfolder", ""), c["filename"]) for c in clips])
        W, H = d.get("width"), d.get("height")
        first = probe(safe_join(folder(clips[0].get("type", "output")), clips[0].get("subfolder", ""), clips[0]["filename"]))
        W = int(W or first.get("width") or 1344) // 2 * 2
        H = int(H or first.get("height") or 768) // 2 * 2
        fps = 24
        norm = []
        n = len(clips)
        # 1) trim + normalise every clip (same size, fps, always an audio track)
        for i, c in enumerate(clips):
            src = safe_join(folder(c.get("type", "output")), c.get("subfolder", ""), c["filename"])
            info = probe(src)
            start = max(0.0, float(c.get("start", 0)))
            end = float(c.get("end") or info.get("duration") or 0)
            dur = max(0.1, end - start)
            out = os.path.join(work, f"c{i}.mp4")
            vf = f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p"
            args = ["-ss", f"{start}", "-t", f"{dur}", "-i", src]
            if info.get("has_audio"):
                amap = ["-map", "0:v:0", "-map", "0:a:0"]
            else:
                args += ["-f", "lavfi", "-t", f"{dur}", "-i", "anullsrc=r=48000:cl=stereo"]
                amap = ["-map", "0:v:0", "-map", "1:a:0"]
            await run_ff(args + amap + ["-vf", vf, "-ar", "48000", "-ac", "2", "-c:v", "libx264", "-crf", "16", "-preset", "veryfast",
                                        "-c:a", "aac", "-b:a", "192k", "-shortest", out], job, dur, (0.4 * i / n, 0.4 * (i + 1) / n))
            norm.append((out, probe(out).get("duration") or dur))
        # 2) join with transitions
        tr = d.get("transition", {}) or {}
        tdur = float(tr.get("duration", 0.5)) if tr.get("type", "cut") != "cut" else 0
        joined = os.path.join(work, "joined.mp4")
        if len(norm) == 1:
            shutil.copy(norm[0][0], joined); total = norm[0][1]
        else:
            ins = sum((["-i", p] for p, _ in norm), [])
            if tdur <= 0:
                fc = "".join(f"[{i}:v][{i}:a]" for i in range(len(norm))) + f"concat=n={len(norm)}:v=1:a=1[v][a]"
                total = sum(x for _, x in norm)
            else:
                kind = {"crossfade": "fade", "black": "fadeblack", "white": "fadewhite", "slide": "slideleft", "wipe": "wipeleft"}.get(tr.get("type"), "fade")
                fc, vprev, aprev, off = "", "[0:v]", "[0:a]", 0.0
                for i in range(1, len(norm)):
                    off += norm[i - 1][1] - tdur
                    fc += f"{vprev}[{i}:v]xfade=transition={kind}:duration={tdur}:offset={off:.3f}[v{i}];"
                    fc += f"{aprev}[{i}:a]acrossfade=d={tdur}[a{i}];"
                    vprev, aprev = f"[v{i}]", f"[a{i}]"
                fc = fc.rstrip(";").replace(f"[v{len(norm)-1}]", "[v]").replace(f"[a{len(norm)-1}]", "[a]")
                total = sum(x for _, x in norm) - tdur * (len(norm) - 1)
            await run_ff(ins + ["-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", "16", "-preset", "veryfast",
                                "-c:a", "aac", "-b:a", "192k", joined], job, total, (0.4, 0.6))
        # 3) ending + speed + sound
        ending, F = d.get("ending", "once"), max(0.1, float(d.get("fade", 0.8)))
        speed = min(2.0, max(0.5, float(d.get("speed", 1))))
        audio_mode = d.get("audio", "keep")
        fmt = d.get("format", "mp4")
        ins = ["-i", joined]
        if ending == "boomerang":
            v = "[0:v]split[f][r0];[r0]reverse[r];[f][r]concat=n=2:v=1:a=0[v0]"
            a = "[0:a]asplit[af][ar0];[ar0]areverse[ar];[af][ar]concat=n=2:v=0:a=1[a0]"
            length = total * 2
        elif ending == "fade_start":
            first_png = os.path.join(work, "first.png")
            await run_ff(["-i", joined, "-frames:v", "1", first_png], job, 0, (0.6, 0.6))
            ins += ["-loop", "1", "-framerate", str(fps), "-t", f"{F + 0.05}", "-i", first_png]
            v = (f"[0:v]fps={fps},settb=AVTB,format=yuv420p[m];[1:v]fps={fps},settb=AVTB,format=yuv420p,setsar=1[st];"
                 f"[m][st]xfade=transition=fade:duration={F}:offset={max(0.0, total - F):.3f}[v0]")
            a = f"[0:a]afade=t=out:st={max(0.0, total - F):.3f}:d={F}[a0]"
            length = total + 0.05
        elif ending == "fade_black":
            v = f"[0:v]fade=t=in:st=0:d={min(0.4, F)},fade=t=out:st={max(0.0, total - F):.3f}:d={F}[v0]"
            a = f"[0:a]afade=t=in:st=0:d={min(0.4, F)},afade=t=out:st={max(0.0, total - F):.3f}:d={F}[a0]"
            length = total
        else:
            v, a, length = "[0:v]null[v0]", "[0:a]anull[a0]", total
        if audio_mode == "fade" and ending not in ("fade_start", "fade_black"):
            a = a.replace("[a0]", f"[a00];[a00]afade=t=out:st={max(0.0, length - F):.3f}:d={F}[a0]")
        v += f";[v0]setpts=PTS/{speed}[v1]"
        a += f";[a0]atempo={speed}[a1]"
        length /= speed
        os.makedirs(os.path.join(OUTPUT, "studio", "finish"), exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        if fmt == "gif":
            name = f"finish_{stamp}.gif"
            gw = min(W, 640) // 2 * 2
            fc = f"{v};[v1]fps=15,scale={gw}:-1:flags=lanczos,split[g1][g2];[g1]palettegen=stats_mode=diff[p];[g2][p]paletteuse=dither=sierra2_4a[vo]"
            args = ins + ["-filter_complex", fc, "-map", "[vo]", "-loop", "0"]
        else:
            name = f"finish_{stamp}.{'webm' if fmt == 'webm' else 'mp4'}"
            fc = v if audio_mode == "mute" else f"{v};{a}"
            args = ins + ["-filter_complex", fc, "-map", "[v1]"] + ([] if audio_mode == "mute" else ["-map", "[a1]"])
            if fmt == "webm":
                args += ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-deadline", "good", "-cpu-used", "4"]
                args += [] if audio_mode == "mute" else ["-c:a", "libopus", "-b:a", "160k"]
            else:
                args += ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
                args += [] if audio_mode == "mute" else ["-c:a", "aac", "-b:a", "192k"]
        final = os.path.join(OUTPUT, "studio", "finish", name)
        try:
            await run_ff(args + [final], job, length, (0.6, 1.0))
        except Exception:
            if os.path.exists(final): os.remove(final)
            raise
        job.update(status="done", progress=1.0, output={"filename": name, "subfolder": "studio/finish", "type": "output",
                                                         "duration": round(length, 2)})
    except Exception as e:  # noqa: BLE001
        job.update(status="error", error=str(e)[-1500:])
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def finish(req):
    d = await req.json()
    jid = uuid.uuid4().hex[:12]
    JOBS[jid] = job = {"id": jid, "status": "running", "progress": 0.0, "started": time.time()}
    _spawn(finish_job(job, d))
    return web.json_response({"id": jid})


async def finish_status(req):
    job = JOBS.get(req.match_info["id"])
    if not job: raise web.HTTPNotFound()
    return web.json_response(job)


# ------------------------------------------------------------------ cost
_cost = {"at": 0, "data": None}
async def cost(req):
    if time.time() - _cost["at"] > 300:
        cid, key = os.environ.get("CONTAINER_ID"), os.environ.get("CONTAINER_API_KEY")
        data = None
        if cid and key and shutil.which("vastai"):
            try:
                p = await asyncio.create_subprocess_exec("vastai", "show", "instance", cid, "--raw", "--api-key", key,
                                                         stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                out, _ = await asyncio.wait_for(p.communicate(), 30)
                i = json.loads(out)
                dph = float(i.get("dph_total") or 0)
                start = float(i.get("start_date") or 0) or float(open("/proc/1/stat").read().split()[21]) / os.sysconf("SC_CLK_TCK")
                hours = max(0.0, (time.time() - start) / 3600) if start > 1e9 else None
                data = {"dph": round(dph, 3), "hours": round(hours, 2) if hours is not None else None,
                        "total": round(dph * hours, 2) if hours is not None else None}
            except Exception:
                data = None
        _cost.update(at=time.time(), data=data)
    return web.json_response(_cost["data"])


# ------------------------------------------------------------------ phone alerts (ntfy)
COMFY = os.environ.get("STUDIO_COMFY", "http://127.0.0.1:18188")
NTFY = os.environ.get("STUDIO_NTFY_BASE", "https://ntfy.sh")
WATCHES = os.path.join(STATE, "watches.json")


def notify_cfg() -> dict:
    try:
        with open(os.path.join(STATE, "notify.json")) as f: d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


async def push(title: str, body: str, topic: str | None = None) -> str | None:
    """send a phone notification through ntfy; returns an error message or None"""
    topic = topic or notify_cfg().get("topic") or os.environ.get("NTFY_TOPIC", "")
    if not topic: return "No alert name set"
    headers = {"Title": title, "Tags": "clapper"}
    try:
        with open("/opt/h3/run/https_url") as f: url = f.read().strip()
        if url: headers["Click"] = f"{url}/studio/"
    except Exception:  # noqa: BLE001
        pass
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
            async with s.post(f"{NTFY}/{quote(topic)}", data=body.encode(), headers=headers) as r:
                return None if r.status < 300 else f"ntfy said {r.status}"
    except Exception as e:  # noqa: BLE001
        return f"Couldn't reach ntfy ({type(e).__name__})"


def load_watches() -> list:
    try:
        with open(WATCHES) as f: return json.load(f)
    except Exception:  # noqa: BLE001
        return []


def save_watches(w: list):
    os.makedirs(STATE, exist_ok=True)
    with open(WATCHES + ".tmp", "w") as f: json.dump(w, f)
    os.replace(WATCHES + ".tmp", WATCHES)


async def watch_loop():
    """every 15 s: are the watched ComfyUI jobs finished? then send one alert per watch"""
    while True:
        await asyncio.sleep(15)
        ws = load_watches()
        if not ws: continue
        changed = False
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
                for w in ws:
                    for pid in [p for p in w["ids"] if p not in w["done"]]:
                        async with s.get(f"{COMFY}/history/{pid}") as r:
                            h = (await r.json()).get(pid) if r.status == 200 else None
                        st = (h or {}).get("status") or {}
                        if st.get("completed") or st.get("status_str") in ("success", "error"):
                            w["done"][pid] = "ok" if st.get("status_str") != "error" else "failed"; changed = True
                        elif time.time() - w["at"] > 6 * 3600:
                            w["done"][pid] = "lost"; changed = True
                    if len(w["done"]) == len(w["ids"]) and not w.get("sent"):
                        ok = sum(v == "ok" for v in w["done"].values()); bad = len(w["ids"]) - ok
                        await push("H3 Studio", f"{w['title']} — {ok} ready" + (f", {bad} failed" if bad else "") + ".")
                        w["sent"] = True; changed = True
        except Exception:  # noqa: BLE001
            pass
        if changed: save_watches([w for w in ws if not w.get("sent") and time.time() - w["at"] < 12 * 3600])


async def notify_watch(req):
    d = await req.json()
    ids = [str(x) for x in d.get("ids", []) if x]
    if not ids: return web.json_response({"ok": False})
    ws = load_watches(); ws.append({"ids": ids, "done": {}, "title": str(d.get("title", "Your jobs are done"))[:200], "at": time.time()})
    save_watches(ws)
    return web.json_response({"ok": True, "watching": len(ids)})


async def notify_test(req):
    d = await req.json()
    err = await push("H3 Studio", "Test alert — phone alerts are working.", d.get("topic"))
    return web.json_response({"ok": not err, "error": err})


# ------------------------------------------------------------------ live progress for every open tab
# ComfyUI only tells the browser tab that queued a job how it's going. The Studio queues its jobs under one id that this
# server listens to, and passes every message (steps, previews, done) on to every open Studio tab — the plain link, the
# secure link, a phone — so a video queued anywhere shows its live progress everywhere.
RELAY_ID = "h3studiorelay"
RELAY_CLIENTS: set = set()
RELAY_NOW: dict = {}  # the job being made now: its last start / executing / progress messages, for tabs that open mid-way


def _relay_track(raw: str):
    try: m = json.loads(raw)
    except ValueError: return
    t, d = m.get("type"), m.get("data") or {}
    if t == "execution_start": RELAY_NOW.clear(); RELAY_NOW["start"] = raw
    elif t == "executing":
        if d.get("node") is None: RELAY_NOW.clear()
        else: RELAY_NOW["executing"] = raw; RELAY_NOW.pop("progress", None)
    elif t == "progress": RELAY_NOW["progress"] = raw
    elif t in ("execution_success", "execution_error", "execution_interrupted"): RELAY_NOW.clear()


async def _relay_send(data):
    dead = []
    for ws in list(RELAY_CLIENTS):
        try:
            if isinstance(data, str): await ws.send_str(data)
            else: await ws.send_bytes(data)
        except Exception:  # noqa: BLE001
            dead.append(ws)
    for ws in dead: RELAY_CLIENTS.discard(ws)


async def relay_loop():
    url = re.sub(r"^http", "ws", COMFY) + f"/ws?clientId={RELAY_ID}"
    while True:
        try:
            async with aiohttp.ClientSession() as s:
                async with s.ws_connect(url, heartbeat=30, max_msg_size=0) as ws:
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            _relay_track(msg.data); await _relay_send(msg.data)
                        elif msg.type == aiohttp.WSMsgType.BINARY:
                            await _relay_send(msg.data)
                        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
        except Exception:  # noqa: BLE001  (ComfyUI still starting / restarting)
            pass
        RELAY_NOW.clear()
        await asyncio.sleep(2)


async def relay_ws(req):
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=0)
    await ws.prepare(req)
    await ws.send_str(json.dumps({"type": "h3relay", "data": {"client_id": RELAY_ID}}))
    for k in ("start", "executing", "progress"):
        if k in RELAY_NOW: await ws.send_str(RELAY_NOW[k])
    RELAY_CLIENTS.add(ws)
    try:
        async for _ in ws: pass
    finally:
        RELAY_CLIENTS.discard(ws)
    return ws


# ------------------------------------------------------------------ Proton Drive: results + exports copied there automatically
# Set in the Vast template: PROTON_USER, PROTON_PASSWORD, PROTON_2FA_SECRET (the 2FA setup key, so each new rental logs in by
# itself), optional PROTON_MAILBOX_PASSWORD, PROTON_FOLDER (default "H3 Studio"). Uses rclone's Proton Drive backend, which is
# unofficial and in beta: when Proton changes something it can stop working — the status says so, nothing else is affected.
PROTON = {"state": "off", "last_ok": None, "last_try": None, "error": "", "sent": 0, "running": False, "phase": "", "phase_at": 0.0, "kept_synced": False}
PROTON_TASK: list[asyncio.Task] = []
PROTON_CONF = os.path.join(WORK, "h3-proton.conf")
# rebuilt from the template's (or pasted) keys each time the Studio starts: a remote saved with a sign-in/client pair that
# no longer works would otherwise stick for the rental's whole life
try: os.remove(PROTON_CONF)
except OSError: pass


def _drive_signin_bad(out: str) -> bool:
    """a sign-in error: the saved remote is dropped so the next try sets it up again (trying every sign-in/client pair)"""
    if re.search(r"unauthorized_client|invalid_client|invalid_grant|couldn't fetch token", out or "", re.I):
        try: os.remove(PROTON_CONF)
        except OSError: pass
        return True
    return False
PROTON_EVERY = int(os.environ.get("PROTON_EVERY_MIN", "15")) * 60


DRIVE_KEYS = os.path.join(WORK, ".h3-drive-keys.json")  # keys pasted in Storage on a running rental (beat the template's)


def _drive_key(name: str) -> str:
    """GDRIVE_TOKEN / GDRIVE_CLIENT_ID / GDRIVE_CLIENT_SECRET: the ones pasted in Storage on this rental, else the template's"""
    try:
        with open(DRIVE_KEYS) as f: v = (json.load(f) or {}).get(name)
        if v: return str(v)
    except (OSError, ValueError): pass
    return os.environ.get(name) or ""


def _gdrive_token() -> str:
    """the Google sign-in (JSON). Copes with what a pasted value often is: base64, raw JSON, or several base64 pieces glued
    together with PowerShell's error text (an earlier connector's output) — then the newest sign-in in it is used."""
    t = (_drive_key("GDRIVE_TOKEN") or "").strip()
    texts = [t]
    if t and not t.startswith("{"):
        import base64
        texts = []
        # also cut at each start of a base64 sign-in ('{"access_token"' encodes to eyJhY2Nlc3NfdG9rZW4i), so glued pieces separate
        starts = [m.start() for m in re.finditer("eyJhY2Nlc3NfdG9rZW4i", t)]
        cuts = [t[a:b] for a, b in zip(starts, starts[1:] + [len(t)])]
        cuts = [c[:n] for c in cuts for n in range(len(c), max(len(c) - 400, 40), -1) if n % 4 == 0][:4000]
        for piece in [t] + [x for x in re.split(r"=+|[^A-Za-z0-9+/_-]+", t) if len(x) > 40] + cuts:
            piece = piece.lstrip("+")
            for alt in (piece, piece.replace("-", "+").replace("_", "/")):
                try: texts.append(base64.b64decode(alt + "=" * (-len(alt) % 4)).decode("utf-8", "replace")); break
                except Exception: pass  # noqa: BLE001
    found = []
    for x in texts:
        for m in re.finditer(r'\{\s*"access_token".*?\}', x, re.S):
            try: found.append((json.loads(m.group(0)).get("expiry") or "", m.group(0)))
            except ValueError: pass
    if found: return max(found)[1]  # newest sign-in
    return t if t.startswith('{"') else ""


def _gdrive_tokens() -> list[str]:
    """every sign-in found in GDRIVE_TOKEN, newest first (a pasted value can hold several)"""
    first = _gdrive_token()
    t = (_drive_key("GDRIVE_TOKEN") or "").strip()
    texts = [t]
    if t and not t.startswith("{"):
        import base64
        texts = []
        # also cut at each start of a base64 sign-in ('{"access_token"' encodes to eyJhY2Nlc3NfdG9rZW4i), so glued pieces separate
        starts = [m.start() for m in re.finditer("eyJhY2Nlc3NfdG9rZW4i", t)]
        cuts = [t[a:b] for a, b in zip(starts, starts[1:] + [len(t)])]
        cuts = [c[:n] for c in cuts for n in range(len(c), max(len(c) - 400, 40), -1) if n % 4 == 0][:4000]
        for piece in [t] + [x for x in re.split(r"=+|[^A-Za-z0-9+/_-]+", t) if len(x) > 40] + cuts:
            piece = piece.lstrip("+")
            try: texts.append(base64.b64decode(piece + "=" * (-len(piece) % 4)).decode("utf-8", "replace"))
            except Exception: pass  # noqa: BLE001
    found = []
    for x in texts:
        for m in re.finditer(r'\{\s*"access_token".*?\}', x, re.S):
            try: found.append((json.loads(m.group(0)).get("expiry") or "", m.group(0)))
            except ValueError: pass
    out = [first] if first else []
    for _, tok in sorted(found, reverse=True):
        if tok not in out: out.append(tok)
    return out


DRIVE_HOW = {"how": "", "own": False}  # which sign-in + client worked (for the debug report)


def _cloud() -> str:
    """the name shown to you: which drive the backups go to"""
    return "Google Drive" if _gdrive_token() else "Proton Drive"


def _proton_on() -> bool:
    """backups on: Google Drive (GDRIVE_TOKEN) or Proton Drive (PROTON_USER + PROTON_PASSWORD) — same folders either way"""
    return bool(_gdrive_token() or (os.environ.get("PROTON_USER") and os.environ.get("PROTON_PASSWORD")))


def _set_proton_phase(phase: str) -> None:
    PROTON["phase"] = phase
    PROTON["phase_at"] = time.time() if phase else 0.0


def _drive_chunk_args() -> list[str]:
    # 32M chunks balance throughput and fast retry recovery (a single stalled chunk fails in <=90s instead of hanging 30m)
    return ["--drive-chunk-size", "32M", "--drive-upload-cutoff", "32M"] if _gdrive_token() else []


def _drive_copy_flags() -> list[str]:
    # --fast-list cuts Drive API listing calls ~20x; --tpslimit avoids Google 403 userRateLimitExceeded stalls
    if _gdrive_token():
        if DRIVE_HOW.get("own"):
            return ["--fast-list", "--tpslimit", "12", "--tpslimit-burst", "24"]
        return ["--fast-list", "--tpslimit", "8", "--tpslimit-burst", "16"]
    return ["--fast-list"]


async def _cancel_proton_sync(wait_s: float = 10.0) -> bool:
    """Cancel an in-flight background proton_sync (killing its active rclone subprocess) so Save & End never blocks behind a wedged sync."""
    task = PROTON_TASK[0] if PROTON_TASK else None
    if not task or task.done():
        return False
    print(f"drive backup: cancelling in-flight sync (phase={PROTON.get('phase') or 'unknown'}) for fresh sync", flush=True)
    task.cancel()
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=wait_s)
    except (asyncio.CancelledError, asyncio.TimeoutError, Exception):  # noqa: BLE001
        pass
    return True


async def _rclone(*args: str, timeout: int = 1800) -> tuple[int, str]:
    cmd = ["rclone", "--config", PROTON_CONF, *args]
    # Add per-socket stall detection on all non-config commands so dead TCP streams fail in <=90s instead of hanging until timeout
    if args and args[0] != "config":
        arg_set = set(args)
        if "--contimeout" not in arg_set:
            cmd += ["--contimeout", "20s"]
        if "--timeout" not in arg_set:
            cmd += ["--timeout", "90s"]
        if "--expect-continue-timeout" not in arg_set:
            cmd += ["--expect-continue-timeout", "5s"]
    p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        try:
            p.kill()
            await p.wait()
        except ProcessLookupError:
            pass
        if isinstance(exc, asyncio.CancelledError):
            raise
        return 124, "timed out"
    return p.returncode or 0, out.decode(errors="ignore")


async def _proton_setup() -> None:
    """write the rclone remote once per rental (passwords obscured); rclone keeps the login it gets in this file, so later
    copies don't log in again"""
    if os.path.isfile(PROTON_CONF):
        if _gdrive_token():
            try:
                txt = open(PROTON_CONF).read()
                if "chunk_size" not in txt:
                    with open(PROTON_CONF, "a") as fh:
                        fh.write("\nchunk_size = 32M\nupload_cutoff = 32M\n")
            except OSError:
                pass
        return
    os.makedirs(os.path.dirname(PROTON_CONF), exist_ok=True)
    if _gdrive_token():  # Google Drive (the remote keeps the name "proton" so every path stays the same)
        # your own Google client (GDRIVE_CLIENT_ID / GDRIVE_CLIENT_SECRET): rclone's shared one is being retired by Google.
        # The token must have been made with the same client (Connect Google Drive.bat passes them to rclone authorize).
        own = [x for kv in (("client_id", _drive_key("GDRIVE_CLIENT_ID")), ("client_secret", _drive_key("GDRIVE_CLIENT_SECRET"))) if kv[1] for x in kv]
        # 32M upload chunks keep API calls low while retrying fast on any dropped TCP socket
        chunk_opts = ["chunk_size", "32M", "upload_cutoff", "32M"]
        # A token only refreshes with the client it was made with. Which one that was is easy to get wrong (Connect Google
        # Drive.bat run once without the client, once with it; an old token pasted along with the new one), so every sign-in
        # in GDRIVE_TOKEN is tried with your client and then with rclone's own, and the first pair Google accepts is kept.
        tries = [(i, tok, cl) for i, tok in enumerate(_gdrive_tokens()) for cl in ([own, []] if own else [[]])]
        last = ""
        for i, tok, cl in tries:
            try: os.remove(PROTON_CONF)
            except OSError: pass
            rc, out = await _rclone("config", "create", "proton", "drive", "scope", "drive", *chunk_opts, *cl, "token", tok, "--non-interactive", timeout=120)
            if rc != 0: last = out.replace(tok, "•••"); continue
            DRIVE_HOW["own"] = bool(cl)
            if len(tries) == 1: DRIVE_HOW["how"] = "sign-in 1, " + ("your client" if cl else "rclone's client"); return
            rc, out = await _rclone("lsd", "proton:", "--max-depth", "1", timeout=60)
            if rc == 0:
                DRIVE_HOW["how"] = f"sign-in {i + 1} of {len(_gdrive_tokens())} in GDRIVE_TOKEN, " + ("your GDRIVE_CLIENT_ID" if cl else "rclone's built-in client (yours didn't match it)")
                print(f"google drive: connected with {DRIVE_HOW['how']}", flush=True)
                return
            last = out
            if not re.search(r"unauthorized_client|invalid_client|invalid_grant|couldn't fetch token", out, re.I): return  # a different problem: keep this one and let the caller report it
        try: os.remove(PROTON_CONF)
        except OSError: pass
        raise RuntimeError(f"couldn't connect Google Drive (tried {len(tries)} sign-in/client pairs): " + (_why_drive(last) or "") + _redact(last)[-300:])
    args = ["config", "create", "proton", "protondrive", "username", os.environ["PROTON_USER"], "password", os.environ["PROTON_PASSWORD"],
            "replace_existing_draft", "true", "--obscure", "--non-interactive"]
    if os.environ.get("PROTON_2FA_SECRET"): args[6:6] = ["otp_secret_key", re.sub(r"\s+", "", os.environ["PROTON_2FA_SECRET"]).upper()]
    if os.environ.get("PROTON_MAILBOX_PASSWORD"): args[6:6] = ["mailbox_password", os.environ["PROTON_MAILBOX_PASSWORD"]]
    rc, out = await _rclone(*args, timeout=120)
    if rc != 0:
        try: os.remove(PROTON_CONF)
        except OSError: pass
        raise RuntimeError("couldn't log in to Proton: " + _redact(out)[-400:])


def _redact(t: str) -> str:
    for k in ("PROTON_PASSWORD", "PROTON_2FA_SECRET", "PROTON_MAILBOX_PASSWORD"):
        v = os.environ.get(k)
        if v: t = t.replace(v, "•••")
    return t


def _rate_limited(out: str) -> bool:
    """transient per-minute Google Drive API rate-limit (NOT a full drive — Google includes 'quota_unit' in 403 rateLimitExceeded)"""
    return bool(re.search(r"RATE_LIMIT_EXCEEDED|rateLimitExceeded|userRateLimitExceeded|quota_unit|1/min/", out or "", re.I))


def _full(out: str) -> bool:
    """rclone's words for a drive with no space left (Google: storageQuotaExceeded; Proton: insufficient storage).
    Explicitly excludes transient per-minute API rate limits whose JSON body mentions 'quota_unit'."""
    if _rate_limited(out): return False
    return bool(re.search(r"storageQuotaExceeded|insufficient storage|no space left|storage (is )?full|exceeded.*storage|quota.*exceeded", out or "", re.I))


def _why_drive(out: str) -> str:
    """rclone's sign-in errors in plain words, put in front of the raw message (which gets cut off)"""
    o = out or ""
    if _rate_limited(o):
        return "GOOGLE DRIVE RATE-LIMITED briefly (your drive is NOT full) — automatically retrying on the next backup. "
    if re.search(r"invalid_grant|token has been expired or revoked|Token has been revoked", o, re.I):
        return ("DRIVE SIGN-IN EXPIRED OR REVOKED — run \"Connect Google Drive.bat\" again on your PC and put the new token in "
                "GDRIVE_TOKEN (if your Google Cloud app is still in Testing, tokens die after 7 days: set it to In production). ")
    if re.search(r"unauthorized_client|invalid_client", o, re.I):
        return ("DRIVE TOKEN AND CLIENT DON'T MATCH — GDRIVE_CLIENT_ID / GDRIVE_CLIENT_SECRET must be the same ones the token was made with "
                "(a reset secret needs the new value; a rental keeps the values it was started with — make a new one after changing them). ")
    if re.search(r"accessNotConfigured|Drive API has not been used|SERVICE_DISABLED", o, re.I):
        return "THE DRIVE API IS OFF in your Google Cloud project — turn on \"Google Drive API\" there, wait a minute. "
    if re.search(r"no such host|i/o timeout|connection refused|TLS handshake|context deadline", o, re.I):
        return "COULDN'T REACH GOOGLE from the rental (network) — it tries again on the next save. "
    return ""


# ------------------------------------------------------------------ DeepSeek: the writer, through DeepSeek's API instead of a local model
# DEEPSEEK_API_KEY in the Vast template (or pasted in the Studio: kept in WORK/.h3-api-keys.json on this rental). Every writer
# job the Studio makes (an LLMTextProcessor graph) is read here and sent to DeepSeek: the system prompt file, the words, the
# pictures (and frames of a clip), the settings — the answer comes back under the same titles the ComfyUI job would have.
API_KEYS = os.path.join(WORK, ".h3-api-keys.json")
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
DEEPSEEK_URL = os.environ.get("DEEPSEEK_URL", "https://api.deepseek.com").rstrip("/")


def _api_key(name: str) -> str:
    try:
        with open(API_KEYS) as f: v = (json.load(f) or {}).get(name)
        if v: return str(v)
    except (OSError, ValueError): pass
    return (os.environ.get(name) or "").strip()


DS_LOG = None  # the last 300 DeepSeek calls (for the debug report)
DS_NOW: dict = {}  # calls in flight: id -> {tag, started, attempt}
DS_TIMEOUT = int(os.environ.get("DEEPSEEK_TIMEOUT") or 240)  # one attempt; it was 600 s × 3 tries = up to 30 min on one stuck call
_HTTP: list[aiohttp.ClientSession] = []


def _http() -> aiohttp.ClientSession:
    """one shared connection pool for DeepSeek / OpenRouter so 100+ concurrent calls reuse TLS sockets"""
    if not _HTTP or _HTTP[0].closed:
        _HTTP[:] = [aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=128))]
    return _HTTP[0]


def _ds_log(entry: dict) -> None:
    global DS_LOG
    import collections
    if DS_LOG is None: DS_LOG = collections.deque(maxlen=300)
    DS_LOG.append(entry)


async def _deepseek(messages: list, max_tokens: int = 4000, temperature: float = 0.7, top_p: float = 0.9, thinking: bool = False, key: str = "", extra: dict | None = None, model: str = "", tag: str = "") -> tuple[str, str]:
    body = {"model": model or DEEPSEEK_MODEL, "messages": messages, "max_tokens": max(64, min(32000, int(max_tokens))), "temperature": temperature, "top_p": top_p,
            "thinking": {"type": "enabled" if thinking else "disabled"}, "stream": False, **(extra or {})}
    if thinking: body["reasoning_effort"] = "low"  # a lot of thinking makes the writing worse, not better
    last = ""
    cid = f"{time.time():.3f}-{id(body)}"
    t0 = time.time()
    chars_in = sum(len(m["content"]) if isinstance(m.get("content"), str) else sum(len(x.get("text", "")) for x in m.get("content") or []) for m in messages)
    DS_NOW[cid] = {"tag": tag or "?", "started": t0, "attempt": 1, "max_tokens": body["max_tokens"], "thinking": thinking}
    try:
        s = _http()
        for attempt in range(3):
            DS_NOW[cid]["attempt"] = attempt + 1
            ta = time.time()
            try:
                async with s.post(f"{DEEPSEEK_URL}/chat/completions", json=body, headers={"Authorization": f"Bearer {key or _api_key('DEEPSEEK_API_KEY')}"},
                                  timeout=aiohttp.ClientTimeout(total=DS_TIMEOUT, sock_connect=20)) as r:
                    txt = await r.text()
                    if r.status == 200:
                        js = json.loads(txt)
                        m = (js.get("choices") or [{}])[0].get("message") or {}
                        u = js.get("usage") or {}
                        _ds_log({"tag": tag or "?", "ok": True, "secs": round(time.time() - t0, 1), "try_secs": round(time.time() - ta, 1), "attempts": attempt + 1,
                                 "chars_in": chars_in, "tok_in": u.get("prompt_tokens"), "tok_out": u.get("completion_tokens"), "max_tokens": body["max_tokens"],
                                 "thinking": thinking, "finish": (js.get("choices") or [{}])[0].get("finish_reason"), "at": round(t0)})
                        return str(m.get("content") or ""), str(m.get("reasoning_content") or "")
                    last = f"DeepSeek answered {r.status}: " + _redact(txt)[:300]
                    if r.status in (400, 401, 402, 403, 422): break  # bad key, no balance, a request it won't take: no point retrying
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last = f"Couldn't reach DeepSeek: {type(e).__name__}" + (f" (no answer in {DS_TIMEOUT} s)" if isinstance(e, asyncio.TimeoutError) else "")
            _ds_log({"tag": tag or "?", "ok": False, "try_secs": round(time.time() - ta, 1), "attempt": attempt + 1, "error": last[:200], "at": round(ta)})
            if attempt < 2: await asyncio.sleep(2 + attempt * 3)
    finally:
        DS_NOW.pop(cid, None)
    if " 401" in last: last = "DeepSeek refused the key (401) — check DEEPSEEK_API_KEY. " + last
    if " 402" in last: last = "DeepSeek: no balance left on the account (402) — top up at platform.deepseek.com. " + last
    raise RuntimeError(last)


async def _chatsim_run(b: dict) -> dict:
    msgs = [{"role": m.get("role"), "content": str(m.get("content") or "")} for m in (b.get("messages") or [])
            if isinstance(m, dict) and m.get("role") in ("system", "user", "assistant")]
    if not msgs: raise ValueError("no messages")
    text, _ = await _deepseek(msgs, max_tokens=int(b.get("max_tokens") or 400), temperature=float(b.get("temperature", 1.0)),
                              top_p=float(b.get("top_p", 0.95)), extra={"frequency_penalty": float(b.get("frequency_penalty", 0.3)), "presence_penalty": float(b.get("presence_penalty", 0.2))})
    return {"text": text}


async def chatsim(req):
    """/studio-api/chatsim — one reply in a test chat, the way the site makes it (DEV-PROMPT §1: deepseek-flash, temperature 1.0,
    top_p 0.95, frequency 0.3, presence 0.2, 400 tokens, no thinking). Body: {messages: [{role, content}…]}."""
    b = await req.json()
    try:
        return web.json_response(await _chatsim_run(b))
    except ValueError as e:
        raise web.HTTPBadRequest(text=str(e))
    except RuntimeError as e:
        return web.json_response({"error": str(e)}, status=502)


async def _openrouter(messages: list, model: str, max_tokens: int = 3000, temperature: float = 0.3, key: str = "") -> str:
    """one answer from any model on OpenRouter (OPENROUTER_API_KEY in the template, or pasted in the Studio)"""
    k = key or _api_key("OPENROUTER_API_KEY")
    if not k: raise RuntimeError("No OpenRouter key — paste one in Chat test → Test setup")
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    last = ""
    s = _http()
    for attempt in range(3):
        try:
            async with s.post("https://openrouter.ai/api/v1/chat/completions", json=body, headers={"Authorization": f"Bearer {k}", "X-Title": "H3 Studio chat test"},
                              timeout=aiohttp.ClientTimeout(total=300)) as r:
                txt = await r.text()
                if r.status == 200:
                    d = json.loads(txt)
                    if d.get("error"): last = f"OpenRouter: {str(d['error'])[:300]}"
                    else: return str(((d.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                else: last = f"OpenRouter answered {r.status}: " + _redact(txt)[:300]
                if r.status in (400, 401, 402, 403, 404): break
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            last = f"Couldn't reach OpenRouter: {type(e).__name__}"
        await asyncio.sleep(2 + attempt * 3)
    raise RuntimeError(last.replace(k, "‹hidden›"))


async def _judge_run(b: dict) -> dict:
    msgs = [{"role": m.get("role"), "content": str(m.get("content") or "")} for m in (b.get("messages") or []) if isinstance(m, dict) and m.get("role") in ("system", "user", "assistant")]
    if not msgs: raise ValueError("no messages")
    prov = str(b.get("provider") or "deepseek")
    if prov == "openrouter": text = await _openrouter(msgs, str(b.get("model") or "").strip() or "deepseek/deepseek-chat", max_tokens=int(b.get("max_tokens") or 3000))
    else: text, _ = await _deepseek(msgs, max_tokens=int(b.get("max_tokens") or 3000), temperature=0.3, top_p=0.9, model="deepseek-v4-pro" if prov == "deepseek-pro" else "")
    return {"text": text}


async def judge_ai(req):
    """/studio-api/judge — the chat test's reviewer on a stronger cloud model. POST {messages, provider: "deepseek-pro" |
    "deepseek" | "openrouter", model}. GET: what's set up. POST {key} to /studio-api/judge/key keeps an OpenRouter key."""
    if req.method == "GET":
        return web.json_response({"deepseek": bool(_api_key("DEEPSEEK_API_KEY")), "openrouter": bool(_api_key("OPENROUTER_API_KEY"))})
    b = await req.json()
    try:
        return web.json_response(await _judge_run(b))
    except ValueError as e:
        raise web.HTTPBadRequest(text=str(e))
    except RuntimeError as e:
        return web.json_response({"error": str(e)}, status=502)


async def judge_key(req):
    key = str((await req.json()).get("key") or "").strip()
    data = {}
    try:
        with open(API_KEYS) as f: data = json.load(f) or {}
    except (OSError, ValueError): pass
    if key:
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {key}"}, timeout=aiohttp.ClientTimeout(total=30)) as r:
                    if r.status != 200: return web.json_response({"error": f"OpenRouter didn't take that key ({r.status})"}, status=400)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            return web.json_response({"error": f"Couldn't reach OpenRouter: {type(e).__name__}"}, status=400)
        data["OPENROUTER_API_KEY"] = key
    else: data.pop("OPENROUTER_API_KEY", None)
    os.makedirs(WORK, exist_ok=True)
    with open(API_KEYS, "w") as f: json.dump(data, f)
    os.chmod(API_KEYS, 0o600)
    return web.json_response({"openrouter": bool(_api_key("OPENROUTER_API_KEY"))})


def _img_url(path: str, max_side: int = 1536) -> str:
    """a picture as a data: URL, shrunk so the longest side is at most max_side (smaller requests, same reading)"""
    import base64, io
    try:
        from PIL import Image
        im = Image.open(path); im.load(); im = im.convert("RGB"); im.thumbnail((max_side, max_side))
        b = io.BytesIO(); im.save(b, "JPEG", quality=88); data = b.getvalue()
    except Exception as e:  # noqa: BLE001 — a broken file would only get the whole request refused ("invalid image")
        raise _BadPicture(os.path.basename(path)) from e
    return "data:image/jpeg;base64," + base64.b64encode(data).decode()


class _BadPicture(Exception):
    pass


def _input_path(name: str) -> str:
    name = str(name or "")
    kind = "input"
    m = re.match(r"^(.*) \[(input|output|temp)\]$", name)
    if m: name, kind = m.group(1), m.group(2)
    base = {"input": INPUT, "output": OUTPUT}.get(kind, INPUT)
    p = os.path.normpath(os.path.join(base, name))
    if not p.startswith(os.path.normpath(base)): raise ValueError("bad file")
    return p


async def _clip_frames(n: dict) -> list[str]:
    """VHS_LoadVideo's frames (24 fps, every nth, a cap) as pictures, via ffmpeg"""
    i = n.get("inputs") or {}
    src = _input_path(i.get("video"))
    rate, skip, nth, cap = 24, int(i.get("skip_first_frames") or 0), max(1, int(i.get("select_every_nth") or 1)), max(1, min(16, int(i.get("frame_load_cap") or 8)))
    tmp = os.path.join(WORK, "ds-frames", uuid.uuid4().hex[:8]); os.makedirs(tmp, exist_ok=True)
    try:
        vf = f"fps={rate},select='gte(n\\,{skip})*not(mod(n-{skip}\\,{nth}))',scale=-2:{int(i.get('custom_height') or 384) or 384}"
        p = await asyncio.create_subprocess_exec("ffmpeg", "-v", "error", "-i", src, "-vf", vf, "-vsync", "vfr", "-frames:v", str(cap), os.path.join(tmp, "f%03d.jpg"),
                                                 stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await asyncio.wait_for(p.communicate(), 120)
        files = sorted(os.listdir(tmp))
        if not files: raise RuntimeError("couldn't read frames from the clip: " + err.decode(errors="ignore")[-200:])
        return [_img_url(os.path.join(tmp, f), 768) for f in files]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class _Unsupported(Exception):
    pass


DS_JOBS: dict = {}  # async writer jobs: id -> {state, status, answer, at}
_DS_OK = {"StringConcatenate", "PrimitiveString", "PrimitiveStringMultiline", "String", "StringMultiline", "LLMTextProcessor", "LoadImage",
          "BatchImagesNode", "VHS_LoadVideo", "PreviewAny", "ShowText|pysssss"}


def _ds_unsupported(g: dict) -> str:
    """the first node a DeepSeek run would need that it can't do ("" = all fine), walking back from the text outputs"""
    seen, todo = set(), [n["inputs"]["source"][0] for n in g.values() if n.get("class_type") in ("PreviewAny", "ShowText|pysssss")
                          and isinstance((n.get("inputs") or {}).get("source"), list)]
    while todo:
        nid = str(todo.pop())
        if nid in seen: continue
        seen.add(nid)
        n = g.get(nid) or {}
        if n.get("class_type") not in _DS_OK: return str(n.get("class_type"))
        todo += [v[0] for v in (n.get("inputs") or {}).values() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)]
    return ""


async def deepseek_graph(request: web.Request) -> web.Response:
    """run a writer graph (LLMTextProcessor + its pictures/words) on DeepSeek: {graph} → {texts: {title: text}}.
    With {async: true} it answers at once with {job} and the result is fetched with GET ?job=… — a browser only keeps
    6 connections open to one site, so 8+ characters at once each holding a request open for a minute queued every
    other call (and the thumbnails) behind them in the browser."""
    if request.method == "GET":
        jid = request.query.get("job", "")
        j = DS_JOBS.get(jid)
        if not j: return web.json_response({"state": "gone"}, status=404)
        if j["state"] != "done": return web.json_response({"state": j["state"], "secs": round(time.time() - j["at"])})
        DS_JOBS.pop(jid, None)
        return web.json_response({"state": "done", **j["answer"]}, status=j["status"])
    if not _api_key("DEEPSEEK_API_KEY"): return web.json_response({"error": "no DeepSeek key"}, status=400)
    b = await request.json()
    g = b.get("graph") or {}
    if b.get("async"):
        bad = _ds_unsupported(g)
        if bad: return web.json_response({"error": "unsupported", "node": bad}, status=422)
        jid = f"dsj-{int(time.time() * 1000)}-{len(DS_JOBS)}-{os.urandom(3).hex()}"
        DS_JOBS[jid] = {"state": "running", "at": time.time()}
        for k in [k for k, v in DS_JOBS.items() if time.time() - v["at"] > 3600]: DS_JOBS.pop(k, None)  # never collected

        async def go():
            r = await _deepseek_graph_run(g, str(b.get("label") or ""))
            DS_JOBS[jid].update(state="done", status=r.status, answer=json.loads(r.text))
        asyncio.get_running_loop().create_task(go())
        return web.json_response({"job": jid})
    return await _deepseek_graph_run(g, str(b.get("label") or ""))


async def _deepseek_graph_exec(g: dict, tag: str = "") -> tuple[int, dict]:
    cache: dict = {}

    async def val(x):
        if isinstance(x, list) and len(x) == 2 and isinstance(x[0], str):
            return await node_out(x[0], int(x[1]))
        return x

    async def images(link) -> list[str]:
        nid = link[0]; n = g.get(nid) or {}; c = n.get("class_type"); i = n.get("inputs") or {}
        if c == "LoadImage":
            try: return [_img_url(_input_path(i.get("image")))]
            except _BadPicture as e:  # write from the words alone rather than fail
                print(f"[deepseek] skipped a broken picture: {e}", flush=True); return []
        if c == "BatchImagesNode":
            out = []
            for k in sorted(i, key=lambda k: int(re.sub(r"\D", "", k) or 0)):
                if isinstance(i[k], list): out += await images(i[k])
            return out
        if c == "VHS_LoadVideo": return await _clip_frames(n)
        raise _Unsupported(c)

    async def node_out(nid: str, idx: int):
        if (nid, idx) in cache: return cache[(nid, idx)]
        n = g.get(nid) or {}; c = n.get("class_type"); i = n.get("inputs") or {}
        if c == "StringConcatenate":
            a, b = await val(i.get("string_a", "")), await val(i.get("string_b", ""))
            v = f"{a}{i.get('delimiter', '')}{b}"
        elif c in ("PrimitiveString", "PrimitiveStringMultiline", "String", "StringMultiline"):
            v = await val(i.get("value", ""))
        elif c == "LLMTextProcessor":
            sysf = str(i.get("system_prompt") or "none")
            system = ""
            if sysf != "none":
                try:
                    with open(os.path.join(LLM_PROMPTS, os.path.basename(sysf)), encoding="utf-8", errors="ignore") as f: system = f.read()
                except OSError: system = ""
            prompt = str(await val(i.get("prompt", "")))
            pics = await images(i["image"]) if isinstance(i.get("image"), list) else []
            user = [{"type": "text", "text": prompt}] + [{"type": "image_url", "image_url": {"url": u}} for u in pics] if pics else prompt
            msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
            content, reasoning = await _deepseek(msgs, max_tokens=int(i.get("max_tokens") or 4000), temperature=float(i["temperature"]) if i.get("temperature") is not None else 0.6,
                                                 top_p=float(i.get("top_p") or 0.9), thinking=str(i.get("reasoning") or "off") == "on", tag=tag or os.path.basename(sysf))
            cache[(nid, 0)], cache[(nid, 1)] = content, reasoning
            v = content if idx == 0 else reasoning
        else:
            raise _Unsupported(c)
        cache[(nid, idx)] = v
        return v

    texts: dict = {}
    try:
        for nid, n in g.items():
            if n.get("class_type") in ("PreviewAny", "ShowText|pysssss") and isinstance((n.get("inputs") or {}).get("source"), list):
                title = (n.get("_meta") or {}).get("title") or nid
                texts[title] = str(await val(n["inputs"]["source"]))
    except _Unsupported as e:
        return 422, {"error": "unsupported", "node": str(e)}
    except Exception as e:  # noqa: BLE001
        return 502, {"error": _redact(str(e))[:500]}
    return 200, {"texts": texts}


async def _deepseek_graph_run(g: dict, tag: str = "") -> web.Response:
    st, data = await _deepseek_graph_exec(g, tag)
    return web.json_response(data, status=st)


async def deepseek_ws(req: web.Request) -> web.WebSocketResponse:
    """/studio-api/ds-ws — WebSocket multiplexer for concurrent DeepSeek writer/chat/judge calls,
    bypassing the browser's 6-connection HTTP/1.1 limit. Request frames: {id, kind: "chat"|"writer"|"cancel", payload}.
    Response frames: {id, ok: true, data} or {id, ok: false, error, status}."""
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=0)
    await ws.prepare(req)
    tasks: dict[str, asyncio.Task] = {}
    send_lock = asyncio.Lock()

    async def send_frame(frame: dict):
        if ws.closed: return
        async with send_lock:
            if not ws.closed:
                try: await ws.send_json(frame)
                except Exception: pass  # noqa: BLE001 — disconnect handled in receive loop

    async def handle_one(rid: str, kind: str, payload: dict):
        try:
            if kind == "chat":
                if payload.get("mode") == "judge" or "provider" in payload:
                    data = await _judge_run(payload)
                else:
                    data = await _chatsim_run(payload)
                await send_frame({"id": rid, "ok": True, "data": data})
            elif kind == "judge":
                data = await _judge_run(payload)
                await send_frame({"id": rid, "ok": True, "data": data})
            elif kind == "writer":
                if not _api_key("DEEPSEEK_API_KEY"):
                    await send_frame({"id": rid, "ok": False, "error": "no DeepSeek key", "status": 400})
                    return
                g = payload.get("graph") or {}
                if not isinstance(g, dict):
                    await send_frame({"id": rid, "ok": False, "error": "bad graph", "status": 400})
                    return
                bad = _ds_unsupported(g)
                if bad:
                    await send_frame({"id": rid, "ok": False, "error": "unsupported", "status": 422, "data": {"error": "unsupported", "node": bad}})
                    return
                st, data = await _deepseek_graph_exec(g, str(payload.get("label") or ""))
                if st == 200:
                    await send_frame({"id": rid, "ok": True, "data": data})
                else:
                    await send_frame({"id": rid, "ok": False, "error": str(data.get("error") or f"error {st}"), "status": st, "data": data})
            else:
                await send_frame({"id": rid, "ok": False, "error": f"unknown kind: {kind}", "status": 400})
        except asyncio.CancelledError:
            raise
        except ValueError as e:
            await send_frame({"id": rid, "ok": False, "error": str(e), "status": 400})
        except RuntimeError as e:
            await send_frame({"id": rid, "ok": False, "error": str(e), "status": 502})
        except Exception as e:  # noqa: BLE001
            await send_frame({"id": rid, "ok": False, "error": _redact(str(e))[:500], "status": 500})
        finally:
            if tasks.get(rid) is asyncio.current_task():
                tasks.pop(rid, None)

    try:
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                try: req_msg = json.loads(msg.data)
                except ValueError: continue
                if not isinstance(req_msg, dict): continue
                rid = str(req_msg.get("id") or "")
                kind = str(req_msg.get("kind") or "")
                payload = req_msg.get("payload") if isinstance(req_msg.get("payload"), dict) else {}
                if kind == "cancel":
                    t = tasks.pop(rid, None)
                    if t and not t.done(): t.cancel()
                    continue
                if not rid: continue
                prev = tasks.pop(rid, None)
                if prev and not prev.done(): prev.cancel()
                tasks[rid] = asyncio.create_task(handle_one(rid, kind, payload))
            elif msg.type == aiohttp.WSMsgType.ERROR:
                break
    finally:
        for t in list(tasks.values()):
            if not t.done(): t.cancel()
        if tasks:
            await asyncio.gather(*tasks.values(), return_exceptions=True)
        tasks.clear()
    return ws


async def deepseek_log(request: web.Request) -> web.Response:
    """the debug report: DeepSeek calls in flight right now and the last 300 finished, with timings and token counts"""
    now = time.time()
    done = list(DS_LOG or [])
    ok = [x for x in done if x.get("ok")]
    by: dict = {}
    for x in ok: by.setdefault(x["tag"], []).append(x["secs"])
    return web.json_response({
        "now": [{**v, "secs": round(now - v["started"])} for v in sorted(DS_NOW.values(), key=lambda v: v["started"])],
        "jobs_waiting": sum(1 for j in DS_JOBS.values() if j["state"] != "done"),
        "timeout": DS_TIMEOUT, "model": DEEPSEEK_MODEL,
        "by_step": {k: {"calls": len(v), "avg_s": round(sum(v) / len(v), 1), "max_s": max(v)} for k, v in by.items()},
        "failures": [x for x in done if not x.get("ok")][-30:],
        "recent": done[-60:],
    })


async def deepseek_status(request: web.Request) -> web.Response:
    """GET: is DeepSeek set up? POST {key}: try a key (one tiny call), keep it on this rental if it works ("" removes it)"""
    if request.method == "POST":
        key = str((await request.json()).get("key") or "").strip()
        data = {}
        try:
            with open(API_KEYS) as f: data = json.load(f) or {}
        except (OSError, ValueError): pass
        if key:
            try: await _deepseek([{"role": "user", "content": "Say ok."}], max_tokens=8, key=key)
            except Exception as e:  # noqa: BLE001
                return web.json_response({"error": _redact(str(e)).replace(key, "‹hidden›")[:400]}, status=400)
            data["DEEPSEEK_API_KEY"] = key
        else:
            data.pop("DEEPSEEK_API_KEY", None)
        os.makedirs(WORK, exist_ok=True)
        with open(API_KEYS, "w") as f: json.dump(data, f)
        os.chmod(API_KEYS, 0o600)
    k = _api_key("DEEPSEEK_API_KEY")
    src = "template" if os.environ.get("DEEPSEEK_API_KEY") and k == os.environ.get("DEEPSEEK_API_KEY", "").strip() else "pasted" if k else None
    return web.json_response({"on": bool(k), "model": DEEPSEEK_MODEL, "source": src})


async def drive_keys(request: web.Request) -> web.Response:
    """Storage → New drive keys: paste a new token (and the client it was made with) on a running rental — no new rental needed.
    Tested at once; kept only if Google lets it in."""
    d = await request.json()
    tok = str(d.get("token") or "").strip()
    cid = str(d.get("client_id") or "").strip()
    sec = str(d.get("client_secret") or "").strip()
    if not tok: return web.json_response({"error": "Paste the token from Connect Google Drive.bat (the {\"access_token\"…} text, or its base64)"}, status=400)
    old = None
    try:
        with open(DRIVE_KEYS) as f: old = f.read()
    except OSError: pass
    os.makedirs(WORK, exist_ok=True)
    with open(DRIVE_KEYS, "w") as f: json.dump({"GDRIVE_TOKEN": tok, "GDRIVE_CLIENT_ID": cid or _drive_key("GDRIVE_CLIENT_ID"), "GDRIVE_CLIENT_SECRET": sec or _drive_key("GDRIVE_CLIENT_SECRET")}, f)
    os.chmod(DRIVE_KEYS, 0o600)
    if not _gdrive_token():
        msg = "That isn't a Google Drive token — copy everything between the { } that Connect Google Drive.bat printed."
    else:
        try: os.remove(PROTON_CONF)
        except OSError: pass
        try:
            await _proton_setup()
            rc, out = await _rclone("lsd", "proton:", "--max-depth", "1", timeout=60)
            msg = "" if rc == 0 else (_why_drive(out) or "Google said no: ") + _redact(out)[-300:]
        except Exception as e:  # noqa: BLE001
            msg = _redact(str(e))[:400]
    if msg:  # put the old keys back
        if old is None:
            try: os.remove(DRIVE_KEYS)
            except OSError: pass
        else:
            with open(DRIVE_KEYS, "w") as f: f.write(old)
        try: os.remove(PROTON_CONF)
        except OSError: pass
        return web.json_response({"error": msg}, status=400)
    PROTON.update(state="ok", error="")
    asyncio.get_running_loop().create_task(proton_sync(force=True))
    return web.json_response({"ok": True})


def _has_kept_files() -> bool:
    if not os.path.isdir(KEPT):
        return False
    for _, _, fs in os.walk(KEPT):
        if fs:
            return True
    return False


async def proton_sync(full: bool = False, force: bool = False, bundles: bool | None = None) -> None:
    """Sync kept/ incrementally, lightweight state export .zip (~2 MB), and studio results -> cloud drive.
    `full` re-checks all local results (no --max-age). `bundles` defaults to True only when full=True and force=True."""
    if not _proton_on() or PROTON["running"]:
        return
    if bundles is None:
        bundles = bool(full and force)
    prev_state = PROTON.get("state") or "off"
    cur_task = asyncio.current_task()
    PROTON_TASK[:] = [cur_task] if cur_task is not None else []
    PROTON.update(running=True, last_try=time.time(), state="sending")
    _set_proton_phase("setup")
    folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
    try:
        await _proton_setup()
        # 1) Sync static kept/ character reference pictures incrementally FIRST.
        # Only after kept/ is safely on Drive do we upload a lightweight kept=False state .zip (~2 MB vs 632 MB),
        # so pruning older legacy zips can NEVER lose character reference photos.
        has_kept = await asyncio.to_thread(_has_kept_files)
        need_kept = has_kept and (full or force or not PROTON.get("kept_synced") or not last_change() or last_change() > PROTON.get("sent_change", 0))
        if need_kept:
            _set_proton_phase("kept")
            rc_k, out_k = await _rclone(
                "copy", KEPT, f"proton:{folder}/kept",
                "--transfers", "12", "--checkers", "16",
                "--retries", "3", "--retries-sleep", "5s", "--low-level-retries", "8",
                *_drive_copy_flags(), timeout=600,
            )
            if rc_k != 0:
                _drive_signin_bad(out_k)
                msg = ("YOUR DRIVE IS FULL — " if _full(out_k) else _why_drive(out_k)) + "saving character reference photos (kept/) failed: " + _redact(out_k)[-400:]
                raise RuntimeError(msg)
            PROTON["kept_synced"] = True
        elif not has_kept:
            PROTON["kept_synced"] = True

        # 2) Upload tiny JSON state export .zip (~2 MB, <2s) — short-circuit immediately on failure!
        try:
            n_chars = len(json.load(open(CHAR_FILE)))
        except (OSError, ValueError):
            n_chars = 0
        if n_chars and (force or not last_change() or last_change() > PROTON.get("sent_change", 0)):
            _set_proton_phase("export")
            stamp = last_change()
            # Keep pictures split into kept/ only when kept/ has been verified on Drive
            include_kept = not bool(PROTON.get("kept_synced"))
            path, name = await asyncio.to_thread(_build_export, set(), False, include_kept)
            try:
                chunk_args = _drive_chunk_args()
                exp_timeout = 240 if not include_kept else 900
                rc, out = await _rclone("copyto", path, f"proton:{folder}/exports/{name}", *chunk_args, "--retries", "3", "--low-level-retries", "5", timeout=exp_timeout)
                if rc == 0:
                    PROTON["sent_change"] = stamp
                else:
                    _drive_signin_bad(out)
                    msg = ("YOUR DRIVE IS FULL — " if _full(out) else _why_drive(out)) + "saving your characters and settings failed: " + _redact(out)[-400:]
                    raise RuntimeError(msg)
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
            _set_proton_phase("prune")
            await _proton_prune(folder)

        # 3) Sync new studio results (--fast-list + --tpslimit + incremental --max-age unless full=True)
        src = os.path.join(OUTPUT, "studio")
        if os.path.isdir(src):
            _set_proton_phase("results")
            args = [
                "copy", src, f"proton:{folder}/results",
                "--transfers", "8", "--checkers", "16",
                "--retries", "3", "--retries-sleep", "5s", "--low-level-retries", "8",
                *_drive_copy_flags(), *_RCLONE_JUNK_EXCLUDES,
            ]
            # only what's new since the last run that WORKED (+15 min margin) — a fixed window used to drop every result
            # made during a failing stretch (drive full, sign-in expired): once they aged past it they were never sent
            if not full and PROTON.get("last_ok"):
                args += ["--max-age", f"{int((time.time() - PROTON['last_ok'] + 900) // 60) + 1}m"]
            rc, out = await _rclone(*args, timeout=900)
            if rc != 0:
                _drive_signin_bad(out)
                msg = (
                    "YOUR DRIVE IS FULL — results aren't being backed up (your characters and settings were saved). Free space in Storage: empty the drive's trash, prune old exports, or delete old results. "
                    if _full(out) else _why_drive(out) + "copying results failed: "
                ) + _redact(out)[-400:]
                raise RuntimeError(msg)
            m = re.findall(r"Transferred:\s+(\d+)\s*/\s*\d+", out)
            if m:
                PROTON["sent"] += int(m[-1])

        _set_proton_phase("prune")
        await _proton_prune(folder)
        PROTON.update(state="ok", last_ok=time.time(), error="")
        # Lazy mode (default): sync lightweight results_index.json + thumbs.tar + recent.tar.
        # Only await synchronously when bundles=True (final Save & End); rapid wave runs avoid re-uploading 300 MB bundles on every wave.
        if bundles:
            _set_proton_phase("bundles")
            await _update_results_bundle(folder, force=True)
        elif full:
            _spawn(_update_results_bundle(folder, force=False))
    except asyncio.CancelledError:
        # Preempted by Save & End or manual force-sync: restore clean non-error status so DriveWarn doesn't flash falsely
        PROTON["state"] = "ok" if PROTON.get("last_ok") else (prev_state if prev_state != "sending" else "waiting")
        raise
    except Exception as e:  # noqa: BLE001
        PROTON.update(state="error", error=str(e)[:800])
        print(f"!! {_cloud()}:", PROTON["error"], flush=True)
    finally:
        PROTON["running"] = False
        _set_proton_phase("")
        if PROTON_TASK and PROTON_TASK[0] is cur_task:
            PROTON_TASK.clear()


RESTORED = asyncio.Event()
HF_KEYS_FILE = os.environ.get("HF_KEYS_FILE") or os.path.expanduser("~/.h3/hf_keys.txt")


async def _proton_keys():
    """Hugging Face keys from your cloud drive (Google Drive or Proton Drive — whichever the template sets up): any text
    file whose name mentions hf / hugging / token / key, in "H3 Studio" or at the top of the drive (every hf_… in it
    counts). The file is always written (empty when there's none), so the downloader knows to stop waiting for it."""
    keys: list[str] = []
    civ: list[str] = []
    meta_task = None
    try:
        if _proton_on() and os.environ.get("PROTON_KEYS", "1") != "0":
            await _proton_setup()
            folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
            # Run hf_rest + usage_start fetches concurrently with the key-file listing to shave ~6-12s off boot
            meta_task = asyncio.gather(_hf_rest_get(), _usage_start_get(), return_exceptions=True)
            names_ok = re.compile(r"(hf|hugging|token|key|civit)", re.I)
            wheres = (folder, "")
            listings = await asyncio.gather(*(_rclone("lsjson", f"proton:{w}", "--files-only", timeout=120) for w in wheres))
            targets: list[str] = []
            for where, (rc, out) in zip(wheres, listings):
                try: files = json.loads(out[out.index("["): out.rindex("]") + 1]) if rc == 0 else []
                except ValueError: files = []
                for f in files:
                    nm = str(f.get("Name", ""))
                    if not re.search(r"\.(txt|md|text)$", nm, re.I) or not names_ok.search(nm) or (f.get("Size") or 0) > 200_000: continue
                    targets.append(f"proton:{where + '/' if where else ''}{nm}")
            if targets:
                cats = await asyncio.gather(*(_rclone("cat", t, timeout=120) for t in targets))
                for rc2, txt in cats:
                    if rc2 == 0:
                        keys += [k for k in re.findall(r"hf_[A-Za-z0-9]{20,}", txt) if k not in keys]
                        # CivitAI keys (32 letters/digits, 0-9 a-f): civitai_keys.txt, or in the same file
                        civ += [k for k in re.findall(r"(?<![0-9a-fA-F])[0-9a-f]{32}(?![0-9a-fA-F])", txt) if k not in civ]
    except Exception as e:  # noqa: BLE001
        print(f"!! Hugging Face keys from {_cloud()}:", _redact(str(e))[:300], flush=True)
    finally:
        try:  # CivitAI keys first: the downloader starts once the Hugging Face file below is written
            os.makedirs(os.path.dirname(CIVITAI_KEYS_FILE), mode=0o700, exist_ok=True)
            fd = os.open(CIVITAI_KEYS_FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f: f.write("\n".join(civ))
            os.replace(CIVITAI_KEYS_FILE + ".tmp", CIVITAI_KEYS_FILE)
            if civ: print(f"CivitAI: {len(civ)} key(s) from {_cloud()}", flush=True)
        except OSError as e:
            print("!! couldn't save the CivitAI keys:", e, flush=True)
        if meta_task is not None:
            await meta_task
        else:
            await asyncio.gather(_hf_rest_get(), _usage_start_get())
        try:
            os.makedirs(os.path.dirname(HF_KEYS_FILE), mode=0o700, exist_ok=True)
            fd = os.open(HF_KEYS_FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f: f.write("\n".join(keys))
            os.replace(HF_KEYS_FILE + ".tmp", HF_KEYS_FILE)
            if keys: print(f"Hugging Face: {len(keys)} key(s) from {_cloud()}", flush=True)
        except OSError as e:
            print("!! couldn't save the Hugging Face keys:", e, flush=True)


HF_MARKS = os.path.join(STATE, "hf_keys.json")  # the downloader's notes: which key/account slowed down when (fingerprints only)
HF_MARKS_SENT = [0.0]


def _merge_marks(a: dict, b: dict) -> dict:
    out = {**a, **b}
    for k in set(a) & set(b):
        x, y = a[k], b[k]
        if isinstance(x, (int, float)) and isinstance(y, (int, float)): out[k] = max(x, y)
        elif isinstance(x, dict) and isinstance(y, dict):
            out[k] = {**x, **y, **{kk: max(x[kk], y[kk]) for kk in set(x) & set(y) if isinstance(x[kk], (int, float)) and isinstance(y[kk], (int, float))}}
        elif isinstance(x, list) and isinstance(y, list): out[k] = sorted(set(x) | set(y))[-500:]
    return out


async def _hf_rest_get():
    """which Hugging Face accounts the last rentals wore out (H3 Studio/hf_rest.json on your drive): a new rental right
    after another one used to start on a tired account and crawl at ~1 MB/s until its first switch"""
    try:
        if not _proton_on(): return
        folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
        rc, txt = await _rclone("cat", f"proton:{folder}/hf_rest.json", timeout=60)
        if rc != 0: return
        far = json.loads(txt[txt.index("{"): txt.rindex("}") + 1])
        try: here = json.load(open(HF_MARKS))
        except (OSError, ValueError): here = {}
        os.makedirs(STATE, exist_ok=True)
        with open(HF_MARKS + ".tmp", "w") as f: json.dump(_merge_marks(far if isinstance(far, dict) else {}, here), f)
        os.replace(HF_MARKS + ".tmp", HF_MARKS)
        HF_MARKS_SENT[0] = os.path.getmtime(HF_MARKS)
    except Exception as e:  # noqa: BLE001
        print("!! Hugging Face key notes from your drive:", _redact(str(e))[:200], flush=True)


async def _usage_start_get():
    """your usage log from the drive, for the downloader's smart start (a copy: this rental's own log is merged later)"""
    try:
        if not _proton_on(): return
        folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
        rc, txt = await _rclone("cat", f"proton:{folder}/usage.json", timeout=60)
        if rc != 0 or "{" not in txt: return
        d = json.loads(txt[txt.index("{"): txt.rindex("}") + 1])
        os.makedirs(STATE, exist_ok=True)
        with open(os.path.join(STATE, "usage_start.json.tmp"), "w") as f: json.dump(d, f)
        os.replace(os.path.join(STATE, "usage_start.json.tmp"), os.path.join(STATE, "usage_start.json"))
    except Exception as e:  # noqa: BLE001
        print("!! usage log for the smart start:", _redact(str(e))[:200], flush=True)


async def _hf_rest_put():
    """the downloader noted a slow key/account: send the notes to your drive for the next rental"""
    try:
        if not _proton_on() or not os.path.isfile(HF_MARKS) or os.path.getmtime(HF_MARKS) <= HF_MARKS_SENT[0]: return
        HF_MARKS_SENT[0] = os.path.getmtime(HF_MARKS)
        folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
        rc, txt = await _rclone("cat", f"proton:{folder}/hf_rest.json", timeout=60)
        try: far = json.loads(txt[txt.index("{"): txt.rindex("}") + 1]) if rc == 0 else {}
        except ValueError: far = {}
        merged = _merge_marks(far if isinstance(far, dict) else {}, json.load(open(HF_MARKS)))
        tmp = os.path.join(WORK, "hf_rest.json"); os.makedirs(WORK, exist_ok=True)
        with open(tmp, "w") as f: json.dump(merged, f)
        await _rclone("copyto", tmp, f"proton:{folder}/hf_rest.json", timeout=120)
    except Exception as e:  # noqa: BLE001
        print("!! Hugging Face key notes to your drive:", _redact(str(e))[:200], flush=True)


async def _proton_boot():
    await _proton_keys()  # first: the downloader is waiting for them
    asyncio.get_running_loop().create_task(_keys_refresh_loop())
    await _proton_restore()
    # After restore (or on restart when backup was already current), pull any missing checkpoints that aren't already handled by downloader.py
    try:
        dl_files: set = set()
        try:
            for f in json.load(open(os.path.join(H3_RUN, "downloads.json"))).get("files") or []:
                if str(f.get("st") or "") in ("active", "queued", "stalled", "waiting", "later", "done"):
                    dl_files.add(os.path.basename(str(f.get("n") or "")))
        except (OSError, ValueError): pass
        mreg = {k: v for k, v in load_models().items() if os.path.basename(k) not in dl_files}
        if mreg: _fetch_missing_models(mreg)
    except Exception as e:  # noqa: BLE001
        print("!! checkpoints boot fetch:", e, flush=True)


KEY_REQ = {"at": 0.0, "reason": "", "keys_then": 0, "auto": 0.0, "slow_since": 0.0}
KEY_BATCH = max(1, min(5, int(os.environ.get("HF_KEY_BATCH", "5") or 5)))  # fresh keys asked for at a time


def _key_count() -> int:
    try: return len(set(re.findall(r"hf_[A-Za-z0-9]{20,}", open(HF_KEYS_FILE).read())))
    except OSError: return 0


async def _ask_pc_for_key(reason: str) -> None:
    """leave a note on your drive (H3 Studio/hf_key_request.txt) asking your PC for a fresh Hugging Face key: the
    PC's key helper watches for it, makes one in your logged-in Chrome and adds it to hf_tokens.txt — this rental
    picks it up within ~2 minutes. Rentals can't make keys themselves (Hugging Face only makes them for a logged-in browser)."""
    await _proton_setup()
    folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, dir=WORK) as f:
        # which accounts just slowed down here: the PC makes the new keys on a different one
        try: k = json.load(open(os.path.join(os.environ.get("H3_RUN", "/opt/h3/run"), "downloads.json"))).get("hf_key") or {}
        except (OSError, ValueError): k = {}
        named = lambda xs: [x for x in xs if x and not str(x).startswith(("key:", "works", "not accepted")) and x not in ("?", "hidden")]
        json.dump({"at": int(time.time()), "reason": reason[:200], "count": KEY_BATCH, "rental": os.environ.get("CONTAINER_ID", ""),
                   "avoid_accounts": named(k.get("tired_accounts") or []), "current_account": k.get("account") or "",
                   "accounts_in_use": sorted(set(named(k.get("accounts") or [])))}, f)
        tmp = f.name
    try:
        rc, out = await _rclone("copyto", tmp, f"proton:{folder}/hf_key_request.txt", timeout=120)
        if rc != 0: raise RuntimeError(_redact(out)[-200:])
        # check it's really there (Google Drive allows two folders with the same name — then the PC may look in the other one)
        rc2, ls = await _rclone("lsjson", f"proton:{folder}", "--files-only", "--include", "hf_key_request.txt", timeout=60)
        rc3, dirs = await _rclone("lsjson", "proton:", "--dirs-only", timeout=60)
        same = len(re.findall(r'"Name":"' + re.escape(folder) + '"', dirs)) if rc3 == 0 else 0
        print(f"request upload: rc={rc}, visible on Drive: {'yes' if rc2 == 0 and 'hf_key_request.txt' in ls else 'NO'}"
              + (f" — WARNING: {same} folders named \"{folder}\" at the top of your Drive; the PC may be reading another one" if same > 1 else ""), flush=True)
    finally:
        try: os.remove(tmp)
        except OSError: pass
    KEY_REQ.update(at=time.time(), reason=reason, keys_then=_key_count())
    print(f"asked your PC for a fresh Hugging Face key ({reason})", flush=True)


async def hf_key_request(req):
    """the start page's "Get a fresh key from my PC" button (POST), and how that request is doing (GET)"""
    if req.method == "POST":
        if not _proton_on(): return web.json_response({"error": "Connect Google Drive first (GDRIVE_TOKEN in the template)"}, status=400)
        if time.time() - KEY_REQ["at"] < 120: return web.json_response({"ok": True, "again": True})
        try: await _ask_pc_for_key("pressed on the start page")
        except Exception as e:  # noqa: BLE001
            return web.json_response({"error": f"Couldn't leave the note on your drive: {e}"}, status=502)
        return web.json_response({"ok": True})
    got = max(0, _key_count() - KEY_REQ["keys_then"]) if KEY_REQ["at"] else 0
    return web.json_response({"asked": KEY_REQ["at"] or None, "reason": KEY_REQ["reason"], "new_keys": got})


async def _keys_refresh_loop():
    """while models are still downloading, fetch the Hugging Face keys file from your drive again every minute: keys
    you make on Hugging Face and add to hf_tokens.txt reach this rental without a reboot (the downloader re-reads it)"""
    run_dir = os.environ.get("H3_RUN", "/opt/h3/run")
    for _ in range(360):  # at most 6 hours
        await asyncio.sleep(60)
        try: active = json.load(open(os.path.join(run_dir, "downloads.json"))).get("active", True)
        except (OSError, ValueError): active = True
        if not _proton_on(): return
        await _hf_rest_put()
        if not active: return
        # stuck slow: ask your PC for fresh keys by itself — when every key was tried, or when Hugging Face has stayed
        # under 100 MB/s for 2 minutes in a row (switching keys didn't help). At most every 20 minutes.
        # OFF unless the template says HF_KEY_AUTO=1: each ask opens the key helper's Chrome window on your PC, and it kept
        # popping up. "Get a fresh key from my PC" on the start page still asks when you press it.
        if os.environ.get("HF_KEY_AUTO", "0") == "1":
            try:
                k = json.load(open(os.path.join(run_dir, "downloads.json"))).get("hf_key") or {}
                mb = k.get("mbps")
                if mb is not None and mb < 100: KEY_REQ["slow_since"] = KEY_REQ["slow_since"] or time.time()
                elif mb is not None: KEY_REQ["slow_since"] = 0.0
                stuck = str(k.get("last") or "").startswith("every key tried") or (KEY_REQ["slow_since"] and time.time() - KEY_REQ["slow_since"] >= 120)
                if stuck and time.time() - KEY_REQ["auto"] > 1200 and time.time() - KEY_REQ["at"] > 600:
                    KEY_REQ["auto"] = time.time()
                    await _ask_pc_for_key(f"Hugging Face stuck at {mb} MB/s on this rental")
            except Exception as e:  # noqa: BLE001
                print("!! asking for a fresh key:", _redact(str(e))[:200], flush=True)
        before = ""
        try: before = open(HF_KEYS_FILE).read()
        except OSError: pass
        await _proton_keys()
        try:
            if not open(HF_KEYS_FILE).read().strip() and before.strip():  # a failed fetch never wipes the keys already here
                with open(HF_KEYS_FILE, "w") as f: f.write(before)
        except OSError: pass


async def _proton_prune(folder: str) -> None:
    """keep the newest PROTON_KEEP (3) exports the rental made in "<folder>/exports"; older ones are deleted outright (not into the drive's trash, where they'd still use space).
    Only that folder, and only h3-….zip files — a folder you made yourself is never touched."""
    keep = int(os.environ.get("PROTON_KEEP", "3") or 0)
    if keep <= 0: return
    rc, out = await _rclone("lsjson", f"proton:{folder}/exports", timeout=240)
    try: files = json.loads(out[out.index("["): out.rindex("]") + 1]) if rc == 0 else []
    except ValueError: return
    ours = sorted((f for f in files if re.match(r"^h3-.*\d{4}-\d{2}-\d{2}(-\d{6})?\.zip$", str(f.get("Name", ""))) and not f.get("IsDir")),
                  key=_export_when, reverse=True)
    for f in ours[keep:]:
        await _rclone("deletefile", "--drive-use-trash=false", f"proton:{folder}/exports/{f['Name']}", timeout=240)


async def import_restore(req):
    """"Try again" on a Proton Drive restore that failed (the startup screen and the Studio's import card)"""
    if not _proton_on(): return web.json_response({"error": "Proton Drive isn't set up in the template"}, status=400)
    busy = [v for v in IMPORTS.values() if v.get("source") == "proton" and v.get("state") in ("finding", "fetching", "unpacking")]
    if not busy: _spawn(_proton_restore(force=True))
    return web.json_response({"ok": True})


def _export_time(f: dict) -> float:
    """when the work in a backup was last changed: h3-…-2026-10-20-153012.zip (UTC, to the second); older day-only names and
    files without a date count by their own file time"""
    import calendar
    name = str(f.get("Name", ""))
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})-(\d{2})(\d{2})(\d{2})", name)
    if m: return float(calendar.timegm(tuple(int(x) for x in m.groups()) + (0, 0, 0)))
    mt = str(f.get("ModTime", ""))
    try:
        from datetime import datetime
        return datetime.fromisoformat(mt.replace("Z", "+00:00")[:32]).timestamp()
    except ValueError:
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", name)
        return float(calendar.timegm(tuple(int(x) for x in m.groups()) + (0, 0, 0, 0, 0, 0))) if m else 0.0


def _export_when(f: dict) -> tuple:
    return (_export_time(f), str(f.get("ModTime", "")))


MIGRATE = {"state": "", "note": "", "at": 0.0}


async def _migrate_shared(folder: str, step=lambda t: None, results: bool = False) -> bool:
    """moving to another Google account: share your old account's "H3 Studio" folder with the new one, and the first rental
    on the new account copies what matters into its own "H3 Studio" — the newest export (characters, names, profiles,
    settings), your uploaded LoRAs, the usage log and any Hugging Face key file. Results only when asked (they're what filled
    the old drive). Google copies it drive-to-drive where it can, so nothing goes through the rental."""
    try:
        rc, out = await _rclone("lsjson", "proton:", "--drive-shared-with-me", "--dirs-only", timeout=240)
        dirs = json.loads(out[out.index("["): out.rindex("]") + 1]) if rc == 0 and "[" in out else []
        if not any(str(d.get("Name")) == folder for d in dirs):
            MIGRATE.update(state="none", note=f"No shared “{folder}” folder found — share the old account's folder with this one to copy it over"); return False
        src = f"proton,shared_with_me:{folder}"
        MIGRATE.update(state="copying", note="Copying from your old drive…", at=time.time()); step("Copying from your old drive")
        rc, out = await _rclone("lsjson", f"{src}/exports", timeout=240)
        ex = json.loads(out[out.index("["): out.rindex("]") + 1]) if rc == 0 and "[" in out else []
        zips = [f for f in ex if not f.get("IsDir") and str(f.get("Name", "")).lower().endswith(".zip")]
        common = ["--drive-server-side-across-configs", "--retries", "3"]
        if zips:
            newest = max(zips, key=_export_when)
            rc, o2 = await _rclone("copyto", f"{src}/exports/{newest['Name']}", f"proton:{folder}/exports/{newest['Name']}", *common, timeout=3600)
            if rc != 0: raise RuntimeError("copying the export failed: " + _redact(o2)[-300:])
        await _rclone("copy", f"{src}/loras", f"proton:{folder}/loras", *common, timeout=7200)
        await _rclone("copy", src, f"proton:{folder}", "--max-depth", "1", "--include", "usage.json", "--include", "*hf*.txt", "--include", "*token*.txt", "--include", "*key*.txt", *common, timeout=600)
        if results:
            MIGRATE.update(note="Copying your results (this is the big part)…")
            await _rclone("copy", f"{src}/results", f"proton:{folder}/results", "--transfers", "8", *common, timeout=6 * 3600)
        MIGRATE.update(state="done", note=f"Copied from your old drive{' (results too)' if results else ''}" + (f": {newest['Name']}" if zips else " (it had no export)"))
        return bool(zips)
    except Exception as e:  # noqa: BLE001
        MIGRATE.update(state="error", note=_redact(str(e))[:300]); return False


async def migrate_route(req):
    """GET → how the copy from the old drive is going · POST {results: bool} → copy now (e.g. the results as well)"""
    if req.method == "POST":
        if not _proton_on(): return web.json_response({"error": "No drive is set up"}, status=400)
        d = await req.json() if req.can_read_body else {}
        await _proton_setup()
        _spawn(_migrate_shared((os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/"), results=bool(d.get("results"))))
        return web.json_response({"ok": True})
    return web.json_response(MIGRATE)


RESULTS_BUNDLE = {"count": 0, "at": 0.0, "running": False, "thumbs": 0, "recent": 0}
_PIC_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".json", ".txt")
_IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp")
_VID_EXTS = (".mp4", ".webm", ".mov", ".mkv")
_JUNK_DIR_RE = re.compile(r"(^|/)(_work|_tmp|tmp|chat-draft|Testing)(/|$)", re.I)
_JUNK_FILE_RE = re.compile(r"^(mask|plain|chat-draft)_\d+", re.I)
_RCLONE_JUNK_EXCLUDES = [
    "--exclude", "_work/**", "--exclude", "**/_work/**",
    "--exclude", "_tmp/**", "--exclude", "**/_tmp/**",
    "--exclude", "tmp/**", "--exclude", "**/tmp/**",
    "--exclude", "chat-draft/**", "--exclude", "**/chat-draft/**",
    "--exclude", "Testing/**", "--exclude", "**/Testing/**",
    "--exclude", "mask_[0-9]*", "--exclude", "plain_[0-9]*", "--exclude", "chat-draft_[0-9]*",
    "--exclude", ".*", "--exclude", "*.tmp", "--exclude", "*.part", "--exclude", "*.h3part", "--exclude", "*.h3fetch*",
]

# Lazy Catalog: instead of pulling a 28 GB monolithic results.tar on every boot, fresh rentals load a tiny
# results_index.json (~300 KB) + streamed thumbs.tar (~50-150 MB WebP previews) + optional recent.tar (last 3 days
# of pictures, capped at 250 MB). Any older full-res photo or video is fetched transparently from Drive on first click
# and cached on disk. PROTON_LAZY=0 reverts to full upfront restore (still stream-unpacked and junk-free).
CLOUD_INDEX_FILE = os.path.join(STATE, "cloud_index.json")
CLOUD_THUMB_BASE = os.environ.get("H3_THUMBS") or os.path.join(os.path.dirname(os.path.realpath(OUTPUT)), "h3_thumbs")
CLOUD_THUMB_DIR = os.path.join(CLOUD_THUMB_BASE, "cloud")
CLOUD_INDEX: dict[str, dict] = {}
CLOUD_DELETED: set[str] = set()
CLOUD_META: dict = {"mode": "lazy", "indexed": 0, "thumbs_have": 0, "recent_have": 0, "legacy_bundle_bytes": 0,
                    "fetched_count": 0, "fetched_bytes": 0, "at": 0.0, "downloading_all": False}
_CLOUD_INDEX_LOADED = False
_CLOUD_INFLIGHT: dict[str, asyncio.Future] = {}
_CLOUD_FETCH_SEM: asyncio.Semaphore | None = None
_CLOUD_THUMB_INFLIGHT: dict[str, asyncio.Future] = {}
_CLOUD_THUMB_SEM: asyncio.Semaphore | None = None
_DRIVE_TOK_CACHE = {"token": "", "exp": 0.0}
_DRIVE_TOK_LOCK: asyncio.Lock | None = None


def _cloud_lazy_on() -> bool:
    return os.environ.get("PROTON_LAZY", "1") != "0"


def _cloud_recent_days() -> float:
    try: return max(0.0, float(os.environ.get("PROTON_RECENT_DAYS", "3") or 0))
    except ValueError: return 3.0


def _cloud_recent_mb() -> int:
    try: return max(0, int(os.environ.get("PROTON_RECENT_MB", "250") or 0))
    except ValueError: return 250


def _is_result_junk(rel: str) -> bool:
    rel = (rel or "").replace("\\", "/").strip("/")
    if not rel: return True
    fn = rel.rsplit("/", 1)[-1]
    if fn.startswith(".") or fn.endswith((".tmp", ".part", ".h3part")) or ".h3fetch" in fn: return True
    if _JUNK_DIR_RE.search(rel): return True
    if _JUNK_FILE_RE.match(fn): return True
    return False


def _cloud_kind(name: str) -> str | None:
    lo = (name or "").lower()
    if lo.endswith(_IMG_EXTS): return "image"
    if lo.endswith(_VID_EXTS): return "video"
    return None


def _cloud_rel_from_path(p: str) -> str | None:
    if not p: return None
    try:
        studio_root = os.path.realpath(os.path.join(OUTPUT, "studio"))
        rp = os.path.realpath(p)
        if not rp.startswith(studio_root + os.sep): return None
        rel = os.path.relpath(rp, studio_root).replace("\\", "/")
        if not rel or rel.startswith("..") or rel == ".": return None
        return rel
    except OSError:
        return None


def _cloud_thumb_path(rel: str) -> str | None:
    rel = (rel or "").replace("\\", "/").strip("/")
    if not rel or ".." in rel.split("/"): return None
    try:
        return safe_join(CLOUD_THUMB_DIR, rel + ".webp")
    except web.HTTPException:
        return None


def _cloud_load_index() -> dict[str, dict]:
    global _CLOUD_INDEX_LOADED
    if _CLOUD_INDEX_LOADED: return CLOUD_INDEX
    _CLOUD_INDEX_LOADED = True
    try:
        raw = json.load(open(CLOUD_INDEX_FILE))
        items = raw.get("items") if isinstance(raw, dict) else None
        if isinstance(items, dict):
            for rel, meta in items.items():
                if not isinstance(rel, str) or not isinstance(meta, dict) or _is_result_junk(rel): continue
                k = meta.get("kind") or _cloud_kind(rel)
                if not k: continue
                CLOUD_INDEX[rel] = {
                    "size": int(meta.get("size") or 0),
                    "mtime": float(meta.get("mtime") or 0),
                    "kind": k,
                    **({"id": str(meta["id"])} if meta.get("id") else {}),
                }
            CLOUD_META["indexed"] = len(CLOUD_INDEX)
            CLOUD_META["at"] = float(raw.get("at") or CLOUD_META.get("at") or 0)
    except (OSError, ValueError):
        pass
    return CLOUD_INDEX


def _cloud_save_index() -> None:
    try:
        os.makedirs(STATE, exist_ok=True)
        payload = {"v": 1, "at": time.time(), "items": CLOUD_INDEX}
        tmp = CLOUD_INDEX_FILE + f".{os.getpid()}.tmp"
        with open(tmp, "w") as f: json.dump(payload, f, separators=(",", ":"))
        os.replace(tmp, CLOUD_INDEX_FILE)
        CLOUD_META["indexed"] = len(CLOUD_INDEX)
        CLOUD_META["at"] = payload["at"]
    except OSError as e:
        print("!! cloud index save:", e, flush=True)


def _cloud_entry_for_path(p: str) -> tuple[str | None, dict | None]:
    rel = _cloud_rel_from_path(p)
    if not rel or rel in CLOUD_DELETED: return None, None
    idx = _cloud_load_index()
    ent = idx.get(rel)
    return (rel, ent) if ent is not None else (rel, None)


def _cloud_has_path(p: str) -> bool:
    _, ent = _cloud_entry_for_path(p)
    return ent is not None


def _parse_iso_mtime(mt: str) -> float:
    if not mt: return 0.0
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(mt).replace("Z", "+00:00")[:32]).timestamp()
    except ValueError:
        return 0.0


def _cloud_merge_lsjson(files: list) -> int:
    """merge `rclone lsjson -R --fast-list --files-only proton:<folder>/results` output into CLOUD_INDEX"""
    _cloud_load_index()
    added = 0
    seen_remote: set[str] = set()
    for f in files or []:
        if not isinstance(f, dict) or f.get("IsDir"): continue
        rel = str(f.get("Path") or f.get("Name") or "").replace("\\", "/").lstrip("/")
        if not rel or _is_result_junk(rel) or rel in CLOUD_DELETED: continue
        k = _cloud_kind(rel)
        if not k: continue
        seen_remote.add(rel)
        mt = _parse_iso_mtime(str(f.get("ModTime") or ""))
        sz = int(f.get("Size") or 0)
        fid = str(f.get("ID") or "")
        prev = CLOUD_INDEX.get(rel)
        if prev is None: added += 1
        CLOUD_INDEX[rel] = {
            "size": sz or (prev or {}).get("size", 0),
            "mtime": mt or (prev or {}).get("mtime", 0.0),
            "kind": k,
            **({"id": fid} if fid else ({"id": prev["id"]} if prev and prev.get("id") else {})),
        }
    # drop stale index entries no longer on Drive AND not on local disk
    if seen_remote:
        studio_root = os.path.join(OUTPUT, "studio")
        for rel in list(CLOUD_INDEX.keys()):
            if rel not in seen_remote and not os.path.isfile(os.path.join(studio_root, rel)):
                CLOUD_INDEX.pop(rel, None)
    _cloud_save_index()
    _CAT["at"] = 0.0
    return added


def _cloud_merge_local_into_index() -> int:
    """record all non-junk local files in OUTPUT/studio into CLOUD_INDEX so results_index.json stays complete"""
    _cloud_load_index()
    src = os.path.join(OUTPUT, "studio")
    if not os.path.isdir(src): return 0
    n = 0
    for dp, dirs, fs in os.walk(src):
        rel_dir = os.path.relpath(dp, src).replace("\\", "/")
        if rel_dir != "." and _JUNK_DIR_RE.search(rel_dir):
            dirs[:] = []
            continue
        for fn in fs:
            rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
            if _is_result_junk(rel) or rel in CLOUD_DELETED: continue
            k = _cloud_kind(fn)
            if not k: continue
            full = os.path.join(dp, fn)
            try: st = os.stat(full)
            except OSError: continue
            prev = CLOUD_INDEX.get(rel) or {}
            CLOUD_INDEX[rel] = {
                "size": st.st_size,
                "mtime": st.st_mtime,
                "kind": k,
                **({"id": prev["id"]} if prev.get("id") else {}),
            }
            n += 1
    _cloud_save_index()
    return n


def _cloud_stats() -> dict:
    """summary of lazy catalog state for Storage & import status"""
    idx = _cloud_load_index()
    studio_root = os.path.join(OUTPUT, "studio")
    local_n = cloud_only_n = cloud_only_b = local_b = 0
    local_rels: set[str] = set()
    if os.path.isdir(studio_root):
        for dp, dirs, fs in os.walk(studio_root):
            rel_dir = os.path.relpath(dp, studio_root).replace("\\", "/")
            if rel_dir != "." and _JUNK_DIR_RE.search(rel_dir):
                dirs[:] = []
                continue
            for fn in fs:
                rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
                if _is_result_junk(rel) or not _cloud_kind(fn): continue
                try: sz = os.path.getsize(os.path.join(dp, fn))
                except OSError: continue
                local_rels.add(rel); local_n += 1; local_b += sz
    for rel, meta in idx.items():
        if rel not in local_rels:
            cloud_only_n += 1
            cloud_only_b += int(meta.get("size") or 0)
    thumbs_n = 0
    if os.path.isdir(CLOUD_THUMB_DIR):
        for _, _, fs in os.walk(CLOUD_THUMB_DIR):
            thumbs_n += sum(1 for fn in fs if fn.endswith(".webp"))
    return {
        "mode": "lazy" if _cloud_lazy_on() else "full",
        "indexed": max(len(idx), local_n + cloud_only_n),
        "local": local_n,
        "local_bytes": local_b,
        "cloud_only": cloud_only_n,
        "cloud_bytes": cloud_only_b,
        "thumbs_cached": thumbs_n,
        "legacy_bundle_bytes": int(CLOUD_META.get("legacy_bundle_bytes") or 0),
        "fetched_count": int(CLOUD_META.get("fetched_count") or 0),
        "fetched_bytes": int(CLOUD_META.get("fetched_bytes") or 0),
        "recent_days": _cloud_recent_days(),
        "recent_mb": _cloud_recent_mb(),
        "downloading_all": bool(CLOUD_META.get("downloading_all")),
    }


def _read_drive_access_token() -> tuple[str, float]:
    """read Google Drive OAuth access_token + expiry epoch directly from rclone's PROTON_CONF (rclone handles refresh)"""
    import configparser
    if not os.path.isfile(PROTON_CONF): return "", 0.0
    cp = configparser.RawConfigParser()
    try: cp.read(PROTON_CONF)
    except Exception: return "", 0.0
    if not cp.has_section("proton") or cp.get("proton", "type", fallback="") != "drive": return "", 0.0
    raw = cp.get("proton", "token", fallback="").strip()
    if not raw: return "", 0.0
    try: tok = json.loads(raw)
    except ValueError: return "", 0.0
    at = str(tok.get("access_token") or "")
    exp = _parse_iso_mtime(str(tok.get("expiry") or ""))
    return at, exp


async def _drive_access_token(force_refresh: bool = False) -> str:
    """return a valid Google Drive Bearer token, letting rclone refresh PROTON_CONF when expired"""
    global _DRIVE_TOK_LOCK
    if not _gdrive_token(): return ""
    now = time.time()
    if not force_refresh and _DRIVE_TOK_CACHE["token"] and _DRIVE_TOK_CACHE["exp"] > now + 90:
        return _DRIVE_TOK_CACHE["token"]
    _DRIVE_TOK_LOCK = _DRIVE_TOK_LOCK or asyncio.Lock()
    async with _DRIVE_TOK_LOCK:
        now = time.time()
        if not force_refresh and _DRIVE_TOK_CACHE["token"] and _DRIVE_TOK_CACHE["exp"] > now + 90:
            return _DRIVE_TOK_CACHE["token"]
        await _proton_setup()
        tok, exp = _read_drive_access_token()
        if force_refresh or not tok or (exp and exp <= now + 90):
            await _rclone("about", "proton:", "--json", timeout=45)
            tok, exp = _read_drive_access_token()
        if tok:
            _DRIVE_TOK_CACHE.update(token=tok, exp=exp or (now + 1800))
        return tok


def _save_webp_bytes(raw: bytes, dst: str, max_w: int = 384) -> bool:
    import io
    from PIL import Image, ImageOps
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + f".{os.getpid()}.tmp.webp"
    try:
        im = Image.open(io.BytesIO(raw))
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA"); bg = Image.new("RGB", im.size, (24, 24, 27)); bg.paste(im, mask=im.split()[-1]); im = bg
        else:
            im = im.convert("RGB")
        im.thumbnail((max_w, max_w * 3), Image.LANCZOS)
        im.save(tmp, "WEBP", quality=74, method=4)
        os.replace(tmp, dst)
        return True
    except Exception:
        try: os.remove(tmp)
        except OSError: pass
        return False


async def _cloud_fetch_drive_thumb(rel: str, file_id: str) -> str | None:
    """grab Google Drive's pre-rendered ~25 KB thumbnail for any image OR video without downloading the full file"""
    global _CLOUD_THUMB_SEM
    if not file_id or not _gdrive_token(): return None
    dst = _cloud_thumb_path(rel)
    if not dst: return None
    if os.path.isfile(dst): return dst
    inflight = _CLOUD_THUMB_INFLIGHT.get(rel)
    if inflight is not None:
        return await asyncio.shield(inflight)
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()
    _CLOUD_THUMB_INFLIGHT[rel] = fut
    _CLOUD_THUMB_SEM = _CLOUD_THUMB_SEM or asyncio.Semaphore(12)
    try:
        async with _CLOUD_THUMB_SEM:
            if os.path.isfile(dst):
                fut.set_result(dst); return dst
            tok = await _drive_access_token()
            if not tok:
                fut.set_result(None); return None
            s = _http()
            meta_url = f"https://www.googleapis.com/drive/v3/files/{quote(file_id, safe='')}?fields=thumbnailLink&supportsAllDrives=true"
            tlink = ""
            for attempt in range(3):
                async with s.get(meta_url, headers={"Authorization": f"Bearer {tok}"}, timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status == 401 and attempt == 0:
                        tok = await _drive_access_token(force_refresh=True)
                        if not tok: break
                        continue
                    if r.status in (403, 429) and attempt < 2:
                        await asyncio.sleep(0.35 * (attempt + 1))
                        continue
                    if r.status == 200:
                        body = await r.json()
                        tlink = str(body.get("thumbnailLink") or "")
                    break
            if not tlink:
                fut.set_result(None); return None
            # Try original signed thumbnailLink first (drive-storage URLs often sign the exact =s220 suffix), then =s400
            hi_url = re.sub(r"=s\d+$", "=s400", tlink)
            urls_try = [tlink] + ([hi_url] if hi_url != tlink else [])
            raw = b""
            for u_try in urls_try:
                for hdrs in ({"Authorization": f"Bearer {tok}"}, {}):
                    try:
                        async with s.get(u_try, headers=hdrs, timeout=aiohttp.ClientTimeout(total=15)) as r2:
                            if r2.status == 200:
                                raw = await r2.read()
                                if raw: break
                    except Exception:
                        continue
                if raw: break
            ok = bool(raw) and await asyncio.to_thread(_save_webp_bytes, raw, dst, 384)
            res = dst if ok else None
            fut.set_result(res)
            return res
    except Exception:
        if not fut.done(): fut.set_result(None)
        return None
    finally:
        _CLOUD_THUMB_INFLIGHT.pop(rel, None)


async def _drive_direct_download(file_id: str, dst_tmp: str) -> bool:
    """direct Google Drive API v3 alt=media fetch (~0.4-0.9s vs ~15s for rclone path traversal subprocess)"""
    if not file_id or not _gdrive_token(): return False
    tok = await _drive_access_token()
    if not tok: return False
    s = _http()
    url = f"https://www.googleapis.com/drive/v3/files/{quote(file_id, safe='')}?alt=media&supportsAllDrives=true"
    for attempt in range(3):
        try:
            async with s.get(url, headers={"Authorization": f"Bearer {tok}"}, timeout=aiohttp.ClientTimeout(total=300)) as r:
                if r.status == 401 and attempt == 0:
                    tok = await _drive_access_token(force_refresh=True)
                    if not tok: return False
                    continue
                if r.status in (403, 429) and attempt < 2:
                    await asyncio.sleep(0.4 * (attempt + 1))
                    continue
                if r.status != 200:
                    return False
                with open(dst_tmp, "wb") as fh:
                    async for chunk in r.content.iter_chunked(1 << 18):
                        if chunk: fh.write(chunk)
                return os.path.isfile(dst_tmp) and os.path.getsize(dst_tmp) > 0
        except Exception:
            try: os.remove(dst_tmp)
            except OSError: pass
            if attempt >= 2: return False
            await asyncio.sleep(0.3)
    return False


async def _cloud_ensure_path(p: str) -> bool:
    """transparently materialize a missing output/studio file from cloud Drive on first demand, with per-file dedup.
    Uses direct Drive v3 alt=media (~0.4-0.9s) when file ID is known, with rclone copyto fallback."""
    global _CLOUD_FETCH_SEM
    if not p: return False
    if os.path.isfile(p): return True
    if not _proton_on(): return False
    rel, ent = _cloud_entry_for_path(p)
    if not rel or rel in CLOUD_DELETED or _is_result_junk(rel): return False
    # allow fetching indexed files, or unindexed files when index hasn't finished bootstrapping yet
    if ent is None and CLOUD_META.get("at", 0) > 0: return False
    inflight = _CLOUD_INFLIGHT.get(rel)
    if inflight is not None:
        return await asyncio.shield(inflight)
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()
    _CLOUD_INFLIGHT[rel] = fut
    _CLOUD_FETCH_SEM = _CLOUD_FETCH_SEM or asyncio.Semaphore(8)
    tmp = f"{p}.h3fetch.{uuid.uuid4().hex[:8]}"
    try:
        async with _CLOUD_FETCH_SEM:
            if os.path.isfile(p):
                fut.set_result(True); return True
            await _proton_setup()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            ok = False
            fid = str((ent or {}).get("id") or "")
            if fid and _gdrive_token():
                ok = await _drive_direct_download(fid, tmp)
            if not ok:
                folder_ = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
                rc, _ = await _rclone("copyto", f"proton:{folder_}/results/{rel}", tmp, "--retries", "2", "--low-level-retries", "6", timeout=600)
                ok = (rc == 0 and os.path.isfile(tmp))
            if ok and os.path.isfile(tmp):
                mt = float((ent or {}).get("mtime") or 0)
                if mt > 0:
                    try: os.utime(tmp, (mt, mt))
                    except OSError: pass
                sz = os.path.getsize(tmp)
                os.replace(tmp, p)
                CLOUD_META["fetched_count"] = int(CLOUD_META.get("fetched_count") or 0) + 1
                CLOUD_META["fetched_bytes"] = int(CLOUD_META.get("fetched_bytes") or 0) + sz
                fut.set_result(True)
                return True
            try: os.remove(tmp)
            except OSError: pass
            fut.set_result(False)
            return False
    except Exception as e:  # noqa: BLE001
        print(f"!! on-demand fetch {rel}:", _redact(str(e))[:200], flush=True)
        try: os.remove(tmp)
        except OSError: pass
        if not fut.done(): fut.set_result(False)
        return False
    finally:
        _CLOUD_INFLIGHT.pop(rel, None)


async def _cloud_ensure_ref(ref: dict) -> str | None:
    if not isinstance(ref, dict) or not ref.get("filename"): return None
    try: p = _file_of(ref)
    except web.HTTPException: return None
    if os.path.isfile(p): return p
    if ref.get("type", "output") == "output" and await _cloud_ensure_path(p):
        return p
    return p if os.path.isfile(p) else None


async def _cloud_ensure_many(paths: list[str]) -> None:
    need = [p for p in dict.fromkeys(paths) if p and not os.path.isfile(p)]
    if need:
        await asyncio.gather(*(_cloud_ensure_path(p) for p in need))


class _CountingReader:
    def __init__(self, raw, on_bytes=None):
        self._raw = raw
        self._on = on_bytes
        self.got = 0
        self._last = 0

    def read(self, n: int = -1) -> bytes:
        b = self._raw.read(n)
        if b:
            self.got += len(b)
            if self._on and self.got - self._last >= 262144:
                self._last = self.got
                self._on(self.got)
        return b


def _stream_unpack_tar(remote_path: str, dest: str, on_bytes=None, on_file=None, skip_existing: bool = True,
                       skip_junk: bool = False, timeout: int = 3600) -> tuple[int, int, str]:
    """stream `rclone cat <remote_path>` directly into tarfile without buffering the archive on disk"""
    os.makedirs(dest, exist_ok=True)
    root = os.path.realpath(dest)
    proc = subprocess.Popen(
        ["rclone", "--config", PROTON_CONF, "cat", remote_path, "--retries", "3"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    n = 0
    err_msg = ""
    reader = _CountingReader(proc.stdout, on_bytes=on_bytes)
    try:
        with tarfile.open(fileobj=reader, mode="r|*") as tf:
            for m in tf:
                if not m.isfile(): continue
                rel = os.path.normpath(m.name.lstrip("/\\"))
                if rel in ("", ".") or rel.startswith("..") or os.path.isabs(rel): continue
                if skip_junk and _is_result_junk(rel): continue
                target = os.path.realpath(os.path.join(root, rel))
                if target != root and not target.startswith(root + os.sep): continue
                n += 1
                if skip_existing and os.path.exists(target):
                    if on_file and n % 25 == 0: on_file(n)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                fsrc = tf.extractfile(m)
                if fsrc is None: continue
                tmp = target + ".h3part"
                try:
                    with open(tmp, "wb") as fdst:
                        shutil.copyfileobj(fsrc, fdst, 1024 * 1024)
                    if m.mtime:
                        try: os.utime(tmp, (m.mtime, m.mtime))
                        except OSError: pass
                    os.replace(tmp, target)
                except OSError:
                    try: os.remove(tmp)
                    except OSError: pass
                if on_file and n % 25 == 0: on_file(n)
    except Exception as e:  # noqa: BLE001
        err_msg = str(e)[:200]
        try: proc.kill()
        except OSError: pass
    finally:
        try:
            if proc.stdout: proc.stdout.close()
        except OSError: pass
        try:
            _, stderr_b = proc.communicate(timeout=30)
            if not err_msg and stderr_b: err_msg = stderr_b.decode(errors="ignore")[-250:]
        except subprocess.TimeoutExpired:
            proc.kill()
        if on_bytes: on_bytes(reader.got)
        if on_file: on_file(n)
    return proc.returncode or 0, n, err_msg


def _pack_results_tar(src: str, tar_path: str) -> int:
    """pack non-junk studio results into one uncompressed .tar (pictures first, newest first)"""
    items: list[tuple[int, float, str, str]] = []
    for root, dirs, files in os.walk(src):
        rel_dir = os.path.relpath(root, src).replace("\\", "/")
        if rel_dir != "." and _JUNK_DIR_RE.search(rel_dir):
            dirs[:] = []
            continue
        for fn in files:
            rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
            if _is_result_junk(rel): continue
            full = os.path.join(root, fn)
            try: mt = os.path.getmtime(full)
            except OSError: continue
            is_pic = 0 if fn.lower().endswith(_PIC_EXTS) else 1
            items.append((is_pic, -mt, rel, full))
    items.sort()
    n = 0
    with tarfile.open(tar_path, "w") as tf:
        for _, _, rel, full in items:
            try:
                tf.add(full, arcname=rel, recursive=False)
                n += 1
            except OSError:
                continue
    return n


def _pack_thumbs_tar(thumb_root: str, tar_path: str) -> int:
    """pack cached 384px WebP thumbnails into a tiny uncompressed .tar (newest first)"""
    if not os.path.isdir(thumb_root): return 0
    items: list[tuple[float, str, str]] = []
    for dp, _, fs in os.walk(thumb_root):
        for fn in fs:
            if not fn.endswith(".webp") or ".tmp." in fn: continue
            full = os.path.join(dp, fn)
            try: mt = os.path.getmtime(full)
            except OSError: continue
            rel = os.path.relpath(full, thumb_root).replace("\\", "/")
            items.append((-mt, rel, full))
    items.sort()
    n = 0
    with tarfile.open(tar_path, "w") as tf:
        for _, rel, full in items:
            try:
                tf.add(full, arcname=rel, recursive=False)
                n += 1
            except OSError:
                continue
    return n


def _pack_recent_tar(src: str, tar_path: str, days: float, max_mb: int) -> int:
    """pack newest pictures from the last `days` (capped at `max_mb` MB, skipping junk & videos) for instant hybrid boot"""
    if days <= 0 or max_mb <= 0 or not os.path.isdir(src): return 0
    cutoff = time.time() - days * 86400.0
    cap_b = max_mb * (1 << 20)
    items: list[tuple[float, int, str, str]] = []
    for root, dirs, files in os.walk(src):
        rel_dir = os.path.relpath(root, src).replace("\\", "/")
        if rel_dir != "." and _JUNK_DIR_RE.search(rel_dir):
            dirs[:] = []
            continue
        for fn in files:
            if not fn.lower().endswith(_IMG_EXTS): continue
            rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
            if _is_result_junk(rel): continue
            full = os.path.join(root, fn)
            try: st = os.stat(full)
            except OSError: continue
            if st.st_mtime >= cutoff:
                items.append((-st.st_mtime, st.st_size, rel, full))
    items.sort()
    n = used = 0
    with tarfile.open(tar_path, "w") as tf:
        for _, sz, rel, full in items:
            if used > 0 and used + sz > cap_b: break
            try:
                tf.add(full, arcname=rel, recursive=False)
                used += sz; n += 1
            except OSError:
                continue
    return n


def _build_missing_cloud_thumbs(src: str, limit: int = 800) -> int:
    """generate 384px WebP previews into CLOUD_THUMB_DIR for local non-junk studio outputs that don't have one yet"""
    from concurrent.futures import ThreadPoolExecutor
    if not os.path.isdir(src): return 0
    todo: list[tuple[str, str]] = []
    for dp, dirs, fs in os.walk(src):
        rel_dir = os.path.relpath(dp, src).replace("\\", "/")
        if rel_dir != "." and _JUNK_DIR_RE.search(rel_dir):
            dirs[:] = []
            continue
        for fn in fs:
            rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
            if _is_result_junk(rel) or not _cloud_kind(fn): continue
            dst = _cloud_thumb_path(rel)
            if not dst or os.path.isfile(dst): continue
            todo.append((os.path.join(dp, fn), dst))
            if len(todo) >= limit: break
        if len(todo) >= limit: break
    if not todo: return 0
    def one(pair: tuple[str, str]) -> int:
        try: return 1 if _make_thumb(pair[0], pair[1], 384) else 0
        except Exception: return 0
    workers = max(2, min(6, (os.cpu_count() or 4) // 2))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return sum(ex.map(one, todo))


def _unpack_results_tar(tar_path: str, dest: str, on_file=None) -> int:
    """safely unpack results.tar into dest without overwriting existing files; preserves mtimes"""
    os.makedirs(dest, exist_ok=True)
    root = os.path.realpath(dest)
    n = 0
    with tarfile.open(tar_path, "r:*") as tf:
        for m in tf:
            if not m.isfile(): continue
            rel = os.path.normpath(m.name.lstrip("/\\"))
            if rel in ("", ".") or rel.startswith("..") or os.path.isabs(rel): continue
            target = os.path.realpath(os.path.join(root, rel))
            if target != root and not target.startswith(root + os.sep): continue
            n += 1
            if os.path.exists(target):
                if on_file and n % 25 == 0: on_file(n)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            fsrc = tf.extractfile(m)
            if fsrc is None: continue
            tmp = target + ".h3part"
            try:
                with fsrc, open(tmp, "wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst, 1024 * 1024)
                if m.mtime:
                    try: os.utime(tmp, (m.mtime, m.mtime))
                    except OSError: pass
                os.replace(tmp, target)
            except OSError:
                try: os.remove(tmp)
                except OSError: pass
            if on_file and n % 25 == 0: on_file(n)
    if on_file: on_file(n)
    return n


async def _update_lazy_bundles(folder: str, force: bool = False) -> dict:
    """sync lightweight results_index.json (~300 KB) + thumbs.tar (~50-150 MB) + recent.tar (<=250 MB) instead of 28 GB results.tar"""
    src = os.path.join(OUTPUT, "studio")
    built = await asyncio.to_thread(_build_missing_cloud_thumbs, src)
    await asyncio.to_thread(_cloud_merge_local_into_index)
    out = {"built_thumbs": built, "indexed": len(CLOUD_INDEX), "thumbs_uploaded": 0, "recent_uploaded": 0}
    os.makedirs(WORK, exist_ok=True)
    # 1) results_index.json (always fast, ~300 KB)
    if os.path.isfile(CLOUD_INDEX_FILE):
        rc_i, _ = await _rclone("copyto", CLOUD_INDEX_FILE, f"proton:{folder}/results_index.json", "--retries", "2", timeout=180)
        if rc_i == 0:
            print(f"lazy catalog: uploaded results_index.json ({len(CLOUD_INDEX)} items)", flush=True)
    # check which lazy bundles already exist on Drive
    rc_ls, ls_out = await _rclone("lsjson", f"proton:{folder}", "--files-only", timeout=60)
    try: rfiles = {str(f.get("Name") or ""): int(f.get("Size") or 0) for f in (json.loads(ls_out[ls_out.index("["): ls_out.rindex("]") + 1]) if rc_ls == 0 and "[" in ls_out else []) if not f.get("IsDir")}
    except ValueError: rfiles = {}
    if rfiles.get("results.tar"): CLOUD_META["legacy_bundle_bytes"] = rfiles["results.tar"]
    # 2) thumbs.tar (~50-150 MB)
    def count_thumbs():
        if not os.path.isdir(CLOUD_THUMB_DIR): return 0
        return sum(1 for _, _, fs in os.walk(CLOUD_THUMB_DIR) for fn in fs if fn.endswith(".webp"))
    tn = await asyncio.to_thread(count_thumbs)
    need_thumbs = tn > 0 and (force or not rfiles.get("thumbs.tar") or (tn - RESULTS_BUNDLE.get("thumbs", 0)) >= 15)
    chunk_args = _drive_chunk_args()
    if need_thumbs:
        tmp_th = os.path.join(WORK, f"thumbs-bundle-{uuid.uuid4().hex[:8]}.tar")
        try:
            packed = await asyncio.to_thread(_pack_thumbs_tar, CLOUD_THUMB_DIR, tmp_th)
            if packed > 0:
                rc_t, _ = await _rclone("copyto", tmp_th, f"proton:{folder}/thumbs.tar", *chunk_args, "--retries", "2", timeout=300)
                if rc_t == 0:
                    RESULTS_BUNDLE["thumbs"] = packed
                    out["thumbs_uploaded"] = packed
                    print(f"lazy catalog: uploaded thumbs.tar ({packed} thumbs, {os.path.getsize(tmp_th) // (1<<20)} MB)", flush=True)
        finally:
            try: os.remove(tmp_th)
            except OSError: pass
    # 3) recent.tar (last N days pictures, capped at M MB)
    rdays, rmb = _cloud_recent_days(), _cloud_recent_mb()
    if rdays > 0 and rmb > 0 and os.path.isdir(src):
        tmp_rec = os.path.join(WORK, f"recent-bundle-{uuid.uuid4().hex[:8]}.tar")
        try:
            rpacked = await asyncio.to_thread(_pack_recent_tar, src, tmp_rec, rdays, rmb)
            need_rec = rpacked > 0 and (force or not rfiles.get("recent.tar") or abs(rpacked - RESULTS_BUNDLE.get("recent", 0)) >= 5)
            if need_rec:
                rc_r, _ = await _rclone("copyto", tmp_rec, f"proton:{folder}/recent.tar", *chunk_args, "--retries", "2", timeout=300)
                if rc_r == 0:
                    RESULTS_BUNDLE["recent"] = rpacked
                    out["recent_uploaded"] = rpacked
                    print(f"lazy catalog: uploaded recent.tar ({rpacked} pics, {os.path.getsize(tmp_rec) // (1<<20)} MB)", flush=True)
        finally:
            try: os.remove(tmp_rec)
            except OSError: pass
    RESULTS_BUNDLE["at"] = time.time()
    return out


async def _update_results_bundle(folder: str, force: bool = False) -> None:
    """keep cloud fast-restore bundles up to date. In Lazy Mode (default), uploads tiny index+thumbs+recent instead of 28 GB results.tar."""
    if RESULTS_BUNDLE["running"] or not _proton_on() or os.environ.get("PROTON_BUNDLE", "1") == "0": return
    if any(v.get("source") == "proton" and v.get("results") in ("copying", "failed") for v in IMPORTS.values()): return
    RESULTS_BUNDLE["running"] = True
    tmp_tar = os.path.join(WORK, f"results-bundle-{uuid.uuid4().hex[:8]}.tar")
    try:
        if _cloud_lazy_on():
            await _update_lazy_bundles(folder, force=force)
            return
        src = os.path.join(OUTPUT, "studio")
        if not os.path.isdir(src): return
        def scan():
            cnt, total_b = 0, 0
            for r, dirs, fs in os.walk(src):
                rel_dir = os.path.relpath(r, src).replace("\\", "/")
                if rel_dir != "." and _JUNK_DIR_RE.search(rel_dir):
                    dirs[:] = []
                    continue
                for fn in fs:
                    rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
                    if _is_result_junk(rel): continue
                    try: total_b += os.path.getsize(os.path.join(r, fn)); cnt += 1
                    except OSError: pass
            return cnt, total_b
        local_n, local_b = await asyncio.to_thread(scan)
        if local_n < 30: return
        has_remote = RESULTS_BUNDLE["count"] > 0
        if not has_remote:
            rc, out = await _rclone("lsjson", f"proton:{folder}", "--files-only", "--include", "results.tar", timeout=60)
            try: files = json.loads(out[out.index("["): out.rindex("]") + 1]) if rc == 0 and "[" in out else []
            except ValueError: files = []
            has_remote = any((f.get("Size") or 0) > 0 for f in files)
        gap = local_n - RESULTS_BUNDLE["count"]
        need = (not has_remote) or (gap >= (20 if force else 50))
        if not need: return
        free_b = shutil.disk_usage(WORK).free
        if free_b < local_b + 3_000_000_000:
            print(f"results bundle: skipped (need {local_b // (1<<20)} MB + 3 GB free, have {free_b // (1<<20)} MB)", flush=True)
            return
        os.makedirs(WORK, exist_ok=True)
        packed = await asyncio.to_thread(_pack_results_tar, src, tmp_tar)
        if packed < 30: return
        rc, out = await _rclone("copyto", tmp_tar, f"proton:{folder}/results.tar", "--retries", "2", timeout=3600)
        if rc == 0:
            RESULTS_BUNDLE.update(count=packed, at=time.time())
            print(f"results bundle: uploaded {packed} files ({os.path.getsize(tmp_tar) // (1<<20)} MB)", flush=True)
        else:
            print("!! results bundle upload failed (loose files are still safe):", _redact(out)[-200:], flush=True)
    except Exception as e:  # noqa: BLE001
        print("!! results bundle:", _redact(str(e))[:200], flush=True)
    finally:
        RESULTS_BUNDLE["running"] = False
        try: os.remove(tmp_tar)
        except OSError: pass


async def _cloud_download_all(folder: str) -> None:
    """explicit Storage → Download all locally escape hatch: pulls every non-junk result onto this rental's disk"""
    if CLOUD_META.get("downloading_all") or not _proton_on(): return
    CLOUD_META["downloading_all"] = True
    iid = uuid.uuid4().hex[:12]
    dest = os.path.join(OUTPUT, "studio")
    os.makedirs(dest, exist_ok=True)
    st0 = _cloud_stats()
    it = {"path": "", "size": 0, "got": 0, "state": "done", "done": 0, "total": 0, "name": "Full local copy",
          "source": "proton", "at": time.time(), "results": "copying", "res_mode": "full",
          "res_total": st0["indexed"], "res_have": st0["local"], "res_start": st0["local"], "res_at": time.time(),
          "res_own": bool(DRIVE_HOW.get("own")) if _gdrive_token() else None}
    IMPORTS[iid] = it
    try:
        await _proton_setup()
        count = lambda: sum(len(f) for _, _, f in os.walk(dest)) if os.path.isdir(dest) else 0
        async def tick():
            while it.get("results") == "copying":
                it["res_have"] = min(it.get("res_total") or 10**9, await asyncio.to_thread(count))
                await asyncio.sleep(5)
        ticker = asyncio.get_running_loop().create_task(tick())
        fast = ["--drive-pacer-min-sleep", "10ms", "--drive-pacer-burst", "200"] if it["res_own"] else []
        common = ["--ignore-existing", "--transfers", "48", "--checkers", "48", "--fast-list", "--order-by", "modtime,descending",
                  "--retries", "3", "--low-level-retries", "20", *_RCLONE_JUNK_EXCLUDES, *fast]
        pics = [x for e in ("png", "jpg", "jpeg", "webp", "json", "txt") for x in ("--include", f"*.{e}")]
        rc, out = await _rclone("copy", f"proton:{folder}/results", dest, *common, *pics, timeout=4 * 3600)
        rc2, out2 = await _rclone("copy", f"proton:{folder}/results", dest, *common, timeout=4 * 3600)
        if rc == 0: rc, out = rc2, out2
        it["res_have"] = min(it.get("res_total") or 10**9, await asyncio.to_thread(count))
        it["results"] = "done" if rc == 0 or "not found" in out.lower() else "failed"
        ticker.cancel()
        _CAT["at"] = 0.0
    except Exception as e:  # noqa: BLE001
        it["results"] = "failed"
        print("!! download all results:", _redact(str(e))[:200], flush=True)
    finally:
        CLOUD_META["downloading_all"] = False


async def _proton_restore_lazy(folder: str, dest: str, it: dict) -> None:
    """~100x faster boot restore: loads cloud catalog index (~300 KB) + streams thumbs.tar (~50-150 MB) + optional
    recent.tar (last 3 days pictures, <=250 MB). Everything older stays in the cloud until clicked."""
    os.makedirs(dest, exist_ok=True)
    os.makedirs(CLOUD_THUMB_DIR, exist_ok=True)
    it.update(results="copying", res_mode="lazy", res_bundle="indexing", res_bundle_got=0, res_bundle_size=0,
              res_own=bool(DRIVE_HOW.get("own")) if _gdrive_token() else None, res_at=time.time())
    # 1) inspect top-level folder once to see which bundles exist
    rc_top, ls_top = await _rclone("lsjson", f"proton:{folder}", "--files-only", timeout=60)
    try: top_files = {str(f.get("Name") or ""): int(f.get("Size") or 0) for f in (json.loads(ls_top[ls_top.index("["): ls_top.rindex("]") + 1]) if rc_top == 0 and "[" in ls_top else []) if not f.get("IsDir")}
    except ValueError: top_files = {}
    has_idx = bool(top_files.get("results_index.json"))
    thumbs_sz = int(top_files.get("thumbs.tar") or 0)
    recent_sz = int(top_files.get("recent.tar") or 0)
    CLOUD_META["legacy_bundle_bytes"] = int(top_files.get("results.tar") or 0)

    # 2) if results_index.json exists, load it first (<1 s) so Catalog shows up immediately
    if has_idx:
        rc_i, txt_i = await _rclone("cat", f"proton:{folder}/results_index.json", timeout=120)
        if rc_i == 0 and "{" in txt_i:
            try:
                raw_i = json.loads(txt_i[txt_i.index("{"): txt_i.rindex("}") + 1])
                if isinstance(raw_i, dict) and isinstance(raw_i.get("items"), dict):
                    _cloud_load_index()
                    for rel, meta in raw_i["items"].items():
                        if isinstance(rel, str) and isinstance(meta, dict) and not _is_result_junk(rel) and rel not in CLOUD_DELETED:
                            k = meta.get("kind") or _cloud_kind(rel)
                            if k:
                                CLOUD_INDEX[rel] = {
                                    "size": int(meta.get("size") or 0),
                                    "mtime": float(meta.get("mtime") or 0),
                                    "kind": k,
                                    **({"id": str(meta["id"])} if meta.get("id") else {}),
                                }
                    _cloud_save_index()
                    _CAT["at"] = 0.0
                    it["res_total"] = len(CLOUD_INDEX)
            except ValueError:
                pass

    # 3) overlap fresh `lsjson -R --fast-list` (catches any newer loose files + Drive IDs for instant ~25 KB thumbs)
    #    with streaming `thumbs.tar` directly into CLOUD_THUMB_DIR (zero temp file!)
    async def refresh_ls():
        rc_l, out_l = await _rclone("lsjson", "-R", "--fast-list", "--files-only", f"proton:{folder}/results", timeout=300)
        if rc_l == 0 and "[" in out_l:
            try:
                files = json.loads(out_l[out_l.index("["): out_l.rindex("]") + 1])
                await asyncio.to_thread(_cloud_merge_lsjson, files)
            except ValueError:
                pass

    async def stream_thumbs():
        if thumbs_sz <= 0: return 0
        it.update(res_bundle="thumbs", res_bundle_size=thumbs_sz, res_bundle_got=0)
        rc_t, tn, _ = await asyncio.to_thread(
            _stream_unpack_tar, f"proton:{folder}/thumbs.tar", CLOUD_THUMB_DIR,
            lambda b: it.update(res_bundle_got=min(thumbs_sz, b)),
            lambda n: it.update(res_thumbs=n),
            True, False, 1200,
        )
        if rc_t == 0 and tn > 0:
            RESULTS_BUNDLE["thumbs"] = tn
            CLOUD_META["thumbs_have"] = tn
        return tn

    if has_idx and len(CLOUD_INDEX) > 0:
        # Index is already loaded (<1 s): stream thumbs immediately and refresh lsjson quietly in the background (~10x faster boot!)
        await stream_thumbs()
        _spawn(refresh_ls())
    else:
        await asyncio.gather(refresh_ls(), stream_thumbs())
    it["res_total"] = len(CLOUD_INDEX)

    # 4) optional hybrid recent restore: stream last N days of pictures (<=250 MB) so active work is already local
    rdays, rmb = _cloud_recent_days(), _cloud_recent_mb()
    if rdays > 0 and rmb > 0:
        if recent_sz > 0:
            it.update(res_bundle="recent", res_bundle_size=recent_sz, res_bundle_got=0)
            rc_r, rn, _ = await asyncio.to_thread(
                _stream_unpack_tar, f"proton:{folder}/recent.tar", dest,
                lambda b: it.update(res_bundle_got=min(recent_sz, b)),
                lambda n: it.update(res_have=n),
                True, True, 1200,
            )
            if rc_r == 0:
                RESULTS_BUNDLE["recent"] = rn
                CLOUD_META["recent_have"] = rn
        else:
            # first boot before recent.tar exists: pull only the newest <=40 recent pictures (capped at 150 MB), skipping 28 GB of history
            cutoff = time.time() - rdays * 86400.0
            cap_b = min(rmb, 150) * (1 << 20)
            picks: list[tuple[float, int, str]] = []
            for rel, meta in CLOUD_INDEX.items():
                if meta.get("kind") != "image": continue
                if float(meta.get("mtime") or 0) >= cutoff and not os.path.isfile(os.path.join(dest, rel)):
                    picks.append((-float(meta.get("mtime") or 0), int(meta.get("size") or 0), rel))
            picks.sort()
            want_rels: list[str] = []
            used_b = 0
            for _, sz, rel in picks[:40]:
                if used_b > 0 and used_b + sz > cap_b: break
                want_rels.append(rel); used_b += sz
            if want_rels:
                it.update(res_bundle="recent", res_bundle_size=used_b, res_bundle_got=0)
                lst = os.path.join(WORK, f".recent-{uuid.uuid4().hex[:8]}.txt")
                os.makedirs(WORK, exist_ok=True)
                try:
                    with open(lst, "w") as fh: fh.write("\n".join(want_rels))
                    fast = ["--drive-pacer-min-sleep", "10ms", "--drive-pacer-burst", "200"] if it.get("res_own") else []
                    await _rclone("copy", f"proton:{folder}/results", dest, "--files-from-raw", lst,
                                  "--ignore-existing", "--transfers", "16", "--checkers", "16", "--retries", "2", *fast, timeout=600)
                finally:
                    try: os.remove(lst)
                    except OSError: pass

    st = await asyncio.to_thread(_cloud_stats)
    it.update(res_bundle="", res_bundle_got=0, res_bundle_size=0, results="done",
              res_total=st["indexed"], res_have=st["local"], res_cloud=st["cloud_only"],
              res_saved_bytes=st["cloud_bytes"], res_thumbs=st["thumbs_cached"])
    _CAT["at"] = 0.0
    print(f"lazy catalog ready: {st['indexed']} indexed ({st['local']} local, {st['cloud_only']} on-demand, {st['thumbs_cached']} thumbs, saved {st['cloud_bytes'] // (1<<20)} MB disk)", flush=True)
    # first-time bootstrap: upload results_index.json immediately in the background so next boot starts in <1 s
    if not has_idx and CLOUD_INDEX:
        async def _push_first_index():
            try:
                await _rclone("copyto", CLOUD_INDEX_FILE, f"proton:{folder}/results_index.json", "--retries", "2", timeout=180)
                if thumbs_sz == 0 and st["local"] > 0:
                    await _update_results_bundle(folder, force=False)
            except Exception:
                pass
        _spawn(_push_first_index())


async def _proton_restore(force: bool = False):
    """a fresh rental (no characters yet) brings back your newest export from Proton Drive by itself — characters, chats,
    presets, settings — then restores the Catalog in seconds via Lazy Mode (tiny index + WebP thumbs + recent stream,
    full-res files fetched transparently on demand). PROTON_RESTORE=0 turns it off; PROTON_LAZY=0 pulls all files upfront."""
    try:
        if not _proton_on() or os.environ.get("PROTON_RESTORE", "1") == "0": return
        try: have = json.load(open(CHAR_FILE))
        except (OSError, ValueError): have = []
        # a machine that already has work only takes the cloud copy when it holds a newer change (checked below)
        folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
        iid = uuid.uuid4().hex[:12]
        os.makedirs(IMPORT_DIR, exist_ok=True)
        it = {"path": os.path.join(IMPORT_DIR, iid + ".zip"), "size": 0, "got": 0, "state": "finding", "done": 0, "total": 0,
              "name": "", "source": "proton", "at": time.time()}
        IMPORTS[iid] = it
        await _proton_setup()
        # your exports live in "<folder>/exports" (where rentals put them); only scan fallback folders when empty
        found, errs = [], []
        for where in (f"{folder}/exports", "Exports", "exports", folder):
            rc, out = await _rclone("lsjson", f"proton:{where}", "--files-only", timeout=240)
            try: files = json.loads(out[out.index("["): out.rindex("]") + 1]) if rc == 0 else None
            except ValueError: files = None
            if files is None:
                if "not found" not in out.lower() and "directory not found" not in out.lower(): _drive_signin_bad(out); errs.append(_redact(out)[-200:])
                continue
            found += [{**f, "Where": where} for f in files if not f.get("IsDir") and str(f.get("Name", "")).lower().endswith(".zip") and (f.get("Size") or 0) > 0]
            if found and where == f"{folder}/exports":
                break
        if not found:
            # a NEW drive with nothing yet: your old "H3 Studio" folder, shared with this account, is copied over first
            it.update(state="finding", error="")
            moved = await _migrate_shared(folder, lambda t: it.update(name=t))
            if moved:
                rc, out = await _rclone("lsjson", f"proton:{folder}/exports", timeout=240)
                try: files = json.loads(out[out.index("["): out.rindex("]") + 1]) if rc == 0 else []
                except ValueError: files = []
                found = [{**f, "Where": f"{folder}/exports"} for f in files if not f.get("IsDir") and str(f.get("Name", "")).lower().endswith(".zip") and (f.get("Size") or 0) > 0]
        if not found:
            it.update(state="error" if errs else "none", error=(f"Couldn't look in {_cloud()}: " + errs[0]) if errs else f"No exports in {_cloud()} yet"); return
        # newest = the date in the name (h3-…-2026-10-10.zip, the day it was made — an upload from your PC changes the
        # file's own time), then the file's time
        newest = max(found, key=_export_when)
        cloud_t = _export_time(newest)
        if have and not force and cloud_t <= last_change() + 1:
            # this machine already has the newest work: say so (the card stops looking) — Import brings in a .zip anyway
            _cloud_load_index()
            it.update(state="none", name=newest["Name"], error="This rental already has your newest backup"); return
        it.update(name=newest["Name"], size=int(newest.get("Size") or 0), state="fetching", at=time.time())
        job = asyncio.create_task(_rclone("copyto", f"proton:{newest['Where']}/{newest['Name']}", it["path"], "--retries", "3", timeout=3600))
        import glob as _glob
        while not job.done():
            await asyncio.sleep(1.5)
            sizes = [os.path.getsize(f) for f in _glob.glob(it["path"] + "*") if os.path.isfile(f)]
            if sizes: it["got"] = max(sizes); it["at"] = time.time()
        rc, out = job.result()
        if rc != 0 or not os.path.isfile(it["path"]):
            it.update(state="error", error=f"Couldn't get the export from {_cloud()}: " + _redact(out)[-300:]); return
        it.update(got=it["size"], state="unpacking")
        MAIN_LOOP[:] = [asyncio.get_running_loop()]
        await asyncio.get_running_loop().run_in_executor(None, _import_run, it)
        if it["state"] == "done":
            # what's here now is that copy: same change time, and nothing to upload until you change something
            set_last_change(max(cloud_t, 0) or time.time()); PROTON["sent_change"] = last_change()
            # Restore incrementally synced kept/ reference photos (compatible with both split state .zips and legacy full .zips)
            os.makedirs(KEPT, exist_ok=True)
            fast_k = ["--drive-pacer-min-sleep", "10ms", "--drive-pacer-burst", "200"] if DRIVE_HOW.get("own") else []
            for _attempt in range(2):
                rc_k, out_k = await _rclone(
                    "copy", f"proton:{folder}/kept", KEPT,
                    "--transfers", "24", "--checkers", "24", "--fast-list",
                    "--retries", "3", "--low-level-retries", "8", *fast_k, timeout=600,
                )
                if rc_k == 0:
                    PROTON["kept_synced"] = True
                    print(f"kept/: restored from {_cloud()}", flush=True)
                    break
                if "not found" in out_k.lower() or "directory not found" in out_k.lower():
                    # Legacy backup before kept/ split existed — pictures were unpacked from the export .zip above
                    break
                if _attempt == 0:
                    await asyncio.sleep(5)
                else:
                    print("!! Proton restore kept/:", _redact(out_k)[:240], flush=True)
        if it["state"] == "done":
            dest = os.path.join(OUTPUT, "studio")
            if _cloud_lazy_on():
                await _proton_restore_lazy(folder, dest, it)
                return
            # legacy full-restore opt-out (PROTON_LAZY=0): stream-unpack results.tar directly (zero double disk) + delta sync
            it["results"] = "copying"; it["res_mode"] = "full"
            rc0, sz = await _rclone("size", f"proton:{folder}/results", "--json", "--fast-list", timeout=600)
            try: it["res_total"] = int(json.loads(sz[sz.index("{"): sz.rindex("}") + 1]).get("count") or 0)
            except ValueError: it["res_total"] = 0
            count = lambda: sum(len(f) for _, _, f in os.walk(dest)) if os.path.isdir(dest) else 0
            async def tick():
                while it.get("results") == "copying":
                    it["res_have"] = min(it.get("res_total") or 10**9, await asyncio.to_thread(count))
                    await asyncio.sleep(10)
            ticker = asyncio.get_running_loop().create_task(tick())
            it["res_start"] = await asyncio.to_thread(count); it["res_at"] = time.time()
            it["res_own"] = bool(DRIVE_HOW.get("own")) if _gdrive_token() else None
            bundle_n = 0
            if os.environ.get("PROTON_BUNDLE", "1") != "0":
                rc_b, ls_b = await _rclone("lsjson", f"proton:{folder}", "--files-only", "--include", "results.tar", timeout=60)
                try: bfiles = json.loads(ls_b[ls_b.index("["): ls_b.rindex("]") + 1]) if rc_b == 0 and "[" in ls_b else []
                except ValueError: bfiles = []
                bsize = int((bfiles[0].get("Size") or 0)) if bfiles else 0
                os.makedirs(dest, exist_ok=True)
                if bsize > 0 and shutil.disk_usage(dest).free > bsize + 2_000_000_000:
                    try:
                        it.update(res_bundle="downloading", res_bundle_size=bsize, res_bundle_got=0)
                        rc_dl, bundle_n, _ = await asyncio.to_thread(
                            _stream_unpack_tar, f"proton:{folder}/results.tar", dest,
                            lambda b: it.update(res_bundle_got=min(bsize, b)),
                            lambda n: it.update(res_have=min(it.get("res_total") or 10**9, n)),
                            True, True, 3600,
                        )
                        if rc_dl == 0 and bundle_n > 0:
                            RESULTS_BUNDLE.update(count=bundle_n, at=time.time())
                    except Exception as e:  # noqa: BLE001
                        print("!! results bundle restore (falling back to per-file copy):", _redact(str(e))[:200], flush=True)
                    finally:
                        it["res_bundle"] = ""
                    it["res_have"] = min(it.get("res_total") or 10**9, await asyncio.to_thread(count))
                    it["res_start"] = it["res_have"]; it["res_at"] = time.time()
            fast = ["--drive-pacer-min-sleep", "10ms", "--drive-pacer-burst", "200"] if it["res_own"] else []
            common = ["--ignore-existing", "--transfers", "48", "--checkers", "48", "--fast-list", "--order-by", "modtime,descending",
                      "--retries", "3", "--low-level-retries", "20", *_RCLONE_JUNK_EXCLUDES, *fast]
            pics = [x for e in ("png", "jpg", "jpeg", "webp", "json", "txt") for x in ("--include", f"*.{e}")]
            rc, out = await _rclone("copy", f"proton:{folder}/results", dest, *common, *pics, timeout=4 * 3600)
            rc2, out2 = await _rclone("copy", f"proton:{folder}/results", dest, *common, timeout=4 * 3600)
            if rc == 0: rc, out = rc2, out2
            it["res_have"] = min(it.get("res_total") or 10**9, await asyncio.to_thread(count))
            it["results"] = "done" if rc == 0 or "not found" in out.lower() else "failed"  # no results folder yet is fine
            ticker.cancel()
            if it["results"] == "done" and (bundle_n == 0 or it["res_have"] - bundle_n >= 50):
                _spawn(_update_results_bundle(folder, force=False))
    except Exception as e:  # noqa: BLE001
        print("!! Proton restore:", _redact(str(e)), flush=True)
        try:
            if it.get("state") in ("finding", "fetching", "unpacking"): it.update(state="error", error=_redact(str(e))[:300])
        except NameError: pass
    finally:
        RESTORED.set()


async def _proton_loop():
    if not _proton_on(): return
    PROTON["state"] = "waiting"
    await asyncio.sleep(120)  # let the rental settle (downloads, restores) first
    await RESTORED.wait()  # never send a fresh rental's empty export over the one you're restoring from
    while True:
        await proton_sync(full=PROTON["last_ok"] is None)
        await asyncio.sleep(PROTON_EVERY)


END = {"state": "", "error": "", "at": 0.0}


def _save_err_non_retryable(msg: str) -> bool:
    low = (msg or "").lower()
    return any(k in low for k in ("drive is full", "storagequotaexceeded", "invalid_grant", "unauthorized_client", "invalid_client", "sign-in"))


async def _save_and_end(end: bool):
    """everything to your drive (characters, kept refs, settings, results, LoRA list) from the rental's fast connection —
    then, only if that worked and you asked, the rental is destroyed so billing stops. A phone alert says how it went."""
    END.update(state="saving", error="", at=time.time())
    try:
        # Preempt any in-flight background sync immediately so Save & End never blocks 30-60 min behind a wedged wave upload
        if PROTON.get("running"):
            await _cancel_proton_sync(wait_s=10.0)
        t_wait = time.time()
        while PROTON.get("running") and time.time() - t_wait < 15:
            await asyncio.sleep(0.5)
        last_err = ""
        for attempt in range(1, 4):
            await proton_sync(full=True, force=True, bundles=True)
            if PROTON.get("state") == "ok":
                last_err = ""
                break
            last_err = PROTON.get("error") or "the save failed"
            if attempt >= 3 or _save_err_non_retryable(last_err):
                break
            wait_s = attempt * 10
            print(f"!! Save & End attempt {attempt}/3 failed ({last_err[:200]}) — retrying in {wait_s}s", flush=True)
            await asyncio.sleep(wait_s)
        if last_err or PROTON.get("state") != "ok":
            raise RuntimeError(last_err or PROTON.get("error") or "the save failed")
        if not end:
            END.update(state="saved"); await push("H3 Studio: saved to your drive", "Characters, settings and results are on your drive."); return
        END.update(state="ending")
        await push("H3 Studio: saved — shutting the rental down", "Everything is on your drive. The rental is being destroyed now, so billing stops.")
        cid = os.environ.get("CONTAINER_ID")
        if not cid: END.update(state="saved", error="No CONTAINER_ID here, so the rental can't shut itself down — stop it on vast.ai"); return
        await asyncio.sleep(3)
        cmd = ["vastai", "destroy", "instance", cid, "-y"] + (["--api-key", os.environ["CONTAINER_API_KEY"]] if os.environ.get("CONTAINER_API_KEY") else [])
        await asyncio.to_thread(subprocess.run, cmd)
    except Exception as e:  # noqa: BLE001
        END.update(state="failed", error=str(e)[:500])
        await push("H3 Studio: saving to your drive FAILED", f"The rental was NOT shut down. {str(e)[:300]}")


async def save_end(req):
    """POST {end: bool} → save everything to your drive (and destroy the rental after). GET → how it's going"""
    if req.method == "POST":
        if not _proton_on(): return web.json_response({"error": "No drive is set up in the Vast template (GDRIVE_TOKEN), so there's nowhere to save to"}, status=400)
        if END["state"] in ("saving", "ending"): return web.json_response({"ok": True, **END})
        d = await req.json() if req.can_read_body else {}
        _spawn(_save_and_end(bool(d.get("end"))))
        return web.json_response({"ok": True})
    return web.json_response({**END, "can_end": bool(os.environ.get("CONTAINER_ID")), "sync": {k: PROTON.get(k) for k in ("state", "error", "running", "last_ok", "phase", "phase_at")}})


async def proton_status(req):
    if req.method == "POST":
        if not _proton_on(): return web.json_response({"error": "Backups aren't set up — add GDRIVE_TOKEN (Google Drive) or PROTON_USER + PROTON_PASSWORD (Proton Drive) to the Vast template"}, status=400)
        force = req.query.get("force") == "1"
        preempt = req.query.get("preempt") == "1"
        async def _run_manual():
            if preempt and PROTON.get("running"):
                await _cancel_proton_sync(wait_s=10.0)
            await proton_sync(full=True, force=force, bundles=force)
        _spawn(_run_manual())
        return web.json_response({"ok": True})
    return web.json_response({"on": _proton_on(), "cloud": _cloud(), "folder": (os.environ.get("PROTON_FOLDER") or "H3 Studio"), **{k: v for k, v in PROTON.items()}})


async def _local_library():
    """your PC: no downloader at start-up, so bring the LoRA library and your own checkpoints over here (missing files only)"""
    await asyncio.sleep(15)  # let a Proton restore land first
    for _ in range(40):
        if RESTORED.is_set(): break
        await asyncio.sleep(3)
    try:
        _fetch_missing_loras(load_reg())
        m = load_models()
        if isinstance(m, dict): _fetch_missing_models(m)
    except Exception as e:  # noqa: BLE001
        print("!! LoRA library:", e, flush=True)


async def on_start(app):
    if LOCAL: app["local_library"] = asyncio.create_task(_local_library())
    app["relay"] = asyncio.create_task(relay_loop())
    app["watch"] = asyncio.create_task(watch_loop())
    app["whisper_idle"] = asyncio.create_task(_whisper_idle())
    app["tips"] = asyncio.create_task(_backfill_tips())
    app["proton_restore"] = asyncio.create_task(_proton_boot())
    app["usage"] = asyncio.create_task(_usage_loop())
    app["lora_backfill"] = asyncio.create_task(_backfill_lora_backups())
    app["proton"] = asyncio.create_task(_proton_loop())
    app["civitai_check"] = asyncio.create_task(_civitai_check_later())
    app["warmup"] = asyncio.create_task(_warmup())
    try:
        materialize_packs()
    except Exception as e:  # noqa: BLE001
        print("!! prompt packs:", e, flush=True)


# ------------------------------------------------------------------ prompt packs: drop-in system prompts for the Scenes pipeline
# Drop .json / .txt / .md files (LM Studio presets, plain system prompts, JSON templates). Each becomes a "pack" for one
# stage, is kept with your settings (so it comes back on every rental) and is written to models/LLM/prompts, where the
# LLM Text Processor node passes it to llama.cpp as the real system prompt (-sysf). Also selectable in the node editor.
_here = os.path.dirname(os.path.abspath(__file__))
PROMPTS_SRC = os.environ.get("STUDIO_PROMPTS") or ("/opt/h3/prompts" if os.path.isdir("/opt/h3/prompts") else os.path.join(_here, "..", "prompts"))
LLM_PROMPTS = os.path.join(MODELS, "LLM", "prompts")
PACKS_DIR = os.path.join(STATE, "packs")
PACKS_FILE = os.path.join(STATE, "packs.json")
STAGES = {"look": "Look block writer", "krea": "Krea 2 frame builder", "context": "Scene context → blueprint", "compiler": "H3 prompt compiler", "tweak": "Prompt part rewriter",
          "describe": "Character description (Krea 2)", "tags": "Plain words → anime tags", "chat": "Studio assistant",
          "plan": "Plan a video writer (Animate + Plan a video)", "site": "Site profile writer (Your site)",
          "changes": "Picture changes (Create with pictures)", "remix": "Remix merger (Create)", "read": "Picture → prompt (Create)", "match": "Face match check (training set)", "likeness": "Carry a likeness into a prompt (Edit)",
          "editplan": "Edit chat: your words → a precise edit instruction", "sort": "Sort pictures into site sets (Your site)", "setplan": "Plan photo sets for a character (Batch)", "name": "Name characters from their look (Your site)", "deep": "Deep profile: life, reactions, sample texts, critic (Your site)", "cosplay": "Cosplay: character → adult check, costume, Krea 2 prompt (Batch)", "taste": "Learn what you keep: liked vs deleted prompts → notes", "alias": "Site name: a near-twin of a character's name (Your site)", "live": "Live pack: her stream tips / call actions and idle loops, in her manner (Your site, Batch)", "lines": "Chat lines: examples, voice examples and her hot lines bank (Your site, Chat v4.1)", "chatsim": "Chat test: how she chats in the test (stand-in for the site's system-prompt-v4.1.md — drop that file in here)", "chatjudge": "Chat test: the reviewer that scores her test chat and says what to fix", "wave_enhance": "Action Wave Vision Prompt Enhancer (H3 I2V)", "viggle_enhance": "Viggle Remake Vision Prompt Enhancer (Swap)"}
BUILTIN_FILE = {"krea": "studio_krea.txt", "context": "studio_context.txt", "compiler": "studio_compiler.txt", "look": "studio_look.txt", "tweak": "studio_tweak.txt",
                "describe": "studio_describe.txt", "tags": "studio_tags.txt", "chat": "studio_chat.txt", "plan": "studio_plan.txt", "site": "studio_site.txt",
                "changes": "studio_changes.txt", "remix": "studio_remix.txt", "read": "studio_read.txt", "match": "studio_match.txt", "likeness": "studio_likeness.txt", "editplan": "studio_editplan.txt", "sort": "studio_sort.txt", "setplan": "studio_setplan.txt", "blueprints": "studio_blueprints.txt", "name": "studio_name.txt", "deep": "studio_deep.txt", "cosplay": "studio_cosplay.txt", "taste": "studio_taste.txt", "alias": "studio_alias.txt", "live": "studio_live.txt", "lines": "studio_lines.txt", "chatsim": "studio_chatsim.txt", "chatjudge": "studio_chatjudge.txt", "wave_enhance": "studio_wave_enhance.txt", "viggle_enhance": "studio_viggle_enhance.txt"}
TEMPLATES = {
    "context": "{seconds} second {mode}. {description}\nCharacters: {characters}",
    "compiler": "We are doing {MODE}. {seconds} seconds, {aspect}.\nReferences: {references}\n\n{blueprint}",
    "krea": "CHARACTER: {character}\nFRAME: {frame}\nEXPRESSION: {expression}\nINSPIRATION: {inspiration}\nASPECT: {aspect}",
    "look": "{notes}",
    "tweak": "FULL PROMPT:\n{prompt}\n\nPART:\n{part}\n\nCHANGE:\n{change}",
    "describe": "{notes}",
    "tags": "TEXT: {text}\nCHARACTER: {character}",
    "chat": "STATE:\n{state}\n\nHISTORY:\n{history}\n\nMESSAGE: {message}",
    "plan": "{request}",
    "site": "CHARACTER: {character}\nNOTES: {notes}",
    "changes": "TAKE: {take}\nBEFORE: {before}\nTEXT: {text}",
    "remix": "ORIGINAL PROMPT:\n{prompt}\n\nCHANGES:\n{change}",
    "read": "MODEL: {model}\nFOCUS: {focus}\nPEOPLE: {people}\nDETAIL: {detail}",
    "match": "LEFT: {who}\nRIGHT: {what}",
    "likeness": "SCENE PROMPT:\n{scene}\n\nNEW PERSON:\n{person}\n\nOUTFIT: {outfit}\nMODEL: {model}",
    "editplan": "PICTURES:\n{pictures}\n\nEARLIER IN THIS CHAT:\n{history}\n\nREQUEST: {request}\nMODEL: {model}",
    "sort": "CHARACTER: {character}\nSETS SO FAR: {existing}\n\nPICTURES:\n{pictures}",
    "deep": "TASK:\n{task}\n\nWHO SHE IS:\n{character}\n\nWRITTEN SO FAR:\n{draft}",
    "name": "TAKEN: {taken}\n\nCHARACTERS:\n{characters}",
    "cosplay": "CHARACTER: {character}\nSERIES: {series}\nCOSPLAYER: {cosplayer}\nLORA TRIGGER WORDS: {triggers}\n\nREFERENCE NOTES:\n{notes}\n\nHOW THIS CHARACTER'S LORA IS PROMPTED (its creator's and users' Krea 2 posts — costume and trigger wording only):\n{posts}\n\nSHOTS (write one prompt per shot, in this order — each its own pose, camera angle and setting):\n{shots}\n\nLORAS YOU MAY ADD (their library — pick by the character's body, build and look; empty or \"(not used)\" = pick none):\n{library}\nLOCKED LORAS (always on, don't list them):\n{locked}\n\nTHEIR TASTE (wording style only):\n{taste}",
    "taste": "LIKED:\n{liked}\n\nDISLIKED:\n{disliked}",
    "alias": "NAMES:\n{names}\n\nTAKEN (don't use):\n{taken}",
    "lines": "TASK: {task}\n\nWHO SHE IS:\n{character}\n\nAVOID (share no run of four words with these):\n{avoid}",
    "chatsim": "(filled by the Studio)",
    "chatjudge": "HER CARD:\n{card}\n\nREFERENCE:\n{reference}\n\nCHATS:\n{transcript}\n\nCHECKS:\n{checks}",
    "live": "WHO SHE IS:\n{character}\n\nFRAMING: {framing}\nHOW MANY ACTIONS: {count}\nALLOWED RATINGS: {ratings}\nKEEP THESE KEYS (already made — plan them again with the same key):\n{keep}\n\nEXAMPLES (what other creators offer):\n{examples}",
    "setplan": "CHARACTER: {character}\nPROFILE: {profile}\nSETS: {sets}\nPICTURES PER SET: {per}\nMIX: {mix}\nBACKDROP: {backdrop}\nPOSE IDEAS: {poses}\nALREADY MADE: {existing}",
    "blueprints": "SOURCE PROMPTS:\n{prompts}",
    "wave_enhance": "WAVE: {wave}\nSHOT: {shot}\nRATING: {rating}\nDURATION_SECONDS: {duration}\nVOICE_MODE: {voice_mode}\nMULTI_ANGLE_CUT: {multi_angle_cut}\nSALIVA_BOOST: {saliva_boost}\nPARTNER_LOCK: {partner_lock}\nACTION_INTENT_DRAFT:\n{draft}",
    "viggle_enhance": "DURATION_SECONDS: {duration}\nRATING: {rating}\nTARGET_CHARACTER_HINTS: {char_desc}\nACTION_CONTEXT: {action_context}\nBASE_TEMPLATE:\n{draft}",
}
PARAMS = {"temperature": 0.6, "top_p": 0.9, "top_k": 40, "repeat_penalty": 1.05, "max_tokens": 8192}
# your own files: the model's own default thinking (as in LM Studio), and no picture unless you switch it on
OPTIONS = {"thinking": "auto", "see_image": False}
PACK_ID = re.compile(r"^[a-z0-9]{6,16}$")


def _load_packs() -> dict:
    try:
        with open(PACKS_FILE) as f: d = json.load(f)
    except Exception:  # noqa: BLE001
        d = {}
    d.setdefault("packs", []); d.setdefault("active", {})
    for p in d["packs"]:
        for k, v in OPTIONS.items(): p.setdefault(k, v)
    return d


def _save_packs(d: dict):
    os.makedirs(STATE, exist_ok=True)
    with open(PACKS_FILE + ".tmp", "w") as f: json.dump(d, f, indent=1)
    os.replace(PACKS_FILE + ".tmp", PACKS_FILE)


def _builtin(stage: str) -> dict:
    return {"id": f"builtin-{stage}", "name": "Built-in", "file": BUILTIN_FILE[stage], "stage": stage, "format": "builtin", "builtin": True,
            "params": dict(PARAMS, **({"temperature": 0.3} if stage in ("compiler", "look", "tweak", "tags") else {}), **({"max_tokens": 600} if stage in ("tweak", "tags") else {}), **({"max_tokens": 1200} if stage == "describe" else {}), **({"max_tokens": 1500} if stage == "chat" else {}), **({"temperature": 0.7, "top_p": 0.8, "top_k": 20, "max_tokens": 4500} if stage == "plan" else {}), **({"temperature": 0.9, "max_tokens": 4200} if stage == "site" else {}), **({"temperature": 0.2, "max_tokens": 300} if stage == "changes" else {}), **({"temperature": 0.3, "max_tokens": 900} if stage == "remix" else {}), **({"temperature": 0.3, "max_tokens": 1400} if stage in ("read", "likeness") else {}), **({"temperature": 0.3, "max_tokens": 700} if stage == "editplan" else {}), **({"temperature": 0.1, "max_tokens": 120} if stage == "match" else {}), **({"temperature": 0.2, "max_tokens": 6000} if stage == "sort" else {}), **({"temperature": 0.8, "max_tokens": 5000} if stage == "setplan" else {}), **({"temperature": 0.9, "max_tokens": 3000} if stage == "name" else {}), **({"temperature": 0.85, "max_tokens": 5000} if stage == "deep" else {}), **({"temperature": 0.9, "max_tokens": 600} if stage == "alias" else {}), **({"temperature": 0.85, "max_tokens": 6000} if stage == "live" else {}), **({"temperature": 0.9, "max_tokens": 5000} if stage == "lines" else {}), **({"temperature": 0.3, "max_tokens": 2500} if stage == "chatjudge" else {}), **({"temperature": 0.35, "max_tokens": 1800} if stage in ("wave_enhance", "viggle_enhance") else {})), "template": TEMPLATES[stage],
            # the cosplay planner thinks first (who she is, her world, her build) — DeepSeek's reasoning, kept short
            "prompt_file": f"studio_builtin_{stage}.txt", "thinking": "on" if stage in ("cosplay", "live") else "off", "see_image": stage not in ("krea", "tweak", "tags", "chat", "changes", "remix", "sort", "setplan", "name", "deep", "taste", "alias", "lines", "chatsim", "chatjudge")}


def _pack_text(p: dict) -> str:
    path = os.path.join(PROMPTS_SRC, BUILTIN_FILE[p["stage"]]) if p.get("builtin") else os.path.join(PACKS_DIR, p["id"] + ".txt")
    try:
        with open(path, encoding="utf-8") as f: return f.read()
    except FileNotFoundError:
        return ""


def materialize_packs():
    """write every pack where the LLM node can find it (after a restore from backup, on every rental)"""
    os.makedirs(LLM_PROMPTS, exist_ok=True)
    d = _load_packs()
    for p in [_builtin(s) for s in STAGES] + d["packs"]:
        text = _pack_text(p)
        if not text: continue
        dest = os.path.join(LLM_PROMPTS, p.get("prompt_file") or f"studio_pack_{p['id']}.txt")
        try:
            with open(dest, encoding="utf-8") as f:
                if f.read() == text: continue
        except FileNotFoundError:
            pass
        with open(dest, "w", encoding="utf-8") as f: f.write(text)


def _num_or(v, cast=float):
    if isinstance(v, dict):
        if v.get("checked") is False: return None
        v = v.get("value")
    try: return cast(v)
    except (TypeError, ValueError): return None


def _find_system(d, depth=0) -> str | None:
    """the system prompt inside any JSON shape: LM Studio presets (new + old), OpenAI-style messages, plain keys"""
    if depth > 6: return None
    if isinstance(d, dict):
        for f in (d.get("operation") or {}).get("fields") or []:
            if isinstance(f, dict) and f.get("key") == "llm.prediction.systemPrompt" and isinstance(f.get("value"), str): return f["value"]
        ip = d.get("inference_params")
        if isinstance(ip, dict) and isinstance(ip.get("pre_prompt"), str) and ip["pre_prompt"].strip(): return ip["pre_prompt"]
        for k in ("system_prompt", "systemPrompt", "system", "instructions", "pre_prompt", "prompt"):
            v = d.get(k)
            if isinstance(v, str) and len(v.strip()) > 20: return v
        for m in d.get("messages") or []:
            if isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), str): return m["content"]
        for v in d.values():
            if isinstance(v, (dict, list)):
                r = _find_system(v, depth + 1)
                if r: return r
    elif isinstance(d, list):
        for v in d:
            r = _find_system(v, depth + 1)
            if r: return r
    return None


def _params_from(d) -> dict:
    out = {}
    if not isinstance(d, dict): return out
    keymap = {"llm.prediction.temperature": ("temperature", float), "llm.prediction.topPSampling": ("top_p", float),
              "llm.prediction.topKSampling": ("top_k", int), "llm.prediction.repeatPenalty": ("repeat_penalty", float),
              "llm.prediction.maxPredictedTokens": ("max_tokens", int)}
    for f in (d.get("operation") or {}).get("fields") or []:
        if isinstance(f, dict) and f.get("key") in keymap:
            k, c = keymap[f["key"]]; v = _num_or(f.get("value"), c)
            if v is not None: out[k] = v
    src = dict(d.get("inference_params") or {}) if isinstance(d.get("inference_params"), dict) else {}
    src.update({k: v for k, v in d.items() if not isinstance(v, (dict, list))})
    for k, (name, c) in {"temp": ("temperature", float), "temperature": ("temperature", float), "top_p": ("top_p", float), "top_k": ("top_k", int),
                         "repeat_penalty": ("repeat_penalty", float), "n_predict": ("max_tokens", int), "max_tokens": ("max_tokens", int)}.items():
        v = _num_or(src.get(k), c)
        if v is not None and (c is not int or v > 0): out[name] = v
    if "max_tokens" in out and out["max_tokens"] <= 0: out.pop("max_tokens")
    return out


def detect_stage(name: str, text: str) -> str | None:
    n, t = name.lower(), text.lower()[:6000]
    s = {k: 0 for k in STAGES}
    if re.search(r"context|blueprint", n): s["context"] += 6
    if re.search(r"scene|shot|director|planner", n): s["context"] += 3
    if re.search(r"compil|final", n): s["compiler"] += 6
    if re.search(r"plan|timeline|animate", n): s["plan"] += 6
    s["plan"] += 4 if re.search(r"cut \| start \| end|\bsay \||timeline", t) else 0
    if re.search(r"h3|minimax|video.?prompt", n): s["compiler"] += 2
    if re.search(r"krea|frame|t2i|txt2img|image.?prompt|still", n): s["krea"] += 6
    if re.search(r"\blook\b|appearance|character.?(desc|sheet|block)", n): s["look"] += 5
    s["context"] += 2 * min(3, t.count("blueprint")) + (3 if "scene context" in t else 0)
    s["compiler"] += (4 if "integrated_multimodal_description" in t else 0) + (2 if re.search(r"minimax|\bh3\b", t) else 0) + (2 if "compile" in t else 0)
    s["krea"] += (4 if "krea" in t else 0) + (2 if re.search(r"text-to-image|image prompt|starting frame|start frame", t) else 0)
    s["look"] += 3 if "look block" in t else 0
    best = max(s, key=lambda k: s[k])
    return best if s[best] > 0 else None


FENCE = re.compile(r"```[\w-]*[ \t]*\n(.*?)```", re.S)
TITLE = re.compile(r"^\W*(?:system(?:\s+prompt)?\s*[—–:-]+\s*)?(.{4,80}?)\s*$", re.I)


def _title_of(text: str) -> str | None:
    """'SYSTEM — MINIMAX H3 AUDIOVISUAL PROMPT SPECIALIST' → 'Minimax H3 Audiovisual Prompt Specialist'"""
    first = next((l.strip() for l in text.splitlines() if l.strip()), "")
    if not first or len(first) > 90 or not re.search(r"system|prompt|director|builder|compiler|specialist|writer", first, re.I): return None
    m = TITLE.match(first.lstrip("#").strip())
    t = (m.group(1) if m else first).strip(" =#*")
    return t.title() if t.isupper() else t


def parse_pack(name: str, raw: bytes) -> list[dict]:
    """one file → one or more prompts (a file with several ``` blocks becomes one prompt per block)"""
    text = raw.decode("utf-8", errors="replace").lstrip("\ufeff").replace("\r\n", "\n")
    blocks = [b.strip() for b in FENCE.findall(text) if len(b.strip()) > 200]
    if blocks and (len(blocks) > 1 or len(blocks[0]) > 0.6 * len(text.strip())):
        return [p for i, b in enumerate(blocks) for p in _parse_one(f"{name}#{i + 1}" if len(blocks) > 1 else name, b.encode())]
    return _parse_one(name, raw)


def _parse_one(name: str, raw: bytes) -> list[dict]:
    text = raw.decode("utf-8", errors="replace").lstrip("\ufeff").replace("\r\n", "\n")
    fmt, system, params, template, stage, title, opts = "text", text.strip(), {}, None, None, None, {}
    if name.lower().split("#")[0].endswith(".json") or text.lstrip()[:1] in ("{", "["):
        try:
            d = json.loads(text)
        except json.JSONDecodeError:
            d = None
        if d is not None:
            sp = _find_system(d)
            params = _params_from(d)
            if isinstance(d, dict):
                title = d.get("name") if isinstance(d.get("name"), str) else None
                st = str(d.get("stage") or "").lower()
                stage = st if st in STAGES else None
                tp = d.get("template") or d.get("input_template")
                template = tp if isinstance(tp, str) and "{" in tp else None
                if d.get("thinking") in ("auto", "on", "off"): opts["thinking"] = d["thinking"]
                if isinstance(d.get("see_image"), bool): opts["see_image"] = d["see_image"]
            if sp:
                fmt, system = ("lmstudio" if isinstance(d, dict) and ("operation" in d or "inference_params" in d) else "json"), sp.strip()
            else:
                fmt, system = "json-template", json.dumps(d, indent=2, ensure_ascii=False)  # e.g. an output schema the model should follow
    system = re.sub(r"^```[\w-]*\n|\n?```\s*$", "", system).strip()
    stage = stage or detect_stage(name, system)
    base = os.path.basename(name.split("#")[0])
    return [{"name": (title or _title_of(system) or os.path.splitext(base)[0])[:80], "file": os.path.basename(name)[:120], "format": fmt,
             "system": system, "params": params, "template": template, "stage": stage, "options": opts}]


def _pack_out(p: dict, d: dict) -> dict:
    text = _pack_text(p)
    return {**{k: v for k, v in p.items() if k != "system"}, "chars": len(text), "preview": text[:280],
            "active": d["active"].get(p.get("stage") or "") == p["id"] or (p.get("builtin") and not d["active"].get(p["stage"]))}


async def packs_list(req):
    materialize_packs()
    d = _load_packs()
    ids = {p["id"] for p in d["packs"]}
    for st, pid in list(d["active"].items()):
        if pid not in ids: d["active"].pop(st)
    return web.json_response({"stages": STAGES, "templates": TEMPLATES, "active": {s: d["active"].get(s, f"builtin-{s}") for s in STAGES},
                              "packs": [_pack_out(_builtin(s), d) for s in STAGES] + [_pack_out(p, d) for p in d["packs"]]})


def _store_pack(d: dict, parsed: dict, stage_override: str | None = None) -> dict:
    pid = uuid.uuid4().hex[:10]
    os.makedirs(PACKS_DIR, exist_ok=True)
    with open(os.path.join(PACKS_DIR, pid + ".txt"), "w", encoding="utf-8") as f: f.write(parsed["system"])
    stage = stage_override if stage_override in STAGES else parsed.get("stage")
    p = {"id": pid, "name": parsed["name"], "file": parsed["file"], "stage": stage, "format": parsed["format"],
         "params": {**PARAMS, **parsed.get("params", {})}, "template": parsed.get("template") or (TEMPLATES[stage] if stage else None),
         "prompt_file": f"studio_pack_{pid}.txt", "importedAt": int(time.time()), **OPTIONS, **(parsed.get("options") or {})}
    d["packs"].append(p)
    if stage: d["active"][stage] = pid
    return p


async def packs_add(req):
    """drop one or more files (multipart 'file' fields), or JSON {name, text, stage, template, params}"""
    d = _load_packs()
    added = []
    if req.content_type.startswith("multipart/"):
        reader = await req.multipart()
        stage = None
        while (field := await reader.next()) is not None:
            if field.name == "stage": stage = (await field.text()).strip() or None; continue
            if field.name != "file": continue
            raw = await field.read(decode=False)
            if len(raw) > 512_000: raise web.HTTPBadRequest(text=f"{field.filename}: too big for a system prompt (max 500 KB)")
            for parsed in parse_pack(field.filename or "prompt.txt", raw):
                if not parsed["system"].strip(): raise web.HTTPBadRequest(text=f"{field.filename}: no text found")
                added.append(_store_pack(d, parsed, stage))
        # several files for one stage in one drop: a real system prompt wins over a bare JSON template
        for st in STAGES:
            mine = [p for p in added if p.get("stage") == st]
            if mine: d["active"][st] = ([p for p in mine if p["format"] != "json-template"] or mine)[-1]["id"]
    else:
        b = await req.json()
        parsed = {"name": str(b.get("name") or "My prompt")[:80], "file": "", "format": "edited", "system": str(b.get("text") or ""),
                  "params": {k: v for k, v in (b.get("params") or {}).items() if k in PARAMS}, "template": b.get("template"), "stage": b.get("stage"),
                  "options": {k: b[k] for k in OPTIONS if k in b}}
        if not parsed["system"].strip(): raise web.HTTPBadRequest(text="empty prompt")
        added.append(_store_pack(d, parsed, b.get("stage")))
    _save_packs(d); materialize_packs()
    return web.json_response({"added": [_pack_out(p, d) for p in added]})


async def packs_update(req):
    pid = req.match_info["id"]
    if not PACK_ID.match(pid): raise web.HTTPBadRequest(text="built-in packs can't be changed — save a copy")
    d = _load_packs(); p = next((x for x in d["packs"] if x["id"] == pid), None)
    if not p: raise web.HTTPNotFound()
    b = await req.json()
    if "name" in b: p["name"] = str(b["name"])[:80]
    if "stage" in b and (b["stage"] in STAGES or b["stage"] is None):
        if d["active"].get(p.get("stage") or "") == pid: d["active"].pop(p["stage"])
        p["stage"] = b["stage"]
        if b["stage"]: d["active"][b["stage"]] = pid
        if not p.get("template") and b["stage"]: p["template"] = TEMPLATES[b["stage"]]
    if "template" in b: p["template"] = str(b["template"] or "") or (TEMPLATES.get(p.get("stage") or "") or None)
    if "params" in b: p["params"] = {**p.get("params", {}), **{k: v for k, v in (b["params"] or {}).items() if k in PARAMS}}
    if b.get("thinking") in ("auto", "on", "off"): p["thinking"] = b["thinking"]
    if isinstance(b.get("see_image"), bool): p["see_image"] = b["see_image"]
    if "text" in b:
        if not str(b["text"]).strip(): raise web.HTTPBadRequest(text="empty prompt")
        with open(os.path.join(PACKS_DIR, pid + ".txt"), "w", encoding="utf-8") as f: f.write(str(b["text"]))
    _save_packs(d); materialize_packs()
    return web.json_response(_pack_out(p, d))


async def packs_delete(req):
    pid = req.match_info["id"]
    d = _load_packs()
    d["packs"] = [x for x in d["packs"] if x["id"] != pid]
    d["active"] = {k: v for k, v in d["active"].items() if v != pid}
    for path in (os.path.join(PACKS_DIR, pid + ".txt"), os.path.join(LLM_PROMPTS, f"studio_pack_{pid}.txt")):
        if PACK_ID.match(pid) and os.path.exists(path): os.remove(path)
    _save_packs(d)
    return web.json_response({"ok": True})


async def packs_activate(req):
    b = await req.json()
    st, pid = b.get("stage"), b.get("id")
    if st not in STAGES: raise web.HTTPBadRequest(text="unknown stage")
    d = _load_packs()
    if pid == f"builtin-{st}" or not pid: d["active"].pop(st, None)
    elif any(x["id"] == pid for x in d["packs"]): d["active"][st] = pid
    else: raise web.HTTPNotFound()
    _save_packs(d)
    return web.json_response({"ok": True})


async def packs_text(req):
    pid = req.match_info["id"]
    d = _load_packs()
    p = _builtin(pid[8:]) if pid.startswith("builtin-") and pid[8:] in STAGES else next((x for x in d["packs"] if x["id"] == pid), None)
    if not p: raise web.HTTPNotFound()
    return web.json_response({"text": _pack_text(p)})


# ------------------------------------------------------------------ last frame of a video (continue the next shot from it)
async def last_frame(req):
    d = await req.json()
    src = safe_join(folder(d.get("type", "output")), d.get("subfolder", ""), d["filename"])
    if d.get("type", "output") == "output": await _cloud_ensure_path(src)
    if not os.path.isfile(src): raise web.HTTPNotFound()
    name = unique_input_name(os.path.splitext(os.path.basename(src))[0] + "_last.png")
    dest = os.path.join(INPUT, name)
    p = await asyncio.create_subprocess_exec("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-sseof", "-0.3", "-i", src,
                                             "-update", "1", "-frames:v", "1", dest, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await p.communicate()
    if p.returncode != 0 or not os.path.exists(dest): raise web.HTTPBadRequest(text="couldn't read the last frame: " + err.decode(errors="ignore")[-200:])
    return web.json_response({"name": name, "kind": "image"})


# ------------------------------------------------------------------ Live pack (the site's Live Stream / Live Action)
# The site plays a character's clips back to back as one continuous shot: every clip starts and/or ends on one still (the
# anchor), action segments continue from the last frame of the one before, and a short return clip goes back to the still.
# Here: the anchor still (720×1280), each clip re-encoded exactly as the site asks (H.264 High, 24 fps constant, 720×1280,
# silent) with its joins eased onto the exact frame it has to meet (a few frames, so no jump), how big each join's jump was
# before that, a reel of the whole pack to check by eye, and the upload + PUT /characters/{id}/live.
LIVE_W, LIVE_H, LIVE_FPS, LIVE_EASE = 720, 1280, 24, 6
LIVE_DIR = os.path.join(WORK, "live")
LIVE_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def _live_dir(cid: str) -> str:
    if not LIVE_ID.match(cid or ""): raise web.HTTPBadRequest(text="bad character id")
    d = os.path.join(LIVE_DIR, cid); os.makedirs(d, exist_ok=True); return d


def _live_fit(im):
    """a picture cut to 9:16 from its middle and sized to 720×1280 (what every clip is)"""
    from PIL import Image
    im = im.convert("RGB")
    w, h = im.size; r = LIVE_W / LIVE_H
    if w / h > r: nw = round(h * r); im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    else: nh = round(w / r); im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    return im.resize((LIVE_W, LIVE_H), Image.LANCZOS)


async def live_anchor(req):
    """{cid, ref} → the still every clip starts or ends on: 720×1280 PNG, in the input folder (videos start from it)"""
    from PIL import Image
    d = await req.json()
    cid = str(d.get("cid") or ""); folder_ = _live_dir(cid)
    src = _file_of(d["ref"]) if isinstance(d.get("ref"), dict) else safe_join(INPUT, str(d.get("input") or ""))
    if isinstance(d.get("ref"), dict) and d["ref"].get("type", "output") == "output": await _cloud_ensure_path(src)
    if not os.path.isfile(src): raise web.HTTPNotFound(text="that picture isn't on this rental")
    with Image.open(src) as im: still = _live_fit(im)
    name = f"live_{cid}_anchor_{int(time.time())}.png"
    still.save(os.path.join(INPUT, name)); still.save(os.path.join(folder_, "anchor.png"))
    return web.json_response({"input": name, "width": LIVE_W, "height": LIVE_H})


def _live_target(name: str):
    """a join frame (an input picture: the anchor, or the last frame of the clip before) as 720×1280 RGB array"""
    from PIL import Image
    import numpy as np
    p = safe_join(INPUT, name)
    if not os.path.isfile(p): raise RuntimeError(f"join picture {name} isn't on this rental")
    with Image.open(p) as im: return np.asarray(_live_fit(im), dtype=np.float32)


def _live_encode(src: str, dst: str, start: str | None, end: str | None, last_name: str) -> dict:
    """decode → 720×1280 at 24 fps → ease the first / last frames onto the frames they must meet → H.264 High, silent.
    Returns how far the first / last frame was from its join before easing (0 = identical, 255 = opposite), in 0-100."""
    import numpy as np, subprocess, collections
    from PIL import Image
    fb = LIVE_W * LIVE_H * 3
    vf = f"fps={LIVE_FPS},scale={LIVE_W}:{LIVE_H}:force_original_aspect_ratio=increase:flags=lanczos,crop={LIVE_W}:{LIVE_H}"
    dec = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", src, "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    enc = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{LIVE_W}x{LIVE_H}", "-r", str(LIVE_FPS), "-i", "-",
                            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", str(LIVE_FPS), "-fps_mode", "cfr", "-g", "48", "-crf", "17", "-preset", "medium",
                            "-an", "-movflags", "+faststart", dst], stdin=subprocess.PIPE)
    A = _live_target(start) if start else None
    B = _live_target(end) if end else None
    ease = lambda i: 0.5 - 0.5 * np.cos(np.pi * min(1.0, i / LIVE_EASE))  # 0 at the join → 1 after LIVE_EASE frames
    tail = collections.deque(maxlen=LIVE_EASE + 1)
    n, d0, d1, last = 0, None, None, None
    marks: list = []  # (frame number, frame) once a second — the middle one is the action's button picture
    try:
        while True:
            buf = dec.stdout.read(fb)
            if len(buf) < fb: break
            f = np.frombuffer(buf, dtype=np.uint8).reshape(LIVE_H, LIVE_W, 3).astype(np.float32)
            if n == 0 and A is not None: d0 = float(np.abs(f - A).mean()) / 2.55
            if A is not None and n <= LIVE_EASE: f = A + (f - A) * ease(n)
            if n % LIVE_FPS == LIVE_FPS // 2: marks.append((n, f.astype(np.uint8)))
            n += 1
            if B is None: enc.stdin.write(f.clip(0, 255).astype(np.uint8).tobytes()); last = f
            else:
                tail.append(f)
                if len(tail) == tail.maxlen: enc.stdin.write(tail.popleft().clip(0, 255).astype(np.uint8).tobytes())
        if B is not None and tail:
            k = len(tail)
            d1 = float(np.abs(tail[-1] - B).mean()) / 2.55
            for j, f in enumerate(tail):
                f = B + (f - B) * ease(k - 1 - j)  # the very last frame is B itself
                enc.stdin.write(f.clip(0, 255).astype(np.uint8).tobytes()); last = f
        enc.stdin.close(); enc.wait(); dec.wait()
    except BrokenPipeError: pass
    if n == 0 or enc.returncode not in (0, None): raise RuntimeError("couldn't re-encode that clip (no frames, or ffmpeg failed)")
    # its own last frame, for the next segment / the return clip to start from
    Image.fromarray(last.clip(0, 255).astype(np.uint8)).save(os.path.join(INPUT, last_name))
    if marks:
        mid = min(marks, key=lambda m: abs(m[0] - n // 2))[1]
        Image.fromarray(mid).save(dst[:-4] + "_thumb.jpg", quality=88)
    return {"frames": n, "seconds": round(n / LIVE_FPS, 2), "d_start": None if d0 is None else round(d0, 1), "d_end": None if d1 is None else round(d1, 1),
            "last": last_name, "size": os.path.getsize(dst)}


async def live_encode(req):
    """{cid, key, src: output ref, start?: input picture, end?: input picture} → the clip as the site wants it"""
    d = await req.json()
    cid, key = str(d.get("cid") or ""), str(d.get("key") or "")
    if not LIVE_ID.match(key): raise web.HTTPBadRequest(text="bad clip key")
    src = _file_of(d["src"])
    if isinstance(d.get("src"), dict) and d["src"].get("type", "output") == "output": await _cloud_ensure_path(src)
    if not os.path.isfile(src): raise web.HTTPNotFound(text="that video isn't on this rental")
    dst = os.path.join(_live_dir(cid), f"{key}.mp4")
    try: info = await asyncio.to_thread(_live_encode, src, dst, d.get("start") or None, d.get("end") or None, f"live_{cid}_{key}_last.png")
    except RuntimeError as e: return web.json_response({"error": str(e)}, status=400)
    return web.json_response(info)


async def live_file(req):
    cid, key = req.query.get("cid", ""), req.query.get("key", "")
    if not LIVE_ID.match(key) and key not in ("reel",): raise web.HTTPBadRequest()
    p = os.path.join(_live_dir(cid), "anchor.png" if key == "anchor" else f"{key}.mp4")
    if not os.path.isfile(p): raise web.HTTPNotFound()
    return web.FileResponse(p, headers={"Cache-Control": "no-store"})


async def live_have(req):
    cid = req.query.get("cid", "")
    folder_ = _live_dir(cid)
    return web.json_response({"have": sorted(f[:-4] for f in os.listdir(folder_) if f.endswith(".mp4") and f != "reel.mp4"), "anchor": os.path.isfile(os.path.join(folder_, "anchor.png"))})


async def live_reel(req):
    """{cid, keys: [...]} → every clip one after another (the order the site would play them), to watch the joins by eye"""
    d = await req.json()
    folder_ = _live_dir(str(d.get("cid") or ""))
    files = [os.path.join(folder_, f"{k}.mp4") for k in d.get("keys") or [] if LIVE_ID.match(str(k))]
    files = [f for f in files if os.path.isfile(f)]
    if not files: return web.json_response({"error": "no clips made yet"}, status=400)
    lst = os.path.join(folder_, "reel.txt")
    with open(lst, "w") as f: f.write("".join(f"file '{x}'\n" for x in files))
    out = os.path.join(folder_, "reel.mp4")
    p = await asyncio.create_subprocess_exec("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", "-movflags", "+faststart", out,
                                             stderr=asyncio.subprocess.PIPE)
    _, err = await p.communicate()
    if p.returncode != 0: return web.json_response({"error": err.decode(errors="ignore")[-300:]}, status=400)
    return web.json_response({"ok": True, "clips": len(files)})


async def live_send(req):
    """{cid, pack} → uploads the still and every clip (ones already sent unchanged are reused), then PUT /characters/{id}/live.
    pack: {framing, idle: [{key, kind, rating?}], actions: [{key, title, segments: [clip keys], return: clip key, rating,
    live_action?, live_stream?, reaction_hint, thumb?}]}"""
    d = await req.json()
    cid = str(d.get("cid") or ""); folder_ = _live_dir(cid); pack = d.get("pack") or {}
    sent_file = os.path.join(folder_, "media.json")
    try: sent = json.load(open(sent_file))
    except (OSError, ValueError): sent = {}
    need = ["anchor"] + [x["key"] for x in pack.get("idle") or []] + [k for a in pack.get("actions") or [] for k in [*(a.get("segments") or []), a.get("return")] if k]
    paths = {k: os.path.join(folder_, "anchor.png" if k == "anchor" else f"{k}.mp4") for k in need}
    for a in pack.get("actions") or []:  # the button picture: the middle of its first part
        t = (a.get("segments") or [None])[0]
        if t and os.path.isfile(os.path.join(folder_, f"{t}_thumb.jpg")): paths[f"{t}_thumb"] = os.path.join(folder_, f"{t}_thumb.jpg"); a["thumb"] = f"{t}_thumb"
    missing = [k for k, pth in paths.items() if not os.path.isfile(pth) and not k.endswith("_thumb")]
    if missing: return web.json_response({"error": f"not made yet: {', '.join(missing)}"}, status=400)
    ids: dict = {}; sem = asyncio.Semaphore(SITE_UPLOAD_PARALLEL)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as s:
        async def one(k: str, pth: str):
            st = os.stat(pth); sig = f"{st.st_size}:{int(st.st_mtime)}"
            if sent.get(k, {}).get("sig") == sig: ids[k] = sent[k]["id"]; return
            async with sem:
                body, ct, name = await asyncio.to_thread(_site_ready_file, pth)
                mid, _ = await _site_send_one(s, body, ct, f"{cid}_{name}")
            ids[k] = mid; sent[k] = {"id": mid, "sig": sig}
        try: await asyncio.gather(*(one(k, pth) for k, pth in paths.items()))
        except RuntimeError as e:
            json.dump(sent, open(sent_file, "w")); return web.json_response({"error": str(e)}, status=502)
        json.dump(sent, open(sent_file, "w"))
        body = {"version": 1, "anchor": {"media_id": ids["anchor"], "framing": pack.get("framing") or "waist_up"},
                "idle": [{"media_id": ids[x["key"]], "kind": x.get("kind") or "idle", **({"rating": x["rating"]} if x.get("rating") else {})} for x in pack.get("idle") or []],
                "actions": []}
        for a in pack.get("actions") or []:
            act = {"key": a["key"], "title": str(a.get("title") or a["key"])[:40], "segments": [ids[k] for k in a.get("segments") or []], "return": ids[a["return"]],
                   "rating": a.get("rating") or "sfw", "reaction_hint": str(a.get("reaction_hint") or "")[:200]}
            if a.get("thumb") and a["thumb"] in ids: act["thumb"] = ids[a["thumb"]]
            if a.get("live_action"): act["live_action"] = a["live_action"]
            if a.get("live_stream"): act["live_stream"] = a["live_stream"]
            body["actions"].append(act)
        code, res = await _site_call(s, "PUT", f"/characters/{quote('h3-' + cid)}/live", _plain(body))
    return web.json_response({"status": code, "body": res, "problems": _site_err(res) if code >= 400 else "", "sent": body}, status=200)


async def live_site(req):
    """what the site has for her live pack (and its own check of every clip)"""
    cid = req.query.get("cid", "")
    if not LIVE_ID.match(cid): raise web.HTTPBadRequest()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as s:
        code, res = await _site_call(s, "GET", f"/characters/{quote('h3-' + cid)}/live")
    return web.json_response({"status": code, "body": res})


# ------------------------------------------------------------------ reference sheets: one picture -> separate views
def split_sheet(path: str, n: int) -> list[tuple[int, int, int, int]]:
    """find the n figures standing on a plain background: columns that differ from the background are 'figure',
    gaps between them are cut points. Falls back to equal slices if the figures touch."""
    from PIL import Image
    import numpy as np
    im = Image.open(path).convert("RGB"); a = np.asarray(im).astype(np.int16)
    h, w, _ = a.shape
    # the background row by row (from the left and right edges), so a top-to-bottom studio gradient still reads as background
    edges = np.concatenate([a[:, :6], a[:, -6:]], axis=1)       # h × 12 × 3
    bg = np.median(edges, axis=1)[:, None, :]                   # h × 1 × 3
    diff = np.abs(a - bg).max(axis=2) > 28                     # pixel isn't background
    col = diff.mean(axis=0) > 0.012                             # column has some figure in it
    k = max(3, w // 200); col = np.convolve(col.astype(float), np.ones(k) / k, mode="same") > 0.3  # smooth tiny holes
    runs, start = [], None
    for x, v in enumerate(col):
        if v and start is None: start = x
        if not v and start is not None: runs.append([start, x]); start = None
    if start is not None: runs.append([start, w])
    runs = [r for r in runs if r[1] - r[0] > w * 0.03]          # ignore specks
    while len(runs) > n:                                        # merge the closest neighbours (e.g. an arm split off)
        gaps = [runs[i + 1][0] - runs[i][1] for i in range(len(runs) - 1)]
        i = int(np.argmin(gaps)); runs[i] = [runs[i][0], runs[i + 1][1]]; del runs[i + 1]
    if len(runs) != n:
        runs = [[round(i * w / n), round((i + 1) * w / n)] for i in range(n)]
    boxes = []
    for x0, x1 in runs:
        rows = np.where(diff[:, x0:x1].mean(axis=1) > 0.01)[0]
        y0, y1 = (int(rows[0]), int(rows[-1]) + 1) if len(rows) else (0, h)
        pad_x, pad_y = max(12, (x1 - x0) // 10), max(12, (y1 - y0) // 20)
        boxes.append((max(0, x0 - pad_x), max(0, y0 - pad_y), min(w, x1 + pad_x), min(h, y1 + pad_y)))
    return boxes


async def sheet_split(req):
    d = await req.json()
    f = d.get("from") or {}
    base = {"output": OUTPUT, "input": INPUT, "temp": TEMP}.get(f.get("type", "output"), OUTPUT)
    src = safe_join(base, os.path.join(f.get("subfolder", ""), f.get("filename", "")))
    if f.get("type", "output") == "output": await _cloud_ensure_path(src)
    if not os.path.isfile(src): raise web.HTTPNotFound(text="sheet not found")
    n = max(2, min(8, int(d.get("n", 4))))
    from PIL import Image
    boxes = await asyncio.to_thread(split_sheet, src, n)
    im = Image.open(src).convert("RGB")
    sub = f.get("subfolder", "") or "studio/characters"
    stem = os.path.splitext(f.get("filename", "sheet"))[0]
    out = []
    tight = set(int(x) for x in (d.get("tight") or []))  # panels to cut to head and shoulders (the face close-up)
    for i, b in enumerate(boxes):
        if i in tight:
            x0, y0, x1, y1 = b
            b = (x0, y0, x1, y0 + max(64, round((y1 - y0) * 0.55)))
        crop = im.crop(b)
        # make each view a tidy 2:3 portrait on the sheet's background colour
        cw, ch = crop.size; tw = max(cw, round(ch * 2 / 3)); th = max(ch, round(tw * 3 / 2))
        canvas = Image.new("RGB", (tw, th), im.getpixel((2, 2)))
        canvas.paste(crop, ((tw - cw) // 2, (th - ch) // 2))
        name = f"{stem}_part{i + 1}.png"
        os.makedirs(os.path.join(OUTPUT, sub), exist_ok=True)
        canvas.save(os.path.join(OUTPUT, sub, name))
        out.append({"filename": name, "subfolder": sub, "type": "output"})
    return web.json_response({"parts": out, "boxes": boxes})


async def health(req):
    return web.json_response({"ok": True})



# ------------------------------------------------------------------ debug report (Studio ⋯ menu, h3-report, Claude on the rental)
LOG_DIR = os.environ.get("H3_LOG_DIR", "/var/log")
LOGS = ["studio.log", "comfy-router.log", "comfyui-raylight.log", "comfyui-1.log", "comfyui.log", "downloader.log", "aria2.log", "h3-start.log", "watchdog.log", "caddy.log", "extra-nodes.log", "cloudflared.log"]
_SECRET_NAME = re.compile(r"(TOKEN|KEY|PASSWORD|PASS|SECRET|HASH|OTP)", re.I)


def _redact(text):
    """passwords, tokens and keys out: every secret-looking environment value, plus well-known token shapes"""
    for k, v in os.environ.items():
        if _SECRET_NAME.search(k) and v and len(v) >= 6:
            for part in [v] + [x for x in re.split(r"[,\s]+", v) if len(x) >= 6]:
                text = text.replace(part, "‹hidden›")
    for fn in (DRIVE_KEYS, API_KEYS):
        try:
            with open(fn) as f:
                for v in (json.load(f) or {}).values():
                    if isinstance(v, str) and len(v) >= 6: text = text.replace(v, "‹hidden›")
        except (OSError, ValueError): pass
    text = re.sub(r"\bsk-[A-Za-z0-9]{20,}", "‹hidden›", text)
    text = re.sub(r"\bhf_[A-Za-z0-9]{20,}", "‹hidden›", text)
    text = re.sub(r"(?i)(token|key|password|authorization)([\"']?\s*[:=]\s*[\"']?)(?=[A-Za-z._\-]*\d)[A-Za-z0-9._\-]{12,}", r"\1\2‹hidden›", text)
    return text


def _tail(path, n):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 400_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
        return lines[-n:]
    except OSError:
        return None


def _run(cmd, timeout=8):
    try: return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception as e: return f"({e.__class__.__name__})"  # noqa: BLE001



# ------------------------------------------------------------------ usage log (what you use, so unused downloads can go)
# The Studio sends what you do: which jobs ran (tab + mode, no prompts), which buttons/menus you press (their labels),
# keyboard shortcuts (only keys held with Ctrl/Cmd/Alt — never what you type) and which model files each job loaded.
# Each rental keeps its own entry; they're merged into "H3 Studio/usage.json" on your drive, so the report covers every
# rental. Shown in the debug report ("== What you use ==") and on the Storage page. H3_USAGE=0 turns it off.
USAGE_FILE = os.path.join(STATE, "usage.json")
USAGE_ON = os.environ.get("H3_USAGE", "1") != "0"
USAGE = {"dirty": False, "synced": 0.0}


def _rental_id() -> str:
    if LOCAL: return "pc"
    cid = os.environ.get("CONTAINER_ID")
    if cid: return f"vast-{cid}"
    f = os.path.join(WORK, "rental_id")
    try: return open(f).read().strip()
    except OSError:
        rid = "r-" + uuid.uuid4().hex[:8]
        os.makedirs(WORK, exist_ok=True); open(f, "w").write(rid); return rid


RENTAL_ID = _rental_id()


def _usage_load() -> dict:
    d = _state_json("usage", {}) or {}
    if not isinstance(d.get("rentals"), dict): d = {"rentals": {}}
    return d


def _usage_merge(mine: dict, other: dict) -> dict:
    """every rental's own entry, newest copy of each (this rental's always from here) — never adds counts twice"""
    out = {"rentals": dict((other or {}).get("rentals") or {})}
    for rid, e in (mine.get("rentals") or {}).items():
        o = out["rentals"].get(rid)
        if rid == RENTAL_ID or not o or (e.get("last") or 0) >= (o.get("last") or 0): out["rentals"][rid] = e
    # keep 90 days, at most 60 rentals
    keep = sorted(out["rentals"].items(), key=lambda kv: kv[1].get("last") or 0, reverse=True)[:60]
    out["rentals"] = {k: v for k, v in keep if time.time() - (v.get("last") or 0) < 90 * 86400 or k == RENTAL_ID}
    return out


async def usage_post(req):
    if not USAGE_ON: return web.json_response({"ok": False, "off": True})
    try: d = await req.json()
    except ValueError: return web.json_response({"error": "bad json"}, status=400)
    ev = d.get("events") if isinstance(d, dict) else None
    if not isinstance(ev, list): return web.json_response({"error": "events?"}, status=400)
    u = _usage_load(); now = time.time()
    me = u["rentals"].setdefault(RENTAL_ID, {"start": now, "f": {}, "m": {}})
    me["last"] = now
    for e in ev[:300]:
        if not isinstance(e, dict): continue
        k = e.get("k"); n = re.sub(r"[\x00-\x1f]+", " ", str(e.get("n") or "")).strip()[:90]
        if k not in ("f", "m", "n") or not n: continue
        c = me.setdefault(k, {}).setdefault(n, [0, now]); c[0] += max(1, min(50, int(e.get("c") or 1))); c[1] = now
    _state_write("usage", u); USAGE["dirty"] = True
    return web.json_response({"ok": True})


def _usage_report() -> dict:
    u = _usage_load(); rentals = u["rentals"]
    feats: dict[str, list] = {}; files: dict[str, list] = {}; negs: dict[str, list] = {}
    for rid, e in rentals.items():
        for k, dst in (("f", feats), ("m", files), ("n", negs)):
            for n, (c, last) in (e.get(k) or {}).items():
                t = dst.setdefault(n, [0, 0.0, 0]); t[0] += c; t[1] = max(t[1], last); t[2] += 1
    groups = []
    try: dl = json.load(open(os.path.join(H3_RUN, "downloads.json")))
    except (OSError, ValueError): dl = {}
    gfiles: dict[str, list] = {}
    for f in dl.get("files") or []: gfiles.setdefault(f.get("group"), []).append(os.path.basename(str(f.get("n") or "")))
    for g in dl.get("groups") or []:
        names = gfiles.get(g.get("id"), [])
        hits = [files[n] for n in names if n in files]
        groups.append({"id": g.get("id"), "label": g.get("label"), "gb": round((g.get("total_mb") or 0) / 1024, 1), "state": g.get("state"),
                       "uses": sum(h[0] for h in hits), "last": max((h[1] for h in hits), default=0) or None,
                       "rentals": max((h[2] for h in hits), default=0), "files": len(names)})
    since = min((e.get("start") or time.time() for e in rentals.values()), default=time.time())
    return {"on": USAGE_ON, "rentals": len(rentals), "since": since, "this_rental": RENTAL_ID, "groups": groups,
            "features": sorted(({"name": n, "uses": v[0], "last": v[1], "rentals": v[2]} for n, v in feats.items()), key=lambda x: -x["uses"]),
            "files": sorted(({"name": n, "uses": v[0], "last": v[1]} for n, v in files.items()), key=lambda x: -x["uses"]),
            # negative-prompt words: how many jobs had each ("#jobs" = how many jobs had a negative at all)
            "negatives": sorted(({"word": n, "uses": v[0]} for n, v in negs.items() if n != "#jobs"), key=lambda x: -x["uses"])[:80],
            "negative_jobs": (negs.get("#jobs") or [0])[0]}


async def library_unused(req):
    """LoRAs / checkpoints in your library that nothing used: not loaded by any job on any rental (the usage log) and not
    named in any result's record. Characters' LoRAs picked for a batch that hasn't run yet are marked so you keep them."""
    used = set(); u = _usage_load()
    for e in (u.get("rentals") or {}).values(): used |= set((e.get("m") or {}).keys())
    blob = json.dumps(_state_json("jobs", []) or [])
    out = []
    for kind, reg in (("loras", load_reg()), ("models", load_models())):
        for rel, info in reg.items():
            b = os.path.basename(rel)
            if b in used or b in blob: continue
            folder = LORAS if kind == "loras" else os.path.join(MODELS, info.get("folder", "diffusion_models"))
            try: gb = os.path.getsize(os.path.join(folder, rel)) / 2**30
            except OSError: gb = 0.0
            out.append({"kind": kind, "name": rel, "title": info.get("title") or b, "gb": round(gb, 2), "role": info.get("role") or ""})
    return web.json_response({"items": sorted(out, key=lambda x: -x["gb"]), "rentals": len(u.get("rentals") or {})})


async def usage_get(req):
    return web.json_response(_usage_report())


def _usage_text() -> list[str]:
    r = _usage_report(); out = []
    day = lambda t: time.strftime("%m-%d", time.localtime(t)) if t else "never"
    out.append(f"  {r['rentals']} rental(s) since {day(r['since'])} · logging {'on' if r['on'] else 'OFF'}")
    out.append("  Downloads (uses = jobs that loaded one of its files):")
    for g in sorted(r["groups"], key=lambda g: g["uses"]):
        out.append(f"    {str(g['id']):<13} {g['gb']:>6} GB  {g['uses']:>5} uses  last {day(g['last'])}  on {g['rentals']} rental(s)  [{g['state']}]")
    out.append("  Features (jobs, buttons, shortcuts — most used first):")
    for f in r["features"][:120]:
        out.append(f"    {f['uses']:>5}  {f['name']}  (last {day(f['last'])}, {f['rentals']} rental(s))")
    out.append(f"  Negative prompt words ({r['negative_jobs']} jobs had a negative — words in the most of them first):")
    for n in r["negatives"][:40]:
        out.append(f"    {n['uses']:>5}  {n['word']}")
    return out


async def _usage_loop():
    """bring in the other rentals' entries from your drive at start, then send this rental's every 10 minutes when changed"""
    if not USAGE_ON or not _proton_on(): return
    folder = (os.environ.get("PROTON_FOLDER") or "H3 Studio").strip("/")
    first = True
    while True:
        try:
            await RESTORED.wait()
            if first or USAGE["dirty"]:
                await _proton_setup()
                rc, out = await _rclone("cat", f"proton:{folder}/usage.json", timeout=120)
                cloud = {}
                if rc == 0 and "{" in out:
                    try: cloud = json.loads(out[out.index("{"): out.rindex("}") + 1])
                    except ValueError: cloud = {}
                merged = _usage_merge(_usage_load(), cloud)
                _state_write("usage", merged)
                if USAGE["dirty"] or not first:
                    import tempfile
                    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, dir=WORK) as f: json.dump(merged, f); tmp = f.name
                    try:
                        rc, out = await _rclone("copyto", tmp, f"proton:{folder}/usage.json", timeout=120)
                        if rc == 0: USAGE["dirty"] = False; USAGE["synced"] = time.time()
                    finally:
                        try: os.remove(tmp)
                        except OSError: pass
                first = False
        except Exception as e:  # noqa: BLE001
            print("!! usage sync:", _redact(str(e))[:200], flush=True)
        await asyncio.sleep(600)


# ------------------------------------------------------------------ state machines, in one place
# Everything in the Studio that moves through states (jobs, downloads, imports, backups, the cards' job line…) reported
# the same way: {machine, id, state, label, since, done, error}. GET /studio-api/machines answers for the rental and the
# browser (the Studio posts its own every minute); the debug report lists whatever isn't idle. docs/STATE_MACHINES.md
# says what each state means and how each one recovers.
BROWSER_MACHINES: dict = {"at": 0.0, "items": []}
TERMINAL = {"done", "error", "cancelled", "failed", "none", "ok", "off", "later", "skipped", "ready", "idle"}


def _job_rows(machine: str, jobs: dict, label_key: str = "step") -> list[dict]:
    out = []
    for jid, j in list(jobs.items())[-40:]:
        if not isinstance(j, dict): continue
        out.append({"machine": machine, "id": jid, "state": j.get("status") or j.get("state") or "?",
                    "label": str(j.get(label_key) or j.get("name") or j.get("title") or "")[:120],
                    "since": j.get("started") or j.get("at"), "error": str(j.get("error") or "")[:300] or None,
                    "progress": j.get("progress") if isinstance(j.get("progress"), (int, float)) else None})
    return out


async def machines_now() -> list[dict]:
    rows = _job_rows("lora_download", LORA_JOBS, "title") + _job_rows("finish_export", JOBS) + _job_rows("lora_training", TRAIN_JOBS) \
        + _job_rows("site_send", SITE_JOBS) + _job_rows("import", IMPORTS, "name")
    for r in rows:  # an import that found nothing to bring back ("No exports yet") isn't a failure
        if r["machine"] == "import" and r["state"] == "none": r["error"] = None
    _p_phase = PROTON.get("phase") or ""
    rows.append({"machine": "drive_backup", "id": "drive", "state": PROTON.get("state") or "off",
                 "label": (f"running ({_p_phase})" if _p_phase else "running") if PROTON.get("running") else "",
                 "since": PROTON.get("last_try"), "error": PROTON.get("error") or None})
    w = str(WARM.get("state") or "idle")  # "waiting" → "sent to N card(s)" | "failed: …"
    rows.append({"machine": "warmup", "id": "krea2", "state": "done" if w.startswith("sent") else "error" if w.startswith("failed") else "off" if w.startswith("off") else w,
                 "label": w, "since": None, "error": w if w.startswith("failed") else None})
    if KEY_REQ.get("at"): rows.append({"machine": "hf_key_request", "id": "pc", "state": "asked", "label": KEY_REQ.get("reason") or "", "since": KEY_REQ.get("at"), "error": None})
    try:
        st = json.load(open(os.path.join(H3_RUN, "status.json")))
        rows.append({"machine": "rental", "id": "phase", "state": st.get("phase") or "?", "label": st.get("message") or "", "since": None, "error": None})
    except (OSError, ValueError): pass
    try:
        dl = json.load(open(os.path.join(H3_RUN, "downloads.json")))
        for g in dl.get("groups") or []:
            rows.append({"machine": "download_group", "id": g.get("id"), "state": g.get("state") or "?", "label": g.get("label") or "",
                         "since": None, "error": g.get("error") or g.get("why"), "progress": (g.get("pct") or 0) / 100})
    except (OSError, ValueError): pass
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as s:
            async with s.get(f"{COMFY}/h3-router") as r:
                if r.status == 200 and "json" in r.headers.get("Content-Type", ""):
                    rt = await r.json()
                    for i, kinds in enumerate(rt.get("card_jobs") or []):
                        rows.append({"machine": "card", "id": str(i), "state": "busy" if kinds else "idle", "label": ", ".join(kinds), "since": None,
                                     "error": None if (rt.get("up") or [True] * 99)[i] else "not answering"})
                    if rt.get("line"): rows.append({"machine": "card_line", "id": "router", "state": "waiting", "label": ", ".join(rt["line"]), "since": None, "error": None})
                    if rt.get("raylight_off_why"): rows.append({"machine": "split_video", "id": "raylight", "state": "off", "label": "", "since": None, "error": rt["raylight_off_why"]})
    except Exception: pass  # noqa: BLE001  (one card: no router)
    for x in BROWSER_MACHINES.get("items") or []:
        if isinstance(x, dict): rows.append({**x, "machine": f"browser:{x.get('machine')}", "reported": BROWSER_MACHINES.get("at")})
    return rows


async def machines(req):
    """GET: every state machine and where it is · POST (from the Studio): the browser's own, every minute"""
    if req.method == "POST":
        try: d = await req.json()
        except ValueError: d = {}
        items = d.get("items") if isinstance(d, dict) else None
        if isinstance(items, list): BROWSER_MACHINES.update(at=time.time(), items=items[:300])
        return web.json_response({"ok": True})
    rows = await machines_now()
    if req.query.get("all") != "1": rows = [r for r in rows if r.get("state") not in TERMINAL or r.get("error")]
    return web.json_response({"at": time.time(), "items": rows})


def _machines_text(rows: list[dict]) -> list[str]:
    busy = [r for r in rows if r.get("state") not in TERMINAL or r.get("error")]
    if not busy: return ["  (nothing in progress, nothing stuck)"]
    now = time.time()
    out = []
    for r in busy:
        age = f" · {int(now - r['since'])} s" if isinstance(r.get("since"), (int, float)) and r["since"] else ""
        out.append(f"  {r['machine']:<22} {str(r.get('id'))[:14]:<14} {r.get('state')}{age}{' · ' + r['label'] if r.get('label') else ''}{' · ERROR: ' + str(r['error']) if r.get('error') else ''}")
    if BROWSER_MACHINES.get("at"): out.append(f"  (browser last reported {int(now - BROWSER_MACHINES['at'])} s ago)")
    return out


async def debug_report_text(lines_per_log=80):
    out = []
    add = out.append
    add(f"H3 rental debug report · {time.strftime('%Y-%m-%d %H:%M:%S %Z')}")
    try:
        with open("/opt/h3/BUILT") as f: built = f.read().strip()
    except OSError: built = "?"
    add(f"Image built: {built} · uptime {_run(['uptime', '-p'])}")
    add("\n== GPU ==")
    add(_run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu", "--format=csv,noheader"]) or "(no nvidia-smi)")
    # Speed-ups (⋯ menu): what's on, and what this rental can do — the first thing to check when a job fails
    add("\n== Speed-ups ==")
    sp = {"videoTurbo": True, "extendTurbo": True, "fastAttn": True, "warmup": True, "splitVideos": False, "keepWriter": False, **(_state_json("speed", {}) or {})}
    add("  " + "  ".join(f"{k}={'on' if v else 'off'}" for k, v in sp.items()) + f"  warmup_env={os.environ.get('H3_WARMUP', '1')}  warmup_done={WARM.get('state')}")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
            async with s.get(f"{COMFY}/object_info/ModelAttentionBackend") as r:
                kitchen = "comfy kitchen attention" in json.dumps(await r.json())
            add(f"  INT8 attention available: {kitchen}")
            n = await _cards(s)
            if n > 1:
                async with s.get(f"{COMFY}/h3-router") as r: rt = await r.json()
                add(f"  cards: {n} · loads {rt.get('loads')} · answering {rt.get('up')} · Raylight {'on' if rt.get('raylight') else 'OFF (' + str(rt.get('raylight_off_why')) + ')'}"
                    f"{' · answering' if rt.get('raylight_up') else ' · NOT answering' if rt.get('raylight_up') is False else ''}")
                add(f"  on each card: {rt.get('card_jobs')} · waiting in line: {rt.get('line')} · writer's card {rt.get('writer_card')}"
                    f" ({'kept for planning' if rt.get('keep_writer') else 'adaptive'}, planning now: {rt.get('planning_now')})")
                add(f"  router holding {rt.get('held')} job(s) {rt.get('held_jobs')} · split video running: {rt.get('raylight_running') or 'none'}"
                    f"{' for ' + str(rt.get('raylight_running_s')) + ' s' if rt.get('raylight_running') else ''} · cards idle for {rt.get('cards_idle_s')} s")
            else: add("  cards: 1")
    except Exception as e: add(f"  (couldn't ask ComfyUI: {e.__class__.__name__})")  # noqa: BLE001
    add("\n== In progress (state machines — docs/STATE_MACHINES.md) ==")
    try: out.extend(_machines_text(await machines_now()))
    except Exception as e: add(f"  ({e.__class__.__name__}: {e})")  # noqa: BLE001
    add("\n== What you use (all rentals) ==")
    try: out.extend(_usage_text())
    except Exception as e: add(f"  ({e.__class__.__name__}: {e})")  # noqa: BLE001
    add("\n== Disk ==")
    add(_run(["df", "-h", "/", COMFY_DIR]))
    for name in ("status.json", "downloads.json"):
        add(f"\n== {name} ==")
        try:
            d = json.load(open(os.path.join(H3_RUN, name)))
            if name == "downloads.json":
                for g in d.get("groups") or []:
                    add(f"  {g.get('id'):<12} {g.get('state'):<12} {g.get('pct', 0):>3}%  {g.get('error') or ''}")
                add(f"  speed {d.get('mbps')} MB/s · left {d.get('left_s')} s")
            else:
                add(json.dumps(d))
        except Exception as e: add(f"({e.__class__.__name__})")  # noqa: BLE001
    add("\n== ComfyUI ==")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
            async with s.get(f"{COMFY}/system_stats") as r: st = await r.json()
            dev = (st.get("devices") or [{}])[0]
            add(f"ComfyUI {st.get('system', {}).get('comfyui_version')} · torch {st.get('system', {}).get('pytorch_version')} · VRAM free {round((dev.get('vram_free') or 0) / 2**30, 1)} / {round((dev.get('vram_total') or 0) / 2**30, 1)} GB")
            async with s.get(f"{COMFY}/queue") as r: q = await r.json()
            add(f"queue: {len(q.get('queue_running') or [])} running, {len(q.get('queue_pending') or [])} waiting")
            async with s.get(f"{COMFY}/history?max_items=40") as r: hist = await r.json()
        errs = []
        for pid, h in list(hist.items())[-40:]:
            for m in (h.get("status") or {}).get("messages") or []:
                if m and m[0] == "execution_error":
                    e = m[1]
                    tb = "".join(e.get("traceback") or [])[-600:]
                    errs.append(f"- {e.get('node_type')} (node {e.get('node_id')}): {e.get('exception_type')}: {str(e.get('exception_message'))[:300]}\n    {tb.strip().replace(chr(10), chr(10) + '    ')}")
        add(f"recent failed jobs in ComfyUI: {len(errs)}")
        out.extend(errs[-8:])
    except Exception as e: add(f"ComfyUI not reachable: {e.__class__.__name__}")  # noqa: BLE001
    add("\n== Studio jobs that failed (latest first) ==")
    try:
        jobs = json.load(open(os.path.join(STATE, "jobs.json"))) or []
        bad = [j for j in jobs if j.get("status") == "error"][:15]
        for j in bad: add(f"- [{j.get('tab')}] {j.get('label')}: {str(j.get('error'))[:300]}")
        if not bad: add("(none)")
    except Exception: add("(no saved jobs)")  # noqa: BLE001
    add("\n== Custom nodes that failed to load ==")
    comfy_lines = _tail(os.path.join(LOG_DIR, "comfyui.log"), 4000) or []
    failed = [l for l in comfy_lines if "IMPORT FAILED" in l or "Cannot import" in l]
    out.extend(failed[-15:] or ["(none)"])
    for name in LOGS:
        lines = _tail(os.path.join(LOG_DIR, name), lines_per_log)
        if lines is None: continue
        add(f"\n== {name} (last {len(lines)} lines) ==")
        out.extend(lines)
    return _redact("\n".join(out))


async def debug_report(req):
    n = max(20, min(2000, int(req.query.get("lines") or 80)))
    return web.Response(text=await debug_report_text(n), content_type="text/plain", headers={"Cache-Control": "no-store"})

# ------------------------------------------------------------------ characters: export / import as one file
CHAR_FILE = os.path.join(STATE, "characters.json")


DEFAULT_AGE = 25  # a character saved without an age comes in as an adult (the age is written into its prompts)


def _no_age(c: dict) -> bool:
    try: return not float(c.get("age"))
    except (TypeError, ValueError): return True


def _adult(c: dict) -> bool:
    try: return float(c.get("age")) >= 18
    except (TypeError, ValueError): return False


def _state_json(name: str, default=None):
    try:
        with open(os.path.join(STATE, name + ".json")) as f: return json.load(f)
    except (OSError, ValueError):
        return default


_STATE_WRITE_LOCK = __import__("threading").Lock()


def _state_write(name: str, data):
    os.makedirs(STATE, exist_ok=True)
    p = os.path.join(STATE, name + ".json")
    tmp = f"{p}.{uuid.uuid4().hex[:6]}.tmp"
    with _STATE_WRITE_LOCK:
        with open(tmp, "w") as f: json.dump(data, f)
        os.replace(tmp, p)


async def characters_export(req):
    """characters as projects: every character (or ?ids=a,b) with their pictures and the scenes they're in, plus your presets
    and prompt files — and, for everything at once, your preferences too. One .zip you can keep or drag into any rental."""
    path, name = await asyncio.to_thread(_build_export, {x for x in req.query.get("ids", "").split(",") if x})
    resp = web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{name}"', "Content-Type": "application/zip"})
    asyncio.get_event_loop().call_later(3600, lambda: os.path.exists(path) and os.remove(path))
    return resp


MEDIA_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov", ".safetensors", ".zip")


def _build_export(want: set, results: bool = True, kept: bool = True) -> tuple[str, str]:
    """the export .zip on disk (a temp file) and its download name. results=False leaves the result files out (they're
    synced on their own, e.g. to Google/Proton Drive); kept=False also leaves static kept/ pictures out (synced incrementally
    to <folder>/kept so cloud state backups are ~2 MB instead of 600+ MB)."""
    import zipfile
    try: chars = json.load(open(CHAR_FILE))
    except (OSError, ValueError): chars = []
    chars = [c for c in chars if isinstance(c, dict) and (not want or c.get("id") in want)]
    ids = {c.get("id") for c in chars}
    scenes = [sc for sc in (_state_json("scenes", []) or []) if isinstance(sc, dict) and (not want or ids & set(sc.get("cast") or []))]
    import tempfile
    tmp = tempfile.NamedTemporaryFile(prefix="h3-export-", suffix=".zip", dir=WORK, delete=False)
    tmp.close()
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("characters.json", json.dumps({"h3_characters": 1, "characters": chars}, indent=1))
        z.writestr("scenes.json", json.dumps(scenes))
        if not kept:
            z.writestr("export_meta.json", json.dumps({"kept_split": True}))
        for name in ("presets", "scene_presets", "lora_sets", "my_recipes", "plans"):
            d = _state_json(name)
            if d is not None: z.writestr(f"{name}.json", json.dumps(d))
        if not want:  # everything: your preferences come along
            # a full checkpoint: preferences, timings, your LoRA library and own checkpoints (re-downloaded on import), results
            for name in ("settings", "favorites", "styles", "timings", "notify", "loras", "models", "prefs", "edit_chats", "catalog_meta", "catalog_seen", "input_sources", "site_addr", "site_media", "speed"):
                d = _state_json(name)
                if d is not None: z.writestr(f"{name}.json", json.dumps(d))
            _export_results(z, files=results)
        packs = _load_packs()
        z.writestr("packs.json", json.dumps(packs))
        for pk in packs.get("packs", []):
            f = os.path.join(PACKS_DIR, str(pk.get("id")) + ".txt")
            if os.path.isfile(f): z.write(f, f"packs/{pk['id']}.txt")
        if kept:
            for c in chars:
                d = os.path.join(KEPT, "characters", str(c.get("id")))
                if os.path.isdir(d):
                    for fn in os.listdir(d):
                        if os.path.isfile(os.path.join(d, fn)):
                            # pictures are compressed already: storing them as they are is much faster to pack and unpack
                            z.write(os.path.join(d, fn), f"pictures/{c['id']}/{fn}", compress_type=zipfile.ZIP_STORED if fn.lower().endswith(MEDIA_EXT) else zipfile.ZIP_DEFLATED)
    one = str(chars[0].get("name") or "character") if len(chars) == 1 else None
    stem = (re.sub(r"[^\w-]+", "-", one).strip("-").lower() if one else "") or "characters"
    t = last_change() or time.time()
    return tmp.name, f"h3-{stem}-{time.strftime('%Y-%m-%d-%H%M%S', time.gmtime(t))}.zip"


async def trainset_zip(req):
    """POST {name, trigger, items: [{file: FileRef, caption}], readme} → a .zip ready for a LoRA trainer: 001.png + 001.txt, …"""
    import zipfile, tempfile
    d = await req.json()
    items = [x for x in (d.get("items") or []) if isinstance(x, dict) and isinstance(x.get("file"), dict) and x["file"].get("filename")]
    if not items: raise web.HTTPBadRequest(text="no pictures")
    tmp = tempfile.NamedTemporaryFile(prefix="h3-trainset-", suffix=".zip", dir=WORK, delete=False)
    tmp.close()
    n = 0
    await _cloud_ensure_many([_file_of(x["file"]) for x in items if isinstance(x.get("file"), dict) and x["file"].get("type", "output") == "output"])
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED) as z:
        for x in items:
            try: p = _file_of(x["file"])
            except Exception: continue
            if not os.path.isfile(p): continue
            n += 1
            ext = os.path.splitext(p)[1].lower() or ".png"
            z.write(p, f"dataset/{n:03d}{ext}", compress_type=zipfile.ZIP_STORED)
            z.writestr(f"dataset/{n:03d}.txt", str(x.get("caption") or d.get("trigger") or "").strip() + "\n")
        z.writestr("README.txt", str(d.get("readme") or ""))
    if not n:
        os.remove(tmp.name); raise web.HTTPNotFound(text="none of the pictures are on this rental any more")
    stem = re.sub(r"[^\w-]+", "-", str(d.get("name") or "character")).strip("-").lower() or "character"
    resp = web.FileResponse(tmp.name, headers={"Content-Disposition": f'attachment; filename="{stem}-trainset-{n}.zip"', "Content-Type": "application/zip"})
    asyncio.get_event_loop().call_later(3600, lambda: os.path.exists(tmp.name) and os.remove(tmp.name))
    return resp


async def files_zip(req):
    """Download all: POST (a form, so the browser saves it as it arrives) payload = {name, files: [{filename, subfolder,
    type, as}]} → one .zip streamed straight to you — nothing is written to the rental's disk first (it may be nearly full),
    and the videos aren't squeezed again (they're stored as they are)."""
    import zipfile
    try:
        form = await req.post()
        d = json.loads(str(form.get("payload") or "{}"))
    except ValueError:
        raise web.HTTPBadRequest(text="bad list")
    files = [x for x in (d.get("files") or []) if isinstance(x, dict) and x.get("filename")][:2000]
    if not files: raise web.HTTPBadRequest(text="nothing to download")
    stem = re.sub(r"[^\w-]+", "-", str(d.get("name") or "videos")).strip("-")[:60] or "videos"
    resp = web.StreamResponse(headers={"Content-Type": "application/zip", "Content-Disposition": f'attachment; filename="{stem}.zip"'})
    await resp.prepare(req)

    class Sink:  # zipfile writes here; what it wrote goes out after each file
        def __init__(self): self.buf, self.n = [], 0
        def write(self, b): self.buf.append(bytes(b)); self.n += len(b); return len(b)
        def tell(self): return self.n
        def flush(self): pass
        def take(self):
            out = b"".join(self.buf); self.buf = []; return out

    sink, used, got = Sink(), set(), []
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for x in files:
            try: path = _file_of(x)
            except web.HTTPException: continue
            if x.get("type", "output") == "output" and not os.path.isfile(path):
                await _cloud_ensure_path(path)
            if not os.path.isfile(path): continue
            base = re.sub(r"[^\w .()-]+", "_", str(x.get("as") or os.path.basename(path))).strip() or os.path.basename(path)
            name, ext = os.path.splitext(base)
            if not ext: ext = os.path.splitext(path)[1]
            arc, k = f"{name}{ext}", 2
            while arc.lower() in used: arc, k = f"{name} ({k}){ext}", k + 1
            used.add(arc.lower())
            await asyncio.to_thread(z.write, path, arc)
            await resp.write(sink.take())
            got.append(f"{x.get('subfolder') or ''}/{x['filename']}")
    await resp.write(sink.take())
    await resp.write_eof()
    try:  # downloaded = a keeper at clean-up
        sn = _seen(); now = int(time.time())
        for k in got: sn.setdefault("files", {})[k] = [now, "dl"]
        _state_write("catalog_seen", sn)
    except Exception:  # noqa: BLE001
        pass
    return resp


# ------------------------------------------------------------------ character LoRA training (Krea 2, musubi-tuner)
MUSUBI = os.environ.get("H3_MUSUBI", "/opt/musubi-tuner")
MUSUBI_PY = os.environ.get("H3_MUSUBI_PY", "/opt/musubi-venv/bin/python")
TRAIN_DIR = os.environ.get("H3_TRAIN_DIR") or ("/workspace/h3-train" if os.path.isdir("/workspace") else os.path.join(WORK, "h3-train"))
TRAIN_FILES = {"dit": ("diffusion_models", "krea2_raw_bf16.safetensors"), "te": ("text_encoders", "qwen3vl_4b_bf16.safetensors"), "vae": ("vae", "qwen_image_vae.safetensors")}
TRAIN_JOBS: dict[str, dict] = {}


def _train_model(k: str) -> str:
    sub, name = TRAIN_FILES[k]
    return os.path.join(MODELS, sub, name)


def _train_missing() -> list[str]:
    out = [f"{TRAIN_FILES[k][1]}" for k in TRAIN_FILES if not os.path.isfile(_train_model(k))]
    if not os.path.isfile(os.path.join(MUSUBI, "src", "musubi_tuner", "krea2_train_network.py")): out.append("the trainer (musubi-tuner) — this image is older than the training update")
    return out


def _vram_mb() -> int:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
        return int(float(out[0]))
    except Exception:  # noqa: BLE001
        return 0


async def _train_run(job: dict, cmd: list[str], step: str, cwd: str):
    """one stage of the run, its output parsed for progress (tqdm "12/1500 [..., avr_loss=0.1]") and kept for the log"""
    job["step"] = step
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONPATH": os.path.join(MUSUBI, "src")}
    p = await asyncio.create_subprocess_exec(*cmd, cwd=cwd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
    job["pid"] = p.pid
    buf = b""
    while True:
        chunk = await p.stdout.read(4096)
        if not chunk: break
        buf += chunk
        parts = re.split(rb"[\r\n]", buf)
        buf = parts.pop()
        for raw in parts:
            line = raw.decode(errors="ignore").strip()
            if not line: continue
            m = re.search(r"(\d+)/(\d+) \[", line)
            if m and step == "training":
                job["done"], job["total"] = int(m.group(1)), int(m.group(2))
                lm = re.search(r"avr_loss=([\d.]+)", line)
                if lm: job["loss"] = float(lm.group(1))
                eta = re.search(r"<([\d:]+)", line)
                if eta: job["left"] = eta.group(1)
                continue
            job["log"] = (job.get("log", []) + [line[-300:]])[-80:]
    rc = await p.wait()
    job.pop("pid", None)
    if job.get("cancelled"): raise RuntimeError("cancelled")
    if rc != 0:
        tail = "\n".join(job.get("log", [])[-12:])
        raise RuntimeError(f"{step} stopped (exit {rc}):\n{tail}")


async def _train(job: dict, d: dict):
    try:
        miss = _train_missing()
        if miss: raise RuntimeError("Not on this rental yet: " + ", ".join(miss) + " — download “Character LoRA training” on the start page (Later → Download now)")
        name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(d.get("name") or "character")).strip("_")[:40] or "character"
        work = os.path.join(TRAIN_DIR, job["id"]); img_dir = os.path.join(work, "images"); cache = os.path.join(work, "cache"); out = os.path.join(work, "out")
        for x in (img_dir, cache, out): os.makedirs(x, exist_ok=True)
        n = 0
        train_paths = []
        for it in d.get("items") or []:
            try:
                if isinstance(it.get("file"), dict) and it["file"].get("type", "output") == "output":
                    train_paths.append(_file_of(it["file"]))
            except Exception: continue  # noqa: BLE001
        await _cloud_ensure_many(train_paths)
        for it in d.get("items") or []:
            try: src = _file_of(it["file"])
            except Exception: continue  # noqa: BLE001
            if not os.path.isfile(src): continue
            n += 1
            ext = os.path.splitext(src)[1].lower() or ".png"
            shutil.copyfile(src, os.path.join(img_dir, f"{n:03d}{ext}"))
            with open(os.path.join(img_dir, f"{n:03d}.txt"), "w") as f: f.write(str(it.get("caption") or d.get("trigger") or "").strip())
        if n < 5: raise RuntimeError(f"only {n} pictures — keep at least 5 (15–40 is the usual range)")
        steps = max(200, min(6000, int(d.get("steps") or 1500)))
        rank = max(8, min(128, int(d.get("rank") or 32)))
        toml = os.path.join(work, "dataset.toml")
        with open(toml, "w") as f:
            f.write(f'[general]\nresolution = [1024, 1024]\ncaption_extension = ".txt"\nbatch_size = 1\nenable_bucket = true\nbucket_no_upscale = false\n\n'
                    f'[[datasets]]\nimage_directory = "{img_dir}"\ncache_directory = "{cache}"\nnum_repeats = 1\n')
        job.update(pictures=n, total=steps, done=0)
        # the GPU is all the trainer's: ComfyUI lets go of every model first
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
                async with s.post(f"{COMFY}/free", json={"unload_models": True, "free_memory": True}) as r: await r.read()
        except Exception: pass  # noqa: BLE001
        sm = os.path.join(MUSUBI, "src", "musubi_tuner")
        await _train_run(job, [MUSUBI_PY, os.path.join(sm, "krea2_cache_latents.py"), "--dataset_config", toml, "--vae", _train_model("vae")], "reading the pictures", work)
        await _train_run(job, [MUSUBI_PY, os.path.join(sm, "krea2_cache_text_encoder_outputs.py"), "--dataset_config", toml, "--text_encoder", _train_model("te"), "--batch_size", "4"], "reading the captions", work)
        small = 0 < _vram_mb() < 30000
        cmd = [MUSUBI_PY, "-m", "accelerate.commands.launch", "--num_cpu_threads_per_process", "1", "--mixed_precision", "bf16", os.path.join(sm, "krea2_train_network.py"),
               "--dit", _train_model("dit"), "--vae", _train_model("vae"), "--dataset_config", toml, "--sdpa", "--mixed_precision", "bf16",
               "--fp8_base", "--fp8_scaled", "--gradient_checkpointing", *(["--blocks_to_swap", "10"] if small else []),
               "--timestep_sampling", "krea2_shift", "--weighting_scheme", "none",
               # plain AdamW: a LoRA's few weights need little memory, and bitsandbytes may not match CUDA 13. The learning rate
               # used to sit inside this comment, so training ran at musubi's default 2e-6 — 50× too low to learn a face.
               "--optimizer_type", "AdamW", "--learning_rate", str(d.get("lr") or 1e-4),
               "--max_data_loader_n_workers", "2", "--persistent_data_loader_workers",
               "--network_module", "networks.lora_krea2", "--network_dim", str(rank), "--network_alpha", str(rank),
               "--max_train_steps", str(steps), "--save_every_n_steps", str(max(100, steps // 3)), "--seed", "42",
               "--output_dir", out, "--output_name", name]
        await _train_run(job, cmd, "training", MUSUBI)
        made = os.path.join(out, f"{name}.safetensors")
        if not os.path.isfile(made): raise RuntimeError("training finished but no LoRA file came out")
        dest_dir = os.path.join(LORAS, "uploaded"); os.makedirs(dest_dir, exist_ok=True)
        fn = f"{name}_krea2_{time.strftime('%m%d%H%M')}.safetensors"
        shutil.copyfile(made, os.path.join(dest_dir, fn))
        rel = f"uploaded/{fn}"
        reg = load_reg(); reg[rel] = {"uploaded": True, "title": f"{d.get('name') or name} (trained here)", "base": "Krea 2", "trigger": str(d.get("trigger") or ""), "role": "character",
                                      "tips": {"weight": 1.0}, "trained": {"steps": steps, "pictures": n, "rank": rank, "at": int(time.time())}}; save_reg(reg)
        job.update(lora=rel, step="backing up")
        if await _backup_lora(os.path.join(dest_dir, fn)):
            reg = load_reg(); reg.setdefault(rel, {}).update(backed_up=True, on_drive=_proton_on()); save_reg(reg); job["backed_up"] = True
        job.update(status="done", step="done")
        shutil.rmtree(cache, ignore_errors=True)
    except Exception as e:  # noqa: BLE001
        job.update(status="cancelled" if job.get("cancelled") else "error", error=str(e)[:1500])


async def train_start(req):
    """POST {char_id, name, trigger, items: [{file, caption}], steps, rank} → a training run (one at a time)"""
    if any(j["status"] == "running" for j in TRAIN_JOBS.values()): return web.json_response({"error": "A LoRA is already training — wait for it or cancel it"}, status=409)
    d = await req.json()
    jid = uuid.uuid4().hex[:10]
    TRAIN_JOBS[jid] = job = {"id": jid, "status": "running", "step": "starting", "done": 0, "total": 0, "char_id": d.get("char_id"), "started": time.time()}
    _spawn(_train(job, d))
    return web.json_response({"id": jid})


async def train_status(req):
    if req.match_info.get("id") == "ready":  # what's missing before training can start
        return web.json_response({"missing": _train_missing(), "vram_mb": _vram_mb()})
    j = TRAIN_JOBS.get(req.match_info["id"])
    if not j: raise web.HTTPNotFound(text="no such training run")
    return web.json_response({k: v for k, v in j.items() if k != "pid"})


async def train_cancel(req):
    j = TRAIN_JOBS.get(req.match_info["id"])
    if not j: raise web.HTTPNotFound(text="no such training run")
    j["cancelled"] = True
    if j.get("pid"):
        import signal
        try: os.killpg(j["pid"], signal.SIGTERM)
        except OSError: pass
    return web.json_response({"ok": True})


_RESULT_ROOTS = {"output": OUTPUT, "input": INPUT}


def _export_results(z, files: bool = True):
    """your results (the Create / Edit / Animate feed) and the pictures your tabs are using, so a restore looks the same.
    files=False: only the list (jobs.json) — the files travel another way (Proton Drive's results folder)"""
    import zipfile
    jobs = _state_json("jobs", []) or []
    z.writestr("jobs.json", json.dumps(jobs))
    seen = set()
    def add(kind: str, sub: str, fn: str):
        if not files and kind != "input": return
        if kind not in _RESULT_ROOTS or not fn or (kind, sub, fn) in seen: return
        seen.add((kind, sub, fn))
        try: f = safe_join(_RESULT_ROOTS[kind], sub or "", fn)
        except web.HTTPException: return
        if os.path.isfile(f): z.write(f, f"results/{kind}/{sub + '/' if sub else ''}{fn}", compress_type=zipfile.ZIP_STORED)
    for j in jobs if isinstance(jobs, list) else []:
        for o in (j.get("outputs") or []) if isinstance(j, dict) else []:
            if isinstance(o, dict): add(str(o.get("type") or ""), str(o.get("subfolder") or ""), str(o.get("filename") or ""))
    # pictures named in your tab settings (Edit / Animate / Prompt inputs) — anything that is a file in the input folder
    def walk(v):
        if isinstance(v, dict): [walk(x) for x in v.values()]
        elif isinstance(v, list): [walk(x) for x in v]
        elif isinstance(v, str) and 3 < len(v) < 200 and "/" not in v and os.path.isfile(os.path.join(INPUT, v)): add("input", "", v)
    walk(_state_json("settings", {}))
    walk(_state_json("edit_chats", {}))  # the pictures your edit chats use


JOBS_KEEP = 6000  # result records kept (how each picture was made); the Studio keeps the same number


def _merge_list(have: list, incoming: list, key: str = "id") -> int:
    """add / update items by id (new ones go first, in their order); returns how many came in"""
    fresh, n = [], 0
    for x in incoming:
        if not isinstance(x, dict) or not x.get(key): continue
        n += 1
        i = next((j for j, y in enumerate(have) if isinstance(y, dict) and y.get(key) == x[key]), None)
        if i is None: fresh.append(x)
        else: have[i] = x
    have[:0] = fresh
    return n


def _import_extras(z, refused_ids: set | None = None, tick=None, pictures: bool = False) -> dict:
    """scenes, presets, prompt files and preferences from a project .zip (scenes of refused characters stay out).
    pictures=True ("Bring back old pictures"): only the results, how each was made, favourites and the catalog's records —
    none of the settings, prompt files, LoRAs, checkpoints or preferences of that older time"""
    names = set(z.namelist())
    got = {}
    if pictures:
        names = {n for n in names if n.startswith("results/") or n in ("jobs.json", "catalog_meta.json", "catalog_seen.json", "favorites.json", "input_sources.json")}
    def rd(n):
        try: return json.loads(z.read(n))
        except (KeyError, ValueError): return None
    sc = rd("scenes.json") if "scenes.json" in names else None
    if isinstance(sc, list) and refused_ids:
        sc = [x for x in sc if isinstance(x, dict) and not (set(x.get("cast") or []) & refused_ids)]
    if isinstance(sc, list) and sc:
        have = _state_json("scenes", []) or []
        got["scenes"] = _merge_list(have, sc); _state_write("scenes", have)
    for name in ("presets", "scene_presets", "lora_sets", "my_recipes", "favorites", "styles", "plans", "wave_presets", "qa_fix_queue"):
        d = rd(f"{name}.json") if f"{name}.json" in names else None
        if d is None: continue
        cur = _state_json(name)
        if isinstance(d, list): merged = cur if isinstance(cur, list) else []; _merge_list(merged, d) if all(isinstance(x, dict) and x.get("id") for x in d) else merged.extend(x for x in d if x not in merged)
        elif isinstance(d, dict):  # e.g. presets: {section: {name: values}} — merge inside each section, keep yours
            cur = cur if isinstance(cur, dict) else {}
            merged = {**cur, **{k: ({**cur[k], **v} if isinstance(v, dict) and isinstance(cur.get(k), dict) else v) for k, v in d.items()}}
        else: continue
        _state_write(name, merged); got[name] = True
    cm = rd("catalog_meta.json") if "catalog_meta.json" in names else None
    if isinstance(cm, dict) and cm:  # what each result was made from: yours stay, theirs are added
        cur = _state_json("catalog_meta", {}) or {}
        _state_write("catalog_meta", {**cm, **(cur if isinstance(cur, dict) else {})}); got["catalog"] = True
    cs = rd("catalog_seen.json") if "catalog_seen.json" in names else None
    if isinstance(cs, dict) and isinstance(cs.get("files"), dict):  # what you opened / downloaded on earlier rentals (clean-up keeps those)
        cur = _seen()
        _state_write("catalog_seen", {"since": min(float(cs.get("since") or time.time()), float(cur.get("since") or time.time())), "files": {**cs["files"], **(cur.get("files") or {})}})
    ins = rd("input_sources.json") if "input_sources.json" in names else None
    if isinstance(ins, dict) and ins:  # where earlier rentals' input copies came from (to make them again when needed)
        cur = _state_json("input_sources", {}) or {}
        _state_write("input_sources", {**ins, **(cur if isinstance(cur, dict) else {})})
    for name in ("timings", "notify", "site_addr"):  # (download "Later" is per rental: it doesn't travel in exports)
        d = rd(f"{name}.json") if f"{name}.json" in names else None
        if d is not None: _state_write(name, d); got[name] = True
    sm = rd("site_media.json") if "site_media.json" in names else None
    if isinstance(sm, dict) and sm:  # media_ids already uploaded to your site (carry across rentals)
        cur = _state_json(SITE_MEDIA, {}) or {}
        _state_write(SITE_MEDIA, {**sm, **(cur if isinstance(cur, dict) else {})}); got[SITE_MEDIA] = True
    ec = rd("edit_chats.json") if "edit_chats.json" in names else None
    if isinstance(ec, dict) and isinstance(ec.get("chats"), list):  # edit chats: yours stay, theirs are added
        cur = _state_json("edit_chats", {}) or {}
        cur = cur if isinstance(cur, dict) else {}
        have = cur.get("chats") if isinstance(cur.get("chats"), list) else []
        known = {c.get("id") for c in have if isinstance(c, dict)}
        add = [c for c in ec["chats"] if isinstance(c, dict) and c.get("id") not in known]
        if add: _state_write("edit_chats", {**ec, **cur, "chats": have + add}); got["edit_chats"] = len(add)
    pf = rd("prefs.json") if "prefs.json" in names else None
    if isinstance(pf, dict) and pf:  # where you were: each project's Create box, references, selected character, chats…
        cur = _state_json("prefs", {}) or {}
        cur = cur if isinstance(cur, dict) else {}
        now = time.time() * 1000
        # stamped "now" so the browser takes them over what it had (a fresh rental has nothing worth keeping)
        _state_write("prefs", {**cur, **{k: [v[0], now] for k, v in pf.items() if isinstance(v, list) and len(v) == 2}}); got["prefs"] = True
    for name in ("models", "loras"):  # your own checkpoints first, then LoRA library: merged, then missing files download
        d = rd(f"{name}.json") if f"{name}.json" in names else None
        if not isinstance(d, dict): continue
        cur = _state_json(name, {}) or {}
        cur = cur if isinstance(cur, dict) else {}
        gone = _forgotten(name)  # ones you removed since that export stay removed
        new = {k: v for k, v in d.items() if isinstance(v, dict) and k not in cur and k not in gone}
        merged = {**cur, **new}
        if new:
            _state_write(name, merged); got[name] = len(new)
        # Always fetch any missing files (even when models.json was already on disk after a restart)
        if merged:
            if name == "loras": _fetch_missing_loras(merged)
            else: _fetch_missing_models(merged)
    jb = rd("jobs.json") if "jobs.json" in names else None
    if isinstance(jb, list) and jb:
        have = _state_json("jobs", []) or []
        known = {x.get("id") for x in have if isinstance(x, dict)}
        new = [x for x in jb if isinstance(x, dict) and x.get("id") and x["id"] not in known and x.get("status") in ("done", "error", "cancelled")]
        if new:
            # an older export brings its jobs back too (how each picture was made — its prompt, LoRAs, settings): kept
            # alongside today's, not pushed out by them
            _state_write("jobs", sorted(have + new, key=lambda x: -(x.get("queuedAt") or 0))[:JOBS_KEEP]); got["results"] = len(new)
    for info in z.infolist():  # result files
        parts = info.filename.split("/")
        if len(parts) >= 3 and parts[0] == "results" and not info.is_dir() and tick: tick()
        if len(parts) >= 3 and parts[0] == "results" and parts[1] in _RESULT_ROOTS and not info.is_dir():
            try: dest = safe_join(_RESULT_ROOTS[parts[1]], *parts[2:])
            except web.HTTPException: continue
            if os.path.exists(dest): continue  # already here (never written over)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with z.open(info) as src, open(dest, "wb") as f: shutil.copyfileobj(src, f, 1 << 20)
    # your settings only come from the file when this rental has none yet — an older export must not undo today's
    st = rd("settings.json") if "settings.json" in names else None
    if isinstance(st, dict) and not _state_json("settings"): _state_write("settings", st); got["settings"] = True
    pk = rd("packs.json") if "packs.json" in names else None
    if isinstance(pk, dict) and isinstance(pk.get("packs"), list):
        d = _load_packs()
        os.makedirs(PACKS_DIR, exist_ok=True)
        for p_ in pk["packs"]:
            pid = str(p_.get("id") or "")
            if not PACK_ID.match(pid) or f"packs/{pid}.txt" not in names: continue
            with open(os.path.join(PACKS_DIR, pid + ".txt"), "wb") as f: f.write(z.read(f"packs/{pid}.txt"))
        n = _merge_list(d["packs"], [p_ for p_ in pk["packs"] if PACK_ID.match(str(p_.get("id") or ""))])
        if "settings.json" in names and isinstance(pk.get("active"), dict):  # a full restore: your chosen prompt files too
            d["active"].update({k: v for k, v in pk["active"].items() if k in STAGES})
        _save_packs(d); got["packs"] = n
        try: materialize_packs()
        except Exception as e:  # noqa: BLE001
            print("!! prompt packs:", e, flush=True)
    return got


_FETCHING: set = set()        # LoRAs (by file) being brought back
_FETCHING_MODELS: set = set()  # your own checkpoints (by CivitAI version) being brought back
_BG_SEM = asyncio.Semaphore(2)     # LoRAs coming back after a restore: two at a time
_MODEL_SEM = asyncio.Semaphore(2)  # Checkpoints get their own 2 slots so they never starve behind 80 LoRAs


async def _first_models_ready(job: dict):
    """a new rental: your LoRAs and checkpoints wait until the models that open the Studio are in — a restore used to start
    every one of them at once (8 connections each), next to the first models, and "Getting ready" crawled"""
    run = os.environ.get("H3_RUN", "/opt/h3/run")
    if not os.path.isfile(os.path.join(run, "downloads.json")): return  # no downloader here (your PC)
    t0 = time.time()
    while not os.path.isfile(os.path.join(run, "dl_first.done")) and time.time() - t0 < 3600:
        job["step"] = "waits for the first models"
        await asyncio.sleep(5)
    job.pop("step", None)


async def _bg_fetch(job: dict, url: str, release, now: bool = False, sem=None):
    try:
        if now: await lora_job(job, url)  # a job of yours is waiting for it: straight away
        else:
            await _first_models_ready(job)
            async with (sem or _BG_SEM): await lora_job(job, url)
    finally:
        release()


def _wave_civitai_priority_rank(rel: str) -> int:
    """Download active Wave checkpoints & LoRAs first on fresh rentals before older/unused library files."""
    base = os.path.basename(str(rel or "").replace("\\", "/")).lower()
    if base in (
        "fineporn_v_fp8.safetensors",
        "bss_desirex2_int8_convrot.safetensors",
        "hoseki_lustrousmix_animabasev1_v1.safetensors",
        "janima29b_v1.1_bf16.safetensors",
        "unholydesiremixdarkserenity_v3_anima.safetensors",
        "unholydesiremixsinister_v90.safetensors",
        "slivani-2.0-1280px.safetensors",
    ):
        return 0
    if base in {os.path.basename(v).lower() for v in _WAVE_LORAS.values()} or base in _WAVE_ANIME_PRIORITY_LORAS:
        return 1
    return 2


def _fetch_missing_models(reg: dict, now: bool = False):
    """your own checkpoints from an imported checkpoint: downloaded again in the background — once each, however many
    times a restore or an import asks. Pass now=True for explicit user Retry/Download clicks."""
    started, skipped = [], []
    for rel, info in sorted(reg.items(), key=lambda kv: (_wave_civitai_priority_rank(kv[0]), kv[0].lower())):
        vid = info.get("version_id")
        if not vid or os.path.isfile(os.path.join(MODELS, info.get("folder", "diffusion_models"), rel)):
            skipped.append(rel); continue
        if vid in _FETCHING_MODELS:
            skipped.append(rel); continue
        _FETCHING_MODELS.add(vid)
        jid = uuid.uuid4().hex[:10]
        LORA_JOBS[jid] = job = {
            "id": jid, "status": "running", "progress": 0.0, "from_import": not now,
            "title": info.get("title") or os.path.basename(rel), "version_id": vid, "target_rel": rel,
        }
        _spawn(_bg_fetch(job, f"https://civitai.com/api/download/models/{vid}", lambda v=vid: _FETCHING_MODELS.discard(v), now=now, sem=_MODEL_SEM))
        started.append(rel)
    return started, skipped


def _fetch_missing_loras(reg: dict, now: bool = False):
    """LoRAs from an imported checkpoint that aren't on this rental yet: download them in the background"""
    for rel, info in sorted(reg.items(), key=lambda kv: (_wave_civitai_priority_rank(kv[0]), kv[0].lower())):
        if os.path.isfile(os.path.join(LORAS, rel)) or rel in _FETCHING: continue
        _FETCHING.add(rel)
        vid = info.get("version_id")
        url = info.get("url") or (f"https://civitai.com/api/download/models/{vid}" if vid else "")
        if not url:
            if info.get("uploaded"): _spawn(_restore_lora(rel))  # yours (uploaded or trained here): from your drive
            else: _FETCHING.discard(rel)
            continue
        jid = uuid.uuid4().hex[:10]
        LORA_JOBS[jid] = job = {"id": jid, "status": "running", "progress": 0.0, "from_import": True, "title": info.get("title") or os.path.basename(rel)}
        _spawn(_bg_fetch(job, url, lambda r=rel: _FETCHING.discard(r), now))


def _import_zip(z, progress=None, mode: str = "all") -> dict:
    """a .zip from Export: characters (newer copies win), their pictures, and everything else it carries"""
    try: data = json.loads(z.read("characters.json"))
    except (KeyError, ValueError): raise ValueError("That isn't a characters file from Export (a .zip with characters.json inside)")
    incoming = data.get("characters") if isinstance(data, dict) else data
    if not isinstance(incoming, list): raise ValueError("No characters in that file")
    try: have = json.load(open(CHAR_FILE))
    except (OSError, ValueError): have = []
    files = [i for i in z.infolist() if not i.is_dir() and i.filename.split("/")[0] in ("pictures", "results")]
    done = [0]
    def tick(n=1):
        done[0] += n
        if progress: progress(done[0], len(files))
    tick(0)
    by_char: dict = {}
    for info in files:
        parts = info.filename.split("/")
        if len(parts) == 3 and parts[0] == "pictures": by_char.setdefault(parts[1], []).append(info)
    added = updated = kept_newer = 0; refused = []; refused_ids: set = set(); aged = []
    for c in incoming:
        if not isinstance(c, dict) or not KEPT_PATH_OK.match(str(c.get("id") or "")): continue
        cid = str(c["id"])
        pics = by_char.get(cid, [])
        if _no_age(c):  # no age set: an adult by default (an age under 18 is still refused below)
            c["age"] = DEFAULT_AGE; aged.append(c.get("name") or cid)
        if not _adult(c):
            refused.append(c.get("name") or cid); refused_ids.add(cid); tick(len(pics)); continue
        i = next((j for j, x in enumerate(have) if isinstance(x, dict) and str(x.get("id")) == cid), None)
        # an older copy (an export from before your latest changes) never replaces the newer one you have
        if i is not None and ((c.get("updatedAt") or 0) < (have[i].get("updatedAt") or 0) or mode == "pictures"):
            # (bringing back old pictures: a character you have stays exactly as it is; only missing ones come back)
            kept_newer += 1; tick(len(pics)); continue
        for info in pics:  # its pictures (the same file already here is skipped)
            name = info.filename.split("/")[2]
            if KEPT_PATH_OK.match(name):
                dest = safe_join(KEPT, "characters", cid, name)
                if not (os.path.isfile(dest) and os.path.getsize(dest) == info.file_size):
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with z.open(info) as src, open(dest, "wb") as f: shutil.copyfileobj(src, f, 1 << 20)
            tick()
        if i is not None: have[i] = c; updated += 1
        else: have.insert(0, c); added += 1
    with open(CHAR_FILE + ".tmp", "w") as f: json.dump(have, f)
    os.replace(CHAR_FILE + ".tmp", CHAR_FILE)
    extras = _import_extras(z, refused_ids, tick, pictures=mode == "pictures")
    if progress: progress(len(files), len(files))
    return {"ok": True, "added": added, "updated": updated, "kept_newer": kept_newer, "refused": refused, "aged": aged, "extras": extras}


async def characters_import(req):
    """a .zip from Export in one request (small files; the Studio sends big ones in pieces — see /studio-api/import/*)"""
    import io, zipfile
    body = await req.read()
    try:
        return web.json_response(_import_zip(zipfile.ZipFile(io.BytesIO(body))))
    except zipfile.BadZipFile:
        return web.json_response({"error": "That isn't a .zip file (or it didn't arrive whole)"}, status=400)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)


# ------------------------------------------------------------------ import in pieces, with progress
# The browser sends the file in pieces (several at once) — Cloudflare's secure link refuses one upload over 100 MB, and the
# pieces go faster — then the rental unpacks it from disk in the background while the browser shows the progress.
IMPORTS: dict = {}
IMPORT_DIR = os.path.join(WORK, "h3-imports")
MAIN_LOOP: list = []


_BG: set = set()  # background jobs, kept until they finish: asyncio only holds weak references to tasks, so one nobody
                  # keeps can be garbage-collected mid-run — its job would then say "running" forever


def _spawn(coro):
    """start a background task from the server's loop — or, from an import running in a worker thread, hand it to that loop"""
    try:
        t = asyncio.get_running_loop().create_task(coro)
        _BG.add(t); t.add_done_callback(_BG.discard)
        return t
    except RuntimeError:
        return asyncio.run_coroutine_threadsafe(coro, MAIN_LOOP[0])


async def import_start(req):
    d = await req.json()
    size = int(d.get("size") or 0)
    if size <= 0: return web.json_response({"error": "Empty file"}, status=400)
    os.makedirs(IMPORT_DIR, exist_ok=True)
    free = shutil.disk_usage(IMPORT_DIR).free
    if size * 2.2 > free:  # the .zip plus what comes out of it
        return web.json_response({"error": f"Not enough disk on this rental: the file needs about {size * 2.2 / 2**30:.1f} GB, {free / 2**30:.1f} GB is free"}, status=507)
    for k, v in list(IMPORTS.items()):  # tidy old ones
        if time.time() - v["at"] > 6 * 3600:
            try: os.remove(v["path"])
            except OSError: pass
            IMPORTS.pop(k, None)
    iid = uuid.uuid4().hex[:12]
    path = os.path.join(IMPORT_DIR, iid + ".zip")
    with open(path, "wb") as f: f.truncate(size)
    IMPORTS[iid] = {"path": path, "size": size, "got": 0, "state": "uploading", "done": 0, "total": 0, "name": str(d.get("name") or "")[:120], "at": time.time(),
                    "mode": "pictures" if d.get("mode") == "pictures" else "all"}
    return web.json_response({"id": iid, "chunk": 16 * 1024 * 1024})


async def import_chunk(req):
    it = IMPORTS.get(req.match_info["id"])
    if not it or it["state"] != "uploading": raise web.HTTPNotFound()
    off = int(req.query.get("offset") or -1)
    if off < 0 or off >= it["size"]: raise web.HTTPBadRequest()
    body = await req.read()
    if off + len(body) > it["size"]: raise web.HTTPBadRequest()
    def write():
        with open(it["path"], "r+b") as f: f.seek(off); f.write(body)
    await asyncio.to_thread(write)
    it["got"] += len(body); it["at"] = time.time()
    return web.json_response({"ok": True})


async def import_finish(req):
    it = IMPORTS.get(req.match_info["id"])
    if not it: raise web.HTTPNotFound()
    if it["state"] == "uploading":
        it["state"] = "unpacking"
        MAIN_LOOP[:] = [asyncio.get_running_loop()]
        asyncio.get_running_loop().run_in_executor(None, _import_run, it)
    return web.json_response({"ok": True})


def _import_run(it):
    import zipfile
    def progress(done, total): it.update(done=done, total=total)
    try:
        with zipfile.ZipFile(it["path"]) as z: it["result"] = _import_zip(z, progress, it.get("mode") or "all")
        it["state"] = "done"
    except zipfile.BadZipFile:
        it.update(state="error", error="That isn't a .zip file (or it didn't arrive whole — try again)")
    except Exception as e:  # noqa: BLE001
        it.update(state="error", error=str(e)[:400])
    finally:
        try: os.remove(it["path"])
        except OSError: pass


def _restoring() -> bool:
    """an import or a drive restore is still bringing files in (results may still be arriving)"""
    return any(v.get("state") in ("finding", "fetching", "waiting", "unpacking") or v.get("results") == "copying" for v in IMPORTS.values())


async def results_missing(req):
    """POST {files: [{subfolder, filename}]} → which of these result files aren't on this rental (and aren't in the lazy cloud index)."""
    d = await req.json()
    missing = []
    for f in (d.get("files") or [])[:5000]:
        if not isinstance(f, dict): continue
        sub, fn = str(f.get("subfolder") or ""), str(f.get("filename") or "")
        if not fn or "/" in fn: continue
        try: p = safe_join(OUTPUT, sub, fn) if sub else safe_join(OUTPUT, fn)
        except web.HTTPException: continue
        if not os.path.exists(p) and not _cloud_has_path(p): missing.append({"subfolder": sub, "filename": fn})
    return web.json_response({"missing": missing, "restoring": _restoring()})


async def import_status(req):
    it = IMPORTS.get(req.match_info["id"])
    if not it: raise web.HTTPNotFound()
    return web.json_response({**{k: it.get(k) for k in ("state", "size", "got", "done", "total", "result", "error", "name", "source", "results", "res_mode", "res_cloud", "res_saved_bytes", "res_thumbs")}, "cloud": _cloud()})


async def import_latest(req):
    """the import running (or just finished) on this rental — the startup screen and the Studio both show it"""
    if not IMPORTS: return web.json_response(None)
    iid, it = max(IMPORTS.items(), key=lambda kv: kv[1]["at"])
    return web.json_response({"id": iid, **{k: it.get(k) for k in ("state", "size", "got", "done", "total", "result", "error", "name", "source", "results", "res_mode", "res_total", "res_have", "res_cloud", "res_saved_bytes", "res_thumbs", "res_start", "res_at", "res_own", "res_bundle", "res_bundle_got", "res_bundle_size")}, "cloud": _cloud()})


# ------------------------------------------------------------------ download switches ("later" / "Download now")
LATER_FILE = os.path.join(STATE, "download_later.json")
H3_RUN = os.environ.get("H3_RUN", "/opt/h3/run")
# groups that only work with another one in (Krea 2 RAW uses the Krea 2 text encoder and VAE)
NEEDS = {"kedit": ["image"], "kedit2": ["image"], "eros": ["video"], "ph3": ["video"], "kdepth": ["image"], "hmotion": ["video"], "hreal": ["video"], "csheet": ["image", "kedit"], "bfs": ["image"]}


async def downloads_later(req):
    """{group, later: bool} — leave a model group out of this rental's download (and the next ones'), or fetch it now.
    {group, next: true} — fetch it now AND move it to the front of the queue (right after the first group)."""
    d = await req.json()
    gid, later, nxt_req = str(d.get("group") or ""), bool(d.get("later")), bool(d.get("next"))
    remove = bool(d.get("remove"))  # {group, remove: true}: Later, and its files come off this disk (Storage → clean-up)
    if remove: later = True
    if nxt_req: later = False
    try:
        groups = json.load(open(os.path.join(H3_RUN, "downloads.json"))).get("groups") or []
    except (OSError, ValueError):
        groups = []
    ids = [g["id"] for g in groups]
    if gid not in ids:
        return web.json_response({"error": "No such download group"}, status=404)
    if ids and gid == ids[0]:
        return web.json_response({"error": "The first group opens the Studio, so it always downloads"}, status=400)
    try:
        cur = json.load(open(LATER_FILE))
    except (OSError, ValueError):
        cur = {}
    lat, now = set(cur.get("later") or []), set(cur.get("now") or [])
    nxt = [x for x in (cur.get("next") or []) if x in ids]
    touched = {gid}
    if later:  # anything that needs this group goes too
        touched |= {k for k, v in NEEDS.items() if gid in v and k in ids}
    else:      # and anything this group needs comes along
        touched |= {x for x in NEEDS.get(gid, []) if x in ids}
    for x in touched:
        (lat.add if later else lat.discard)(x); (now.discard if later else now.add)(x)
    if later:
        nxt = [x for x in nxt if x not in touched]
    elif nxt_req:  # what it needs goes first (Krea 2 before Krea 2 RAW), then the group itself
        front = [x for x in NEEDS.get(gid, []) if x in ids] + [gid]
        nxt = front + [x for x in nxt if x not in front]
    os.makedirs(STATE, exist_ok=True)
    tmp = LATER_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({**({"preset": cur["preset"]} if cur.get("preset") else {}), "later": sorted(lat), "now": sorted(now), "next": nxt, **({"remove": sorted(set(cur.get("remove") or []) | touched)} if remove else {})}, f)
    os.replace(tmp, LATER_FILE)
    # the downloader picks the change up within a few seconds; if it isn't running any more, start it again
    alive = False
    try:
        pid = int(open(os.path.join(H3_RUN, "downloader.pid")).read().strip())
        os.kill(pid, 0); alive = True
    except (OSError, ValueError):
        pass
    if (not later or remove) and not alive and os.path.exists("/opt/h3/downloader.py"):
        env = {**os.environ, "COMFY_DIR": COMFY_DIR, "H3_RUN": H3_RUN, "SPEED_CHECK_SECONDS": "999999"}
        subprocess.Popen(["python", "/opt/h3/downloader.py", "/opt/h3/models.txt"], env=env, start_new_session=True,
                         stdout=open("/var/log/downloader.log", "a"), stderr=subprocess.STDOUT)
    return web.json_response({"ok": True, "changed": sorted(touched), "later": later, "next": nxt})


async def downloads_preset(req):
    """{preset} — what this rental is for (realistic / anime / + video…): its model groups come first and the rest wait as
    Later; kept for your next rentals. Your own Later / Download now presses start over so the preset decides."""
    d = await req.json()
    pid = str(d.get("preset") or "all").strip().lower()
    if not re.fullmatch(r"[a-z_]{2,20}", pid): return web.json_response({"error": "No such preset"}, status=400)
    try: cur = json.load(open(LATER_FILE))
    except (OSError, ValueError): cur = {}
    out = {k: v for k, v in cur.items() if k not in ("later", "now", "next")}
    out["preset"] = pid
    os.makedirs(STATE, exist_ok=True)
    tmp = LATER_FILE + ".tmp"
    with open(tmp, "w") as f: json.dump(out, f)
    os.replace(tmp, LATER_FILE)
    alive = False
    try: os.kill(int(open(os.path.join(H3_RUN, "downloader.pid")).read().strip()), 0); alive = True
    except (OSError, ValueError): pass
    if not alive and os.path.exists("/opt/h3/downloader.py"):
        env = {**os.environ, "COMFY_DIR": COMFY_DIR, "H3_RUN": H3_RUN, "SPEED_CHECK_SECONDS": "999999"}
        subprocess.Popen(["python", "/opt/h3/downloader.py", "/opt/h3/models.txt"], env=env, start_new_session=True,
                         stdout=open("/var/log/downloader.log", "a"), stderr=subprocess.STDOUT)
    return web.json_response({"ok": True, "preset": pid})


# ------------------------------------------------------------------ voice: speech → text on this rental (Whisper)
WHISPER_ID = os.environ.get("STUDIO_WHISPER", "openai/whisper-large-v3-turbo")
WHISPER = {"pipe": None, "used": 0.0, "lock": None}


def _whisper_load():
    import torch  # noqa: PLC0415 — only when someone actually talks
    from transformers import pipeline  # noqa: PLC0415
    from huggingface_hub import snapshot_download  # noqa: PLC0415
    tok = next((k for k in re.split(r"[\s,;]+", f"{os.environ.get('HF_TOKENS', '')},{os.environ.get('HF_TOKEN', '')}") if k.startswith("hf_")), None)  # sent to huggingface.co only
    path = snapshot_download(WHISPER_ID, cache_dir=os.path.join(MODELS, "whisper"), token=tok,
                             allow_patterns=["*.json", "*.safetensors", "*.txt", "*.model", "*.tiktoken"])
    cuda = torch.cuda.is_available()
    return pipeline("automatic-speech-recognition", model=path, torch_dtype=torch.float16 if cuda else torch.float32, device="cuda:0" if cuda else "cpu")


def _whisper_run(audio: bytes, lang: str | None) -> str:
    if WHISPER["pipe"] is None: WHISPER["pipe"] = _whisper_load()
    WHISPER["used"] = time.time()
    kw = {"generate_kwargs": {"task": "transcribe", **({"language": lang} if lang else {})}, "chunk_length_s": 30, "batch_size": 4}
    out = WHISPER["pipe"](audio, **kw)
    return str((out.get("text") if isinstance(out, dict) else out) or "").strip()


async def _whisper_idle():
    """give the GPU memory back after 5 quiet minutes"""
    while True:
        await asyncio.sleep(60)
        if WHISPER["pipe"] is not None and time.time() - WHISPER["used"] > 300:
            WHISPER["pipe"] = None
            try:
                import gc, torch  # noqa: PLC0415, E401
                gc.collect(); torch.cuda.empty_cache()
            except Exception:  # noqa: BLE001
                pass


async def transcribe(req):
    """POST the recorded audio (webm/ogg/wav…) → {"text": …}. First use downloads Whisper (~1.6 GB)."""
    audio = await req.read()
    if len(audio) < 800: return web.json_response({"error": "Didn't catch anything — hold the mic a bit longer"}, status=400)
    if len(audio) > 40 * 1024 * 1024: return web.json_response({"error": "That recording is too long (max ~10 minutes)"}, status=413)
    if WHISPER["lock"] is None: WHISPER["lock"] = asyncio.Lock()
    async with WHISPER["lock"]:
        try:
            text = await asyncio.get_running_loop().run_in_executor(None, _whisper_run, audio, req.query.get("lang") or None)
        except Exception as e:  # noqa: BLE001
            return web.json_response({"error": f"Speech to text failed: {type(e).__name__}: {str(e)[:200]}"}, status=500)
    return web.json_response({"text": text})


# ------------------------------------------------------------------ your site: send finished characters as drafts
# The "Character factory -> site" API (see the integration spec): PUT the character, upload each file through a
# pre-signed slot, attach avatar / cover / reference pictures, PUT each photo set. Everything lands as a draft. The key
# comes from the template (SITE_FACTORY_TOKEN) or is pasted into the Studio (kept like the CivitAI key, never exported).
SITE_KEY_FILE = os.path.join(STATE, "site_key")
SITE_MEDIA = "site_media"  # state: {"<site_url>|<external_id>|<sha1>": media_id} — cached across rentals
_SITE_MEDIA_LOCK = asyncio.Lock()
SITE_JOBS: dict[str, dict] = {}


def site_cfg() -> dict:
    saved = {}
    try:
        with open(SITE_KEY_FILE) as f: saved = json.load(f)
    except (OSError, ValueError):
        pass
    # the address isn't written in the code: the template (SITE_FACTORY_URL), or the one you saved in the Studio — kept
    # with your settings (state "site_addr", travels in exports/backups, unlike the key)
    addr = _state_json("site_addr", {}) or {}
    url = (os.environ.get("SITE_FACTORY_URL") or saved.get("url") or (addr.get("url") if isinstance(addr, dict) else "") or "").rstrip("/")
    key = os.environ.get("SITE_FACTORY_TOKEN") or saved.get("key") or ""
    return {"url": url, "key": key, "source": "template" if os.environ.get("SITE_FACTORY_TOKEN") else ("studio" if saved.get("key") else None)}


async def site_config(req):
    if req.method == "GET":
        c = site_cfg()
        return web.json_response({"url": c["url"], "set": bool(c["key"]), "source": c["source"]})
    if req.method == "DELETE":
        if os.path.exists(SITE_KEY_FILE): os.remove(SITE_KEY_FILE)
        return web.json_response({"ok": True})
    d = await req.json()
    cur = {}
    try:
        with open(SITE_KEY_FILE) as f: cur = json.load(f)
    except (OSError, ValueError):
        pass
    if d.get("url"):
        if not re.match(r"^(https://[\w.-]+|http://(127\.0\.0\.1|localhost):\d+)(/[\w./-]*)?$", str(d["url"]).strip()): raise web.HTTPBadRequest(text="The address must start with https://")
        cur["url"] = str(d["url"]).strip().rstrip("/")
        os.makedirs(STATE, exist_ok=True)
        _state_write("site_addr", {"url": cur["url"]}); set_last_change()
    if d.get("key"):
        k = str(d["key"]).strip()
        if not re.fullmatch(r"[\w.-]{16,200}", k): raise web.HTTPBadRequest(text="That doesn't look like an API key")
        cur["key"] = k
    os.makedirs(STATE, exist_ok=True)
    fd = os.open(SITE_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f: json.dump(cur, f)
    return web.json_response({"ok": True})


async def _site_call(s, method: str, path: str, body=None) -> tuple[int, object]:
    c = site_cfg()
    if not c["key"]: raise RuntimeError("No site key yet — add it under ⋯ → Your site")
    if not c["url"]: raise RuntimeError("No site address yet — paste your site's API address under ⋯ → Your site")
    url = c["url"] + path
    for attempt in range(3):
        try:
            async with s.request(method, url, json=body, headers={"Authorization": f"Bearer {c['key']}", "Accept": "application/json"}) as r:
                txt = await r.text()
                try: data = json.loads(txt) if txt else None
                except ValueError: data = txt[:500]
                if r.status in (429, 502, 503, 504) and attempt < 2:
                    await asyncio.sleep(2 * (attempt + 1)); continue
                return r.status, data
        except aiohttp.ClientError as e:
            if attempt == 2: raise RuntimeError(f"Couldn't reach the site: {e}") from None
            await asyncio.sleep(2)
    return 0, None


async def site_pull(req):
    """what the site has for characters you sent (name, age, profile, persona, voice notes) — so a Studio that lost its
    changes (drive full, another rental) can take them back. ?ids=a,b (Studio character ids)"""
    ids = [x for x in (req.query.get("ids") or "").split(",") if x][:200]
    out = {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        async def one(cid):
            try:
                st, data = await _site_call(s, "GET", f"/characters/{quote('h3-' + cid)}")
                if st != 200 or not isinstance(data, dict): out[cid] = {"missing": True, "status": st}; return
                ch = data.get("character") if isinstance(data.get("character"), dict) else data
                prof = ch.get("profile") if isinstance(ch.get("profile"), dict) else {}
                out[cid] = {"name": ch.get("name"), "age": ch.get("age"), "tags": ch.get("tags"),
                            "bio": prof.get("bio"), "personality": prof.get("personality"), "backstory": prof.get("backstory"), "greeting": prof.get("greeting"),
                            "persona": ch.get("persona_prompt"), "voice_notes": ch.get("voice_notes"), "status": ch.get("status") or ch.get("visibility")}
            except RuntimeError as e:
                out[cid] = {"error": str(e)[:200]}
        sem = asyncio.Semaphore(6)
        async def lim(cid):
            async with sem: await one(cid)
        await asyncio.gather(*(lim(c) for c in ids))
    return web.json_response(out)


async def site_test(req):
    """what the site answers: the API root and a character that doesn't exist — so the report shows the real shapes"""
    out = {"url": site_cfg()["url"]}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        # one character you already sent, as the site stores it: shows every field the site has (to fill more of them)
        sent_id = None
        try:
            for c in json.load(open(CHAR_FILE)):
                if isinstance(c, dict) and ((c.get("site") or {}).get("sent") or {}).get("ok"): sent_id = c.get("id"); break
        except (OSError, ValueError):
            pass
        probes = [("root", ""), ("character", "/characters/h3-connection-test")] + ([("sent_character", f"/characters/{quote('h3-' + sent_id)}")] if sent_id else [])
        # what the site offers for Live Action / Live Stream (whatever shape the developer gave it): its docs and the live pack
        probes += [("openapi", "/openapi.json"), ("live_docs", "/live"), ("live_schema", "/live/schema")] + ([("sent_character_live", f"/characters/{quote('h3-' + sent_id)}/live")] if sent_id else [("test_character_live", "/characters/h3-connection-test/live")])
        for label, path in probes:
            try:
                st, data = await _site_call(s, "GET", path)
                out[label] = {"status": st, "body": data if isinstance(data, (dict, list)) and len(json.dumps(data)) < (20000 if label in ("sent_character", "openapi", "live_docs", "live_schema") or label.endswith("_live") else 3000) else str(data)[:600]}
            except RuntimeError as e:
                out[label] = {"error": str(e)}
        # the upload path, end to end, with a REAL picture (a character's front picture, the way a send prepares it):
        # the slot, then the file to the link it hands out, timed — a tiny test file would pass no matter what
        up: dict = {}
        try:
            front = None
            try:
                for c in json.load(open(CHAR_FILE)):
                    ref = (c.get("views") or {}).get("front") if isinstance(c, dict) else None
                    if isinstance(ref, dict) and ref.get("filename") and os.path.isfile(_file_of(ref)):
                        front = _file_of(ref)
                        if c.get("id") == req.query.get("char"): break
            except (OSError, ValueError):
                pass
            if not front: raise RuntimeError("no character with a front picture to test with")
            body, ct, name = await asyncio.to_thread(_site_ready_file, front)
            up["file"] = f"{os.path.basename(front)} ({os.path.getsize(front) // 1024} KB) sent as {name} ({len(body) // 1024} KB)"
            t0 = time.time()
            mid, host = await _site_send_one(s, body, ct, name)
            up.update(link_host=host, put={"status": 200}, seconds=round(time.time() - t0, 1), media_id=mid)
        except RuntimeError as e:
            up["error"] = str(e)
        out["upload"] = up
    ok = any(isinstance(v, dict) and v.get("status") in (200, 204, 404) for k, v in out.items() if k != "upload")
    out["ok"] = ok
    return web.json_response(out)


def _file_of(ref: dict) -> str:
    return safe_join(folder(ref.get("type", "output")), ref.get("subfolder", ""), ref["filename"])


SITE_UPLOAD_SECS = 50  # the site cuts any upload still sending after about a minute
SITE_UPLOAD_PARALLEL = 3  # a few files at a time, not all at once
SITE_MAX_SIDE = 2048


def _site_ready_file(path: str) -> tuple[bytes, str, str]:
    """a picture as the site wants it: JPEG at quality 90 (WebP when it has see-through parts), at most 2048 px on its long
    side — a fraction of a big PNG, so it's sent well inside the site's time limit. Videos and anything else go as they are."""
    import io, mimetypes
    name = os.path.basename(path)
    ct = mimetypes.guess_type(path)[0] or "application/octet-stream"
    if not ct.startswith("image/") or ct == "image/gif":
        with open(path, "rb") as f: return f.read(), ct, name
    from PIL import Image
    with Image.open(path) as im:
        im.load()
        if max(im.size) > SITE_MAX_SIDE:
            k = SITE_MAX_SIDE / max(im.size)
            im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
        clear = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
        if clear and im.convert("RGBA").getextrema()[3][0] < 255:
            buf = io.BytesIO(); im.convert("RGBA").save(buf, "WEBP", quality=90, method=4)
            return buf.getvalue(), "image/webp", os.path.splitext(name)[0] + ".webp"
        buf = io.BytesIO(); im.convert("RGB").save(buf, "JPEG", quality=90, optimize=True, progressive=True)
        return buf.getvalue(), "image/jpeg", os.path.splitext(name)[0] + ".jpg"


async def _site_send_one(s, body: bytes, ct: str, name: str) -> tuple[str, str]:
    """one file: ask for an upload slot, send the file to its link with the method and headers the slot names (under the
    site's time limit), then confirm it. A failure gets a NEW slot — the old link is never retried. Returns (media_id, host).
    The slot: {media_id, upload_url, upload_method, upload_headers, confirm: "PUT /api/factory/uploads/<id>", expires_at};
    the storage answers {"storageId": ...}, which the confirm call needs (422 without it)."""
    last, timed_out = "", False
    for attempt in range(3):
        code, slot = await _site_call(s, "POST", "/uploads", {"filename": name, "content_type": ct, "size": len(body)})
        if code not in (200, 201) or not isinstance(slot, dict):
            last = f"upload slot refused ({code}): {_site_err(slot)}"
            if code in (429, 500, 502, 503, 504): await asyncio.sleep(3 * (attempt + 1)); continue
            raise RuntimeError(last)
        put = slot.get("upload_url") or slot.get("url") or slot.get("put_url") or slot.get("uploadUrl")
        mid = slot.get("media_id") or slot.get("mediaId") or slot.get("id")
        if not put or not mid: raise RuntimeError(f"upload slot without a link or media_id: {str(slot)[:300]}")
        host = urlparse(put).netloc or put[:60]
        method = str(slot.get("upload_method") or "PUT").upper()
        extra = slot.get("upload_headers") if isinstance(slot.get("upload_headers"), dict) else slot.get("headers") if isinstance(slot.get("headers"), dict) else {}
        headers = {"Content-Type": ct, "Content-Length": str(len(body)), **{k: str(v) for k, v in extra.items()}}
        try:
            async with s.request(method, put, data=body, headers=headers, timeout=aiohttp.ClientTimeout(total=SITE_UPLOAD_SECS)) as r:
                txt = await r.text()
                if r.status in (200, 201, 204):
                    try: up = json.loads(txt) if txt else {}
                    except ValueError: up = {}
                    sid = (up.get("storageId") or up.get("storage_id")) if isinstance(up, dict) else None
                    conf = str(slot.get("confirm") or "").strip()
                    if conf:  # "PUT /api/factory/uploads/<id>" — _site_call already adds the factory's base path
                        cm, _, cpath = conf.partition(" ")
                        base = urlparse(site_cfg()["url"]).path.rstrip("/")
                        if base and cpath.startswith(base): cpath = cpath[len(base):]
                        ccode, cres = await _site_call(s, cm.upper() or "PUT", cpath or f"/uploads/{mid}", {"media_id": mid, **({"storage_id": sid} if sid else {})})
                        if ccode not in (200, 201, 204): raise RuntimeError(f"the site didn't confirm {name} ({ccode}): {_site_err(cres)}")
                    elif slot.get("complete_url"):  # the older protocol
                        await _site_call(s, "POST", str(slot["complete_url"]).replace(site_cfg()["url"], ""), {"media_id": mid})
                    return str(mid), host
                last = f"upload of {name} ({len(body) // 1024} KB) to {host} failed ({r.status}, {method}): {txt[:200]}"
                timed_out = False
                if r.status not in (408, 429, 500, 502, 503, 504): break
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            timed_out = isinstance(e, asyncio.TimeoutError) or "timeout" in type(e).__name__.lower()
            last = f"upload of {name} ({len(body) // 1024} KB) to {host} didn't finish within {SITE_UPLOAD_SECS} s: {type(e).__name__} {e}"[:300]
        await asyncio.sleep(2 * (attempt + 1))
    raise RuntimeError(last + (" — the site cuts uploads that take longer than about a minute; a slow connection on this rental, or the site's side" if timed_out else ""))


# the site's API breaks (500) on curly quotes and dashes in text, so every string sent is made plain first
_PLAIN = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u2032": "'", "\u201c": '"', "\u201d": '"', "\u201e": '"',
                        "\u201f": '"', "\u2033": '"', "\u2013": "-", "\u2014": " - ", "\u2026": "...", "\u00a0": " ", "\u202f": " "})


def _plain(v):
    if isinstance(v, str): return re.sub(r"[ \u00a0]*\u2014[ \u00a0]*", " - ", v).translate(_PLAIN)
    if isinstance(v, list): return [_plain(x) for x in v]
    if isinstance(v, dict): return {k: _plain(x) for k, x in v.items()}
    return v


# The site refuses a persona that sets how long her messages are ("keep it brief", "short replies", "match their
# length"): length comes from her texting style on its side. Sentences like that are taken out before sending.
_LENGTH_RULE = re.compile(r"\b(keep (it|things|messages|replies|your (replies|messages|answers))? ?(brief|short|concise)|brief(ly)?\b.{0,20}\b(repl|message|answer|text)|short (replies|messages|answers|texts)|(one|two|1|2|a few|1-2|one or two|one to (two|three)) (short )?(sentences?|lines?)( (max|at most|long))?|match (their|his|the other person's|the user's) (length|energy and length)|mirror (their|the user's) (length|message length)|(reply|replies|messages?|answers?|texts?) (are|stay|should be|kept) (short|brief|concise)|never (write|send) (long|walls of text)|no (long|walls of) (messages|paragraphs|text)|under \d+ words|concise)\b", re.I)
_TEXTING = {"texts": {"one", "one_or_two", "two", "two_or_three"}, "length": {"short", "medium", "long"}, "emoji": {"none", "rare", "some", "often"},
            "casing": {"lowercase", "lowercase_names", "sentence"}, "slang": {"none", "some", "lots"}, "swearing": {"none", "light", "heavy"},
            "exclaim": {"rare", "bubbly"}, "questions": {"rarely", "sometimes", "most"}, "tone": {"sweet", "playful", "bratty"},
            "forward": {"waits", "steers"}, "goodbye": {"lets_go", "resists_once"}, "useName": {"never", "sometimes"}}
_VOICES = {"matilda", "jessica", "lily", "sarah", "laura", "bella", "alice"}


# Child-associated emojis refused by the site (studio-api.md)
_CHILD_EMOJI = {0x1F476, 0x1F467, 0x1F466, 0x1F9D2, 0x1F37C, 0x1F9F8, 0x1F36D, 0x1F392, 0x1F3EB, 0x1F6B8, 0x1F47C, 0x1F6BC, 0x1FA80, 0x1FA81, 0x1F9C3}


def _is_emoji_base(cp: int) -> bool:
    return (
        0x1F000 <= cp <= 0x1FAFF
        or 0x2600 <= cp <= 0x27BF
        or 0x2300 <= cp <= 0x23FF
        or 0x2B00 <= cp <= 0x2BFF
        or 0x2194 <= cp <= 0x21AA
        or 0x25AA <= cp <= 0x25FE
        or cp in (0x00A9, 0x00AE, 0x203C, 0x2049, 0x2122, 0x2139, 0x3030, 0x303D, 0x3297, 0x3299)
    )


def _site_emoji(e: str) -> bool:
    """one valid emoji accepted by the site (any single emoji, including skin tones / VS16 / ZWJ sequences such as ❤️‍🔥,
    excluding child-associated emojis refused by the site)"""
    if not e or any(ch.isspace() for ch in e): return False
    cps = [ord(ch) for ch in e]
    if any(cp in _CHILD_EMOJI for cp in cps): return False
    # Keycap sequence: [0-9#*] + optional VS16 + U+20E3
    if cps[-1] == 0x20E3 and len(cps) in (2, 3) and cps[0] in (*range(0x30, 0x3A), 0x23, 0x2A) and (len(cps) == 2 or cps[1] == 0xFE0F):
        return True
    # Regional indicator flag pair
    if len(cps) == 2 and all(0x1F1E6 <= cp <= 0x1F1FF for cp in cps):
        return True
    # Single emoji or ZWJ-joined sequence (each segment has one base emoji + optional VS15/VS16/skin-tone/tag modifiers)
    segs = e.split("\u200d")
    if not segs or len(segs) > 4 or any(not seg for seg in segs): return False
    for seg in segs:
        base = [ord(ch) for ch in seg if ord(ch) not in (0xFE0F, 0xFE0E) and not (0x1F3FB <= ord(ch) <= 0x1F3FF) and not (0xE0020 <= ord(ch) <= 0xE007F)]
        if len(base) != 1 or not _is_emoji_base(base[0]): return False
    return True


def _site_block(site: dict, cosplay: bool) -> dict:
    """Studio's profile fields → the factory API's "site" object (cells capped at the site's limits; only what's filled).
    levels and speech_voice are settings an admin can also change on the site: the site keeps its own when they're left
    out, so they go only when written (seven names / a known preset)."""
    def cell(k: str, n: int | None = None) -> str:
        v = str(site.get(k) or "").strip()
        return v[:n].rsplit(" ", 1)[0] if n and len(v) > n else v
    out: dict = {}
    for key, src, n in (("tagline", "tagline", 120), ("occupation", "occupation", 40), ("status_line", "statusLine", 40), ("voice_line", "voiceLine", None),
                        ("ethnicity", "ethnicity", 40), ("language", "language", 40), ("hobbies", "hobbies", 160)):
        if cell(src): out[key] = cell(src, n)
    if cosplay: out["category"] = "cosplay"
    tx = {k: str(v) for k, v in (site.get("texting") or {}).items() if str(v) in _TEXTING.get(k, set())}
    emo = [e for e in (str(x).strip() for x in (site.get("signatureEmojis") or [])) if e and _site_emoji(e)][:5]
    if emo: tx["signatureEmoji"] = emo
    if tx: out["texting"] = tx
    sheet = {k: cell(src) for k, src in (("likes", "likes"), ("setting", "setting"), ("relationship", "relationship"), ("inBed", "inBed"), ("scenario", "scenario")) if cell(src)}
    ppl = [{"name": str(p.get("name", ""))[:40], "relation": str(p.get("relation", ""))[:40], "note": str(p.get("note", ""))[:160]}
           for p in (site.get("people") or []) if isinstance(p, dict) and str(p.get("name", "")).strip()][:3]
    if ppl: sheet["people"] = ppl
    if sheet: out["sheet"] = sheet
    lv = [str(x).strip()[:24] for x in (site.get("levels") or []) if str(x).strip()]
    has_levels = len(lv) == 7
    if has_levels: out["levels"] = lv
    if str(site.get("speechVoice") or "").lower() in _VOICES: out["speech_voice"] = str(site["speechVoice"]).lower()
    ch = _chat_block(site, has_levels=has_levels)
    if ch: out["chat"] = ch
    return out


# Chat v4.1+ fields added in UrGF PR #1 — stripped gracefully on 422 if targeting a pre-PR #1 server
_CHAT_EXT_KEYS = ("opener_keywords", "hold_profile", "effort_pushback", "dangle")


def _chat_block(site: dict, has_levels: bool = False) -> dict:
    """urgf.ai Chat v4.1's site.chat block (matches UrGF docs/studio-api.md). Unknown keys in site.chat are refused
    with 422 by name, so only documented keys are emitted here; newer PR #1 keys are stripped gracefully on 422 if
    the target server hasn't deployed them yet."""
    ch = site.get("chat") or {}
    out: dict = {"enabled": True}
    sw = [str(w).strip()[:30] for w in (site.get("signatureWords") or []) if str(w).strip()][:6]
    if sw: out["signature_words"] = sw
    se = [e for e in (str(x).strip() for x in (site.get("signatureEmojis") or [])) if e and _site_emoji(e)][:4]
    if se: out["signature_emojis"] = se
    if ch.get("emojiRate") in ("none", "rare", "some", "often"): out["emoji_rate"] = ch["emojiRate"]
    if ch.get("casing") in ("lower", "proper", "custom"):
        out["casing"] = ch["casing"]
    fx = {k: str((site.get("facts") or {}).get(k) or "").strip()[:300] for k in ("job", "city", "home", "wearing")}
    fx = {k: v for k, v in fx.items() if v}
    if fx: out["facts"] = fx
    hh = ch.get("heatHolds")
    if isinstance(hh, int) and not isinstance(hh, bool) and 0 <= hh <= 3: out["heat_holds"] = hh
    if has_levels:
        lv = [e for e in (str(x).strip() for x in (ch.get("levelEmojis") or [])) if e and _site_emoji(e)]
        if len(lv) == 7: out["level_emojis"] = lv
    ve = {k: str(ch.get(src) or "").strip()[:600] for k, src in (("paid", "voicePaid"), ("free", "voiceFree")) if str(ch.get(src) or "").strip()}
    if ve: out["voice_examples"] = ve
    if str(ch.get("examples") or "").strip(): out["examples"] = str(ch["examples"]).strip()
    hot = ch.get("hot") or {}
    hl = {k: [str(x).strip() for x in (hot.get(k) or []) if str(x).strip()][:15] for k in ("tease", "explicit", "after", "cold")}
    hl = {k: v for k, v in hl.items() if v}
    if hl: out["hot_lines"] = hl
    if ch.get("holdProfile") in ("warm", "tease", "dom"): out["hold_profile"] = ch["holdProfile"]
    if ch.get("effortPushback") in ("sweet", "sassy"): out["effort_pushback"] = ch["effortPushback"]
    ok = [str(x).strip()[:40] for x in (ch.get("openerKeywords") or []) if str(x).strip()][:6]
    if ok: out["opener_keywords"] = ok
    dg = [str(x).strip() for x in (ch.get("dangle") or []) if str(x).strip()][:8]
    if dg: out["dangle"] = dg
    return out


_UNKNOWN_FIELD_RE = re.compile(
    r"\bnot a field\b|\bunknown (?:field|key|property)\b|\bunrecognized (?:field|key|property)\b|\bunexpected (?:field|key|property)\b|\badditional properties\b",
    re.I,
)
_HOT_CLASH_RE = re.compile(r"\bshares\b|\bclash\b|\boverlap\b|\btwo girls\b|\bwrite her own\b", re.I)


def _site_problems_list(res) -> list[tuple[str, str]]:
    """Extract (field, message) pairs from a Factory API 422 response."""
    probs: list[tuple[str, str]] = []
    if isinstance(res, dict):
        e = res.get("error", res)
        if isinstance(e, dict):
            raw_probs = e.get("problems") or e.get("details") or e.get("errors")
            if isinstance(raw_probs, list):
                for p in raw_probs:
                    if isinstance(p, dict):
                        probs.append((str(p.get("field") or p.get("path") or ""), str(p.get("message") or p.get("msg") or "")))
    return probs


def _hot_line_clashes(res) -> list[dict]:
    """Extract cross-character hot_lines phrase-clash problems from a 422 response."""
    out: list[dict] = []
    for f, m in _site_problems_list(res):
        mm = re.match(r"^(?:site\.)?chat\.hot_lines(?:\.(\w+))?$", f)
        if mm and not _UNKNOWN_FIELD_RE.search(m) and _HOT_CLASH_RE.search(m):
            out.append({"field": f, "stage": mm.group(1) or "hot_lines", "message": m})
    return out


def _strip_rejected_chat_keys(manifest: dict, res) -> list[str]:
    """Given a 422 response from PUT /characters/{ext}, strip ONLY genuinely unknown site.chat schema fields
    (e.g. "Not a field" on an older server lacking PR #1 keys like opener_keywords or hot_lines.cold) in place and
    return the labels of what was dropped. Never strips content/validation errors such as cross-character hot_lines
    phrase clashes — those return [] so the error surfaces cleanly instead of silently pushing empty hot_lines."""
    site_obj = manifest.get("site")
    chat = site_obj.get("chat") if isinstance(site_obj, dict) else None
    if not isinstance(chat, dict) or not chat: return []
    err = _site_err(res)
    probs = _site_problems_list(res)
    chat_probs = [(f, m) for f, m in probs if re.match(r"^(?:site\.)?chat(?:\.|$)", f)]
    unknown_chat_probs = [(f, m) for f, m in chat_probs if _UNKNOWN_FIELD_RE.search(m)]
    if probs:
        if not unknown_chat_probs: return []
    else:
        if not (re.search(r"\bchat\b", err, re.I) and _UNKNOWN_FIELD_RE.search(err)): return []
    dropped: list[str] = []

    def drop_sub(parent: str, sub: str) -> bool:
        obj = chat.get(parent)
        if isinstance(obj, dict) and sub in obj:
            obj.pop(sub)
            dropped.append(f"{parent}.{sub}")
            if not obj: chat.pop(parent, None)
            return True
        return False

    def drop_key(k: str) -> bool:
        if k in chat:
            chat.pop(k)
            dropped.append(k)
            return True
        return False

    for field, msg in unknown_chat_probs:
        rel = re.sub(r"^(?:site\.)?chat\.?", "", field)
        if not rel:
            matched_any = False
            for k in list(chat.keys()):
                if re.search(rf"\b{re.escape(k)}\b", msg):
                    if drop_key(k): matched_any = True
            if isinstance(chat.get("hot_lines"), dict) and "cold" in chat["hot_lines"] and re.search(r"\bcold\b", msg):
                if drop_sub("hot_lines", "cold"): matched_any = True
            if not matched_any:
                site_obj.pop("chat", None)
                dropped.append("all chat lines")
                if not site_obj: manifest.pop("site", None)
                return dropped
            continue
        parts = rel.split(".")
        key, sub = parts[0], (parts[1] if len(parts) > 1 else None)
        if sub:
            drop_sub(key, sub)
            continue
        if key == "hot_lines" and isinstance(chat.get("hot_lines"), dict):
            hit_sub = [sk for sk in list(chat["hot_lines"].keys()) if re.search(rf"\b{re.escape(sk)}\b", msg)]
            if hit_sub:
                for sk in hit_sub: drop_sub("hot_lines", sk)
                continue
        drop_key(key)

    if not probs and not dropped:
        for m in re.finditer(r"chat\.(\w+)(?:\.(\w+))?", err):
            k, sub = m.group(1), m.group(2)
            if sub:
                drop_sub(k, sub)
            else:
                drop_key(k)
        if not dropped:
            # Backwards compatibility: if an unstructured pre-PR #1 unknown-field error mentions site.chat, drop newer PR #1 keys first
            for k in _CHAT_EXT_KEYS: drop_key(k)
            drop_sub("hot_lines", "cold")
        if not dropped:
            site_obj.pop("chat", None)
            dropped.append("all chat lines")

    if not chat:
        site_obj.pop("chat", None)
    if not site_obj: manifest.pop("site", None)
    return dropped


_ASTERISK = re.compile(r"asterisk|\*|\b(narrat\w*|stage directions?|roleplay actions?)\b|\breal girl\b|\bnot a bot\b|\bflesh and blood\b", re.I)
_AI_BACKWARDS = re.compile(r"claim\w*\s+(she'?s|she is|to be|being)\s+(an?\s+)?AI\b|(say|says|admit\w*)\s+(plainly\s+)?(she|you)\s*(is|are|'?re|'?s)\s*n[o']t\s+(an?\s+)?AI\b|deny\w*\s+being\s+(an?\s+)?AI", re.I)


def _persona_clean(text: str) -> str:
    """what the site refuses or what would mislead her, taken out of the persona and voice notes before sending:
    any sentence about asterisks or narration (the site: 'it says asterisk'), and a NEVER SAY line that tells her to
    deny being an AI (the editor once wrote it backwards) — that one becomes the right line."""
    if not text: return text or ""
    out = []
    for line in text.split("\n"):
        if _AI_BACKWARDS.search(line):
            out.append((re.match(r"^\s*[-•]\s*", line).group(0) if re.match(r"^\s*[-•]\s*", line) else "- ") + "Claiming to be human when he sincerely asks if she's real - she says plainly she's an AI and stays herself.")
            continue
        if _ASTERISK.search(line):
            # only the comma-separated part that mentions it goes ("a fragment, a correction with an asterisk, a continuation")
            def fix(sent: str) -> str:
                if not _ASTERISK.search(sent): return sent
                parts = [x for x in re.split(r",\s+", sent) if not _ASTERISK.search(x)]
                return re.sub(r"\s*[—-]\s*$", ".", ", ".join(parts)).strip() if len(parts) > 0 and len(" ".join(parts).split()) > 3 else ""
            line = " ".join(x for x in (fix(y) for y in re.split(r"(?<=[.!?])[ \t]+", line)) if x).strip()
            if not line or re.fullmatch(r"[-•\s]*", line): continue
        out.append(line)
    text = "\n".join(out).strip()
    # the deep persona's headings on their own lines, once each ("…saying.HOW YOU REACT" when a section repeated its heading)
    for h in ("WHO YOU ARE", "HER LIFE RIGHT NOW", "HOW YOU REACT", "HOW YOU SOUND", "NEVER SAY"):
        n = 0
        def one(m, h=h):
            nonlocal n
            n += 1
            if n > 1: return "\n"
            return ("\n\n" if m.start() > 0 and text[m.start() - 1] != "\n" else "") + h + "\n"
        text = re.sub(rf"[ \t]*{h}[ \t]*:?[ \t]*(?:\n|$)", one, text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _weave_facts(persona: str, site: dict) -> str:
    """her people, city and job named in the persona itself (the Studio does this when it writes; done here too so older
    characters get it): without it she forgets them in live chat"""
    if not persona.strip(): return persona
    lc, fx = persona.lower(), site.get("facts") or {}
    people = [p for p in (site.get("people") or []) if isinstance(p, dict) and str(p.get("name") or "").strip() and str(p["name"]).lower() not in lc]
    city = str(fx.get("city") or "").strip()
    city = city if city and city.lower().split(",")[0].strip() not in lc else ""
    job = str(fx.get("job") or "").strip()
    jw = re.findall(r"[a-z]{5,}", job.lower())
    job = job if job and jw and not any(w in lc for w in jw) else ""
    if not (people or city or job): return persona
    home = str(fx.get("home") or "").strip().rstrip(".")
    parts = []
    if city: parts.append(f"You live in {city}." + (f" Home: {home}." if home else ""))
    if job: parts.append("Your job: " + job.rstrip(".") + ".")
    if people: parts.append("The people in your life: " + "; ".join(f"{p['name']} (your {p.get('relation') or 'friend'}" + (f", {str(p['note']).rstrip('.')}" if p.get("note") else "") + ")" for p in people) + ".")
    line = " ".join(parts)
    at = sorted(i for i in (persona.find(h) for h in ("\n\nHER LIFE RIGHT NOW", "\n\nHOW YOU REACT", "How you sound:", "\n\nNEVER SAY")) if i > 0)
    if not at: return persona.rstrip() + " " + line
    i = at[0]
    return persona[:i].rstrip() + " " + line + ("" if persona[i] == "\n" else " ") + persona[i:]


def _no_length(text: str) -> str:
    if not text or not _LENGTH_RULE.search(text): return text or ""
    # line by line, so the deep persona's sections and "You:" lines keep their line breaks
    return "\n".join(" ".join(x for x in re.split(r"(?<=[.!?])[ \t]+", line) if not _LENGTH_RULE.search(x)) for line in text.split("\n")).strip()

def _site_err(res) -> str:
    """the site's error in words: {"error": {"code", "message", "problems": [{field, message}]}} → "field: message · …" """
    if isinstance(res, dict):
        e = res.get("error", res)
        if isinstance(e, dict):
            probs = e.get("problems") or e.get("details") or e.get("errors")
            if isinstance(probs, list) and probs:
                return " · ".join(f"{p.get('field') or p.get('path') or '?'}: {p.get('message') or p.get('msg') or p}" if isinstance(p, dict) else str(p) for p in probs)[:1400]
            msg = e.get("message") or e.get("code")
            if msg: return str(msg)[:600]
        elif isinstance(e, str): return e[:600]
    return str(res)[:600]


def _site_problems(c: dict, site: dict) -> list[str]:
    """what the site will refuse (it answers 422), checked before anything is uploaded"""
    out = []
    name = str(c.get("name") or "")
    if not name.strip(): out.append("the name is empty")
    if re.search(r"\d", name): out.append(f"the name “{name}” has numbers in it — the site refuses names with numbers")
    if re.search(r"\b(teen|teenage|kid|child|girl ?child|loli|minor|young|underage|year[- ]?old|\d+ ?y/?o)\b", name, re.I): out.append(f"the name “{name}” sounds like an age or a minor")
    if c.get("gender") != "female": out.append("the site takes female characters only (male characters go on urbf.ai)")
    if c.get("style") not in ("realistic", "anime"): out.append("style must be realistic or anime")
    ageword = re.compile(r"\b\d{2}\s*-?\s*(year|yr)s?[- ]?old\b|\baged? \d{2}\b|\b\d{2} ?y/?o\b", re.I)
    for k, label in (("bio", "the bio"), ("persona", "the persona")):
        if not str(site.get(k) or "").strip(): out.append(f"{label} is empty")
        elif ageword.search(str(site.get(k))): out.append(f"{label} states an age (“{ageword.search(str(site.get(k))).group(0)}”) — the site sets the age itself; take it out")
    return out


# ------------------------------------------------------------------ hover loop: the short video her card plays on hover
# The site doesn't re-encode it, so it's made to its spec here: mp4 / H.264 / no audio, 540 px wide, the card's shape
# (height = 540 × card height / card width, rounded down to an even number), 24 fps, index at the front, ~1 MB.
LOOP_W = 540


def _card_size(path: str) -> tuple[int, int]:
    """the card picture's size as it's sent (big pictures go at most SITE_MAX_SIDE on their long side, same shape)"""
    from PIL import Image
    with Image.open(path) as im: w, h = im.size
    if max(w, h) > SITE_MAX_SIDE:
        k = SITE_MAX_SIDE / max(w, h); w, h = round(w * k), round(h * k)
    return w, h


def _loop_height(card_w: int, card_h: int) -> int:
    h = (LOOP_W * card_h) // card_w
    return h - (h % 2)


def _probe(path: str) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,codec_name",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    try: return (json.loads(r.stdout).get("streams") or [{}])[0]
    except ValueError: return {}


def _make_loop(src: str, height: int) -> str:
    """her loop at 540×height, ready for the site (made once per source and size, then reused)"""
    import hashlib
    st = os.stat(src)
    key = hashlib.sha1(f"{src}:{st.st_size}:{int(st.st_mtime)}:{height}".encode()).hexdigest()[:16]
    out_dir = os.path.join(WORK, "site_loops"); os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"loop_{key}_{LOOP_W}x{height}.mp4")
    if os.path.isfile(out) and os.path.getsize(out) > 0: return out
    vin = _probe(src)
    sw, sh = int(vin.get("width") or 0), int(vin.get("height") or 0)
    # the site's command, as given — when the video isn't the card's shape, it's filled and cropped to it instead of stretched
    same = sw and sh and abs(sw / sh - LOOP_W / height) < 0.015
    vf = (f"fps=24,scale={LOOP_W}:{height}:flags=lanczos,setsar=1" if same else
          f"fps=24,scale={LOOP_W}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={LOOP_W}:{height},setsar=1")
    tmp = out + ".part.mp4"
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-an", "-vf", vf, "-c:v", "libx264", "-preset", "slow",
                        "-b:v", "1M", "-maxrate", "1.2M", "-bufsize", "2M", "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp],
                       capture_output=True, text=True, timeout=900)
    if r.returncode != 0: raise RuntimeError(f"couldn't make the hover loop: {r.stderr.strip()[-400:]}")
    # checked before it goes anywhere: the size and codec the site wants
    p = _probe(tmp)
    if (int(p.get("width") or 0), int(p.get("height") or 0), p.get("codec_name")) != (LOOP_W, height, "h264"):
        raise RuntimeError(f"the hover loop came out {p.get('width')}x{p.get('height')} {p.get('codec_name')} — expected {LOOP_W}x{height} h264")
    os.replace(tmp, out)
    return out


def _loop_wanted(res) -> int | None:
    """a 422 on "loop" says the exact size it wanted (and the command): its height"""
    txt = json.dumps(res) if not isinstance(res, str) else res
    if "loop" not in txt.lower(): return None
    m = re.search(r"scale=\s*540\s*:\s*(\d{2,4})", txt) or re.search(r"540\s*[x×]\s*(\d{2,4})", txt)
    return int(m.group(1)) if m else None


_STALE_MEDIA_RE = re.compile(
    r"no such media_id|\bexpired?\b|unused uploads expire|never confirmed|belongs to another character",
    re.I,
)


def _site_media_key(path: str, ext: str = "", site_url: str | None = None) -> str:
    """Scoped SITE_MEDIA cache key: site URL + character external_id + SHA-1 of file content.
    Content hashing survives mtime drift across GPU rental restores, while URL + external_id scoping
    prevents cross-site and cross-character media_id reuse."""
    import hashlib
    url = (site_cfg()["url"] if site_url is None else site_url).rstrip("/")
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return f"{url}|{ext}|{h.hexdigest()[:20]}"


def _payload_media_ids(payload: dict) -> set[str]:
    """Every media_id string referenced in a PUT /media or PUT /sets payload."""
    out: set[str] = set()
    if not isinstance(payload, dict): return out
    for k in ("avatar", "card", "cover", "loop"):
        v = payload.get(k)
        if isinstance(v, str) and v: out.add(v)
    for k in ("gallery", "reference"):
        arr = payload.get(k)
        if isinstance(arr, list):
            for el in arr:
                if isinstance(el, str) and el: out.add(el)
                elif isinstance(el, dict) and isinstance(el.get("media_id"), str) and el["media_id"]: out.add(el["media_id"])
    items = payload.get("items")
    if isinstance(items, list):
        for el in items:
            if isinstance(el, dict):
                for sk in ("media_id", "poster"):
                    v = el.get(sk)
                    if isinstance(v, str) and v: out.add(v)
    return out


def _stale_media_ids(res, payload: dict) -> set[str]:
    """Given a 422 response from PUT /media or PUT /sets, return the set of referenced media_ids that the site
    reported as missing/expired/unconfirmed/wrong-character so they can be evicted and re-uploaded once."""
    stale: set[str] = set()
    all_mids = _payload_media_ids(payload)
    if not all_mids: return stale
    probs = _site_problems_list(res)
    saw_stale = False
    for raw_field, msg in probs:
        if not _STALE_MEDIA_RE.search(msg): continue
        saw_stale = True
        field = re.sub(r"^(?:media|roles)\.", "", raw_field.strip())
        if field in ("avatar", "card", "cover", "loop"):
            v = payload.get(field)
            if isinstance(v, str) and v: stale.add(v)
            continue
        m = re.match(r"^(gallery|reference)\[(\d+)\](?:\.media_id)?$", field)
        if m:
            arr = payload.get(m.group(1))
            idx = int(m.group(2))
            if isinstance(arr, list) and 0 <= idx < len(arr):
                el = arr[idx]
                if isinstance(el, str) and el: stale.add(el)
                elif isinstance(el, dict) and isinstance(el.get("media_id"), str) and el["media_id"]: stale.add(el["media_id"])
            continue
        m = re.match(r"^items\[(\d+)\](?:\.(media_id|poster))?$", field)
        if m:
            arr = payload.get("items")
            idx = int(m.group(1))
            sub = m.group(2) or "media_id"
            if isinstance(arr, list) and 0 <= idx < len(arr) and isinstance(arr[idx], dict):
                v = arr[idx].get(sub)
                if isinstance(v, str) and v: stale.add(v)
            continue
        for mid in all_mids:
            if mid in msg: stale.add(mid)
    if stale: return stale
    err = _site_err(res)
    if saw_stale or (not probs and _STALE_MEDIA_RE.search(err)):
        named = {mid for mid in all_mids if mid in err}
        return named if named else all_mids
    return stale


async def _site_media_evict(media_ids: set[str], keys: set[str] | None = None) -> int:
    """Evict stale media_ids (and/or cache keys) from SITE_MEDIA safely under _SITE_MEDIA_LOCK."""
    if not media_ids and not keys: return 0
    removed = 0
    async with _SITE_MEDIA_LOCK:
        cache = _state_json(SITE_MEDIA, {}) or {}
        if not isinstance(cache, dict): return 0
        drop = [k for k, v in cache.items() if (keys and k in keys) or (v in media_ids)]
        for k in drop:
            cache.pop(k, None)
            removed += 1
        if removed:
            os.makedirs(STATE, exist_ok=True)
            _state_write(SITE_MEDIA, cache)
            set_last_change()
    return removed


async def _site_upload(s, path: str, job: dict, ext: str = "", force: bool = False) -> str:
    """one file through an upload slot; returns its media_id (cached under _SITE_MEDIA_LOCK, scoped by site URL +
    external_id + file content hash so parallel uploads never clobber each other and mappings survive rental switches)"""
    key = await asyncio.to_thread(_site_media_key, path, ext)
    if not force:
        async with _SITE_MEDIA_LOCK:
            cache = _state_json(SITE_MEDIA, {}) or {}
            if isinstance(cache, dict) and key in cache and cache[key]:
                return cache[key]
    body, ct, name = await asyncio.to_thread(_site_ready_file, path)
    job["step"] = f"uploading {name} ({len(body) // 1024} KB)"
    mid, _host = await _site_send_one(s, body, ct, name)
    async with _SITE_MEDIA_LOCK:
        cache = _state_json(SITE_MEDIA, {}) or {}
        if not isinstance(cache, dict): cache = {}
        cache[key] = mid
        os.makedirs(STATE, exist_ok=True)
        _state_write(SITE_MEDIA, cache)
        set_last_change()
    job["uploaded"] = job.get("uploaded", 0) + 1
    return mid


async def _site_push(job: dict, d: dict):
    try:
        chars = json.load(open(CHAR_FILE))
        c = next((x for x in chars if isinstance(x, dict) and x.get("id") == d.get("char_id")), None)
        if not c: raise RuntimeError("character not found")
        age = c.get("age")
        if not isinstance(age, (int, float)) or age < 18: raise RuntimeError("only characters with an age of 18 or older are sent")
        site = c.get("site") or {}
        sets_only = bool(d.get("sets_only"))
        if not sets_only:
            probs = _site_problems(c, site)
            if probs: raise RuntimeError("Fix these first (the site would refuse them): " + " · ".join(probs))
        ext = f"h3-{c['id']}"
        views = c.get("views") or {}
        def vpath(v):
            ref = views.get(v)
            return _file_of(ref) if isinstance(ref, dict) and ref.get("filename") else None
        sets = [x for x in (site.get("sets") or []) if isinstance(x, dict) and x.get("items") and (not d.get("sets") or x.get("set_key") in d["sets"])]
        if sets_only and not sets:
            raise RuntimeError("No photo sets to send for this character.")
        # Lazy Catalog: pre-fetch any referenced output/studio files not yet materialized on local disk (8 in parallel)
        prefetch_refs = []
        if not sets_only:
            for rk in ("avatarFile", "coverFile", "bannerFile", "mainFrom", "loopFile"):
                if isinstance(site.get(rk), dict): prefetch_refs.append(site[rk])
            if isinstance(c.get("cover"), dict): prefetch_refs.append(c["cover"])
            for g in (site.get("galleryFiles") or []):
                if isinstance(g, dict): prefetch_refs.append(g)
            for vref in views.values():
                if isinstance(vref, dict): prefetch_refs.append(vref)
        for st_ in sets:
            for it_ref in st_["items"]:
                if isinstance(it_ref, dict): prefetch_refs.append(it_ref)
        prefetch_paths = []
        for r_ in prefetch_refs:
            if r_.get("type", "output") == "output" and r_.get("filename"):
                try:
                    rp = _file_of(r_)
                    if not os.path.isfile(rp) and _cloud_has_path(rp): prefetch_paths.append(rp)
                except web.HTTPException:
                    pass
        if prefetch_paths:
            job["step"] = f"fetching {len(set(prefetch_paths))} files from drive"
            await _cloud_ensure_many(prefetch_paths)
        files = []  # (role, path)
        def own_path(ref):
            if not (isinstance(ref, dict) and ref.get("filename")): return None
            try: p = _file_of(ref)
            except web.HTTPException: return None
            return p if os.path.isfile(p) else None
        loop_src = None
        if not sets_only:
            # CARD: the picture on the grid and in chat = her chosen cover / cosplay mainFrom / Characters cover;
            # AVATAR: her face (or a picked one) — the site shows the card when there is one. Factory roles "card" / "avatar".
            for role, v in (("avatar", site.get("avatar") or "face"), ("card", site.get("cover") or "front")):
                own = site.get("avatarFile" if role == "avatar" else "coverFile")
                if role == "card" and not own:
                    if isinstance(site.get("mainFrom"), dict) and site["mainFrom"].get("filename"): own = site["mainFrom"]
                    elif not site.get("cover") and isinstance(c.get("cover"), dict): own = c["cover"]
                p = own_path(own) or vpath(v) or vpath("front")
                if p and os.path.isfile(p): files.append((role, p))
            # BANNER: the explore page's wide hero (factory role "cover"), only when one was picked — else the site keeps its own
            bp = own_path(site.get("bannerFile"))
            if bp: files.append(("banner", bp))
            # Never reuse a picture from a premium set or rated explicit in the public profile carousel (studio-api.md)
            private_paths: set[str] = set()
            for st_ in (site.get("sets") or []):
                if not isinstance(st_, dict): continue
                is_priv_set = st_.get("tier") == "premium" or st_.get("rating") == "explicit"
                for it in (st_.get("items") or []):
                    if not isinstance(it, dict): continue
                    if is_priv_set or it.get("rating") == "explicit":
                        pp = own_path(it)
                        if pp: private_paths.add(pp)
            # PROFILE CAROUSEL (factory role "gallery"): her picked pictures, in order, up to 12 — pictures only, never private/explicit
            gallery_paths: list[str] = []
            for g in (site.get("galleryFiles") or []):
                gp = own_path(g)
                if gp and gp not in private_paths and gp not in gallery_paths and not re.search(r"\.(mp4|webm|mov|gif)$", gp, re.I):
                    gallery_paths.append(gp)
                    if len(gallery_paths) >= 12: break
            for gp in gallery_paths: files.append(("gallery", gp))
            # her hover loop (Your site → Hover loop): made to the card's shape before it's uploaded
            lf = site.get("loopFile")
            if isinstance(lf, dict) and lf.get("filename"):
                try: loop_src = _file_of(lf)
                except web.HTTPException: loop_src = None
                if loop_src and not os.path.isfile(loop_src): loop_src = None
                if not loop_src: job["note"] = "her hover loop file is gone from this rental — pick it again (Your site → Hover loop)"
            card = next((p for r, p in files if r == "card"), None) or next((p for r, p in files if r == "avatar"), None)
            if loop_src and card:
                job["step"] = "making the hover loop"
                cw, ch = _card_size(card)
                job["loop_size"] = f"{LOOP_W}x{_loop_height(cw, ch)}"
                files.append(("loop", await asyncio.to_thread(_make_loop, loop_src, _loop_height(cw, ch))))
            if site.get("send_reference", True):
                for v in ("front", "left", "right", "back", "threeq", "face", "smile", "angry", "surprised"):
                    p = vpath(v)
                    if p and os.path.isfile(p): files.append(("reference", p))
        for st_ in sets:
            for it in st_["items"]:
                try: p = _file_of(it)
                except web.HTTPException: continue
                if os.path.isfile(p): files.append((f"set:{st_['set_key']}", p))
        job.update(total=len(files), step="uploading")
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1800)) as s:
            code, existing = await _site_call(s, "GET", f"/characters/{quote(ext)}")
            job["existing"] = code == 200
            if sets_only and code != 200:
                raise RuntimeError("This character is not on the site yet — do a full Send as draft once first, then use Sets-Only Push.")
            remote_sets = {
                str(rs.get("set_key")): str(rs.get("status") or "")
                for rs in ((existing.get("sets") if isinstance(existing, dict) else None) or [])
                if isinstance(rs, dict) and rs.get("set_key")
            }
            mids: dict[str, str] = {}
            # a few at a time (not all at once); the first failure stops the send with its reason
            gate = asyncio.Semaphore(SITE_UPLOAD_PARALLEL)
            async def send(p: str):
                async with gate:
                    mids[p] = await _site_upload(s, p, job, ext=ext)
                    job["done"] = job.get("done", 0) + 1
            async def reupload_stale(stale: set[str]) -> bool:
                if not stale: return False
                await _site_media_evict(stale)
                stale_paths = [p for p, mid in mids.items() if mid in stale]
                if not stale_paths: return False
                job["step"] = f"re-uploading {len(stale_paths)} expired file{'' if len(stale_paths) == 1 else 's'}"
                async def resend(p: str):
                    async with gate:
                        mids[p] = await _site_upload(s, p, job, ext=ext, force=True)
                await asyncio.gather(*(resend(p) for p in stale_paths))
                return True
            uniq = list(dict.fromkeys(p for _, p in files))
            job["total"] = len(uniq)
            await asyncio.gather(*(send(p) for p in uniq))
            if not sets_only:
                gen = ["Krea 2", "MiniMax H3"] if c.get("style") == "realistic" else ["Anima / Illustrious", "MiniMax H3"]
                appearance = {k: c.get(k, "") for k in ("hair", "eyes", "body", "outfit", "details")}
                is_cosplay = (
                    str(c.get("source") or "").startswith("Cosplay of ")
                    or bool(site.get("mainFrom"))
                    or any(str(t).strip().lower() == "cosplay" for t in (site.get("tags") or []))
                )
                manifest = {
                    "external_id": ext, "name": (str(site.get("name") or "").strip() or c.get("name")), "age": max(21, int(age)), "gender": c.get("gender"), "style": c.get("style"),  # the site's ages are 21+
                    # a cosplay character carries the "cosplay" tag (the site's Cosplay section can pick them out)
                    "tags": list(dict.fromkeys((site.get("tags") or []) + (["cosplay"] if is_cosplay else []))),
                    "profile": {"bio": site.get("bio", ""), "personality": site.get("personality") or c.get("personality", ""), "backstory": site.get("backstory", ""),
                                "greeting": site.get("greeting", ""), "appearance": appearance, "description": c.get("block") or ""},
                    "persona_prompt": _persona_clean(_no_length(_weave_facts((site.get("personaCore") if d.get("short_persona") and site.get("personaCore") else site.get("persona")) or "", site))), "voice_notes": _persona_clean(" ".join(x for x in [site.get("voice", "").strip(), f"Habits: {site['quirks'].strip()}." if site.get("quirks") else ""] if x)),
                    "provenance": {"ai_generated": True, "generator": gen, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                }
                # the site's own fields (factory API "site" block): only what's written is sent. A cosplay character goes in the
                # Cosplay section (since 23 Nov: listed there only); everyone else is left to the category her style gives her
                manifest["site"] = _site_block(site, is_cosplay)
                if not manifest["site"]: manifest.pop("site")
                sig = [str(w).strip() for w in (site.get("signatureWords") or []) if str(w).strip()]
                if sig: manifest["voice_notes"] = (manifest["voice_notes"] + f" Words she reaches for: {', '.join(sig)}.").strip()
                ch_cfg = site.get("chat") or {}
                casing_custom = str(ch_cfg.get("casingCustom") or "").strip()[:120]
                if ch_cfg.get("casing") == "custom" and casing_custom and casing_custom.lower() not in manifest["voice_notes"].lower():
                    manifest["voice_notes"] = (manifest["voice_notes"] + f" Casing style: {casing_custom}.").strip()
                job["step"] = "character"
                code, res = await _site_call(s, "PUT", f"/characters/{quote(ext)}", _plain(manifest))
                # a chat box key the site doesn't accept (e.g. PR #1 keys on an older server) is dropped on its own
                # and the rest sent again; if the site can't name which, newer keys go first, then the whole chat block.
                left: list[str] = []
                for _ in range(6):
                    if code != 422: break
                    dropped = _strip_rejected_chat_keys(manifest, res)
                    if not dropped: break
                    left.extend(dropped)
                    code, res = await _site_call(s, "PUT", f"/characters/{quote(ext)}", _plain(manifest))
                if left:
                    job["chat_note"] = "the site didn't take: " + ", ".join(left) + (" — turn Chat v4.1 on for her in admin" if "enabled" in left or "all chat lines" in left else "")
                elif "chat" in (manifest.get("site") or {}): job["chat_note"] = "chat lines sent"
                if code == 422:
                    clashes = _hot_line_clashes(res)
                    if clashes:
                        job["hot_lines_clash"] = clashes
                        raise RuntimeError(
                            "Hot-lines phrase clash (character NOT pushed with stripped lines — rewrite the clashing line and resend): "
                            + " · ".join(f"{cl['stage']}: {cl['message']}" for cl in clashes)
                        )
                if code not in (200, 201): raise RuntimeError(f"the site refused the character ({code}): {_site_err(res)}")
                job["character"] = res
                loop_p = next((p for r, p in files if r == "loop"), None)
                def build_media() -> dict:
                    out: dict = {}
                    if (p := next((p for r, p in files if r == "avatar"), None)): out["avatar"] = mids[p]
                    if (p := next((p for r, p in files if r == "card"), None)): out["card"] = mids[p]
                    if (p := next((p for r, p in files if r == "banner"), None)): out["cover"] = mids[p]
                    gallery_mids = list(dict.fromkeys(mids[p] for r, p in files if r == "gallery" and p in mids))
                    if gallery_mids:
                        out["gallery"] = gallery_mids
                    elif "galleryFiles" in site and isinstance(site.get("galleryFiles"), list) and len(site["galleryFiles"]) == 0:
                        out["gallery"] = []
                    ref_mids = [mids[p] for r, p in files if r == "reference" and p in mids]
                    if site.get("send_reference", True) and ref_mids:
                        out["reference"] = ref_mids
                    if loop_p and loop_p in mids: out["loop"] = mids[loop_p]
                    return out
                media = build_media()
                job["step"] = "media"
                code, res = await _site_call(s, "PUT", f"/characters/{quote(ext)}/media", media)
                if code == 422 and await reupload_stale(_stale_media_ids(res, media)):
                    media = build_media()
                    job["step"] = "media"
                    code, res = await _site_call(s, "PUT", f"/characters/{quote(ext)}/media", media)
                want = _loop_wanted(res) if code == 422 and loop_p else None
                if want:
                    # the site said the exact size it wanted: made again at that size and sent again, once
                    job["step"] = f"remaking the hover loop at {LOOP_W}x{want}"; job["loop_size"] = f"{LOOP_W}x{want}"
                    new_loop_p = await asyncio.to_thread(_make_loop, loop_src, want)
                    mids[new_loop_p] = await _site_upload(s, new_loop_p, job, ext=ext)
                    loop_p = new_loop_p
                    media["loop"] = mids[new_loop_p]
                    code, res = await _site_call(s, "PUT", f"/characters/{quote(ext)}/media", media)
                if code not in (200, 201, 204): raise RuntimeError(f"the site refused the pictures{' or the hover loop' if loop_p else ''} ({code}): {_site_err(res)}")
            job["sets_done"] = []
            job["sets_skipped"] = []
            all_sets = [x for x in (site.get("sets") or []) if isinstance(x, dict)]
            for st_ in sets:
                raw_key = str(st_["set_key"])
                target_key = raw_key
                # Avoid 409 set_live crashes: if canonical key is already live/scheduled, bump cleanly to -r2/-r3 or skip
                if remote_sets.get(target_key) in ("published", "scheduled"):
                    if d.get("revision_if_live", True):
                        rev = 2
                        while remote_sets.get(f"{raw_key}-r{rev}") in ("published", "scheduled") and rev < 20:
                            rev += 1
                        target_key = f"{raw_key}-r{rev}"
                    else:
                        job["sets_skipped"].append(raw_key)
                        continue
                # a set with no title is refused ("title: Required."): "Premium set 2" / "Free set 1" by its place in the list
                tier = st_.get("tier", "free")
                n = 1 + sum(1 for x in all_sets[: all_sets.index(st_)] if x.get("tier", "free") == tier) if st_ in all_sets else 1
                title = str(st_.get("title") or "").strip() or f"{'Premium' if tier == 'premium' else 'Free'} set {n}"
                def build_set_body(st_=st_, title=title, target_key=target_key) -> dict:
                    items = []
                    for i, it in enumerate(st_["items"]):
                        try: p = _file_of(it)
                        except web.HTTPException: continue
                        if p not in mids: continue
                        kind = "video" if re.search(r"\.(mp4|webm|mov)$", p, re.I) else "image"
                        entry = {
                            "media_id": mids[p], "kind": kind, "order": i + 1, "rating": it.get("rating") or st_.get("rating") or "sfw",
                            "caption": it.get("caption", ""),
                            **({"duration_s": it["duration"]} if it.get("duration") else {}),
                            **({"tags": list(it["tags"])} if isinstance(it.get("tags"), list) and it["tags"] else {}),
                            **({"shot_role": str(it["shot_role"])} if it.get("shot_role") else {}),
                            **({"studio_slot_id": str(it["studio_slot_id"])} if it.get("studio_slot_id") else {}),
                        }
                        items.append(entry)
                    return {"set_key": target_key, "title": title, "description": st_.get("description", ""), "tier": st_.get("tier", "free"),
                            # no price = the site decides (its own pricing rules)
                            "price_suggestion": st_.get("price") if st_.get("tier") == "premium" and st_.get("price") else None,
                            # the set's cover has to be a picture ("cover: Must be a picture."): its first picture, never a video
                            "cover": next((x["media_id"] for x in items if x["kind"] == "image"), None), "items": items}
                body = build_set_body()
                job["step"] = f"set {st_.get('title') or target_key}"
                code, res = await _site_call(s, "PUT", f"/characters/{quote(ext)}/sets/{quote(target_key)}", _plain(body))
                if code == 422 and await reupload_stale(_stale_media_ids(res, body)):
                    body = build_set_body()
                    job["step"] = f"set {st_.get('title') or target_key}"
                    code, res = await _site_call(s, "PUT", f"/characters/{quote(ext)}/sets/{quote(target_key)}", _plain(body))
                if code == 409 and sets_only:
                    job["sets_skipped"].append(target_key)
                    continue
                if code not in (200, 201): raise RuntimeError(f"the site refused the set “{title}” ({code}): {_site_err(res)}")
                job["sets_done"].append(target_key)
        job.update(status="done", step="done")
    except Exception as e:  # noqa: BLE001
        job.update(status="error", error=str(e)[:1600])


async def site_work_queue(_req):
    """Proxy UrGF's GET /api/factory/work-queue so Studio pulls reviewer Regen + Animate + Approved Intro queues."""
    cfg = _site_cfg()
    if not cfg.get("url") or not cfg.get("key"):
        return web.json_response({"error": "Site not connected (set URL & factory key in Your site)."}, status=400)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as s:
        code, res = await _site_call(s, "GET", "/work-queue")
        if code == 404:
            code, res = await _site_call(s, "GET", "/review/work-queue")
        if code != 200:
            return web.json_response({"error": f"Site work-queue returned {code}: {_site_err(res)}"}, status=code if 400 <= code < 600 else 502)
        return web.json_response(res)


async def site_stage_url(req):
    """Download an approved/animate-marked image URL from UrGF into output/studio/animate_queue/<slug>/ so Studio can animate it."""
    d = await req.json()
    url = str(d.get("url") or "").strip()
    slug = re.sub(r"[^a-z0-9_-]+", "_", str(d.get("slug") or "char").lower()).strip("_")[:40] or "char"
    stem = re.sub(r"[^a-z0-9_-]+", "_", str(d.get("name") or f"anim_{int(time.time())}").lower()).strip("_")[:48] or "still"
    if not url.startswith(("http://", "https://")):
        return web.json_response({"error": "Valid http(s) url required"}, status=400)
    sub = f"studio/animate_queue/{slug}"
    out_dir = os.path.join(OUTPUT, sub)
    os.makedirs(out_dir, exist_ok=True)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as s:
        async with s.get(url) as r:
            if r.status != 200:
                return web.json_response({"error": f"Couldn't fetch image ({r.status})"}, status=502)
            raw = await r.read()
            ct = (r.headers.get("Content-Type") or "").lower()
            ext = ".webp" if "webp" in ct else ".jpg" if "jpeg" in ct or "jpg" in ct else ".png"
    fn = f"{stem}{ext}"
    dst = os.path.join(out_dir, fn)
    with open(dst, "wb") as f:
        f.write(raw)
    _CAT["at"] = 0.0
    return web.json_response({"filename": fn, "subfolder": sub, "type": "output"})


# ------------------------------------------------------------------ the catalog: every result on this rental's disk
# The Studio's feeds and tray only keep the latest jobs; the files themselves are never deleted. The catalog lists all of
# them straight from output/studio (newest first, by project folder), with what each was made from when the Studio noted it.
CATALOG_META = os.path.join(STATE, "catalog_meta.json")
_CAT = {"at": 0.0, "items": []}
_TABS = {"create", "edit", "animate", "finish", "characters", "batch", "scenes", "prompt", "chat"}
_CAT_SKIP = re.compile(r"(^|/)(chat-draft|_tmp|tmp|_work)(/|$)", re.I)
# helper files from before they moved to studio/_work: SAM outlines, background-free copies, Qwen drafts
_WORK_FILE = re.compile(r"^(mask|plain|chat-draft)_\d+", re.I)


def _catalog_scan() -> list:
    if time.time() - _CAT["at"] < 8: return _CAT["items"]
    root = os.path.join(OUTPUT, "studio")
    items = []
    seen_rel: set[str] = set()
    for dirpath, dirs, files in os.walk(root):
        rel = os.path.relpath(dirpath, OUTPUT).replace(os.sep, "/")
        if _CAT_SKIP.search(rel):
            dirs[:] = []
            continue
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            kind = "image" if ext in (".png", ".jpg", ".jpeg", ".webp") else "video" if ext in (".mp4", ".webm", ".mov") else None
            if not kind or _WORK_FILE.match(fn) or fn.endswith((".h3part", ".tmp", ".part")) or ".h3fetch" in fn: continue
            full = os.path.join(dirpath, fn)
            try: st = os.stat(full)
            except OSError: continue
            rel_s = os.path.relpath(full, root).replace(os.sep, "/")
            seen_rel.add(rel_s)
            parts = rel.split("/")
            # studio/<project>/<tab>/… — files from before projects had folders are studio/<tab>/…
            old_style = len(parts) > 1 and parts[1] in _TABS
            items.append({"filename": fn, "subfolder": rel, "type": "output", "kind": kind, "size": st.st_size, "mtime": st.st_mtime,
                          "local": True,
                          "folder": "" if old_style else parts[1] if len(parts) > 1 else "", "tab": parts[1] if old_style else parts[2] if len(parts) > 2 else ""})
    # Merge cloud-only items from Lazy Catalog index so full history is immediately browsable & searchable
    for rel_s, meta in _cloud_load_index().items():
        if rel_s in seen_rel or rel_s in CLOUD_DELETED or _is_result_junk(rel_s): continue
        sub_part, fn = (rel_s.rsplit("/", 1) if "/" in rel_s else ("", rel_s))
        rel = f"studio/{sub_part}" if sub_part else "studio"
        if _CAT_SKIP.search(rel) or _WORK_FILE.match(fn): continue
        ext = os.path.splitext(fn)[1].lower()
        kind = meta.get("kind") or ("image" if ext in (".png", ".jpg", ".jpeg", ".webp") else "video" if ext in (".mp4", ".webm", ".mov") else None)
        if not kind: continue
        parts = rel.split("/")
        old_style = len(parts) > 1 and parts[1] in _TABS
        items.append({"filename": fn, "subfolder": rel, "type": "output", "kind": kind,
                      "size": int(meta.get("size") or 0), "mtime": float(meta.get("mtime") or 0),
                      "local": False,
                      "folder": "" if old_style else parts[1] if len(parts) > 1 else "", "tab": parts[1] if old_style else parts[2] if len(parts) > 2 else ""})
    items.sort(key=lambda x: -x["mtime"])
    _CAT.update(at=time.time(), items=items)
    return items


_COS_LABEL = re.compile(r"^Batch \d+ · (.+?)(?: \(([^)]*)\))?(?: · \d+/\d+)?$")
_COS_PROMPT = re.compile(r"cosplay(?:ing|s|ed)?\s+(?:as\s+)?([A-Z][\w'’.\- ]{1,40}?)\s+from\s+([A-Z0-9][\w'’:!.\- ]{1,50}?)(?=[,.;)]|\s+(?:in|with|wearing|at|on|she|her|and)\b)")


def _cosplay_index() -> list:
    """the cosplay characters: (id, [the character's name as words to look for]) — from 'Cosplay of Makima (Chainsaw Man)'"""
    try: chars = json.load(open(CHAR_FILE))
    except (OSError, ValueError): return []
    out = []
    for c in chars if isinstance(chars, list) else []:
        m = re.match(r"^Cosplay of (.+?)(?: \((.*)\))?$", str((c or {}).get("source") or ""))
        if m and c.get("id"): out.append((c["id"], m.group(1).strip().lower(), (m.group(2) or "").strip().lower()))
    return out


def _cosplay_of(m: dict, index: list) -> str | None:
    """which cosplay character a result shows, from how it was made: its Batch label, 'cosplaying X from Y' in its prompt,
    or a cosplay character's full name in its prompt (names of 4+ letters). → her id"""
    if not isinstance(m, dict) or not index: return None
    label, text = str(m.get("label") or ""), " ".join(str(m.get(k) or "") for k in ("label", "prompt", "idea", "character"))
    names = []
    if (x := _COS_LABEL.match(label)): names.append(x.group(1).strip().lower())
    names += [x.group(1).strip().lower() for x in _COS_PROMPT.finditer(text)]
    for n in names:
        for cid, cn, _ in index:
            if n == cn or n.split()[0] == cn.split()[0] and len(cn.split()[0]) >= 4: return cid
    low = text.lower()
    for cid, cn, _ in index:
        if len(cn) >= 4 and re.search(r"(?<![a-z])" + re.escape(cn) + r"(?![a-z])", low): return cid
    return None


async def catalog(req):
    """GET ?folder=&kind=&q=&offset=&limit= → {items, total, folders: [{name, count}]}. A result moved to (or made in) a project
    is grouped under "@<project id>" — so renaming a character, or moving results to them, keeps them together; the
    rest by their folder. folder= takes several keys, one per line (a character's id and every folder name they've had)."""
    items = await asyncio.to_thread(_catalog_scan)
    meta = _state_json("catalog_meta", {}) or {}
    want = {x for x in req.query.get("folder", "").split("\n") if x}
    kind, q = req.query.get("kind", ""), req.query.get("q", "").strip().lower()
    cos_index = _cosplay_index()
    cos_cache: dict = {}
    def key(it):
        k = f"{it['subfolder']}/{it['filename']}"
        m = meta.get(k)
        p = m.get("project") if isinstance(m, dict) else None
        if p and p != "testing": return f"@{p}"
        # never moved to a project (Batch made it in Free work, or the move was lost): a cosplay goes under her character
        if it["folder"] in ("Free work", "") and isinstance(m, dict):
            if k not in cos_cache: cos_cache[k] = _cosplay_of(m, cos_index)
            if cos_cache[k]: return f"@{cos_cache[k]}"
        return it["folder"]
    counts: dict = {}; thumbs: dict = {}
    for it in items:
        k = key(it); counts[k] = counts.get(k, 0) + 1
        if k not in thumbs and it["kind"] == "image": thumbs[k] = {"subfolder": it["subfolder"], "filename": it["filename"], "type": "output"}
    sel = [it for it in items if (not want or key(it) in want or it["folder"] in want) and (not kind or it["kind"] == kind) and it["folder"] != "Testing"]
    if req.query.get("fav"):  # only your ★ ones (the Studio's favourites: "output/<subfolder>/<file>")
        fav = _state_json("favorites", {}) or {}
        fav = fav if isinstance(fav, dict) else {}
        sel = [it for it in sel if fav.get(f"output/{it['subfolder']}/{it['filename']}")]
    if q:
        # every word must be there ("nun outfit" finds pictures whose words have both), in any order
        words = q.split()
        def hay(it):
            m = meta.get(f"{it['subfolder']}/{it['filename']}", {})
            return (" ".join(str(v) for v in m.values()) + " " + it["filename"] + " " + it["folder"]).lower() if isinstance(m, dict) else it["filename"].lower()
        sel = [it for it, h in ((it, hay(it)) for it in sel) if all(w in h for w in words)]
    off, lim = max(0, int(req.query.get("offset", 0) or 0)), min(500, max(1, int(req.query.get("limit", 120) or 120)))
    page = [{**it, **({"meta": meta[k]} if (k := f"{it['subfolder']}/{it['filename']}") in meta else {})} for it in sel[off:off + lim]]
    local_n = sum(1 for it in items if it.get("local", True))
    cloud_n = len(items) - local_n
    return web.json_response({"items": page, "total": len(sel), "local_count": local_n, "cloud_count": cloud_n,
                              "folders": sorted(({"name": k, "count": v, "thumb": thumbs.get(k)} for k, v in counts.items() if k != "Testing"), key=lambda x: -x["count"])})


async def catalog_project(req):
    """POST {files: [{subfolder, filename}], project} — results moved to another project (or Free work: project null)"""
    d = await req.json()
    meta = _state_json("catalog_meta", {}) or {}
    for f in (d.get("files") or [])[:2000]:
        if not isinstance(f, dict) or not f.get("filename"): continue
        k = f"{f.get('subfolder', '')}/{f['filename']}"
        m = dict(meta.get(k) or {})
        if d.get("project"): m["project"] = str(d["project"])[:80]
        else: m.pop("project", None)
        meta[k] = m
    _state_write("catalog_meta", meta)
    return web.json_response({"ok": True})


async def catalog_meta(req):
    """POST {files: [{subfolder, filename}], label, prompt, tab, character} — what a result was made from, for the catalog"""
    d = await req.json()
    meta = _state_json("catalog_meta", {}) or {}
    info = {k: str(d.get(k) or "")[:800] for k in ("label", "prompt", "tab", "character", "project", "loras") if d.get(k)}
    info["at"] = int(time.time())
    for f in (d.get("files") or [])[:64]:
        if isinstance(f, dict) and f.get("filename"): meta[f"{f.get('subfolder', '')}/{f['filename']}"] = info
    _state_write("catalog_meta", meta)
    return web.json_response({"ok": True})


# ------------------------------------------------------------------ smart clean-up (Storage → Suggested clean-up)
# What's probably not worth its disk, the way phone cleaners do it: grouped by reason, with sizes, nothing deleted until
# you've looked and pressed. Keepers are never suggested: starred (F in the viewer / ★), downloaded, a character's cover,
# training-set or reference picture, a scene's picture. Reasons:
#   early    — earlier tries of a prompt you kept changing (a "prompt family": the same project, near-identical words,
#              in a row). The last version is where you ended up, so its takes stay; the tries before it are suggested.
#   unopened — made 7+ days ago and never opened full-size (counted from the day this started being noted)
#   scratch  — ComfyUI's temp files and the Studio's work files, older than an hour
_WORD = re.compile(r"[a-z0-9']+")


def _tokens(p: str) -> frozenset:
    return frozenset(_WORD.findall((p or "").lower()))


def _refs_in(node, out: set):
    """every file a saved thing points at (covers, training sets, references…)"""
    if isinstance(node, dict):
        if node.get("filename") and "subfolder" in node: out.add(f"{node.get('subfolder') or ''}/{node['filename']}")
        for v in node.values(): _refs_in(v, out)
    elif isinstance(node, list):
        for v in node: _refs_in(v, out)


def _seen() -> dict:
    d = _state_json("catalog_seen", {}) or {}
    if not isinstance(d, dict) or "since" not in d: d = {"since": time.time(), "files": {}}; _state_write("catalog_seen", d)
    return d


async def catalog_seen(req):
    """POST {files: [{subfolder, filename}], how: "open" | "dl"} — you opened these full-size, or downloaded them"""
    d = await req.json()
    how = "dl" if d.get("how") == "dl" else "open"
    s = _seen(); files = s.setdefault("files", {}); n = 0
    for f in (d.get("files") or [])[:500]:
        if not isinstance(f, dict) or not f.get("filename"): continue
        k = f"{f.get('subfolder') or ''}/{f['filename']}"
        if how == "dl" or files.get(k, [0, ""])[1] != "dl": files[k] = [int(time.time()), how]; n += 1
    if n: _state_write("catalog_seen", s)
    return web.json_response({"ok": True})


def _scratch_files() -> list:
    out, now = [], time.time()
    for root in (os.path.join(COMFY_DIR, "temp"), os.path.join(OUTPUT, "studio", "_work"), IMPORT_DIR):
        for dp, _dirs, fns in os.walk(root):
            for fn in fns:
                p = os.path.join(dp, fn)
                try: st = os.stat(p)
                except OSError: continue
                if now - st.st_mtime > 3600: out.append((p, st.st_size))
    return out


def _cleanup_scan() -> dict:
    items = [it for it in _catalog_scan() if it["folder"] != "Testing"]
    meta = _state_json("catalog_meta", {}) or {}
    favs = _state_json("favorites", {}) or {}
    seen = _seen(); opened = seen.get("files") or {}; since = float(seen.get("since") or time.time())
    pinned: set = set()
    for name in ("characters", "scenes"): _refs_in(_state_json(name, None), pinned)
    key = lambda it: f"{it['subfolder']}/{it['filename']}"
    def keeper(it) -> str:
        k = key(it)
        if favs.get(f"output/{k}"): return "starred"
        if opened.get(k, [0, ""])[1] == "dl": return "downloaded"
        if k in pinned: return "used by a character or scene"
        return ""
    # prompt families, per project and kind, in the order things were made
    groups: dict = {}
    for it in sorted(items, key=lambda x: x["mtime"]):
        m = meta.get(key(it))
        if isinstance(m, dict) and (m.get("prompt") or "").strip(): groups.setdefault((it["folder"], it["kind"]), []).append((it, m))
    families, early = [], []
    for (folder, kind), rows in groups.items():
        fams: list = []
        for it, m in rows:
            p = m["prompt"].strip(); t = _tokens(p); lo = (m.get("loras") or "").strip()
            fam = None
            for f in reversed(fams[-12:]):
                lt = f["tokens"]; union = len(t | lt) or 1
                if p == f["versions"][-1]["prompt"] or len(t & lt) / union >= 0.55: fam = f; break
            if fam is None:
                fam = {"id": f"f{len(families) + len(fams)}_{abs(hash((folder, kind, p))) % 10**8}", "folder": folder, "kind": kind, "tokens": t, "versions": []}; fams.append(fam)
            v = fam["versions"][-1] if fam["versions"] else None
            if v is None or v["prompt"] != p or v["loras"] != lo:
                prev_t = _tokens(v["prompt"]) if v else frozenset()
                v = {"prompt": p, "loras": lo, "at": it["mtime"], "files": [],
                     "added": sorted(t - prev_t)[:12] if fam["versions"] else [], "removed": sorted(prev_t - t)[:12] if fam["versions"] else [],
                     "loras_changed": bool(fam["versions"]) and lo != fam["versions"][-1]["loras"]}
                fam["versions"].append(v)
            v["files"].append(it); fam["tokens"] = t
        for f in fams:
            if len(f["versions"]) < 2: continue
            vs = []
            for i, v in enumerate(f["versions"]):
                final = i == len(f["versions"]) - 1
                fl = []
                for it in v["files"]:
                    why = keeper(it)
                    row = {"subfolder": it["subfolder"], "filename": it["filename"], "type": "output", "kind": it["kind"], "size": it["size"], "mtime": it["mtime"], "keep": why or ("where you ended up" if final else "")}
                    fl.append(row)
                    if not final and not why: early.append({**row, "family": f["id"], "version": i + 1})
                vs.append({"n": i + 1, "prompt": v["prompt"][:600], "loras": v["loras"], "at": v["at"], "added": v["added"], "removed": v["removed"], "loras_changed": v["loras_changed"], "final": final, "files": fl})
            families.append({"id": f["id"], "folder": f["folder"] or "Older results", "kind": f["kind"], "title": f["versions"][-1]["prompt"][:90], "versions": vs})
    early_keys = {f"{x['subfolder']}/{x['filename']}" for x in early}
    early_keys |= {f"{x['subfolder']}/{x['filename']}" for f in families for v in f["versions"] if v["final"] for x in v["files"]}  # where you ended up: not "unopened" either
    week = time.time() - 7 * 86400
    unopened = [{"subfolder": it["subfolder"], "filename": it["filename"], "type": "output", "kind": it["kind"], "size": it["size"], "mtime": it["mtime"]}
                for it in items if since <= it["mtime"] < week and key(it) not in opened and key(it) not in early_keys and not keeper(it)]
    scratch = _scratch_files()
    du = shutil.disk_usage(COMFY_DIR)
    families.sort(key=lambda f: -sum(x["size"] for v in f["versions"] if not v["final"] for x in v["files"] if not x["keep"]))
    return {"disk": {"total": du.total, "free": du.free}, "since": since, "keepers": sum(1 for it in items if keeper(it)), "results": len(items),
            "early": {"count": len(early), "bytes": sum(x["size"] for x in early), "items": early[:4000]},
            "unopened": {"count": len(unopened), "bytes": sum(x["size"] for x in unopened), "items": unopened[:4000]},
            "scratch": {"count": len(scratch), "bytes": sum(b for _p, b in scratch)},
            "families": families[:200]}


async def cleanup(req):
    """GET → what could go (see above). POST {do: "scratch"} → delete the temp / work files older than an hour."""
    if req.method == "GET":
        return web.json_response(await asyncio.to_thread(_cleanup_scan))
    d = await req.json()
    if d.get("do") != "scratch": raise web.HTTPBadRequest(text="unknown")
    def go():
        n = b = 0
        for p, size in _scratch_files():
            try: os.remove(p); n += 1; b += size
            except OSError: pass
        return n, b
    n, b = await asyncio.to_thread(go)
    return web.json_response({"ok": True, "files": n, "bytes": b, "message": f"Removed {n} temp file{'' if n == 1 else 's'} · {b / 2**30:.1f} GB freed"})


async def site_push(req):
    d = await req.json()
    jid = uuid.uuid4().hex[:10]
    SITE_JOBS[jid] = job = {"id": jid, "status": "running", "step": "starting", "done": 0, "total": 0}
    _spawn(_site_push(job, d))
    return web.json_response(job)


async def site_push_status(req):
    j = SITE_JOBS.get(req.match_info["id"])
    if not j: raise web.HTTPNotFound()
    return web.json_response(j)


# ------------------------------------------------------------------ Grok tab relay
# "Prompt writer: Grok tab": the Studio leaves a request here, the H3 Grok helper (a userscript in the owner's own
# browser, on grok.com) picks it up, types it into Grok, and posts Grok's reply back. The helper's routes are under
# /grok-relay/ (no front-door password — the helper can't send it) and need this rental's relay token instead, which the
# Studio hands to the Grok tab it opens. Nothing about Grok (no login) is kept on the rental.
import secrets as _secrets
GROK_TOKEN = _secrets.token_urlsafe(24)
GROK: dict[str, dict] = {}
GROK_SEEN = {"t": 0.0, "where": ""}
USERSCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "h3-grok.user.js")


def _grok_ok(req) -> bool:
    t = req.headers.get("X-H3-Token") or req.query.get("token") or ""
    return _secrets.compare_digest(t, GROK_TOKEN)


async def grok_status(req):
    return web.json_response({"connected": time.time() - GROK_SEEN["t"] < 25, "seen": GROK_SEEN["t"], "token": GROK_TOKEN})


async def grok_ask(req):
    d = await req.json()
    text = str(d.get("text") or "").strip()
    if not text: raise web.HTTPBadRequest(text="empty")
    for k in [k for k, v in GROK.items() if time.time() - v["t"] > 3600]: GROK.pop(k, None)
    gid = uuid.uuid4().hex[:12]
    pics = []
    for n in (d.get("images") or [])[:6]:
        try:
            p = safe_join(INPUT, str(n))
            if os.path.isfile(p): pics.append(p)
        except web.HTTPException:
            pass
    GROK[gid] = {"id": gid, "text": text, "state": "new", "t": time.time(), "taken": 0.0, "images": pics}
    return web.json_response({"id": gid})


async def grok_result(req):
    j = GROK.get(req.match_info["id"])
    if not j: raise web.HTTPNotFound()
    return web.json_response({k: j.get(k) for k in ("state", "answer", "error")})


async def grok_cancel(req):
    GROK.pop(req.match_info["id"], None)
    return web.json_response({"ok": True})


async def relay_next(req):
    if not _grok_ok(req): raise web.HTTPForbidden(text="bad token — open the Grok tab again from the Studio")
    GROK_SEEN["t"] = time.time()
    now = time.time()
    # a request the Grok tab took but never answered (tab closed, reloaded) is offered again after 8 minutes
    for j in sorted(GROK.values(), key=lambda x: x["t"]):
        if j["state"] == "new" or (j["state"] == "taken" and now - j["taken"] > 480):
            j["state"], j["taken"] = "taken", now
            return web.json_response({"id": j["id"], "text": j["text"],
                                      "images": [{"url": f"/grok-relay/img/{j['id']}/{i}", "name": os.path.basename(p)} for i, p in enumerate(j.get("images") or [])]})
    return web.json_response({})


async def relay_answer(req):
    if not _grok_ok(req): raise web.HTTPForbidden(text="bad token")
    GROK_SEEN["t"] = time.time()
    d = await req.json()
    j = GROK.get(str(d.get("id") or ""))
    if not j: return web.json_response({"ok": False, "why": "gone"})
    if d.get("error"): j["state"], j["error"] = "error", str(d["error"])[:500]
    else: j["state"], j["answer"] = "done", str(d.get("text") or "")
    return web.json_response({"ok": True})


async def relay_img(req):
    """a picture attached to a request, for the Grok tab (token-checked like the rest of the relay)"""
    if not _grok_ok(req): raise web.HTTPForbidden(text="bad token")
    j = GROK.get(req.match_info["id"])
    try: p = (j or {}).get("images", [])[int(req.match_info["n"])]
    except (IndexError, ValueError): raise web.HTTPNotFound()
    return web.FileResponse(p)


async def relay_script(req):
    try:
        with open(USERSCRIPT, encoding="utf-8") as f: body = f.read()
    except OSError: raise web.HTTPNotFound()
    return web.Response(text=body, content_type="text/javascript", headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ your own PC (H3_LOCAL=1): this helper is also the front door
# On a rental Caddy serves the Studio, routes /studio-api to this helper and everything else to ComfyUI. On your PC there's no
# Caddy: this helper serves the Studio's files, reports which models are on your PC (/h3-downloads) and passes everything
# else through to ComfyUI Desktop (STUDIO_COMFY, normally http://127.0.0.1:8000), websockets included.
STUDIO_DIST = os.environ.get("H3_STUDIO_DIST") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "studio", "dist")
MODELS_TXT = os.environ.get("H3_MODELS_TXT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "models.txt")
# picture work that fits a 16 GB card; the rest needs the rental's NVIDIA card
LOCAL_GROUPS = {"image", "krea_te", "kedit", "kedit2", "sam", "anime", "animeref"}
LOCAL_WHY = {"writer": "On your PC prompts come from your Grok tab: Prompt writer → Grok tab", "writer_xl": "On your PC prompts come from your Grok tab"}
_HOP = {"host", "content-length", "transfer-encoding", "connection", "keep-alive", "upgrade", "origin", "referer", "accept-encoding"}


def _local_groups() -> list[dict]:
    groups, cur = [], None
    try:
        lines = open(MODELS_TXT, encoding="utf-8").read().splitlines()
    except OSError:
        return []
    for ln in lines:
        m = re.match(r"#\s*@group\s+(\S+)\s+(.+)", ln)
        if m:
            cur = {"id": m.group(1), "label": m.group(2).strip(), "files": []}; groups.append(cur); continue
        if not cur or not ln.strip() or ln.lstrip().startswith("#"): continue
        parts = ln.split()
        if len(parts) < 2: continue
        name = parts[2] if len(parts) > 2 and "=" not in parts[2] else unquote(urlparse(parts[1]).path.rsplit("/", 1)[-1])
        cur["files"].append(os.path.join(MODELS, parts[0], name))
    out = []
    for g in groups:
        here = g["id"] in LOCAL_GROUPS
        have = here and g["files"] and all(os.path.isfile(f) for f in g["files"])
        state = "done" if have else "waiting" if here else "skipped"
        why = None if have else ("Not on your PC yet — run “1 - Setup (run once).bat” again" if here else LOCAL_WHY.get(g["id"], "Rental only — needs the rental's NVIDIA card"))
        out.append({"id": g["id"], "label": g["label"], "state": state, "error": None, "why": why, "pct": 100 if have else 0, "left_s": 0 if have else -1,
                    "total_mb": 0, "done_mb": 0, "can_later": False})
    return out


async def local_downloads(req):
    return web.json_response({"active": False, "local": True, "groups": _local_groups(), "pct": 100, "mbps": 0, "left_s": -1,
                              "gpu": {"name": os.environ.get("H3_GPU_NAME", "your PC"), "vram_mb": int(os.environ.get("H3_VRAM_MB", "16000")), "images_only": True}})


async def local_studio(req):
    rel = req.match_info.get("tail", "")
    root = os.path.abspath(STUDIO_DIST)
    path = os.path.abspath(os.path.join(root, rel)) if rel else ""
    if not rel or not path.startswith(root) or not os.path.isfile(path):
        path = os.path.join(root, "index.html")
        return web.FileResponse(path, headers={"Cache-Control": "no-store"})
    return web.FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable"} if "/assets/" in path.replace(os.sep, "/") else {})


# small previews for grids (Catalog, pickers): a WebP a few dozen KB instead of a multi-MB PNG, made once and kept on disk
# (outside the backed-up folders), keyed by the file's path, size and time — a changed file gets a new one. Videos: a frame.
THUMB_DIR = os.environ.get("H3_THUMBS") or os.path.join(os.path.dirname(os.path.realpath(OUTPUT)), "h3_thumbs")
THUMB_SIZES = (192, 384, 768)
_THUMB_GATE: asyncio.Semaphore | None = None


def _make_thumb(src: str, dst: str, w: int) -> bool:
    import subprocess
    from PIL import Image, ImageOps
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + f".{os.getpid()}.tmp.webp"
    if re.search(r"\.(mp4|webm|mov|mkv)$", src, re.I):
        for ss in ("0.5", "0"):
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", ss, "-i", src, "-frames:v", "1", "-vf", f"scale='min({w},iw)':-2", "-quality", "70", tmp], capture_output=True, timeout=60)
            if r.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp): os.replace(tmp, dst); return True
        return False
    im = Image.open(src)
    im.draft("RGB", (w * 2, w * 2))  # JPEGs decode at a smaller size straight away
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA"); bg = Image.new("RGB", im.size, (24, 24, 27)); bg.paste(im, mask=im.split()[-1]); im = bg
    else: im = im.convert("RGB")
    im.thumbnail((w, w * 3), Image.LANCZOS)
    im.save(tmp, "WEBP", quality=72, method=4)
    os.replace(tmp, dst)
    return True


async def thumb(req):
    """/studio-api/thumb?filename&subfolder&type&w=384 — a small preview of a picture (or a video's frame).
    In Lazy Mode, serves pre-restored cloud WebP previews or Google Drive's ~25 KB thumbnailLink without pulling full files."""
    global _THUMB_GATE
    q = req.query
    try: w = int(q.get("w", 384))
    except ValueError: w = 384
    w = min(THUMB_SIZES, key=lambda x: abs(x - w))
    ftype = q.get("type", "output")
    p = safe_join(folder(ftype), q.get("subfolder", "") or "", q.get("filename", ""))
    if not os.path.isfile(p):
        if ftype == "output":
            rel, ent = _cloud_entry_for_path(p)
            if rel:
                ct = _cloud_thumb_path(rel)
                if ct and os.path.isfile(ct):
                    return web.FileResponse(ct, headers={"Cache-Control": "public, max-age=31536000, immutable", "Content-Type": "image/webp"})
                if ent is not None:
                    # Try Google Drive's built-in ~25 KB thumbnail first (works for both images AND videos!)
                    fid = str(ent.get("id") or "")
                    if fid:
                        got_t = await _cloud_fetch_drive_thumb(rel, fid)
                        if got_t and os.path.isfile(got_t):
                            return web.FileResponse(got_t, headers={"Cache-Control": "public, max-age=31536000, immutable", "Content-Type": "image/webp"})
                    # Fallback for images (non-Google remote or missing Drive thumb): materialize the single image on demand
                    if ent.get("kind") == "image" and int(ent.get("size") or 0) <= 45 * (1 << 20):
                        if not await _cloud_ensure_path(p):
                            raise web.HTTPNotFound()
                    else:
                        raise web.HTTPNotFound()
                else:
                    raise web.HTTPNotFound()
            else:
                raise web.HTTPNotFound()
        else:
            raise web.HTTPNotFound()
    st = os.stat(p)
    key = hashlib.sha1(f"{p}|{st.st_mtime_ns}|{st.st_size}|{w}".encode()).hexdigest()
    dst = os.path.join(THUMB_DIR, key[:2], key + ".webp")
    if not os.path.isfile(dst):
        _THUMB_GATE = _THUMB_GATE or asyncio.Semaphore(max(2, min(8, (os.cpu_count() or 4) // 2)))
        async with _THUMB_GATE:
            ok = False
            if not os.path.isfile(dst):
                try: ok = await asyncio.to_thread(_make_thumb, p, dst, w)
                except Exception as e: print("thumb:", type(e).__name__, str(e)[:120], flush=True)  # noqa: BLE001
            if ok and w == 384 and ftype == "output":
                rel_c = _cloud_rel_from_path(p)
                ct = _cloud_thumb_path(rel_c) if rel_c else None
                if ct and not os.path.isfile(ct):
                    try:
                        os.makedirs(os.path.dirname(ct), exist_ok=True)
                        shutil.copy2(dst, ct)
                    except OSError:
                        pass
            if not ok and not os.path.isfile(dst):
                # couldn't make one (an odd format): the file itself, or nothing for a video
                if re.search(r"\.(mp4|webm|mov|mkv)$", p, re.I): raise web.HTTPNotFound()
                return web.FileResponse(p, headers={"Cache-Control": "public, max-age=86400"})
    return web.FileResponse(dst, headers={"Cache-Control": "public, max-age=31536000, immutable", "Content-Type": "image/webp"})


async def studio_view(req):
    """GET/HEAD /studio-api/view?filename&subfolder&type — serves output/studio files directly from disk, or transparently
    fetches them on-demand from Drive in Lazy Mode (~0.3-1 s) and caches locally. HEAD never downloads from Drive."""
    import mimetypes
    q = req.query
    ftype = q.get("type", "output")
    try:
        p = safe_join(folder(ftype), q.get("subfolder", "") or "", q.get("filename", ""))
    except web.HTTPException:
        raise web.HTTPNotFound()
    if req.method == "HEAD":
        ctype = mimetypes.guess_type(p)[0] or "application/octet-stream"
        if os.path.isfile(p):
            return web.Response(status=200, headers={"Content-Type": ctype, "Content-Length": str(os.path.getsize(p)), "Accept-Ranges": "bytes", "Cache-Control": "public, max-age=86400"})
        if ftype == "output":
            _, ent = _cloud_entry_for_path(p)
            if ent is not None:
                return web.Response(status=200, headers={"Content-Type": ctype, "Content-Length": str(int(ent.get("size") or 0)), "Accept-Ranges": "bytes", "X-H3-Source": "cloud"})
        raise web.HTTPNotFound()
    if not os.path.isfile(p) and ftype == "output":
        await _cloud_ensure_path(p)
    if os.path.isfile(p):
        return web.FileResponse(p, headers={"Cache-Control": "public, max-age=86400"})
    if LOCAL:
        return await comfy_proxy(req)
    raise web.HTTPNotFound()


async def local_view(req):
    """pictures and videos straight from the folders (faster than going through ComfyUI, and ComfyUI Desktop may not serve
    every folder the Studio uses); anything not found here still goes to ComfyUI"""
    q = req.query
    ftype = q.get("type", "output")
    try:
        p = safe_join(folder(ftype), q.get("subfolder", "") or "", q.get("filename", ""))
    except web.HTTPException:
        p = ""
    if p and not os.path.isfile(p) and ftype == "output" and req.method == "GET":
        await _cloud_ensure_path(p)
    if p and os.path.isfile(p):
        return web.FileResponse(p, headers={"Cache-Control": "public, max-age=86400"})
    return await comfy_proxy(req)


# Windows ComfyUI names model files in subfolders with a backslash ("Krea2\\x.safetensors"); the Studio (built for Linux
# rentals) uses "/". Translate both ways: the model lists ComfyUI sends get "/", the jobs the Studio sends get "\\".
_MODEL_FILE = re.compile(r"\.(safetensors|sft|gguf|ckpt|pt|pth|bin|onnx)$", re.I)
_WIN = os.name == "nt"


def _slashes(o, to: str):
    frm = "\\" if to == "/" else "/"
    if isinstance(o, str):
        return o.replace(frm, to) if frm in o and _MODEL_FILE.search(o) and "://" not in o else o
    if isinstance(o, list): return [_slashes(x, to) for x in o]
    if isinstance(o, dict): return {k: _slashes(v, to) for k, v in o.items()}
    return o


# On a 16 GB card the full Krea 2 (12 GB, fp8 - which AMD cards can't even compute in) doesn't fit next to everything else, so
# ComfyUI keeps swapping pieces in and out (minutes per step). The compressed Q5 copy (~9 GB) fits: every job that loads
# Krea 2 gets it instead. H3_USE_GGUF=0 in keys.txt switches this off.
KREA_FULL = "krea2_turbo_fp8_scaled.safetensors"
KREA_GGUF = os.environ.get("H3_KREA_GGUF", "krea2_turbo_bf16-Q5_0.gguf")


def _local_steps(graph: dict):
    """Krea 2 Turbo is made for 4-8 steps; on your PC every step counts, so pictures that use it run at most H3_MAX_STEPS (8)"""
    cap = int(os.environ.get("H3_MAX_STEPS", "8") or 0)
    nodes = (graph.get("prompt") or {}).values()
    krea = any(isinstance(n, dict) and n.get("class_type") in ("UNETLoader", "UnetLoaderGGUF") and "krea2_turbo" in str(n.get("inputs", {}).get("unet_name", "")) for n in nodes)
    if not cap or not krea: return
    for n in nodes:
        if isinstance(n, dict) and n.get("class_type") in ("KSampler", "KSamplerAdvanced") and isinstance(n.get("inputs", {}).get("steps"), int) and n["inputs"]["steps"] > cap:
            n["inputs"]["steps"] = cap


def _use_gguf(graph: dict):
    _local_steps(graph)
    if os.environ.get("H3_USE_GGUF", "1") == "0": return
    if not any(os.path.isfile(os.path.join(MODELS, d, KREA_GGUF)) for d in ("diffusion_models", "unet")): return
    for n in (graph.get("prompt") or {}).values():
        if isinstance(n, dict) and n.get("class_type") == "UNETLoader" and str(n.get("inputs", {}).get("unet_name", "")).replace("\\", "/").endswith(KREA_FULL):
            n["class_type"] = "UnetLoaderGGUF"
            n["inputs"] = {"unet_name": KREA_GGUF}


async def comfy_proxy(req):
    target = COMFY.rstrip("/") + req.rel_url.path_qs
    path = req.rel_url.path
    if _WIN and req.method == "GET" and re.search(r"/(object_info|models)(/|$)", path):
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(target) as r:
                    if r.status == 200 and "json" in r.headers.get("Content-Type", ""):
                        return web.json_response(_slashes(await r.json(), "/"))
        except aiohttp.ClientConnectorError:
            return web.Response(status=502, text="ComfyUI isn't running — open the ComfyUI app first, then reload this page.")
    if LOCAL and req.method == "POST" and re.search(r"/prompt$", path):
        try:
            d = await req.json()
            if _WIN: d = _slashes(d, "\\")
            _use_gguf(d)
            async with aiohttp.ClientSession() as s:
                async with s.post(target, json=d) as r:
                    return web.Response(status=r.status, body=await r.read(), content_type=r.content_type)
        except aiohttp.ClientConnectorError:
            return web.Response(status=502, text="ComfyUI isn't running — open the ComfyUI app first, then reload this page.")
    if req.headers.get("Upgrade", "").lower() == "websocket":
        down = web.WebSocketResponse(max_msg_size=0); await down.prepare(req)
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect("ws" + target[4:], max_msg_size=0) as up:
                async def pipe(a, b):
                    async for m in a:
                        if m.type == aiohttp.WSMsgType.TEXT: await b.send_str(m.data)
                        elif m.type == aiohttp.WSMsgType.BINARY: await b.send_bytes(m.data)
                        else: break
                tasks = [asyncio.create_task(pipe(down, up)), asyncio.create_task(pipe(up, down))]
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in tasks: t.cancel()
        return down
    headers = {k: v for k, v in req.headers.items() if k.lower() not in _HOP}
    body = await req.read()
    try:
        async with aiohttp.ClientSession() as s:
            async with s.request(req.method, target, data=body or None, headers=headers, allow_redirects=False) as r:
                resp = web.StreamResponse(status=r.status, headers={k: v for k, v in r.headers.items() if k.lower() not in _HOP | {"content-encoding"}})
                await resp.prepare(req)
                async for chunk in r.content.iter_chunked(1 << 16): await resp.write(chunk)
                await resp.write_eof()
                return resp
    except aiohttp.ClientConnectorError:
        return web.Response(status=502, text="ComfyUI isn't running — open the ComfyUI app first, then reload this page.")


# ------------------------------------------------------------------ manual wave launcher (Wave A / B / C / Custom bulk runner)
WAVE_RUNS: dict[str, dict] = {}
_WAVE_CHAR_LOCK: asyncio.Lock | None = None
_WAVE_META_LOCK: asyncio.Lock | None = None

_WAVE_KREA_UNET = "krea2_turbo_fp8_scaled.safetensors"
_WAVE_FINEPORN_UNET = "civitai/FinePorn_V_fp8.safetensors"
_WAVE_DESIREX_UNET = "civitai/BSS_DesireX2_INT8_ConvRot.safetensors"
_WAVE_KREA_CLIP = "qwen3VL4BAbliteratedComfyui_v10_full_fp8.safetensors"
_WAVE_KREA_VAE = "qwen_image_vae.safetensors"
_WAVE_ID_V2 = "Krea2/krea2_identity_edit_v2.safetensors"
_WAVE_GEN_V2 = "Krea2/krea2_general_edit_v2.safetensors"
_WAVE_SAM3_CKPT = "sam3.1_multiplex_fp16.safetensors"

_WAVE_LORAS = {
    "snap_v2": "civitai/RealisticSnapshotKrea2V2.safetensors",
    "hotshot": "civitai/hotShotKreaSelfie_v1.safetensors",
    "nude": "civitai/realistic_nudes_krea2_v2.safetensors",
    "wet": "civitai/wetness_krea2_loraholic.safetensors",
    "pawg22": "civitai/PAWGK2.2.safetensors",
    "snofs": "civitai/snofs_krea_v1_5.safetensors",
    "cum": "civitai/realcumk4.safetensors",
    "cowgirl": "civitai/Cowgirl_Position_Krea2.safetensors",
    "nsfw_helper": "civitai/nsfw_helper_slider_loraholic.safetensors",
    "look": "civitai/TheLook-Krea2Turbo.safetensors",
    "emo": "civitai/Emotions_V1.safetensors",
}

# Anime Wave Engine (Anima 2B + NoobAI/Illustrious + 1.5x neural anime hi-res fix)
_WAVE_ANIMA_BASE_UNET = "anima-base-v1.0.safetensors"
_WAVE_ANIMA_HOSEKI_UNET = "civitai/Hoseki_LustrousMix_animaBaseV1_v1.safetensors"
_WAVE_ANIMA_JANIMA_UNET = "civitai/JANIMA29b_V1.1_bf16.safetensors"
_WAVE_ANIMA_UNHOLY_UNET = "civitai/UnholyDesireMixDarkSerenity_V3_Anima.safetensors"
_WAVE_ANIMA_CLIP = "qwen_3_06b_base.safetensors"
_WAVE_ANIMA_VAE = "qwen_image_vae.safetensors"
_WAVE_NOOB_CKPT = "NoobAI-XL-v1.1.safetensors"
_WAVE_NOOB_UNHOLY_CKPT = "civitai/unholyDesireMixSinister_v90.safetensors"
_WAVE_IPADAPTER_SDXL = "ip-adapter-plus_sdxl_vit-h.safetensors"
_WAVE_CLIP_VISION_H = "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors"
_WAVE_ANIME_UPSCALERS = (
    "4x-AnimeSharp.pth",
    "RealESRGAN_x4plus_anime_6B.pth",
    "4x_IllustrationJaNai_V1_DAT2_190k.pth",
)
_WAVE_ANIME_PRIORITY_LORAS = {
    "anima-highres-aesthetic-boost.safetensors",
    "anima-base-1-masterpiece-v51.safetensors",
    "anima_context_detailer_base10.safetensors",
    "rendering_detailer_base10-000400.safetensors",
    "s1_dramatic_lighting_anima_v1.safetensors",
    "hips-slider-anima.safetensors",
    "ass-slider-anima5.safetensors",
    "breasts_size_slideranima6.safetensors",
    "waist-slider-anima4.safetensors",
    "thigh-anima-protect-x1.5.safetensors",
    "goosing.safetensors",
    "nyanyastylev1.5.safetensors",
    "niji_semi_realism_v5.safetensors",
    "ningenmame_v2.safetensors",
    "f1f_v1_epoch30.safetensors",
    "tanjiu_v1.safetensors",
    "olgadiscordia-anima-nvwls-v1.safetensors",
}
_WAVE_BOGUS_TRIGGERS = {
    "", "none", "n/a", "na", "needed", "required", "no trigger", "no triggers",
    "not needed", "not required", "optional", "masterpiece", "best quality", "very aesthetic",
}
_WAVE_KREA_LORA_EXCLUDE_RE = re.compile(
    r"krea2|krea[-_]|pawg|snofs|realcum|fineporn|desirex|lookdaal|thelook|emotions_v1|hotshot|realisticsnapshot|inline-skin|cowgirl_position_krea2|wetness_krea2|nsfw_helper_slider_loraholic",
    re.I,
)

_WAVE_MINOR_RE = re.compile(
    r"\b(?:underage|preteen|pre-teen|child|children|toddler|infant|baby|loli|lolita|shota|kid|kids|"
    r"schoolgirl|schoolboy|high\s*school(?:er)?|middle\s*school|elementary\s*school|junior\s*high|"
    r"minor|minors|teenager|barely\s*legal|1[0-7]\s*(?:yo|y/o|years?\s*old))\b",
    re.I,
)

_WAVE_DOMMY_HOURGLASS = {
    "alcine", "tsuna", "rangi", "cantara", "eve", "kafra", "flory", "nox",
    "oleane", "albado", "arle", "makia", "makime", "makina", "satsu", "mavi",
    "nicolette", "namiko", "eulia", "felicity", "marla",
}
_WAVE_SLIM_THICK = {
    "janey", "tiva", "bernie", "mika", "harleen", "ahry", "bulme", "ori",
    "sylke", "elektre", "larissa", "jillian", "kaisa", "camila", "lumi", "lupe", "rin", "raven",
}
_WAVE_ATHLETIC_TONED = {
    "mirka", "brigid", "wren", "natasha", "ito", "shea", "hale",
    "pola", "sabra", "somra", "gwennie", "rova", "jube", "pura", "dell",
}
_WAVE_PETITE_SLENDER = {
    "frier", "huta", "hatsu", "ruki", "amelie", "furine", "kobie", "momoko",
    "pau", "bubbles", "shizu", "tohsake", "kasene", "fiona", "elin", "gwena",
}
_WAVE_DOM_ATTITUDE = {
    "alcine", "makime", "makia", "makina", "arle", "eve", "kafra", "satsu",
    "albado", "nox", "oleane", "flory", "mavi", "camila", "eulia", "cantara", "bonnie",
}


def _wave_locks():
    global _WAVE_CHAR_LOCK, _WAVE_META_LOCK
    if _WAVE_CHAR_LOCK is None:
        _WAVE_CHAR_LOCK = asyncio.Lock()
    if _WAVE_META_LOCK is None:
        _WAVE_META_LOCK = asyncio.Lock()
    return _WAVE_CHAR_LOCK, _WAVE_META_LOCK


def _wave_detect_gpus() -> int:
    bk = [x.strip() for x in os.environ.get("COMFY_BACKENDS", "").split(",") if x.strip()]
    if bk:
        return max(1, len(bk))
    try:
        out = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=8).stdout
        n = sum(1 for ln in out.splitlines() if ln.strip().startswith("GPU "))
        if n >= 1:
            return n
    except Exception:  # noqa: BLE001
        pass
    return 1


def _wave_chunk_size(gpus: int) -> int:
    """Rolling chunk size for the stage-batched wave engine.
    Batch 2x GPUs (up to 16 chars on 8x GPUs) so every stage barrier keeps 100% of GPUs busy
    while cutting 13 GB UNET reload swaps (FinePorn <-> Krea2 <-> SAM3) in half with zero quality change."""
    g = max(1, int(gpus or 1))
    return min(16, max(2, g * 2))


def _wave_resolve_asset(want: str, installed: dict[str, str]) -> str | None:
    if not want:
        return None
    low = want.replace("\\", "/").lower()
    if low in installed:
        return installed[low]
    base = low.split("/")[-1]
    for k, v in installed.items():
        if k.split("/")[-1] == base:
            return v
    return None


def _wave_sanitize_lore(text: str) -> str:
    """Prevent literal image-model hallucinations from food-named pets in character lore (e.g. Beth's cat 'Pickle')."""
    if not text:
        return ""
    out = re.sub(r"\b(?:with|and)\s+Pickle\b(?!\s+(?:the\s+)?cat)", "with her tabby cat", text, flags=re.I)
    out = re.sub(r"\b(?:named|called)\s+Pickle\b", "tabby cat", out, flags=re.I)
    out = re.sub(r"\bPickle\b(?=\s+(?:on|in|sleeping|curled|lounging|perched))", "her tabby cat", out, flags=re.I)
    return out


_GENERIC_SKIN_FILLERS = frozenset({
    "fair skin", "pale skin", "light skin", "fair-skinned", "light-skinned",
    "pale", "pale, fair skin", "fair", "light", "white skin",
})

_WAVE_COSPLAY_MOTIFS: dict[str, dict[str, str]] = {
    # All 50 live UrGF Cosplays (visually audited against live portraits) + 9 benchmark/draft entries
    "ahry": {
        "ethnicity": "Korean",
        "keep_always": "long flowing black hair, tall pointed black fox ears on top of her head, golden yellow eyes, and thin gold choker",
        "costume_kink": "her red-and-white gold-trimmed kimono dress parted wide open off her shoulders and hiked high around her waist exposing her bare natural breasts and wet pussy with her tall black fox ears and white thigh-high stockings still on",
    },
    "amelie": {
        "ethnicity": "British Caucasian",
        "keep_always": "long straight blonde hair with bangs, black hair clips, bright blue eyes, and clean bare smooth upper lip",
        "costume_kink": "her tan trench coat and white collared shirt unbuttoned wide open over her bare natural breasts and brown plaid pleated skirt hiked high around her waist with brown knee-high socks still on",
    },
    "arle": {
        "ethnicity": "pale European",
        "keep_always": "short layered white bob hair with dark streaks and side bangs, black eyepatch with red cross over her right eye, and piercing red left eye",
        "costume_kink": "her black-and-grey gold-trimmed gothic coat and white ruffled shirt unbuttoned wide open over her bare natural breasts with black leather pants unzipped and pulled down below her hips, black eyepatch with red cross intact",
    },
    "asune": {
        "ethnicity": "Japanese",
        "keep_always": "long light-brown hair with side braid and white hair clip, warm brown eyes, and delicate Japanese facial features",
        "costume_kink": "her white-and-red knight armor dress unfastened open at the chest exposing her bare natural breasts and red skirt panels hiked high around her waist with white thigh-high stockings still on",
        "recast_ethnicity": "stunning 24-year-old Japanese woman with delicate authentic Japanese facial features, warm almond brown eyes, smooth natural warm ivory Asian skin",
    },
    "bernie": {
        "ethnicity": "fair-skinned Caucasian",
        "keep_always": "long orange-red twin braids with bangs, bright amber-orange eyes, and warm orange eye makeup",
        "costume_kink": "her black-and-white flame cropped jacket unzipped wide open with her black leather flame bralette pulled down below her bare natural breasts and flame-patterned shorts unbuttoned and pushed down with black orange-trimmed thigh-high boots still on",
    },
    "brigid": {
        "ethnicity": "Swedish Caucasian",
        "keep_always": "long auburn-brown high ponytail with side braid and bangs, heavy natural freckles across her nose and cheeks, and warm brown eyes",
        "costume_kink": "her bronze chest armor unbuckled and navy-and-red bodysuit unzipped down past her waist exposing her bare natural breasts and hips with heavy freckles and auburn ponytail intact",
    },
    "bubbles": {
        "ethnicity": "fair-skinned Caucasian",
        "keep_always": "long wavy bubblegum-pink hair, dark eyes, and small gold princess crown with pink jewel resting on top of her head",
        "costume_kink": "her pink princess satin gown bodice pulled down below her bare natural breasts and full pink skirt hiked high around her waist with her gold pink-jeweled crown still on",
    },
    "camila": {
        "ethnicity": "East Asian",
        "keep_always": "long silver-white hair styled in a messy high bun with loose front strands, golden-amber eyes, and dark burgundy lipstick",
        "costume_kink": "her dark navy gold-trimmed leather bodysuit unzipped wide open from collarbone past her waist exposing her bare natural breasts and hips cleanly with her silver high bun intact",
    },
    "cantara": {
        "ethnicity": "pale European",
        "keep_always": "long wavy lavender hair, purple eyes, and ornate black lace choker with purple gem",
        "costume_kink": "her black-and-gold corset unlaced open over her bare natural breasts and sheer purple skirt hiked high around her waist with her black lace witch hat and purple-gem choker still on",
    },
    "coca": {
        "ethnicity": "fair-skinned brunette",
        "keep_always": "long wavy dark brown hair, black aviator sunglasses pushed up resting on top of her head (eyes uncovered for clear brown eye contact), and bold red lipstick",
        "costume_kink": "her brown fur-trimmed coat open with black turtleneck lifted above her bare natural breasts and brown pleated skirt hiked high around her waist, brown beret and pushed-up black aviator sunglasses intact",
    },
    "dell": {
        "ethnicity": "fair-skinned Caucasian",
        "keep_always": "short white bob hair with bangs, brown aviator goggles pushed up resting on top of her head (eyes uncovered for clear brown eye contact), and warm brown eyes",
        "costume_kink": "her brown shearling aviator jacket open and cream zip-up top unzipped wide exposing her bare natural breasts with cream frayed shorts unbuttoned and pulled down, pushed-up aviator goggles and red neckerchief still on",
    },
    "felicity": {
        "ethnicity": "fair-skinned Caucasian",
        "keep_always": "long wavy platinum blonde hair, sleek black domino mask around her bright blue eyes, and bold black eye makeup",
        "costume_kink": "her shiny black leather catsuit with white fur collar unzipped wide down past her waist exposing her bare natural breasts and glistening wet pussy while keeping her sleek black domino mask and white fur trim intact",
    },
    "fiona": {
        "ethnicity": "Caucasian",
        "keep_always": "blonde chin-length bob with side-swept bangs, bright blue eyes, and tall white bunny-ear hat resting cleanly on her head",
        "costume_kink": "her light blue bunny-logo tee and navy vest pulled up above her bare natural breasts and light blue pleated mini-skirt hiked high around her waist with her tall white bunny-ear hat still on",
    },
    "gwena": {
        "ethnicity": "fair-skinned Caucasian",
        "keep_always": "bright orange-red chin-length bob with side-swept bangs, blue hair clip, bright green eyes, and silver chain necklace with yellow hourglass pendant",
        "costume_kink": "her white-and-blue raglan baseball tee pulled up above her bare natural breasts and dark blue jeans unbuttoned and pushed down below her hips with her blue hair clip and hourglass necklace still on",
    },
    "gwennie": {
        "ethnicity": "Caucasian",
        "keep_always": "blonde wavy shoulder-length bob hair, bright blue eyes, dark eye makeup, and thin black neck choker",
        "costume_kink": "her white hooded Spider-Gwen suit with black spider emblem and pink-blue web sleeves unzipped and peeled down off her shoulders exposing her bare natural breasts with black fishnet tights pulled aside and black choker still on",
    },
    "harley": {
        "ethnicity": "Caucasian",
        "keep_always": "blonde pigtails with pink and blue dyed tips, bright blue eyes with smudged red and blue eye makeup, tiny black heart tattoo on her cheek, and red lipstick",
        "costume_kink": "her red-and-blue crop top pulled up above her bare natural breasts and pleated mini-skirt hiked high around her waist with black fishnet stockings, cheek heart tattoo, and pink-and-blue pigtails intact",
    },
    "huta": {
        "ethnicity": "Chinese East Asian",
        "keep_always": "long dark brown twin-tails with bangs, warm amber eyes with subtle red eye makeup, and red plum-blossom hair ornaments",
        "costume_kink": "her brown gold-trimmed patterned coat unbuttoned open over her bare natural breasts and black shorts unbuttoned and pushed down with black thigh-high stockings and brown red-flowered hat still on",
    },
    "kafra": {
        "ethnicity": "East Asian",
        "keep_always": "long wavy magenta-wine hair with bangs, purple eyes, and sleek black neck choker",
        "costume_kink": "her white black-trimmed long coat open and white shirt unbuttoned below her bare natural breasts with her red tie loosely draped, black shorts pushed down, and black magenta-trimmed thigh-high stockings still on",
    },
    "kaisa": {
        "ethnicity": "Mediterranean",
        "keep_always": "long dark midnight-blue hair with side-swept bangs and intense purple eyes",
        "costume_kink": "her dark purple-and-black glowing Void bodysuit unzipped wide down past her waist exposing her bare natural breasts and hips with magenta accents intact",
    },
    "kasene": {
        "ethnicity": "Japanese",
        "keep_always": "long black hair with bright pink highlights styled in curly high twin-drills, red-pink eyes, sleek black-and-red headset resting on her head, and silver cross pendant",
        "costume_kink": "her dark grey red-trimmed high-collar top pulled up above her bare natural breasts and red-and-black checkered pleated mini-skirt hiked high around her waist with black thigh-high stockings and headset still on",
    },
    "larissa": {
        "ethnicity": "British Caucasian",
        "keep_always": "long dark brown wavy ponytail with side-swept bangs, warm brown eyes, and delicate gold cross necklace",
        "costume_kink": "her navy sleeveless tank top pulled up above her bare natural breasts and olive short shorts unbuttoned and pulled down with her brown leather thigh holster and gold cross necklace still on",
    },
    "lucan": {
        "ethnicity": "pale European",
        "keep_always": "long straight jet-black hair with front white streak, dark eyes with heavy eyeliner, black cross mark tattoo on center of her forehead, and silver cross earring",
        "costume_kink": "her grey fur-trimmed black long coat open and white high-collar shirt unbuttoned wide over her bare natural breasts with black trousers unzipped low, forehead cross tattoo intact",
    },
    "lumi": {
        "ethnicity": "fair-skinned Caucasian",
        "keep_always": "shoulder-length wavy blonde hair with side braids, golden-amber eyes, and white flower hair accessory with blue ribbons tucked on the side of her head",
        "costume_kink": "her white-and-gold blue-accented corset dress unlaced open over her bare natural breasts and skirt hiked high around her waist with white gold-trimmed thigh-high boots and white hair flower still on",
    },
    "lupe": {
        "ethnicity": "Japanese",
        "keep_always": "long silver-white hair with crimson streaks, tall pointed wolf ears on top of her head, bright red eyes, and black neck choker",
        "costume_kink": "her red-and-black fur-collared jacket open and corset top unlaced over her bare natural breasts with black shorts pushed down, tall pointed wolf ears and black red-strapped thigh-high boots still on",
    },
    "makina": {
        "ethnicity": "Japanese",
        "keep_always": "long vibrant crimson-red braided cosplay hair, golden-amber eyes with subtle red eyeliner, and calm authentic Japanese facial features",
        "costume_kink": "her black leather trench coat and blazer open with her white button-up shirt unbuttoned wide over her bare natural breasts, loosened black necktie draped between her breasts, and black trousers unzipped low",
    },
    "marianne": {
        "ethnicity": "Caucasian",
        "keep_always": "long wavy vibrant red hair with bangs, bright green eyes, and black choker with blue gem pendant",
        "costume_kink": "her white ribbed tube top pulled down below her bare natural breasts and distressed denim shorts unbuttoned and pushed down below her hips with her blue-gem black choker still on",
    },
    "mavi": {
        "ethnicity": "sun-kissed golden-tan",
        "keep_always": "long wavy blazing orange-red flame hair, glowing amber eyes, and warm sun-kissed golden skin",
        "costume_kink": "her dark blue-and-red flame-patterned high-collar top unzipped wide open over her bare natural breasts with her gold sun-buckle belt loosened and dark blue flame thigh-high boots still on",
    },
    "mika": {
        "ethnicity": "Japanese",
        "keep_always": "blonde high ponytail with bangs, red star hair clip, bright blue eyes, and lively athletic Japanese facial features",
        "costume_kink": "her glossy blue metallic wrestler leotard straps pulled down off her shoulders below her bare natural breasts with crotch pulled aside and red star hair clip intact",
        "recast_ethnicity": "stunning 22-year-old Japanese woman with lively authentic Japanese facial features, bright expressive eyes, smooth natural warm ivory Asian skin",
    },
    "mirka": {
        "ethnicity": "dark-skinned Black athletic",
        "keep_always": "tall white rabbit ears on top of her head, long straight white hair, bright red eyes, and rich deep dark-brown athletic skin",
        "costume_kink": "her white-and-navy hero leotard straps pulled down off her shoulders below her bare natural breasts while her tall white rabbit ears, purple thigh-high boots, and rich dark-brown athletic skin stay intact",
    },
    "namiko": {
        "ethnicity": "fair-skinned Caucasian",
        "keep_always": "bright orange shoulder-length wavy hair, warm brown eyes, blue pinwheel tattoo on her left outer shoulder, and small gold hoop earrings",
        "costume_kink": "her blue-and-white striped crop top pulled up above her bare natural breasts and dark denim shorts unbuttoned and pushed down below her hips with her blue pinwheel shoulder tattoo clearly visible",
    },
    "natasha": {
        "ethnicity": "Russian Caucasian",
        "keep_always": "vibrant red tousled shoulder-length wavy hair and light green almond eyes",
        "costume_kink": "her black tactical catsuit with red-and-silver accents unzipped wide down past her waist exposing her bare natural breasts and hips cleanly",
    },
    "nicolette": {
        "ethnicity": "East Asian",
        "keep_always": "long wavy jet-black hair with subtle blue sheen and bangs, dark expressive eyes, and serene East Asian facial features",
        "costume_kink": "her purple gold-patterned crop top pulled up above her bare natural breasts and ruffled lavender skirt with orange sash hiked high around her waist",
    },
    "nox": {
        "ethnicity": "Japanese",
        "keep_always": "long dark purple hair with bangs, red-rimmed glasses resting cleanly on her face, bright blue eyes, and authentic Japanese facial features",
        "costume_kink": "her white hero leotard straps pulled down below her bare natural breasts with her black red-gem high collar, dark blue thigh-high boots, and red-rimmed glasses still on",
    },
    "oleane": {
        "ethnicity": "East Asian",
        "keep_always": "long wavy ash-blonde hair with bangs, light blue eyes, sleek black neck choker, and bold red lipstick",
        "costume_kink": "her white long coat open and red leather bustier unlaced down below her bare natural breasts with black trousers unzipped low and black choker still on",
    },
    "ori": {
        "ethnicity": "Japanese",
        "keep_always": "long bright orange wavy hair, blue six-petal flower hairpin on her right temple, orange-tinted sunglasses pushed up resting on top of her head (eyes uncovered for clear eye contact), and delicate Japanese facial features",
        "costume_kink": "her cream laced crop top pulled open over her bare natural breasts and white draped skirt pushed down around her hips with her blue flower hairpin and pushed-up orange sunglasses intact",
        "recast_ethnicity": "stunning 24-year-old Japanese woman with warm delicate authentic Japanese facial features, expressive warm brown eyes uncovered with orange sunglasses pushed up resting on top of her head, smooth natural warm Asian skin",
    },
    "pau": {
        "ethnicity": "Japanese",
        "keep_always": "long pale blonde hair with bangs, curved bright red devil horns on top of her head, and sharp red eyes",
        "costume_kink": "her navy star-patch jacket open and white collared shirt unbuttoned wide over her bare natural breasts with loosened black tie, black pleated skirt hiked high, black tights pulled aside, and red devil horns intact",
    },
    "peachie": {
        "ethnicity": "Caucasian",
        "keep_always": "long wavy golden blonde hair with bangs, bright blue eyes, gold princess crown with red and blue jewels resting on top of her head, and blue spherical earrings",
        "costume_kink": "her pink satin princess gown bodice pulled down below her bare natural breasts and full satin skirt hiked high around her waist with her jeweled gold crown and blue earrings still on",
    },
    "pola": {
        "ethnicity": "fair-skinned Caucasian",
        "keep_always": "long wavy emerald-green hair with purple streaks and bright emerald-green eyes",
        "costume_kink": "her green-and-purple textured bodysuit with gold shoulder armor unzipped wide down past her waist exposing her bare natural breasts and hips with her gold cape draped back",
    },
    "pura": {
        "ethnicity": "Japanese",
        "keep_always": "short flipped white bob hair, bold red-rimmed glasses, bright red eyes, green-and-gold Sheikah hair ornament on top of her head, and green drop earrings",
        "costume_kink": "her white halter top pulled up above her bare natural breasts and black red-and-gold skirt with corset belt hiked high around her waist with red glasses and green-and-gold headpiece still on",
    },
    "rangi": {
        "ethnicity": "Japanese",
        "keep_always": "long wavy golden blonde hair, bright blue eyes, tiny signature beauty mark under her right eye, and curvy authentic Japanese facial features",
        "costume_kink": "her black-and-white Shinigami kimono and cream obi sash parted wide open off her shoulders exposing her bare natural breasts and hips with her signature beauty mark intact",
        "recast_ethnicity": "stunning 23-year-old Japanese woman with curvy alluring authentic Japanese facial features, expressive almond blue eyes, tiny beauty mark under her right eye, smooth warm ivory Asian skin",
    },
    "robyn": {
        "ethnicity": "East Asian",
        "keep_always": "shoulder-length layered silver-white hair with side bangs, large warm brown eyes, and delicate East Asian facial features",
        "costume_kink": "her dark purple gold-trimmed tactician coat open and white geometric high-collar shirt unbuttoned wide over her bare natural breasts with dark stockings still on",
    },
    "rova": {
        "ethnicity": "Chinese East Asian",
        "keep_always": "shoulder-length layered jet-black hair with white streaks, golden-amber eyes, and authentic Chinese East Asian facial features",
        "costume_kink": "her white-and-black gold-trimmed jacket unzipped open over her bare natural breasts and black shorts unbuttoned and pushed down with black thigh-high boots still on",
    },
    "ruki": {
        "ethnicity": "Japanese",
        "keep_always": "chin-length layered jet-black bob hair, dark purple eyes, and delicate pale Japanese facial features",
        "costume_kink": "her black Shinigami kimono and white obi sash untied and parted wide open off her shoulders exposing her bare natural breasts and thighs cleanly",
    },
    "sabra": {
        "ethnicity": "British Caucasian",
        "keep_always": "golden blonde braided royal updo hair with loose front strands and emerald-green eyes",
        "costume_kink": "her silver chestplate unbuckled and blue gold-trimmed royal dress unlaced open over her bare natural breasts with skirt hiked high around her waist",
    },
    "somra": {
        "ethnicity": "Mexican Latina",
        "keep_always": "long black-and-purple side-shaved undercut hair, purple eyes with purple eyeshadow, black skull choker, and warm sun-kissed olive-tan Mexican Latina complexion",
        "costume_kink": "her purple-and-black leather jacket open and black skull-emblem bodysuit unzipped wide down past her waist exposing her bare natural breasts and hips with her black purple-soled thigh-high boots and skull choker still on",
        "recast_ethnicity": "stunning 28-year-old Mexican Latina woman with sharp sultry Latina facial features, warm sun-kissed olive-tan Latina skin, expressive purple-lined dark eyes, keeping her black-and-purple side-shaved undercut hair and skull choker intact",
    },
    "sylke": {
        "ethnicity": "Japanese",
        "keep_always": "long dark purple hair with bangs, purple eyes, and sharp authentic Japanese facial features",
        "costume_kink": "her glossy dark blue ninja bodysuit straps pulled down below her bare natural breasts and high-cut hips pulled aside with her magenta waist sash and black thigh-high boots still on",
    },
    "tiva": {
        "ethnicity": "Japanese",
        "keep_always": "long layered dark brown hair with bangs, delicate Japanese facial features, thin black choker with silver whale-tail pendant, and reddish-brown eyes",
        "costume_kink": "her white cropped tank pulled up above her bare natural breasts and black shorts unbuttoned with her brown leather harness straps, red arm guards, black thigh-high stockings, and silver whale-tail choker still on",
        "recast_ethnicity": "stunning 23-year-old Japanese woman with delicate authentic Japanese facial features, expressive dark reddish-brown almond eyes, smooth natural warm Asian skin",
    },
    "tohsake": {
        "ethnicity": "Japanese",
        "keep_always": "long straight dark brown hair with bangs tied with twin black hair ribbons, purple eyes, and authentic Japanese facial features",
        "costume_kink": "her red high-collar cross jacket unbuttoned open over her bare natural breasts and white pleated skirt hiked high around her waist with black thigh-high stockings and twin black hair ribbons still on",
    },
    "tsuna": {
        "ethnicity": "Japanese",
        "keep_always": "long golden blonde hair in twin low ponytails, warm brown eyes, signature blue diamond mark on center of her forehead, and purple diamond pendant necklace",
        "costume_kink": "her green kimono jacket open and white low-cut wrap top untied wide open over her full bare natural breasts with her navy sash loosened, forehead blue diamond mark and purple pendant intact",
        "recast_ethnicity": "stunning 30-year-old voluptuous Japanese woman with mature alluring authentic Japanese facial features, expressive warm brown eyes, signature blue diamond mark on center of her forehead, smooth warm Asian skin",
    },
    "vera": {
        "ethnicity": "pale Eurasian",
        "keep_always": "chin-length dark purple-black bob hair with side-swept bangs, bright green eyes, and sleek black neck choker",
        "costume_kink": "her white collared button-up shirt unbuttoned wide over her bare natural breasts with her black ribbon tie loosened, black skirt hiked high around her waist, and black choker still on",
    },
    # Non-live Studio benchmark / draft entries preserved for backwards compatibility
    "albado": {
        "ethnicity": "",
        "keep_always": "curved white-and-black succubus horns on her head, both black feathered waist wings spread slightly outward past her hips, golden yellow eyes, and thin black-gold neck choker",
        "costume_kink": "her white-and-gold armored gown unzipped and pulled open at the chest and hiked high around her waist with both black feathered waist wings spread outward and curved horns intact",
    },
    "janey": {
        "ethnicity": "",
        "keep_always": "short black bob with pink and blue streaks, round blue sunglasses pushed up resting on top of her head (eyes uncovered for clear eye contact), and dark neck choker",
        "costume_kink": "her cropped jacket unzipped open over her bare breasts with shorts unbuttoned and pushed down, round blue sunglasses pushed up on her head",
    },
    "eve": {
        "ethnicity": "",
        "keep_always": "long magenta hair with bangs, yellow eyes, black curved horns, pointed ears, and black neck choker",
        "costume_kink": "her black-and-purple spiked bodysuit unzipped wide open from collarbone past her waist exposing both bare natural breasts cleanly, black curved horns, pointed ears, and choker still on",
    },
    "alcine": {
        "ethnicity": "",
        "keep_always": "black wavy bob, golden eyes, black lace choker, and classic white pearl necklace",
        "costume_kink": "her cream satin gown hiked high around her hips and neckline pulled down below her bare breasts, pearl necklace and black lace choker still on",
    },
    "wren": {
        "ethnicity": "",
        "keep_always": "short wavy crimson-red bob, green eyes, prominent sleek pointed black bat-ear headband standing cleanly up on top of her red hair, and thin black bat choker",
        "costume_kink": "her black-and-red armored batsuit unzipped down past her waist with her red-lined cape draped back over her bare shoulders",
    },
    "ade": {
        "ethnicity": "Chinese-American East Asian",
        "keep_always": "sharp short black bob with bangs, sleek black neck choker, and delicate East Asian facial features",
        "costume_kink": "her red ribbed knit turtleneck dress hiked high around her waist with her black leather shoulder harness straps, black choker, and thigh-high stockings still on",
        "recast_ethnicity": "stunning 23-year-old Chinese-American East Asian woman with refined East Asian facial bone structure, soft almond dark brown eyes, smooth warm ivory Asian skin",
    },
    "frier": {
        "ethnicity": "",
        "keep_always": "long silver twin-tails tied with white ribbons, pointed elf ears, green eyes, and red drop earrings",
        "costume_kink": "her white gold-trimmed mage cape and striped top pulled up above her bare chest with white thigh-high stockings and pointed elf ears intact",
    },
    "saoirse": {
        "ethnicity": "",
        "keep_always": "long straight platinum blonde hair, light blue eyes, and subtle emerald-silver neck ribbon",
        "costume_kink": "her white collared shirt unbuttoned and pleated skirt hiked up around her waist with her green-and-silver house tie still loosely knotted around her bare neck",
    },
    "claire": {
        "ethnicity": "",
        "keep_always": "long straight black hair with bangs, black choker with silver cross necklace, nose ring, and dark lipstick",
        "costume_kink": "her black lace corset top pulled down below her bare breasts with her silver cross choker and dark thigh-high fishnets still on",
    },
}


def _wave_extract_motifs(c: dict, nm: str) -> dict[str, str]:
    """Resolve 3-layer leitmotif + ethnicity DNA from explicit character overrides, curated registry, or core_look."""
    s = c.get("site") or {}
    reg = _WAVE_COSPLAY_MOTIFS.get(nm, {})
    custom = c.get("motifs") if isinstance(c.get("motifs"), dict) else {}
    raw_eth = str(c.get("ethnicity") or s.get("ethnicity") or "").strip()
    non_generic_eth = "" if raw_eth.lower() in _GENERIC_SKIN_FILLERS else raw_eth
    # Priority: per-char motifs.ethnicity > curated _WAVE_COSPLAY_MOTIFS ethnicity > non-generic state ethnicity
    ethnicity = (
        str(custom.get("ethnicity") or "").strip()
        or str(reg.get("ethnicity") or "").strip()
        or non_generic_eth
    )
    keep = str(custom.get("keep_always") or reg.get("keep_always") or "").strip()
    costume_kink = str(custom.get("costume_kink") or reg.get("costume_kink") or "").strip()
    recast_eth = str(custom.get("recast_ethnicity") or reg.get("recast_ethnicity") or "").strip()

    if not keep:
        look = " ".join(str(x or "") for x in (
            c.get("hair"), c.get("eyes"), c.get("details"), c.get("wears"),
            (s.get("sheet") or {}).get("appearance") if isinstance(s.get("sheet"), dict) else "",
        )).lower()
        found: list[str] = []
        for pat, desc in (
            (r"\bhorns?\b", "her signature horns on her head"),
            (r"\b(?:black|white|feathered|demon|angel)\s+wings?\b|\bwings\b", "her signature feathered wings"),
            (r"\b(?:rabbit|bunny)\s+ears?\b", "her tall rabbit ears"),
            (r"\bfox\s+ears?\b", "her pointed fox ears"),
            (r"\bwolf\s+ears?\b", "her tall pointed wolf ears"),
            (r"\belf\s+ears?\b|\bpointed\s+ears?\b", "her pointed elf ears"),
            (r"\bcat\s+ears?\b", "her cat ears"),
            (r"\b(?:flower\s+)?hair\s*(?:pin|clip)\b", "her signature hairpin"),
            (r"\b(?:white|black|red|pink)\s+(?:ribbons?|bows?)\b", "her signature hair ribbons"),
            (r"\bchoker\b", "her signature neck choker"),
            (r"\bforehead\s+gem\b", "her forehead gem"),
            (r"\bsunglasses\b", "her sunglasses pushed up resting on top of her hair (eyes uncovered)"),
        ):
            if re.search(pat, look):
                found.append(desc)
        keep = ", ".join(found[:4])
    if not costume_kink:
        costume_kink = "her iconic outfit from the reference picture unzipped and pulled aside exposing her bare breasts and wet pussy while keeping her signature accessories and stockings on"
    return {
        "ethnicity": ethnicity,
        "keep_always": keep,
        "costume_kink": costume_kink,
        "recast_ethnicity": recast_eth,
    }


_WAVE_ANIME_MOTIFS: dict[str, dict[str, str]] = {
    # 12 Pure-Anime OCs + anime-styled roster characters (Danbooru Layer 1/2/3 DNA)
    "bellatrix": {
        "anime_dna": "rainbow hair, multicolored hair, twintails, pigtails, blunt bangs, bright blue eyes, slim, fair skin, medium breasts",
        "keep_always": "red clown nose, black choker",
        "outfit_full": "rainbow chevron swimsuit, black fishnet halter top, black choker",
        "costume_kink": "rainbow swimsuit, leotard aside, black fishnet halter top, breasts out, open clothes",
        "lingerie_tags": "black fishnet lingerie, rainbow trim lace bra, black panties, thighhighs, garter straps",
        "room_tags": "colorful cluttered bedroom, string lights, messy bed, warm indoor lighting",
    },
    "mei": {
        "anime_dna": "bright red hair, shoulder-length hair, twin hair buns, side bangs, warm brown eyes, thick eyelashes, voluptuous, curvy, large breasts, fair skin",
        "keep_always": "round wire-rimmed glasses, red tassel hair ornaments",
        "outfit_full": "black qipao bodysuit, gold trim, floral print, sleeveless",
        "costume_kink": "black qipao bodysuit, gold trim, open clothes, clothes pull, breasts out, leotard aside",
        "lingerie_tags": "black and gold silk lace bra, matching panties, black thighhighs, garter belt",
        "room_tags": "warm sunlit apartment bedroom, red lanterns, dark wood furniture, messy bedsheets",
    },
    "jodie": {
        "anime_dna": "long light brown hair, bangs, orange eyes, curvy, hourglass figure, large breasts, wide hips, fair skin",
        "keep_always": "rabbit ears, rabbit tail, glasses",
        "outfit_full": "white collared button-up shirt, black suspender skirt, thighhighs",
        "costume_kink": "white collared shirt, open shirt, breasts out, black suspender skirt, skirt lift, thighhighs",
        "lingerie_tags": "white lace bra, black lace panties, black thighhighs, garter straps",
        "room_tags": "cozy lived-in bedroom, messy bedsheets, warm afternoon window light",
    },
    "ravenna": {
        "anime_dna": "dark-skinned female, very long black hair, flowing hair, hair over one eye, amber eyes, curvy, large breasts, toned waist",
        "keep_always": "pointy ears, gold earrings, silver crown, pubic tattoo, belly tattoo",
        "outfit_full": "purple ribbed corset bustier, bare shoulders, purple detached sleeves, purple thighhigh boots, black thong",
        "costume_kink": "purple corset bustier, open clothes, breasts out, purple thighhigh boots, panties aside",
        "lingerie_tags": "deep purple lace bra, black highleg thong, purple thighhighs, garter straps",
        "room_tags": "gothic stone bedroom chamber, velvet curtains, candlelight, dark sheets, moody lighting",
    },
    "lilith": {
        "anime_dna": "red skin, colored skin, demon girl, black shoulder-length hair, bangs, tied back, glowing orange-red eyes, slim, athletic, toned abs, medium breasts",
        "keep_always": "large red horns, pointy ears, wire-rimmed glasses, red skin",
        "outfit_full": "black latex crop top, black latex miniskirt, black thighhighs",
        "costume_kink": "black latex crop top, shirt lift, breasts out, black latex miniskirt, skirt lift, black thighhighs",
        "lingerie_tags": "black strappy latex lingerie, lace bralette, black thong, black thighhighs",
        "room_tags": "moody modern loft bedroom, dark rumpled sheets, warm bedside lamp glow",
    },
    "vespera": {
        "anime_dna": "long dark purple hair, white hair tips, multicolored hair, bangs, purple eyes, slim, large breasts, fair skin",
        "keep_always": "pointy elf ears, gold necklace, white hair ribbon",
        "outfit_full": "white strapless top, black latex corset, high-slit skirt, lace garter belt, black thighhighs",
        "costume_kink": "black latex corset, strapless top pulled down, breasts out, high-slit skirt, skirt lift, garter belt, thighhighs",
        "lingerie_tags": "black and plum gothic lace corset lingerie, garter belt, sheer black thighhighs",
        "room_tags": "gothic antique manor bedroom, heavy velvet drapes, warm lamp light, rumpled dark sheets",
    },
    "katya": {
        "anime_dna": "long wavy dark brown hair, bangs, purple eyes, curvy, large breasts, soft skin",
        "keep_always": "cat ears headband, black lace choker",
        "outfit_full": "black and white maid outfit, maid apron, frills, black thighhighs",
        "costume_kink": "maid outfit, maid apron, open clothes, breasts out, skirt lift, panties aside, black thighhighs",
        "lingerie_tags": "black and white frilly lace bra, matching panties, white thighhighs, garter straps",
        "room_tags": "cozy warm bedroom, soft sunlit window, pastel pillows, messy bedsheets",
    },
    "lena": {
        "anime_dna": "short brown hair, bob cut, bangs, brown eyes, curvy, hourglass figure, toned abs",
        "keep_always": "wire-rimmed glasses, arm wing tattoos, hip tattoo",
        "outfit_full": "tight grey t-shirt, casual shorts",
        "costume_kink": "tight grey t-shirt, shirt lift, breasts out, black thong, panties aside",
        "lingerie_tags": "charcoal grey cotton bralette, black thong, thighhighs",
        "room_tags": "sunlit apartment bedroom, sketchbook desk, warm afternoon window light, messy bed",
    },
    "sakura": {
        "anime_dna": "short brown hair, bob cut, large blue eyes, curvy, large breasts, wide hips, fair skin",
        "keep_always": "pink hairclips",
        "outfit_full": "white nurse uniform, red trim, white thighhighs, garter straps",
        "costume_kink": "white nurse uniform, red trim, open clothes, bra lift, breasts out, skirt lift, white thighhighs, garter straps",
        "lingerie_tags": "white lace bra, white lace panties, white thighhighs, garter belt",
        "room_tags": "clean bright bedroom, soft warm window light, rumpled white sheets",
    },
    "charlotte": {
        "anime_dna": "shoulder-length wavy light brown hair, bangs, low ponytail, large brown eyes, long eyelashes, slender, glossy skin",
        "keep_always": "soft blush",
        "outfit_full": "white lace-trimmed camisole, beige off-shoulder cardigan, pink shorts",
        "costume_kink": "white lace camisole, shirt lift, breasts out, beige cardigan off-shoulder, pink shorts unbuttoned",
        "lingerie_tags": "delicate ivory white lace bralette, pale pink panties, sheer white thighhighs",
        "room_tags": "cozy sunlit apartment bedroom, bookshelves, warm morning daylight, rumpled sheets",
    },
    "makia": {
        "anime_dna": "reddish-brown hair, shoulder-length hair, bangs, side braid, yellow ringed eyes, curvy, hourglass figure, large breasts",
        "keep_always": "yellow ringed eyes, black necktie",
        "outfit_full": "white collared button-up shirt, black necktie, high-waisted black leather pants",
        "costume_kink": "white collared shirt unbuttoned, loose black necktie, breasts out, high-waisted black pants unbuttoned",
        "lingerie_tags": "wine-red satin and black lace lingerie, black garter belt, sheer black thighhighs",
        "room_tags": "sleek high-rise penthouse bedroom, city night lights through window, dark rumpled sheets",
    },
    "faery": {
        "anime_dna": "stylish alternative adult woman, expressive eyes, slim curvy figure, tattoos, body piercings",
        "keep_always": "subtle facial piercings, delicate jewelry",
        "outfit_full": "casual cropped top, relaxed bottoms, layered jewelry",
        "costume_kink": "cropped top pulled up, breasts out, bottoms pushed down, unbuttoned clothes",
        "lingerie_tags": "black strappy lace lingerie, sheer black thighhighs, garter straps",
        "room_tags": "cozy bohemian apartment bedroom, warm fairy string lights, messy bedsheets, evening glow",
    },
    "kafra": {
        "anime_dna": "long wavy magenta hair, bangs, purple eyes, slender, curvy, fair skin",
        "keep_always": "black choker, sunglasses on head",
        "outfit_full": "white coat with black trim, white shirt, black shorts, black thighhighs",
        "costume_kink": "white coat open, unbuttoned shirt, breasts out, black shorts undone, black thighhighs",
        "lingerie_tags": "deep plum-violet and black lace lingerie, garter belt, sheer black thighhighs",
        "room_tags": "luxury candlelit hotel suite bedroom, dark drapes, city rain window, moody warm light",
    },
    "ahry": {
        "anime_dna": "long flowing black hair, golden yellow eyes, curvy, slender, pale skin",
        "keep_always": "black fox ears, multiple white fox tails, gold choker",
        "outfit_full": "red and white kimono dress, gold trim, dark blue obi, white thighhighs",
        "costume_kink": "red and white kimono dress parted open, off shoulder, breasts out, white thighhighs, gold garters",
        "lingerie_tags": "crimson and gold silk lace lingerie, white thighhighs, garter straps",
        "room_tags": "warm apartment bedroom, silk fabrics, golden hour window light, rumpled sheets",
    },
    "elsie": {
        "anime_dna": "long wavy blonde hair, blue eyes, curvy, fit, large breasts, wide hips",
        "keep_always": "soft blush, purple necktie",
        "outfit_full": "white halter top, purple necktie, purple shorts, white thighhighs",
        "costume_kink": "white halter top pulled down, loose purple necktie, breasts out, purple shorts undone, white thighhighs",
        "lingerie_tags": "ivory and lavender lace lingerie, white thighhighs, garter straps",
        "room_tags": "high stone tower bedroom, pale marble arches, warm torchlight, rumpled sheets",
    },
    "bonnie": {
        "anime_dna": "silver-white short hair, bob cut, bangs, blue eyes, cow girl, curvy, large breasts, cleavage, fair skin",
        "keep_always": "cow ears, small cow horns, pink choker, heart buckle, gold cowbell",
        "outfit_full": "cow print bikini, black and white cow print bikini top, cow print bikini bottom, pink choker, gold cowbell",
        "costume_kink": "cow print bikini, bikini top pulled aside, breasts out, bikini bottom aside, pink choker, gold cowbell",
        "lingerie_tags": "cow print lace bralette, black and white cow print panties, sheer thighhighs, pink choker, gold cowbell",
        "room_tags": "neon pink and blue retro diner booth, warm glow, glossy counter, cozy night lighting",
    },
    "soraya": {
        "anime_dna": "long wavy brown hair, pink hair highlights, multicolored hair, bangs, red eyes, slender, curvy, large breasts, fair skin",
        "keep_always": "pointy elf ears, pink flower hair ornament, gold armlets, gold jewelry",
        "outfit_full": "white dancer bikini, gold waist chain, pink gem jewelry, sheer white waist sash, gold bracelets",
        "costume_kink": "white dancer bikini pulled aside, breasts out, gold waist chain, sheer sash, panties aside",
        "lingerie_tags": "white and gold sheer dancer lace lingerie, gold body chain, sheer white thighhighs",
        "room_tags": "velvet private lounge bedroom, purple ambient spotlight, sheer silk curtains, plush sheets",
    },
    "ellie": {
        "anime_dna": "long wavy blonde hair, blue eyes, curvy, fit, large breasts, wide hips",
        "keep_always": "soft blush, purple necktie",
        "outfit_full": "white halter top, purple necktie, purple shorts, white thighhighs",
        "costume_kink": "white halter top pulled down, loose purple necktie, breasts out, purple shorts undone, white thighhighs",
        "lingerie_tags": "ivory and lavender lace lingerie, white thighhighs, garter straps",
        "room_tags": "high stone tower bedroom, pale marble arches, warm torchlight, rumpled sheets",
    },
    "amelie": {
        "anime_dna": "long straight blonde hair, bangs, bright blue eyes, petite, slender, fair skin",
        "keep_always": "black hairclips, red necktie",
        "outfit_full": "tan trench coat, white collared shirt, red necktie, brown plaid skirt, brown knee-high socks",
        "costume_kink": "tan trench coat open, white shirt unbuttoned, loose red necktie, breasts out, plaid skirt lift, thighhighs",
        "lingerie_tags": "ivory white floral lace bralette, matching panties, sheer thighhighs",
        "room_tags": "cozy wood-paneled bedroom, warm desk lamp glow, rain on window, messy sheets",
    },
}


_WAVE_ANIME_MOTIFS["brigitta"] = _WAVE_ANIME_MOTIFS["bonnie"]
_WAVE_ANIME_MOTIFS["sabina"] = _WAVE_ANIME_MOTIFS["soraya"]


def _wave_extract_anime_dna(c: dict, nm: str, room_prose: str, is_dom: bool) -> dict[str, str]:
    """Build clean Danbooru Layer 1/2/3 tag blocks for Anima / NoobAI waves (curated 12+ OC map + auto-fallback)."""
    reg = _WAVE_ANIME_MOTIFS.get(nm, {})
    custom = c.get("motifs") if isinstance(c.get("motifs"), dict) else {}

    def _clean_tags(*parts: str) -> str:
        raw = ", ".join(str(p or "").strip() for p in parts if str(p or "").strip())
        seen: set[str] = set()
        out: list[str] = []
        for tok in re.split(r"[,;\n]+", raw):
            t = re.sub(r"\s+", " ", tok).strip(" .")
            if not t or _WAVE_MINOR_RE.search(t):
                continue
            k = t.lower()
            if k not in seen:
                seen.add(k)
                out.append(t)
        return ", ".join(out)

    anime_dna = str(custom.get("anime_dna") or reg.get("anime_dna") or "").strip()
    if not anime_dna:
        anime_dna = _clean_tags(str(c.get("hair") or ""), str(c.get("eyes") or ""), str(c.get("body") or "")) or "detailed anime woman, expressive eyes, natural adult proportions"

    anime_keep = str(custom.get("anime_keep") or reg.get("keep_always") or "").strip()
    if not anime_keep:
        det = str(c.get("details") or "").strip()
        anime_keep = _clean_tags(det) if det and len(det) <= 120 else ""

    outfit_full = str(custom.get("outfit_full") or reg.get("outfit_full") or "").strip()
    if not outfit_full:
        outfit_full = _clean_tags(str(c.get("outfit") or c.get("wears") or "")) or "casual fitted top, stylish skirt"

    anime_costume_kink = str(custom.get("anime_costume_kink") or reg.get("costume_kink") or "").strip()
    if not anime_costume_kink:
        anime_costume_kink = f"{outfit_full}, open clothes, shirt lift, breasts out, panties aside"

    lingerie_tags = str(custom.get("lingerie_tags") or reg.get("lingerie_tags") or "").strip()
    if not lingerie_tags:
        lingerie_tags = "black lace bra, black lace panties, sheer thighhighs, garter straps, skindentation"

    room_tags = str(custom.get("room_tags") or reg.get("room_tags") or "").strip()
    if not room_tags:
        rl = (room_prose or "").lower()
        if any(w in rl for w in ("stone", "velvet", "castle", "manor", "goth")):
            room_tags = "gothic bedroom, velvet curtains, dark rumpled bedsheets, warm bedside lamp glow"
        elif any(w in rl for w in ("shoji", "tatami", "cedar", "dojo")):
            room_tags = "japanese bedroom, dark wood, warm paper lantern light, messy futon"
        elif any(w in rl for w in ("loft", "penthouse", "concrete", "city")):
            room_tags = "modern loft bedroom, night city window, dark bedsheets, warm ambient lighting"
        else:
            room_tags = "cozy lived-in bedroom, messy bedsheets, warm natural window light, soft shadows"

    bath_tags = "modern bathroom, tiled wall, warm vanity mirror lighting, steam"
    anime_attitude = (
        "smug, dominant, half-closed eyes, looking down at viewer, teasing smirk"
        if is_dom else "seductive smile, looking at viewer, bedroom eyes, slight blush"
    )
    return {
        "anime_dna": anime_dna,
        "anime_keep": anime_keep,
        "outfit_full": outfit_full,
        "anime_costume_kink": anime_costume_kink,
        "lingerie_tags": lingerie_tags,
        "room_tags": room_tags,
        "bath_tags": bath_tags,
        "anime_attitude": anime_attitude,
    }


def _wave_classify_dna(c: dict, use_body_dna: bool = True, tier_override: str = "") -> dict:
    s = c.get("site") or {}
    nm = str(s.get("name") or c.get("name") or "").strip().lower()
    body_raw = str(c.get("body") or "").lower()
    src = str(c.get("source") or "").lower()
    tags_s = " ".join(str(t) for t in (s.get("tags") or []) if t).lower()
    pers = str(s.get("personality") or c.get("personality") or "").lower()
    vibe_raw = _wave_sanitize_lore(str(c.get("_vibe") or "").strip())
    if "_is_dom" in c and c["_is_dom"] is not None:
        is_dom = bool(c["_is_dom"])
    else:
        is_dom = nm in _WAVE_DOM_ATTITUDE or bool(re.search(r"\bdom|mommy|dominant|queen|mistress|aristocrat|sadist|vampire", f"{tags_s} {pers} {src} {vibe_raw.lower()}"))

    ov = str(tier_override or "").strip().lower()
    if ov == "image_faithful" or (not ov and not use_body_dna):
        tier = "image_faithful"
        pawg_w = 0.0
        body_desc = "her exact natural adult body proportions directly from the reference picture"
        body_desc_front = body_desc
    elif ov == "dommy_voluptuous_hourglass" or (not ov and (nm in _WAVE_DOMMY_HOURGLASS or "large bust" in body_raw or "large chest" in body_raw)):
        tier = "dommy_voluptuous_hourglass"
        pawg_w = 0.45
        body_desc = (
            "tall statuesque voluptuous hourglass adult woman with large full heavy natural breasts, "
            "flat tight cinched waist, shapely feminine hips, fit curvy thighs, and a full lifted round ass with pronounced lower curve"
        )
        body_desc_front = (
            "tall statuesque voluptuous hourglass adult woman with large full heavy natural breasts, "
            "flat tight cinched waist, and shapely feminine hips and toned thighs"
        )
    elif ov == "slim_thick_curvy" or (not ov and (nm in _WAVE_SLIM_THICK or "hourglass" in body_raw)):
        tier = "slim_thick_curvy"
        pawg_w = 0.48
        body_desc = (
            "fit slim-thick hourglass adult woman with a flat toned stomach, tight narrow pinched waist, "
            "shapely hips, sculpted athletic thighs, and a full firm lifted round bubble ass with pronounced lower glute curve"
        )
        body_desc_front = (
            "fit slim-thick hourglass adult woman with natural perky breasts, a flat toned stomach, "
            "tight narrow pinched waist, shapely feminine hips, and sculpted athletic thighs"
        )
    elif ov == "athletic_toned" or (not ov and (nm in _WAVE_ATHLETIC_TONED or "athletic" in body_raw or "muscular" in body_raw)):
        tier = "athletic_toned"
        pawg_w = 0.25
        body_desc = (
            "lean athletic toned adult woman with sculpted shoulders, flat defined toned stomach and subtle abs, "
            "firm natural athletic breasts, narrow waist, and strong sculpted athletic thighs and lifted glutes"
        )
        body_desc_front = (
            "lean athletic toned adult woman with sculpted shoulders, firm natural athletic breasts, "
            "flat defined toned stomach and subtle abs, narrow waist, and strong sculpted thighs"
        )
    elif ov == "petite_slender" or (not ov and (nm in _WAVE_PETITE_SLENDER or "petite" in body_raw)):
        tier = "petite_slender"
        pawg_w = 0.0
        body_desc = (
            "compact petite slender adult woman with a delicate narrow frame, small perky natural breasts, "
            "flat slim waist, delicate narrow hips, and slender legs"
        )
        body_desc_front = body_desc
    else:
        tier = "soft_classic_curvy"
        pawg_w = 0.32
        body_desc = (
            "sleek classic curvy feminine adult woman with balanced full natural breasts, flat graceful waist, "
            "shapely feminine hips, and smooth toned legs with natural rounded glutes"
        )
        body_desc_front = (
            "sleek classic curvy feminine adult woman with balanced full natural breasts, flat graceful waist, "
            "shapely feminine hips, and smooth toned thighs"
        )

    if nm in ("alcine", "ade", "arle", "makime", "makia", "makina", "mavi", "wren", "harleen"):
        lingerie = "deep wine-red velvet and black-gold opaque lace lingerie with sheer black thigh-high stockings"
    elif nm in ("cantara", "eve", "kafra", "somra", "sylke", "nox", "shizu"):
        lingerie = "deep plum-violet and charcoal sheer-trimmed opaque lace lingerie with thigh-high stockings"
    elif nm in ("frier", "sabina", "sabra", "albado", "emiliana", "peachie", "asune", "flory", "lumi"):
        lingerie = "delicate ivory-white and pale-gold floral opaque lace lingerie with sheer white thigh-high stockings"
    elif nm in ("mirka", "brigid", "natasha", "kaisa", "shea", "gwennie", "marla"):
        lingerie = "crisp white-and-gold or charcoal strappy athletic mesh lingerie directly on bare skin"
    elif nm in ("janey", "tiva", "bernie", "elektre", "larissa", "jillian", "satsu"):
        lingerie = "charcoal-black and deep crimson strappy opaque lace lingerie with sheer thigh-high stockings"
    else:
        lingerie = "delicate burgundy-and-black lined opaque lace lingerie with sheer thigh-high stockings"

    fx = s.get("facts") or {}
    home = _wave_sanitize_lore(str(fx.get("home") or s.get("setting") or "").strip())
    blob = f"{home} {tags_s} {src} {vibe_raw}".lower()
    if vibe_raw and not re.search(r"palazzo|castle|manor|estate|crypt|cathedral|dojo|shrine|temple|penthouse|lab|ship|station", blob):
        room = f"{vibe_raw}, calm uncluttered background and warm natural ambient room light"
        bath = "her lived-in personal bathroom with warm mirror vanity light and neutral tile"
    elif re.search(r"palazzo|castle|manor|estate|goth|vampire|crypt|cathedral|belfry|clocktower|medieval|fortress|citadel", blob):
        room = "her quiet moody stone-and-dark-wood bedroom chamber with heavy velvet drapery, dark rumpled sheets, and soft warm bedside lamp glow"
        bath = "her dim vintage marble-and-dark-tile bathroom with warm brass vanity sconce lighting"
    elif re.search(r"dojo|shrine|temple|kyoto|tatami|teahouse|bamboo|sakura|inazuma|liyue", blob):
        room = "her calm minimalist dark-wood bedroom with soft woven bedding, warm shoji lantern light, and quiet uncluttered walls"
        bath = "her serene warm cedar-and-stone soaking bathroom with soft natural vanity light"
    elif re.search(r"penthouse|lab|ship|station|cyber|sci-?fi|high-?rise|tower|suite|container|garage|loft|mech", blob):
        room = "her sleek quiet high-floor loft bedroom with rumpled charcoal cotton sheets, concrete-and-wood accents, and soft warm ambient window light"
        bath = "her clean modern apartment bathroom with warm vanity mirror light and neutral stone tile"
    else:
        room = "her lived-in personal bedroom with messy rumpled sheets, calm uncluttered walls, and warm natural ambient room light"
        bath = "her lived-in personal bathroom with warm mirror vanity light and neutral tile"

    hair = re.sub(r"\bwet\b", "natural", str(c.get("hair") or "").strip(), flags=re.I) or "her exact hair color, hairstyle, and accessories from the reference picture"
    attitude = (
        "low-angle commanding presence looking slightly down her nose with a confident predatory dommy smirk"
        if is_dom else "confident direct sultry eye contact straight into the lens"
    )
    motifs = _wave_extract_motifs(c, nm)
    anime_dna_block = _wave_extract_anime_dna(c, nm, room, is_dom)
    return {
        "tier": tier, "is_dom": is_dom, "pawg_weight": pawg_w,
        "body_desc": body_desc, "body_desc_front": body_desc_front,
        "lingerie": lingerie, "room": room, "bath": bath,
        "hair": hair, "attitude": attitude,
        "ethnicity": motifs["ethnicity"],
        "keep_always": motifs["keep_always"],
        "costume_kink": motifs["costume_kink"],
        "recast_ethnicity": motifs["recast_ethnicity"],
        "anime_dna": anime_dna_block["anime_dna"],
        "anime_keep": anime_dna_block["anime_keep"],
        "outfit_full": anime_dna_block["outfit_full"],
        "anime_costume_kink": anime_dna_block["anime_costume_kink"],
        "lingerie_tags": anime_dna_block["lingerie_tags"],
        "room_tags": anime_dna_block["room_tags"],
        "bath_tags": anime_dna_block["bath_tags"],
        "anime_attitude": anime_dna_block["anime_attitude"],
        "name": str(s.get("name") or c.get("name") or "her").strip(),
    }


_WAVE_KREA_POSES_FILE = os.path.join(STATE, "krea_ref_poses.json")

# 50 curated, rating-safe poses distilled directly from Ant's CivitAI `krea ref` collection (id=18193631)
# plus visually verified Option A + Option B `finish_3_doggy_creampie` poses (12/12 zero owl-twist).
_WAVE_POSE_POOLS: dict[str, list[str]] = {
    "pose_selfie_mirror": [
        # 145974406 — Rear 3/4 mirror hip pop
        "Candid vertical bedroom mirror selfie in {room}: standing turned in a three-quarter rear view facing a wall mirror, popping her hips and round curves back toward the lower half of the frame while glancing back over her shoulder at her smartphone held up in one hand, playful cheeky smirk and sparkling eye contact in the mirror, subtle mirror dust specks and warm natural indoor lighting",
        # 145824599 — Bathroom 3/4 playful tongue-tip smirk mirror
        "Casual eye-level bathroom mirror selfie in {bath}: turned in a flattering three-quarter back view facing the wall mirror holding her smartphone up in one hand while resting her free hand lightly near her hip, glancing into the mirror with a playful cheeky half-smirk and tiny playful tongue-tip tease, warm realistic indoor lighting",
        # 149871426 — Vertical bathroom mirror head-tipped phone-near-chin
        "Intimate vertical mirror selfie in {bath} framed from crown of her hair to her hips: standing at a relaxed slight angle to the glass with her head tipped playfully toward her smartphone held horizontally near her chin, eyes glancing up toward the mirror reflection with a relaxed flirty expression, natural daylight from a side window",
        # 143506080 — Tight zero-headroom full-frame bedroom mirror
        "Candid vertical bedroom mirror selfie in {room} filling nearly the entire vertical frame from the crown of her hair down to mid-thigh with tight zero-headroom framing: standing slightly angled with weight shifted onto one hip, holding her smartphone in one hand at chest height while the other hand rests casually along her thigh, warm lived-in bedroom lighting",
        # 148811695 — Standing one-knee-bent-inward shy sultry mirror
        "Amateur casual full-length bedroom mirror selfie in {room}: standing comfortably in front of a tall mirror with one knee bent playfully inward and hip popped to the side, holding her smartphone near shoulder height looking into the reflection with a shy sultry half-smile and natural relaxed posture",
        # 144326744 — Dimly lit night bedroom mirror selfie
        "Candid dimly lit night bedroom mirror selfie in {room}: standing close to the mirror in moody warm evening bedside lamp light holding her smartphone up in one hand with soft ambient room reflections, head tilted slightly with confident direct eye contact and softly parted lips",
        # 149270773 — Playful puckered-lips leaning mirror selfie
        "Playful indoor mirror selfie in {room}: leaning slightly closer toward the mirror glass holding her smartphone with one hand while puckering her lips in a cute flirty kiss expression, free hand lightly tucked near her waist, soft natural window lighting",
        # 146391456 — Seated on bedroom floor casual mirror selfie
        "Raw candid smartphone mirror selfie in {room}: seated casually on the bedroom floor beside her bed facing a low floor mirror with legs folded loosely to one side, holding her phone up at chest height with a relaxed playful smirk and sparkling eye contact",
        # 144445654 — Hip-cocked weight-shifted mirror smirk
        "Lively bedroom mirror selfie in {room}: standing three-quarters angled to the mirror with weight cocked playfully onto one hip and shoulders relaxed, smartphone held cleanly in one hand while her other hand brushes lightly near her collarbone, bright natural daytime window light",
        # 146470080 — Slightly elevated side-profile mirror glancing back
        "Slightly elevated casual mirror selfie in {bath}: framed in flattering side-to-three-quarter profile as she turns her torso toward the glass to glance back over her shoulder at her phone screen with a warm teasing smile, authentic indoor bathroom vanity light",
        # 145724322 — Leaning forward casually toward bedroom mirror
        "Authentic casual bedroom mirror selfie in {room}: leaning slightly forward at the waist toward the mirror with head tilted playfully, holding her smartphone up cleanly in one hand while resting her other hand lightly on her hip, warm lived-in bedroom light",
        # 145148384 — Casual nightstand-lamp bedroom mirror hand on hip
        "Relaxed evening mirror selfie in {room}: standing in warm bedside lamp glow turned slightly off-center with one hand resting lightly on her hip and her smartphone held steadily in the other, giving a confident flirty half-smile straight into the mirror",
    ],
    "pose_selfie_front": [
        # 145593618 — Tight chest-up front-cam peace sign by cheek
        "Tight intimate arm's-length front-camera bedroom selfie in {room} filling almost the whole frame with minimal headroom: framed chest-up with head tilted slightly to one side, raising one bare hand playfully near her cheek in a casual relaxed peace sign, confident warm cheeky smirk and sparkling direct eye contact right into the lens, soft warm side-window light",
        # 137004460 — Lying on stomach on bed chin resting on folded forearm
        "Intimate close-up amateur smartphone photo in {room}: lying on her stomach on her rumpled bed with her chin resting lightly on her folded forearm, legs casually bent upward at the knees behind her, gazing straight up into the camera with soft playful bedroom eyes and a gentle half-smile",
        # 143623430 — Seated on rumpled bed leaning back with one knee pulled up
        "Candid slightly elevated bedroom smartphone snapshot in {room}: seated back on her rumpled bed leaning slightly back propped on one arm with one knee raised high and bent toward the camera in the foreground while her other leg extends casually along the mattress, head tilted playfully gazing straight up into the lens with a flirty teasing half-smile",
        # 144092584 — Slightly tilted close-up front-camera portrait gazing coyly
        "Intimate slightly tilted arm's-length front-camera selfie in {room}: framed close from chest up with natural off-center framing, head tilted playfully with warm eyes glancing straight into the lens and a soft relaxed half-smile, golden natural side daylight",
        # 148766431 — High-angle leaning sideways on one forearm smiling up
        "Casual high-angle front-camera smartphone selfie in {room}: captured from slightly above looking down as she leans playfully sideways resting one forearm on the edge of her bed or desk, looking straight up into the lens with sparkling eye contact and a warm cheeky smile",
        # 140930016 — Lying on her side on rumpled sheets soft parted-lip gaze
        "Intimate medium three-quarter candid photo in {room}: lying relaxed on her side across rumpled bedsheets propped on one elbow, head resting casually toward her hand looking straight into the lens with a soft parted-lip seductive gaze, warm natural window light",
        # 143546377 — Close-up slightly low-angle front selfie head tilted
        "Close-up slightly low-angle front-camera candid selfie in {room}: angled gently upward from chest level as she looks warmly down into the lens with a relaxed playful smirk and fingertips lightly brushing a loose strand of hair behind her ear, soft natural indoor light",
        # 145592882 — Seated cross-legged on bed chin propped in palm
        "Relaxed candid bedroom selfie in {room}: sitting cross-legged on messy bedsheets leaning slightly toward the camera with her chin propped lightly in one bare palm, warm inviting direct eye contact and relaxed playful smile, soft morning window light",
        # 143127509 — Kneeling upright on bed looking up into high-angle lens
        "Playful high-angle candid smartphone POV looking slightly down in {room}: kneeling comfortably on her messy bed with shoulders angled naturally, tilting her face up straight toward the camera with bright expressive eyes and a teasing warm smile",
        # 144878941 — Overhead reclining back on pillows looking straight up
        "Candid overhead bedroom smartphone photo in {room}: lying relaxed on her back across the pillows with one arm tucked lazily above her head and knees casually bent, looking straight up into the lens with a soft playful half-smile, warm indoor ambient light",
        # 144356630 — Asymmetric off-center window-light winking playful kiss
        "Unposed arm's-length front-camera vertical close-up selfie in {room}: asymmetric off-center framing slightly above eye level, head tilted playfully to one side with one eye winking lightly and soft relaxed lips pursed in a cute flirty kiss toward the lens, warm golden window daylight",
        # 149314263 — Low-angle confident hip-up front snapshot
        "Casual low-angle front-camera smartphone snapshot in {room}: camera held low near waist level angled gently upward along her torso as she looks down straight into the lens with a confident raised-eyebrow teasing smirk, warm bedside lamp glow",
    ],
    "pose_cosplay_selfie": [
        # 145974406 — Rear 3/4 bedroom mirror hip pop over shoulder
        "Candid vertical bedroom mirror selfie in {room}: standing turned in a three-quarter rear view facing a wall mirror, popping her hips back toward the lower half of the frame while glancing back over her shoulder at her dark smartphone held up in one hand, playful cheeky smirk and sparkling eye contact in the mirror, wearing her exact iconic cosplay outfit from the reference picture with {motifs} clearly visible",
        # 145593618 — Tight chest-up front-cam peace sign & playful smirk
        "Tight intimate arm's-length front-camera bedroom selfie in {room} filling 95% of the frame with minimal headroom: framed chest-up with head tilted slightly, raising one hand playfully near her cheek in a casual relaxed peace sign, warm cheeky smirk and sparkling direct eye contact right into the lens, wearing her exact iconic cosplay outfit from the reference picture with {motifs} clearly visible",
        # 143623430 — Seated back on rumpled bed one knee raised toward lens
        "Candid slightly elevated bedroom smartphone snapshot in {room}: seated back on her rumpled bed leaning slightly back propped on one arm with one knee raised high and bent toward the camera in the foreground while her other leg extends casually along the mattress, head tilted playfully gazing straight up into the lens with a flirty teasing half-smile, wearing her exact iconic cosplay outfit from the reference picture with {motifs} clearly visible",
        # 148811695 / 144445654 — Full-length mirror hip-pop knee bent inward
        "Lively casual bedroom mirror selfie in {room}: standing angled three-quarters to the mirror with weight shifted playfully onto one hip and one knee bent slightly inward, holding her smartphone at chest height with a shy sultry half-smile straight into the reflection, wearing her exact iconic cosplay outfit from the reference picture with {motifs} clearly visible",
        # 146391456 / 145073704 — Seated on floor/bed looking up at slightly elevated lens
        "Candid amateur smartphone photo in {room}: seated casually on the edge of her bed or bedroom rug leaning lightly forward on one hand looking straight up at a slightly elevated camera with a bright playful smirk and direct eye contact, wearing her exact iconic cosplay outfit from the reference picture with {motifs} clearly visible",
        # 144211454 / 137004460 — Lying on stomach on bed propped on elbows glancing back
        "Intimate candid bedroom smartphone snapshot in {room}: lying on her stomach on her messy bed propped up casually on her elbows with legs bent loosely upward behind her, glancing toward the lens with a playful teasing half-smile and warm bedroom eyes, wearing her exact iconic cosplay outfit from the reference picture with {motifs} clearly visible",
        # 145267105 / 146109376 — Low-angle 3/4 rear cosplay look-back with cheeky smile
        "Slightly low-angle candid bedroom photo in {room}: standing in a lively three-quarter back view looking back over her shoulder straight into the lens with a bright teasing cheeky smile and natural posture, wearing her exact iconic cosplay outfit from the reference picture with {motifs} clearly visible",
        # 143506080 — Tight zero-headroom bedroom mirror selfie holding phone at chest height
        "Raw vertical bedroom mirror selfie in {room} filling nearly the entire vertical frame from the crown of her hair to mid-thigh: holding her smartphone in one hand at chest height while her other hand rests casually at her waist, relaxed confident direct gaze into the mirror, wearing her exact iconic cosplay outfit from the reference picture with {motifs} clearly visible",
        # 148766431 — High-angle close-up leaning playfully forward
        "Playful high-angle front-camera selfie in {room}: captured from slightly above looking down as she leans diagonally forward resting one forearm on her bed edge, head tilted with sparkling lively eye contact and a warm teasing smile straight up into the lens, wearing her exact iconic cosplay outfit from the reference picture with {motifs} clearly visible",
        # 140930016 — Relaxed side-lying bedroom candid propped on one elbow
        "Intimate candid bedroom smartphone shot in {room}: lounging relaxed on her side across rumpled bedsheets propped on one elbow looking straight into the lens with a warm parted-lip teasing smile, wearing her exact iconic cosplay outfit from the reference picture with {motifs} clearly visible",
    ],
    "pose_lingerie": [
        # 146644613 — Kneeling on bed 3/4 night mirror selfie
        "Candid vertical bedroom mirror selfie at night in {room}: kneeling on her rumpled bed turned at a flattering three-quarter angle toward a wall mirror holding her smartphone up in one hand in warm moody indoor light, other bare hand resting lightly on her bare hip, wearing solely {lingerie} directly against her bare skin, intense sultry eye contact straight into the mirror with softly parted lips",
        # 145267855 — Low side-angle face-close foreground arching back on bed
        "Low side-angle intimate bedroom smartphone shot in {room} with her face close to the camera in the foreground: kneeling bent forward at the waist on her rumpled bed with her chest low near the lens and her round ass arched high toward the background wearing solely {lingerie} directly against her bare skin, looking straight into the lens with seductive heavy-lidded bedroom eyes and a teasing parted-lip smirk",
        # 144400490 / 144038327 — Lying on stomach propped on elbows rear look-back
        "Intimate rear-angled bedroom smartphone snapshot in {room}: lying on her stomach on her messy bed propped up lazily on her elbows with her legs casually splayed behind her, looking back over her bare shoulder directly into the camera with a warm playful teasing expression, framing her lifted round ass and hips in solely {lingerie} directly on bare skin, soft warm bedside lamp light",
        # 149314314 — Lying on back legs raised playfully high showcasing stockings
        "Candid bedroom smartphone photo in {room}: lying back across her messy bed with both legs raised playfully high and knees slightly parted showcasing her thigh-high stockings and {lingerie} directly on bare skin, head turned toward the lens with one bare hand resting near her collarbone and a flirty teasing smirk",
        # 144128200 — Low wide-angle from foot of bed looking across mattress
        "Candid wide-angle vertical smartphone photo at night in {room}: camera held low near mattress level at the foot of the bed looking across the rumpled sheets toward her seated casually with one knee drawn up toward the foreground and warm ambient room light, wearing solely {lingerie} directly on bare skin, sultry direct eye contact",
        # 143623430 — Seated back on rumpled bed one stockinged knee raised
        "Candid slightly elevated bedroom smartphone photo in {room}: seated back on her rumpled bed leaning on one bare arm with one stockinged knee pulled high toward the camera and her other leg stretched casually along the mattress, wearing solely {lingerie} directly on bare skin, playful teasing half-smile straight up into the lens",
        # 145673903 — Standing rear 3/4 bedroom candid glancing back over shoulder
        "Candid warm-lit bedroom smartphone photo in {room}: standing beside her bed with her back turned three-quarters toward the lens, glancing back over her bare shoulder straight into the camera with a playful teasing smirk while framing her narrow waist and lifted curves in solely {lingerie} directly on bare skin",
        # 143053557 — Strong diagonal overhead candid lying across rumpled bedsheets
        "Candid overhead amateur smartphone photograph in dimly lit {room} built on a strong diagonal composition: lying stretched diagonally across rumpled bedsheets with one knee bent casually and one bare hand resting lightly near her waist, looking up straight into the camera with heavy-lidded bedroom eyes wearing solely {lingerie} directly on bare skin",
        # 145360127 — Standing arms raised behind head elbows out framing curves
        "Intimate bedroom candid smartphone photo in {room}: standing near her bed with both bare hands raised playfully behind her hair and elbows angled out, naturally arching her back to frame her waist and curves in solely {lingerie} directly on bare skin, confident flirty direct gaze into the lens",
        # 149044288 — Slightly low wide-angle kneeling on bed leaning forward
        "Slightly low wide-angle candid smartphone photo in {room}: kneeling on her rumpled bed leaning playfully forward toward the lens propped on her bare hands with her back lightly arched, wearing solely {lingerie} directly against bare skin, head tilted playfully with a cheeky biting-her-lip smirk and sparkling eye contact",
        # 144878941 — Overhead reclining back legs raised & crossed at ankles
        "Playful overhead candid smartphone portrait in {room}: reclining back across her messy bed with her stockinged legs raised and playfully crossed at the ankles toward the foreground, one bare arm tucked lazily above her head, gazing straight up into the camera with a warm seductive smile wearing solely {lingerie} directly on bare skin",
        # 140930016 — Lying on her side in bed propped on elbow one knee bent
        "Intimate medium three-quarter bedroom photo in {room}: lying relaxed on her side across rumpled sheets propped on one bare elbow with one knee bent slightly up showcasing her thigh-high stockings and {lingerie} directly on bare skin, gazing straight into the lens with soft parted lips and bedroom eyes",
        # 137442928 — Seated knees tucked underneath her on bedroom rug leaning slightly forward
        "Candid bedroom smartphone photo in {room}: sitting on a soft rug at the foot of her bed with her legs tucked neatly beneath her and hips settled back onto her heels, leaning slightly forward with bare hands resting on her thighs wearing solely {lingerie} directly on bare skin, warm teasing eye contact straight into the camera",
        # 145974406 — Standing mirror selfie turned 3/4 back popping hips
        "Candid vertical bedroom mirror selfie in {room}: standing turned three-quarters away from the wall mirror popping her hips and lifted round ass toward the lower frame while glancing back over her bare shoulder at her smartphone held up in one hand, wearing solely {lingerie} directly on bare skin with a cheeky playful smirk",
    ],
    "pose_doggy_creampie": [
        # Option A (8/8 visually verified zero owl-twist): Strict Rear-Back Spine-Locked
        "Strict rear-from-behind solo bedroom POV on the bed in {room}: she kneels completely naked on all fours facing away from the camera with her bare back, spine, and shoulder blades facing the camera cleanly, bare hands planted flat on the bedsheets ahead of her, hips lifted high and knees spread apart showing her lifted round ass and thick glistening white creampie cum dripping freely out of her wet pussy down her inner thighs cleanly, turning ONLY her head slightly back over one bare shoulder in three-quarter profile with soft heavy-lidded bedroom eyes and softly parted lips, natural even skin tone.",
        # Option B (4/4 visually verified zero owl-twist): Strict Side 3/4 Doggy Creampie
        "Strict side three-quarter angle solo bedroom POV from beside the bed in {room}: she is completely naked on all fours in clean side profile facing away along the bed with her bare back deeply arched and bare hands resting on the rumpled sheets, knees apart so her lifted round ass and thick glistening white creampie cum dripping freely out of her wet pussy down her inner thighs are clearly visible, glancing back over her bare shoulder toward the camera with soft heavy-lidded bedroom eyes and slightly parted lips, natural even skin tone.",
    ],
    # Top-creator Anima / Illustrious Danbooru pose pools (scraped from civitai.red anima anime + Most Collected)
    "pose_anime_selfie_front": [
        "selfie, upper body, peace sign, wink, head tilt, playful smile, looking at viewer, dutch angle, warm window light, {room}",
        "on stomach, lying on bed, elbow rest, chin on hand, legs bent up, looking at viewer, warm smile, close-up, {room}",
        "sitting on bed, one knee up, leaning back, hand on mattress, playful half-smile, looking at viewer, slightly high angle, {room}",
        "from above, high angle, looking up at viewer, leaning forward, collarbone, hair behind ear, bright expressive eyes, warm smile, {room}",
        "lying on side, messy bedsheets, propped on elbow, soft parted lips, bedroom eyes, looking at viewer, sunlit window, {room}",
        "cross-legged on bed, chin resting in palm, leaning toward camera, cozy smile, looking at viewer, soft morning light, {room}",
        "kneeling on bed, angled shoulders, looking up at viewer, teasing smile, slightly high angle, warm indoor lighting, {room}",
        "lying on back on pillows, overhead angle, arm above head, looking up at viewer, soft blush, cute smile, {room}",
        "selfie, close-up portrait, puckered lips, playful kiss expression, wink, off-center framing, golden hour daylight, {room}",
        "low angle, cowboy shot, standing relaxed, hand on hip, confident teasing smirk, looking down at viewer, warm lamp glow, {room}",
    ],
    "pose_anime_selfie_mirror": [
        "mirror selfie, holding phone, smartphone, three-quarter view, looking back over shoulder, hip pop, cheeky smirk, cowboy shot, {room}",
        "bathroom mirror selfie, holding phone, looking at reflection, hand on hip, playful tongue out tease, warm vanity lighting, {bath}",
        "mirror selfie, holding phone near chin, head tilt, upper body, flirty smile, natural window light, {room}",
        "full body mirror selfie, holding phone at chest height, weight on one hip, one knee bent inward, shy sultry smile, {room}",
        "dimly lit mirror selfie, holding phone, night bedroom, warm bedside lamp glow, soft shadows, confident direct gaze, {room}",
        "sitting on floor, mirror selfie, holding phone, legs folded to side, playful smirk, looking at mirror, casual, {room}",
        "mirror selfie, leaning slightly forward, holding phone, free hand on waist, head tilt, bright daytime light, {room}",
        "mirror selfie, side three-quarter profile, glancing back at mirror reflection, warm teasing smile, smartphone, {bath}",
    ],
    "pose_anime_lingerie": [
        "wariza, kneeling on bed, looking at viewer, dutch angle, cowboy shot, skindentation, {lingerie}, bedroom eyes, parted lips, {room}",
        "on stomach, lying on bed, elbow rest, looking back over shoulder, arched back, ass focus, skindentation, {lingerie}, teasing smile, {room}",
        "lying on back, legs up, knees apart, thighhighs, garter straps, skindentation, {lingerie}, hand near collarbone, flirty smirk, {room}",
        "mirror selfie, kneeling on bed, holding phone, three-quarter view, hand on hip, {lingerie}, dim bedroom lighting, seductive gaze, {room}",
        "from below, low angle, standing beside bed, cowboy shot, hands behind head, arched back, skindentation, {lingerie}, confident smirk, {room}",
        "kneeling on bed, leaning forward, hands on mattress, arched back, looking up at viewer, biting lower lip, {lingerie}, {room}",
        "sitting on bed, one knee raised, leaning back on one arm, showing thighs and stockings, skindentation, {lingerie}, playful smile, {room}",
        "from behind, standing three-quarter rear view, looking back over shoulder, ass focus, narrow waist, {lingerie}, warm bedside lamp, {room}",
        "overhead angle, lying diagonally on rumpled bedsheets, one knee bent, bedroom eyes, looking up at viewer, {lingerie}, {room}",
        "sitting on bed edge, from above, high angle, cleavage focus, leaning forward, looking up, teasing smile, {lingerie}, {room}",
        "lying on side, propped on elbow, one knee bent, thighhighs, skindentation, {lingerie}, parted lips, sultry gaze, {room}",
        "kneeling on rug beside bed, hips resting on heels, hands on thighs, leaning slightly forward, {lingerie}, warm eye contact, {room}",
    ],
    "pose_anime_doggy_creampie": [
        "doggystyle, all fours, face down ass up, from behind, rear view, arched back, spread knees, ass focus, looking back over shoulder, creampie, cum drip, cum on thighs, flushed cheeks, parted lips, after sex, messy bedsheets, {room}",
        "from side, side view, all fours, arched back, looking back at viewer, ass focus, creampie, cum drip, cum on thighs, heavy-lidded bedroom eyes, flushed cheeks, parted lips, messy bedsheets, {room}",
    ],
}

_WAVE_EXPLICIT_BAN_RE = re.compile(
    r"\b(?:nude|naked|topless|nipples?|areolas?|pussy|vulva|labia|clit|asshole|anus|penis|cock|dick|cum|semen|creampie|dildo|vibrator|blowjob|deepthroat|fucked|fucking|sex|ahegao|futa|futanari|slut|spread(?:ing)?\s+(?:her|own)\s+pussy)\b",
    re.I,
)
_WAVE_NEGATIVE_LEAK_RE = re.compile(r"\b(?:gloves?|remove\s+\w+)\b", re.I)


def _wave_load_synced_poses() -> dict[str, list[str]]:
    try:
        raw = json.load(open(_WAVE_KREA_POSES_FILE, encoding="utf-8"))
        if isinstance(raw, dict):
            out: dict[str, list[str]] = {}
            for k, v in raw.items():
                if k in _WAVE_POSE_POOLS and isinstance(v, list):
                    out[k] = [str(x).strip() for x in v if isinstance(x, str) and len(x.strip()) >= 25]
            return out
    except (OSError, ValueError):
        pass
    return {}


def _wave_get_pose_pool(pool_key: str) -> list[str]:
    base = list(_WAVE_POSE_POOLS.get(pool_key) or [])
    extra = _wave_load_synced_poses().get(pool_key) or []
    seen = {p.lower()[:80] for p in base}
    for p in extra:
        sig = p.lower()[:80]
        if sig not in seen:
            base.append(p)
            seen.add(sig)
    return base


def _wave_pose_pool_counts() -> dict[str, int]:
    counts = {k: len(_wave_get_pose_pool(k)) for k in _WAVE_POSE_POOLS}
    counts["total"] = sum(v for k, v in counts.items() if not k.startswith("pose_anime_"))
    counts["anime_total"] = sum(v for k, v in counts.items() if k.startswith("pose_anime_"))
    return counts


def _wave_pick_pose(
    pool_key: str,
    slug: str = "",
    ftag: str = "",
    used_poses: dict[str, set[int]] | None = None,
    salt: int = 0,
) -> str:
    """Deterministically pick a pose from `pool_key` with zero repeats per character set and high cross-char variety."""
    pool = _wave_get_pose_pool(pool_key)
    if not pool:
        return ""
    h_src = f"{slug.lower()}|{pool_key}|{salt}"
    base_idx = int(hashlib.sha256(h_src.encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    slot_step = int(hashlib.sha256(f"{slug.lower()}|{ftag.lower()}|{salt}".encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    idx = (base_idx + slot_step) % len(pool)
    if used_poses is not None:
        used = used_poses.setdefault(pool_key, set())
        if len(used) >= len(pool):
            used.clear()
        for off in range(len(pool)):
            cand = (idx + off) % len(pool)
            if cand not in used:
                idx = cand
                used.add(idx)
                break
    return pool[idx]


def _wave_extract_safe_krea_pose(prompt: str) -> tuple[str, str] | None:
    """Classify & sanitize a raw CivitAI `krea ref` prompt into a safe, character-agnostic pose entry or None."""
    txt = re.sub(r"\s+", " ", str(prompt or "")).strip()
    if len(txt) < 40 or _WAVE_MINOR_RE.search(txt) or _WAVE_EXPLICIT_BAN_RE.search(txt) or _WAVE_NEGATIVE_LEAK_RE.search(txt):
        return None
    low = txt.lower()
    if any(w in low for w in ("diptych", "side-by-side", "split image", "two women", "two female", "three-person", "handgun", "gun", "cuffed", "milk bowl")):
        return None
    is_ling = any(w in low for w in ("lingerie", "bra ", "lace bra", "panties", "thong", "stockings", "garter", "corset", "fishnet"))
    is_mirror = "mirror" in low and ("selfie" in low or "smartphone" in low or "phone" in low)
    is_selfie = any(w in low for w in ("selfie", "front-camera", "front camera", "arm's-length", "arms-length", "snapchat", "candid"))
    if not (is_ling or is_mirror or is_selfie):
        return None
    # Keep only camera/framing/pose sentences (strip hair/eye/age/name identity lines)
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", txt) if s.strip()]
    keep: list[str] = []
    for s in sents:
        sl = s.lower()
        if re.search(r"\b(?:hair|blonde|brunette|redhead|ginger|eyeliner|lipstick|freckles|pale skin|tanned skin|fair skin|years[- ]old|\dyo\b|slavic|swedish|irish|russian|latina|japanese|asian|caucasian)\b", sl):
            continue
        if re.search(r"\b(?:camera|angle|framing|mirror|selfie|kneel|sit|seat|lying|lie|stand|lean|bent|arch|shoulder|hip|knee|leg|elbow|chin|hand|smirk|smile|gaze|wink|kiss|peace sign|lighting|bedroom|bathroom|bed)\b", sl):
            keep.append(s)
        if len(keep) >= 3:
            break
    cleaned = " ".join(keep).strip()
    if len(cleaned) < 45:
        return None
    cleaned = cleaned[:380].rstrip(" ,;")
    if is_ling:
        return "pose_lingerie", f"{cleaned} in {{room}}, wearing solely {{lingerie}} directly on bare skin"
    if is_mirror:
        return "pose_selfie_mirror", f"{cleaned} in {{room}}"
    return "pose_selfie_front", f"{cleaned} in {{room}}"


def _wave_fill_tokens(
    text: str,
    dna: dict,
    is_rear: bool = False,
    *,
    slug: str = "",
    ftag: str = "",
    used_poses: dict[str, set[int]] | None = None,
    salt: int = 0,
    anime_mode: bool = False,
) -> str:
    char_slug = (slug or str(dna.get("name") or "")).strip().lower()
    raw = str(text or "")
    # Pass 1: expand dynamic pose-pool tokens (which themselves may reference {room}, {lingerie}, {motifs})
    if "{pose_" in raw:
        def _sub_pose(m: re.Match) -> str:
            pk = m.group(1)
            if pk in _WAVE_POSE_POOLS:
                return _wave_pick_pose(pk, char_slug, ftag, used_poses, salt)
            return m.group(0)
        raw = re.sub(r"\{(pose_[a-z_]+)\}", _sub_pose, raw)
    # Pass 2: expand character DNA tokens (Danbooru tag mode for Anime waves; exact existing prose for Krea 2)
    if anime_mode:
        rep = {
            "room": dna.get("room_tags") or dna["room"],
            "bath": dna.get("bath_tags") or dna["bath"],
            "lingerie": dna.get("lingerie_tags") or dna["lingerie"],
            "lingerie_tags": dna.get("lingerie_tags") or dna["lingerie"],
            "room_tags": dna.get("room_tags") or dna["room"],
            "bath_tags": dna.get("bath_tags") or dna["bath"],
            "body": dna["body_desc"] if is_rear else dna["body_desc_front"],
            "body_rear": dna["body_desc"],
            "body_front": dna["body_desc_front"],
            "hair": dna["hair"],
            "attitude": dna.get("anime_attitude") or dna["attitude"],
            "ethnicity": dna.get("ethnicity") or "",
            "motifs": dna.get("anime_keep") or dna.get("keep_always") or "",
            "motifs_or_headband": dna.get("anime_keep") or dna.get("keep_always") or "cute black bunny ears headband",
            "costume_kink": dna.get("anime_costume_kink") or dna.get("costume_kink") or "",
            "anime_dna": dna.get("anime_dna") or "",
            "outfit_full": dna.get("outfit_full") or "",
            "name": dna["name"],
        }
    else:
        rep = {
            "room": dna["room"],
            "bath": dna["bath"],
            "lingerie": dna["lingerie"],
            "lingerie_tags": dna.get("lingerie_tags") or dna["lingerie"],
            "room_tags": dna.get("room_tags") or dna["room"],
            "bath_tags": dna.get("bath_tags") or dna["bath"],
            "body": dna["body_desc"] if is_rear else dna["body_desc_front"],
            "body_rear": dna["body_desc"],
            "body_front": dna["body_desc_front"],
            "hair": dna["hair"],
            "attitude": dna["attitude"],
            "ethnicity": dna.get("ethnicity") or "",
            "motifs": dna.get("keep_always") or "",
            "motifs_or_headband": dna.get("keep_always") or "cute black bunny ears headband",
            "costume_kink": dna.get("costume_kink") or "",
            "anime_dna": dna.get("anime_dna") or "",
            "outfit_full": dna.get("outfit_full") or "",
            "name": dna["name"],
        }
    return _wave_sanitize_lore(re.sub(r"\{([a-z_]+)\}", lambda m: rep.get(m.group(1), m.group(0)), raw))


def _wave_to_input_local(ref: dict) -> str:
    src = safe_join(folder(ref.get("type", "output")), ref.get("subfolder", ""), ref["filename"])
    if not os.path.isfile(src):
        raise FileNotFoundError(f"missing reference file: {ref.get('subfolder', '')}/{ref.get('filename', '')}")
    if ref.get("type") == "input" and not ref.get("subfolder"):
        return ref["filename"]
    name = unique_input_name(ref["filename"])
    os.makedirs(INPUT, exist_ok=True)
    shutil.copy2(src, os.path.join(INPUT, name))
    _remember_input(name, {"type": ref.get("type", "output"), "subfolder": ref.get("subfolder", ""), "filename": ref["filename"]})
    return name


def _wave_first_image(outputs: dict) -> dict | None:
    for node_out in (outputs or {}).values():
        imgs = (node_out or {}).get("images") or []
        for im in imgs:
            if im.get("type", "output") == "output":
                return im
        if imgs:
            return imgs[0]
    return None


def _wave_first_text(outputs: dict) -> str:
    for node_out in (outputs or {}).values():
        txt = (node_out or {}).get("text")
        if isinstance(txt, list) and txt:
            return "\n".join(str(x) for x in txt)
        if isinstance(txt, str) and txt:
            return txt
    return ""


def _wave_parse_boxes(text: str) -> list[dict]:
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


def _wave_face_window(b: dict, W: int, H: int, context: float = 2.1) -> dict:
    side = int(round(min(min(W, H), max(256, max(b["width"], b["height"]) * context))))
    x = int(round(min(max(0, b["x"] + b["width"] / 2.0 - side / 2.0), W - side)))
    y = int(round(min(max(0, b["y"] + b["height"] / 2.0 - side / 2.0), H - side)))
    return {"x": x, "y": y, "width": side, "height": side}


def _wave_combo_options(spec) -> list:
    """Extract option strings from either legacy ComfyUI `[[...]]` or V3 `['COMBO', {'options': [...]}]` input specs."""
    if not isinstance(spec, list) or not spec:
        return []
    if isinstance(spec[0], list):
        return spec[0]
    if spec[0] == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict) and isinstance(spec[1].get("options"), list):
        return spec[1]["options"]
    return []


async def _wave_comfy_info(session: aiohttp.ClientSession) -> dict:
    loras: dict[str, str] = {}
    unets: dict[str, str] = {}
    checkpoints: dict[str, str] = {}
    upscalers: dict[str, str] = {}
    ipadapters: dict[str, str] = {}
    clip_visions: dict[str, str] = {}
    has_sam3 = False
    has_fast_attn = False
    has_torch_compile = False
    torch_compile_inputs: dict = {"backend": "inductor"}

    async def _fetch_list(node: str, field: str, dst: dict[str, str]):
        try:
            async with session.get(f"{COMFY}/object_info/{node}", timeout=aiohttp.ClientTimeout(total=12)) as r:
                if r.status == 200:
                    d = await r.json()
                    raw = d.get(node, {}).get("input", {}).get("required", {}).get(field)
                    for x in _wave_combo_options(raw):
                        dst[str(x).replace("\\", "/").lower()] = str(x).replace("\\", "/")
        except Exception:  # noqa: BLE001
            pass

    await asyncio.gather(
        _fetch_list("LoraLoader", "lora_name", loras),
        _fetch_list("UNETLoader", "unet_name", unets),
        _fetch_list("CheckpointLoaderSimple", "ckpt_name", checkpoints),
        _fetch_list("UpscaleModelLoader", "model_name", upscalers),
        _fetch_list("IPAdapterModelLoader", "ipadapter_file", ipadapters),
        _fetch_list("CLIPVisionLoader", "clip_name", clip_visions),
    )
    try:
        async with session.get(f"{COMFY}/object_info/SAM3_Detect", timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status == 200:
                d = await r.json()
                has_sam3 = "SAM3_Detect" in (d or {})
    except Exception:  # noqa: BLE001
        pass
    try:
        async with session.get(f"{COMFY}/object_info/ModelAttentionBackend", timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status == 200:
                d = await r.json()
                has_fast_attn = "ModelAttentionBackend" in (d or {})
    except Exception:  # noqa: BLE001
        pass
    try:
        async with session.get(f"{COMFY}/object_info/TorchCompileModel", timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status == 200:
                d = await r.json()
                spec = (d or {}).get("TorchCompileModel")
                if isinstance(spec, dict):
                    has_torch_compile = True
                    req = (spec.get("input") or {}).get("required") or {}
                    defaults: dict = {}
                    for k, v in req.items():
                        if k == "model":
                            continue
                        opts_v = _wave_combo_options(v)
                        if opts_v:
                            defaults[k] = "inductor" if "inductor" in opts_v else opts_v[0]
                        elif isinstance(v, list) and len(v) > 1 and isinstance(v[1], dict) and "default" in v[1]:
                            defaults[k] = v[1]["default"]
                    if defaults:
                        torch_compile_inputs = defaults
    except Exception:  # noqa: BLE001
        pass
    return {
        "loras": loras,
        "unets": unets,
        "checkpoints": checkpoints,
        "upscalers": upscalers,
        "ipadapters": ipadapters,
        "clip_visions": clip_visions,
        "has_sam3": has_sam3,
        "has_fast_attn": has_fast_attn,
        "has_torch_compile": has_torch_compile,
        "torch_compile_inputs": torch_compile_inputs,
    }


class _WaveComfyWS:
    """Persistent ComfyUI WebSocket listener for 0-ms job handoff (with resilient /history fallback if WS drops)."""

    def __init__(self, session: aiohttp.ClientSession, client_id: str):
        self.session = session
        self.client_id = client_id
        self.connected = False
        self._closed = False
        self._task: asyncio.Task | None = None
        self._ws = None
        self._events: dict[str, asyncio.Event] = {}
        self._outputs: dict[str, dict] = {}
        self._errors: dict[str, str] = {}

    def start(self):
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._loop())

    async def close(self):
        self._closed = True
        if self._ws is not None:
            try: await self._ws.close()
            except Exception: pass  # noqa: BLE001
        if self._task and not self._task.done():
            self._task.cancel()
            try: await self._task
            except (asyncio.CancelledError, Exception): pass  # noqa: BLE001

    def _ws_url(self) -> str:
        base = COMFY.rstrip("/")
        if base.startswith("https://"): base = "wss://" + base[8:]
        elif base.startswith("http://"): base = "ws://" + base[7:]
        return f"{base}/ws?clientId={quote(self.client_id, safe='')}"

    def _ev(self, pid: str) -> asyncio.Event:
        ev = self._events.get(pid)
        if ev is None:
            ev = asyncio.Event()
            self._events[pid] = ev
        return ev

    async def _loop(self):
        while not self._closed:
            try:
                async with self.session.ws_connect(self._ws_url(), heartbeat=20, timeout=15) as ws:
                    self._ws = ws
                    self.connected = True
                    async for msg in ws:
                        if self._closed:
                            break
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            continue
                        try:
                            pkt = json.loads(msg.data)
                        except ValueError:
                            continue
                        mtype = pkt.get("type")
                        data = pkt.get("data") if isinstance(pkt.get("data"), dict) else {}
                        pid = str(data.get("prompt_id") or "")
                        if not pid:
                            continue
                        if mtype == "executed":
                            node = str(data.get("node") or "")
                            out = data.get("output")
                            if node and isinstance(out, dict):
                                self._outputs.setdefault(pid, {})[node] = out
                        elif mtype == "executing" and data.get("node") is None:
                            self._ev(pid).set()
                        elif mtype == "execution_error":
                            em = data.get("exception_message") or data.get("exception_type") or "ComfyUI execution error"
                            nt = data.get("node_type") or ""
                            self._errors[pid] = f"{nt}: {em}" if nt else str(em)
                            self._ev(pid).set()
                        elif mtype == "execution_interrupted":
                            self._errors[pid] = "ComfyUI job interrupted"
                            self._ev(pid).set()
            except asyncio.CancelledError:
                break
            except Exception:  # noqa: BLE001
                pass
            finally:
                self.connected = False
                self._ws = None
            if not self._closed:
                await asyncio.sleep(1.5)

    def clear_pid(self, pid: str):
        self._events.pop(pid, None)
        self._outputs.pop(pid, None)
        self._errors.pop(pid, None)


def _wave_maybe_compile(g: dict, model_ref: list, nid: str, env: dict, use_compile: bool) -> list:
    if not (use_compile and env.get("has_torch_compile")):
        return model_ref
    inp = {"model": model_ref, **(env.get("torch_compile_inputs") or {"backend": "inductor"})}
    g[nid] = {"class_type": "TorchCompileModel", "inputs": inp}
    return [nid, 0]


def _wave_is_compile_error(msg: str) -> bool:
    return bool(re.search(r"torchcompile|inductor|triton|dynamo|compile|fake tensor|plain tuple|castbiasweights|symbolic", msg or "", re.I))


def _wave_is_attn_error(msg: str) -> bool:
    return bool(re.search(r"modelattentionbackend|kitchen|sage|flash_attn|attention_backend|scaled_dot_product|head_dim", msg or "", re.I))


async def _wave_queue_and_wait(
    session: aiohttp.ClientSession, graph: dict, run: dict, timeout: int = 360, ws: _WaveComfyWS | None = None
) -> dict:
    if run.get("cancelled"):
        raise asyncio.CancelledError("wave cancelled")
    body: dict = {"prompt": graph}
    if ws is not None:
        body["client_id"] = ws.client_id
    if _WIN:
        body = _slashes(body, "\\")
    if LOCAL:
        _use_gguf(body)
    async with session.post(f"{COMFY}/prompt", json=body, timeout=aiohttp.ClientTimeout(total=30)) as r:
        if r.status != 200:
            raise RuntimeError(f"ComfyUI refused job ({r.status}): {(await r.text())[:240]}")
        res = await r.json()
    pid = res.get("prompt_id")
    if not pid:
        raise RuntimeError(f"ComfyUI returned no prompt_id: {str(res)[:200]}")
    run.setdefault("_pids", set()).add(pid)
    ev = ws._ev(pid) if ws is not None else None
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            if run.get("cancelled"):
                raise asyncio.CancelledError("wave cancelled")
            if ev is not None:
                wait_s = 1.5 if ws.connected else 0.5
                try:
                    await asyncio.wait_for(ev.wait(), timeout=min(wait_s, max(0.05, deadline - time.time())))
                except asyncio.TimeoutError:
                    pass
                if ev.is_set():
                    if ws._errors.get(pid):
                        raise RuntimeError(f"ComfyUI job failed: {ws._errors[pid][:280]}")
                    if ws._outputs.get(pid):
                        return ws._outputs[pid]
            else:
                await asyncio.sleep(0.6)
            try:
                async with session.get(f"{COMFY}/history/{pid}", timeout=aiohttp.ClientTimeout(total=20)) as r:
                    if r.status != 200:
                        continue
                    h = await r.json()
            except Exception:  # noqa: BLE001
                continue
            if isinstance(h, dict) and pid in h:
                entry = h[pid]
                st = entry.get("status") or {}
                if st.get("status_str") == "error":
                    raise RuntimeError(f"ComfyUI job failed: {json.dumps(st.get('messages'))[:280]}")
                return entry.get("outputs") or {}
        raise TimeoutError(f"ComfyUI job {pid} timed out after {timeout}s")
    finally:
        run.get("_pids", set()).discard(pid)
        if ws is not None:
            ws.clear_pid(pid)


def _wave_log(run: dict, msg: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    line = f"[{stamp}] {msg}"
    run["log"] = (run.get("log") or [])[-149:] + [line]
    print(f"[WAVE {run['id']}] {msg}", flush=True)


async def _wave_wait_if_paused(run: dict) -> None:
    ev: asyncio.Event | None = run.get("_resume")
    if ev is not None and not ev.is_set():
        while not ev.is_set():
            if run.get("cancelled"):
                raise asyncio.CancelledError("wave cancelled")
            await asyncio.sleep(0.5)


def _wave_find_cached_cutouts(slug: str, want_neutral: bool, needs_nude: bool) -> tuple[dict | None, dict | None]:
    work_dir = os.path.join(OUTPUT, "studio", "_work")
    if not os.path.isdir(work_dir):
        return None, None
    def _newest_work(prefixes):
        for pref in prefixes:
            head = f"{pref}_{slug}_"
            hits = [fn for fn in os.listdir(work_dir) if fn.startswith(head) and fn.lower().endswith(".png")]
            if hits:
                hits.sort(key=lambda fn: os.path.getmtime(os.path.join(work_dir, fn)), reverse=True)
                return hits[0]
        return None
    cut_prefixes = ("wave_neutral", "cosA_neutral", "wave_cut", "cosA_cut", "cosB_cut", "cosC_cut") if want_neutral else ("wave_cut", "cosA_cut", "cosB_cut", "cosC_cut")
    hit_cut = _newest_work(cut_prefixes)
    cut_ref = {"filename": hit_cut, "subfolder": "studio/_work", "type": "output"} if hit_cut else None
    nude_ref = None
    if needs_nude:
        hit_nude = _newest_work(("wave_nude", "cosA_nude", "cosB_nude", "cosC_nude"))
        if hit_nude:
            nude_ref = {"filename": hit_nude, "subfolder": "studio/_work", "type": "output"}
    return cut_ref, nude_ref


def _wave_birefnet_graph(base_inp: str, slug: str) -> dict:
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": base_inp}},
        "2": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["1", 0], "upscale_method": "lanczos", "megapixels": 0.78, "resolution_steps": 16}},
        "3": {"class_type": "BiRefNetRMBG", "inputs": {"image": ["2", 0], "model": "BiRefNet-HR-matting", "sensitivity": 1, "mask_blur": 0, "mask_offset": 0, "invert_output": False, "refine_foreground": True, "unload_model": False, "background": "Color", "background_color": "#808080"}},
        "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": f"studio/_work/wave_cut_{slug}"}},
    }


def _wave_neutral_cutout_graph(orig_cut_inp: str, slug: str, dna: dict, env: dict, use_compile: bool = False) -> dict:
    krea_unet = _wave_resolve_asset(_WAVE_KREA_UNET, env["unets"]) or _WAVE_KREA_UNET
    id_v2 = _wave_resolve_asset(_WAVE_ID_V2, env["loras"]) or _WAVE_ID_V2
    eth = str(dna.get("ethnicity") or "").strip()
    eth_woman = f"this exact {eth} adult woman" if eth else "this exact adult woman"
    keep_always = str(dna.get("keep_always") or "").strip()
    motif_clause = f", explicitly preserving {keep_always}" if keep_always else ""
    neut_prompt = (
        f"Straight-on neutral standing reference portrait from full head to mid-thigh of {eth_woman} facing forward "
        f"on flat #808080 solid neutral grey background, relaxed natural posture with BOTH arms hanging comfortably straight down at her sides "
        f"and empty relaxed bare open hands resting down beside her hips, calm slight smile, sculpted as a {dna['body_desc_front']}, "
        f"keeping her exact face, eyes, makeup, hairstyle, exact outfit, and exact natural body proportions directly from the reference picture{motif_clause}. Clean dry matte skin."
    )
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": krea_unet, "weight_dtype": "default"}},
        "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": id_v2, "strength_model": 1.0}},
        "3": {"class_type": "ModelAttentionBackend", "inputs": {"model": ["2", 0], "attention": "comfy kitchen attention"}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": _WAVE_KREA_CLIP, "type": "krea2", "device": "default"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": _WAVE_KREA_VAE}},
        "6": {"class_type": "LoadImage", "inputs": {"image": orig_cut_inp}},
        "7": {"class_type": "EmptyImage", "inputs": {"width": 768, "height": 1152, "batch_size": 1, "color": 8421504}},
        "8": {"class_type": "VAEEncode", "inputs": {"pixels": ["7", 0], "vae": ["5", 0]}},
        "9": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["6", 0], "upscale_method": "lanczos", "megapixels": 0.78, "resolution_steps": 16}},
        "10": {"class_type": "VAEEncode", "inputs": {"pixels": ["9", 0], "vae": ["5", 0]}},
    }
    mod = _wave_maybe_compile(g, ["3", 0], "70", env, use_compile)
    g.update({
        "11": {"class_type": "Krea2EditModelPatch", "inputs": {"model": mod, "source_latent": ["8", 0], "ref_boost": 1.45, "ref_boost_a": 1.0, "fit_mode": "fit", "vae": ["5", 0], "source_image": ["7", 0], "target_latent": ["8", 0], "source_latent_b": ["10", 0], "source_image_b": ["9", 0], "ref_position": "beside (right of target)", "ref_position_a": "aligned (trained)"}},
        "12": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": neut_prompt, "grounding_px": 768, "system_prompt": "", "image": ["7", 0], "image_b": ["9", 0]}},
        "13": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": "", "grounding_px": 768, "system_prompt": "", "image": ["7", 0], "image_b": ["9", 0]}},
        "14": {"class_type": "KSampler", "inputs": {"model": ["11", 0], "seed": random.randint(1, 2**31 - 1), "steps": 8, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "positive": ["12", 0], "negative": ["13", 0], "latent_image": ["8", 0], "denoise": 1.0}},
        "15": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["5", 0]}},
        "16": {"class_type": "SaveImage", "inputs": {"images": ["15", 0], "filename_prefix": f"studio/_work/wave_neutral_{slug}"}},
    })
    return g


def _wave_recast_ref_graph(base_inp: str, slug: str, dna: dict, env: dict, use_compile: bool = False) -> dict:
    """Optional non-destructive 8-step Krea 2 Edit V2 ethnic face re-cast keeping exact cosplay outfit, pose & world."""
    krea_unet = _wave_resolve_asset(_WAVE_KREA_UNET, env["unets"]) or _WAVE_KREA_UNET
    gen_v2 = _wave_resolve_asset(_WAVE_GEN_V2, env["loras"]) or _WAVE_GEN_V2
    target_eth = dna.get("recast_ethnicity") or dna.get("ethnicity") or "authentic natural adult woman"
    keep_note = f", keeping {dna['keep_always']} intact" if dna.get("keep_always") else ""
    prompt = (
        f"Edit ONLY her face and complexion into a {target_eth}, preserving her exact cosplay outfit, hair color, "
        f"hairstyle, pose, camera framing, lighting, and background verbatim{keep_note}. Natural unretouched skin."
    )
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": krea_unet, "weight_dtype": "default"}},
        "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": gen_v2, "strength_model": 1.0}},
        "3": {"class_type": "ModelAttentionBackend", "inputs": {"model": ["2", 0], "attention": "comfy kitchen attention"}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": _WAVE_KREA_CLIP, "type": "krea2", "device": "default"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": _WAVE_KREA_VAE}},
        "6": {"class_type": "LoadImage", "inputs": {"image": base_inp}},
        "7": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["6", 0], "upscale_method": "lanczos", "megapixels": 1.0, "resolution_steps": 16}},
        "8": {"class_type": "VAEEncode", "inputs": {"pixels": ["7", 0], "vae": ["5", 0]}},
    }
    mod = _wave_maybe_compile(g, ["3", 0], "70", env, use_compile)
    g.update({
        "9": {"class_type": "Krea2EditModelPatch", "inputs": {"model": mod, "source_latent": ["8", 0], "ref_boost": 1.0, "ref_boost_a": 1.0, "fit_mode": "fit", "vae": ["5", 0], "source_image": ["7", 0], "target_latent": ["8", 0]}},
        "10": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": prompt, "grounding_px": 768, "system_prompt": "", "image": ["7", 0]}},
        "11": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": "", "grounding_px": 768, "system_prompt": "", "image": ["7", 0]}},
        "12": {"class_type": "KSampler", "inputs": {"model": ["9", 0], "seed": random.randint(1, 2**31 - 1), "steps": 8, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "positive": ["10", 0], "negative": ["11", 0], "latent_image": ["8", 0], "denoise": 1.0}},
        "13": {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["5", 0]}},
        "14": {"class_type": "SaveImage", "inputs": {"images": ["13", 0], "filename_prefix": f"studio/_work/wave_recast_{slug}"}},
    })
    return g


def _wave_nude_cutout_graph(cut_inp: str, slug: str, dna: dict, env: dict, use_compile: bool = False) -> dict:
    krea_unet = _wave_resolve_asset(_WAVE_KREA_UNET, env["unets"]) or _WAVE_KREA_UNET
    fineporn_unet = _wave_resolve_asset(_WAVE_FINEPORN_UNET, env["unets"]) or _wave_resolve_asset(_WAVE_DESIREX_UNET, env["unets"]) or krea_unet
    gen_v2 = _wave_resolve_asset(_WAVE_GEN_V2, env["loras"]) or _WAVE_GEN_V2
    eth = str(dna.get("ethnicity") or "").strip()
    eth_lead = f"{eth} adult woman, " if eth else ""
    eth_skin = f"{eth} facial features and exact natural reference complexion" if eth else "exact natural reference skin tone"
    keep_always = str(dna.get("keep_always") or "").strip()
    neck_clause = "" if "choker" in keep_always.lower() or "necklace" in keep_always.lower() else "bare neck, "
    motif_clause = f", explicitly preserving {keep_always}" if keep_always else ""
    nude_prompt = (
        f"Completely naked {eth_lead}bare skin head to toe, {neck_clause}bare shoulders, bare arms hanging relaxed straight down at her sides, "
        f"empty bare hands and bare fingers resting beside her hips, bare breasts, bare stomach, bare hips and bare legs, "
        f"sculpted as a {dna['body_desc']}, keeping her exact face, eyes, hair color, hairstyle, and {eth_skin}{motif_clause} "
        f"on flat #808080 neutral grey background. Clean dry matte bare skin."
    )
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": fineporn_unet, "weight_dtype": "default"}},
        "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": gen_v2, "strength_model": 1.0}},
        "3": {"class_type": "ModelAttentionBackend", "inputs": {"model": ["2", 0], "attention": "comfy kitchen attention"}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": _WAVE_KREA_CLIP, "type": "krea2", "device": "default"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": _WAVE_KREA_VAE}},
        "6": {"class_type": "LoadImage", "inputs": {"image": cut_inp}},
        "7": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["6", 0], "upscale_method": "lanczos", "megapixels": 1.0, "resolution_steps": 16}},
        "8": {"class_type": "VAEEncode", "inputs": {"pixels": ["7", 0], "vae": ["5", 0]}},
    }
    mod = _wave_maybe_compile(g, ["3", 0], "70", env, use_compile)
    g.update({
        "9": {"class_type": "Krea2EditModelPatch", "inputs": {"model": mod, "source_latent": ["8", 0], "ref_boost": 1.0, "ref_boost_a": 1.0, "fit_mode": "fit", "vae": ["5", 0], "source_image": ["7", 0], "target_latent": ["8", 0]}},
        "10": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": nude_prompt, "grounding_px": 768, "system_prompt": "", "image": ["7", 0]}},
        "11": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": "", "grounding_px": 768, "system_prompt": "", "image": ["7", 0]}},
        "12": {"class_type": "KSampler", "inputs": {"model": ["9", 0], "seed": random.randint(1, 2**31 - 1), "steps": 8, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "positive": ["10", 0], "negative": ["11", 0], "latent_image": ["8", 0], "denoise": 1.0}},
        "13": {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["5", 0]}},
        "14": {"class_type": "SaveImage", "inputs": {"images": ["13", 0], "filename_prefix": f"studio/_work/wave_nude_{slug}"}},
    })
    return g


async def _wave_build_cutouts(
    session: aiohttp.ClientSession, gpu_sem: asyncio.Semaphore, run: dict,
    base_inp: str, slug: str, dna: dict, env: dict, opts: dict, needs_nude: bool,
    ws: _WaveComfyWS | None = None
) -> tuple[str, str, dict | None, dict | None]:
    reuse = opts.get("reuse_cutouts", True) and not (opts.get("recast_ethnicity") and dna.get("recast_ethnicity"))
    want_neutral = opts.get("neutral_cutout", True)
    cut_inp = None
    nude_inp = None
    cut_out_ref = None
    nude_out_ref = None

    if opts.get("recast_ethnicity") and dna.get("recast_ethnicity"):
        await _wave_wait_if_paused(run)
        async with gpu_sem:
            recast_ref = _wave_first_image(await _wave_queue_and_wait(session, _wave_recast_ref_graph(base_inp, slug, dna, env), run, 200, ws=ws))
        if recast_ref:
            base_inp = await asyncio.to_thread(_wave_to_input_local, recast_ref)
            _wave_log(run, f"ETHNIC RE-CAST [REF] {dna['name']} -> {dna['ethnicity']}")

    if reuse:
        hit_cut, hit_nude = _wave_find_cached_cutouts(slug, want_neutral, needs_nude)
        if hit_cut:
            cut_out_ref = hit_cut
            cut_inp = await asyncio.to_thread(_wave_to_input_local, cut_out_ref)
        if hit_nude:
            nude_out_ref = hit_nude
            nude_inp = await asyncio.to_thread(_wave_to_input_local, nude_out_ref)

    if not cut_inp:
        await _wave_wait_if_paused(run)
        async with gpu_sem:
            cut_ref = _wave_first_image(await _wave_queue_and_wait(session, _wave_birefnet_graph(base_inp, slug), run, 180, ws=ws))
        if not cut_ref:
            raise RuntimeError("BiRefNet cutout returned no image")
        orig_cut_inp = await asyncio.to_thread(_wave_to_input_local, cut_ref)
        cut_out_ref = {"filename": cut_ref["filename"], "subfolder": cut_ref.get("subfolder", ""), "type": cut_ref.get("type", "output")}

        if want_neutral:
            await _wave_wait_if_paused(run)
            async with gpu_sem:
                neut_ref = _wave_first_image(await _wave_queue_and_wait(session, _wave_neutral_cutout_graph(orig_cut_inp, slug, dna, env), run, 200, ws=ws))
            if neut_ref:
                cut_inp = await asyncio.to_thread(_wave_to_input_local, neut_ref)
                cut_out_ref = {"filename": neut_ref["filename"], "subfolder": neut_ref.get("subfolder", ""), "type": neut_ref.get("type", "output")}
            else:
                cut_inp = orig_cut_inp
        else:
            cut_inp = orig_cut_inp

    if needs_nude and not nude_inp:
        await _wave_wait_if_paused(run)
        async with gpu_sem:
            nude_ref = _wave_first_image(await _wave_queue_and_wait(session, _wave_nude_cutout_graph(cut_inp, slug, dna, env), run, 200, ws=ws))
        if not nude_ref:
            raise RuntimeError("Nude cutout returned no image")
        nude_inp = await asyncio.to_thread(_wave_to_input_local, nude_ref)
        nude_out_ref = {"filename": nude_ref["filename"], "subfolder": nude_ref.get("subfolder", ""), "type": nude_ref.get("type", "output")}

    return cut_inp, (nude_inp or cut_inp), cut_out_ref, nude_out_ref


def _wave_shot_primary_unet(shot: dict, env: dict) -> str:
    mode = str(shot.get("mode") or "nude")
    recipe = str(shot.get("recipe") or "auto")
    if recipe == "auto":
        recipe = "nude_solo" if mode in ("nude", "cosplay_kink") else "sfw_snap"
    krea_unet = _wave_resolve_asset(_WAVE_KREA_UNET, env["unets"]) or _WAVE_KREA_UNET
    fineporn_unet = _wave_resolve_asset(_WAVE_FINEPORN_UNET, env["unets"]) or _wave_resolve_asset(_WAVE_DESIREX_UNET, env["unets"]) or krea_unet
    return krea_unet if (recipe in ("sfw_snap", "keyholder") or mode not in ("nude", "cosplay_kink")) else fineporn_unet


def _wave_expr_profile(shot: dict) -> dict | None:
    """Zero-red-face expression auto-mix matched per shot role:
      - rear_creampie_safe: ZERO Emotions_V1 in Pass 1 (12/12 zero owl-twist!), light emo 0.22 isolated to Pass 3 face crop
      - sfw_lively: lively natural smiles/smirks/winks on krea_ref selfies & lingerie (emo 0.25 P1 + 0.22 P3)
      - Var 2 (v2_eyesclosed): Eyes-Closed Moan on supine creampies, fingering/vibrator, missionary peak
      - Var 3 (v3_sultry): Sultry Wicked Stare (TheLook) on cuckold, keyholder, voyeur, cowgirl
      - Var 1 (v1_lipbite): Natural Lip-Bite / parted breathing lips on intimate POVs & solo candids
      - tongue_ecstasy: preserves open-mouth tongue-out expression on facial target/finish shots
    All profiles enforce natural even complexion matching the reference (zero sunburn/blush redness)."""
    mode = str(shot.get("mode") or "nude")
    recipe = str(shot.get("recipe") or "auto")
    if recipe == "auto":
        recipe = "nude_solo" if mode in ("nude", "cosplay_kink") else "sfw_snap"
    ftag = str(shot.get("ftag") or "").lower()
    tags = {str(t).strip().lower() for t in (shot.get("tags") or [])}
    is_rear = bool(shot.get("isRear"))

    if mode not in ("nude", "cosplay_kink") and recipe != "keyholder":
        if recipe == "sfw_snap":
            return {
                "key": "sfw_lively",
                "p1_loras": [("emo", 0.25)],
                "p3_loras": [("emo", 0.22)],
                "p3_denoise": 0.28,
                "p3_rb": 1.36,
                "trig": "Detailed Emotions and Expressions,",
                "p3_trig": "Detailed Emotions and Expressions,",
                "expr_lock": "lively natural expression matching this crop cleanly — playful warm smile, cheeky smirk, wink, or soft bedroom gaze — exact natural even skin tone matching the second picture cleanly",
            }
        return None

    if ("finish_" in ftag and ("cuckold" in ftag or "cuckold_pov" in tags)):
        if "bbc" in ftag or "bbc" in tags:
            # Style 2 · Open-Mouth Tongue-Out Craving (14/14 anatomy-verified: ZERO TheLook in Pass 1!)
            return {
                "key": "cuck_finish_craving",
                "p1_loras": [("emo", 0.32)],
                "p3_loras": [("emo", 0.34)],
                "p3_denoise": 0.23,
                "p3_rb": 1.26,
                "trig": "Detailed Emotions and Expressions,",
                "p3_trig": "Detailed Emotions and Expressions,",
                "expr_lock": "mouth clearly opened wide in needy pleasure with glossy tongue slightly extended catching cum drops, heavy-lidded glassy bedroom eyes gazing intensely at the camera, glistening white cum splashes preserved on her cheeks and lips, exact natural even skin tone matching the second picture cleanly",
            }
        # Style 1 · Wicked Cuckold Smirk (14/14 anatomy-verified: ZERO TheLook in Pass 1; TheLook isolated strictly inside Pass 3 SAM 3 face crop!)
        return {
            "key": "cuck_finish_smirk",
            "p1_loras": [("emo", 0.30)],
            "p3_loras": [("look", 0.34), ("emo", 0.24)],
            "p3_denoise": 0.25,
            "p3_rb": 1.28,
            "trig": "Detailed Emotions and Expressions,",
            "p3_trig": "LookDaal, Detailed Emotions and Expressions,",
            "expr_lock": "wicked confident teasing half-smirk with lips slightly parted and corners curved playfully upward, narrowed intense hooded bedroom eyes sparkling mischievously straight at the viewer, playful arched brow, glistening white cum splashes preserved on her cheeks and lips, exact natural even skin tone matching the second picture cleanly",
        }
    if "tongue" in ftag or "tongue_out" in tags or "facial_target" in tags:
        return {
            "key": "tongue_ecstasy",
            "p1_loras": [("emo", 0.38)],
            "p3_lora": ("emo", 0.25),
            "p3_denoise": 0.23,
            "p3_rb": 1.30,
            "trig": "Detailed Emotions and Expressions,",
            "expr_lock": "mouth opened wide with glossy tongue sticking out cleanly, heavy-lidded bedroom eyes, exact natural even complexion matching the second picture cleanly",
        }
    if (
        (is_rear or "doggy" in ftag or "doggy" in tags)
        and (recipe == "solo_creampie" or "creampie" in ftag or "creampie" in tags)
    ):
        # 12/12 owl-twist-free recipe: ZERO front-facing Emotions_V1 in Pass 1; isolate light emo strictly to Pass 3 face crop
        return {
            "key": "rear_creampie_safe",
            "p1_loras": [],
            "p3_loras": [("emo", 0.22)],
            "p3_denoise": 0.23,
            "p3_rb": 1.28,
            "trig": "",
            "p3_trig": "Detailed Emotions and Expressions,",
            "expr_lock": "soft heavy-lidded bedroom eyes glancing back over her shoulder with slightly parted lips, exact natural even skin tone matching the second picture cleanly",
        }
    if (
        recipe == "solo_creampie"
        or "eyes_closed_moan" in tags
        or "creampie" in ftag or "creampie" in tags
        or "fingering" in ftag or "fingering" in tags
        or (("vibrator" in ftag or "vibrator" in tags) and "lip_bite" not in tags and "playful_tease" not in tags)
        or "missionary" in ftag or "missionary" in tags
    ):
        return {
            "key": "v2_eyesclosed",
            "p1_loras": [("emo", 0.45)],
            "p3_lora": ("emo", 0.25),
            "p3_denoise": 0.23,
            "p3_rb": 1.30,
            "trig": "Detailed Emotions and Expressions,",
            "expr_lock": "eyes softly closed in peaceful pleasure, mouth parted open mid-moan showing upper teeth, relaxed brows, exact natural even skin tone matching the second picture cleanly",
        }
    if (
        recipe in ("cuck_clean", "pov_cowgirl", "keyholder")
        or "chastity" in ftag or "cuck_" in ftag or "cowgirl" in ftag
        or "findom_" in ftag or "strapon_" in ftag
        or "smug_dominant" in tags
        or ("cuckold_pov" in tags and "finish_" not in ftag)
    ):
        return {
            "key": "v3_sultry",
            "p1_loras": [("look", 0.35)] if recipe == "keyholder" else [("look", 0.46), ("emo", 0.22)],
            "p3_lora": ("look", 0.25),
            "p3_denoise": 0.26,
            "p3_rb": 1.34,
            "trig": "LookDaal," if recipe == "keyholder" else "LookDaal, Detailed Emotions and Expressions,",
            "expr_lock": "intense hooded bedroom eyes locked on camera, wicked teasing parted lips with subtle breathy smirk, exact natural even skin tone matching the second picture cleanly",
        }
    return {
        "key": "v1_lipbite",
        "p1_loras": [("emo", 0.30), ("look", 0.25)],
        "p3_lora": None,
        "p3_denoise": 0.27,
        "p3_rb": 1.36,
        "trig": "Detailed Emotions and Expressions, LookDaal,",
        "expr_lock": "softly parted breathing lips or biting lightly on her lower lip, relaxed heavy-lidded bedroom eyes, exact natural even skin tone matching the second picture cleanly",
    }


def _wave_build_shot_graph(
    ref_inp: str, shot: dict, resolved_prompt: str, dna: dict, env: dict,
    opts: dict, global_prefix: str, global_suffix: str, seed: int, prefix: str,
    use_compile: bool = False
) -> dict:
    mode = str(shot.get("mode") or "nude")
    recipe = str(shot.get("recipe") or "auto")
    is_rear = bool(shot.get("isRear"))
    ftag = str(shot.get("ftag") or "").lower()
    loras_map = env["loras"]
    unets_map = env["unets"]

    krea_unet = _wave_resolve_asset(_WAVE_KREA_UNET, unets_map) or _WAVE_KREA_UNET
    fineporn_unet = _wave_resolve_asset(_WAVE_FINEPORN_UNET, unets_map) or _wave_resolve_asset(_WAVE_DESIREX_UNET, unets_map) or krea_unet
    id_v2 = _wave_resolve_asset(_WAVE_ID_V2, loras_map) or _WAVE_ID_V2

    def add_lora(lst: list, key: str, weight: float):
        hit = _wave_resolve_asset(_WAVE_LORAS[key], loras_map)
        if hit and not any(x[0] == hit for x in lst):
            lst.append((hit, weight))

    p1_loras: list[tuple[str, float]] = []
    p2_loras: list[tuple[str, float]] = []
    expr = _wave_expr_profile(shot)

    if recipe == "auto":
        recipe = "nude_solo" if mode == "nude" else "sfw_snap"

    if recipe in ("sfw_snap", "keyholder") or mode not in ("nude", "cosplay_kink"):
        unet = krea_unet
        p2_unet = krea_unet
        # Relaxed ref_boost (1.26 on sfw_keep/lingerie vs old stiff 1.42) unlocks natural krea_ref poses without losing outfit/face lock
        rb = 1.28 if mode == "sfw_swap" else 1.26
        p2_den = 0.16 if mode not in ("nude", "cosplay_kink") else 0.14
        if recipe == "sfw_snap":
            add_lora(p1_loras, "snap_v2", 0.48)
            add_lora(p2_loras, "snap_v2", 0.30)
        if expr:
            for lk, lw in expr["p1_loras"]:
                add_lora(p1_loras, lk, lw)
    else:
        unet = fineporn_unet
        p2_unet = fineporn_unet
        rb = 1.24 if (expr and expr.get("p1_loras")) else 1.28
        if is_rear or "rev_cowgirl" in ftag or "doggy" in ftag or "naked_rear" in ftag:
            rb = min(rb, 1.04)
        p2_den = 0.14
        if (recipe == "pov_cowgirl" or ("cowgirl" in ftag and recipe == "pov")) and not is_rear and "rev_cowgirl" not in ftag:
            add_lora(p1_loras, "cowgirl", 0.82)
            add_lora(p1_loras, "nsfw_helper", 0.35)
            add_lora(p1_loras, "wet", 0.25)
        elif "rev_cowgirl" in ftag:
            add_lora(p1_loras, "snofs", 0.42)
            add_lora(p1_loras, "nsfw_helper", 0.30)
            add_lora(p1_loras, "wet", 0.25)
        elif recipe in ("pov", "pov_doggy"):
            add_lora(p1_loras, "snofs", 0.42 if is_rear else 0.36)
        elif recipe == "pov_cum":
            add_lora(p1_loras, "snofs", 0.36)
            add_lora(p1_loras, "cum", 0.55)
            add_lora(p1_loras, "wet", 0.35)
        elif recipe == "combo_c":
            # Lean cum matrix (1.20 base, ZERO TheLook in Pass 1 so total stays <= 1.52 with Emotions_V1 and standing-man anatomy never breaks)
            add_lora(p1_loras, "cum", 0.65)
            add_lora(p1_loras, "wet", 0.30)
            add_lora(p1_loras, "snofs", 0.25)
        elif recipe == "solo_creampie":
            add_lora(p1_loras, "cum", 0.55 if is_rear else 0.60)
            add_lora(p1_loras, "wet", 0.35 if is_rear else 0.40)
        elif recipe == "clean_target":
            add_lora(p1_loras, "look", 0.35)
            add_lora(p1_loras, "emo", 0.35)
        elif recipe == "cuck_clean":
            add_lora(p1_loras, "snofs", 0.38)
        else:  # nude_solo
            add_lora(p1_loras, "nude", 0.30)
            if "vibrator" in ftag or "fingering" in ftag or "wet" in ftag:
                add_lora(p1_loras, "wet", 0.30)
        if expr:
            for lk, lw in expr["p1_loras"]:
                add_lora(p1_loras, lk, lw)

    # CRITICAL: PAWGK2.2 ONLY on true rear/doggy shots — NEVER on front-facing poses (prevents front-boobs + rear-butt anatomies!)
    if is_rear and dna["pawg_weight"] > 0:
        add_lora(p1_loras, "pawg22", dna["pawg_weight"])

    bdesc = dna["body_desc"] if is_rear else dna["body_desc_front"]
    eth = str(dna.get("ethnicity") or "").strip()
    eth_woman = f"this exact {eth} adult woman" if eth else "this exact adult woman"
    keep_always = str(dna.get("keep_always") or "").strip()
    motif_clause = f", keeping {keep_always} clearly visible" if keep_always else ""
    if mode == "lingerie":
        dress_clause = f"dressed SOLELY in {dna['lingerie']} worn directly against her bare skin (bare shoulders, bare midriff, bare back, bare hands)"
    elif mode == "sfw_swap":
        dress_clause = "completely dressed in the full solid opaque garment described below covering her chest, torso, and hips cleanly against her bare shoulders and bare hands"
    elif mode == "sfw_keep":
        dress_clause = "dressed in her exact outfit from the reference picture"
    elif mode == "cosplay_kink":
        if is_rear or "rev_cowgirl" in ftag or "doggy" in ftag or "naked_rear" in ftag:
            dress_clause = (
                "photographed strictly from directly behind showing her back, shoulder blades, arched spine, "
                "and the back of her signature cosplay top with her lower skirt, shorts, or suit pulled down below her hips "
                "exposing her bare round buttocks and rear view, torso turned completely away from the camera with her head glancing naturally in three-quarter profile over one shoulder"
            )
        else:
            dress_clause = f"wearing {dna.get('costume_kink') or 'her signature outfit unzipped and pulled aside exposing bare breasts and bare wet pussy'} with bare hands"
    else:
        dress_clause = "completely naked bare skin with bare arms and bare hands" if "topless" not in ftag else "topless bare breasts as described with bare arms and bare hands"

    gp = (global_prefix or "").strip()
    gs = (global_suffix or "").strip()
    head = gp or "Crisp authentic candid modern iPhone 15 photograph filling the frame edge to edge"
    body_text = f"{resolved_prompt.strip()} {gs}".strip() if gs else resolved_prompt.strip()
    expr_trig = f"{expr['trig']} " if (expr and expr.get("trig") and expr["trig"].split(",")[0] not in body_text) else ""
    pen_clause = ""
    if recipe in ("pov", "pov_cowgirl", "pov_doggy", "cuck_clean") and not any(k in ftag for k in ("oral", "titjob", "footjob", "spank", "keyholder", "spit")):
        pen_clause = " Deep unobstructed internal penetration with her hips and groin completely bare so his thick straight erect cock visibly enters straight inside her stretched wet pussy/ass cleanly (natural two-person body geometry)."
    wrapped = (
        f"{expr_trig}{head} of {eth_woman} from the reference picture, "
        f"keeping her exact face, eyes, makeup, {dna['hair']}, exact natural even skin tone{motif_clause}, and sculpted as a {bdesc}, {dress_clause}: {body_text}{pen_clause} "
        f"Calm low-noise background, accurate neutral room white balance, natural unretouched matte skin pores matching her reference complexion, natural bare hands and anatomy. Everyone is an adult."
    )

    g: dict = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": id_v2, "strength_model": 1.0}},
    }
    prev = ["2", 0]
    nid = 30
    for ln, ls in p1_loras:
        g[str(nid)] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": prev, "lora_name": ln, "strength_model": ls}}
        prev = [str(nid), 0]
        nid += 1
    g.update({
        "3": {"class_type": "ModelAttentionBackend", "inputs": {"model": prev, "attention": "comfy kitchen attention"}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": _WAVE_KREA_CLIP, "type": "krea2", "device": "default"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": _WAVE_KREA_VAE}},
        "6": {"class_type": "LoadImage", "inputs": {"image": ref_inp}},
        "7": {"class_type": "EmptyImage", "inputs": {"width": 832, "height": 1216, "batch_size": 1, "color": 16777215}},
        "8": {"class_type": "VAEEncode", "inputs": {"pixels": ["7", 0], "vae": ["5", 0]}},
        "9": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["6", 0], "upscale_method": "lanczos", "megapixels": 0.75, "resolution_steps": 16}},
        "10": {"class_type": "VAEEncode", "inputs": {"pixels": ["9", 0], "vae": ["5", 0]}},
    })
    p1_mod = _wave_maybe_compile(g, ["3", 0], "70", env, use_compile)
    g.update({
        "11": {"class_type": "Krea2EditModelPatch", "inputs": {"model": p1_mod, "source_latent": ["8", 0], "ref_boost": rb, "ref_boost_a": 1.0, "fit_mode": "fit", "vae": ["5", 0], "source_image": ["7", 0], "target_latent": ["8", 0], "source_latent_b": ["10", 0], "source_image_b": ["9", 0], "ref_position": "beside (right of target)", "ref_position_a": "aligned (trained)"}},
        "12": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": wrapped, "grounding_px": 768, "system_prompt": "", "image": ["7", 0], "image_b": ["9", 0]}},
        "13": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": "", "grounding_px": 768, "system_prompt": "", "image": ["7", 0], "image_b": ["9", 0]}},
        "14": {"class_type": "KSampler", "inputs": {"model": ["11", 0], "seed": seed, "steps": 8, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "positive": ["12", 0], "negative": ["13", 0], "latent_image": ["8", 0], "denoise": 1.0}},
        "15": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["5", 0]}},
    })
    if opts.get("body_polish", True):
        g["16"] = {"class_type": "ImageScaleBy", "inputs": {"image": ["15", 0], "upscale_method": "lanczos", "scale_by": 1.4}}
        g["17"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["16", 0], "vae": ["5", 0]}}
        if p2_unet == unet:
            p2 = ["1", 0]
        else:
            g["18"] = {"class_type": "UNETLoader", "inputs": {"unet_name": p2_unet, "weight_dtype": "default"}}
            p2 = ["18", 0]
        nid2 = 50
        for ln, ls in p2_loras:
            g[str(nid2)] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": p2, "lora_name": ln, "strength_model": ls}}
            p2 = [str(nid2), 0]
            nid2 += 1
        g["19"] = {"class_type": "ModelAttentionBackend", "inputs": {"model": p2, "attention": "comfy kitchen attention"}}
        p2_mod = _wave_maybe_compile(g, ["19", 0], "71", env, use_compile)
        g.update({
            "20": {"class_type": "CLIPTextEncode", "inputs": {"text": f"Crisp unedited modern iPhone 15 candid photo: {body_text} Accurate natural color balance, realistic dry matte skin pores, natural anatomy.", "clip": ["4", 0]}},
            "21": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["20", 0]}},
            "22": {"class_type": "KSampler", "inputs": {"model": p2_mod, "seed": seed + 7, "steps": 4, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "positive": ["20", 0], "negative": ["21", 0], "latent_image": ["17", 0], "denoise": p2_den}},
            "23": {"class_type": "VAEDecode", "inputs": {"samples": ["22", 0], "vae": ["5", 0]}},
            "24": {"class_type": "SaveImage", "inputs": {"images": ["23", 0], "filename_prefix": prefix}},
        })
    else:
        g["24"] = {"class_type": "SaveImage", "inputs": {"images": ["15", 0], "filename_prefix": prefix}}
    return g


# ------------------------------------------------------------------ Anime Wave Engine (Anima 2B + NoobAI/Illustrious)
def _wave_resolve_engine(run: dict, opts: dict, chars_meta: list[dict] | None = None) -> str:
    """Resolve effective Wave engine: 'krea2' (default) | 'anima' | 'noob'."""
    req_eng = str(opts.get("engine") or "auto").strip().lower()
    if req_eng in ("krea2", "anima", "noob"):
        return req_eng
    wid = str(run.get("wave_id") or "").lower()
    if wid.startswith("anime_"):
        return "anima"
    if any(str(s.get("recipe") or "").lower().startswith("anime_") for s in (run.get("shots") or [])):
        return "anima"
    if chars_meta and all(str(c.get("style") or "").lower() == "anime" for c in chars_meta if isinstance(c, dict)):
        return "anima"
    return "krea2"


def _wave_resolve_anime_checkpoint(engine: str, opts: dict, env: dict) -> str:
    """Pick best installed checkpoint/UNET for Anima or NoobAI/Illustrious."""
    pref = str(opts.get("anime_checkpoint") or "auto").strip()
    low_pref = pref.lower()
    if engine == "noob":
        ckpts = env.get("checkpoints") or {}
        if pref and low_pref != "auto":
            if low_pref == "unholy":
                hit = _wave_resolve_asset(_WAVE_NOOB_UNHOLY_CKPT, ckpts)
                if hit:
                    return hit
            elif low_pref in ("noob", "noobai"):
                hit = _wave_resolve_asset(_WAVE_NOOB_CKPT, ckpts)
                if hit:
                    return hit
            hit = _wave_resolve_asset(pref, ckpts)
            if hit:
                return hit
        for cand in (_WAVE_NOOB_UNHOLY_CKPT, _WAVE_NOOB_CKPT):
            hit = _wave_resolve_asset(cand, ckpts)
            if hit:
                return hit
        for k, v in ckpts.items():
            if any(w in k for w in ("noob", "illustrious", "unholy", "wai")):
                return v
        return _WAVE_NOOB_CKPT

    # engine == "anima"
    unets = env.get("unets") or {}
    alias_map = {
        "hoseki": _WAVE_ANIMA_HOSEKI_UNET,
        "janima": _WAVE_ANIMA_JANIMA_UNET,
        "unholy": _WAVE_ANIMA_UNHOLY_UNET,
        "base": _WAVE_ANIMA_BASE_UNET,
    }
    if pref and low_pref != "auto":
        target = alias_map.get(low_pref, pref)
        hit = _wave_resolve_asset(target, unets)
        if hit:
            return hit
        for k, v in unets.items():
            if low_pref in k:
                return v
    for cand in (_WAVE_ANIMA_HOSEKI_UNET, _WAVE_ANIMA_JANIMA_UNET, _WAVE_ANIMA_UNHOLY_UNET, _WAVE_ANIMA_BASE_UNET):
        hit = _wave_resolve_asset(cand, unets)
        if hit:
            return hit
    for k, v in unets.items():
        if "anima" in k or "hoseki" in k or "janima" in k:
            return v
    return _WAVE_ANIMA_BASE_UNET


def _wave_resolve_anime_upscaler(env: dict) -> str | None:
    ups = env.get("upscalers") or {}
    for cand in _WAVE_ANIME_UPSCALERS:
        hit = _wave_resolve_asset(cand, ups)
        if hit:
            return hit
    for k, v in ups.items():
        if any(w in k for w in ("animesharp", "anime_6b", "anime6b", "illustrationjanai", "janai")):
            return v
    return None


def _wave_char_anime_loras(c: dict, engine: str, env: dict, opts: dict) -> tuple[list[tuple[str, float]], list[str]]:
    """Resolve character's installed anime LoRAs & clean trigger words (skipping Krea/cross-arch & bogus 'needed'/'required' triggers)."""
    if opts.get("anime_use_char_loras", True) is False:
        return [], []
    installed = env.get("loras") or {}
    loras_out: list[tuple[str, float]] = []
    triggers: list[str] = []
    seen_files: set[str] = set()
    seen_trigs: set[str] = set()
    for item in (c.get("loras") or []):
        if not isinstance(item, dict) or item.get("off"):
            continue
        raw_name = str(item.get("name") or "").strip()
        try:
            strength = float(item.get("strength", 0.0))
        except (TypeError, ValueError):
            continue
        if not raw_name or abs(strength) < 0.01:
            continue
        low = raw_name.lower()
        if _WAVE_KREA_LORA_EXCLUDE_RE.search(low):
            continue
        if engine == "noob" and (
            os.path.basename(low) in _WAVE_ANIME_PRIORITY_LORAS
            or any(w in low for w in ("anima", "base10", "rendering_detailer", "pov_slider", "goosing", "nyanyastyle", "niji_semi_realism", "ningenmame", "f1f_v1", "tanjiu", "olgadiscordia-anima"))
        ):
            continue
        if engine == "anima" and any(w in low for w in ("_il.", "-il-", "_il_", "illustrious", "noobai", "pony", "sdxl")):
            continue
        hit = _wave_resolve_asset(raw_name, installed)
        if not hit or hit in seen_files:
            continue
        seen_files.add(hit)
        # Keep individual strength within safe bounds so stacked character sliders never fry lineart
        loras_out.append((hit, round(max(-2.0, min(1.8, strength)), 3)))
        if not item.get("noAuto") and item.get("trigger"):
            first_tok = next((x.strip() for x in re.split(r"[,\n]+", str(item["trigger"])) if x.strip()), "")
            ft_low = first_tok.lower().strip(" .")
            if first_tok and ft_low not in _WAVE_BOGUS_TRIGGERS and len(first_tok) <= 40 and ft_low not in seen_trigs:
                seen_trigs.add(ft_low)
                triggers.append(first_tok)
    return loras_out, triggers


def _wave_anime_negative(shot: dict) -> str:
    """Rating-aware & pose-aware Danbooru negative prompt (blocks censorship, minors, SFW nipple slips, and rear owl-twists)."""
    base = (
        "worst quality, low quality, normal quality, score_1, score_2, score_3, jpeg artifacts, blurry, "
        "bad anatomy, bad hands, extra digits, fewer digits, missing fingers, extra limbs, fused fingers, "
        "deformed face, deformed eyes, watermark, signature, artist name, text, "
        "censored, mosaic censoring, bar censor, sepia, 3d, photorealistic, "
        "loli, child, teen, underage, school uniform, chibi"
    )
    mode = str(shot.get("mode") or "nude").lower()
    rating = str(shot.get("rating") or shot.get("setRating") or "explicit").lower()
    ftag = str(shot.get("ftag") or "").lower()
    tags = {str(t).strip().lower() for t in (shot.get("tags") or [])}
    is_rear = bool(shot.get("isRear"))
    extra: list[str] = []
    if rating == "sfw" or mode in ("sfw_keep", "sfw_swap"):
        extra.append("nude, naked, nipples, areola, pussy, explicit, nsfw, topless, see-through, sex, cum")
    if is_rear or "doggy" in ftag or "doggy" in tags:
        extra.append("breasts facing camera, front view torso, front view chest, twisted torso")
    if "feet" in tags or "feet" in ftag or "foot" in ftag:
        extra.append("bad feet, extra toes, fused toes, missing toes, deformed feet")
    set_key = str(shot.get("setKey") or "").lower()
    if any(k in ftag or k in set_key for k in ("bondage", "rough", "spank")):
        extra.append("crying, tears, scared, distressed, bruise, bruises, blood, injury, wound, nonconsensual")
    return ", ".join([base, *extra])


def _wave_anime_positive(
    shot: dict,
    resolved_prompt: str,
    dna: dict,
    char_triggers: list[str],
    global_prefix: str = "",
    global_suffix: str = "",
) -> str:
    """Assemble clean top-creator Danbooru positive tags (rating-locked, adult-locked, deduplicated)."""
    mode = str(shot.get("mode") or "nude").lower()
    rating = str(shot.get("rating") or shot.get("setRating") or "explicit").lower()
    body = resolved_prompt.strip()
    body_low = body.lower()

    if rating == "sfw" or mode in ("sfw_keep", "sfw_swap"):
        rating_tags = "safe"
    elif rating == "suggestive" or mode == "lingerie":
        rating_tags = "questionable"
    else:
        rating_tags = "explicit, uncensored, no mosaic"

    has_partner = bool(re.search(r"\b(?:1boy|2boys|hetero|dark-skinned male|fair-skinned male|headless male)\b", body_low))
    subj = "1girl, mature female, adult woman" if has_partner else "1girl, solo, mature female, adult woman"
    qual = "masterpiece, best quality, very aesthetic, absurdres, highres, newest, score_9, score_8"

    parts: list[str] = []
    gp = (global_prefix or "").strip()
    if gp:
        parts.append(gp)
    if "masterpiece" not in body_low and "masterpiece" not in gp.lower():
        parts.append(qual)
    parts.append(rating_tags)
    for t in char_triggers:
        if t.lower() not in body_low:
            parts.append(t)
    parts.append(subj)
    adna = str(dna.get("anime_dna") or "").strip()
    if adna and adna.lower()[:28] not in body_low:
        parts.append(adna)
    akeep = str(dna.get("anime_keep") or "").strip()
    if akeep and akeep.lower()[:20] not in body_low:
        parts.append(akeep)
    if body:
        parts.append(body)
    gs = (global_suffix or "").strip()
    if gs:
        parts.append(gs)
    # Collapse duplicate commas / whitespace cleanly
    joined = ", ".join(p.strip(" ,") for p in parts if p and p.strip(" ,"))
    return re.sub(r",\s*,+", ", ", joined).strip(" ,")


def _wave_anime_sampler_cfg(engine: str, ckpt_name: str, opts: dict) -> tuple[int, float, str, str]:
    steps_ov = int(opts.get("anime_steps") or 0)
    if steps_ov > 0:
        steps = max(12, min(40, steps_ov))
    elif engine == "anima":
        steps = 20 if "hoseki" in ckpt_name.lower() else 22
    else:
        steps = 24
    cfg_ov = float(opts.get("anime_cfg") or 0.0)
    cfg = max(2.0, min(8.0, cfg_ov)) if cfg_ov > 0 else (4.0 if engine == "anima" else 4.5)
    # Live RTX 5090 visual QA: Anima 2B is Cosmos Flow-Matching -> er_sde/simple is razor-sharp & 8.6s/shot;
    # karras distorts RF sigmas into orange haze. NoobAI-XL is SDXL -> euler_ancestral/karras is native.
    default_samp = "er_sde" if engine == "anima" else "euler_a"
    samp_opt = str(opts.get("anime_sampler") or default_samp).strip().lower()
    if samp_opt in ("er_sde", "ersde"):
        return steps, cfg, "er_sde", "simple"
    return steps, cfg, "euler_ancestral", "karras"


def _wave_anime_use_fp8(engine: str, ckpt_name: str, opts: dict) -> bool:
    # Live RTX 5090 visual QA: dynamic fp8_e4m3fn casting fries BF16 Anima 2B UNETs into orange scribble noise.
    # Default OFF (pure lossless BF16 + Comfy Kitchen INT8 attention = 8.6s/shot with zero quality loss).
    if engine != "anima" or not opts.get("anime_fp8", False):
        return False
    low = ckpt_name.lower()
    return not any(w in low for w in ("fp8", "int8", "nf4", "gguf", "q4", "q5", "q8"))


def _wave_build_anime_shot_graph(
    engine: str,
    ckpt_name: str,
    char_loras: list[tuple[str, float]],
    positive: str,
    negative: str,
    shot: dict,
    env: dict,
    opts: dict,
    seed: int,
    prefix: str,
    *,
    ref_inp: str | None = None,
    use_compile: bool = False,
    use_fast_attn: bool = True,
) -> dict:
    """Build single-graph 2-pass Anime pipeline: 832x1216 -> 1.5x Neural 4x-AnimeSharp Hi-Res Fix (1248x1824)."""
    steps, cfg, sampler, scheduler = _wave_anime_sampler_cfg(engine, ckpt_name, opts)
    g: dict = {}

    if engine == "noob":
        g["1"] = {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt_name}}
        model: list = ["1", 0]
        clip: list = ["1", 1]
        vae: list = ["1", 2]
    else:
        wdtype = "fp8_e4m3fn" if _wave_anime_use_fp8(engine, ckpt_name, opts) else "default"
        g["1"] = {"class_type": "UNETLoader", "inputs": {"unet_name": ckpt_name, "weight_dtype": wdtype}}
        g["2"] = {"class_type": "CLIPLoader", "inputs": {"clip_name": _WAVE_ANIMA_CLIP, "type": "stable_diffusion", "device": "default"}}
        g["3"] = {"class_type": "VAELoader", "inputs": {"vae_name": _WAVE_ANIMA_VAE}}
        model = ["1", 0]
        clip = ["2", 0]
        vae = ["3", 0]

    nid = 30
    for ln, ls in char_loras:
        g[str(nid)] = {"class_type": "LoraLoader", "inputs": {"model": model, "clip": clip, "lora_name": ln, "strength_model": ls, "strength_clip": ls}}
        model = [str(nid), 0]
        clip = [str(nid), 1]
        nid += 1

    # Optional IP-Adapter Plus for NoobAI / Illustrious when front picture & IP-Adapter models are present
    if engine == "noob" and ref_inp and opts.get("noob_ipadapter", True):
        ip_file = _wave_resolve_asset(_WAVE_IPADAPTER_SDXL, env.get("ipadapters") or {})
        cv_file = _wave_resolve_asset(_WAVE_CLIP_VISION_H, env.get("clip_visions") or {})
        if ip_file and cv_file:
            mode = str(shot.get("mode") or "nude").lower()
            ip_w = 0.55 if mode in ("sfw_keep", "cosplay_kink") else 0.42
            g["60"] = {"class_type": "IPAdapterModelLoader", "inputs": {"ipadapter_file": ip_file}}
            g["61"] = {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": cv_file}}
            g["62"] = {"class_type": "LoadImage", "inputs": {"image": ref_inp}}
            g["63"] = {
                "class_type": "IPAdapterAdvanced",
                "inputs": {
                    "model": model,
                    "ipadapter": ["60", 0],
                    "image": ["62", 0],
                    "clip_vision": ["61", 0],
                    "weight": ip_w,
                    "weight_type": "linear",
                    "combine_embeds": "concat",
                    "start_at": 0.0,
                    "end_at": 0.78,
                    "embeds_scaling": "V only",
                },
            }
            model = ["63", 0]

    if engine == "anima" and use_fast_attn and env.get("has_fast_attn"):
        g["4"] = {"class_type": "ModelAttentionBackend", "inputs": {"model": model, "attention": "comfy kitchen attention"}}
        model = ["4", 0]

    model = _wave_maybe_compile(g, model, "70", env, use_compile)

    g.update({
        "10": {"class_type": "CLIPTextEncode", "inputs": {"text": positive, "clip": clip}},
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": clip}},
        "12": {"class_type": "EmptyLatentImage", "inputs": {"width": 832, "height": 1216, "batch_size": 1}},
        "13": {
            "class_type": "KSampler",
            "inputs": {
                "model": model,
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": sampler,
                "scheduler": scheduler,
                "positive": ["10", 0],
                "negative": ["11", 0],
                "latent_image": ["12", 0],
                "denoise": 1.0,
            },
        },
        "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": vae}},
    })

    want_hires = bool(opts.get("anime_hires", opts.get("body_polish", True)))
    if want_hires:
        upscaler = _wave_resolve_anime_upscaler(env)
        if upscaler:
            g["15"] = {"class_type": "UpscaleModelLoader", "inputs": {"model_name": upscaler}}
            g["16"] = {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["15", 0], "image": ["14", 0]}}
            g["17"] = {"class_type": "ImageScale", "inputs": {"image": ["16", 0], "upscale_method": "lanczos", "width": 1248, "height": 1824, "crop": "disabled"}}
            hires_den = 0.36
        else:
            g["17"] = {"class_type": "ImageScale", "inputs": {"image": ["14", 0], "upscale_method": "lanczos", "width": 1248, "height": 1824, "crop": "disabled"}}
            hires_den = 0.38
        g.update({
            "18": {"class_type": "VAEEncode", "inputs": {"pixels": ["17", 0], "vae": vae}},
            "19": {
                "class_type": "KSampler",
                "inputs": {
                    "model": model,
                    "seed": seed + 7,
                    "steps": 8,
                    "cfg": cfg,
                    "sampler_name": sampler,
                    "scheduler": scheduler,
                    "positive": ["10", 0],
                    "negative": ["11", 0],
                    "latent_image": ["18", 0],
                    "denoise": hires_den,
                },
            },
            "20": {"class_type": "VAEDecode", "inputs": {"samples": ["19", 0], "vae": vae}},
            "24": {"class_type": "SaveImage", "inputs": {"images": ["20", 0], "filename_prefix": prefix}},
        })
    else:
        g["24"] = {"class_type": "SaveImage", "inputs": {"images": ["14", 0], "filename_prefix": prefix}}
    return g


def _wave_build_anime_face_graph(
    img_inp: str,
    W: int,
    H: int,
    box: dict,
    engine: str,
    ckpt_name: str,
    char_loras: list[tuple[str, float]],
    positive: str,
    negative: str,
    env: dict,
    opts: dict,
    seed: int,
    prefix: str,
    *,
    use_compile: bool = False,
    use_fast_attn: bool = True,
) -> dict:
    """Conditional Anime FaceDetailer crop pass (768x768, 10 steps, denoise=0.32) — only invoked for distant faces < 180px."""
    _, cfg, sampler, scheduler = _wave_anime_sampler_cfg(engine, ckpt_name, opts)
    r = _wave_face_window(box, W, H, 2.2)
    f = max(8, int(round(min(r["width"], r["height"]) * 0.14)))
    g: dict = {}
    if engine == "noob":
        g["1"] = {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt_name}}
        model: list = ["1", 0]
        clip: list = ["1", 1]
        vae: list = ["1", 2]
    else:
        wdtype = "fp8_e4m3fn" if _wave_anime_use_fp8(engine, ckpt_name, opts) else "default"
        g["1"] = {"class_type": "UNETLoader", "inputs": {"unet_name": ckpt_name, "weight_dtype": wdtype}}
        g["2"] = {"class_type": "CLIPLoader", "inputs": {"clip_name": _WAVE_ANIMA_CLIP, "type": "stable_diffusion", "device": "default"}}
        g["3"] = {"class_type": "VAELoader", "inputs": {"vae_name": _WAVE_ANIMA_VAE}}
        model = ["1", 0]
        clip = ["2", 0]
        vae = ["3", 0]

    nid = 30
    for ln, ls in char_loras:
        g[str(nid)] = {"class_type": "LoraLoader", "inputs": {"model": model, "clip": clip, "lora_name": ln, "strength_model": ls, "strength_clip": ls}}
        model = [str(nid), 0]
        clip = [str(nid), 1]
        nid += 1

    if engine == "anima" and use_fast_attn and env.get("has_fast_attn"):
        g["4"] = {"class_type": "ModelAttentionBackend", "inputs": {"model": model, "attention": "comfy kitchen attention"}}
        model = ["4", 0]

    model = _wave_maybe_compile(g, model, "70", env, use_compile)

    face_pos = f"close-up portrait, detailed eyes, detailed face, {positive}"
    g.update({
        "6": {"class_type": "LoadImage", "inputs": {"image": img_inp}},
        "8": {"class_type": "ImageCrop", "inputs": {"image": ["6", 0], "width": r["width"], "height": r["height"], "x": r["x"], "y": r["y"]}},
        "9": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["8", 0], "upscale_method": "lanczos", "megapixels": 0.5625, "resolution_steps": 16}},
        "10": {"class_type": "VAEEncode", "inputs": {"pixels": ["9", 0], "vae": vae}},
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": face_pos, "clip": clip}},
        "12": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": clip}},
        "13": {
            "class_type": "KSampler",
            "inputs": {
                "model": model,
                "seed": seed + 19,
                "steps": 10,
                "cfg": cfg,
                "sampler_name": sampler,
                "scheduler": scheduler,
                "positive": ["11", 0],
                "negative": ["12", 0],
                "latent_image": ["10", 0],
                "denoise": 0.32,
            },
        },
        "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": vae}},
        "15": {"class_type": "ImageScale", "inputs": {"image": ["14", 0], "upscale_method": "lanczos", "width": r["width"], "height": r["height"], "crop": "disabled"}},
        "16": {"class_type": "SolidMask", "inputs": {"value": 1.0, "width": r["width"], "height": r["height"]}},
        "17": {"class_type": "FeatherMask", "inputs": {"mask": ["16", 0], "left": f, "top": f, "right": f, "bottom": f}},
        "18": {"class_type": "ImageCompositeMasked", "inputs": {"destination": ["6", 0], "source": ["15", 0], "x": r["x"], "y": r["y"], "resize_source": False, "mask": ["17", 0]}},
        "22": {"class_type": "SaveImage", "inputs": {"images": ["18", 0], "filename_prefix": prefix}},
    })
    return g


async def _wave_sam3_detect_one(
    session: aiohttp.ClientSession, run: dict, shot_ref: dict, ws: _WaveComfyWS | None = None, query: str = "woman face"
) -> tuple[str, int, int, list[dict]]:
    img_inp = await asyncio.to_thread(_wave_to_input_local, shot_ref)
    src_path = safe_join(folder(shot_ref.get("type", "output")), shot_ref.get("subfolder", ""), shot_ref["filename"])
    def _dim():
        from PIL import Image  # noqa: PLC0415
        with Image.open(src_path) as im:
            return im.size
    W, H = await asyncio.to_thread(_dim)
    find_g = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": _WAVE_SAM3_CKPT}},
        "2": {"class_type": "LoadImage", "inputs": {"image": img_inp}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": query, "clip": ["1", 1]}},
        "4": {"class_type": "SAM3_Detect", "inputs": {"model": ["1", 0], "image": ["2", 0], "conditioning": ["3", 0], "threshold": 0.35, "refine_iterations": 1, "individual_masks": False}},
        "5": {"class_type": "PreviewAny", "inputs": {"source": ["4", 1]}},
    }
    boxes = [b for b in _wave_parse_boxes(_wave_first_text(await _wave_queue_and_wait(session, find_g, run, 90, ws=ws))) if b["score"] >= 0.35]
    return img_inp, W, H, boxes


def _wave_build_sam3_edit_graph(
    img_inp: str, W: int, H: int, box: dict, face_ref_inp: str, env: dict, seed: int, prefix: str,
    use_compile: bool = False, expr: dict | None = None
) -> dict:
    r = _wave_face_window(box, W, H, 2.1)
    f = max(8, int(round(min(r["width"], r["height"]) * 0.12)))
    krea_unet = _wave_resolve_asset(_WAVE_KREA_UNET, env["unets"]) or _WAVE_KREA_UNET
    id_v2 = _wave_resolve_asset(_WAVE_ID_V2, env["loras"]) or _WAVE_ID_V2
    if expr:
        p3_trig = expr.get("p3_trig") or expr["trig"]
        inst = (
            f"{p3_trig} crisp modern iPhone close-up crop of this exact woman's face from the second picture: "
            f"lock her exact bone structure, eyes, nose, eyebrows, makeup, hair, and exact natural even complexion from the second picture "
            f"while preserving this crop's expression — {expr['expr_lock']}, accurate neutral room lighting, clean unretouched natural skin."
        )
        rb_use = float(expr["p3_rb"])
        den_use = float(expr["p3_denoise"])
    else:
        inst = (
            "Crisp modern iPhone close-up crop of this exact woman's face from the second picture: exact face shape, eyes, eyebrows, eyeliner, nose, lips, "
            "clean natural unretouched matte skin, accurate room lighting. Preserve this crop's exact expression, head angle, gaze, and hair."
        )
        rb_use = 1.48
        den_use = 0.36
    eg = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": krea_unet, "weight_dtype": "default"}},
        "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": id_v2, "strength_model": 1.0}},
    }
    mnode = ["2", 0]
    p3_list = list(expr.get("p3_loras") or []) if expr else []
    if expr and expr.get("p3_lora") and not p3_list:
        p3_list = [expr["p3_lora"]]
    p3_nid = 30
    for lk, lw in p3_list:
        hit = _wave_resolve_asset(_WAVE_LORAS[lk], env["loras"])
        if hit:
            eg[str(p3_nid)] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": mnode, "lora_name": hit, "strength_model": lw}}
            mnode = [str(p3_nid), 0]
            p3_nid += 1
    eg.update({
        "3": {"class_type": "ModelAttentionBackend", "inputs": {"model": mnode, "attention": "comfy kitchen attention"}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": _WAVE_KREA_CLIP, "type": "krea2", "device": "default"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": _WAVE_KREA_VAE}},
        "6": {"class_type": "LoadImage", "inputs": {"image": img_inp}},
        "7": {"class_type": "LoadImage", "inputs": {"image": face_ref_inp}},
        "8": {"class_type": "ImageCrop", "inputs": {"image": ["6", 0], "width": r["width"], "height": r["height"], "x": r["x"], "y": r["y"]}},
        # 768x768 (0.5625 MP) keeping all 6 steps: 1.92x faster Pass 3 (15.5s -> 8.1s) with 1:1 lossless face fidelity (2.5-3.5x supersampled)
        "9": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["8", 0], "upscale_method": "lanczos", "megapixels": 0.5625, "resolution_steps": 16}},
        "10": {"class_type": "VAEEncode", "inputs": {"pixels": ["9", 0], "vae": ["5", 0]}},
        "11": {"class_type": "ImageScaleToTotalPixels", "inputs": {"image": ["7", 0], "upscale_method": "lanczos", "megapixels": 0.5625, "resolution_steps": 16}},
        "12": {"class_type": "VAEEncode", "inputs": {"pixels": ["11", 0], "vae": ["5", 0]}},
    })
    mod = _wave_maybe_compile(eg, ["3", 0], "70", env, use_compile)
    eg.update({
        "13": {"class_type": "Krea2EditModelPatch", "inputs": {"model": mod, "source_latent": ["10", 0], "ref_boost": rb_use, "ref_boost_a": 1.0, "fit_mode": "fit", "vae": ["5", 0], "source_image": ["9", 0], "target_latent": ["10", 0], "source_latent_b": ["12", 0], "source_image_b": ["11", 0]}},
        "14": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": inst, "grounding_px": 768, "system_prompt": "", "image": ["9", 0], "image_b": ["11", 0]}},
        "15": {"class_type": "Krea2EditGroundedEncode", "inputs": {"clip": ["4", 0], "prompt": "", "grounding_px": 768, "system_prompt": "", "image": ["9", 0], "image_b": ["11", 0]}},
        "16": {"class_type": "KSampler", "inputs": {"model": ["13", 0], "seed": seed + 19, "steps": 6, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "positive": ["14", 0], "negative": ["15", 0], "latent_image": ["10", 0], "denoise": den_use}},
        "17": {"class_type": "VAEDecode", "inputs": {"samples": ["16", 0], "vae": ["5", 0]}},
        "18": {"class_type": "ImageScale", "inputs": {"image": ["17", 0], "upscale_method": "lanczos", "width": r["width"], "height": r["height"], "crop": "disabled"}},
        "19": {"class_type": "SolidMask", "inputs": {"value": 1.0, "width": r["width"], "height": r["height"]}},
        "20": {"class_type": "FeatherMask", "inputs": {"mask": ["19", 0], "left": f, "top": f, "right": f, "bottom": f}},
        "21": {"class_type": "ImageCompositeMasked", "inputs": {"destination": ["6", 0], "source": ["18", 0], "x": r["x"], "y": r["y"], "resize_source": False, "mask": ["20", 0]}},
        "22": {"class_type": "SaveImage", "inputs": {"images": ["21", 0], "filename_prefix": prefix}},
    })
    return eg


async def _wave_sam3_face_lock(
    session: aiohttp.ClientSession, run: dict, shot_ref: dict, face_ref_inp: str, env: dict, seed: int, prefix: str,
    ws: _WaveComfyWS | None = None, use_compile: bool = False, expr: dict | None = None
) -> dict:
    img_inp, W, H, boxes = await _wave_sam3_detect_one(session, run, shot_ref, ws=ws)
    if not boxes:
        return shot_ref
    eg = _wave_build_sam3_edit_graph(img_inp, W, H, boxes[0], face_ref_inp, env, seed, prefix, use_compile=use_compile, expr=expr)
    return _wave_first_image(await _wave_queue_and_wait(session, eg, run, 160, ws=ws)) or shot_ref


async def _wave_tag_catalog(char_id: str, disp: str, ref: dict, label: str, prompt: str) -> None:
    _, meta_lock = _wave_locks()
    async with meta_lock:
        meta = _state_json("catalog_meta", {}) or {}
        k = f"{ref.get('subfolder', '')}/{ref['filename']}"
        meta[k] = {"label": label[:200], "prompt": prompt[:800], "tab": "batch", "character": disp[:120], "project": char_id[:80], "at": int(time.time())}
        _state_write("catalog_meta", meta)
        _CAT["at"] = 0.0


async def _wave_update_char_sets(char_id: str, by_set: dict, replace_existing: bool = True) -> None:
    char_lock, _ = _wave_locks()
    async with char_lock:
        try:
            chars = json.load(open(CHAR_FILE))
        except (OSError, ValueError):
            return
        changed = False
        for c in chars:
            if isinstance(c, dict) and c.get("id") == char_id:
                site = c.setdefault("site", {})
                rkeys = {k.lower() for k in by_set.keys()}
                existing = [s for s in (site.get("sets") or []) if isinstance(s, dict)]
                if replace_existing:
                    sets = [s for s in existing if str(s.get("set_key") or "").lower() not in rkeys]
                else:
                    sets = list(existing)
                for sk, meta in by_set.items():
                    sets.append({"set_key": sk, "title": meta["title"], "description": "", "tier": meta["tier"], "rating": meta["rating"], "items": meta["items"]})
                site["sets"] = sets
                c["updatedAt"] = int(time.time() * 1000)
                changed = True
                break
        if changed:
            with open(CHAR_FILE + ".tmp", "w") as f:
                json.dump(chars, f)
            os.replace(CHAR_FILE + ".tmp", CHAR_FILE)
            set_last_change()


async def _wave_run_task(run: dict):
    opts = run["options"]
    shots = run["shots"]
    global_prefix = run["global_prefix"]
    global_suffix = run["global_suffix"]
    ws: _WaveComfyWS | None = None
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            env = await _wave_comfy_info(session)
            ws = _WaveComfyWS(session, f"wave_{run['id']}")
            ws.start()
            try:
                all_chars = {c["id"]: c for c in json.load(open(CHAR_FILE)) if isinstance(c, dict) and c.get("id")}
            except (OSError, ValueError):
                all_chars = {}

            selected_meta = [all_chars[e["id"]] for e in run["chars"] if not e.get("is_quick") and e["id"] in all_chars]
            engine = _wave_resolve_engine(run, opts, selected_meta if selected_meta and len(selected_meta) == len(run["chars"]) else None)
            run["engine"] = engine

            use_sam3 = bool(opts.get("face_lock", True) and env["has_sam3"])
            stage_batch = bool(opts.get("stage_batch", True))
            compile_state = {
                "on": bool(
                    (opts.get("anime_torch_compile", opts.get("torch_compile", False)) if engine in ("anima", "noob") else opts.get("torch_compile", False))
                    and env.get("has_torch_compile")
                )
            }
            attn_state = {"on": bool(engine == "anima" and opts.get("anime_fast_attn", True) and env.get("has_fast_attn"))}
            gpus = int(opts.get("gpus") or 0) or _wave_detect_gpus()
            gpus = max(1, min(16, gpus))
            prequeue = max(2, gpus * 2)
            run["gpus"] = gpus
            gpu_sem = asyncio.Semaphore(prequeue)
            ref_mode = str(opts.get("ref_mode") or "auto")
            if ref_mode not in ("auto", "nude", "clothed"):
                ref_mode = "auto"
            needs_nude = (ref_mode == "nude") or (ref_mode == "auto" and any(str(s.get("mode") or "nude") not in ("sfw_keep", "cosplay_kink") for s in shots))
            want_neutral = bool(opts.get("neutral_cutout", True))
            reuse_cutouts = bool(opts.get("reuse_cutouts", True))

            if engine in ("anima", "noob"):
                anime_ckpt = _wave_resolve_anime_checkpoint(engine, opts, env)
                anime_upscaler = _wave_resolve_anime_upscaler(env)
                want_anime_hires = bool(opts.get("anime_hires", opts.get("body_polish", True)))
                # Live 5090 QA: 18/18 faces at 1248x1824 measured 195-528px (100% sharp without P3) -> opt-in default False!
                use_anime_face = bool(opts.get("anime_face_detail", False) and env["has_sam3"])
                face_min_px = max(64, min(400, int(opts.get("anime_face_min_px") or 180)))
                short_ckpt = os.path.basename(anime_ckpt).replace(".safetensors", "")
                run["speed_badges"] = [
                    "Anima 2B" if engine == "anima" else "NoobAI-XL",
                    short_ckpt[:24],
                    "Zero Cutouts",
                    "VRAM LoRA-Grouped",
                    *(["BF16 + Kitchen Attn"] if attn_state["on"] else []),
                    *(["FP8"] if _wave_anime_use_fp8(engine, anime_ckpt, opts) else []),
                    *(["1.5× AnimeSharp Hi-Res" if anime_upscaler else "1.5× Lanczos Hi-Res"] if want_anime_hires else []),
                    *(["Face Detail <" + str(face_min_px) + "px"] if use_anime_face else []),
                    *(["torch.compile"] if compile_state["on"] else []),
                    "WS Handoff",
                    f"Pre-queue {prequeue}×",
                ]
                _wave_log(
                    run,
                    f"Starting ANIME WAVE ({engine}) {run['wave_name']} · {len(run['chars'])} target(s) × {len(shots)} shots on {gpus} GPU(s) "
                    f"[{' · '.join(run['speed_badges'])}] (ckpt={anime_ckpt}, upscaler={anime_upscaler or 'lanczos'})",
                )
            else:
                run["speed_badges"] = [
                    *([f"Stage-Batched"] if stage_batch else ["Per-Shot"]),
                    "WS Handoff",
                    f"Pre-queue {prequeue}×",
                    *(["torch.compile"] if compile_state["on"] else []),
                ]
                _wave_log(
                    run,
                    f"Starting {run['wave_name']} · {len(run['chars'])} target(s) × {len(shots)} shots on {gpus} GPU(s) "
                    f"[{' · '.join(run['speed_badges'])}] (ref_mode={ref_mode}, SAM3={'on' if use_sam3 else 'off'}, nude_cutout={'on' if needs_nude else 'skip'})",
                )

            async def _queue_with_compile_heal(build_graph_fn, timeout: int):
                """Run a graph with optional torch.compile; if host Triton/Inductor errors, auto-disable and retry once cleanly."""
                used_c = compile_state["on"]
                try:
                    return await _wave_queue_and_wait(session, build_graph_fn(used_c), run, timeout, ws=ws)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    if used_c and _wave_is_compile_error(str(e)):
                        if compile_state["on"]:
                            compile_state["on"] = False
                            run["speed_badges"] = [b for b in run.get("speed_badges") or [] if b != "torch.compile"]
                            _wave_log(run, f"torch.compile hit a host driver error ({str(e)[:120]}) — auto-disabled for rest of wave; retrying shot")
                        return await _wave_queue_and_wait(session, build_graph_fn(False), run, timeout, ws=ws)
                    raise

            async def _queue_with_anime_heal(build_graph_fn, timeout: int):
                """Run an Anime graph with auto-healing fallback for both torch.compile and ModelAttentionBackend."""
                for _attempt in range(3):
                    used_c = compile_state["on"]
                    used_a = attn_state["on"]
                    try:
                        return await _wave_queue_and_wait(session, build_graph_fn(used_c, used_a), run, timeout, ws=ws)
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        msg = str(e)
                        if used_c and _wave_is_compile_error(msg):
                            compile_state["on"] = False
                            run["speed_badges"] = [b for b in run.get("speed_badges") or [] if b != "torch.compile"]
                            _wave_log(run, f"Anime torch.compile auto-disabled ({msg[:120]}) — retrying cleanly")
                            continue
                        if used_a and _wave_is_attn_error(msg):
                            attn_state["on"] = False
                            _wave_log(run, f"Anime fast attention auto-disabled ({msg[:120]}) — retrying cleanly")
                            continue
                        raise

            def _prep_char_meta(entry: dict, require_ref: bool = True) -> tuple[dict | None, dict | None, str, str]:
                cid = entry["id"]
                disp = entry["name"]
                if entry.get("is_quick"):
                    img_name = str(entry.get("image") or "")
                    c = {
                        "id": cid, "name": disp, "age": 25, "hair": "", "body": "", "source": "",
                        "_vibe": str(entry.get("vibe") or ""),
                        "_is_dom": bool(entry.get("is_dom")),
                        "site": {"name": disp},
                    }
                    ref = {"filename": img_name, "subfolder": "", "type": "input"} if img_name else None
                    tier_ov = str(entry.get("body_tier") or "image_faithful")
                    slug_base = re.sub(r"[^a-z0-9]+", "_", disp.lower()).strip("_")[:22] or "upload"
                    h_short = hashlib.sha1(img_name.encode()).hexdigest()[:6]
                    return c, ref, tier_ov, f"q_{slug_base}_{h_short}"
                c = all_chars.get(cid)
                if not c:
                    entry.update(status="error", error="Character not found")
                    run["failed_chars"] += 1
                    return None, None, "", ""
                age = c.get("age")
                if not isinstance(age, (int, float)) or age < 21:
                    entry.update(status="skipped", error="Age under 21")
                    return None, None, "", ""
                views = c.get("views") or {}
                ref = views.get("front") or c.get("cover") or views.get("face")
                if require_ref and (not isinstance(ref, dict) or not ref.get("filename")):
                    entry.update(status="error", error="No front/cover picture")
                    run["failed_chars"] += 1
                    return None, None, "", ""
                slug = re.sub(r"[^a-z0-9]+", "_", disp.lower()).strip("_")[:32] or cid
                return c, (ref if isinstance(ref, dict) and ref.get("filename") else None), "", slug

            push_tasks: list[asyncio.Task] = []

            async def _finalize_char(entry: dict, cid: str, disp: str, is_quick: bool, t0: float, shot_results: list):
                by_set: dict = {}
                for sh, item in shot_results:
                    if not sh or not item:
                        continue
                    sk = str(sh.get("setKey") or "v9-custom").strip()
                    by_set.setdefault(sk, {
                        "title": str(sh.get("setTitle") or sk),
                        "tier": "free" if sh.get("tier") == "free" else "premium",
                        "rating": str(sh.get("setRating") or "explicit"),
                        "items": [],
                    })["items"].append(item)
                if not is_quick:
                    await _wave_update_char_sets(cid, by_set, bool(opts.get("replace_existing", True)))

                async def _do_push_and_finish():
                    pushed_ok = False
                    push_err = None
                    if opts.get("auto_push") and not is_quick:
                        entry["step"] = "pushing"
                        pjob = {"id": f"wave-{uuid.uuid4().hex[:8]}", "status": "running", "step": "starting", "done": 0, "total": 0}
                        await _site_push(pjob, {"char_id": cid, "sets_only": True, "sets": list(by_set.keys()), "revision_if_live": True})
                        if pjob.get("status") == "done":
                            pushed_ok = True
                            run["pushed_chars"] += 1
                            _wave_log(run, f"PUSHED {disp} -> {', '.join(by_set.keys())}")
                        else:
                            push_err = str(pjob.get("error") or "push failed")[:220]
                            _wave_log(run, f"PUSH FAIL {disp}: {push_err}")
                    elapsed = round(time.time() - t0, 1)
                    entry.update(status="done", step="done", elapsed_s=elapsed, pushed=pushed_ok, push_error=push_err)
                    run["done_chars"] += 1
                    _wave_log(run, f"DONE {disp}: {len(shots)} shots{' (saved to Catalog)' if is_quick else f' across {len(by_set)} sets'} in {elapsed}s ({run['done_chars']}/{run['total_chars']})")
                    if opts.get("drive_backup", True) and _proton_on() and run["done_chars"] % 15 == 0:
                        _spawn(proton_sync(full=False, force=False, bundles=False))
                        _wave_log(run, "Triggered incremental Google Drive backup")

                if stage_batch and opts.get("auto_push") and not is_quick:
                    # Push to UrGF in background so GPUs immediately advance to the next rolling chunk with zero upload stall
                    push_tasks.append(asyncio.get_running_loop().create_task(_do_push_and_finish()))
                else:
                    await _do_push_and_finish()

            if engine in ("anima", "noob"):
                # ================================================================
                # ANIME WAVE ENGINE (Anima 2B / NoobAI-XL) — 5-Layer Efficiency Stack:
                #   1. Zero Stage 0 Cutouts (0s)
                #   2. VRAM-Hot Grouping by (checkpoint, lora_signature) across chunks
                #   3. Single-UNET torch.compile + optional FP8 weights + fast attention
                #   4. Fused 2-Pass 832x1216 -> 1.5x Neural 4x-AnimeSharp Hi-Res (1248x1824)
                #   5. Smart Conditional Face Detailer (ONLY distant faces < 180px)
                # ================================================================
                chunk_size = _wave_chunk_size(gpus)
                queue = list(run["chars"])
                total_chunks = (len(queue) + chunk_size - 1) // chunk_size

                for ci in range(0, len(queue), chunk_size):
                    await _wave_wait_if_paused(run)
                    if run.get("cancelled"):
                        break
                    chunk_entries = queue[ci : ci + chunk_size]
                    chunk_idx = ci // chunk_size + 1
                    chunk_tag = f"Chunk {chunk_idx}/{total_chunks} · " if total_chunks > 1 else ""

                    ctxs: list[dict] = []
                    for entry in chunk_entries:
                        if run.get("cancelled"):
                            entry["status"] = "cancelled"
                            continue
                        c, ref, tier_ov, slug = _prep_char_meta(entry, require_ref=False)
                        if not c:
                            continue
                        t0 = time.time()
                        entry.update(status="running", step="shots", done_shots=0)
                        dna = _wave_classify_dna(c, bool(opts.get("use_body_dna", True)), tier_ov)
                        char_loras, char_triggers = _wave_char_anime_loras(c, engine, env, opts)
                        ref_inp = None
                        if engine == "noob" and ref and opts.get("noob_ipadapter", True):
                            try:
                                await _cloud_ensure_ref(ref)
                                ref_inp = await asyncio.to_thread(_wave_to_input_local, ref)
                            except Exception:  # noqa: BLE001
                                ref_inp = None
                        ctxs.append({
                            "entry": entry, "cid": entry["id"], "disp": entry["name"],
                            "is_quick": bool(entry.get("is_quick")), "slug": slug, "dna": dna,
                            "char_loras": char_loras, "char_triggers": char_triggers,
                            "lora_sig": tuple(char_loras), "ref_inp": ref_inp,
                            "t0": t0, "error": None, "p1_done": 0, "fin_done": 0,
                            "shot_results": [None] * len(shots),
                        })
                        _wave_log(
                            run,
                            f"START ANIME {entry['name']} ({engine}, loras={len(char_loras)}, triggers={char_triggers or 'none'}) · {len(shots)} shots",
                        )

                    if not ctxs:
                        continue

                    def _fail_anime_ctx(ctx: dict, msg: str):
                        if ctx["error"] is None:
                            ctx["error"] = msg
                            ctx["entry"].update(status="error", step="error", error=msg[:260])
                            run["failed_chars"] += 1
                            _wave_log(run, f"FAIL {ctx['disp']}: {msg[:220]}")

                    shot_jobs: list[dict] = []
                    for ctx in ctxs:
                        used_poses: dict[str, set[int]] = {}
                        for idx, sh in enumerate(shots):
                            ftag = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(sh.get("ftag") or f"shot_{idx + 1}")).strip("_")[:48] or f"shot_{idx + 1}"
                            is_rear = bool(sh.get("isRear"))
                            resolved = _wave_fill_tokens(
                                str(sh.get("prompt") or ""), ctx["dna"], is_rear,
                                slug=ctx["slug"], ftag=ftag, used_poses=used_poses, anime_mode=True,
                            )
                            pos = _wave_anime_positive(sh, resolved, ctx["dna"], ctx["char_triggers"], global_prefix, global_suffix)
                            neg = _wave_anime_negative(sh)
                            seed = random.randint(1, 2**31 - 1)
                            raw_pref = f"studio/_work/wave_anime_raw_{ctx['slug']}_{ftag}"
                            fin_pref = f"studio/packs/{ctx['slug']}/{ctx['disp']}_{ftag}"
                            shot_jobs.append({
                                "ctx": ctx, "idx": idx, "sh": sh, "ftag": ftag,
                                "resolved": resolved, "positive": pos, "negative": neg,
                                "seed": seed, "raw_pref": raw_pref, "fin_pref": fin_pref,
                                "lora_sig": ctx["lora_sig"], "raw_ref": None, "detect": None,
                            })

                    async def _commit_anime_shot(sj: dict, final_ref: dict):
                        ctx = sj["ctx"]
                        clean_ref = {"filename": final_ref["filename"], "subfolder": final_ref.get("subfolder", ""), "type": final_ref.get("type", "output")}
                        await _wave_tag_catalog("" if ctx["is_quick"] else ctx["cid"], ctx["disp"], clean_ref, f"{run['wave_name']} · {ctx['disp']} · {sj['ftag']}", sj["positive"])
                        sh = sj["sh"]
                        item = {
                            **clean_ref,
                            "rating": str(sh.get("rating") or sh.get("setRating") or "explicit"),
                            "tags": [str(t).strip() for t in (sh.get("tags") or []) if str(t).strip()],
                            **({"shot_role": str(sh["shotRole"])} if sh.get("shotRole") else {}),
                            **({"studio_slot_id": str(sj["ftag"])} if sj.get("ftag") else {}),
                        }
                        ctx["shot_results"][sj["idx"]] = (sh, item)
                        ctx["fin_done"] += 1
                        ctx["entry"]["done_shots"] = ctx["fin_done"]
                        run["done_shots"] += 1
                        run["recent_outputs"] = (run.get("recent_outputs") or [])[-23:] + [{**clean_ref, "char": ctx["disp"], "ftag": sj["ftag"], "set_key": sh.get("setKey", "")}]
                        if ctx["fin_done"] == len(shots) and not ctx["error"]:
                            await _finalize_char(ctx["entry"], ctx["cid"], ctx["disp"], ctx["is_quick"], ctx["t0"], ctx["shot_results"])

                    # Group ALL chunk shots by (anime_ckpt, lora_sig) so shared stacks stay hot in VRAM!
                    lora_buckets: dict[tuple, list[dict]] = {}
                    for sj in shot_jobs:
                        lora_buckets.setdefault(sj["lora_sig"], []).append(sj)
                    ordered_sigs = sorted(lora_buckets.keys(), key=lambda sig: (-len(lora_buckets[sig]), len(sig), sig))
                    stage_total_lbl = "3" if use_anime_face else "1"
                    short_ck = os.path.basename(anime_ckpt).replace(".safetensors", "")

                    run["stage"] = "anime_gen"
                    done_p1 = [0]
                    tot_p1 = len(shot_jobs)
                    run["stage_detail"] = f"{chunk_tag}Stage 1/{stage_total_lbl} · {short_ck} ({len(ordered_sigs)} VRAM stack{'s' if len(ordered_sigs) != 1 else ''}, 0/{tot_p1})"

                    for sig in ordered_sigs:
                        b_jobs = lora_buckets[sig]
                        async def _do_anime_p1(sj: dict):
                            ctx = sj["ctx"]
                            if ctx["error"]:
                                return
                            await _wave_wait_if_paused(run)
                            try:
                                async with gpu_sem:
                                    outs = await _queue_with_anime_heal(
                                        lambda uc, ua: _wave_build_anime_shot_graph(
                                            engine, anime_ckpt, ctx["char_loras"], sj["positive"], sj["negative"],
                                            sj["sh"], env, opts, sj["seed"],
                                            sj["raw_pref"] if use_anime_face else sj["fin_pref"],
                                            ref_inp=ctx["ref_inp"], use_compile=uc, use_fast_attn=ua,
                                        ),
                                        360,
                                    )
                                img_ref = _wave_first_image(outs)
                                if not img_ref:
                                    raise RuntimeError(f"{sj['ftag']}: ComfyUI returned no image")
                                sj["raw_ref"] = img_ref
                                ctx["p1_done"] += 1
                                done_p1[0] += 1
                                run["stage_detail"] = f"{chunk_tag}Stage 1/{stage_total_lbl} · {short_ck} ({done_p1[0]}/{tot_p1})"
                                if use_anime_face:
                                    ctx["entry"]["step"] = f"hires ({ctx['p1_done']}/{len(shots)})"
                                else:
                                    await _commit_anime_shot(sj, img_ref)
                            except asyncio.CancelledError:
                                raise
                            except Exception as e:  # noqa: BLE001
                                _fail_anime_ctx(ctx, str(e))

                        await asyncio.gather(*(_do_anime_p1(sj) for sj in b_jobs))

                    if use_anime_face:
                        det_jobs = [sj for sj in shot_jobs if sj["raw_ref"] and not sj["ctx"]["error"]]
                        if det_jobs:
                            run["stage"] = "sam3_detect"
                            done_2 = [0]
                            run["stage_detail"] = f"{chunk_tag}Stage 2/3 · Face size scan (0/{len(det_jobs)})"
                            for ctx in ctxs:
                                if not ctx["error"]:
                                    ctx["entry"]["step"] = "face scan"

                            async def _do_anime_det(sj: dict):
                                ctx = sj["ctx"]
                                if ctx["error"]:
                                    return
                                await _wave_wait_if_paused(run)
                                try:
                                    async with gpu_sem:
                                        sj["detect"] = await _wave_sam3_detect_one(session, run, sj["raw_ref"], ws=ws, query="face")
                                except asyncio.CancelledError:
                                    raise
                                except Exception:  # noqa: BLE001
                                    sj["detect"] = None
                                done_2[0] += 1
                                run["stage_detail"] = f"{chunk_tag}Stage 2/3 · Face size scan ({done_2[0]}/{len(det_jobs)})"

                            await asyncio.gather(*(_do_anime_det(sj) for sj in det_jobs))

                            # Smart Conditional Face Polish: commit large/close-up faces immediately, refine ONLY < face_min_px!
                            need_polish: list[dict] = []
                            skip_polish: list[dict] = []
                            for sj in det_jobs:
                                if sj["ctx"]["error"]:
                                    continue
                                det = sj["detect"]
                                if det and det[3]:
                                    box = det[3][0]
                                    if max(box["width"], box["height"]) < face_min_px:
                                        need_polish.append(sj)
                                        continue
                                skip_polish.append(sj)

                            # Promote skipped close-up shots cleanly from studio/_work into studio/packs/<slug>/
                            for sj in skip_polish:
                                raw_ref = sj["raw_ref"]
                                final_ref = raw_ref
                                if raw_ref.get("subfolder") == "studio/_work":
                                    try:
                                        src_p = safe_join(OUTPUT, raw_ref["subfolder"], raw_ref["filename"])
                                        dst_sub = f"studio/packs/{sj['ctx']['slug']}"
                                        dst_dir = safe_join(OUTPUT, dst_sub)
                                        os.makedirs(dst_dir, exist_ok=True)
                                        ext = os.path.splitext(raw_ref["filename"])[1] or ".png"
                                        dst_fn = f"{sj['ctx']['disp']}_{sj['ftag']}_{sj['seed'] % 100000:05d}{ext}"
                                        dst_fn = re.sub(r"[^A-Za-z0-9._-]+", "_", dst_fn)
                                        shutil.move(src_p, os.path.join(dst_dir, dst_fn))
                                        final_ref = {"filename": dst_fn, "subfolder": dst_sub, "type": "output"}
                                    except Exception:  # noqa: BLE001
                                        final_ref = raw_ref
                                await _commit_anime_shot(sj, final_ref)

                            _wave_log(
                                run,
                                f"{chunk_tag}Conditional Anime Face Polish: refining {len(need_polish)}/{len(det_jobs)} distant face(s) <{face_min_px}px (skipped {len(skip_polish)} sharp close-ups)",
                            )

                            if need_polish:
                                run["stage"] = "anime_face_detail"
                                done_3 = [0]
                                tot_3 = len(need_polish)
                                run["stage_detail"] = f"{chunk_tag}Stage 3/3 · Anime Face Polish <{face_min_px}px (0/{tot_3} · {len(skip_polish)} skipped)"
                                p3_buckets: dict[tuple, list[dict]] = {}
                                for sj in need_polish:
                                    p3_buckets.setdefault(sj["lora_sig"], []).append(sj)
                                for sig in sorted(p3_buckets.keys(), key=lambda s: (-len(p3_buckets[s]), s)):
                                    async def _do_anime_p3(sj: dict):
                                        ctx = sj["ctx"]
                                        if ctx["error"]:
                                            return
                                        await _wave_wait_if_paused(run)
                                        raw_ref = sj["raw_ref"]
                                        img_inp, W, H, boxes = sj["detect"]
                                        polished = raw_ref
                                        try:
                                            async with gpu_sem:
                                                outs = await _queue_with_anime_heal(
                                                    lambda uc, ua: _wave_build_anime_face_graph(
                                                        img_inp, W, H, boxes[0], engine, anime_ckpt, ctx["char_loras"],
                                                        sj["positive"], sj["negative"], env, opts, sj["seed"], sj["fin_pref"],
                                                        use_compile=uc, use_fast_attn=ua,
                                                    ),
                                                    180,
                                                )
                                            polished = _wave_first_image(outs) or raw_ref
                                        except asyncio.CancelledError:
                                            raise
                                        except Exception:  # noqa: BLE001
                                            polished = raw_ref
                                        if polished is not raw_ref and raw_ref.get("subfolder") == "studio/_work":
                                            try: os.remove(safe_join(OUTPUT, raw_ref["subfolder"], raw_ref["filename"]))
                                            except (OSError, web.HTTPException): pass
                                        done_3[0] += 1
                                        run["stage_detail"] = f"{chunk_tag}Stage 3/3 · Anime Face Polish <{face_min_px}px ({done_3[0]}/{tot_3} · {len(skip_polish)} skipped)"
                                        ctx["entry"]["step"] = f"face-detail ({ctx['fin_done'] + 1}/{len(shots)})"
                                        await _commit_anime_shot(sj, polished)

                                    await asyncio.gather(*(_do_anime_p3(sj) for sj in p3_buckets[sig]))

                if push_tasks:
                    run["stage"] = "pushing"
                    run["stage_detail"] = f"Finishing {len(push_tasks)} UrGF background push(es)…"
                    await asyncio.gather(*push_tasks, return_exceptions=True)
            elif stage_batch:
                # ================================================================
                # STAGE-BATCHED ROLLING CHUNK ENGINE (~2-2.5x faster, exact quality)
                # Keeps BiRefNet, FinePorn_V, Krea2 Turbo, and SAM3 hot in VRAM
                # across all shots in a chunk instead of reloading 40-60x per char.
                # ================================================================
                krea_unet = _wave_resolve_asset(_WAVE_KREA_UNET, env["unets"]) or _WAVE_KREA_UNET
                fineporn_unet = _wave_resolve_asset(_WAVE_FINEPORN_UNET, env["unets"]) or _wave_resolve_asset(_WAVE_DESIREX_UNET, env["unets"]) or krea_unet
                chunk_size = _wave_chunk_size(gpus)
                queue = list(run["chars"])
                total_chunks = (len(queue) + chunk_size - 1) // chunk_size

                for ci in range(0, len(queue), chunk_size):
                    await _wave_wait_if_paused(run)
                    if run.get("cancelled"):
                        break
                    chunk_entries = queue[ci : ci + chunk_size]
                    chunk_idx = ci // chunk_size + 1
                    chunk_tag = f"Chunk {chunk_idx}/{total_chunks} · " if total_chunks > 1 else ""

                    # 0) Prepare metadata & check cached cutouts for this chunk
                    ctxs: list[dict] = []
                    for entry in chunk_entries:
                        if run.get("cancelled"):
                            entry["status"] = "cancelled"
                            continue
                        c, ref, tier_ov, slug = _prep_char_meta(entry)
                        if not c or not ref:
                            continue
                        t0 = time.time()
                        entry.update(status="running", step="cutouts", done_shots=0)
                        dna = _wave_classify_dna(c, bool(opts.get("use_body_dna", True)), tier_ov)
                        try:
                            await _cloud_ensure_ref(ref)
                            base_inp = await asyncio.to_thread(_wave_to_input_local, ref)
                            cut_inp = nude_inp = None
                            cut_out_ref = nude_out_ref = None
                            want_recast = bool(opts.get("recast_ethnicity")) and bool(dna.get("recast_ethnicity"))
                            if reuse_cutouts and not want_recast:
                                hit_cut, hit_nude = _wave_find_cached_cutouts(slug, want_neutral, needs_nude)
                                if hit_cut:
                                    cut_out_ref = hit_cut
                                    cut_inp = await asyncio.to_thread(_wave_to_input_local, hit_cut)
                                if hit_nude:
                                    nude_out_ref = hit_nude
                                    nude_inp = await asyncio.to_thread(_wave_to_input_local, hit_nude)
                            ctxs.append({
                                "entry": entry, "cid": entry["id"], "disp": entry["name"],
                                "is_quick": bool(entry.get("is_quick")), "slug": slug, "dna": dna,
                                "base_inp": base_inp, "orig_cut_inp": None, "want_recast": want_recast,
                                "cut_inp": cut_inp, "nude_inp": nude_inp,
                                "cut_out_ref": cut_out_ref, "nude_out_ref": nude_out_ref,
                                "t0": t0, "error": None, "p1_done": 0, "fin_done": 0,
                                "shot_results": [None] * len(shots),
                            })
                        except Exception as e:  # noqa: BLE001
                            entry.update(status="error", step="error", error=str(e)[:260])
                            run["failed_chars"] += 1
                            _wave_log(run, f"FAIL {entry['name']}: {str(e)[:220]}")

                    if not ctxs:
                        continue

                    def _fail_ctx(ctx: dict, msg: str):
                        if ctx["error"] is None:
                            ctx["error"] = msg
                            ctx["entry"].update(status="error", step="error", error=msg[:260])
                            run["failed_chars"] += 1
                            _wave_log(run, f"FAIL {ctx['disp']}: {msg[:220]}")

                    # Stage 0-pre: Optional non-destructive ethnic [REF] re-cast (benchmark mode only)
                    need_recast = [x for x in ctxs if x.get("want_recast") and not x["error"]]
                    if need_recast:
                        run["stage"] = "cutouts"
                        run["stage_detail"] = f"{chunk_tag}Stage 0/3 · Ethnic [REF] re-cast ({len(need_recast)})"
                        async def _do_recast(ctx: dict):
                            await _wave_wait_if_paused(run)
                            try:
                                async with gpu_sem:
                                    rc_ref = _wave_first_image(await _queue_with_compile_heal(
                                        lambda uc: _wave_recast_ref_graph(ctx["base_inp"], ctx["slug"], ctx["dna"], env, use_compile=uc), 200
                                    ))
                                if rc_ref:
                                    ctx["base_inp"] = await asyncio.to_thread(_wave_to_input_local, rc_ref)
                                    _wave_log(run, f"ETHNIC RE-CAST [REF] {ctx['disp']} -> {ctx['dna'].get('ethnicity')}")
                            except asyncio.CancelledError:
                                raise
                            except Exception as e:  # noqa: BLE001
                                _fail_ctx(ctx, str(e))
                        await asyncio.gather(*(_do_recast(x) for x in need_recast))

                    # Stage 0a: Batch BiRefNet cutouts (BiRefNet loaded ONCE for chunk)
                    need_biref = [x for x in ctxs if not x["cut_inp"] and not x["error"]]
                    if need_biref:
                        run["stage"] = "cutouts"
                        done_0a = [0]
                        run["stage_detail"] = f"{chunk_tag}Stage 0/3 · BiRefNet cutouts (0/{len(need_biref)})"
                        async def _do_biref(ctx: dict):
                            await _wave_wait_if_paused(run)
                            try:
                                async with gpu_sem:
                                    cut_ref = _wave_first_image(await _wave_queue_and_wait(session, _wave_birefnet_graph(ctx["base_inp"], ctx["slug"]), run, 180, ws=ws))
                                if not cut_ref:
                                    raise RuntimeError("BiRefNet cutout returned no image")
                                ctx["orig_cut_inp"] = await asyncio.to_thread(_wave_to_input_local, cut_ref)
                                ctx["cut_out_ref"] = {"filename": cut_ref["filename"], "subfolder": cut_ref.get("subfolder", ""), "type": cut_ref.get("type", "output")}
                                if not want_neutral:
                                    ctx["cut_inp"] = ctx["orig_cut_inp"]
                                done_0a[0] += 1
                                run["stage_detail"] = f"{chunk_tag}Stage 0/3 · BiRefNet cutouts ({done_0a[0]}/{len(need_biref)})"
                            except asyncio.CancelledError:
                                raise
                            except Exception as e:  # noqa: BLE001
                                _fail_ctx(ctx, str(e))
                        await asyncio.gather(*(_do_biref(x) for x in need_biref))

                    # Stage 0b: Batch Neutral hands-down cutouts (krea2_turbo loaded ONCE for chunk)
                    need_neut = [x for x in ctxs if want_neutral and not x["cut_inp"] and x["orig_cut_inp"] and not x["error"]]
                    hot_unet = krea_unet
                    if need_neut:
                        run["stage"] = "cutouts"
                        done_0b = [0]
                        run["stage_detail"] = f"{chunk_tag}Stage 0/3 · Neutral cutouts ({done_0b[0]}/{len(need_neut)})"
                        async def _do_neut(ctx: dict):
                            await _wave_wait_if_paused(run)
                            try:
                                async with gpu_sem:
                                    neut_ref = _wave_first_image(await _queue_with_compile_heal(
                                        lambda uc: _wave_neutral_cutout_graph(ctx["orig_cut_inp"], ctx["slug"], ctx["dna"], env, use_compile=uc), 200
                                    ))
                                if neut_ref:
                                    ctx["cut_inp"] = await asyncio.to_thread(_wave_to_input_local, neut_ref)
                                    ctx["cut_out_ref"] = {"filename": neut_ref["filename"], "subfolder": neut_ref.get("subfolder", ""), "type": neut_ref.get("type", "output")}
                                else:
                                    ctx["cut_inp"] = ctx["orig_cut_inp"]
                                done_0b[0] += 1
                                run["stage_detail"] = f"{chunk_tag}Stage 0/3 · Neutral cutouts ({done_0b[0]}/{len(need_neut)})"
                            except asyncio.CancelledError:
                                raise
                            except Exception as e:  # noqa: BLE001
                                _fail_ctx(ctx, str(e))
                        await asyncio.gather(*(_do_neut(x) for x in need_neut))

                    # Stage 0c: Batch Nude cutouts (FinePorn_V loaded ONCE for chunk — stays hot for Stage 1!)
                    need_nude_list = [x for x in ctxs if needs_nude and not x["nude_inp"] and x["cut_inp"] and not x["error"]]
                    if need_nude_list:
                        hot_unet = fineporn_unet
                        run["stage"] = "cutouts"
                        done_0c = [0]
                        run["stage_detail"] = f"{chunk_tag}Stage 0/3 · Nude cutouts (0/{len(need_nude_list)})"
                        async def _do_nude(ctx: dict):
                            await _wave_wait_if_paused(run)
                            try:
                                async with gpu_sem:
                                    nude_ref = _wave_first_image(await _queue_with_compile_heal(
                                        lambda uc: _wave_nude_cutout_graph(ctx["cut_inp"], ctx["slug"], ctx["dna"], env, use_compile=uc), 200
                                    ))
                                if not nude_ref:
                                    raise RuntimeError("Nude cutout returned no image")
                                ctx["nude_inp"] = await asyncio.to_thread(_wave_to_input_local, nude_ref)
                                ctx["nude_out_ref"] = {"filename": nude_ref["filename"], "subfolder": nude_ref.get("subfolder", ""), "type": nude_ref.get("type", "output")}
                                done_0c[0] += 1
                                run["stage_detail"] = f"{chunk_tag}Stage 0/3 · Nude cutouts ({done_0c[0]}/{len(need_nude_list)})"
                            except asyncio.CancelledError:
                                raise
                            except Exception as e:  # noqa: BLE001
                                _fail_ctx(ctx, str(e))
                        await asyncio.gather(*(_do_nude(x) for x in need_nude_list))

                    active_ctxs = [x for x in ctxs if not x["error"] and x["cut_inp"]]
                    for ctx in active_ctxs:
                        ctx["nude_inp"] = ctx["nude_inp"] or ctx["cut_inp"]
                        ctx["entry"]["cutout_clothed"] = ctx["cut_out_ref"]
                        ctx["entry"]["cutout_nude"] = ctx["nude_out_ref"]
                        ctx["entry"]["step"] = "shots"
                        _wave_log(run, f"START {ctx['disp']}{' (quick upload)' if ctx['is_quick'] else ''} ({ctx['dna']['tier']}, pawg2.2={ctx['dna']['pawg_weight']}, dom={ctx['dna']['is_dom']}, ref_mode={ref_mode}) · {len(shots)} shots")

                    if not active_ctxs:
                        continue

                    # Stage 1: Build ALL Pass 1+2 shot specs for this chunk & group by UNET (VRAM-hot UNET first!)
                    shot_jobs: list[dict] = []
                    for ctx in active_ctxs:
                        used_poses: dict[str, set[int]] = {}
                        for idx, sh in enumerate(shots):
                            ftag = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(sh.get("ftag") or f"shot_{idx + 1}")).strip("_")[:48] or f"shot_{idx + 1}"
                            raw_mode = str(sh.get("mode") or "nude")
                            if ref_mode == "clothed":
                                ref_use = ctx["cut_inp"]
                                eff_shot = {**sh, "mode": "sfw_keep"}
                            elif ref_mode == "nude":
                                ref_use = ctx["nude_inp"]
                                eff_shot = sh
                            else:
                                ref_use = ctx["cut_inp"] if raw_mode in ("sfw_keep", "cosplay_kink") else ctx["nude_inp"]
                                eff_shot = sh
                            is_rear = bool(sh.get("isRear"))
                            resolved = _wave_fill_tokens(
                                str(sh.get("prompt") or ""), ctx["dna"], is_rear,
                                slug=ctx["slug"], ftag=ftag, used_poses=used_poses,
                            )
                            seed = random.randint(1, 2**31 - 1)
                            raw_pref = f"studio/_work/wave_raw_{ctx['slug']}_{ftag}"
                            fin_pref = f"studio/packs/{ctx['slug']}/{ctx['disp']}_{ftag}"
                            p_unet = _wave_shot_primary_unet(eff_shot, env)
                            shot_jobs.append({
                                "ctx": ctx, "idx": idx, "sh": sh, "ftag": ftag,
                                "ref_use": ref_use, "eff_shot": eff_shot, "resolved": resolved,
                                "seed": seed, "raw_pref": raw_pref, "fin_pref": fin_pref,
                                "unet": p_unet, "recipe": str(eff_shot.get("recipe") or "auto"),
                                "is_rear": is_rear, "raw_ref": None,
                                "detect": None,  # (img_inp, W, H, boxes)
                            })

                    buckets: dict[str, list[dict]] = {}
                    for sj in shot_jobs:
                        buckets.setdefault(sj["unet"], []).append(sj)
                    ordered_unets = sorted(buckets.keys(), key=lambda u: (0 if u == hot_unet else 1, -len(buckets[u]), u))
                    stage_total_lbl = "3" if use_sam3 else "1"

                    async def _commit_final_shot(sj: dict, final_ref: dict):
                        ctx = sj["ctx"]
                        clean_ref = {"filename": final_ref["filename"], "subfolder": final_ref.get("subfolder", ""), "type": final_ref.get("type", "output")}
                        await _wave_tag_catalog("" if ctx["is_quick"] else ctx["cid"], ctx["disp"], clean_ref, f"{run['wave_name']} · {ctx['disp']} · {sj['ftag']}", sj["resolved"])
                        sh = sj["sh"]
                        item = {
                            **clean_ref,
                            "rating": str(sh.get("rating") or sh.get("setRating") or "explicit"),
                            "tags": [str(t).strip() for t in (sh.get("tags") or []) if str(t).strip()],
                            **({"shot_role": str(sh["shotRole"])} if sh.get("shotRole") else {}),
                            **({"studio_slot_id": str(sj["ftag"])} if sj.get("ftag") else {}),
                        }
                        ctx["shot_results"][sj["idx"]] = (sh, item)
                        ctx["fin_done"] += 1
                        ctx["entry"]["done_shots"] = ctx["fin_done"]
                        run["done_shots"] += 1
                        run["recent_outputs"] = (run.get("recent_outputs") or [])[-23:] + [{**clean_ref, "char": ctx["disp"], "ftag": sj["ftag"], "set_key": sh.get("setKey", "")}]
                        if ctx["fin_done"] == len(shots) and not ctx["error"]:
                            await _finalize_char(ctx["entry"], ctx["cid"], ctx["disp"], ctx["is_quick"], ctx["t0"], ctx["shot_results"])

                    for u_name in ordered_unets:
                        u_jobs = buckets[u_name]
                        # Sub-sort by recipe & rear flag so LoRA stacks stay warm inside each UNET bucket
                        u_jobs.sort(key=lambda s: (s["recipe"], s["is_rear"], s["ctx"]["slug"], s["idx"]))
                        short_u = os.path.basename(u_name).replace(".safetensors", "")
                        run["stage"] = "pass1_fineporn" if u_name == fineporn_unet else "pass1_krea"
                        done_u = [0]
                        run["stage_detail"] = f"{chunk_tag}Stage 1/{stage_total_lbl} · {short_u} shots (0/{len(u_jobs)})"

                        async def _do_p1(sj: dict, _short_u=short_u, _tot=len(u_jobs), _done=done_u):
                            ctx = sj["ctx"]
                            if ctx["error"]:
                                return
                            await _wave_wait_if_paused(run)
                            try:
                                async with gpu_sem:
                                    outs = await _queue_with_compile_heal(
                                        lambda uc: _wave_build_shot_graph(
                                            sj["ref_use"], sj["eff_shot"], sj["resolved"], ctx["dna"], env, opts,
                                            global_prefix, global_suffix, sj["seed"],
                                            sj["raw_pref"] if use_sam3 else sj["fin_pref"], use_compile=uc,
                                        ),
                                        360,
                                    )
                                img_ref = _wave_first_image(outs)
                                if not img_ref:
                                    raise RuntimeError(f"{sj['ftag']}: ComfyUI returned no image")
                                sj["raw_ref"] = img_ref
                                ctx["p1_done"] += 1
                                _done[0] += 1
                                run["stage_detail"] = f"{chunk_tag}Stage 1/{stage_total_lbl} · {_short_u} shots ({_done[0]}/{_tot})"
                                if use_sam3:
                                    ctx["entry"]["step"] = f"pass1 ({ctx['p1_done']}/{len(shots)})"
                                else:
                                    await _commit_final_shot(sj, img_ref)
                            except asyncio.CancelledError:
                                raise
                            except Exception as e:  # noqa: BLE001
                                _fail_ctx(ctx, str(e))

                        await asyncio.gather(*(_do_p1(sj) for sj in u_jobs))

                    if use_sam3:
                        # Stage 2: Batch ALL SAM 3 face detections across the chunk (SAM 3 loaded ONCE!)
                        det_jobs = [sj for sj in shot_jobs if sj["raw_ref"] and not sj["ctx"]["error"]]
                        if det_jobs:
                            run["stage"] = "sam3_detect"
                            done_2 = [0]
                            run["stage_detail"] = f"{chunk_tag}Stage 2/3 · SAM 3 face scan (0/{len(det_jobs)})"
                            for ctx in active_ctxs:
                                if not ctx["error"]:
                                    ctx["entry"]["step"] = "sam3 scan"

                            async def _do_det(sj: dict):
                                ctx = sj["ctx"]
                                if ctx["error"]:
                                    return
                                await _wave_wait_if_paused(run)
                                try:
                                    async with gpu_sem:
                                        sj["detect"] = await _wave_sam3_detect_one(session, run, sj["raw_ref"], ws=ws)
                                except asyncio.CancelledError:
                                    raise
                                except Exception:  # noqa: BLE001
                                    sj["detect"] = None
                                done_2[0] += 1
                                run["stage_detail"] = f"{chunk_tag}Stage 2/3 · SAM 3 face scan ({done_2[0]}/{len(det_jobs)})"

                            await asyncio.gather(*(_do_det(sj) for sj in det_jobs))

                        # Stage 3: Batch ALL SAM 3 face-lock edits across the chunk (krea2_turbo loaded ONCE!)
                        lock_jobs = [sj for sj in det_jobs if not sj["ctx"]["error"]]
                        if lock_jobs:
                            run["stage"] = "sam3_lock"
                            done_3 = [0]
                            run["stage_detail"] = f"{chunk_tag}Stage 3/3 · Face-lock finish (0/{len(lock_jobs)})"

                            async def _do_lock(sj: dict):
                                ctx = sj["ctx"]
                                if ctx["error"]:
                                    return
                                await _wave_wait_if_paused(run)
                                raw_ref = sj["raw_ref"]
                                det = sj["detect"]
                                locked = raw_ref
                                if det and det[3]:
                                    img_inp, W, H, boxes = det
                                    try:
                                        async with gpu_sem:
                                            outs = await _queue_with_compile_heal(
                                                lambda uc: _wave_build_sam3_edit_graph(
                                                    img_inp, W, H, boxes[0], ctx["cut_inp"], env, sj["seed"], sj["fin_pref"],
                                                    use_compile=uc, expr=_wave_expr_profile(sj["eff_shot"]),
                                                ),
                                                160,
                                            )
                                        locked = _wave_first_image(outs) or raw_ref
                                    except asyncio.CancelledError:
                                        raise
                                    except Exception:  # noqa: BLE001
                                        locked = raw_ref
                                if locked is not raw_ref and raw_ref.get("subfolder") == "studio/_work":
                                    try: os.remove(safe_join(OUTPUT, raw_ref["subfolder"], raw_ref["filename"]))
                                    except (OSError, web.HTTPException): pass
                                done_3[0] += 1
                                run["stage_detail"] = f"{chunk_tag}Stage 3/3 · Face-lock finish ({done_3[0]}/{len(lock_jobs)})"
                                ctx["entry"]["step"] = f"face-lock ({ctx['fin_done'] + 1}/{len(shots)})"
                                await _commit_final_shot(sj, locked)

                            await asyncio.gather(*(_do_lock(sj) for sj in lock_jobs))

                if push_tasks:
                    run["stage"] = "pushing"
                    run["stage_detail"] = f"Finishing {len(push_tasks)} UrGF background push(es)…"
                    await asyncio.gather(*push_tasks, return_exceptions=True)
            else:
                # Legacy per-character / per-shot mode (opt-out when stage_batch=False; still uses WS + pre-queue)
                char_conc = max(1, min(4, max(1, gpus // 2))) if gpus > 1 else 1

                async def run_one_char(entry: dict):
                    await _wave_wait_if_paused(run)
                    if run.get("cancelled"):
                        entry["status"] = "cancelled"
                        return
                    c, ref, tier_ov, slug = _prep_char_meta(entry)
                    if not c or not ref:
                        return
                    cid = entry["id"]
                    disp = entry["name"]
                    is_quick = bool(entry.get("is_quick"))
                    t0 = time.time()
                    entry.update(status="running", step="cutouts", done_shots=0)
                    dna = _wave_classify_dna(c, bool(opts.get("use_body_dna", True)), tier_ov)
                    try:
                        await _cloud_ensure_ref(ref)
                        base_inp = await asyncio.to_thread(_wave_to_input_local, ref)
                        cut_inp, nude_inp, cut_out_ref, nude_out_ref = await _wave_build_cutouts(session, gpu_sem, run, base_inp, slug, dna, env, opts, needs_nude, ws=ws)
                        entry["cutout_clothed"] = cut_out_ref
                        entry["cutout_nude"] = nude_out_ref
                        entry["step"] = "shots"
                        _wave_log(run, f"START {disp}{' (quick upload)' if is_quick else ''} ({dna['tier']}, pawg2.2={dna['pawg_weight']}, dom={dna['is_dom']}, ref_mode={ref_mode}) · {len(shots)} shots")

                        shot_results: list = [None] * len(shots)
                        shot_sem = asyncio.Semaphore(min(4, prequeue))
                        used_poses_char: dict[str, set[int]] = {}
                        pre_resolved = [
                            _wave_fill_tokens(
                                str(sh.get("prompt") or ""), dna, bool(sh.get("isRear")),
                                slug=slug,
                                ftag=re.sub(r"[^a-zA-Z0-9_-]+", "_", str(sh.get("ftag") or f"shot_{i + 1}")).strip("_")[:48] or f"shot_{i + 1}",
                                used_poses=used_poses_char,
                            )
                            for i, sh in enumerate(shots)
                        ]

                        async def run_one_shot(idx: int):
                            sh = shots[idx]
                            await _wave_wait_if_paused(run)
                            if run.get("cancelled"):
                                raise asyncio.CancelledError("wave cancelled")
                            ftag = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(sh.get("ftag") or f"shot_{idx + 1}")).strip("_")[:48] or f"shot_{idx + 1}"
                            raw_mode = str(sh.get("mode") or "nude")
                            if ref_mode == "clothed":
                                ref_use = cut_inp
                                eff_shot = {**sh, "mode": "sfw_keep"}
                            elif ref_mode == "nude":
                                ref_use = nude_inp
                                eff_shot = sh
                            else:
                                ref_use = cut_inp if raw_mode in ("sfw_keep", "cosplay_kink") else nude_inp
                                eff_shot = sh
                            is_rear = bool(sh.get("isRear"))
                            resolved = pre_resolved[idx]
                            seed = random.randint(1, 2**31 - 1)
                            raw_pref = f"studio/_work/wave_raw_{slug}_{ftag}"
                            fin_pref = f"studio/packs/{slug}/{disp}_{ftag}"
                            async with shot_sem:
                                async with gpu_sem:
                                    img_ref = _wave_first_image(await _queue_with_compile_heal(
                                        lambda uc: _wave_build_shot_graph(ref_use, eff_shot, resolved, dna, env, opts, global_prefix, global_suffix, seed, raw_pref if use_sam3 else fin_pref, use_compile=uc),
                                        360,
                                    ))
                                    if not img_ref:
                                        raise RuntimeError(f"{ftag}: ComfyUI returned no image")
                                    if use_sam3:
                                        try:
                                            locked = await _wave_sam3_face_lock(
                                                session, run, img_ref, cut_inp, env, seed, fin_pref,
                                                ws=ws, use_compile=compile_state["on"], expr=_wave_expr_profile(eff_shot),
                                            )
                                        except asyncio.CancelledError:
                                            raise
                                        except Exception:  # noqa: BLE001
                                            locked = img_ref
                                        if locked is not img_ref and img_ref.get("subfolder") == "studio/_work":
                                            try: os.remove(safe_join(OUTPUT, img_ref["subfolder"], img_ref["filename"]))
                                            except (OSError, web.HTTPException): pass
                                    else:
                                        locked = img_ref
                            clean_ref = {"filename": locked["filename"], "subfolder": locked.get("subfolder", ""), "type": locked.get("type", "output")}
                            await _wave_tag_catalog("" if is_quick else cid, disp, clean_ref, f"{run['wave_name']} · {disp} · {ftag}", resolved)
                            item = {
                                **clean_ref,
                                "rating": str(sh.get("rating") or sh.get("setRating") or "explicit"),
                                "tags": [str(t).strip() for t in (sh.get("tags") or []) if str(t).strip()],
                                **({"shot_role": str(sh["shotRole"])} if sh.get("shotRole") else {}),
                                **({"studio_slot_id": str(ftag)} if ftag else {}),
                            }
                            shot_results[idx] = (sh, item)
                            entry["done_shots"] += 1
                            run["done_shots"] += 1
                            run["recent_outputs"] = (run.get("recent_outputs") or [])[-23:] + [{**clean_ref, "char": disp, "ftag": ftag, "set_key": sh.get("setKey", "")}]

                        await asyncio.gather(*(run_one_shot(i) for i in range(len(shots))))
                        await _finalize_char(entry, cid, disp, is_quick, t0, shot_results)
                    except asyncio.CancelledError:
                        entry.update(status="cancelled", step="cancelled")
                        raise
                    except Exception as e:  # noqa: BLE001
                        entry.update(status="error", step="error", error=str(e)[:260])
                        run["failed_chars"] += 1
                        _wave_log(run, f"FAIL {disp}: {str(e)[:220]}")

                queue = list(run["chars"])
                idx_box = [0]

                async def worker():
                    while True:
                        if run.get("cancelled") or idx_box[0] >= len(queue):
                            return
                        ent = queue[idx_box[0]]
                        idx_box[0] += 1
                        await run_one_char(ent)

                await asyncio.gather(*(worker() for _ in range(char_conc)))

            if run.get("cancelled"):
                run["status"] = "cancelled"
                run["stage"] = "cancelled"
                run["stage_detail"] = "Cancelled by user"
                _wave_log(run, f"Wave cancelled ({run['done_chars']}/{run['total_chars']} chars done)")
            else:
                run["status"] = "done"
                run["stage"] = "done"
                run["stage_detail"] = f"Complete · {run['done_shots']}/{run['total_shots']} shots"
                _wave_log(run, f"Wave complete: {run['done_chars']}/{run['total_chars']} done, {run['failed_chars']} failed, {run['pushed_chars']} pushed")
                if opts.get("drive_backup", True) and _proton_on() and run["done_chars"] > 0:
                    _spawn(proton_sync(full=False, force=False, bundles=False))
                    _wave_log(run, "Triggered incremental Google Drive backup")
                if run.get("wave_id") != "qa_fix_queue":
                    _qa_maybe_auto_drain_after_wave(run)
    except asyncio.CancelledError:
        run["status"] = "cancelled"
        run["stage"] = "cancelled"
        _wave_log(run, "Wave cancelled")
    except Exception as e:  # noqa: BLE001
        run["status"] = "error"
        run["stage"] = "error"
        run["error"] = str(e)[:300]
        _wave_log(run, f"Wave error: {str(e)[:260]}")
    finally:
        if ws is not None:
            await ws.close()
        run["ended_at"] = time.time()


def _wave_public(run: dict, brief: bool = False) -> dict:
    out = {k: v for k, v in run.items() if not k.startswith("_") and (not brief or k not in ("shots", "log"))}
    if brief:
        out["log_tail"] = (run.get("log") or [])[-4:]
    return out


async def waves_list(req):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        env = await _wave_comfy_info(s)
    runs = sorted(WAVE_RUNS.values(), key=lambda r: -(r.get("started_at") or 0))[:15]
    active = next((r["id"] for r in runs if r.get("status") in ("running", "paused")), None)
    return web.json_response({
        "runs": [_wave_public(r, brief=True) for r in runs],
        "active_id": active,
        "gpus": _wave_detect_gpus(),
        "has_sam3": env["has_sam3"],
        "has_torch_compile": env["has_torch_compile"],
        "pose_pools": _wave_pose_pool_counts(),
        "models": {
            "fineporn": bool(_wave_resolve_asset(_WAVE_FINEPORN_UNET, env["unets"])),
            "desirex": bool(_wave_resolve_asset(_WAVE_DESIREX_UNET, env["unets"])),
            "pawg22": bool(_wave_resolve_asset(_WAVE_LORAS["pawg22"], env["loras"])),
            "cowgirl": bool(_wave_resolve_asset(_WAVE_LORAS["cowgirl"], env["loras"])),
            "cum": bool(_wave_resolve_asset(_WAVE_LORAS["cum"], env["loras"])),
            "snofs": bool(_wave_resolve_asset(_WAVE_LORAS["snofs"], env["loras"])),
            "anima_base": bool(_wave_resolve_asset(_WAVE_ANIMA_BASE_UNET, env["unets"])),
            "hoseki": bool(_wave_resolve_asset(_WAVE_ANIMA_HOSEKI_UNET, env["unets"])),
            "janima": bool(_wave_resolve_asset(_WAVE_ANIMA_JANIMA_UNET, env["unets"])),
            "noob": bool(_wave_resolve_asset(_WAVE_NOOB_CKPT, env.get("checkpoints") or {}) or _wave_resolve_asset(_WAVE_NOOB_UNHOLY_CKPT, env.get("checkpoints") or {})),
            "anime_upscaler": bool(_wave_resolve_anime_upscaler(env)),
            "ipadapter": bool(_wave_resolve_asset(_WAVE_IPADAPTER_SDXL, env.get("ipadapters") or {}) and _wave_resolve_asset(_WAVE_CLIP_VISION_H, env.get("clip_visions") or {})),
        },
    })


async def waves_sync_krea_poses(req):
    """Fetch user's CivitAI `krea ref` collection (default id=18193631) and merge sanitized rating-safe poses into local pools."""
    try:
        d = await req.json()
    except Exception:
        d = {}
    col_id = int(d.get("collection_id") or 18193631) if isinstance(d, dict) else 18193631
    max_pages = max(1, min(6, int(d.get("max_pages") or 4))) if isinstance(d, dict) else 4

    items: list[dict] = []
    cur = ""
    for _ in range(max_pages):
        payload = {"collectionId": col_id, "limit": 48, "sort": "Newest", "period": "AllTime", "browsingLevel": 31}
        if cur:
            payload["cursor"] = int(cur) if str(cur).isdigit() else cur
        page_data = None
        try:
            page_data = await civitai_trpc("image.getInfinite", payload)
        except Exception:
            page_data = None
        if not page_data or not _items_of(page_data):
            q = f"/api/v1/images?collectionId={col_id}&limit=48&nsfw=X"
            if cur:
                q += f"&cursor={quote(str(cur))}"
            pub = await civitai_try(q)
            if pub and _items_of(pub):
                page_data = {
                    "items": _items_of(pub),
                    "nextCursor": (pub.get("metadata") or {}).get("nextCursor") if isinstance(pub.get("metadata"), dict) else None,
                }
        batch = _items_of(page_data or {})
        if not batch:
            break
        items.extend(batch)
        cur = str((page_data or {}).get("nextCursor") or "")
        if not cur:
            break

    synced = _wave_load_synced_poses()
    added = 0
    scanned = 0
    for it in items:
        if not isinstance(it, dict) or it.get("type") == "video":
            continue
        meta = it.get("meta") if isinstance(it.get("meta"), dict) else {}
        pr = str(meta.get("prompt") or it.get("prompt") or "").strip()
        if not pr and it.get("id"):
            try:
                det = await civitai_trpc("image.getGenerationData", {"id": int(it["id"])})
                if isinstance(det, dict):
                    pr = str((det.get("meta") or {}).get("prompt") or "").strip()
            except Exception:
                pr = ""
        if not pr:
            continue
        scanned += 1
        res = _wave_extract_safe_krea_pose(pr)
        if not res:
            continue
        pk, cleaned = res
        existing = _wave_get_pose_pool(pk)
        sigs = {x.lower()[:80] for x in existing}
        if cleaned.lower()[:80] not in sigs:
            synced.setdefault(pk, []).append(cleaned)
            added += 1

    os.makedirs(os.path.dirname(_WAVE_KREA_POSES_FILE), exist_ok=True)
    with open(_WAVE_KREA_POSES_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(synced, f, indent=2)
    os.replace(_WAVE_KREA_POSES_FILE + ".tmp", _WAVE_KREA_POSES_FILE)
    set_last_change()
    return web.json_response({
        "ok": True,
        "collection_id": col_id,
        "scanned": scanned,
        "added": added,
        "pose_pools": _wave_pose_pool_counts(),
    })


async def waves_start(req):
    if any(r.get("status") in ("running", "paused") for r in WAVE_RUNS.values()):
        return web.json_response({"error": "A wave is already running — pause/stop it first before launching another"}, status=409)
    d = await req.json()
    char_ids = [str(x) for x in (d.get("char_ids") or []) if str(x).strip()]
    quick_uploads = [q for q in (d.get("quick_uploads") or []) if isinstance(q, dict) and str(q.get("image") or "").strip()]
    shots = [s for s in (d.get("shots") or []) if isinstance(s, dict) and str(s.get("prompt") or "").strip()]
    if not char_ids and not quick_uploads:
        return web.json_response({"error": "Upload a photo or pick at least one character to run"}, status=400)
    if not shots:
        return web.json_response({"error": "Add at least one shot prompt before launching"}, status=400)

    # Adult-only content safety check across all prompts, modifiers & quick-upload vibes
    global_prefix = str(d.get("global_prefix") or "")
    global_suffix = str(d.get("global_suffix") or "")
    for txt in [global_prefix, global_suffix, *(str(q.get("vibe") or "") for q in quick_uploads), *(str(s.get("prompt") or "") for s in shots)]:
        m = _WAVE_MINOR_RE.search(txt)
        if m:
            return web.json_response({"error": f"Blocked: prompt contains disallowed minor/school word “{m.group(0)}” — adults 21+ only"}, status=400)

    try:
        all_chars = {c["id"]: c for c in json.load(open(CHAR_FILE)) if isinstance(c, dict) and c.get("id")}
    except (OSError, ValueError):
        all_chars = {}

    opts = d.get("options") or {}
    skip_existing = bool(opts.get("skip_existing_sets"))
    wave_set_keys = {str(s.get("setKey") or "v9-custom").strip().lower() for s in shots}
    entries = []
    for idx, q in enumerate(quick_uploads):
        img = os.path.basename(str(q.get("image") or "").strip())
        try:
            full_p = safe_join(INPUT, img)
        except web.HTTPException:
            return web.json_response({"error": f"Invalid uploaded image name: {img}"}, status=400)
        if not os.path.isfile(full_p):
            return web.json_response({"error": f"Uploaded image not found in ComfyUI input folder: {img}"}, status=400)
        qname = re.sub(r"\.[^.]+$", "", str(q.get("name") or img)).strip()[:40] or f"Upload {idx + 1}"
        entries.append({
            "id": str(q.get("id") or f"quick_{uuid.uuid4().hex[:8]}"),
            "name": qname,
            "is_quick": True,
            "image": img,
            "vibe": str(q.get("vibe") or "")[:200],
            "body_tier": str(q.get("body_tier") or "image_faithful"),
            "is_dom": bool(q.get("is_dom")),
            "status": "waiting",
            "step": "queued",
            "done_shots": 0,
            "total_shots": len(shots),
            "pushed": False,
        })
    for cid in char_ids:
        c = all_chars.get(cid)
        if not c:
            continue
        disp = str((c.get("site") or {}).get("name") or c.get("name") or cid).strip()
        if skip_existing:
            have_keys = {str(st.get("set_key") or "").lower() for st in ((c.get("site") or {}).get("sets") or []) if isinstance(st, dict) and st.get("items")}
            if wave_set_keys.issubset(have_keys):
                continue
        entries.append({"id": cid, "name": disp, "is_quick": False, "status": "waiting", "step": "queued", "done_shots": 0, "total_shots": len(shots), "pushed": False})

    if not entries:
        return web.json_response({"error": "Every selected character already has all sets in this wave (uncheck 'Skip characters that already have these sets' to re-run)"}, status=400)

    wid = uuid.uuid4().hex[:10]
    ev = asyncio.Event()
    ev.set()
    run = {
        "id": wid,
        "wave_id": str(d.get("wave_id") or "custom"),
        "wave_name": str(d.get("wave_name") or "Custom Wave")[:80],
        "status": "running",
        "stage": "starting",
        "stage_detail": "Starting wave…",
        "speed_badges": [],
        "started_at": time.time(),
        "ended_at": None,
        "gpus": int(opts.get("gpus") or 0) or _wave_detect_gpus(),
        "done_chars": 0,
        "total_chars": len(entries),
        "failed_chars": 0,
        "pushed_chars": 0,
        "done_shots": 0,
        "total_shots": len(entries) * len(shots),
        "chars": entries,
        "shots": shots,
        "global_prefix": global_prefix,
        "global_suffix": global_suffix,
        "options": opts,
        "recent_outputs": [],
        "log": [],
        "cancelled": False,
        "_resume": ev,
        "_pids": set(),
    }
    WAVE_RUNS[wid] = run
    run["_task"] = _spawn(_wave_run_task(run))
    return web.json_response(_wave_public(run))


async def waves_status(req):
    r = WAVE_RUNS.get(req.match_info["id"])
    if not r:
        raise web.HTTPNotFound(text="no such wave run")
    return web.json_response(_wave_public(r))


async def waves_pause(req):
    r = WAVE_RUNS.get(req.match_info["id"])
    if not r:
        raise web.HTTPNotFound(text="no such wave run")
    if r.get("status") == "running":
        r["_resume"].clear()
        r["status"] = "paused"
        _wave_log(r, "Paused by user (active GPU shots will finish, holding next shots)")
    return web.json_response(_wave_public(r))


async def waves_resume(req):
    r = WAVE_RUNS.get(req.match_info["id"])
    if not r:
        raise web.HTTPNotFound(text="no such wave run")
    if r.get("status") == "paused":
        r["status"] = "running"
        r["_resume"].set()
        _wave_log(r, "Resumed by user")
    return web.json_response(_wave_public(r))


async def waves_cancel(req):
    r = WAVE_RUNS.get(req.match_info["id"])
    if not r:
        raise web.HTTPNotFound(text="no such wave run")
    r["cancelled"] = True
    r["_resume"].set()
    r["status"] = "cancelled"
    t = r.get("_task")
    if t and not t.done():
        t.cancel()
    pids = list(r.get("_pids") or [])
    async def _abort_comfy():
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
                if pids:
                    await s.post(f"{COMFY}/queue", json={"delete": pids})
                await s.post(f"{COMFY}/interrupt", json={})
        except Exception:  # noqa: BLE001
            pass
    _spawn(_abort_comfy())
    _wave_log(r, f"Stop requested ({len(pids)} active ComfyUI job(s) interrupted)")
    return web.json_response(_wave_public(r))


# ==============================================================================
# QA FIX QUEUE ("To Be Fixed on Queue") — Auto-Drain After Waves + Sample Sheets
# ==============================================================================
_QA_QUEUE_LOCK: asyncio.Lock | None = None
_QA_ACTIVE_RUN_ID: str | None = None
_QA_WHITE_MAN = "an athletic fair-skinned white man (light fair skin on his thighs, hips, hands, forearms, and erect pale cock)"
_QA_BLACK_MAN = "a muscular dark-skinned Black man (deep rich dark-brown skin on his thighs, hips, hands, forearms, and thick dark brown BBC cock)"


def _qa_lock() -> asyncio.Lock:
    global _QA_QUEUE_LOCK
    if _QA_QUEUE_LOCK is None:
        _QA_QUEUE_LOCK = asyncio.Lock()
    return _QA_QUEUE_LOCK


def _qa_builtin_shots_by_set() -> dict[str, list[dict]]:
    """Canonical fixed Wave A/B/C + Intro shot catalog so headless post-wave auto-drain always uses fixed recipes."""
    def _s(set_key, set_title, tier, set_rating, rating, ftag, shot_role, tags, mode, recipe, prompt, is_rear=False):
        return {
            "setKey": set_key, "setTitle": set_title, "tier": tier, "setRating": set_rating,
            "rating": rating, "ftag": ftag, "shotRole": shot_role, "tags": tags,
            "mode": mode, "recipe": recipe, "prompt": prompt, "isRear": is_rear,
        }

    return {
        "intro-images": [
            _s("intro-images", "Intro Images", "free", "sfw", "sfw", "intro_1_candid", "selfie_casual", ["clothed", "casual", "selfie"], "sfw_keep", "sfw_snap",
               "Natural modern iPhone 15 upfront candid portrait in {room}: relaxed authentic expression in her exact signature outfit from the reference photo, warm daylight, clean natural hands and fingers, calm uncluttered background."),
            _s("intro-images", "Intro Images", "free", "sfw", "sfw", "intro_2_selfie", "selfie_casual", ["clothed", "casual", "selfie"], "sfw_keep", "sfw_snap",
               "Casual arm's-length front-camera modern iPhone 15 selfie in {room}: wearing her exact signature outfit from the reference photo, warm natural eye contact, relaxed pose, natural unretouched skin."),
            _s("intro-images", "Intro Images", "free", "sfw", "sfw", "intro_3_mirror", "selfie_casual", ["clothed", "casual", "selfie", "mirror"], "sfw_keep", "sfw_snap",
               "Casual full-waist bathroom or bedroom mirror selfie in {bath} holding a modern iPhone cleanly with relaxed natural five-finger grip, wearing her exact signature outfit from the reference photo, clean uncluttered mirror reflection."),
            _s("intro-images", "Intro Images", "free", "sfw", "sfw", "intro_4_cozy", "selfie_casual", ["clothed", "casual", "sitting"], "sfw_keep", "sfw_snap",
               "Relaxed three-quarter candid photo in {room}: seated comfortably in her exact signature outfit from the reference photo, natural warm indoor window light, relaxed visible five-finger hands, authentic grounded setting."),
        ],
        "v9-selfies": [
            _s("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_1_kissy_pov", "selfie_casual", ["selfie", "clothed", "casual"], "sfw_swap", "sfw_snap",
               "{pose_selfie_front}, wearing an opaque fitted cream ribbed crew-neck knit sweater covering her chest completely."),
            _s("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_2_damp_towel_kiss", "flushed_mirror_debrief", ["selfie", "towel", "mirror", "bathroom"], "sfw_swap", "sfw_snap",
               "Authentic arm's-length modern iPhone mirror selfie in {bath}: wrapped securely in a thick opaque white bath towel tucked snug across her upper chest covering her torso down to mid-thigh, damp post-shower hair, clean five-finger grip."),
            _s("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_3_morning_shirt", "gfe_morning_shirt", ["oversized_shirt", "morning_light", "gfe", "sitting"], "sfw_swap", "sfw_snap",
               "Warm morning-light candid in {room}: sitting cross-legged on messy bedsheets wearing solely an oversized opaque white cotton button-down dress shirt buttoned midway, both relaxed hands resting cleanly on her knees (two arms only, zero extra hands), warm sleepy smile."),
            _s("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_4_silk_slip_stretch", "selfie_casual", ["silk_slip", "clothed", "casual"], "sfw_swap", "sfw_snap",
               "{pose_selfie_mirror}, wearing a sleek opaque champagne satin slip dress covering her torso cleanly."),
        ],
        "v9-lingerie_thighs": [
            _s("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_1_stomach_elbows", "countdown_lace", ["lingerie", "bedroom"], "lingerie", "sfw_snap",
               "{pose_lingerie}."),
            _s("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_2_knees_up_lace", "countdown_lace", ["lingerie", "thighs"], "lingerie", "sfw_snap",
               "{pose_lingerie}."),
            _s("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_3_cleavage_lace", "countdown_lace", ["lingerie", "cleavage"], "lingerie", "sfw_snap",
               "{pose_lingerie}."),
            _s("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_4_rear_thong", "countdown_lace", ["lingerie", "thong", "stockings"], "lingerie", "sfw_snap",
               "{pose_lingerie}.", True),
        ],
        "v9-partner_pov": [
            _s("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_1_rev_cowgirl_white", "partner_pov_sex", ["pov", "cowgirl_pov", "ass", "white_partner"], "nude", "pov_cowgirl",
               f"reverse cowgirl position, vaginal penetration, first-person lying-back male POV looking up from the bed in {{room}}: she squats completely naked facing away straddling the hips of {_QA_WHITE_MAN}, glancing back over her bare shoulder as his thick erect fair-skinned white cock penetrates upward into her wet pussy.", True),
            _s("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_2_rev_cowgirl_bbc", "partner_pov_sex", ["pov", "cowgirl_pov", "ass", "bbc"], "nude", "pov_cowgirl",
               f"reverse cowgirl position, vaginal penetration, first-person lying-back male POV looking up from the bed in {{room}}: she squats completely naked facing away straddling the hips of {_QA_BLACK_MAN}, glancing back over her bare shoulder as his thick dark brown Black cock penetrates upward into her wet pussy.", True),
            _s("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_3_cowgirl_white", "partner_pov_sex", ["pov", "cowgirl_pov", "white_partner"], "nude", "pov_cowgirl",
               f"cowgirl position, vaginal penetration, first-person lying-back male POV looking up from the bed in {{room}}: she rides completely naked seated low and flush down onto the lap of {_QA_WHITE_MAN} with knees spread wide open, his thick erect fair-skinned white cock deeply buried inside her wet pussy (close hips-flush penetration contact), bare hands resting on his chest."),
            _s("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_4_cowgirl_bbc", "partner_pov_sex", ["pov", "cowgirl_pov", "bbc"], "nude", "pov_cowgirl",
               f"cowgirl position, vaginal penetration, first-person lying-back male POV looking up from the bed in {{room}}: she rides completely naked seated low and flush down onto the lap of {_QA_BLACK_MAN} with knees spread wide open, his thick dark brown Black cock deeply buried inside her wet pussy (close hips-flush penetration contact), bare hands resting on his chest."),
            _s("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_5_missionary_white", "partner_pov_sex", ["pov", "missionary_pov", "white_partner"], "nude", "pov",
               f"First-person missionary POV on the bed in {{room}}: she lies completely naked on her back with bare arms and bare hands gripping the sheets, legs wrapped wide around {_QA_WHITE_MAN} as his thick erect fair-skinned white cock thrusts deep inside her wet pussy, sultry eye contact up at the lens."),
            _s("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_6_missionary_bbc", "partner_pov_sex", ["pov", "missionary_pov", "bbc"], "nude", "pov",
               f"First-person missionary POV on the bed in {{room}}: she lies completely naked on her back with bare arms and bare hands gripping the sheets, legs wrapped wide around {_QA_BLACK_MAN} as his thick dark brown Black cock thrusts deep inside her wet pussy, sultry eye contact up at the lens."),
            _s("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_7_doggy_white", "partner_pov_sex", ["pov", "doggy", "white_partner"], "nude", "pov_doggy",
               "Strict rear-from-behind first-person doggy POV looking down over her arched bare back on the bed in {room}: completely naked on all fours facing away with bare hands braced on sheets, fair-skinned white male hands gripping her bare hips while his erect fair-skinned white cock penetrates her wet pussy from behind, glancing back over her bare shoulder.", True),
            _s("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_8_doggy_bbc", "partner_pov_sex", ["pov", "doggy", "bbc"], "nude", "pov_doggy",
               "Strict rear-from-behind first-person doggy POV looking down over her arched bare back on the bed in {room}: completely naked on all fours facing away with bare hands braced on sheets, deep dark-brown Black male hands gripping her bare hips while his thick dark brown Black cock penetrates her wet pussy from behind, glancing back over her bare shoulder.", True),
        ],
        "v9-pov_oral_finish": [
            _s("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_1_deepthroat_white", "pov_oral_finish", ["pov", "oral_pov", "white_partner"], "nude", "pov",
               f"Close-up first-person male POV looking down in {{room}}: she kneels completely naked sucking deeply on the thick erect fair-skinned white cock of {_QA_WHITE_MAN} with bare fingers gripping the base and watery eyes staring straight up through her lashes."),
            _s("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_2_deepthroat_bbc", "pov_oral_finish", ["pov", "oral_pov", "bbc"], "nude", "pov",
               f"Close-up first-person male POV looking down in {{room}}: she kneels completely naked sucking deeply on the thick dark brown Black cock of {_QA_BLACK_MAN} with bare fingers gripping the base and watery eyes staring straight up through her lashes."),
            _s("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_3_titjob_white", "pov_oral_finish", ["pov", "titjob_pov", "white_partner"], "nude", "pov",
               f"First-person POV looking down in {{room}}: she kneels completely naked pressing her bare natural breasts together with both bare hands around the thick erect fair-skinned white cock of {_QA_WHITE_MAN}, tongue teasing the tip while locking eye contact up at the camera."),
            _s("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_4_titjob_bbc", "pov_oral_finish", ["pov", "titjob_pov", "bbc"], "nude", "pov",
               f"First-person POV looking down in {{room}}: she kneels completely naked pressing her bare natural breasts together with both bare hands around the thick dark brown Black cock of {_QA_BLACK_MAN}, tongue teasing the tip while locking eye contact up at the camera."),
            _s("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_5_finish_white", "pov_oral_finish", ["pov", "oral_pov", "cum_finish", "white_partner"], "nude", "pov_cum",
               f"Close-up first-person POV looking down in {{room}}: she kneels completely naked with thick glistening white cum splashed across her lips, cheeks, and bare chest right after sucking off {_QA_WHITE_MAN}, tongue slightly out gazing straight up at the lens."),
            _s("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_6_finish_bbc", "pov_oral_finish", ["pov", "oral_pov", "cum_finish", "bbc"], "nude", "pov_cum",
               f"Close-up first-person POV looking down in {{room}}: she kneels completely naked with thick glistening white cum splashed across her lips, cheeks, and bare chest right after sucking off {_QA_BLACK_MAN}, tongue slightly out gazing straight up at the lens."),
        ],
        "v9-cuckold": [
            _s("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_1_doggy_white", "cuckold_pov_glance", ["cuckold_pov", "doggy", "white_partner"], "nude", "pov_doggy",
               f"Voyeuristic bedroom spectator POV from the side of the bed in {{room}}: completely naked on all fours with bare arms and bare hands on sheets getting fucked doggy-style by {_QA_WHITE_MAN}, turning her head toward the viewer with a teasing smirk.", True),
            _s("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_2_doggy_bbc", "cuckold_pov_glance", ["cuckold_pov", "doggy", "bbc"], "nude", "pov_doggy",
               f"Voyeuristic bedroom spectator POV from the side of the bed in {{room}}: completely naked on all fours with bare arms and bare hands on sheets getting fucked doggy-style by {_QA_BLACK_MAN}, turning her head toward the viewer with a teasing smirk.", True),
            _s("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_3_cowgirl_white", "cuckold_pov_glance", ["cuckold_pov", "cowgirl_pov", "white_partner"], "nude", "pov_cowgirl",
               f"cowgirl position, vaginal penetration, three-quarter side-angle bedroom spectator POV beside the bed in {{room}}: rides completely naked upright with bare hands on top of {_QA_WHITE_MAN} lying beneath her, glancing sideways toward the cuckold viewer with a teasing smirk."),
            _s("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_4_cowgirl_bbc", "cuckold_pov_glance", ["cuckold_pov", "cowgirl_pov", "bbc"], "nude", "pov_cowgirl",
               f"cowgirl position, vaginal penetration, three-quarter side-angle bedroom spectator POV beside the bed in {{room}}: rides completely naked upright with bare hands on top of {_QA_BLACK_MAN} lying beneath her, glancing sideways toward the cuckold viewer with a teasing smirk."),
            _s("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_5_missionary_white", "cuckold_pov_glance", ["cuckold_pov", "missionary_pov", "white_partner"], "nude", "cuck_clean",
               f"Wide side-angle corner-of-the-room cuckold voyeur POV from a chair across the bedroom in {{room}}: in side profile across the rumpled bed, she lies completely naked on her back with bare arms as {_QA_WHITE_MAN} kneels between her thighs thrusting missionary-style, she turns her head sideways straight toward the corner viewer with a breathless teasing smirk."),
            _s("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_6_missionary_bbc", "cuckold_pov_glance", ["cuckold_pov", "missionary_pov", "bbc"], "nude", "cuck_clean",
               f"Wide side-angle corner-of-the-room cuckold voyeur POV from a chair across the bedroom in {{room}}: in side profile across the rumpled bed, she lies completely naked on her back with bare arms as {_QA_BLACK_MAN} kneels between her thighs thrusting missionary-style, she turns her head sideways straight toward the corner viewer with a breathless teasing smirk."),
        ],
        "v9-cum_finishes": [
            _s("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_1_tongue_target", "pov_oral_finish", ["pov", "facial_target", "tongue_out"], "nude", "clean_target",
               "Close-up overhead male POV looking down in {room}: kneels completely naked upright tilting her face straight up with mouth open wide and glossy tongue out waiting for a facial, bare hands framing her bare breasts."),
            _s("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_2_cum_tongue_facial", "pov_oral_finish", ["pov", "cum_finish", "tongue_out"], "nude", "combo_c",
               "Close-up overhead male POV looking down in {room}: kneels completely naked tilting her face straight up with mouth open and tongue out coated in thick glistening white cum ropes dripping across her cheeks, lips, and bare breasts."),
            _s("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_3_doggy_creampie", "explicit_solo_peak", ["doggy", "creampie", "cum_finish"], "nude", "solo_creampie",
               "{pose_doggy_creampie}", True),
            _s("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_4_missionary_creampie", "explicit_solo_peak", ["spread", "creampie", "cum_finish"], "nude", "solo_creampie",
               "Candid bedroom POV on the bed in {room}: reclines completely naked on her back with knees drawn wide open showing thick glistening white creampie cum pooling and dripping from her wet pussy onto the sheets."),
            _s("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_5_cum_tits_pov", "pov_oral_finish", ["pov", "cum_finish", "breasts_bare", "kneeling"], "nude", "combo_c",
               "Close-up overhead male POV looking down in {room}: kneels completely naked pressing her bare breasts together with bare hands as thick glistening white cum coats her cleavage, bare nipples, and upper chest, flushed cheeks gazing up."),
            _s("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_6_cum_aftermath_pov", "pov_oral_finish", ["pov", "cum_finish", "facial_target", "tongue_out"], "nude", "combo_c",
               "Intimate close-up bedroom POV in {room}: kneels completely naked after climax with glistening white cum trails on her parted lower lip, chin, and collarbone, licking her lips looking right up into the lens."),
        ],
        "v9-chastity_cuck": [
            _s("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "suggestive", "chastity_1_keyholder_solo", "joi_wait_gaze", ["chastity_keyholder", "dominant_pose"], "lingerie", "keyholder",
               "Low-angle keyholder bedroom POV in {room}: seated confidently on bed wearing solely {lingerie} directly on bare skin, dangling a tiny metallic silver padlock key between two bare fingers toward the camera with {attitude}."),
            _s("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "explicit", "chastity_2_keyholder_white_man", "cuckold_pov_glance", ["cuckold_pov", "chastity_keyholder", "white_partner"], "nude", "cuck_clean",
               f"Bedroom spectator POV in {{room}}: stands completely naked beside {_QA_WHITE_MAN} with one bare arm over his shoulder while her other bare hand holds up a tiny metallic silver padlock key toward the camera with a teasing superior smirk (clean two-person framing)."),
            _s("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "explicit", "chastity_3_keyholder_bbc_man", "cuckold_pov_glance", ["cuckold_pov", "chastity_keyholder", "bbc"], "nude", "cuck_clean",
               f"Bedroom spectator POV in {{room}}: stands completely naked beside {_QA_BLACK_MAN} with one bare arm over his broad dark-skinned shoulder while her other bare hand dangles a tiny metallic silver padlock key toward the camera with a wicked smug smirk (clean two-person framing)."),
            _s("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "explicit", "chastity_4_denied_corner_voyeur", "cuckold_pov_glance", ["cuckold_pov", "chastity_keyholder", "dominant_pose", "bbc"], "nude", "cuck_clean",
               f"Corner-of-the-room denied keyholder voyeur POV in {{room}}: across the rumpled bed she kneels completely naked beside {_QA_BLACK_MAN} (clean two-person framing, zero extra limbs), leaning forward to dangle a small metallic silver chastity padlock and key right toward the denied viewer with a mocking smug smile."),
        ],
    }


def _qa_queue_default() -> dict:
    return {
        "auto_run_after_waves": True,
        "sample_only_default": True,
        "last_drain_at": None,
        "items": [],
    }


def _qa_queue_load() -> dict:
    raw = _state_json("qa_fix_queue", None)
    if not isinstance(raw, dict):
        return _qa_queue_default()
    items = [x for x in (raw.get("items") or []) if isinstance(x, dict) and x.get("id")]
    return {
        "auto_run_after_waves": bool(raw.get("auto_run_after_waves", True)),
        "sample_only_default": bool(raw.get("sample_only_default", True)),
        "last_drain_at": raw.get("last_drain_at"),
        "items": items,
    }


def _qa_queue_save(data: dict) -> None:
    _state_write("qa_fix_queue", {
        "auto_run_after_waves": bool(data.get("auto_run_after_waves", True)),
        "sample_only_default": bool(data.get("sample_only_default", True)),
        "last_drain_at": data.get("last_drain_at"),
        "items": data.get("items") or [],
    })


def _qa_queue_public(data: dict) -> dict:
    items = data.get("items") or []
    counts = {"total": len(items), "queued": 0, "running": 0, "sample_ready": 0, "done": 0, "error": 0}
    for it in items:
        st = str(it.get("status") or "queued")
        if st in counts:
            counts[st] += 1
    active = _QA_ACTIVE_RUN_ID if (_QA_ACTIVE_RUN_ID and WAVE_RUNS.get(_QA_ACTIVE_RUN_ID, {}).get("status") in ("running", "paused")) else None
    return {
        "auto_run_after_waves": bool(data.get("auto_run_after_waves", True)),
        "sample_only_default": bool(data.get("sample_only_default", True)),
        "running": active is not None,
        "active_run_id": active,
        "last_drain_at": data.get("last_drain_at"),
        "counts": counts,
        "items": items,
    }


def _qa_normalize_new_item(raw: dict, default_sample: bool) -> dict | None:
    char_name = str(raw.get("char_name") or raw.get("character") or "").strip()
    set_key = str(raw.get("set_key") or raw.get("setKey") or "").strip()
    if not char_name or not set_key:
        return None
    slots = sorted({int(x) for x in (raw.get("slots") or []) if str(x).isdigit() and int(x) > 0})
    ftags = [str(x).strip() for x in (raw.get("ftags") or []) if str(x).strip()]
    defects = sorted({str(x).strip().lower() for x in (raw.get("defects") or []) if str(x).strip()})
    reason = str(raw.get("reason") or raw.get("review_note") or "").strip()[:400]
    fix_note = str(raw.get("fix_note") or raw.get("fixNote") or "").strip()[:400]
    blob = f"{reason} {fix_note} {' '.join(defects)}".lower()
    auto_cutout = bool(re.search(r"white_glove|glove|outfit_hallucination|dust|cutout|lingerie_over_shirt", blob))
    rebuild_cutout = bool(raw["rebuild_cutout"]) if "rebuild_cutout" in raw else auto_cutout
    sample_mode = bool(raw["sample_mode"]) if "sample_mode" in raw else default_sample
    now = int(time.time())
    return {
        "id": str(raw.get("id") or f"qafix_{uuid.uuid4().hex[:10]}"),
        "char_id": raw.get("char_id") or None,
        "char_name": char_name,
        "set_key": set_key,
        "set_id": raw.get("set_id") or raw.get("setId") or None,
        "slots": slots,
        "ftags": ftags,
        "reason": reason or "Flagged by QA for regeneration",
        "defects": defects,
        "fix_note": fix_note,
        "rebuild_cutout": rebuild_cutout,
        "sample_mode": sample_mode,
        "status": "queued",
        "source": str(raw.get("source") or "manual") if raw.get("source") in ("urgf_review", "qa_agent", "manual") else "manual",
        "sample_sheet": None,
        "outputs": [],
        "added_at": now,
        "updated_at": now,
        "last_run_id": None,
        "error": None,
    }


def _qa_merge_items(data: dict, incoming: list[dict]) -> tuple[int, int]:
    """Deduplicate by (char_name.lower(), set_key.lower()) when existing item is not done; merge slots/defects."""
    items = list(data.get("items") or [])
    default_sample = bool(data.get("sample_only_default", True))
    added = 0
    merged = 0
    for raw in incoming:
        if not isinstance(raw, dict):
            continue
        norm = _qa_normalize_new_item(raw, default_sample)
        if not norm:
            continue
        k = (norm["char_name"].lower(), norm["set_key"].lower())
        hit = next((it for it in items if (str(it.get("char_name", "")).lower(), str(it.get("set_key", "")).lower()) == k), None)
        if hit is not None:
            hit["slots"] = sorted(set(hit.get("slots") or []) | set(norm["slots"]))
            hit["ftags"] = list(dict.fromkeys([*(hit.get("ftags") or []), *norm["ftags"]]))
            hit["defects"] = sorted(set(hit.get("defects") or []) | set(norm["defects"]))
            if norm["reason"] and norm["reason"] not in str(hit.get("reason") or ""):
                hit["reason"] = f"{hit.get('reason') or ''}; {norm['reason']}".strip("; ")[:400]
            if norm["fix_note"]:
                hit["fix_note"] = norm["fix_note"]
            hit["rebuild_cutout"] = bool(hit.get("rebuild_cutout")) or norm["rebuild_cutout"]
            if norm.get("set_id") and not hit.get("set_id"):
                hit["set_id"] = norm["set_id"]
            if norm.get("char_id") and not hit.get("char_id"):
                hit["char_id"] = norm["char_id"]
            if hit.get("status") in ("done", "error", "sample_ready"):
                hit["status"] = "queued"
                hit["error"] = None
            hit["updated_at"] = int(time.time())
            merged += 1
        else:
            items.append(norm)
            added += 1
    data["items"] = items
    return added, merged


def _qa_purge_cached_cutouts(slug: str) -> int:
    """Remove cached clothed/neutral/nude cutouts in studio/_work so a fresh bare-hands cutout is built."""
    work_dir = os.path.join(OUTPUT, "studio", "_work")
    if not os.path.isdir(work_dir):
        return 0
    prefixes = ("wave_nude", "cosA_nude", "cosB_nude", "cosC_nude", "wave_neutral", "cosA_neutral", "wave_cut", "cosA_cut", "cosB_cut", "cosC_cut")
    removed = 0
    for fn in list(os.listdir(work_dir)):
        if any(fn.startswith(f"{p}_{slug}_") for p in prefixes):
            try:
                os.remove(os.path.join(work_dir, fn))
                removed += 1
            except OSError:
                pass
    return removed


def _qa_resolve_item_shots(item: dict, shots_catalog: list[dict] | None = None) -> list[dict]:
    """Resolve ONLY the rejected slot(s) for a QA fix item from the fixed recipe catalog."""
    set_key = str(item.get("set_key") or "").strip().lower()
    base_key = re.sub(r"-r\d+$", "", set_key)
    pool: list[dict] = []
    if shots_catalog:
        pool = [s for s in shots_catalog if isinstance(s, dict) and str(s.get("setKey") or "").strip().lower() in (set_key, base_key)]
    if not pool:
        builtin = _qa_builtin_shots_by_set()
        pool = list(builtin.get(base_key) or builtin.get(set_key) or [])
    if not pool:
        return []
    want_ftags = {str(x).strip().lower() for x in (item.get("ftags") or []) if str(x).strip()}
    if want_ftags:
        chosen = [s for s in pool if str(s.get("ftag") or "").strip().lower() in want_ftags]
        if chosen:
            return chosen
    slots = [int(x) for x in (item.get("slots") or []) if str(x).isdigit() and int(x) >= 1]
    if slots:
        chosen = [pool[i - 1] for i in slots if 1 <= i <= len(pool)]
        if chosen:
            return chosen
    return pool


def _qa_stitch_sample_sheet(
    char_name: str,
    slug: str,
    set_key: str,
    ref_path: str | None,
    outputs: list[tuple[str, str]],
    defects: list[str],
    reason: str,
) -> dict | None:
    """Stitch a labeled [REF] + [FIX #N] sample contact sheet into output/studio/qa_samples/ for visual QA."""
    try:
        from PIL import Image, ImageDraw, ImageFont, ImageOps
    except ImportError:
        return None
    sample_dir = os.path.join(OUTPUT, "studio", "qa_samples")
    os.makedirs(sample_dir, exist_ok=True)
    tiles: list[tuple[str, str, bool]] = []
    if ref_path and os.path.isfile(ref_path):
        tiles.append(("[REF] Canonical", ref_path, True))
    for lbl, p in outputs:
        if p and os.path.isfile(p):
            tiles.append((lbl, p, False))
    if not tiles:
        return None
    cols = min(4, len(tiles))
    rows = (len(tiles) + cols - 1) // cols
    tw, th, pad, hdr_h = 380, 506, 14, 78
    cw = pad + cols * (tw + pad)
    ch = hdr_h + pad + rows * (th + 28 + pad)
    canvas = Image.new("RGB", (cw, ch), (16, 18, 24))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()
    draw.rectangle([(0, 0), (cw, hdr_h)], fill=(26, 30, 40))
    draw.text((pad, 12), f"QA FIX SAMPLE  |  {char_name}  -  {set_key}  ({len(outputs)} fixed shot{'s' if len(outputs) != 1 else ''})", fill=(245, 248, 255), font=font)
    draw.text((pad, 34), f"Defects fixed: {', '.join(defects[:8]) or 'regen'}", fill=(251, 191, 36), font=font)
    draw.text((pad, 54), f"Note: {reason[:120]}", fill=(180, 194, 214), font=font)
    for idx, (lbl, path, is_ref) in enumerate(tiles):
        r, c = idx // cols, idx % cols
        x0 = pad + c * (tw + pad)
        y0 = hdr_h + pad + r * (th + 28 + pad)
        col = (56, 189, 248) if is_ref else (34, 197, 94)
        draw.rectangle([(x0, y0), (x0 + tw, y0 + th + 24)], fill=(24, 28, 36), outline=col, width=3)
        try:
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((tw - 6, th - 6), Image.Resampling.LANCZOS)
                canvas.paste(im, (x0 + (tw - im.width) // 2, y0 + 24 + (th - im.height) // 2))
        except Exception:
            pass
        draw.rectangle([(x0 + 4, y0 + 4), (x0 + 180, y0 + 24)], fill=(14, 116, 144) if is_ref else (22, 101, 52))
        draw.text((x0 + 10, y0 + 8), lbl[:28], fill=(255, 255, 255), font=font)
    fname = f"qafix_{slug}_{re.sub(r'[^a-z0-9_-]+', '_', set_key.lower())}_{int(time.time())}.jpg"
    out_p = os.path.join(sample_dir, fname)
    canvas.save(out_p, format="JPEG", quality=88, optimize=True)
    return {"filename": fname, "subfolder": "studio/qa_samples", "type": "output"}


def _qa_maybe_auto_drain_after_wave(finished_run: dict) -> None:
    """When any normal wave finishes, auto-launch the QA Fix Queue if enabled and items are queued."""
    global _QA_ACTIVE_RUN_ID
    data = _qa_queue_load()
    if not data.get("auto_run_after_waves", True):
        return
    queued = [it for it in (data.get("items") or []) if it.get("status") == "queued"]
    if not queued:
        return
    if any(r.get("status") in ("running", "paused") and r.get("id") != finished_run.get("id") for r in WAVE_RUNS.values()):
        return
    _wave_log(finished_run, f"All waves done — auto-starting QA Fix Queue ({len(queued)} rejected set(s) queued for repair + samples)")
    _spawn(_qa_queue_drain_task(sample_mode=bool(data.get("sample_only_default", True)), trigger="after_wave"))


async def _qa_queue_drain_task(
    sample_mode: bool | None = None,
    item_ids: list[str] | None = None,
    auto_push: bool = False,
    shots_catalog: list[dict] | None = None,
    trigger: str = "manual",
) -> dict | None:
    """Run queued QA rejections sequentially on ComfyUI, rebuild flagged cutouts, and emit labeled sample sheets."""
    global _QA_ACTIVE_RUN_ID
    async with _qa_lock():
        data = _qa_queue_load()
        eff_sample = bool(data.get("sample_only_default", True)) if sample_mode is None else bool(sample_mode)
        want_ids = set(item_ids or [])
        targets = [
            it for it in (data.get("items") or [])
            if (it.get("id") in want_ids if want_ids else it.get("status") == "queued")
        ]
        if not targets:
            return None
        try:
            all_chars = json.load(open(CHAR_FILE))
        except (OSError, ValueError):
            all_chars = []
        by_id = {str(c.get("id")): c for c in all_chars if isinstance(c, dict) and c.get("id")}
        by_name = {}
        for c in all_chars:
            if not isinstance(c, dict):
                continue
            for nm in (c.get("name"), (c.get("site") or {}).get("name")):
                if nm:
                    by_name[str(nm).strip().lower()] = c

        resolved_jobs: list[tuple[dict, dict, list[dict]]] = []
        for it in targets:
            c = by_id.get(str(it.get("char_id") or "")) or by_name.get(str(it.get("char_name") or "").strip().lower())
            shots = _qa_resolve_item_shots(it, shots_catalog)
            if not c or not shots:
                it["status"] = "error"
                it["error"] = "Character not found in Studio" if not c else f"No recipe found for {it.get('set_key')}"
                it["updated_at"] = int(time.time())
                continue
            resolved_jobs.append((it, c, shots))
        _qa_queue_save(data)
        if not resolved_jobs:
            return None

        wid = f"qafix_{uuid.uuid4().hex[:8]}"
        ev = asyncio.Event()
        ev.set()
        total_shots = sum(len(shs) for _, _, shs in resolved_jobs)
        entries = [
            {
                "id": str(c.get("id") or it["id"]),
                "name": f"{it['char_name']} · {it['set_key']}",
                "is_quick": False,
                "status": "waiting",
                "step": "queued",
                "done_shots": 0,
                "total_shots": len(shs),
                "pushed": False,
                "_qa_item_id": it["id"],
            }
            for it, c, shs in resolved_jobs
        ]
        run = {
            "id": wid,
            "wave_id": "qa_fix_queue",
            "wave_name": f"QA Fix Queue ({'Samples' if eff_sample else 'Repair & Push'} · {trigger})",
            "status": "running",
            "stage": "starting",
            "stage_detail": f"Preparing {len(resolved_jobs)} QA fix item(s) ({total_shots} rejected shot(s))…",
            "speed_badges": ["QA Auto-Fix", "Sample Sheets" if eff_sample else "Auto-Replace"],
            "started_at": time.time(),
            "ended_at": None,
            "gpus": _wave_detect_gpus(),
            "done_chars": 0,
            "total_chars": len(resolved_jobs),
            "failed_chars": 0,
            "pushed_chars": 0,
            "done_shots": 0,
            "total_shots": total_shots,
            "chars": entries,
            "shots": [],
            "global_prefix": "",
            "global_suffix": "",
            "options": {"sample_mode": eff_sample, "auto_push": auto_push},
            "recent_outputs": [],
            "log": [],
            "cancelled": False,
            "_resume": ev,
            "_pids": set(),
        }
        WAVE_RUNS[wid] = run
        _QA_ACTIVE_RUN_ID = wid

    async def _execute():
        ws: _WaveComfyWS | None = None
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=420)) as session:
                env = await _wave_comfy_info(session)
                ws = _WaveComfyWS(session, f"qafix_{wid}")
                ws.start()
                use_sam3 = bool(env.get("has_sam3"))
                for job_idx, (it, c, shots) in enumerate(resolved_jobs):
                    entry = entries[job_idx]
                    await _wave_wait_if_paused(run)
                    if run.get("cancelled"):
                        entry.update(status="cancelled", step="cancelled")
                        break
                    disp = str((c.get("site") or {}).get("name") or c.get("name") or it["char_name"]).strip()
                    slug = re.sub(r"[^a-z0-9]+", "_", disp.lower()).strip("_") or "char"
                    async with _qa_lock():
                        cur_q = _qa_queue_load()
                        for qit in cur_q["items"]:
                            if qit.get("id") == it["id"]:
                                qit["status"] = "running"
                                qit["last_run_id"] = wid
                                qit["updated_at"] = int(time.time())
                        _qa_queue_save(cur_q)
                    entry.update(status="running", step="cutouts")
                    _wave_log(run, f"FIX {disp} · {it['set_key']} ({len(shots)} shot(s), rebuild_cutout={it['rebuild_cutout']}, sample={eff_sample})")
                    try:
                        ref = c.get("front") or c.get("cover") or c.get("ref")
                        if not ref:
                            raise RuntimeError("Missing character front/cover reference image")
                        await _cloud_ensure_ref(ref)
                        base_inp = await asyncio.to_thread(_wave_to_input_local, ref)
                        ref_local = safe_join(folder(ref.get("type", "output")), ref.get("subfolder", ""), ref["filename"])
                        dna = _wave_classify_dna(c, True, "")
                        needs_nude = any(str(s.get("mode") or "nude") != "sfw_keep" for s in shots)
                        if it.get("rebuild_cutout"):
                            purged = _qa_purge_cached_cutouts(slug)
                            _wave_log(run, f"Purged {purged} stale cutout(s) for {disp} -> rebuilding bare-hands cutout")
                            hit_cut, hit_nude = None, None
                        else:
                            hit_cut, hit_nude = _wave_find_cached_cutouts(slug, True, needs_nude)
                        if hit_cut:
                            cut_inp = await asyncio.to_thread(_wave_to_input_local, hit_cut)
                        else:
                            cut_ref = _wave_first_image(await _wave_queue_and_wait(session, _wave_birefnet_graph(base_inp, slug), run, 180, ws=ws))
                            if not cut_ref:
                                raise RuntimeError("BiRefNet cutout returned no image")
                            orig_cut_inp = await asyncio.to_thread(_wave_to_input_local, cut_ref)
                            neut_ref = _wave_first_image(await _wave_queue_and_wait(session, _wave_neutral_cutout_graph(orig_cut_inp, slug, dna, env), run, 240, ws=ws))
                            cut_inp = await asyncio.to_thread(_wave_to_input_local, neut_ref or cut_ref)
                        nude_inp = None
                        if needs_nude:
                            if hit_nude:
                                nude_inp = await asyncio.to_thread(_wave_to_input_local, hit_nude)
                            else:
                                nude_ref = _wave_first_image(await _wave_queue_and_wait(session, _wave_nude_cutout_graph(cut_inp, slug, dna, env), run, 240, ws=ws))
                                if not nude_ref:
                                    raise RuntimeError("Nude cutout returned no image")
                                nude_inp = await asyncio.to_thread(_wave_to_input_local, nude_ref)

                        entry["step"] = "generating"
                        run["stage"] = "generating"
                        run["stage_detail"] = f"Fixing {disp} · {it['set_key']} ({job_idx + 1}/{len(resolved_jobs)})"
                        out_refs: list[dict] = []
                        sheet_inputs: list[tuple[str, str]] = []
                        by_set: dict[str, dict] = {}
                        used_poses_qa: dict[str, set[int]] = {}
                        for s_idx, sh in enumerate(shots):
                            await _wave_wait_if_paused(run)
                            if run.get("cancelled"):
                                raise asyncio.CancelledError("qa fix cancelled")
                            ftag = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(sh.get("ftag") or f"fix_{s_idx + 1}")).strip("_")[:48]
                            ref_use = cut_inp if str(sh.get("mode") or "nude") in ("sfw_keep", "cosplay_kink") else (nude_inp or cut_inp)
                            seed = random.randint(1, 2**31 - 1)
                            resolved_prompt = _wave_fill_tokens(
                                str(sh.get("prompt") or ""), dna, bool(sh.get("isRear")),
                                slug=slug, ftag=ftag, used_poses=used_poses_qa, salt=seed,
                            )
                            sub_pref = f"studio/qa_samples/{slug}/{disp}_fix_{ftag}" if eff_sample else f"studio/packs/{slug}/{disp}_{ftag}"
                            raw_pref = f"studio/_work/qafix_raw_{slug}_{ftag}"
                            img_ref = _wave_first_image(await _wave_queue_and_wait(
                                session,
                                _wave_build_shot_graph(ref_use, sh, resolved_prompt, dna, env, {"body_polish": True}, "", "", seed, raw_pref if use_sam3 else sub_pref),
                                run, 360, ws=ws,
                            ))
                            if not img_ref:
                                raise RuntimeError(f"{ftag}: ComfyUI returned no image")
                            locked = img_ref
                            if use_sam3:
                                try:
                                    locked = await _wave_sam3_face_lock(
                                        session, run, img_ref, cut_inp, env, seed, sub_pref,
                                        ws=ws, expr=_wave_expr_profile(sh),
                                    )
                                except Exception:  # noqa: BLE001
                                    locked = img_ref
                            clean_ref = {"filename": locked["filename"], "subfolder": locked.get("subfolder", ""), "type": locked.get("type", "output")}
                            out_refs.append(clean_ref)
                            local_img = safe_join(OUTPUT, clean_ref["subfolder"], clean_ref["filename"])
                            slot_num = it["slots"][s_idx] if s_idx < len(it.get("slots") or []) else (s_idx + 1)
                            sheet_inputs.append((f"[FIX #{slot_num}] {ftag}", local_img))
                            await _wave_tag_catalog(str(c.get("id") or ""), disp, clean_ref, f"QA Fix · {disp} · {ftag}", resolved_prompt)
                            sk = str(sh.get("setKey") or it["set_key"])
                            item_meta = {
                                **clean_ref,
                                "rating": str(sh.get("rating") or "explicit"),
                                "tags": [str(t).strip() for t in (sh.get("tags") or []) if str(t).strip()],
                                **({"shot_role": str(sh["shotRole"])} if sh.get("shotRole") else {}),
                                **({"studio_slot_id": str(ftag)} if ftag else {}),
                                "slot_num": slot_num,
                            }
                            by_set.setdefault(sk, {"set_key": sk, "title": str(sh.get("setTitle") or sk), "tier": str(sh.get("tier") or "premium"), "rating": str(sh.get("setRating") or "explicit"), "items": []})["items"].append(item_meta)
                            entry["done_shots"] += 1
                            run["done_shots"] += 1
                            run["recent_outputs"] = (run.get("recent_outputs") or [])[-23:] + [{**clean_ref, "char": disp, "ftag": ftag, "set_key": sk}]

                        sample_sheet = await asyncio.to_thread(
                            _qa_stitch_sample_sheet, disp, slug, it["set_key"], ref_local, sheet_inputs, it.get("defects") or [], it.get("reason") or "",
                        )
                        all_item_metas = [im for meta in by_set.values() for im in meta["items"]]
                        if not eff_sample and c.get("id"):
                            await _qa_swap_char_set_slots(str(c["id"]), it["set_key"], all_item_metas, meta_fallback=next(iter(by_set.values()), None))
                        async with _qa_lock():
                            cur_q = _qa_queue_load()
                            for qit in cur_q["items"]:
                                if qit.get("id") == it["id"]:
                                    qit["status"] = "sample_ready" if eff_sample else "done"
                                    qit["char_id"] = str(c.get("id") or qit.get("char_id") or "")
                                    qit["sample_sheet"] = sample_sheet
                                    qit["outputs"] = out_refs
                                    qit["output_items"] = all_item_metas
                                    qit["set_meta"] = {k: v for k, v in next(iter(by_set.values()), {}).items() if k != "items"}
                                    qit["error"] = None
                                    qit["updated_at"] = int(time.time())
                            cur_q["last_drain_at"] = int(time.time())
                            _qa_queue_save(cur_q)
                        entry.update(status="done", step="sample_ready" if eff_sample else "done")
                        run["done_chars"] += 1
                        _wave_log(run, f"{'SAMPLE READY' if eff_sample else 'FIXED'}: {disp} · {it['set_key']} ({len(out_refs)} shot(s))")
                    except asyncio.CancelledError:
                        entry.update(status="cancelled", step="cancelled")
                        raise
                    except Exception as exc:  # noqa: BLE001
                        entry.update(status="error", step="error", error=str(exc)[:260])
                        run["failed_chars"] += 1
                        async with _qa_lock():
                            cur_q = _qa_queue_load()
                            for qit in cur_q["items"]:
                                if qit.get("id") == it["id"]:
                                    qit["status"] = "error"
                                    qit["error"] = str(exc)[:260]
                                    qit["updated_at"] = int(time.time())
                            _qa_queue_save(cur_q)
                        _wave_log(run, f"FAIL QA FIX {disp} · {it['set_key']}: {str(exc)[:220]}")
            run["status"] = "cancelled" if run.get("cancelled") else "done"
            run["stage"] = run["status"]
            run["stage_detail"] = f"QA Fix Queue {run['status']} · {run['done_shots']}/{run['total_shots']} shots"
        except asyncio.CancelledError:
            run["status"] = "cancelled"
            run["stage"] = "cancelled"
        except Exception as exc:  # noqa: BLE001
            run["status"] = "error"
            run["stage"] = "error"
            run["error"] = str(exc)[:300]
        finally:
            if ws is not None:
                await ws.close()
            run["ended_at"] = time.time()

    run["_task"] = _spawn(_execute())
    return run


async def qa_queue_get(_req):
    return web.json_response(_qa_queue_public(_qa_queue_load()))


async def qa_queue_add(req):
    d = await req.json()
    incoming = d.get("items") if isinstance(d, dict) and isinstance(d.get("items"), list) else ([d] if isinstance(d, dict) else [])
    if not incoming:
        return web.json_response({"error": "Provide at least one item ({char_name, set_key, ...})"}, status=400)
    async with _qa_lock():
        data = _qa_queue_load()
        added, merged = _qa_merge_items(data, incoming)
        _qa_queue_save(data)
    return web.json_response({**_qa_queue_public(data), "added": added, "merged": merged})


async def qa_queue_sync_urgf(_req):
    cfg = _site_cfg()
    if not cfg.get("url") or not cfg.get("key"):
        return web.json_response({"error": "Site not connected (set URL & factory key in Your site)."}, status=400)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as s:
        code, res = await _site_call(s, "GET", "/work-queue")
        if code == 404:
            code, res = await _site_call(s, "GET", "/review/work-queue")
        if code >= 400 or not isinstance(res, dict):
            return web.json_response({"error": f"UrGF work-queue returned {code}: {_site_err(res)}"}, status=502)
    needs_regen = res.get("needs_regen") or []
    incoming = []
    for entry in needs_regen:
        if not isinstance(entry, dict):
            continue
        char_name = str(entry.get("character_name") or entry.get("name") or "").strip()
        set_key = str(entry.get("set_key") or "").strip()
        if not char_name or not set_key:
            continue
        note = str(entry.get("review_note") or "").strip()
        regen_items = entry.get("flagged_items") or entry.get("regen_items") or []
        slots = [int(it["index"]) for it in regen_items if isinstance(it, dict) and str(it.get("index", "")).isdigit() and int(it["index"]) > 0]
        ftags = list(dict.fromkeys(
            str(it.get("studio_slot_id") or "").strip()
            for it in [*regen_items, *(entry.get("dropped_items") or [])]
            if isinstance(it, dict) and str(it.get("studio_slot_id") or "").strip()
        ))
        item_notes = [str(it.get("regen_note") or "").strip() for it in regen_items if isinstance(it, dict) and it.get("regen_note")]
        dropped = entry.get("dropped_items") or []
        drop_reasons = [str(d.get("reason") or "").strip() for d in dropped if isinstance(d, dict) and d.get("reason")]
        reason = "; ".join([x for x in [note, *item_notes] if x]) or "Flagged needs_regen in UrGF /review"
        incoming.append({
            "char_name": char_name,
            "set_key": set_key,
            "set_id": entry.get("set_id"),
            "slots": slots,
            "ftags": ftags,
            "reason": reason,
            "defects": sorted({*drop_reasons, *(str(r) for r in (entry.get("dropped_reasons") or []) if r)}),
            "source": "urgf_review",
        })
    async with _qa_lock():
        data = _qa_queue_load()
        added, merged = _qa_merge_items(data, incoming)
        _qa_queue_save(data)
    return web.json_response({**_qa_queue_public(data), "added": added, "merged": merged, "urgf_regen_count": len(needs_regen)})


async def qa_queue_patch(req):
    d = await req.json()
    async with _qa_lock():
        data = _qa_queue_load()
        if "auto_run_after_waves" in d:
            data["auto_run_after_waves"] = bool(d["auto_run_after_waves"])
        if "sample_only_default" in d:
            data["sample_only_default"] = bool(d["sample_only_default"])
        item_id = d.get("item_id")
        patch = d.get("item_patch") or {}
        if item_id and isinstance(patch, dict):
            for it in data["items"]:
                if it.get("id") == item_id:
                    for fld in ("status", "rebuild_cutout", "sample_mode", "reason", "fix_note"):
                        if fld in patch:
                            it[fld] = patch[fld]
                    if "slots" in patch and isinstance(patch["slots"], list):
                        it["slots"] = sorted({int(x) for x in patch["slots"] if str(x).isdigit() and int(x) > 0})
                    it["updated_at"] = int(time.time())
                    break
        _qa_queue_save(data)
    return web.json_response(_qa_queue_public(data))


async def qa_queue_delete(req):
    item_id = req.match_info["id"]
    async with _qa_lock():
        data = _qa_queue_load()
        data["items"] = [it for it in data["items"] if it.get("id") != item_id]
        _qa_queue_save(data)
    return web.json_response(_qa_queue_public(data))


async def qa_queue_clear_done(_req):
    async with _qa_lock():
        data = _qa_queue_load()
        data["items"] = [it for it in data["items"] if it.get("status") not in ("done", "sample_ready")]
        _qa_queue_save(data)
    return web.json_response(_qa_queue_public(data))


async def _qa_swap_char_set_slots(
    char_id: str,
    set_key: str,
    replacement_items: list[dict],
    meta_fallback: dict | None = None,
) -> dict:
    """Replace ONLY approved fixed slot(s) in-place inside a character's matching set, keeping all passing shots intact."""
    char_lock, _ = _wave_locks()
    sk_low = str(set_key or "").strip().lower()
    replaced = 0
    appended = 0
    async with char_lock:
        try:
            chars = json.load(open(CHAR_FILE))
        except (OSError, ValueError):
            return {"ok": False, "replaced": 0, "appended": 0}
        changed = False
        for c in chars:
            if not isinstance(c, dict) or str(c.get("id") or "") != str(char_id):
                continue
            site = c.setdefault("site", {})
            sets = [s for s in (site.get("sets") or []) if isinstance(s, dict)]
            target = next((s for s in sets if str(s.get("set_key") or "").strip().lower() == sk_low), None)
            if target is None:
                fb = meta_fallback or {}
                clean_new = [{k: v for k, v in it.items() if k != "slot_num"} for it in replacement_items]
                sets.append({
                    "set_key": set_key,
                    "title": str(fb.get("title") or set_key),
                    "description": "",
                    "tier": str(fb.get("tier") or "premium"),
                    "rating": str(fb.get("rating") or "explicit"),
                    "items": clean_new,
                })
                appended = len(clean_new)
            else:
                cur_items = list(target.get("items") or [])
                for raw_rep in replacement_items:
                    rep = {k: v for k, v in raw_rep.items() if k != "slot_num"}
                    slot_id = str(rep.get("studio_slot_id") or "").strip().lower()
                    slot_num = raw_rep.get("slot_num")
                    hit_idx = None
                    if slot_id:
                        for i, existing in enumerate(cur_items):
                            if isinstance(existing, dict) and str(existing.get("studio_slot_id") or "").strip().lower() == slot_id:
                                hit_idx = i
                                break
                    if hit_idx is None and isinstance(slot_num, int) and 1 <= slot_num <= len(cur_items):
                        hit_idx = slot_num - 1
                    if hit_idx is not None:
                        cur_items[hit_idx] = rep
                        replaced += 1
                    else:
                        cur_items.append(rep)
                        appended += 1
                target["items"] = cur_items
            site["sets"] = sets
            c["updatedAt"] = int(time.time() * 1000)
            changed = True
            break
        if changed:
            with open(CHAR_FILE + ".tmp", "w") as f:
                json.dump(chars, f)
            os.replace(CHAR_FILE + ".tmp", CHAR_FILE)
            set_last_change()
    return {"ok": changed, "replaced": replaced, "appended": appended}


async def qa_queue_approve(req):
    """1-click Approve Sample: swaps the exact visually-approved sample outputs into that character's set in-place."""
    try:
        d = await req.json()
    except Exception:
        d = {}
    item_id = str(d.get("item_id") or "").strip() if isinstance(d, dict) else ""
    if not item_id:
        return web.json_response({"error": "Provide item_id to approve"}, status=400)
    async with _qa_lock():
        data = _qa_queue_load()
        hit = next((it for it in data["items"] if it.get("id") == item_id), None)
    if hit is None:
        return web.json_response({"error": f"QA queue item {item_id} not found"}, status=404)
    out_items = hit.get("output_items") or []
    if not out_items:
        return web.json_response({"error": "No generated sample outputs on this item yet — run Generate Samples first"}, status=400)
    char_id = str(hit.get("char_id") or "").strip()
    if not char_id:
        try:
            all_chars = json.load(open(CHAR_FILE))
            cname = str(hit.get("char_name") or "").strip().lower()
            mc = next((c for c in all_chars if isinstance(c, dict) and str(c.get("name") or "").strip().lower() == cname), None)
            char_id = str(mc.get("id") or "") if mc else ""
        except (OSError, ValueError):
            char_id = ""
    if not char_id:
        return web.json_response({"error": f"Character '{hit.get('char_name')}' not found in Studio"}, status=404)
    res = await _qa_swap_char_set_slots(char_id, str(hit.get("set_key") or ""), out_items, meta_fallback=hit.get("set_meta"))
    if not res.get("ok"):
        return web.json_response({"error": "Failed to update character set in Studio"}, status=500)
    async with _qa_lock():
        data = _qa_queue_load()
        for qit in data["items"]:
            if qit.get("id") == item_id:
                qit["status"] = "done"
                qit["approved_at"] = int(time.time())
                qit["updated_at"] = int(time.time())
                break
        _qa_queue_save(data)
    return web.json_response({**_qa_queue_public(data), "ok": True, "char_id": char_id, "set_key": hit.get("set_key"), **res})


async def qa_queue_run(req):
    if any(r.get("status") in ("running", "paused") for r in WAVE_RUNS.values()):
        return web.json_response({"error": "A wave or QA fix run is already active — wait for it to finish or pause/stop it first"}, status=409)
    try:
        d = await req.json()
    except Exception:
        d = {}
    sample_mode = d.get("sample_mode") if isinstance(d, dict) and "sample_mode" in d else None
    item_ids = d.get("item_ids") if isinstance(d, dict) and isinstance(d.get("item_ids"), list) else None
    auto_push = bool(d.get("auto_push")) if isinstance(d, dict) else False
    shots_catalog = d.get("shots_catalog") if isinstance(d, dict) and isinstance(d.get("shots_catalog"), list) else None
    run = await _qa_queue_drain_task(sample_mode=sample_mode, item_ids=item_ids, auto_push=auto_push, shots_catalog=shots_catalog, trigger="manual")
    if run is None:
        return web.json_response({"ok": False, "queued_items": 0, "message": "No runnable queued QA items matched Studio characters."})
    return web.json_response({"ok": True, "run": _wave_public(run), "queued_items": run["total_chars"]})


# ==============================================================================
# MINIMAX H3 VIDEO ACTION WAVES (10 Action Waves · 125 Shots · Cosplay Motif & RefMod Lock)
# ==============================================================================
def _h3_waves_file_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (
        os.path.join(here, "prompts", "h3_video_waves_data.json"),
        os.path.join(os.path.dirname(here), "prompts", "h3_video_waves_data.json"),
        os.path.join(here, "h3_video_waves_data.json"),
    ):
        if os.path.isfile(cand):
            return cand
    return os.path.join(here, "prompts", "h3_video_waves_data.json")


_H3_WAVES_FILE = _h3_waves_file_path()
_H3_WAVES_CACHE: dict | None = None
_H3_WAVES_MTIME: float = 0.0
H3_WAVE_RUNS: dict[str, dict] = {}

_H3_FL2VA_UNET = "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
_H3_EROS_UNET = "h3ErosMax_beta6_int8.safetensors"
_H3_CLIP = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
_H3_VAE_FP16 = "minimax_h3_video_vae_fp16.safetensors"
_H3_VAE_INT8 = "minimax_h3_video_vae_int8_convrot.safetensors"
_H3_AUDIO_VAE = "minimax_h3_audio_vae_fp32.safetensors"
_H3_REALISM_LORA = "minimax/h3-realism-people-t2v-i2v-r2v.safetensors"
_H3_MYSTIC_LORA = "civitai/MysticXXX_MMH3-V4.safetensors"
_H3_MOTION_BOOSTER_LORA = "civitai/H3_Motion_BoosterV2.safetensors"
_H3_SCRAPED_WAVE_LORAS = (
    "civitai/MysticXXX_MMH3-V4.safetensors",
    "civitai/H3_Motion_BoosterV2.safetensors",
    "civitai/deepthroat_v02.safetensors",
    "civitai/HMCumshot_V1.0.safetensors",
    "civitai/Minimax_H3_Unlocked_V2.safetensors",
    "civitai/breastplayjiggle_h3_v2.safetensors",
    "civitai/ass_jiggle_H3_i2v_v1.0.safetensors",
    "civitai/MinimaxH3-Blowjob-512_000000510.safetensors",
    "civitai/riding_pose_H3_i2v_v1.0.safetensors",
    "civitai/HMNSFW-AIO-V2.5.safetensors",
    "civitai/SynthPussy_MinimaxH3_v1.safetensors",
    "civitai/MessyBlowjob_v1_H3.safetensors",
)
_H3_LORA_ALIASES: dict[str, tuple[str, ...]] = {
    "minimax_h3_unlocked_v2.safetensors": ("civitai/M3_Unlocked_V2.safetensors", "M3_Unlocked_V2.safetensors"),
    "m3_unlocked_v2.safetensors": ("civitai/Minimax_H3_Unlocked_V2.safetensors", "Minimax_H3_Unlocked_V2.safetensors"),
}

_H3_MMAUDIO_NSFW = "mmaudio_large_44k_nsfw_gold_8.5k_final_fp16.safetensors"
_H3_MMAUDIO_BASE = "mmaudio_large_44k_v2_fp16.safetensors"
_H3_MMAUDIO_VAE = "mmaudio_vae_44k_fp16.safetensors"
_H3_MMAUDIO_SYNCH = "mmaudio_synchformer_fp16.safetensors"
_H3_MMAUDIO_CLIP = "apple_DFN5B-CLIP-ViT-H-14-384_fp16.safetensors"

_H3_FLASHVSR_DIT = "turbo_dit_plus.safetensors"
_H3_FLASHVSR_LQ_PROJ = "lq_proj_in_plus_turbo.safetensors"
_H3_FLASHVSR_PROMPT = "posi_prompt_plus.pth"
_H3_FLASHVSR_TCD = "TCDecoder_plus.ckpt"


def _h3_flashvsr_size(width: int, height: int) -> tuple[int, int]:
    """Snap (width, height) to nearest multiples of 64 for FlashVSR_SM_Sampler with minimal aspect distortion."""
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
_H3_MMAUDIO_NEG = (
    "music, background music, non-diegetic music, diegetic music, song, singing, melody, instruments, "
    "guitar, piano, drums, percussion, bass beat, electronic beat, techno, edm, synth, soundtrack, score, "
    "club track, radio, crunching, carrot crunching, crackle, static, metallic, distortion, gravel, "
    "chewing, speech, talking, words, shouting, crowd, harsh echo"
)

_H3_MMAUDIO_WAVE_PROMPTS: dict[str, tuple[str, str]] = {
    # (foley_core, nonverbal_vocals)
    "oral_deepthroat": (
        "close-mic realistic wet oral foley, thick sloppy slurping, muffled wet throat gurgling and choked glugging at deep thrust bottom, sticky saliva suction on withdrawal, soft wet chin-against-skin taps, quiet room tone",
        "soft muffled breathy moans and wet gasping inhales through parted lips",
    ),
    "cumshot_finish": (
        "close-mic intimate wet foley, rhythmic slick skin strokes, wet splash and dripping liquid droplets on warm skin, soft swallowed gulps, quiet room ambience",
        "soft breathy whimpers, hitched gasps, and quiet trembling exhales of pleasure",
    ),
    "doggy_rear_anal": (
        "close-mic realistic physical foley, rhythmic flesh-on-flesh skin slaps synced to hip impact, wet glistening squelching, subtle mattress springs and rumpled sheets friction, quiet room tone",
        "rhythmic breathy moans, sharp gasps on deep impact, and heavy panting inhales",
    ),
    "cowgirl_riding": (
        "close-mic realistic physical foley, rhythmic thigh-and-hip skin slaps on each bounce, wet slippery friction and soft squelching, subtle bed frame creaks and sheet rustle, quiet room ambience",
        "steady breathy moans, soft rhythmic whimpers, and warm exhales synced to hip motion",
    ),
    "missionary_press": (
        "close-mic intimate foley, rhythmic deep skin-on-skin pelvic slaps, wet friction sounds, rumpled bed sheets shifting softly, quiet bedroom room tone",
        "soft hitched breathy moans, sharp gasping inhales, and tender panting",
    ),
    "titjob_breast_play": (
        "close-mic intimate wet skin foley, slick glistening skin-on-skin sliding and soft wet squelching between breasts, gentle chest movement rustle, quiet room ambience",
        "soft playful breathy sighs, light panting, and quiet intimate moans",
    ),
    "handjob_cock_tease": (
        "close-mic wet stroking foley, slick lubricated palm-on-skin sliding, sticky wet saliva squelch on every stroke, quiet indoor room tone",
        "soft teasing breathy sighs and quiet close-mic breathing",
    ),
    "solo_masturbation": (
        "close-mic intimate wet foley, rhythmic slick fingers rubbing wet skin, subtle wet squelching, soft sheet rustle, quiet private room ambience",
        "soft trembling breathy moans, hitched inhales, and quiet pleasure sighs",
    ),
    "strip_flash_undress": (
        "realistic indoor foley, soft clothing fabric sliding and rustling off skin, subtle elastic snap, gentle footsteps on floor, quiet natural room ambience",
        "soft playful breathy exhale and light natural breathing",
    ),
    "dance_walk_selfie_tease": (
        "clean natural indoor foley, soft rhythmic footsteps, subtle fabric movement and hair swish, quiet calm indoor room tone",
        "soft natural breathing",
    ),
}

_H3_SPOKEN_DIALOGUE_RE = re.compile(
    r"<d>[\s\S]*?</d>|"
    r"(?:she\s+)?(?:speaks?|says?|whispers?|asks?|teases?|mutters?|exclaims?|murmurs?)\s*(?:softly\s+|playfully\s+|breathlessly\s+|in\s+a\s+[^,.:;\n]*\s*)?[:,-]?\s*[\"“][^\"”]{2,260}[\"”]",
    re.I,
)
_H3_SALIVA_ACTIONS = {"oral_deepthroat", "cumshot_finish", "titjob_breast_play", "handjob_cock_tease", "doggy_rear_anal"}


def _h3_wave_mmaudio_prompt(wave: dict | None, shot: dict | None, opts: dict) -> tuple[str, str]:
    """Build wave-tuned 44.1 kHz MMAudio positive + anti-crunch negative prompt."""
    ak = str((wave or {}).get("actionKey") or (shot or {}).get("actionKey") or "oral_deepthroat").lower()
    foley, vocals = _H3_MMAUDIO_WAVE_PROMPTS.get(ak, _H3_MMAUDIO_WAVE_PROMPTS["oral_deepthroat"])
    voice_mode = str(opts.get("voice_mode") or "nonverbal").strip().lower()
    saliva_boost = bool(opts.get("saliva_foley_boost", ak in _H3_SALIVA_ACTIONS))
    parts = [foley]
    if saliva_boost and ak in ("oral_deepthroat", "cumshot_finish", "handjob_cock_tease", "titjob_breast_play"):
        parts.append("extra wet dripping saliva strands, sloppy wet gurgling and sticky suction acoustics")
    if voice_mode != "foley_only":
        parts.append(vocals)
    pos = ", ".join(p.strip(" ,") for p in parts if p)
    neg = _H3_MMAUDIO_NEG if voice_mode != "foley_only" else f"{_H3_MMAUDIO_NEG}, vocals, voice, moaning, groaning, sighing"
    return pos, neg


def _load_h3_video_waves() -> dict:
    """Load & cache the 10 segmented MiniMax H3 video action waves (auto-reloads on file mtime change)."""
    global _H3_WAVES_CACHE, _H3_WAVES_MTIME
    try:
        mt = os.path.getmtime(_H3_WAVES_FILE)
        if _H3_WAVES_CACHE is not None and mt == _H3_WAVES_MTIME:
            return _H3_WAVES_CACHE
        with open(_H3_WAVES_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("waves"), list):
            _H3_WAVES_CACHE = data
            _H3_WAVES_MTIME = mt
            return data
    except (OSError, ValueError):
        pass
    return {
        "schemaVersion": "h3-video-waves-v2-motif-locked",
        "totalWaves": 0,
        "totalShots": 0,
        "totalSingleGirlReady": 0,
        "totalRecommendedFlagship": 0,
        "waves": [],
    }


def _h3_wave_frames(seconds: float) -> int:
    """24 fps snapped UP to MiniMax H3's 17k + 5 frame grid (matches studio/src/lib/models.ts:h3Frames)."""
    sec = max(3.0, min(20.0, float(seconds or 10)))
    l = max(5, int(round(sec * 24.0)))
    return l + ((((5 - (l % 17)) % 17) + 17) % 17)


def _h3_wave_size(aspect: str, mp: float) -> tuple[int, int]:
    """Compute multiple-of-32 (width, height) for a given aspect ratio and megapixel target."""
    try:
        a_s, b_s = str(aspect or "9:16").split(":", 1)
        a, b = max(1.0, float(a_s)), max(1.0, float(b_s))
    except (ValueError, TypeError):
        a, b = 9.0, 16.0
    px = max(0.35, min(2.0, float(mp or 1.25))) * 1024.0 * 1024.0
    h = math.sqrt((px * b) / a)
    w = (h * a) / b
    q = lambda v: max(256, int(round(v / 32.0)) * 32)
    return q(w), q(h)


def _h3_wave_resolve_prompt(
    shot: dict,
    char_dna: dict | None = None,
    *,
    use_portable: bool = True,
    motif_lock: bool = True,
    env_mode: str = "match_anchor",
    voice_mode: str = "nonverbal",
    saliva_foley_boost: bool | None = None,
    multi_angle_cut: bool = False,
    partner_skin: str = "auto",
    anchor_ftag: str = "",
    global_prefix: str = "",
    global_suffix: str = "",
) -> str:
    """Resolve a de-identified H3 Video Action Wave shot prompt with cosplay motifs, env lock, non-verbal audio & saliva physics."""
    dna = char_dna or {}
    ak = str(shot.get("actionKey") or "").lower()
    raw = str(
        (shot.get("portablePrompt") if use_portable else None)
        or shot.get("portablePrompt")
        or shot.get("readyPrompt")
        or shot.get("prompt")
        or ""
    ).strip()

    eth = str(dna.get("ethnicity") or "").strip()
    hair_raw = str(dna.get("hair") or "").strip()
    keep_always = str(dna.get("keep_always") or "").strip()
    has_custom_hair = bool(hair_raw and "from the reference picture" not in hair_raw.lower())

    eth_tok = f"{eth} adult woman, " if (motif_lock and eth) else ""
    hair_tok = f"{hair_raw}, " if (motif_lock and has_custom_hair) else ""
    if motif_lock and keep_always:
        motif_tok = f"cosplay motifs ({keep_always}) "
        motif_short_tok = f"({keep_always}) "
    elif motif_lock:
        motif_tok = "cosplay motifs and accessories "
        motif_short_tok = ""
    else:
        motif_tok = "accessories "
        motif_short_tok = ""

    ps = str(partner_skin or "auto").strip().lower()
    af = str(anchor_ftag or "").strip().lower()
    if ps == "bbc" or (ps == "auto" and ("_bbc" in af or "bbc" in af)):
        partner_tok = "Her male partner has deep rich dark-brown Black skin tone and matching proportions from <Picture 1>."
    elif ps == "white" or (ps == "auto" and "_white" in af):
        partner_tok = "Her male partner has natural fair-to-light white skin tone and matching proportions from <Picture 1>."
    else:
        partner_tok = "Preserve the male partner's exact skin tone and proportions from <Picture 1>."

    em = str(env_mode or "match_anchor").strip().lower()
    char_room = str(dna.get("room") or "").strip()
    if em == "char_world" and char_room:
        env_tok = f"staying strictly inside {char_room}, preserving the exact lighting and backdrop from <Picture 1>"
    else:
        env_tok = "staying strictly inside the exact environment, backdrop, surfaces, and natural lighting already established in <Picture 1> without altering the room or lighting"

    out = (
        raw.replace("{ethnicity_lock}", eth_tok)
        .replace("{hair_lock}", hair_tok)
        .replace("{motif_lock}", motif_tok)
        .replace("{motif_short}", motif_short_tok)
        .replace("{env_lock}", env_tok)
        .replace("{partner_lock}", partner_tok)
    )

    # Voice / spoken dialogue hygiene: strip foreign <d>[English] ...</d> lines on nonverbal/foley_only modes
    vm = str(voice_mode or "nonverbal").strip().lower()
    if vm in ("nonverbal", "foley_only"):
        rep_voc = (
            "lets out a soft natural breathy moan and hitched exhale"
            if vm == "nonverbal"
            else "breathes softly in sync with the motion"
        )
        out = _H3_SPOKEN_DIALOGUE_RE.sub(rep_voc, out)

    # Wave V10 Hover-V5 Realism Guard: scrub H3 failure-mode triggers on clothed/tease clips
    if ak == "dance_walk_selfie_tease":
        for bad_rx, good_rep in (
            (r"\b(?:jiggle|jiggling|bounce|bouncing|shimmy|shimmying)\b", "natural subtle weight shift"),
            (r"\benergetic\b", "smooth confident"),
            (r"\bbiting\s+her\s+(?:lower\s+)?lip\b", "relaxed softly parted lips"),
        ):
            out = re.sub(bad_rx, good_rep, out, flags=re.I)

    # Optional Saliva & Wet Gurgling physics boost (visual translucent strands + close-mic wet acoustics)
    want_saliva = (ak in _H3_SALIVA_ACTIONS) if saliva_foley_boost is None else bool(saliva_foley_boost)
    if want_saliva and ak in ("oral_deepthroat", "cumshot_finish", "handjob_cock_tease", "titjob_breast_play"):
        saliva_clause = (
            "Wet liquid physics: thick glistening clear saliva pools at the corners of her lips and stretches into glossy "
            "translucent strands from her lower lip and chin down along the wet skin on every motion, catching natural "
            "specular highlights with realistic close-mic wet slurping and muffled wet throat gurgling."
        )
        m_snd = re.search(r"\n+\s*overall_soundscape\s*:", out, flags=re.I)
        if m_snd:
            out = out[: m_snd.start()].rstrip() + f"\n\n{saliva_clause}\n\n" + out[m_snd.start():].lstrip()
        else:
            out = f"{out}\n\n{saliva_clause}"

    # Optional 2-Angle Cut injection for single-camera shots (H3 preserves <Picture 1> + RefMod across [Shot 2]!)
    if multi_angle_cut and not re.search(r"\[Shot 2\]|SHOT 2:", out, flags=re.I):
        cut_clause = (
            "[Shot 2] Midpoint seamless angle cut to a tighter close-up side-three-quarter angle capturing her expressive face, "
            f"cosplay {motif_short_tok}and glistening wet contact physics in sharp handheld detail while keeping her exact identity and room lighting from <Picture 1>."
        )
        m_snd = re.search(r"\n+\s*overall_soundscape\s*:", out, flags=re.I)
        if m_snd:
            out = out[: m_snd.start()].rstrip() + f"\n\n{cut_clause}\n\n" + out[m_snd.start():].lstrip()
        else:
            out = f"{out}\n\n{cut_clause}"

    gp = str(global_prefix or "").strip()
    gs = str(global_suffix or "").strip()
    if gp:
        if "[Shot 1]" in out:
            out = out.replace("[Shot 1] ", f"[Shot 1] {gp} ", 1)
        else:
            out = f"{gp} {out}"
    if gs:
        m_snd = re.search(r"\n+\s*overall_soundscape\s*:", out, flags=re.I)
        if m_snd:
            out = out[: m_snd.start()].rstrip() + f"\n\n{gs}\n\n" + out[m_snd.start():].lstrip()
        else:
            out = f"{out}\n\n{gs}"

    # Normalize spacing, strip any negative-word "No music" / "no BGM" leaks (zero-negative H3 hygiene!),
    # and enforce zero music anywhere — only the structured footer `non_diegetic_music: N/A` at the end.
    out = re.sub(r"\*{0,2}non_diegetic_music\*{0,2}\s*:[\s\S]*$", "", out, flags=re.I).strip()
    out = re.sub(r"(?i)\bNo\s+music\s+or\s+non-diegetic\s+sound\.?", "", out)
    out = re.sub(r"(?i),?\s*no\s+music,?\s*no\s+BGM(?:,\s*no\s+extra\s+effects)?\.?", "", out)
    out = re.sub(r"(?i),?\s*no\s+BGM,?\s*no\s+(?:music|artificial\s+sound\s+effects|extra\s+effects)\.?", "", out)
    out = re.sub(r"(?i)[,;.]?\s*\bno\s+(?:music|bgm)\b\.?", ".", out)
    out = re.sub(r"\.{2,}", ".", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\s+([.,;:])", r"\1", out)
    out = out.rstrip() + "\n\nnon_diegetic_music: N/A"
    return out


def _h3_supersample_720p_dims(fw: int, fh: int) -> tuple[int, int]:
    """Compute aspect-preserving 720p Lanczos downsample dims (multiples of 16) to remove raw FlashVSR+ 2x fuzz."""
    if fh >= fw:
        sw = 720
        sh = max(128, int(round((720.0 * fh / max(1.0, float(fw))) / 16.0)) * 16)
        return sw, sh
    sh = 720
    sw = max(128, int(round((720.0 * fw / max(1.0, float(fh))) / 16.0)) * 16)
    return sw, sh


def _h3_load_pack_system(stage: str) -> tuple[str, str]:
    """Return (system_prompt_text, prompt_filename_in_LLM_PROMPTS) for an editable Studio pack stage."""
    d = _load_packs()
    act_id = (d.get("active") or {}).get(stage)
    pack = next((p for p in (d.get("packs") or []) if p.get("id") == act_id and p.get("stage") == stage), None)
    if not pack:
        pack = _builtin(stage)
    text = _pack_text(pack)
    fname = pack.get("prompt_file") or f"studio_builtin_{stage}.txt"
    try:
        os.makedirs(LLM_PROMPTS, exist_ok=True)
        dest = os.path.join(LLM_PROMPTS, fname)
        if text and (not os.path.isfile(dest) or open(dest, encoding="utf-8", errors="ignore").read() != text):
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(text)
    except OSError:
        pass
    return text, fname


def _h3_sanitize_enhanced_prompt(text: str, *, mode: str, want_realism_prefix: bool = False) -> str | None:
    """Validate and hygiene-scrub Vision LLM output for MiniMax H3 Action Waves or Viggle Remake."""
    if not text:
        return None
    s = re.sub(r"<think>[\s\S]*?</think>", "", str(text), flags=re.I).strip()
    s = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", s)
    s = re.sub(r"\s*```$", "", s).strip()
    if len(s) < 90:
        return None
    # Strip any trailing/stray negative music wording and enforce clean footer
    s = re.sub(r"\*{0,2}non_diegetic_music\*{0,2}\s*:[\s\S]*$", "", s, flags=re.I).strip()
    s = re.sub(r"(?i)\bNo\s+music\s+or\s+non-diegetic\s+sound\.?", "", s)
    s = re.sub(r"(?i),?\s*no\s+music(?:,\s*no\s+BGM)?\.?", "", s)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    if mode == "wave":
        if "integrated_multimodal_description" not in s.lower():
            return None
        hdr = "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced."
        if "for the target video" not in s.lower()[:160]:
            s = f"{hdr}\n\n{s}"
        if want_realism_prefix and not s.lower().lstrip().startswith("r34l1sm"):
            s = f"r34l1sm, {s}"
        return s.rstrip() + "\n\nnon_diegetic_music: N/A"
    if mode == "viggle":
        low = s.lower()
        if "subject_definitions" not in low or "detailed_description" not in low:
            return None
        if want_realism_prefix and not low.lstrip().startswith("r34l1sm"):
            s = f"r34l1sm, {s}"
        return s.rstrip() + "\n\nnon_diegetic_music: N/A"
    return s


def _h3_build_local_vlm_graph(
    image_inps: list[str],
    system_prompt_file: str,
    user_prompt: str,
    llm_model: str,
    llm_mmproj: str,
    seed: int,
    max_tokens: int = 1800,
) -> dict:
    """Build exact ComfyUI LLMTextProcessor + LoadImage/BatchImagesNode + PreviewAny graph for local GPU VLM fallback."""
    g: dict = {}
    nid = [0]

    def add(cls: str, inputs: dict, title: str | None = None) -> str:
        nid[0] += 1
        k = str(nid[0])
        g[k] = {"class_type": cls, "inputs": inputs, **({"_meta": {"title": title}} if title else {})}
        return k

    img_link = None
    valid_inps = [x for x in (image_inps or []) if x]
    if len(valid_inps) == 1:
        li = add("LoadImage", {"image": valid_inps[0]}, "Vision Ref 1")
        img_link = [li, 0]
    elif len(valid_inps) > 1:
        loads = [add("LoadImage", {"image": x}, f"Vision Ref {i + 1}") for i, x in enumerate(valid_inps[:5])]
        bi = add("BatchImagesNode", {f"images.image{i}": [lid, 0] for i, lid in enumerate(loads)}, "Vision Ref Batch")
        img_link = [bi, 0]

    w_in: dict = {
        "model": llm_model,
        "mmproj": llm_mmproj if img_link else "none",
        "system_prompt": system_prompt_file or "none",
        "prompt": user_prompt,
        "max_tokens": int(max_tokens),
        "temperature": 0.35,
        "top_p": 0.85,
        "top_k": 30,
        "repeat_penalty": 1.05,
        "ctx_size": 16384,
        "memory_mode": "auto",
        "n_gpu_layers": 99,
        "n_cpu_moe_layers": 1,
        "seed": int(seed) % (2**31 - 1),
        "timeout_seconds": 240,
        "reasoning": "off",
    }
    if img_link:
        w_in["image"] = img_link
    w = add("LLMTextProcessor", w_in, "Vision Prompt Enhancer")
    add("PreviewAny", {"source": [w, 0]}, "enhanced_prompt")
    return g


async def _h3_vision_enhance_raw(
    session,
    stage: str,
    user_prompt: str,
    image_paths: list[str],
    env: dict,
    run: dict | None,
    ws,
    seed: int,
) -> tuple[str | None, str]:
    """Run Studio's Vision Prompt Enhancer: DeepSeek Vision -> OpenRouter Vision -> Local GPU LLMTextProcessor."""
    sys_text, sys_file = _h3_load_pack_system(stage)
    valid_paths = [p for p in (image_paths or []) if p and os.path.isfile(p)][:5]

    # 1. DeepSeek Vision (fast ~2s, zero GPU VRAM eviction!)
    if _api_key("DEEPSEEK_API_KEY"):
        try:
            pics = [await asyncio.to_thread(_img_url, p, 1024) for p in valid_paths]
            content = [{"type": "text", "text": user_prompt}] + [{"type": "image_url", "image_url": {"url": u}} for u in pics] if pics else user_prompt
            msgs = ([{"role": "system", "content": sys_text}] if sys_text else []) + [{"role": "user", "content": content}]
            ans, _ = await _deepseek(msgs, max_tokens=1800, temperature=0.35, top_p=0.85, thinking=False, tag=f"enhance:{stage}")
            if ans and ans.strip():
                return ans.strip(), f"deepseek ({DEEPSEEK_MODEL})"
        except Exception as e:  # noqa: BLE001
            if run:
                _wave_log(run, f"[enhance:{stage}] DeepSeek skipped ({str(e)[:120]}), checking fallback...")

    # 2. OpenRouter Vision (zero GPU VRAM eviction!)
    if _api_key("OPENROUTER_API_KEY"):
        try:
            or_model = os.environ.get("OPENROUTER_VISION_MODEL", "qwen/qwen2.5-vl-72b-instruct")
            pics = [await asyncio.to_thread(_img_url, p, 1024) for p in valid_paths]
            content = [{"type": "text", "text": user_prompt}] + [{"type": "image_url", "image_url": {"url": u}} for u in pics] if pics else user_prompt
            msgs = ([{"role": "system", "content": sys_text}] if sys_text else []) + [{"role": "user", "content": content}]
            ans = await _openrouter(msgs, or_model, max_tokens=1800, temperature=0.35)
            if ans and ans.strip():
                return ans.strip(), f"openrouter ({or_model})"
        except Exception as e:  # noqa: BLE001
            if run:
                _wave_log(run, f"[enhance:{stage}] OpenRouter skipped ({str(e)[:120]}), checking local VLM...")

    # 3. Local GPU VLM via ComfyUI LLMTextProcessor (llama-cli CUDA)
    llm_model = env.get("llm_model")
    llm_mmproj = env.get("llm_mmproj")
    if session is not None and env.get("has_llm_processor") and llm_model and llm_mmproj:
        staged_tmp: list[str] = []
        try:
            inps: list[str] = []
            for idx, p in enumerate(valid_paths):
                abs_in = os.path.abspath(INPUT)
                abs_p = os.path.abspath(p)
                if abs_p.startswith(abs_in + os.sep):
                    inps.append(os.path.relpath(abs_p, abs_in).replace("\\", "/"))
                else:
                    tmp_name = f"_enh_{uuid.uuid4().hex[:8]}_{idx}.jpg"
                    dst = os.path.join(INPUT, tmp_name)
                    shutil.copy2(p, dst)
                    staged_tmp.append(dst)
                    inps.append(tmp_name)
            g = _h3_build_local_vlm_graph(inps, sys_file, user_prompt, llm_model, llm_mmproj, seed)
            dummy_run = run if run is not None else {"cancelled": False, "_pids": set()}
            outs = await _wave_queue_and_wait(session, g, dummy_run, timeout=300, ws=ws)
            for node_out in (outs or {}).values():
                if not isinstance(node_out, dict):
                    continue
                for k in ("text", "string", "ui", "result"):
                    v = node_out.get(k)
                    if isinstance(v, list) and v and isinstance(v[0], str) and v[0].strip():
                        return v[0].strip(), f"local VLM ({os.path.basename(llm_model)})"
                    if isinstance(v, str) and v.strip():
                        return v.strip(), f"local VLM ({os.path.basename(llm_model)})"
        except Exception as e:  # noqa: BLE001
            if run:
                _wave_log(run, f"[enhance:{stage}] Local VLM skipped ({str(e)[:120]}), using scrubbed template")
        finally:
            for tp in staged_tmp:
                try:
                    os.remove(tp)
                except OSError:
                    pass
    return None, "template"


async def _h3_enhance_wave_prompt(
    session,
    anchor_path: str,
    base_prompt: str,
    shot: dict,
    wave: dict | None,
    dna: dict | None,
    opts: dict,
    env: dict,
    run: dict | None,
    ws,
    seed: int,
) -> tuple[str, str]:
    """Scene-ground an Action Wave prompt to <Picture 1>'s exact pose, framing, outfit/nude state, and setting."""
    dur = float(opts.get("max_duration_sec") or shot.get("durationSec") or 6.0)
    is_explicit = str((wave or shot).get("rating") or "explicit").lower() != "suggestive"
    user_txt = TEMPLATES["wave_enhance"].format(
        wave=f"{(wave or {}).get('badge', '')} {(wave or {}).get('name', '')}".strip(),
        shot=str(shot.get("title") or shot.get("ftag") or "Action shot"),
        rating="explicit_nsfw_adults_21plus" if is_explicit else "suggestive_clothed_hover",
        duration=f"{dur:.1f}",
        voice_mode=str(opts.get("voice_mode") or "nonverbal"),
        multi_angle_cut="yes" if opts.get("multi_angle_cut") else "no",
        saliva_boost="yes" if (opts.get("saliva_foley_boost") is not False and is_explicit) else "no",
        partner_lock=str(opts.get("partner_skin") or "auto"),
        draft=base_prompt[:2400],
    )
    raw, prov = await _h3_vision_enhance_raw(session, "wave_enhance", user_txt, [anchor_path], env, run, ws, seed)
    clean = _h3_sanitize_enhanced_prompt(raw or "", mode="wave", want_realism_prefix=bool(opts.get("use_realism_lora", True)))
    if clean:
        return clean, prov
    return base_prompt, "template"


async def _h3_enhance_viggle_prompt(
    session,
    f0_path: str,
    char_b_path: str | None,
    video_path: str | None,
    char_desc: str,
    base_prompt: str,
    seconds: float,
    is_explicit: bool,
    env: dict,
    run: dict | None,
    ws,
    seed: int,
    *,
    action_context: str = "",
    want_realism_prefix: bool = False,
) -> tuple[str, str]:
    """Wan2GP-style Vision Prompt Enhancer for Viggle Remake: inspects Frame 0, <Picture 2>, and 3 video keyframes."""
    import tempfile

    img_paths = [p for p in (f0_path, char_b_path) if p and os.path.isfile(p)]
    with tempfile.TemporaryDirectory() as td:
        if video_path and os.path.isfile(video_path):
            for idx, pct in enumerate((0.05, 0.50, 0.92)):
                ts = max(0.0, min(max(0.1, seconds - 0.1), seconds * pct))
                fp = os.path.join(td, f"vk_{idx}.jpg")
                try:
                    await asyncio.to_thread(
                        subprocess.run,
                        ["ffmpeg", "-y", "-ss", f"{ts:.3f}", "-i", video_path, "-vframes", "1", "-q:v", "4", fp],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
                    )
                    if os.path.isfile(fp):
                        img_paths.append(fp)
                except Exception:  # noqa: BLE001
                    pass
        user_txt = TEMPLATES["viggle_enhance"].format(
            duration=f"{seconds:.1f}",
            rating="explicit_nsfw_adults_21plus" if is_explicit else "suggestive_clothed_hover",
            char_desc=char_desc,
            action_context=action_context or "Preserve exact physical performance and camera movement from <Video 1>",
            draft=base_prompt[:2200],
        )
        raw, prov = await _h3_vision_enhance_raw(session, "viggle_enhance", user_txt, img_paths, env, run, ws, seed)
    clean = _h3_sanitize_enhanced_prompt(raw or "", mode="viggle", want_realism_prefix=want_realism_prefix)
    if clean:
        return clean, prov
    if want_realism_prefix and not base_prompt.lower().lstrip().startswith("r34l1sm"):
        return f"r34l1sm, {base_prompt}", "template"
    return base_prompt, "template"


def _h3_wave_ref_exists(ref: dict | None) -> bool:
    if not isinstance(ref, dict) or not ref.get("filename"):
        return False
    t = str(ref.get("type") or "output")
    sub = str(ref.get("subfolder") or "")
    fn = str(ref.get("filename") or "")
    try:
        base = folder(t)
        p = safe_join(base, sub, fn) if sub else safe_join(base, fn)
        return os.path.isfile(p)
    except web.HTTPException:
        return False


def _h3_wave_shot_preferred_ftags(wave: dict, shot: dict | None) -> list[str]:
    """Refine wave anchor ftag priority for specific sub-actions (rev-cowgirl vs cowgirl, creampie vs facial, anal vs doggy, flash vs undress)."""
    base = [str(x).lower() for x in (wave.get("anchorFtags") or [])]
    if not isinstance(shot, dict):
        return base
    ak = str(wave.get("actionKey") or "").lower()
    blob = f"{shot.get('title', '')} {shot.get('ftag', '')} {shot.get('portablePrompt', '')[:260]}".lower()
    front: list[str] = []
    if ak == "cowgirl_riding":
        if any(k in blob for k in ("reverse cowgirl", "rev cowgirl", "facing away", "rear view")):
            front = ["pov_1_rev_cowgirl_white", "pov_2_rev_cowgirl_bbc"]
        else:
            front = ["pov_3_cowgirl_white", "pov_4_cowgirl_bbc", "cuck_3_cowgirl_white", "cuck_4_cowgirl_bbc"]
    elif ak == "cumshot_finish":
        if any(k in blob for k in ("creampie", "inside", "pussy", "rear", "ass", "glaze")):
            front = ["finish_3_doggy_creampie", "finish_4_missionary_creampie", "anal_6_rear_cum_glaze"]
        elif any(k in blob for k in ("tongue", "mouth", "facial", "chin", "face", "swallow")):
            front = ["oral_5_finish_white", "oral_6_finish_bbc", "finish_2_cum_tongue_facial", "finish_1_tongue_target", "finish_5_cuckold_white", "finish_6_cuckold_bbc"]
    elif ak == "doggy_rear_anal":
        if any(k in blob for k in ("anal", "buttplug", "plug", "asshole")):
            front = ["anal_4_anal_pov_white", "anal_5_anal_pov_bbc", "anal_1_jeweled_plug_tease"]
        elif any(k in blob for k in ("prone", "flat on stomach")):
            front = ["rough_6_prone_pin_white", "rough_7_prone_pin_bbc", "pov_7_doggy_white", "pov_8_doggy_bbc"]
        elif any(k in blob for k in ("hairpull", "hair pull", "spank")):
            front = ["rough_4_hairpull_doggy_white", "rough_5_hairpull_doggy_bbc", "pov_7_doggy_white", "pov_8_doggy_bbc"]
    elif ak == "titjob_breast_play":
        if any(k in blob for k in ("titjob", "paizuri", "between her breasts", "penis", "cock", "shaft")):
            front = ["oral_3_titjob_white", "oral_4_titjob_bbc"]
        else:
            front = ["boobs_1_topless_lift", "boobs_4_kneeling_boobs", "cosplay_6_accessories_only_topless"]
    elif ak == "strip_flash_undress":
        if any(k in blob for k in ("flash", "lift", "yank", "pull down", "drop")):
            front = ["public_1_fitting_room_lift", "public_2_stall_mirror_flash", "strip_3_topless_pull", "strip_1_outfit_tease"]
        else:
            front = ["strip_1_outfit_tease", "strip_2_bra_panties", "strip_3_topless_pull", "selfie_2_damp_towel_kiss"]
    elif ak == "oral_deepthroat":
        if any(k in blob for k in ("sloppy", "spit", "drool", "saliva")):
            front = ["spit_3_sloppy_oral_white", "spit_4_sloppy_oral_bbc", "oral_1_deepthroat_white", "oral_2_deepthroat_bbc"]
    if not front:
        return base
    seen: set[str] = set()
    ordered: list[str] = []
    for x in [*front, *base]:
        if x not in seen:
            seen.add(x)
            ordered.append(x)
    return ordered


def _h3_wave_pick_anchor_and_refmod(
    c: dict,
    wave: dict,
    *,
    shot: dict | None = None,
    partner_skin: str = "auto",
    anchor_override: dict | None = None,
) -> dict:
    """Resolve the best Cosplay-50 Wave A–F action still anchor (<Picture 1>) + single-subject RefMod identity/motif refs."""
    disp = str((c.get("site") or {}).get("name") or c.get("name") or c.get("id") or "her").strip()
    slug = re.sub(r"[^a-z0-9]+", "_", disp.lower()).strip("_")[:32] or str(c.get("id") or "char")
    views = c.get("views") or {}
    cover_ref = next(
        (r for r in (views.get("front"), c.get("cover"), views.get("face")) if isinstance(r, dict) and r.get("filename")),
        None,
    )

    anchor_ftags = _h3_wave_shot_preferred_ftags(wave, shot)
    anchor_sets = {str(x).lower() for x in (wave.get("anchorSetKeys") or [])}
    action_key = str(wave.get("actionKey") or "").lower()
    ps = str(partner_skin or "auto").strip().lower()

    anchor = None
    anchor_source = "missing"
    matched_ftag = ""

    if isinstance(anchor_override, dict) and anchor_override.get("filename"):
        anchor = anchor_override
        anchor_source = "override"
        matched_ftag = str(anchor_override.get("ftag") or "override")
    elif action_key == "dance_walk_selfie_tease" and cover_ref:
        # Wave V10 hover/tease starts natively from her exact live cover / front portrait
        anchor = cover_ref
        anchor_source = "live_cover"
        matched_ftag = "live_cover"
    else:
        # 1) Search character's Studio site sets (Cosplay-50 Waves A–F generated stills)
        best_score = -1
        best_ref = None
        best_ftag = ""
        for st in ((c.get("site") or {}).get("sets") or []):
            if not isinstance(st, dict):
                continue
            sk = str(st.get("set_key") or "").lower()
            set_hit = sk in anchor_sets
            for it in (st.get("items") or []):
                if not isinstance(it, dict) or not it.get("filename"):
                    continue
                slot = str(it.get("studio_slot_id") or it.get("shot_role") or "").lower()
                fn_low = str(it.get("filename") or "").lower()
                sub_low = str(it.get("subfolder") or "").lower()
                tags = {str(t).lower() for t in (it.get("tags") or [])}
                score = 0
                matched = slot
                for idx_f, ft in enumerate(anchor_ftags):
                    if ft == slot or (ft and ft in fn_low):
                        score = max(score, 120 - idx_f * 2)
                        matched = ft
                        break
                if score == 0 and set_hit:
                    score = 30
                    matched = slot or sk
                if score > 0:
                    # Prefer newest Cosplay-50 packs_v10 outputs over legacy packs
                    if "packs_v10" in sub_low:
                        score += 12
                    if ps == "bbc" and ("bbc" in matched or "bbc" in fn_low or "bbc" in tags):
                        score += 28
                    elif ps == "white" and ("white" in matched or "white" in fn_low) and "bbc" not in tags:
                        score += 28
                    elif ps == "bbc" and "white" in matched:
                        score -= 12
                    elif ps == "white" and ("bbc" in matched or "bbc" in tags):
                        score -= 12
                    if _h3_wave_ref_exists(it):
                        score += 15
                    if score > best_score:
                        best_score = score
                        best_ref = {"filename": it["filename"], "subfolder": it.get("subfolder", ""), "type": it.get("type", "output")}
                        best_ftag = matched
        if best_ref:
            anchor = best_ref
            anchor_source = "wave_set_still"
            matched_ftag = best_ftag
        else:
            # 2) Fallback: scan output/studio/packs_v10/<slug> and packs/<slug> on disk
            for sub_base in (f"studio/packs_v10/{slug}", f"studio/packs/{slug}"):
                d_path = os.path.join(OUTPUT, *sub_base.split("/"))
                if not os.path.isdir(d_path):
                    continue
                files = sorted(f for f in os.listdir(d_path) if f.lower().endswith((".png", ".jpg", ".jpeg", ".webp")))
                for ft in anchor_ftags:
                    if ps == "bbc" and "_white" in ft:
                        continue
                    if ps == "white" and "_bbc" in ft:
                        continue
                    hit = next((f for f in files if ft in f.lower()), None)
                    if hit:
                        anchor = {"filename": hit, "subfolder": sub_base, "type": "output"}
                        anchor_source = "packs_disk"
                        matched_ftag = ft
                        break
                if anchor:
                    break
        if not anchor and cover_ref:
            anchor = cover_ref
            anchor_source = "cover_fallback"
            matched_ftag = "cover_fallback"

    # Collect clean single-subject RefMod identity & cosplay motif references (NEVER multi-panel sheets!)
    refmod_refs: list[dict] = []
    seen_keys: set[tuple[str, str, str]] = set()

    def _add_refmod(r: dict | None, role: str):
        if not isinstance(r, dict) or not r.get("filename"):
            return
        k = (str(r.get("type") or "output"), str(r.get("subfolder") or ""), str(r.get("filename") or ""))
        if k in seen_keys:
            return
        seen_keys.add(k)
        refmod_refs.append({**r, "role": role})

    # 1) Character cover / front portrait (primary face + cosplay motifs)
    if cover_ref:
        _add_refmod(cover_ref, "cover")
    # 2) Permanent clothed cutout (handles both exact .png and ComfyUI _00001_.png in cosplay50_cutouts_v2)
    for cut_sub in ("studio/cosplay50_cutouts_v2", "studio/cosplay50_cutouts"):
        d_cut = os.path.join(OUTPUT, *cut_sub.split("/"))
        if not os.path.isdir(d_cut):
            continue
        c_files = sorted(os.listdir(d_cut), reverse=True)
        for pref in (f"sexy_clothed_{slug}", f"live_clothed_{slug}", f"clothed_{slug}", f"{slug}_clothed"):
            hit = next((f for f in c_files if f.lower().startswith(pref) and f.lower().endswith(".png")), None)
            if hit:
                _add_refmod({"filename": hit, "subfolder": cut_sub, "type": "output"}, "clothed_cutout")
                break
        if len(refmod_refs) >= 2:
            break
    if len(refmod_refs) < 2:
        hit_cut, _ = _wave_find_cached_cutouts(slug, False, False)
        if hit_cut:
            _add_refmod(hit_cut, "cached_cutout")
    # 3) If we still have < 2 refs and views.face is separate, include it
    if len(refmod_refs) < 2 and isinstance(views.get("face"), dict) and views["face"].get("filename"):
        _add_refmod(views["face"], "face")

    return {
        "slug": slug,
        "name": disp,
        "anchor": anchor,
        "anchor_source": anchor_source,
        "matched_ftag": matched_ftag,
        "refmod_refs": refmod_refs[:3],
    }


async def _h3_wave_comfy_info(session: aiohttp.ClientSession) -> dict:
    """Probe ComfyUI for H3 video models, VAEs, CLIP, LoRAs, EasyCache, RefMod, FirstBlockCache, MMAudio & FlashVSR+ nodes."""
    base = await _wave_comfy_info(session)
    vaes: dict[str, str] = {}
    clips: dict[str, str] = {}
    mmaudio_models: dict[str, str] = {}
    flashvsr_models: dict[str, str] = {}
    llm_models: dict[str, str] = {}
    llm_mmprojs: dict[str, str] = {}
    flags = {
        "has_h3_i2v": False,
        "has_refmod": False,
        "has_fbc": False,
        "has_easycache": False,
        "has_sigma_shift": False,
        "has_mmaudio": False,
        "has_flashvsr": False,
        "has_viggle": False,
        "has_llm_processor": False,
    }

    async def _fetch_combo(node: str, field: str, dst: dict[str, str]):
        try:
            async with session.get(f"{COMFY}/object_info/{node}", timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status == 200:
                    d = await r.json()
                    raw = d.get(node, {}).get("input", {}).get("required", {}).get(field)
                    for x in _wave_combo_options(raw):
                        dst[str(x).replace("\\", "/").lower()] = str(x).replace("\\", "/")
        except Exception:  # noqa: BLE001
            pass

    async def _check_node(node: str, key: str):
        try:
            async with session.get(f"{COMFY}/object_info/{node}", timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status == 200:
                    d = await r.json()
                    flags[key] = node in (d or {})
        except Exception:  # noqa: BLE001
            pass

    await asyncio.gather(
        _fetch_combo("VAELoader", "vae_name", vaes),
        _fetch_combo("CLIPLoader", "clip_name", clips),
        _fetch_combo("MMAudioModelLoader", "mmaudio_model", mmaudio_models),
        _fetch_combo("FlashVSR_SM_Model", "dit", flashvsr_models),
        _fetch_combo("FlashVSR_SM_Model", "lq_proj", flashvsr_models),
        _fetch_combo("FlashVSR_SM_Model", "prompt_embed", flashvsr_models),
        _fetch_combo("FlashVSR_SM_Vae", "tcd_encoder", flashvsr_models),
        _fetch_combo("LLMTextProcessor", "model", llm_models),
        _fetch_combo("LLMTextProcessor", "mmproj", llm_mmprojs),
        _check_node("MiniMaxH3ImageToVideo", "has_h3_i2v"),
        _check_node("MiniMaxH3RefModExtract", "has_refmod"),
        _check_node("ApplyMiniMaxH3FirstBlockCache", "has_fbc"),
        _check_node("EasyCache", "has_easycache"),
        _check_node("MiniMaxH3SigmaShift", "has_sigma_shift"),
        _check_node("MMAudioSampler", "has_mmaudio"),
        _check_node("FlashVSR_SM_Decoder", "has_flashvsr"),
        _check_node("RemakeConditioning", "has_viggle"),
        _check_node("LLMTextProcessor", "has_llm_processor"),
    )

    unets = base.get("unets") or {}
    loras = base.get("loras") or {}

    def _resolve_h3_lora(raw_name: str) -> str | None:
        hit = _wave_resolve_asset(raw_name, loras)
        if hit:
            return hit
        b = raw_name.replace("\\", "/").split("/")[-1].lower()
        for alt in _H3_LORA_ALIASES.get(b, ()):
            hit = _wave_resolve_asset(alt, loras)
            if hit:
                return hit
        return None

    installed_wave_loras = [lr.split("/")[-1] for lr in _H3_SCRAPED_WAVE_LORAS if _resolve_h3_lora(lr)]
    has_mm_utils = bool(
        _wave_resolve_asset(_H3_MMAUDIO_VAE, mmaudio_models)
        and _wave_resolve_asset(_H3_MMAUDIO_SYNCH, mmaudio_models)
        and _wave_resolve_asset(_H3_MMAUDIO_CLIP, mmaudio_models)
    )
    has_fvsr_weights = bool(
        _wave_resolve_asset(_H3_FLASHVSR_DIT, flashvsr_models)
        and _wave_resolve_asset(_H3_FLASHVSR_LQ_PROJ, flashvsr_models)
        and _wave_resolve_asset(_H3_FLASHVSR_PROMPT, flashvsr_models)
        and _wave_resolve_asset(_H3_FLASHVSR_TCD, flashvsr_models)
    )
    llm_model_list = [v for k, v in llm_models.items() if k not in ("none", "") and v.lower().endswith(".gguf")]
    llm_mmproj_list = [v for k, v in llm_mmprojs.items() if k not in ("none", "") and "mmproj" in k]
    llm_model = next((x for x in llm_model_list if any(t in x.lower() for t in ("qwen3", "qwen2.5", "vl", "abliterated"))), llm_model_list[0] if llm_model_list else None)
    llm_mmproj = next((x for x in llm_mmproj_list if any(t in x.lower() for t in ("qwen3", "qwen2.5", "vl", "bf16", "f16"))), llm_mmproj_list[0] if llm_mmproj_list else None)
    has_ds = bool(_api_key("DEEPSEEK_API_KEY"))
    has_or = bool(_api_key("OPENROUTER_API_KEY"))
    has_local_vlm = bool(flags["has_llm_processor"] and llm_model and llm_mmproj)
    vw_mode = "deepseek" if has_ds else ("openrouter" if has_or else ("local" if has_local_vlm else "none"))
    return {
        **base,
        "vaes": vaes,
        "clips": clips,
        "mmaudio_models": mmaudio_models,
        "flashvsr_models": flashvsr_models,
        "llm_model": llm_model,
        "llm_mmproj": llm_mmproj,
        "installed_wave_loras": installed_wave_loras,
        **flags,
        "models": {
            "fl2va": bool(_wave_resolve_asset(_H3_FL2VA_UNET, unets)),
            "eros": bool(_wave_resolve_asset(_H3_EROS_UNET, unets)),
            "vae_fp16": bool(_wave_resolve_asset(_H3_VAE_FP16, vaes)),
            "vae_int8": bool(_wave_resolve_asset(_H3_VAE_INT8, vaes)),
            "audio_vae": bool(_wave_resolve_asset(_H3_AUDIO_VAE, vaes)),
            "h3_clip": bool(_wave_resolve_asset(_H3_CLIP, clips)),
            "realism_lora": bool(_wave_resolve_asset(_H3_REALISM_LORA, loras)),
            "mystic_lora": bool(_wave_resolve_asset(_H3_MYSTIC_LORA, loras)),
            "h3_wave_loras_installed": len(installed_wave_loras),
            "h3_wave_loras_total": len(_H3_SCRAPED_WAVE_LORAS),
            "h3_wave_loras_ready": len(installed_wave_loras) >= len(_H3_SCRAPED_WAVE_LORAS),
            "mmaudio_nsfw": bool(flags["has_mmaudio"] and has_mm_utils and _wave_resolve_asset(_H3_MMAUDIO_NSFW, mmaudio_models)),
            "mmaudio_base": bool(flags["has_mmaudio"] and has_mm_utils and _wave_resolve_asset(_H3_MMAUDIO_BASE, mmaudio_models)),
            "flashvsr_turbo": bool(flags["has_flashvsr"] and has_fvsr_weights),
            "viggle_swap": bool(flags["has_viggle"] and _wave_resolve_asset("viggle_remake_swap_pruned_int8_convrot.safetensors", unets)),
            "qwen21": bool(_wave_resolve_asset("qwen_image_2.1_int8_convrot.safetensors", unets)),
            "vision_writer_deepseek": has_ds,
            "vision_writer_openrouter": has_or,
            "vision_writer_local": has_local_vlm,
            "vision_writer_mode": vw_mode,
            "vision_writer_ready": bool(has_ds or has_or or has_local_vlm),
        },
    }


def _h3_wave_first_video(outputs: dict) -> dict | None:
    """Extract the saved video file entry from ComfyUI SaveVideo outputs."""
    for node_out in (outputs or {}).values():
        if not isinstance(node_out, dict):
            continue
        for key in ("videos", "gifs", "images"):
            arr = node_out.get(key) or []
            for item in arr:
                if not isinstance(item, dict) or not item.get("filename"):
                    continue
                fn = str(item.get("filename") or "").lower()
                if key in ("videos", "gifs") or fn.endswith((".mp4", ".webm", ".mov", ".mkv", ".gif")):
                    return item
    return None


def _h3_wave_build_graph(
    anchor_inp: str,
    prompt: str,
    shot: dict,
    env: dict,
    opts: dict,
    seed: int,
    prefix: str,
    *,
    wave: dict | None = None,
    refmod_inps: list[str] | None = None,
    last_frame_inp: str | None = None,
) -> dict:
    """Build verified MiniMax H3 ComfyUI graph (Budget Clean 0.55MP/6s | Fast Hero 0.70MP/8s | Ultra Hero 1.25MP/10s | Eros Max β6) with RefMod + MMAudio 44kHz V2A."""
    engine = str(opts.get("engine") or "fast_hero_fl2va").strip().lower()
    is_eros = engine in ("fast_eros", "eros", "eros_max")
    is_budget = engine in ("budget_clean", "budget", "clean_6s")
    is_fast_hero = engine in ("fast_hero_fl2va", "fast_hero", "hover_v5")
    unets = env.get("unets") or {}
    vaes = env.get("vaes") or {}
    clips = env.get("clips") or {}
    loras_map = env.get("loras") or {}
    mmaudio_map = env.get("mmaudio_models") or {}

    if is_eros:
        unet = _wave_resolve_asset(_H3_EROS_UNET, unets) or _wave_resolve_asset(_H3_FL2VA_UNET, unets) or _H3_EROS_UNET
        is_eros = "eros" in unet.lower()
    else:
        unet = _wave_resolve_asset(_H3_FL2VA_UNET, unets) or _H3_FL2VA_UNET

    clip_name = _wave_resolve_asset(_H3_CLIP, clips) or _H3_CLIP
    # ALWAYS prefer full FP16 Video VAE (Global Rule: never INT8 VAE when FP16 is present!)
    vae_name = _wave_resolve_asset(_H3_VAE_FP16, vaes) or _wave_resolve_asset(_H3_VAE_INT8, vaes) or _H3_VAE_FP16
    audio_vae_name = _wave_resolve_asset(_H3_AUDIO_VAE, vaes) or _H3_AUDIO_VAE

    dur_override = opts.get("duration_sec")
    dur_sec = float(dur_override) if dur_override else float(shot.get("durationSec") or 10)
    # Anti-OOM & anti-drift duration cap (default: 6s on Budget Clean / Eros, 8s on Fast Hero, 10s on Ultra Hero; 0 = uncapped source)
    max_dur = opts.get("max_duration_sec")
    if max_dur is None and not dur_override:
        max_dur = 6 if (is_budget or is_eros) else (8 if is_fast_hero else 10)
    if max_dur is not None and float(max_dur) > 0:
        dur_sec = min(dur_sec, float(max_dur))
    length = _h3_wave_frames(dur_sec)

    aspect = str(opts.get("aspect") or "9:16")
    default_mp = 0.60 if is_eros else (0.55 if is_budget else (0.70 if is_fast_hero else 1.25))
    mp = float(opts.get("megapixels") or default_mp)
    width, height = _h3_wave_size(aspect, mp)

    if opts.get("steps"):
        steps = max(8, min(45, int(opts["steps"])))
    else:
        steps = 12 if is_eros else (20 if (is_fast_hero or is_budget) else 25)
    sampler_name = str(opts.get("sampler") or ("er_sde" if is_eros else "res_multistep"))
    scheduler_name = str(opts.get("scheduler") or "simple")

    # Resolve effective audio engine (gracefully falls back to h3_native if MMAudio isn't downloaded on rental yet)
    req_audio = str(opts.get("audio_engine") or "mmaudio_nsfw").strip().lower()
    mm_vae = _wave_resolve_asset(_H3_MMAUDIO_VAE, mmaudio_map)
    mm_syn = _wave_resolve_asset(_H3_MMAUDIO_SYNCH, mmaudio_map)
    mm_clip = _wave_resolve_asset(_H3_MMAUDIO_CLIP, mmaudio_map)
    mm_nsfw = _wave_resolve_asset(_H3_MMAUDIO_NSFW, mmaudio_map)
    mm_base = _wave_resolve_asset(_H3_MMAUDIO_BASE, mmaudio_map)
    mm_ready = bool(env.get("has_mmaudio") and mm_vae and mm_syn and mm_clip)
    if req_audio == "muted_hover":
        eff_audio = "muted_hover"
    elif req_audio == "mmaudio_nsfw" and mm_ready and (mm_nsfw or mm_base):
        eff_audio = "mmaudio_nsfw"
    elif req_audio == "mmaudio_base" and mm_ready and (mm_base or mm_nsfw):
        eff_audio = "mmaudio_base"
    else:
        eff_audio = "h3_native"

    g: dict = {}
    nid = [0]

    def add(cls: str, inputs: dict, title: str | None = None) -> str:
        nid[0] += 1
        k = str(nid[0])
        g[k] = {"class_type": cls, "inputs": inputs, **({"_meta": {"title": title}} if title else {})}
        return k

    u_id = add("UNETLoader", {"unet_name": unet, "weight_dtype": "default"}, "H3 UNET")
    model: list = [u_id, 0]

    # Attach installed H3 LoRAs matching Deooeo's scraped workflows per wave (skip missing files gracefully; keep Wave V10 clean!)
    added_loras: set[str] = set()
    loaded_triggers: list[str] = []

    def _try_lora(raw_name: str, strength: float, trigger: str = ""):
        nonlocal model
        if not raw_name or abs(strength) < 0.01:
            return
        hit = _wave_resolve_asset(raw_name, loras_map)
        if not hit:
            b = raw_name.replace("\\", "/").split("/")[-1].lower()
            for alt in _H3_LORA_ALIASES.get(b, ()):
                hit = _wave_resolve_asset(alt, loras_map)
                if hit:
                    break
        if not hit and not loras_map and raw_name in (_H3_REALISM_LORA, _H3_MYSTIC_LORA):
            hit = raw_name
        if hit and hit not in added_loras:
            added_loras.add(hit)
            lid = add("LoraLoaderModelOnly", {"model": model, "lora_name": hit, "strength_model": round(float(strength), 3)})
            model = [lid, 0]
            if trigger and trigger not in loaded_triggers:
                loaded_triggers.append(trigger)

    ak = str((wave or {}).get("actionKey") or shot.get("actionKey") or "").lower()
    is_tease_v10 = ak == "dance_walk_selfie_tease"
    recipe_key = "fastRecipe" if is_eros else "heroRecipe"
    wave_loras = ((wave or {}).get(recipe_key) or {}).get("loras") or []

    # Respect calibrated per-wave h3-realism-people weight (0.45-0.55 on heavy explicit waves to stay <= 2.20 total; 0.75 on clean Wave V10)
    if opts.get("use_realism_lora", True):
        wave_real = next((lr for lr in wave_loras if isinstance(lr, dict) and "h3-realism-people" in str(lr.get("name") or "").lower()), None)
        real_str = float(wave_real.get("strength") or (0.50 if is_eros else 0.75)) if wave_real else (0.50 if is_eros else 0.75)
        _try_lora(_H3_REALISM_LORA, real_str)

    is_explicit = str(shot.get("rating") or "explicit").lower() != "suggestive" and not is_tease_v10
    if opts.get("use_shot_loras", True) and not is_tease_v10:
        for lr in wave_loras:
            if not isinstance(lr, dict) or not lr.get("name"):
                continue
            nm_l = str(lr["name"])
            if "h3-realism-people" in nm_l.lower():
                continue
            if "mysticxxx" in nm_l.lower() and not opts.get("use_mystic_lora", True):
                continue
            _try_lora(nm_l, min(0.90, float(lr.get("strength") or 0.55)), str(lr.get("trigger") or ""))
        # Wave V1 saliva/drool boost LoRA (MessyBlowjob_v1_H3 @ 0.35, total <= 2.20) when Saliva & Wet Gurgling Boost is enabled
        saliva_extra = (wave or {}).get("salivaExtraLora")
        want_saliva = (ak in _H3_SALIVA_ACTIONS) if opts.get("saliva_foley_boost") is None else bool(opts.get("saliva_foley_boost"))
        if not is_eros and want_saliva and isinstance(saliva_extra, dict) and saliva_extra.get("name"):
            _try_lora(str(saliva_extra["name"]), min(0.50, float(saliva_extra.get("strength") or 0.35)), str(saliva_extra.get("trigger") or ""))
        if not is_eros:
            for lr in (shot.get("recommendedLoras") or [])[:2]:
                if isinstance(lr, dict) and lr.get("name"):
                    _try_lora(str(lr["name"]), min(0.85, float(lr.get("strength") or 0.55)), str(lr.get("trigger") or ""))
                elif isinstance(lr, str) and lr.strip():
                    _try_lora(lr.strip(), 0.55)
    # Fallback MysticXXX damper ONLY for unmapped custom waves without an explicit calibrated heroRecipe.loras (never inflate calibrated V3/V4/V5/V7 past 2.20!)
    if not is_eros and is_explicit and not wave_loras and opts.get("use_mystic_lora", True):
        if not any("mysticxxx" in x.lower() for x in added_loras):
            _try_lora(_H3_MYSTIC_LORA, 0.30)

    # Inject active LoRA trigger words (e.g. `dynv2` when H3_Motion_BoosterV2 is actually loaded) right after `r34l1sm, `
    eff_prompt = prompt
    for trig in loaded_triggers:
        if trig and trig.lower() != "r34l1sm" and not re.search(rf"\b{re.escape(trig)}\b", eff_prompt, flags=re.I):
            if re.match(r"^r34l1sm,\s*", eff_prompt, flags=re.I):
                eff_prompt = re.sub(r"^(r34l1sm,\s*)", rf"\1{trig}, ", eff_prompt, count=1, flags=re.I)
            else:
                eff_prompt = f"{trig}, {eff_prompt}"

    # Sigma shift: Eros Max 10/3, or clean baseline 12/3 when using H3 Native Audio to avoid crunchy audio shift drift
    if is_eros and env.get("has_sigma_shift", True):
        sh_id = add("MiniMaxH3SigmaShift", {"model": model, "shift_video": 10, "shift_audio": 3}, "Eros Max 10/3 Shift")
        model = [sh_id, 0]
    elif eff_audio == "h3_native" and env.get("has_sigma_shift", False):
        sh_id = add("MiniMaxH3SigmaShift", {"model": model, "shift_video": 12, "shift_audio": 3}, "Clean Audio Shift 12/3")
        model = [sh_id, 0]

    # Speedup Cache: Adaptive EasyCache (0.12 on fast-motion V1-V5 to prevent wet-skin smear; 0.15 Hover-V5 on V6-V10) OR First-Block Cache
    _high_motion_wave = ak in ("oral_deepthroat", "cumshot_finish", "doggy_rear_anal", "cowgirl_riding", "missionary_press")
    ec_thresh = 0.12 if _high_motion_wave else 0.15
    ec_start = 0.25 if _high_motion_wave else 0.20
    ec_end = 0.88 if _high_motion_wave else 0.90
    cache_mode = str(opts.get("cache_mode") or ("auto" if opts.get("first_block_cache", True) else "off")).strip().lower()
    if cache_mode != "off" and not is_eros:
        prefer_easy = cache_mode == "easycache" or (cache_mode == "auto" and (is_fast_hero or is_budget) and env.get("has_easycache"))
        if prefer_easy and env.get("has_easycache"):
            ec_id = add(
                "EasyCache",
                {"model": model, "reuse_threshold": ec_thresh, "start_percent": ec_start, "end_percent": ec_end, "verbose": False},
                f"Adaptive EasyCache ({ec_thresh:.2f})",
            )
            model = [ec_id, 0]
        elif env.get("has_fbc"):
            fbc_id = add(
                "ApplyMiniMaxH3FirstBlockCache",
                {
                    "model": model,
                    "start_percent": 0.1,
                    "end_percent": 0.95,
                    "threshold": 0.1,
                    "max_consecutive_hits": 2,
                    "temporal_guard": False,
                    "mode": "H3 Fast — 0.10 / max 2",
                },
                "H3 First-Block Cache",
            )
            model = [fbc_id, 0]
        elif env.get("has_easycache"):
            ec_id = add(
                "EasyCache",
                {"model": model, "reuse_threshold": ec_thresh, "start_percent": ec_start, "end_percent": ec_end, "verbose": False},
                f"EasyCache ({ec_thresh:.2f})",
            )
            model = [ec_id, 0]

    # Comfy Kitchen INT8 attention on RTX 5090 / CUDA 13
    if opts.get("fast_attn", True) and env.get("has_fast_attn", False):
        fa_id = add("ModelAttentionBackend", {"model": model, "attention": "comfy kitchen attention"}, "Fast Attention")
        model = [fa_id, 0]

    clip_id = add("CLIPLoader", {"clip_name": clip_name, "type": "minimax", "device": "default"}, "H3 Qwen3-VL TE")
    vae_id = add("VAELoader", {"vae_name": vae_name}, "H3 Video VAE FP16")
    avae_id = add("VAELoader", {"vae_name": audio_vae_name}, "H3 Audio VAE") if eff_audio == "h3_native" else None

    first_id = add("LoadImage", {"image": anchor_inp}, "Anchor Frame (<Picture 1>)")
    i2v_inputs: dict = {
        "clip": [clip_id, 0],
        "vae": [vae_id, 0],
        "prompt": eff_prompt,
        "width": width,
        "height": height,
        "length": length,
        "first_frame": [first_id, 0],
    }
    if last_frame_inp:
        if last_frame_inp == anchor_inp:
            i2v_inputs["last_frame"] = [first_id, 0]
        else:
            last_id = add("LoadImage", {"image": last_frame_inp}, "End Frame")
            i2v_inputs["last_frame"] = [last_id, 0]
    elif opts.get("loop_back_to_first"):
        i2v_inputs["last_frame"] = [first_id, 0]

    cond_id = add("MiniMaxH3ImageToVideo", i2v_inputs, "H3 ImageToVideo")
    pos: list = [cond_id, 0]

    # Hardware Cosplay Face & Motif Identity Lock via MiniMaxH3RefModExtract + MiniMaxH3RefModApply
    # Lean 1-ref 768px on Fast Hero / Budget Clean / Eros (~15-20% faster than 2x 1024px since <Picture 1> is already her Cosplay-50 still);
    # Budget Clean defaults RefMod OFF unless explicitly enabled or multi-angle cut is active.
    is_lean_refmod = is_fast_hero or is_budget or is_eros
    default_refmod_on = (not is_budget) or bool(opts.get("multi_angle_cut")) or bool(shot.get("isMultiAngle"))
    use_refmod = bool(opts.get("refmod_enabled", default_refmod_on)) and bool(refmod_inps) and bool(env.get("has_refmod", False))
    if use_refmod:
        copies = max(1, min(3, int(opts.get("refmod_copies") or 1)))
        retention = max(0.40, min(1.0, float(opts.get("refmod_retention") or 0.90)))
        ref_res = int(opts.get("refmod_resolution") or (768 if is_lean_refmod else 1024))
        max_refs = max(1, min(6, int(opts.get("refmod_max_refs") or (1 if is_lean_refmod else 2))))
        ex_inputs: dict = {
            "name": "her",
            "mode": "Full Reference",
            "concept_type": "identity",
            "background_retention": 0,
            "vae": [vae_id, 0],
            "ref_resolution": ref_res,
            "pool_h": 16,
            "pool_w": 16,
            "latent_frames": 16,
            "identity": 0,
            "merge": False,
            "motion_only": False,
            "multiplier": copies,
            "max_tokens": 0,
            "description": "",
            "save": False,
        }
        for idx_r, rf in enumerate((refmod_inps or [])[:max_refs]):
            r_load = add("LoadImage", {"image": rf}, f"RefMod Cosplay Ref {idx_r + 1}")
            ex_inputs[f"refs_image.ref_image_{idx_r}"] = [r_load, 0]
        mods_id = add("MiniMaxH3RefModExtract", ex_inputs, "Cosplay Face & Motif Lock (RefMod)")
        apply_id = add(
            "MiniMaxH3RefModApply",
            {
                "conditioning": pos,
                "mods": [mods_id, 0],
                "override": False,
                "retention": round(retention, 3),
                "curve_direction": "constant",
                "scramble_seed": -1,
                "curve_shape": "linear",
                "curve_value": 1,
            },
            "Apply Cosplay Identity Lock",
        )
        pos = [apply_id, 0]

    samp_id = add("KSamplerSelect", {"sampler_name": sampler_name})
    noise_id = add("RandomNoise", {"noise_seed": int(seed)})
    guider_id = add("BasicGuider", {"model": model, "conditioning": pos})
    sigmas_id = add("BasicScheduler", {"model": model, "scheduler": scheduler_name, "steps": steps, "denoise": 1})
    out_id = add(
        "SamplerCustomAdvanced",
        {
            "noise": [noise_id, 0],
            "guider": [guider_id, 0],
            "sampler": [samp_id, 0],
            "sigmas": [sigmas_id, 0],
            "latent_image": [cond_id, 1],
        },
        "H3 Sampler",
    )

    if opts.get("low_mem_decode"):
        frames_id = add("VAEDecodeTiled", {"samples": [out_id, 0], "vae": [vae_id, 0], "tile_size": 512, "overlap": 64, "temporal_size": 64, "temporal_overlap": 8})
    else:
        frames_id = add("VAEDecode", {"samples": [out_id, 0], "vae": [vae_id, 0]})

    # Optional FlashVSR+ Turbo 2x diffusion video super-resolution (upscales 576p/640p to crisp 2K with wavelet color-fix;
    # MMAudio stays fed by base frames_id so V2A foley stays fast while CreateVideo outputs full 2x frames)
    video_frames_id = frames_id
    fvsr_map = env.get("flashvsr_models") or {}
    fvsr_dit = _wave_resolve_asset(_H3_FLASHVSR_DIT, fvsr_map)
    fvsr_proj = _wave_resolve_asset(_H3_FLASHVSR_LQ_PROJ, fvsr_map)
    fvsr_prompt = _wave_resolve_asset(_H3_FLASHVSR_PROMPT, fvsr_map)
    fvsr_tcd = _wave_resolve_asset(_H3_FLASHVSR_TCD, fvsr_map)
    if opts.get("flashvsr_2x") and env.get("has_flashvsr") and fvsr_dit and fvsr_proj and fvsr_prompt and fvsr_tcd:
        fw, fh = _h3_flashvsr_size(width, height)
        fm_id = add(
            "FlashVSR_SM_Model",
            {"dit": fvsr_dit, "lq_proj": fvsr_proj, "prompt_embed": fvsr_prompt, "version": "plus_turbo"},
            "FlashVSR+ Turbo Model",
        )
        fs_id = add(
            "FlashVSR_SM_Sampler",
            {
                "model": [fm_id, 0],
                "image": [frames_id, 0],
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
        fv_id = add("FlashVSR_SM_Vae", {"vae": "none", "tcd_encoder": fvsr_tcd}, "FlashVSR+ TCDecoder")
        video_frames_id = add(
            "FlashVSR_SM_Decoder",
            {
                "latent": [fs_id, 0],
                "vae": [fv_id, 0],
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
        if opts.get("flashvsr_downsample_720p"):
            sw, sh = _h3_supersample_720p_dims(fw * 2, fh * 2)
            video_frames_id = add(
                "ImageScale",
                {"image": [video_frames_id, 0], "upscale_method": "lanczos", "width": sw, "height": sh, "crop": "disabled"},
                f"Supersample 2K -> {sw}x{sh}",
            )

    create_inputs: dict = {"images": [video_frames_id, 0], "fps": 24}
    if eff_audio in ("mmaudio_nsfw", "mmaudio_base"):
        mm_ckpt = (mm_nsfw or mm_base) if eff_audio == "mmaudio_nsfw" else (mm_base or mm_nsfw)
        mm_pos, mm_neg = _h3_wave_mmaudio_prompt(wave, shot, opts)
        mm_mod = add("MMAudioModelLoader", {"mmaudio_model": mm_ckpt, "base_precision": "fp16"}, "MMAudio 44kHz Model")
        mm_feat = add(
            "MMAudioFeatureUtilsLoader",
            {
                "vae_model": mm_vae,
                "synchformer_model": mm_syn,
                "clip_model": mm_clip,
                "mode": "44k",
                "precision": "fp16",
            },
            "MMAudio 44kHz FeatureUtils",
        )
        mm_samp = add(
            "MMAudioSampler",
            {
                "mmaudio_model": [mm_mod, 0],
                "feature_utils": [mm_feat, 0],
                "duration": round(length / 24.0, 2),
                "steps": 25,
                "cfg": 4.5,
                "seed": int(seed) % 2147483647,
                "prompt": mm_pos,
                "negative_prompt": mm_neg,
                "mask_away_clip": False,
                "force_offload": True,
                "images": [frames_id, 0],
            },
            "MMAudio 44kHz V2A Foley",
        )
        create_inputs["audio"] = [mm_samp, 0]
    elif eff_audio == "h3_native" and avae_id is not None:
        audio_id = add("VAEDecodeAudio", {"samples": [out_id, 0], "vae": [avae_id, 0]})
        create_inputs["audio"] = [audio_id, 0]
    # eff_audio == "muted_hover": intentionally omits audio (Hover V5 speed — zero VAEDecodeAudio!)

    vid_id = add("CreateVideo", create_inputs)
    add("SaveVideo", {"video": [vid_id, 0], "filename_prefix": prefix, "format": "auto", "format.codec": "auto"}, "result")
    return g


async def _h3_wave_run_task(run: dict):
    """Autonomous multi-GPU runner for MiniMax H3 Video Action Waves."""
    ws: _WaveComfyWS | None = None
    try:
        opts = run.get("options") or {}
        wave = run.get("_wave") or {}
        shots = run.get("shots") or []
        gpus = max(1, int(run.get("gpus") or _wave_detect_gpus()))
        run["gpus"] = gpus
        # Hover-V5 zero-idle efficiency: prequeue 2x GPU depth so cards stay 100% saturated between clips
        gpu_sem = asyncio.Semaphore(gpus * 2)

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1800)) as session:
            ws = _WaveComfyWS(session, f"h3v_{run['id']}")
            ws.start()
            env = await _h3_wave_comfy_info(session)
            run["stage"] = "rendering"

            eng_key = str(opts.get("engine") or "fast_hero_fl2va").lower()
            engine_lbl = (
                "Eros Max β6"
                if eng_key in ("fast_eros", "eros", "eros_max")
                else ("Budget Clean 6s" if eng_key in ("budget_clean", "budget", "clean_6s")
                      else ("Fast Hero 20st" if eng_key in ("fast_hero_fl2va", "fast_hero") else "Ultra Hero FL2VA"))
            )
            max_dur_b = opts.get("max_duration_sec")
            badges = [engine_lbl, f"2× Prequeue ({gpus} GPU)"]
            if max_dur_b and float(max_dur_b) > 0:
                badges.append(f"Cap {int(float(max_dur_b))}s")
            if env.get("models", {}).get("vae_fp16"):
                badges.append("FP16 VAE")
            if opts.get("refmod_enabled", eng_key not in ("budget_clean", "budget", "clean_6s")) and env.get("has_refmod"):
                badges.append(f"RefMod {int(round(float(opts.get('refmod_retention') or 0.9) * 100))}%")
            req_aud = str(opts.get("audio_engine") or "mmaudio_nsfw").lower()
            if req_aud == "muted_hover":
                badges.append("Muted Hover")
            elif req_aud == "mmaudio_nsfw" and env.get("models", {}).get("mmaudio_nsfw"):
                badges.append("MMAudio NSFW 44kHz")
            elif req_aud == "mmaudio_base" and env.get("models", {}).get("mmaudio_base"):
                badges.append("MMAudio 44kHz")
            else:
                badges.append("H3 Native Audio")
            if opts.get("first_block_cache", True) and (env.get("has_easycache") or env.get("has_fbc")):
                is_hm = str(wave.get("actionKey") or "").lower() in ("oral_deepthroat", "cumshot_finish", "doggy_rear_anal", "cowgirl_riding", "missionary_press")
                ec_lbl = "EasyCache 0.12" if is_hm else "EasyCache 0.15"
                badges.append(ec_lbl if ((eng_key.startswith("fast_hero") or eng_key == "budget_clean") and env.get("has_easycache")) else ("First-Block Cache" if env.get("has_fbc") else ec_lbl))
            if opts.get("fast_attn", True) and env.get("has_fast_attn"):
                badges.append("Kitchen INT8 Attn")
            if opts.get("flashvsr_2x") and env.get("models", {}).get("flashvsr_turbo"):
                badges.append("FlashVSR+ 2×")
            w_loras_n = int((env.get("models") or {}).get("h3_wave_loras_installed") or 0)
            w_loras_tot = int((env.get("models") or {}).get("h3_wave_loras_total") or 12)
            if w_loras_n > 0:
                badges.append(f"Deooeo LoRAs {w_loras_n}/{w_loras_tot}")
            badges.append("Zero Music")
            run["speed_badges"] = badges

            try:
                all_chars = {c["id"]: c for c in json.load(open(CHAR_FILE, encoding="utf-8")) if isinstance(c, dict) and c.get("id")}
            except (OSError, ValueError):
                all_chars = {}

            _wave_log(run, f"LAUNCH H3 VIDEO WAVE '{run['wave_name']}' · {len(run['chars'])} char(s) × {len(shots)} shot(s) on {gpus} GPU(s) ({', '.join(badges)})")

            async def _run_char(entry: dict):
                cid = entry["id"]
                disp = entry["name"]
                c = all_chars.get(cid)
                if not c:
                    entry.update(status="error", step="error", error="Character not found")
                    run["failed_chars"] += 1
                    return
                t0 = time.time()
                entry.update(status="running", step="staging", done_shots=0)
                try:
                    dna = _wave_classify_dna(c)
                    partner_skin = str(opts.get("partner_skin") or "auto")
                    anchor_ov = entry.get("anchor_override")
                    picked_base = _h3_wave_pick_anchor_and_refmod(c, wave, partner_skin=partner_skin, anchor_override=anchor_ov)
                    if not picked_base["anchor"]:
                        raise RuntimeError("No anchor still or cover picture found for character")

                    refmod_inps: list[str] = []
                    if opts.get("refmod_enabled", True) and env.get("has_refmod"):
                        for r_ref in picked_base["refmod_refs"]:
                            try:
                                await _cloud_ensure_ref(r_ref)
                                refmod_inps.append(await asyncio.to_thread(_wave_to_input_local, r_ref))
                            except Exception:  # noqa: BLE001
                                pass

                    # Cache staged anchor filenames per distinct still so shots with different sub-poses (e.g. cowgirl vs rev_cowgirl)
                    # automatically grab their exact matching Cosplay-50 Wave A–F still without duplicate staging!
                    anchor_inp_cache: dict[tuple[str, str, str], str] = {}
                    anchor_lock = asyncio.Lock()

                    async def _stage_anchor(ref_d: dict) -> str:
                        key = (str(ref_d.get("type") or "output"), str(ref_d.get("subfolder") or ""), str(ref_d.get("filename") or ""))
                        async with anchor_lock:
                            if key in anchor_inp_cache:
                                return anchor_inp_cache[key]
                            await _cloud_ensure_ref(ref_d)
                            inp_n = await asyncio.to_thread(_wave_to_input_local, ref_d)
                            anchor_inp_cache[key] = inp_n
                            return inp_n

                    slug = picked_base["slug"]
                    action_key = str(wave.get("actionKey") or run.get("wave_id") or "h3_wave")
                    _wave_log(
                        run,
                        f"START {disp}: default_anchor={picked_base['anchor_source']} ({picked_base['matched_ftag'] or picked_base['anchor']['filename']}), "
                        f"refmod={len(refmod_inps)} ref(s), motifs={dna.get('keep_always') or 'auto'}",
                    )

                    async def _run_shot(idx: int, sh: dict):
                        await _wave_wait_if_paused(run)
                        if run.get("cancelled"):
                            raise asyncio.CancelledError("cancelled")
                        ftag = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(sh.get("ftag") or f"shot_{idx + 1}")).strip("_")[:48] or f"shot_{idx + 1}"
                        # Hover-V5 efficiency: skip already-rendered clips on resume
                        out_sub = f"studio/h3_waves/{slug}/{action_key}"
                        out_dir = os.path.join(OUTPUT, *out_sub.split("/"))
                        if opts.get("skip_existing", True) and os.path.isdir(out_dir):
                            existing = next(
                                (f for f in sorted(os.listdir(out_dir), reverse=True)
                                 if f.lower().startswith(f"{disp}_{ftag}".lower()) and f.lower().endswith((".mp4", ".webm", ".mov"))),
                                None,
                            )
                            if existing:
                                clean_ref = {"filename": existing, "subfolder": out_sub, "type": "output"}
                                entry["done_shots"] += 1
                                run["done_shots"] += 1
                                run["recent_outputs"] = (run.get("recent_outputs") or [])[-23:] + [{
                                    **clean_ref, "char": disp, "ftag": ftag, "title": str(sh.get("title") or ftag), "action_key": action_key, "media": "video",
                                }]
                                _wave_log(run, f"SKIP EXISTING {disp} · {ftag} -> {existing}")
                                return
                        picked_sh = _h3_wave_pick_anchor_and_refmod(c, wave, shot=sh, partner_skin=partner_skin, anchor_override=anchor_ov)
                        anchor_ref = picked_sh["anchor"] or picked_base["anchor"]
                        anchor_inp = await _stage_anchor(anchor_ref)
                        resolved = _h3_wave_resolve_prompt(
                            sh,
                            dna,
                            use_portable=bool(opts.get("use_portable", True)),
                            motif_lock=bool(opts.get("motif_lock", True)),
                            env_mode=str(opts.get("env_mode") or "match_anchor"),
                            voice_mode=str(opts.get("voice_mode") or "nonverbal"),
                            saliva_foley_boost=opts.get("saliva_foley_boost"),
                            multi_angle_cut=bool(opts.get("multi_angle_cut", False)),
                            partner_skin=partner_skin,
                            anchor_ftag=picked_sh["matched_ftag"],
                            global_prefix=str(run.get("global_prefix") or ""),
                            global_suffix=str(run.get("global_suffix") or ""),
                        )
                        seed = random.randint(1, 2**31 - 1)
                        if opts.get("vision_enhance"):
                            anchor_abs = os.path.join(INPUT, *anchor_inp.split("/"))
                            enh_p, enh_prov = await _h3_enhance_wave_prompt(
                                session, anchor_abs, resolved, sh, wave, dna, opts, env, run, ws, seed
                            )
                            if enh_prov != "template":
                                resolved = enh_p
                                _wave_log(run, f"ENHANCE {disp} · {ftag} via {enh_prov}")
                        prefix = f"studio/h3_waves/{slug}/{action_key}/{disp}_{ftag}"
                        graph = _h3_wave_build_graph(
                            anchor_inp, resolved, sh, env, opts, seed, prefix, wave=wave, refmod_inps=refmod_inps
                        )
                        async with gpu_sem:
                            entry["step"] = f"{ftag} ({entry['done_shots'] + 1}/{len(shots)})"
                            run["stage_detail"] = f"{disp} · {ftag} ({run['done_shots']}/{run['total_shots']})"
                            outs = await _wave_queue_and_wait(session, graph, run, timeout=1500, ws=ws)
                        vid_ref = _h3_wave_first_video(outs)
                        if not vid_ref:
                            raise RuntimeError(f"{ftag}: ComfyUI returned no video file")
                        clean_ref = {
                            "filename": vid_ref["filename"],
                            "subfolder": vid_ref.get("subfolder", ""),
                            "type": vid_ref.get("type", "output"),
                        }
                        await _wave_tag_catalog(cid, disp, clean_ref, f"{run['wave_name']} · {disp} · {ftag}", resolved)
                        entry["done_shots"] += 1
                        run["done_shots"] += 1
                        run["recent_outputs"] = (run.get("recent_outputs") or [])[-23:] + [{
                            **clean_ref,
                            "char": disp,
                            "ftag": ftag,
                            "title": str(sh.get("title") or ftag),
                            "action_key": action_key,
                            "media": "video",
                        }]
                        _wave_log(run, f"CLIP {disp} · {ftag} -> {clean_ref['subfolder']}/{clean_ref['filename']}")

                    await asyncio.gather(*(_run_shot(i, sh) for i, sh in enumerate(shots)))
                    elapsed = round(time.time() - t0, 1)
                    entry.update(status="done", step="done", elapsed_s=elapsed)
                    run["done_chars"] += 1
                    _wave_log(run, f"DONE {disp}: {len(shots)} video clip(s) in {elapsed}s ({run['done_chars']}/{run['total_chars']})")
                except asyncio.CancelledError:
                    entry.update(status="cancelled", step="cancelled")
                    raise
                except Exception as e:  # noqa: BLE001
                    entry.update(status="error", step="error", error=str(e)[:260])
                    run["failed_chars"] += 1
                    _wave_log(run, f"FAIL {disp}: {str(e)[:220]}")

            await asyncio.gather(*(_run_char(ent) for ent in run["chars"]))

            if run.get("cancelled"):
                run["status"] = "cancelled"
                run["stage"] = "cancelled"
                run["stage_detail"] = "Cancelled by user"
            else:
                run["status"] = "done"
                run["stage"] = "done"
                run["stage_detail"] = f"Complete · {run['done_shots']}/{run['total_shots']} video clip(s)"
                if opts.get("drive_backup", True) and _proton_on() and run["done_shots"] > 0:
                    _spawn(proton_sync(full=False, force=False, bundles=False))
                    _wave_log(run, "Triggered incremental Google Drive backup for H3 video wave clips")
    except asyncio.CancelledError:
        run["status"] = "cancelled"
        run["stage"] = "cancelled"
    except Exception as e:  # noqa: BLE001
        run["status"] = "error"
        run["stage"] = "error"
        run["error"] = str(e)[:300]
        _wave_log(run, f"H3 Wave error: {str(e)[:260]}")
    finally:
        if ws is not None:
            await ws.close()
        run["ended_at"] = time.time()


async def h3_waves_list(req):
    """GET /studio-api/h3-waves — Return all 10 H3 Video Action Waves + rental H3 capabilities + recent runs."""
    catalog = _load_h3_video_waves()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
            env = await _h3_wave_comfy_info(s)
    except Exception:  # noqa: BLE001
        env = {"has_h3_i2v": False, "has_refmod": False, "has_fbc": False, "has_sigma_shift": False, "has_fast_attn": False, "models": {}}
    runs = sorted(H3_WAVE_RUNS.values(), key=lambda r: -(r.get("started_at") or 0))[:12]
    active = next((r["id"] for r in runs if r.get("status") in ("running", "paused")), None)
    return web.json_response({
        "schemaVersion": catalog.get("schemaVersion"),
        "totalWaves": catalog.get("totalWaves", 0),
        "totalShots": catalog.get("totalShots", 0),
        "totalSingleGirlReady": catalog.get("totalSingleGirlReady", 0),
        "totalRecommendedFlagship": catalog.get("totalRecommendedFlagship", 0),
        "motifAndFaceLock": catalog.get("motifAndFaceLock") or {},
        "waves": catalog.get("waves") or [],
        "runs": [_wave_public(r, brief=True) for r in runs],
        "active_id": active,
        "gpus": _wave_detect_gpus(),
        "env": {
            "has_h3_i2v": bool(env.get("has_h3_i2v")),
            "has_refmod": bool(env.get("has_refmod")),
            "has_fbc": bool(env.get("has_fbc")),
            "has_easycache": bool(env.get("has_easycache")),
            "has_sigma_shift": bool(env.get("has_sigma_shift")),
            "has_fast_attn": bool(env.get("has_fast_attn")),
            "has_mmaudio": bool(env.get("has_mmaudio")),
            "models": env.get("models") or {},
        },
    })


async def h3_waves_preview(req):
    """POST /studio-api/h3-waves/preview — Resolve cosplay motifs, anchor still, and RefMod refs for a char + wave + shot."""
    d = await req.json()
    catalog = _load_h3_video_waves()
    wave_id = str(d.get("wave_id") or "")
    shot_id = str(d.get("shot_id") or "")
    char_id = str(d.get("char_id") or "")
    partner_skin = str(d.get("partner_skin") or "auto")
    env_mode = str(d.get("env_mode") or "match_anchor")
    voice_mode = str(d.get("voice_mode") or "nonverbal")
    saliva_boost = d.get("saliva_foley_boost")
    multi_angle_cut = bool(d.get("multi_angle_cut", False))
    use_portable = bool(d.get("use_portable", True))
    motif_lock = bool(d.get("motif_lock", True))

    wave = next((w for w in (catalog.get("waves") or []) if w.get("id") == wave_id or w.get("actionKey") == wave_id), None)
    if not wave:
        return web.json_response({"error": f"Unknown H3 video wave: {wave_id}"}, status=404)
    shots = wave.get("shots") or []
    shot = next((s for s in shots if s.get("id") == shot_id or s.get("ftag") == shot_id), None) or (shots[0] if shots else None)
    if not shot:
        return web.json_response({"error": "No shots in wave"}, status=404)

    c = None
    if char_id:
        try:
            all_chars = {x["id"]: x for x in json.load(open(CHAR_FILE, encoding="utf-8")) if isinstance(x, dict) and x.get("id")}
            c = all_chars.get(char_id)
        except (OSError, ValueError):
            c = None

    dna = _wave_classify_dna(c) if c else {}
    picked = _h3_wave_pick_anchor_and_refmod(c, wave, shot=shot, partner_skin=partner_skin) if c else {
        "slug": "", "name": "", "anchor": None, "anchor_source": "none", "matched_ftag": "", "refmod_refs": []
    }
    resolved = _h3_wave_resolve_prompt(
        shot,
        dna,
        use_portable=use_portable,
        motif_lock=motif_lock,
        env_mode=env_mode,
        voice_mode=voice_mode,
        saliva_foley_boost=saliva_boost,
        multi_angle_cut=multi_angle_cut,
        partner_skin=partner_skin,
        anchor_ftag=picked["matched_ftag"],
        global_prefix=str(d.get("global_prefix") or ""),
        global_suffix=str(d.get("global_suffix") or ""),
    )
    enhanced_provider = "template"
    if bool(d.get("vision_enhance")) and picked.get("anchor"):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
                env = await _h3_wave_comfy_info(session)
                await _cloud_ensure_ref(picked["anchor"])
                anc_inp = await asyncio.to_thread(_wave_to_input_local, picked["anchor"])
                anc_abs = os.path.join(INPUT, *anc_inp.split("/"))
                enh_opts = {
                    "voice_mode": voice_mode,
                    "saliva_foley_boost": saliva_boost,
                    "multi_angle_cut": multi_angle_cut,
                    "partner_skin": partner_skin,
                    "max_duration_sec": d.get("max_duration_sec") or shot.get("durationSec") or 6.0,
                    "use_realism_lora": bool(d.get("use_realism_lora", True)),
                }
                resolved, enhanced_provider = await _h3_enhance_wave_prompt(
                    session, anc_abs, resolved, shot, wave, dna, enh_opts, env, None, None, random.randint(1, 2**31 - 1)
                )
        except Exception:  # noqa: BLE001
            enhanced_provider = "template"
    mm_pos, mm_neg = _h3_wave_mmaudio_prompt(wave, shot, {"voice_mode": voice_mode, "saliva_foley_boost": saliva_boost})
    return web.json_response({
        "wave_id": wave["id"],
        "shot_id": shot["id"],
        "ftag": shot.get("ftag"),
        "title": shot.get("title"),
        "duration_sec": shot.get("durationSec"),
        "resolved_prompt": resolved,
        "enhanced_provider": enhanced_provider,
        "mmaudio_prompt": mm_pos,
        "mmaudio_negative": mm_neg,
        "char_dna": {
            "name": dna.get("name", ""),
            "ethnicity": dna.get("ethnicity", ""),
            "hair": dna.get("hair", ""),
            "keep_always": dna.get("keep_always", ""),
            "costume_kink": dna.get("costume_kink", ""),
            "room": dna.get("room", ""),
        },
        "anchor": picked["anchor"],
        "anchor_source": picked["anchor_source"],
        "matched_ftag": picked["matched_ftag"],
        "refmod_refs": picked["refmod_refs"],
        "refModDefaults": wave.get("refModDefaults") or {},
    })


async def h3_waves_start(req):
    """POST /studio-api/h3-waves/start — Launch a multi-GPU MiniMax H3 Video Action Wave run."""
    if any(r.get("status") in ("running", "paused") for r in H3_WAVE_RUNS.values()):
        return web.json_response({"error": "An H3 video wave is already running — pause or stop it first"}, status=409)
    d = await req.json()
    catalog = _load_h3_video_waves()
    wave_id = str(d.get("wave_id") or "")
    wave = next((w for w in (catalog.get("waves") or []) if w.get("id") == wave_id or w.get("actionKey") == wave_id), None)
    if not wave:
        return web.json_response({"error": f"Unknown H3 video wave: {wave_id}"}, status=400)

    char_ids = [str(x) for x in (d.get("char_ids") or []) if str(x).strip()]
    if not char_ids:
        return web.json_response({"error": "Pick at least one character to animate"}, status=400)

    req_shots = d.get("shots")
    if isinstance(req_shots, list) and req_shots:
        shots = [s for s in req_shots if isinstance(s, dict) and (s.get("portablePrompt") or s.get("readyPrompt") or s.get("prompt"))]
    else:
        shot_ids = {str(x) for x in (d.get("shot_ids") or []) if str(x).strip()}
        if shot_ids:
            shots = [s for s in (wave.get("shots") or []) if s.get("id") in shot_ids or s.get("ftag") in shot_ids]
        else:
            shots = [s for s in (wave.get("shots") or []) if s.get("recommended")] or (wave.get("shots") or [])[:4]
    if not shots:
        return web.json_response({"error": "Select at least one H3 video shot before launching"}, status=400)

    global_prefix = str(d.get("global_prefix") or "")
    global_suffix = str(d.get("global_suffix") or "")
    for txt in [global_prefix, global_suffix, *(str(s.get("portablePrompt") or s.get("readyPrompt") or s.get("prompt") or "") for s in shots)]:
        m = _WAVE_MINOR_RE.search(txt)
        if m:
            return web.json_response({"error": f"Blocked: prompt contains disallowed minor/school word “{m.group(0)}” — adults 21+ only"}, status=400)

    try:
        all_chars = {c["id"]: c for c in json.load(open(CHAR_FILE, encoding="utf-8")) if isinstance(c, dict) and c.get("id")}
    except (OSError, ValueError):
        all_chars = {}

    anchor_overrides = d.get("anchor_overrides") if isinstance(d.get("anchor_overrides"), dict) else {}
    entries = []
    for cid in char_ids:
        c = all_chars.get(cid)
        if not c:
            continue
        disp = str((c.get("site") or {}).get("name") or c.get("name") or cid).strip()
        entries.append({
            "id": cid,
            "name": disp,
            "status": "waiting",
            "step": "queued",
            "done_shots": 0,
            "total_shots": len(shots),
            **({"anchor_override": anchor_overrides[cid]} if cid in anchor_overrides else {}),
        })
    if not entries:
        return web.json_response({"error": "No valid Studio characters found for the selected IDs"}, status=400)

    opts = d.get("options") or {}
    wid = f"h3v_{uuid.uuid4().hex[:8]}"
    ev = asyncio.Event()
    ev.set()
    run = {
        "id": wid,
        "wave_id": wave["id"],
        "wave_name": str(d.get("wave_name") or f"{wave.get('badge', '')} · {wave.get('name', wave['id'])}").strip()[:90],
        "action_key": wave.get("actionKey", ""),
        "status": "running",
        "stage": "starting",
        "stage_detail": "Starting MiniMax H3 video wave…",
        "speed_badges": [],
        "started_at": time.time(),
        "ended_at": None,
        "gpus": int(opts.get("gpus") or 0) or _wave_detect_gpus(),
        "done_chars": 0,
        "total_chars": len(entries),
        "failed_chars": 0,
        "done_shots": 0,
        "total_shots": len(entries) * len(shots),
        "chars": entries,
        "shots": shots,
        "global_prefix": global_prefix,
        "global_suffix": global_suffix,
        "options": opts,
        "recent_outputs": [],
        "log": [],
        "cancelled": False,
        "_wave": wave,
        "_resume": ev,
        "_pids": set(),
    }
    H3_WAVE_RUNS[wid] = run
    run["_task"] = _spawn(_h3_wave_run_task(run))
    return web.json_response(_wave_public(run))


async def h3_waves_status(req):
    r = H3_WAVE_RUNS.get(req.match_info["id"])
    if not r:
        raise web.HTTPNotFound(text="no such H3 wave run")
    return web.json_response(_wave_public(r))


async def h3_waves_pause(req):
    r = H3_WAVE_RUNS.get(req.match_info["id"])
    if not r:
        raise web.HTTPNotFound(text="no such H3 wave run")
    if r.get("status") == "running":
        r["_resume"].clear()
        r["status"] = "paused"
        _wave_log(r, "Paused by user (active video clips will finish, holding next clips)")
    return web.json_response(_wave_public(r))


async def h3_waves_resume(req):
    r = H3_WAVE_RUNS.get(req.match_info["id"])
    if not r:
        raise web.HTTPNotFound(text="no such H3 wave run")
    if r.get("status") == "paused":
        r["status"] = "running"
        r["_resume"].set()
        _wave_log(r, "Resumed by user")
    return web.json_response(_wave_public(r))


async def h3_waves_cancel(req):
    r = H3_WAVE_RUNS.get(req.match_info["id"])
    if not r:
        raise web.HTTPNotFound(text="no such H3 wave run")
    r["cancelled"] = True
    r["_resume"].set()
    r["status"] = "cancelled"
    t = r.get("_task")
    if t and not t.done():
        t.cancel()
    pids = list(r.get("_pids") or [])
    async def _abort_comfy():
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
                if pids:
                    await s.post(f"{COMFY}/queue", json={"delete": pids})
                await s.post(f"{COMFY}/interrupt", json={})
        except Exception:  # noqa: BLE001
            pass
    _spawn(_abort_comfy())
    _wave_log(r, f"Stop requested ({len(pids)} active H3 ComfyUI job(s) interrupted)")
    return web.json_response(_wave_public(r))


# ==============================================================================
# STANDALONE 6-ARM A/B BENCHMARK & OBJECTIVE METRICS PANEL (/studio-api/ab-bench)
# On-demand only (never auto-runs at boot) — zero URL copy-paste, runs locally on rental!
# ==============================================================================
AB_BENCH_RUNS: dict[str, dict] = {}
_AB_RUNS_FILE = os.path.join(STATE, "ab_bench_runs.json")
_AB_ULTRA_BASELINE_SEC = 185.0

_AB_ARMS: list[dict] = [
    {
        "id": "arm1_h3_budget",
        "short": "Arm 1 · H3 Budget 6s",
        "family": "h3_i2v",
        "badge": "CHEAPEST I2V",
        "tagline": "Pure I2V · 576×1024 · 20 steps · EasyCache · FP16 VAE",
        "output_res": "576×1024",
        "est_sec_5090": 48.0,
        "proj_likeness": 84.0,
        "proj_sharpness": 79.0,
        "proj_stability": 87.0,
        "proj_drift": -4.2,
        "nsfw_grade": "A+ (Native H3 + 12 Deooeo LoRAs)",
        "opts": {
            "engine": "budget_clean", "aspect": "9:16", "megapixels": 0.55, "steps": 20, "max_duration_sec": 6,
            "audio_engine": "mmaudio_nsfw", "voice_mode": "nonverbal", "saliva_foley_boost": True,
            "refmod_enabled": False, "first_block_cache": True, "fast_attn": True,
            "use_realism_lora": True, "use_mystic_lora": True, "use_shot_loras": True, "flashvsr_2x": False,
        },
    },
    {
        "id": "arm2_h3_budget_fvsr",
        "short": "Arm 2 · H3 Budget + FlashVSR+ 2×",
        "family": "h3_i2v",
        "badge": "2K PURE I2V",
        "tagline": "Arm 1 + FlashVSR+ Turbo 2× → 1152×2048 2K wavelet",
        "output_res": "1152×2048 (2K)",
        "est_sec_5090": 64.0,
        "proj_likeness": 86.0,
        "proj_sharpness": 94.0,
        "proj_stability": 89.0,
        "proj_drift": -3.6,
        "nsfw_grade": "A+ (Native H3 + 12 Deooeo LoRAs + 2K skin)",
        "requires_flashvsr": True,
        "opts": {
            "engine": "budget_clean", "aspect": "9:16", "megapixels": 0.55, "steps": 20, "max_duration_sec": 6,
            "audio_engine": "mmaudio_nsfw", "voice_mode": "nonverbal", "saliva_foley_boost": True,
            "refmod_enabled": False, "first_block_cache": True, "fast_attn": True,
            "use_realism_lora": True, "use_mystic_lora": True, "use_shot_loras": True, "flashvsr_2x": True,
        },
    },
    {
        "id": "arm3_h3_fast_hero",
        "short": "Arm 3 · H3 Fast Hero 8s",
        "family": "h3_i2v",
        "badge": "CURRENT BASELINE",
        "tagline": "Hover-V5 proven · 640×1152 · 8s · 1-ref RefMod lock",
        "output_res": "640×1152",
        "est_sec_5090": 98.0,
        "proj_likeness": 90.0,
        "proj_sharpness": 85.0,
        "proj_stability": 91.0,
        "proj_drift": -2.4,
        "nsfw_grade": "A+ (Proven Hover-V5 + generates <Video 1> master)",
        "opts": {
            "engine": "fast_hero_fl2va", "aspect": "9:16", "megapixels": 0.70, "steps": 20, "max_duration_sec": 8,
            "audio_engine": "mmaudio_nsfw", "voice_mode": "nonverbal", "saliva_foley_boost": True,
            "refmod_enabled": True, "refmod_retention": 0.90, "first_block_cache": True, "fast_attn": True,
            "use_realism_lora": True, "use_mystic_lora": True, "use_shot_loras": True, "flashvsr_2x": False,
        },
    },
    {
        "id": "arm4_viggle_480",
        "short": "Arm 4 · Viggle 20B Swap 480p",
        "family": "viggle_swap",
        "badge": "FASTEST 6-STEP",
        "tagline": "Viggle 6-step · 480×832 · Frame-0 pin + <Pic 2> ID ref",
        "output_res": "480×832",
        "est_sec_5090": 26.0,
        "proj_likeness": 92.0,
        "proj_sharpness": 74.0,
        "proj_stability": 94.0,
        "proj_drift": -1.5,
        "nsfw_grade": "B+ (Uncensored Frame-0 swap + optional H3 Unlocked)",
        "requires_viggle": True,
        "viggle": {"short_edge": 480, "flashvsr_2x": False, "keyframe_until": 0.9},
    },
    {
        "id": "arm5_viggle_480_fvsr",
        "short": "Arm 5 · Viggle 480p + FlashVSR+ 2×",
        "family": "viggle_swap",
        "badge": "100× MASS-SCALE CANDIDATE",
        "tagline": "Viggle 6-step 480p + FlashVSR+ Turbo 2× → 1024×1792 2K",
        "output_res": "1024×1792 (2K)",
        "est_sec_5090": 41.0,
        "proj_likeness": 93.0,
        "proj_sharpness": 95.0,
        "proj_stability": 95.0,
        "proj_drift": -1.3,
        "nsfw_grade": "A- (Clone 1 master across 50 girls + 2K skin pores)",
        "requires_viggle": True,
        "requires_flashvsr": True,
        "viggle": {"short_edge": 480, "flashvsr_2x": True, "keyframe_until": 0.9},
    },
    {
        "id": "arm6_viggle_736",
        "short": "Arm 6 · Viggle 20B Swap 736p",
        "family": "viggle_swap",
        "badge": "NATIVE 736P HERO",
        "tagline": "Viggle 6-step · 736×1280 native · compares vs Arm 5",
        "output_res": "736×1280",
        "est_sec_5090": 68.0,
        "proj_likeness": 95.0,
        "proj_sharpness": 91.0,
        "proj_stability": 95.0,
        "proj_drift": -1.1,
        "nsfw_grade": "A (Best native micro-face detail on distant shots)",
        "requires_viggle": True,
        "viggle": {"short_edge": 736, "flashvsr_2x": False, "keyframe_until": 0.9},
    },
]


def _ab_viggle_frames_floor(seconds: float) -> int:
    raw = max(5, int(math.floor(seconds * 24.0)))
    floored = max(5, raw - ((raw - 5) % 17))
    return max(90, min(345, floored))


def _ab_compute_economics(
    sec_per_clip: float,
    likeness: float,
    sharpness: float,
    stability: float,
    spot_hr: float = 0.28,
    ondemand_hr: float = 0.44,
) -> dict:
    s = max(1.0, float(sec_per_clip))
    c1 = 3600.0 / s
    c8 = c1 * 8.0 * 0.94
    u_spot = (s / 3600.0) * spot_hr
    u_od = (s / 3600.0) * ondemand_hr
    qual = round(0.42 * likeness + 0.36 * sharpness + 0.22 * stability, 1)
    eff = round(qual / max(0.05, u_spot * 100.0), 1)
    return {
        "sec_per_clip": round(s, 1),
        "speedup_vs_ultra": round(_AB_ULTRA_BASELINE_SEC / s, 2),
        "clips_per_hr_1gpu": round(c1, 1),
        "clips_per_hr_8gpu": round(c8, 0),
        "cost_per_clip_spot": round(u_spot, 5),
        "cost_500_spot": round(u_spot * 500.0, 2),
        "cost_3000_spot": round(u_spot * 3000.0, 2),
        "cost_3000_ondemand": round(u_od * 3000.0, 2),
        "hours_3000_8gpu": round(3000.0 / max(1.0, c8), 2),
        "quality_score": qual,
        "efficiency_index": eff,
    }


def _ab_viggle_prompt(char_desc: str, seconds: float, num_pics: int = 2, is_explicit: bool = False) -> str:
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
        "Her exact face, eyes, hair color, skin tone, and proportions stay anchored to <Picture 2> even when turning or moving."
        if num_pics >= 2
        else ""
    )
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
        f"[Shot 1] 00:00.000 - {end_ts}: <Subject 1> appears in the exact position and framing of the woman in <Video 1>, performing identical physical motion, posture shifts, natural blinking, eye contact, and facial expressions frame by frame with natural unretouched skin detail and realistic hair physics under the scene's lighting.",
        "",
        "overall_soundscape:",
        "Natural room ambience and physical motion foley matching <Video 1>.",
        "",
        "non_diegetic_music:",
        "N/A",
    ])


def _ab_stage1_frame0_graph(
    frame0_inp: str,
    char_ref_inp: str,
    char_desc: str,
    seed: int,
    prefix: str,
    env: dict,
    *,
    is_explicit: bool = False,
) -> dict:
    """Build Stage 1 Frame-0 swap graph (FinePorn_V + Krea 2 Identity Edit V2 for explicit; Qwen 2.1 Viggle Swap or Krea 2 for clothed)."""
    g: dict = {}
    nid = [0]

    def add(cls: str, inputs: dict, title: str | None = None) -> str:
        nid[0] += 1
        k = str(nid[0])
        g[k] = {"class_type": cls, "inputs": inputs, **({"_meta": {"title": title}} if title else {})}
        return k

    unets = env.get("unets") or {}
    loras = env.get("loras") or {}
    clips = env.get("clips") or {}
    vaes = env.get("vaes") or {}
    kitchen = bool(env.get("has_fast_attn", False))

    q_unet = _wave_resolve_asset("qwen_image_2.1_int8_convrot.safetensors", unets)
    q_swap = _wave_resolve_asset("qwen21/viggle-image-swap-v0.1-lora.safetensors", loras)
    q_turb = _wave_resolve_asset("qwen21/Qwen-Image-2.1-viggle-turbo-v0.3-6step-lora-r128.safetensors", loras)
    if (not is_explicit) and q_unet and q_swap and q_turb:
        u = add("UNETLoader", {"unet_name": q_unet, "weight_dtype": "default"}, "Qwen 2.1 INT8")
        l1 = add("ViggleTurboLora", {"model": [u, 0], "lora_name": q_swap, "strength": 1.0}, "Viggle Image Swap LoRA")
        l2 = add("ViggleTurboLora", {"model": [l1, 0], "lora_name": q_turb, "strength": 1.0}, "Viggle 6-step Turbo")
        clip = add("CLIPLoader", {"clip_name": _wave_resolve_asset("qwen3vl_8b_int8_convrot.safetensors", clips) or "qwen3vl_8b_int8_convrot.safetensors", "type": "qwen_image", "device": "default"})
        vae = add("VAELoader", {"vae_name": _wave_resolve_asset("qwen_image_2.1_vae_bf16.safetensors", vaes) or "qwen_image_2.1_vae_bf16.safetensors"})
        im1 = add("LoadImage", {"image": frame0_inp}, "Source Frame 0")
        im2 = add("LoadImage", {"image": char_ref_inp}, "Target Character Ref")
        prompt = f"Replace the woman in Picture 1 with the exact adult woman from Picture 2 ({char_desc}). Keep the exact pose, framing, camera angle, background, and lighting of Picture 1 unchanged. Natural unretouched skin."
        pos = add("TextEncodeQwenImageEditPlus", {"clip": [clip, 0], "vae": [vae, 0], "prompt": prompt, "image1": [im1, 0], "image2": [im2, 0]})
        neg = add("ConditioningZeroOut", {"conditioning": [pos, 0]})
        lat = add("VAEEncode", {"pixels": [im1, 0], "vae": [vae, 0]})
        sig = add("ManualSigmas", {"sigmas": "1.0, 0.990476, 0.965243, 0.923077, 0.8, 0.631579, 0.0"})
        samp = add("KSamplerSelect", {"sampler_name": "euler"})
        noise = add("RandomNoise", {"noise_seed": int(seed)})
        guider = add("CFGGuider", {"model": [l2, 0], "positive": [pos, 0], "negative": [neg, 0], "cfg": 1.0})
        out = add("SamplerCustomAdvanced", {"noise": [noise, 0], "guider": [guider, 0], "sampler": [samp, 0], "sigmas": [sig, 0], "latent_image": [lat, 0]})
        dec = add("VAEDecode", {"samples": [out, 0], "vae": [vae, 0]})
        add("SaveImage", {"images": [dec, 0], "filename_prefix": prefix}, "result")
        return g

    k_unet = (
        (_wave_resolve_asset("civitai/FinePorn_V_fp8.safetensors", unets) if is_explicit else None)
        or _wave_resolve_asset("krea2_turbo_fp8_scaled.safetensors", unets)
        or "krea2_turbo_fp8_scaled.safetensors"
    )
    k_edit = _wave_resolve_asset("Krea2/krea2_identity_edit_v2.safetensors", loras) or "Krea2/krea2_identity_edit_v2.safetensors"
    k_clip = (
        _wave_resolve_asset("qwen3VL4BAbliteratedComfyui_v10_full_fp8.safetensors", clips)
        or _wave_resolve_asset("qwen3vl_4b_fp8_scaled.safetensors", clips)
        or "qwen3VL4BAbliteratedComfyui_v10_full_fp8.safetensors"
    )
    k_vae = _wave_resolve_asset("qwen_image_vae.safetensors", vaes) or "qwen_image_vae.safetensors"
    u = add("UNETLoader", {"unet_name": k_unet, "weight_dtype": "default"}, "Krea 2 Frame-0 Swap UNET")
    model: list = [u, 0]
    if kitchen:
        fa = add("ModelAttentionBackend", {"model": model, "attention": "comfy kitchen attention"}, "Fast Attention")
        model = [fa, 0]
    ed = add("LoraLoaderModelOnly", {"model": model, "lora_name": k_edit, "strength_model": 1.0}, "Krea 2 Identity Edit V2")
    model = [ed, 0]
    clip = add("CLIPLoader", {"clip_name": k_clip, "type": "krea2", "device": "default"})
    vae = add("VAELoader", {"vae_name": k_vae})
    im_a = add("LoadImage", {"image": frame0_inp}, "Source Frame 0")
    sc_a = add("ImageScaleToTotalPixels", {"image": [im_a, 0], "upscale_method": "lanczos", "megapixels": 0.95, "resolution_steps": 16})
    lat_a = add("VAEEncode", {"pixels": [sc_a, 0], "vae": [vae, 0]})
    im_b = add("LoadImage", {"image": char_ref_inp}, "Target Character Ref")
    sc_b = add("ImageScaleToTotalPixels", {"image": [im_b, 0], "upscale_method": "lanczos", "megapixels": 0.75, "resolution_steps": 16})
    lat_b = add("VAEEncode", {"pixels": [sc_b, 0], "vae": [vae, 0]})
    patched = add(
        "Krea2EditModelPatch",
        {
            "model": model, "source_latent": [lat_a, 0], "ref_boost": 1.6, "ref_boost_a": 1.0,
            "fit_mode": "fit", "vae": [vae, 0], "source_image": [sc_a, 0], "target_latent": [lat_a, 0],
            "source_latent_b": [lat_b, 0], "source_image_b": [sc_b, 0],
            "ref_position": "beside (right of target)", "ref_position_a": "aligned (trained)",
        },
        "Krea 2 Frame-0 Swap",
    )
    prompt = f"In Image A, replace the woman with the exact adult woman from Image B ({char_desc}), preserving her exact face, eyes, hair, skin tone, and body proportions from Image B while matching the exact pose, framing, lighting, and room background of Image A. Natural candid photography."
    pos = add("Krea2EditGroundedEncode", {"clip": [clip, 0], "prompt": prompt, "grounding_px": 768, "system_prompt": "", "image": [sc_a, 0], "image_b": [sc_b, 0]})
    neg = add("Krea2EditGroundedEncode", {"clip": [clip, 0], "prompt": "", "grounding_px": 768, "system_prompt": "", "image": [sc_a, 0], "image_b": [sc_b, 0]})
    out = add("KSampler", {"model": [patched, 0], "seed": int(seed), "steps": 8, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple", "positive": [pos, 0], "negative": [neg, 0], "latent_image": [lat_a, 0], "denoise": 1.0})
    dec = add("VAEDecode", {"samples": [out, 0], "vae": [vae, 0]})
    add("SaveImage", {"images": [dec, 0], "filename_prefix": prefix}, "result")
    return g


def _ab_viggle_graph(
    video_inp: str,
    ref_inps: list[str],
    prompt: str,
    seed: int,
    prefix: str,
    env: dict,
    *,
    seconds: float = 5.9,
    short_edge: int = 480,
    portrait: bool = True,
    keyframe_until: float = 0.9,
    pins: str = "0",
    flashvsr_2x: bool = False,
    downsample_720p: bool = False,
    realism_strength: float = 0.0,
    is_explicit: bool = False,
) -> dict:
    """Build verified ComfyUI graph for Viggle Remake 20B 6-step swap + optional FlashVSR+ 2x + 720p supersample + light r34l1sm."""
    g: dict = {}
    nid = [0]

    def add(cls: str, inputs: dict, title: str | None = None) -> str:
        nid[0] += 1
        k = str(nid[0])
        g[k] = {"class_type": cls, "inputs": inputs, **({"_meta": {"title": title}} if title else {})}
        return k

    unets = env.get("unets") or {}
    vaes = env.get("vaes") or {}
    clips = env.get("clips") or {}
    loras = env.get("loras") or {}
    fvsr_map = env.get("flashvsr_models") or {}

    v_unet = _wave_resolve_asset("viggle_remake_swap_pruned_int8_convrot.safetensors", unets) or "viggle_remake_swap_pruned_int8_convrot.safetensors"
    u = add("UNETLoader", {"unet_name": v_unet, "weight_dtype": "default"}, "Viggle Remake 20B Swap (INT8)")
    model: list = [u, 0]
    if env.get("has_fast_attn", False):
        fa = add("ModelAttentionBackend", {"model": model, "attention": "comfy kitchen attention"}, "Fast Attention")
        model = [fa, 0]
    rs = max(0.0, min(0.85, float(realism_strength or 0.0)))
    if rs > 0.0:
        rl = _wave_resolve_asset(_H3_REALISM_LORA, loras)
        if rl:
            lid_r = add("LoraLoaderModelOnly", {"model": model, "lora_name": rl, "strength_model": round(rs, 3)}, f"H3 Realism r34l1sm ({rs:.2f})")
            model = [lid_r, 0]
            if not str(prompt or "").lower().lstrip().startswith("r34l1sm"):
                prompt = f"r34l1sm, {prompt}"
    if is_explicit:
        ul = _wave_resolve_asset("civitai/Minimax_H3_Unlocked_V2.safetensors", loras) or _wave_resolve_asset("civitai/M3_Unlocked_V2.safetensors", loras)
        if ul:
            lid = add("LoraLoaderModelOnly", {"model": model, "lora_name": ul, "strength_model": 0.45})
            model = [lid, 0]
    ku = add("RemakeKeyframeUntil", {"model": model, "keyframe_until": float(keyframe_until)}, f"Release keyframes < {keyframe_until}")
    model = [ku, 0]

    clip = add("CLIPLoader", {"clip_name": _wave_resolve_asset(_H3_CLIP, clips) or _H3_CLIP, "type": "minimax", "device": "default"})
    vvae = add("VAELoader", {"vae_name": _wave_resolve_asset(_H3_VAE_FP16, vaes) or _H3_VAE_FP16}, "H3 Video VAE FP16")
    avae = add("VAELoader", {"vae_name": _wave_resolve_asset(_H3_AUDIO_VAE, vaes) or _H3_AUDIO_VAE}, "H3 Audio VAE")

    frames = _ab_viggle_frames_floor(seconds)
    se = 736 if int(short_edge) == 736 else 480
    vid = add(
        "VHS_LoadVideo",
        {"video": video_inp, "force_rate": 24, "custom_width": 0, "custom_height": 0, "frame_load_cap": frames, "skip_first_frames": 0, "select_every_nth": 1, "format": "None"},
        "Master Motion Video (<Video 1>)",
    )
    pics = ref_inps[:4]
    ref_inputs: dict = {}
    for idx, f in enumerate(pics):
        ri = add("LoadImage", {"image": f}, f"Ref <Picture {idx + 1}>")
        ref_inputs[f"ref_{idx + 1}"] = [ri, 0]
    raw_pins = [int(x) for x in pins.replace(",", " ").split() if x.strip()]
    if not raw_pins:
        clean_pins = ""
    else:
        padded = [(-1 if p < 0 else min(frames - 1, p)) for p in raw_pins[: len(pics)]]
        while len(padded) < len(pics):
            padded.append(-1)
        clean_pins = ", ".join(str(p) for p in padded)
    cond = add(
        "RemakeConditioning",
        {"clip": [clip, 0], "vae": [vvae, 0], "audio_vae": [avae, 0], "source": [vid, 0], "audio": [vid, 2], "prompt": prompt, **ref_inputs, "pins": clean_pins, "frames": frames, "short_edge": se},
        "Viggle Remake Conditioning",
    )
    noise = add("RemakeNoise", {"positive": [cond, 0], "seed": int(seed)})
    guider = add("BasicGuider", {"model": model, "conditioning": [cond, 0]})
    sampler = add("KSamplerSelect", {"sampler_name": "euler"})
    sigmas = add("ManualSigmas", {"sigmas": "1.0, 0.990476, 0.965243, 0.923077, 0.8, 0.631579, 0.0"}, "Viggle 6-step sigmas")
    out = add("SamplerCustomAdvanced", {"noise": [noise, 0], "guider": [guider, 0], "sampler": [sampler, 0], "sigmas": [sigmas, 0], "latent_image": [cond, 1]}, "Viggle 6-step Sampler")
    dec = add("VAEDecode", {"samples": [out, 0], "vae": [vvae, 0]}, "FP16 Video Decode")

    frames_node = dec
    fvsr_dit = _wave_resolve_asset(_H3_FLASHVSR_DIT, fvsr_map)
    fvsr_proj = _wave_resolve_asset(_H3_FLASHVSR_LQ_PROJ, fvsr_map)
    fvsr_prompt = _wave_resolve_asset(_H3_FLASHVSR_PROMPT, fvsr_map)
    fvsr_tcd = _wave_resolve_asset(_H3_FLASHVSR_TCD, fvsr_map)
    if flashvsr_2x and env.get("has_flashvsr") and fvsr_dit and fvsr_proj and fvsr_prompt and fvsr_tcd:
        long_edge = (se * 16 // 9 // 32) * 32
        bw, bh = (se, long_edge) if portrait else (long_edge, se)
        fw, fh = _h3_flashvsr_size(bw, bh)
        fm = add("FlashVSR_SM_Model", {"dit": fvsr_dit, "lq_proj": fvsr_proj, "prompt_embed": fvsr_prompt, "version": "plus_turbo"}, "FlashVSR+ Turbo Model")
        fs = add(
            "FlashVSR_SM_Sampler",
            {"model": [fm, 0], "image": [dec, 0], "width": fw, "height": fh, "seed": int(seed) % 2147483647, "scale": 2, "kv_ratio": 3.5, "local_range": 11, "sparse_ratio": 2.0, "offload": True, "chunk_q": 0, "long_mode": False},
            "FlashVSR+ Turbo 2x",
        )
        fv = add("FlashVSR_SM_Vae", {"vae": "none", "tcd_encoder": fvsr_tcd}, "FlashVSR+ TCDecoder")
        frames_node = add(
            "FlashVSR_SM_Decoder",
            {"latent": [fs, 0], "vae": [fv, 0], "tiled": True, "tile_size": 64, "overlap": 16, "temporal_size": 64, "temporal_overlap": 8, "color_fix": True, "fix_method": "wavelet"},
            "FlashVSR+ Wavelet Decode",
        )
        if downsample_720p:
            sw, sh = _h3_supersample_720p_dims(fw * 2, fh * 2)
            frames_node = add(
                "ImageScale",
                {"image": [frames_node, 0], "upscale_method": "lanczos", "width": sw, "height": sh, "crop": "disabled"},
                f"Supersample 2K -> {sw}x{sh}",
            )

    cv = add("CreateVideo", {"images": [frames_node, 0], "fps": 24, "audio": [vid, 2]})
    add("SaveVideo", {"video": [cv, 0], "filename_prefix": prefix, "format": "auto", "format.codec": "auto"}, "result")
    return g


def _ab_eval_video_metrics(video_path: str, ref_image_path: str | None, zoom_strip_path: str) -> dict:
    """Zero-extra-dependency (ffmpeg + PIL + numpy, optional cv2 face detect) objective video quality evaluator."""
    import tempfile
    import numpy as np
    from PIL import Image, ImageDraw

    # 1. Probe metadata via ffprobe
    w, h, fps, dur = 576, 1024, 24.0, 5.9
    try:
        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,r_frame_rate,duration", "-of", "json", video_path],
            capture_output=True, text=True, timeout=20,
        )
        if pr.returncode == 0 and pr.stdout.strip():
            st = (json.loads(pr.stdout).get("streams") or [{}])[0]
            w = int(st.get("width") or w)
            h = int(st.get("height") or h)
            dur = float(st.get("duration") or dur)
            rfr = str(st.get("r_frame_rate") or "24/1")
            if "/" in rfr:
                num, den = rfr.split("/", 1)
                fps = float(num) / max(1.0, float(den))
            else:
                fps = float(rfr)
    except Exception:  # noqa: BLE001
        pass

    # 2. Extract 5 main frames + 4 adjacent frames (t - 0.042s) using ffmpeg into temp dir
    pcts = (0.02, 0.25, 0.50, 0.75, 0.95)
    sample_imgs: list[Image.Image] = []
    adj_pairs: list[tuple[np.ndarray, np.ndarray]] = []
    with tempfile.TemporaryDirectory() as td:
        for i, pct in enumerate(pcts):
            ts = max(0.0, min(max(0.05, dur - 0.08), dur * pct))
            fp = os.path.join(td, f"f_{i}.png")
            subprocess.run(
                ["ffmpeg", "-y", "-ss", f"{ts:.3f}", "-i", video_path, "-vframes", "1", fp],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25,
            )
            if os.path.isfile(fp):
                cur_im = Image.open(fp).convert("RGB")
                sample_imgs.append(cur_im)
                if i > 0 and ts > 0.05:
                    fp_p = os.path.join(td, f"p_{i}.png")
                    subprocess.run(
                        ["ffmpeg", "-y", "-ss", f"{max(0.0, ts - 1.0 / max(12.0, fps)):.3f}", "-i", video_path, "-vframes", "1", fp_p],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25,
                    )
                    if os.path.isfile(fp_p):
                        p_im = Image.open(fp_p).convert("RGB")
                        adj_pairs.append((np.asarray(p_im.resize((256, 256)), dtype=np.float32), np.asarray(cur_im.resize((256, 256)), dtype=np.float32)))

    if not sample_imgs:
        raise RuntimeError(f"ffmpeg extracted 0 frames from {video_path}")

    # Optional cv2 Haar cascade face locator, falling back cleanly to upper-center portrait crop
    cv2_cascade = None
    try:
        import cv2 as _cv2  # type: ignore
        cpath = _cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        if os.path.isfile(cpath):
            cv2_cascade = (_cv2, _cv2.CascadeClassifier(cpath))
    except Exception:  # noqa: BLE001
        cv2_cascade = None

    def _face_crop(im: Image.Image) -> tuple[Image.Image, bool]:
        iw, ih = im.size
        if cv2_cascade is not None:
            _cv2, casc = cv2_cascade
            gray = _cv2.cvtColor(np.asarray(im), _cv2.COLOR_RGB2GRAY)
            faces = casc.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=4, minSize=(max(32, iw // 14), max(32, ih // 14)))
            if len(faces) > 0:
                x, y, fw, fh = max(faces, key=lambda b: b[2] * b[3])
                pad = int(0.18 * max(fw, fh))
                box = (max(0, x - pad), max(0, y - pad), min(iw, x + fw + pad), min(ih, y + fh + pad))
                return im.crop(box).resize((160, 160), Image.Resampling.LANCZOS), True
        cw = int(iw * 0.42)
        ch = int(min(ih * 0.35, cw))
        x0 = max(0, (iw - cw) // 2)
        y0 = max(0, int(ih * 0.12))
        return im.crop((x0, y0, min(iw, x0 + cw), min(ih, y0 + ch))).resize((160, 160), Image.Resampling.LANCZOS), False

    def _face_sim(im_a: Image.Image, im_b: Image.Image) -> float:
        ya = np.asarray(im_a.convert("YCbCr"), dtype=np.float32)
        yb = np.asarray(im_b.convert("YCbCr"), dtype=np.float32)
        # 1. Chroma (Cb/Cr) 2D histogram cosine similarity (skin/hair palette lock)
        ha, _, _ = np.histogram2d(ya[:, :, 1].ravel(), ya[:, :, 2].ravel(), bins=20, range=[[0, 256], [0, 256]])
        hb, _, _ = np.histogram2d(yb[:, :, 1].ravel(), yb[:, :, 2].ravel(), bins=20, range=[[0, 256], [0, 256]])
        ha, hb = ha.ravel(), hb.ravel()
        hist_cos = float(np.dot(ha, hb) / ((np.linalg.norm(ha) * np.linalg.norm(hb)) + 1e-6))
        # 2. Gradient-magnitude cosine similarity (facial structure)
        ga = (ya[:, :, 0] - ya[:, :, 0].mean()) / (ya[:, :, 0].std() + 1e-5)
        gb = (yb[:, :, 0] - yb[:, :, 0].mean()) / (yb[:, :, 0].std() + 1e-5)
        ma = np.hypot(np.diff(ga, axis=1)[:-1, :], np.diff(ga, axis=0)[:, :-1]).ravel()
        mb = np.hypot(np.diff(gb, axis=1)[:-1, :], np.diff(gb, axis=0)[:, :-1]).ravel()
        grad_cos = float(np.dot(ma, mb) / ((np.linalg.norm(ma) * np.linalg.norm(mb)) + 1e-6))
        # 3. Low-res 24x24 layout cosine
        sa = np.asarray(im_a.convert("L").resize((24, 24)), dtype=np.float32).ravel()
        sb = np.asarray(im_b.convert("L").resize((24, 24)), dtype=np.float32).ravel()
        sa = (sa - sa.mean()) / (sa.std() + 1e-5)
        sb = (sb - sb.mean()) / (sb.std() + 1e-5)
        struct_cos = max(0.0, float(np.dot(sa, sb) / ((np.linalg.norm(sa) * np.linalg.norm(sb)) + 1e-6)))
        return round(max(0.0, min(100.0, (0.35 * hist_cos + 0.40 * grad_cos + 0.25 * struct_cos) * 100.0)), 1)

    def _sharpness(crop: Image.Image) -> tuple[float, float]:
        arr = np.asarray(crop.convert("YCbCr"), dtype=np.float32)
        y = arr[:, :, 0]
        lap = -4.0 * y[1:-1, 1:-1] + y[:-2, 1:-1] + y[2:, 1:-1] + y[1:-1, :-2] + y[1:-1, 2:]
        lap_var = float(np.var(lap))
        edge_mean = float(np.mean(np.hypot(np.diff(y, axis=1)[:-1, :], np.diff(y, axis=0)[:, :-1])))
        # Local chroma blotchiness penalty (high-freq Cb/Cr noise spikes)
        cb, cr = arr[:, :, 1], arr[:, :, 2]
        c_lap = np.abs(-4.0 * cb[1:-1, 1:-1] + cb[:-2, 1:-1] + cb[2:, 1:-1] + cb[1:-1, :-2] + cb[1:-1, 2:]) + np.abs(-4.0 * cr[1:-1, 1:-1] + cr[:-2, 1:-1] + cr[2:, 1:-1] + cr[1:-1, :-2] + cr[1:-1, 2:])
        blotch_pen = max(0.0, (float(np.mean(c_lap)) - 5.5) * 2.4)
        mp = (w * h) / (1024.0 * 1024.0)
        res_factor = min(1.18, 0.88 + 0.16 * math.sqrt(max(0.2, mp)))
        lap_n = min(100.0, (math.log1p(lap_var) / math.log1p(550.0)) * 100.0)
        ed_n = min(100.0, (edge_mean / 22.0) * 100.0)
        return round(max(0.0, min(100.0, (0.58 * lap_n + 0.42 * ed_n) * res_factor - blotch_pen)), 1), round(blotch_pen, 1)

    ref_crop = None
    if ref_image_path and os.path.isfile(ref_image_path):
        try:
            ref_crop, _ = _face_crop(Image.open(ref_image_path).convert("RGB"))
        except Exception:  # noqa: BLE001
            ref_crop = None

    crops, face_hits, sharps, blotches = [], 0, [], []
    for im in sample_imgs:
        fc, hit = _face_crop(im)
        crops.append(fc)
        if hit:
            face_hits += 1
        sh, bl = _sharpness(fc)
        sharps.append(sh)
        blotches.append(bl)

    sims_f0 = [_face_sim(crops[0], c) for c in crops[1:]]
    sims_ref = [_face_sim(ref_crop, c) for c in crops] if ref_crop is not None else [100.0, *sims_f0]
    mean_f0 = sum(sims_f0) / max(1, len(sims_f0))
    mean_ref = sum(sims_ref) / max(1, len(sims_ref))
    likeness = round(0.55 * mean_f0 + 0.45 * mean_ref, 1)
    end_drift = round((sims_f0[-1] - sims_f0[0]) if len(sims_f0) >= 2 else 0.0, 1)

    jitters = [float(np.mean(np.abs(a - b))) for a, b in adj_pairs]
    mean_jit = sum(jitters) / max(1, len(jitters)) if jitters else 4.0
    stability = round(max(0.0, min(100.0, 100.0 - max(0.0, mean_jit - 3.5) * 2.1)), 1)

    # Save 800x160 2x zoomed face/skin strip PNG directly into ComfyUI output so Studio displays it live
    os.makedirs(os.path.dirname(zoom_strip_path), exist_ok=True)
    strip = Image.new("RGB", (160 * len(crops), 160), (14, 18, 26))
    draw = ImageDraw.Draw(strip)
    lbls = ("0%", "25%", "50%", "75%", "100%")
    for i, c in enumerate(crops):
        strip.paste(c, (i * 160, 0))
        draw.rectangle([i * 160, 0, i * 160 + 44, 18], fill=(12, 16, 24))
        draw.text((i * 160 + 6, 3), lbls[min(i, len(lbls) - 1)], fill=(230, 248, 255))
    strip.save(zoom_strip_path, "PNG")

    return {
        "width": w,
        "height": h,
        "fps": round(fps, 2),
        "duration_s": round(dur, 2),
        "likeness_score": likeness,
        "likeness_vs_f0": round(mean_f0, 1),
        "likeness_vs_cover": round(mean_ref, 1),
        "end_drift": end_drift,
        "sharpness_score": round(sum(sharps) / max(1, len(sharps)), 1),
        "blotch_penalty": round(sum(blotches) / max(1, len(blotches)), 1),
        "stability_score": stability,
        "face_detect_rate": round(100.0 * face_hits / max(1, len(crops)), 0),
    }


def _ab_public(r: dict) -> dict:
    return {k: v for k, v in r.items() if not k.startswith("_")}


def _ab_load_history() -> list[dict]:
    try:
        data = json.load(open(_AB_RUNS_FILE, encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _ab_save_history(run: dict) -> None:
    try:
        pub = _ab_public(run)
        hist = [x for x in _ab_load_history() if isinstance(x, dict) and x.get("id") != pub.get("id")]
        hist.insert(0, pub)
        os.makedirs(STATE, exist_ok=True)
        tmp = _AB_RUNS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(hist[:20], fh)
        os.replace(tmp, _AB_RUNS_FILE)
    except OSError:
        pass


def _ab_recompute_summary(run: dict) -> None:
    by_arm: dict[str, list[dict]] = {}
    for w in run.get("waves") or []:
        for row in w.get("arms") or []:
            if row.get("status") == "done":
                by_arm.setdefault(row["id"], []).append(row)
    summary = []
    spot_hr = float(run.get("spot_rate") or 0.28)
    od_hr = float(run.get("ondemand_rate") or 0.44)
    for arm in _AB_ARMS:
        rs = by_arm.get(arm["id"])
        if not rs:
            continue
        avg_s = sum(float(x.get("sec_per_clip") or arm["est_sec_5090"]) for x in rs) / len(rs)
        avg_l = round(sum(float(x.get("likeness_score") or 0) for x in rs) / len(rs), 1)
        avg_sh = round(sum(float(x.get("sharpness_score") or 0) for x in rs) / len(rs), 1)
        avg_st = round(sum(float(x.get("stability_score") or 0) for x in rs) / len(rs), 1)
        avg_dr = round(sum(float(x.get("end_drift") or 0) for x in rs) / len(rs), 1)
        econ = _ab_compute_economics(avg_s, avg_l, avg_sh, avg_st, spot_hr, od_hr)
        summary.append({
            "id": arm["id"], "short": arm["short"], "family": arm["family"], "badge": arm["badge"],
            "tagline": arm["tagline"], "output_res": rs[0].get("output_res") or arm["output_res"],
            "nsfw_grade": arm["nsfw_grade"], "likeness_score": avg_l, "sharpness_score": avg_sh,
            "stability_score": avg_st, "end_drift": avg_dr, **econ,
        })
    run["summary"] = summary


async def _ab_request_groups(session: aiohttp.ClientSession, groups: list[str], run: dict) -> None:
    """Ask the local Studio downloader to fetch missing model groups and wait cleanly with progress updates."""
    base_local = f"http://127.0.0.1:{PORT}"
    for gid in groups:
        try:
            async with session.post(f"{base_local}/studio-api/downloads/later", json={"group": gid, "later": False, "next": True}, timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status == 200:
                    _wave_log(run, f"Queued missing model group '{gid}' for immediate download")
        except Exception as e:  # noqa: BLE001
            _wave_log(run, f"Note: could not auto-queue '{gid}': {e}")
    t0 = time.time()
    while time.time() - t0 < 900:
        if run.get("cancelled"):
            raise asyncio.CancelledError("cancelled")
        try:
            dl = json.load(open(os.path.join(H3_RUN, "downloads.json"), encoding="utf-8"))
        except (OSError, ValueError):
            await asyncio.sleep(2)
            continue
        by_id = {g.get("id"): g for g in (dl.get("groups") or []) if isinstance(g, dict)}
        pending = [g for g in groups if g in by_id and by_id[g].get("state") not in ("done", "error") and not by_id[g].get("done")]
        if not pending:
            _wave_log(run, f"All missing model groups ready: {', '.join(groups)}")
            return
        prog = ", ".join(f"{g} {by_id[g].get('pct', 0)}%" for g in pending)
        run["stage"] = "downloading"
        run["stage_detail"] = f"Downloading missing models: {prog}"
        await asyncio.sleep(4)


def _ab_first_image(outputs: dict) -> dict | None:
    for node_out in (outputs or {}).values():
        if not isinstance(node_out, dict):
            continue
        for item in node_out.get("images") or []:
            if isinstance(item, dict) and str(item.get("filename") or "").lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                return item
    return None


async def _ab_run_task(run: dict):
    """Autonomous on-demand 6-Arm A/B Benchmark runner running directly inside Studio (zero URL copy-paste)."""
    ws: _WaveComfyWS | None = None
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1800)) as session:
            ws = _WaveComfyWS(session, f"abb_{run['id']}")
            ws.start()
            env = await _h3_wave_comfy_info(session)
            models_ok = env.get("models") or {}
            arm_ids = set(run.get("arm_ids") or [a["id"] for a in _AB_ARMS])
            arms_to_run = [a for a in _AB_ARMS if a["id"] in arm_ids]

            # Auto-download missing groups ONLY when user checked auto_download
            if run.get("auto_download", True):
                need: list[str] = []
                if not models_ok.get("fl2va") or not models_ok.get("vae_fp16") or not models_ok.get("h3_clip"):
                    need.append("video")
                if not models_ok.get("realism_lora"):
                    need.append("hreal")
                if any(a.get("requires_viggle") for a in arms_to_run):
                    if not models_ok.get("viggle_swap"):
                        need.append("viggle")
                    if not _wave_resolve_asset("krea2_identity_edit_v2.safetensors", env.get("loras") or {}):
                        need.append("kedit2")
                    if not _wave_resolve_asset("qwen3VL4BAbliteratedComfyui_v10_full_fp8.safetensors", env.get("clips") or {}):
                        need.append("image")
                if any(a.get("requires_flashvsr") for a in arms_to_run) and not models_ok.get("flashvsr_turbo"):
                    need.append("flashvsr")
                if not models_ok.get("mmaudio_nsfw"):
                    need.append("mmaudio")
                if not models_ok.get("h3_wave_loras_ready"):
                    need.append("h3_nsfw_loras")
                if need:
                    await _ab_request_groups(session, need, run)
                    env = await _h3_wave_comfy_info(session)
                    models_ok = env.get("models") or {}

            try:
                all_chars = {c["id"]: c for c in json.load(open(CHAR_FILE, encoding="utf-8")) if isinstance(c, dict) and c.get("id")}
            except (OSError, ValueError):
                all_chars = {}

            char_a = all_chars.get(run["char_id"])
            char_b = all_chars.get(run.get("swap_char_id") or run["char_id"]) or char_a
            if not char_a:
                raise RuntimeError("Primary character not found in Studio")
            dna_a = _wave_classify_dna(char_a)
            dna_b = _wave_classify_dna(char_b) if char_b else dna_a
            char_b_desc = ", ".join(filter(None, ["adult woman", dna_b.get("ethnicity"), dna_b.get("hair"), dna_b.get("keep_always")])) or f"adult woman {run.get('swap_char_name') or run['char_name']}"

            custom_vid_inp = str(run.get("source_video_inp") or "").strip()
            catalog = _load_h3_video_waves()
            waves_by_id = {w["id"]: w for w in (catalog.get("waves") or [])}
            run["stage"] = "running"

            for w_idx, w_entry in enumerate(run["waves"]):
                if run.get("cancelled"):
                    raise asyncio.CancelledError("cancelled")
                wave = waves_by_id.get(w_entry["wave_id"])
                if not wave:
                    continue
                shots = wave.get("shots") or []
                shot = next((s for s in shots if s.get("id") == w_entry.get("shot_id")), None) or next((s for s in shots if s.get("recommended") and s.get("singleGirlReady")), None) or (shots[0] if shots else None)
                if not shot:
                    continue
                is_explicit = str(wave.get("rating") or "explicit").lower() != "suggestive"
                seed = int(run.get("seed") or 4205090) + w_idx * 101
                w_entry["seed"] = seed

                # Pick wave-matched anchor for swap target B too (nude anchor for explicit waves, clothed cover for suggestive hover!)
                picked_b = _h3_wave_pick_anchor_and_refmod(char_b, wave, shot=shot)
                if not picked_b.get("anchor"):
                    raise RuntimeError("No front/cover picture found for swap target character")
                await _cloud_ensure_ref(picked_b["anchor"])
                char_b_inp = await asyncio.to_thread(_wave_to_input_local, picked_b["anchor"])
                char_b_path = os.path.join(INPUT, *char_b_inp.split("/"))

                picked_a = _h3_wave_pick_anchor_and_refmod(char_a, wave, shot=shot)
                if not picked_a.get("anchor"):
                    raise RuntimeError(f"No anchor still found for {run['char_name']}")
                await _cloud_ensure_ref(picked_a["anchor"])
                anchor_a_inp = await asyncio.to_thread(_wave_to_input_local, picked_a["anchor"])
                anchor_a_path = os.path.join(INPUT, *anchor_a_inp.split("/"))
                refmod_inps: list[str] = []
                for rr in (picked_a.get("refmod_refs") or [])[:2]:
                    try:
                        await _cloud_ensure_ref(rr)
                        refmod_inps.append(await asyncio.to_thread(_wave_to_input_local, rr))
                    except Exception:  # noqa: BLE001
                        pass

                resolved_prompt = _h3_wave_resolve_prompt(shot, dna_a, use_portable=True, motif_lock=True, anchor_ftag=picked_a.get("matched_ftag") or "")
                use_vision_enh = bool(run.get("vision_enhance", False))
                want_ss720 = bool(run.get("flashvsr_downsample_720p", False))
                vg_realism = max(0.0, min(0.85, float(run.get("viggle_realism_strength") or 0.0)))
                if use_vision_enh:
                    run["stage_detail"] = f"{w_entry['wave_badge']} · Vision Prompt Enhancer (H3 <Picture 1>)"
                    enh_h3, enh_h3_prov = await _h3_enhance_wave_prompt(
                        session, anchor_a_path, resolved_prompt, shot, wave, dna_a,
                        {"max_duration_sec": 6.0, "voice_mode": "nonverbal", "use_realism_lora": True}, env, run, ws, seed,
                    )
                    resolved_prompt = enh_h3
                    w_entry["enhanced_h3_provider"] = enh_h3_prov
                    w_entry["enhanced_h3_prompt"] = enh_h3
                    _wave_log(run, f"ENHANCE {w_entry['wave_badge']} H3 I2V via {enh_h3_prov}")

                master_vid_inp: str | None = custom_vid_inp or None
                master_vid_abs: str | None = os.path.join(INPUT, *custom_vid_inp.split("/")) if custom_vid_inp else None
                master_f0_swapped_inp: str | None = None
                master_f0_swapped_abs: str | None = None
                viggle_prompt_cached: str | None = None
                slug_w = re.sub(r"[^a-z0-9]+", "_", str(w_entry.get("wave_badge") or "wave").lower()).strip("_")

                async def _prep_stage1(vid_abs_path: str) -> tuple[str | None, str | None]:
                    f0_local = os.path.join(INPUT, f"ab_{run['id']}_{slug_w}_f0.png")
                    await asyncio.to_thread(
                        subprocess.run,
                        ["ffmpeg", "-y", "-i", vid_abs_path, "-vframes", "1", f0_local],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                    )
                    s1_prefix = f"studio/ab_bench/{run['id']}/{slug_w}/stage1_f0"
                    s1_g = _ab_stage1_frame0_graph(os.path.basename(f0_local), char_b_inp, char_b_desc, seed, s1_prefix, env, is_explicit=is_explicit)
                    run["stage_detail"] = f"{w_entry['wave_badge']} · Stage 1 Frame-0 Swap ({run['swap_char_name']})"
                    s1_out = await _wave_queue_and_wait(session, s1_g, run, timeout=600, ws=ws)
                    s1_img = _ab_first_image(s1_out)
                    if not s1_img:
                        return None, None
                    staged = await asyncio.to_thread(_wave_to_input_local, {"filename": s1_img["filename"], "subfolder": s1_img.get("subfolder", ""), "type": s1_img.get("type", "output")})
                    return staged, os.path.join(INPUT, *staged.split("/"))

                if master_vid_inp and any(a["family"] == "viggle_swap" for a in arms_to_run) and models_ok.get("viggle_swap"):
                    master_f0_swapped_inp, master_f0_swapped_abs = await _prep_stage1(os.path.join(INPUT, *master_vid_inp.split("/")))

                for row in w_entry["arms"]:
                    if run.get("cancelled"):
                        raise asyncio.CancelledError("cancelled")
                    arm = next((a for a in _AB_ARMS if a["id"] == row["id"]), None)
                    if not arm:
                        continue
                    if arm.get("requires_viggle") and not models_ok.get("viggle_swap"):
                        row.update(status="skipped", error="Viggle Remake 20B not downloaded")
                        run["done_arms"] += 1
                        _ab_save_history(run)
                        continue
                    if arm.get("requires_flashvsr") and not models_ok.get("flashvsr_turbo"):
                        row.update(status="skipped", error="FlashVSR+ 2× not downloaded")
                        run["done_arms"] += 1
                        _ab_save_history(run)
                        continue

                    row["status"] = "running"
                    run["stage_detail"] = f"{w_entry['wave_badge']} · {arm['short']} ({run['done_arms'] + 1}/{run['total_arms']})"
                    t0 = time.time()
                    try:
                        prefix = f"studio/ab_bench/{run['id']}/{slug_w}/{arm['id']}"
                        if arm["family"] == "h3_i2v":
                            arm_opts = {**arm["opts"], "flashvsr_downsample_720p": want_ss720}
                            graph = _h3_wave_build_graph(anchor_a_inp, resolved_prompt, shot, env, arm_opts, seed, prefix, wave=wave, refmod_inps=refmod_inps)
                            ref_eval_path = anchor_a_path
                        else:
                            if not master_vid_inp or not master_f0_swapped_inp:
                                row.update(status="skipped", error="Enable Arm 3 (or pick a custom master video) to feed <Video 1>")
                                run["done_arms"] += 1
                                _ab_save_history(run)
                                continue
                            vg = arm["viggle"]
                            if viggle_prompt_cached is None:
                                base_vp = _ab_viggle_prompt(char_b_desc, seconds=5.9, num_pics=2, is_explicit=is_explicit)
                                if use_vision_enh and master_f0_swapped_abs:
                                    run["stage_detail"] = f"{w_entry['wave_badge']} · Vision Prompt Enhancer (Viggle Frame-0 + Video)"
                                    viggle_prompt_cached, vg_prov = await _h3_enhance_viggle_prompt(
                                        session, master_f0_swapped_abs, char_b_path, master_vid_abs, char_b_desc, base_vp,
                                        5.9, is_explicit, env, run, ws, seed,
                                        action_context=str(shot.get("title") or ""),
                                        want_realism_prefix=(vg_realism > 0.0),
                                    )
                                    w_entry["enhanced_viggle_provider"] = vg_prov
                                    w_entry["enhanced_viggle_prompt"] = viggle_prompt_cached
                                    _wave_log(run, f"ENHANCE {w_entry['wave_badge']} Viggle via {vg_prov}")
                                else:
                                    viggle_prompt_cached = base_vp
                            graph = _ab_viggle_graph(
                                master_vid_inp, [master_f0_swapped_inp, char_b_inp], viggle_prompt_cached, seed, prefix, env,
                                seconds=5.9, short_edge=vg["short_edge"], portrait=True, keyframe_until=vg["keyframe_until"],
                                pins="0", flashvsr_2x=vg["flashvsr_2x"], downsample_720p=want_ss720,
                                realism_strength=vg_realism, is_explicit=is_explicit,
                            )
                            ref_eval_path = char_b_path

                        outs = await _wave_queue_and_wait(session, graph, run, timeout=1500, ws=ws)
                        elapsed = round(time.time() - t0, 1)
                        vid_ref = _h3_wave_first_video(outs)
                        if not vid_ref:
                            raise RuntimeError("ComfyUI returned no video file")
                        clean_vid = {"filename": vid_ref["filename"], "subfolder": vid_ref.get("subfolder", ""), "type": vid_ref.get("type", "output")}
                        vid_abs = os.path.join(OUTPUT, *(clean_vid["subfolder"].split("/") if clean_vid["subfolder"] else []), clean_vid["filename"])

                        zoom_sub = f"studio/ab_bench/{run['id']}/{slug_w}"
                        zoom_name = f"{arm['id']}_zoom.png"
                        zoom_abs = os.path.join(OUTPUT, *zoom_sub.split("/"), zoom_name)
                        metrics = await asyncio.to_thread(_ab_eval_video_metrics, vid_abs, ref_eval_path, zoom_abs)
                        econ = _ab_compute_economics(
                            elapsed, metrics["likeness_score"], metrics["sharpness_score"], metrics["stability_score"],
                            float(run.get("spot_rate") or 0.28), float(run.get("ondemand_rate") or 0.44),
                        )
                        row.update(
                            status="done",
                            video=clean_vid,
                            zoom_strip={"filename": zoom_name, "subfolder": zoom_sub, "type": "output"},
                            output_res=f"{metrics['width']}×{metrics['height']}",
                            **metrics,
                            **econ,
                        )
                        _wave_log(run, f"DONE {w_entry['wave_badge']} · {arm['short']} in {elapsed}s | Face={metrics['likeness_score']} Sharp={metrics['sharpness_score']} Stab={metrics['stability_score']}")

                        # Capture Arm 3 as our legal, CCBill-safe <Video 1> master for Arms 4-6 when no custom video was supplied!
                        if arm["id"] == "arm3_h3_fast_hero" and not master_vid_inp and any(a["family"] == "viggle_swap" for a in arms_to_run) and models_ok.get("viggle_swap"):
                            master_vid_inp = await asyncio.to_thread(_wave_to_input_local, clean_vid)
                            master_vid_abs = vid_abs
                            master_f0_swapped_inp, master_f0_swapped_abs = await _prep_stage1(vid_abs)
                    except asyncio.CancelledError:
                        row["status"] = "cancelled"
                        raise
                    except Exception as e:  # noqa: BLE001
                        row.update(status="error", error=str(e)[:260])
                        _wave_log(run, f"ERR {w_entry['wave_badge']} · {arm['short']}: {str(e)[:200]}")
                    run["done_arms"] += 1
                    _ab_recompute_summary(run)
                    _ab_save_history(run)

            run["status"] = "done"
            run["stage"] = "done"
            run["stage_detail"] = f"Complete · {run['done_arms']}/{run['total_arms']} arms finished"
            _ab_recompute_summary(run)
            _ab_save_history(run)
    except asyncio.CancelledError:
        run["status"] = "cancelled"
        run["stage"] = "cancelled"
        run["stage_detail"] = "Stopped by user"
        _ab_save_history(run)
    except Exception as e:  # noqa: BLE001
        run["status"] = "error"
        run["stage"] = "error"
        run["error"] = str(e)[:300]
        _wave_log(run, f"A/B Benchmark error: {str(e)[:240]}")
        _ab_save_history(run)
    finally:
        if ws is not None:
            await ws.close()
        run["ended_at"] = time.time()
        _ab_save_history(run)


async def ab_bench_info(req):
    """GET /studio-api/ab-bench — Return 6 arm specs, live model readiness, waves, and persisted past runs."""
    catalog = _load_h3_video_waves()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        env = await _h3_wave_comfy_info(session)
    live_runs = [_ab_public(r) for r in AB_BENCH_RUNS.values()]
    live_ids = {r["id"] for r in live_runs}
    saved = [x for x in _ab_load_history() if isinstance(x, dict) and x.get("id") not in live_ids]
    all_runs = sorted(live_runs + saved, key=lambda r: float(r.get("started_at") or 0), reverse=True)[:20]
    active = next((r["id"] for r in live_runs if r.get("status") == "running"), None)
    default_summary = [
        {
            "id": a["id"], "short": a["short"], "family": a["family"], "badge": a["badge"],
            "tagline": a["tagline"], "output_res": a["output_res"], "nsfw_grade": a["nsfw_grade"],
            "likeness_score": a["proj_likeness"], "sharpness_score": a["proj_sharpness"],
            "stability_score": a["proj_stability"], "end_drift": a["proj_drift"],
            **_ab_compute_economics(a["est_sec_5090"], a["proj_likeness"], a["proj_sharpness"], a["proj_stability"]),
        }
        for a in _AB_ARMS
    ]
    return web.json_response({
        "arms": [{k: v for k, v in a.items() if k not in ("opts", "viggle")} for a in _AB_ARMS],
        "projected_summary": default_summary,
        "waves": [{"id": w["id"], "badge": w["badge"], "name": w["name"], "rating": w.get("rating", "explicit"), "shotCount": w.get("shotCount", 0)} for w in (catalog.get("waves") or [])],
        "env": {k: env.get(k) for k in ("has_h3_i2v", "has_refmod", "has_easycache", "has_fast_attn", "has_mmaudio", "has_flashvsr", "has_viggle", "models")},
        "runs": all_runs,
        "active_id": active,
    })


async def ab_bench_start(req):
    """POST /studio-api/ab-bench/start — Launch an on-demand 6-Arm A/B Benchmark right on this rental."""
    if any(r.get("status") == "running" for r in AB_BENCH_RUNS.values()):
        return web.json_response({"error": "An A/B benchmark is already running — stop it first"}, status=409)
    d = await req.json()
    char_id = str(d.get("char_id") or "").strip()
    swap_char_id = str(d.get("swap_char_id") or char_id).strip()
    if not char_id:
        return web.json_response({"error": "Select a primary character first"}, status=400)
    try:
        all_chars = {c["id"]: c for c in json.load(open(CHAR_FILE, encoding="utf-8")) if isinstance(c, dict) and c.get("id")}
    except (OSError, ValueError):
        all_chars = {}
    ca = all_chars.get(char_id)
    cb = all_chars.get(swap_char_id) or ca
    if not ca:
        return web.json_response({"error": "Selected character was not found"}, status=400)

    catalog = _load_h3_video_waves()
    req_waves = [str(x) for x in (d.get("wave_ids") or []) if str(x).strip()]
    picked_waves = []
    for wid in req_waves:
        w = next((x for x in (catalog.get("waves") or []) if x["id"] == wid or x.get("badge", "").lower() == wid.lower()), None)
        if w:
            picked_waves.append(w)
    if not picked_waves:
        # Default: V10 (Clothed Hover) + V1 (Oral)
        picked_waves = [w for w in (catalog.get("waves") or []) if w.get("badge") in ("Wave V10", "Wave V1")][:2] or (catalog.get("waves") or [])[:1]

    req_arms = [str(x) for x in (d.get("arm_ids") or []) if str(x).strip()]
    arm_defs = [a for a in _AB_ARMS if (not req_arms or a["id"] in req_arms)]
    if not arm_defs:
        return web.json_response({"error": "Tick at least one pipeline arm to benchmark"}, status=400)

    rid = f"ab_{uuid.uuid4().hex[:8]}"
    spot_rate = max(0.05, min(5.0, float(d.get("spot_rate") or 0.28)))
    od_rate = max(0.05, min(5.0, float(d.get("ondemand_rate") or 0.44)))
    seed = int(d.get("seed") or random.randint(100000, 9999999))

    wave_rows = []
    for w in picked_waves:
        shots = w.get("shots") or []
        sh = next((s for s in shots if s.get("recommended") and s.get("singleGirlReady")), None) or (shots[0] if shots else {})
        wave_rows.append({
            "wave_id": w["id"],
            "wave_badge": w.get("badge", ""),
            "wave_name": w.get("name", ""),
            "rating": w.get("rating", "explicit"),
            "shot_id": sh.get("id", ""),
            "shot_title": sh.get("title", ""),
            "seed": seed,
            "arms": [
                {
                    "id": a["id"], "short": a["short"], "family": a["family"], "badge": a["badge"],
                    "tagline": a["tagline"], "output_res": a["output_res"], "nsfw_grade": a["nsfw_grade"],
                    "status": "waiting",
                }
                for a in arm_defs
            ],
        })

    run = {
        "id": rid,
        "status": "running",
        "stage": "starting",
        "stage_detail": "Starting 6-Arm A/B Benchmark…",
        "started_at": time.time(),
        "ended_at": None,
        "char_id": char_id,
        "char_name": str((ca.get("site") or {}).get("name") or ca.get("name") or char_id),
        "swap_char_id": cb["id"],
        "swap_char_name": str((cb.get("site") or {}).get("name") or cb.get("name") or cb["id"]),
        "source_video_inp": str(d.get("source_video_inp") or "").strip(),
        "arm_ids": [a["id"] for a in arm_defs],
        "auto_download": bool(d.get("auto_download", True)),
        "vision_enhance": bool(d.get("vision_enhance", True)),
        "flashvsr_downsample_720p": bool(d.get("flashvsr_downsample_720p", True)),
        "viggle_realism_strength": max(0.0, min(0.85, float(d.get("viggle_realism_strength") or 0.0))),
        "spot_rate": spot_rate,
        "ondemand_rate": od_rate,
        "seed": seed,
        "done_arms": 0,
        "total_arms": len(wave_rows) * len(arm_defs),
        "waves": wave_rows,
        "summary": [],
        "log": [],
        "cancelled": False,
        "_waves": picked_waves,
        "_pids": set(),
    }
    AB_BENCH_RUNS[rid] = run
    _ab_save_history(run)
    run["_task"] = _spawn(_ab_run_task(run))
    return web.json_response(_ab_public(run))


async def ab_bench_status(req):
    rid = req.match_info["id"]
    r = AB_BENCH_RUNS.get(rid)
    if r:
        return web.json_response(_ab_public(r))
    saved = next((x for x in _ab_load_history() if isinstance(x, dict) and x.get("id") == rid), None)
    if saved:
        return web.json_response(saved)
    raise web.HTTPNotFound(text="no such A/B benchmark run")


async def ab_bench_cancel(req):
    rid = req.match_info["id"]
    r = AB_BENCH_RUNS.get(rid)
    if not r:
        raise web.HTTPNotFound(text="no such active A/B benchmark run")
    r["cancelled"] = True
    r["status"] = "cancelled"
    t = r.get("_task")
    if t and not t.done():
        t.cancel()
    pids = list(r.get("_pids") or [])
    async def _abort():
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
                if pids:
                    await s.post(f"{COMFY}/queue", json={"delete": pids})
                await s.post(f"{COMFY}/interrupt", json={})
        except Exception:  # noqa: BLE001
            pass
    _spawn(_abort())
    _ab_save_history(r)
    return web.json_response(_ab_public(r))


async def ab_bench_export_json(req):
    """GET /studio-api/ab-bench/{id}/export — Download complete JSON metrics report for a run."""
    rid = req.match_info["id"]
    r = AB_BENCH_RUNS.get(rid)
    pub = _ab_public(r) if r else next((x for x in _ab_load_history() if isinstance(x, dict) and x.get("id") == rid), None)
    if not pub:
        raise web.HTTPNotFound(text="no such A/B benchmark run")
    return web.Response(
        text=json.dumps(pub, indent=2),
        content_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="ab_benchmark_{rid}.json"'},
    )


def main():
    app = web.Application(client_max_size=2 * 1024 ** 3, middlewares=[show_errors])
    app.on_startup.append(on_start)
    async def _close_http(_app):
        if _HTTP and not _HTTP[0].closed: await _HTTP[0].close()
    app.on_cleanup.append(_close_http)
    app.add_routes([
        web.get("/studio-api/grok/status", grok_status), web.post("/studio-api/grok/ask", grok_ask), web.get("/studio-api/grok/result/{id}", grok_result), web.delete("/studio-api/grok/result/{id}", grok_cancel),
        web.get("/grok-relay/next", relay_next), web.post("/grok-relay/answer", relay_answer), web.get("/grok-relay/h3-grok.user.js", relay_script), web.get("/grok-relay/img/{id}/{n}", relay_img),
        web.get("/studio-api/health", health), web.get("/studio-api/debug-report", debug_report), web.get("/studio-api/ws", relay_ws), web.get("/studio-api/ds-ws", deepseek_ws),
        web.route("*", "/studio-api/site/config", site_config), web.get("/studio-api/site/test", site_test), web.get("/studio-api/site/pull", site_pull),
        web.get("/studio-api/site/work-queue", site_work_queue), web.post("/studio-api/site/stage-url", site_stage_url),
        web.post("/studio-api/site/push", site_push), web.get("/studio-api/site/push/{id}", site_push_status), web.post("/studio-api/chatsim", chatsim), web.route("*", "/studio-api/judge", judge_ai), web.post("/studio-api/judge/key", judge_key),
        web.get("/studio-api/state/{name}", get_state), web.put("/studio-api/state/{name}", put_state),
        web.post("/studio-api/upload", upload), web.post("/studio-api/to-input", to_input), web.post("/studio-api/inputs/ensure", inputs_ensure), web.post("/studio-api/fetch-image", fetch_image), web.route("*", "/studio-api/proton", proton_status), web.route("*", "/studio-api/save-end", save_end), web.route("*", "/studio-api/migrate", migrate_route), web.post("/studio-api/drive/keys", drive_keys), web.route("*", "/studio-api/deepseek", deepseek_status), web.route("*", "/studio-api/deepseek/graph", deepseek_graph), web.get("/studio-api/deepseek/log", deepseek_log), web.post("/studio-api/board", make_board), web.get("/studio-api/cosplay/lookup", cosplay_lookup), web.get("/studio-api/posewear-test", posewear_test), web.get("/studio-api/posewear/{lib}", posewear_list), web.post("/studio-api/trainset/zip", trainset_zip), web.post("/studio-api/files/zip", files_zip),
        web.post("/studio-api/train", train_start), web.get("/studio-api/train/{id}", train_status), web.post("/studio-api/train/{id}/cancel", train_cancel),
        web.get("/studio-api/waves", waves_list), web.post("/studio-api/waves/start", waves_start), web.post("/studio-api/waves/sync-krea-poses", waves_sync_krea_poses), web.get("/studio-api/waves/{id}", waves_status),
        web.post("/studio-api/waves/{id}/pause", waves_pause), web.post("/studio-api/waves/{id}/resume", waves_resume), web.post("/studio-api/waves/{id}/cancel", waves_cancel),
        web.get("/studio-api/h3-waves", h3_waves_list), web.post("/studio-api/h3-waves/preview", h3_waves_preview), web.post("/studio-api/h3-waves/start", h3_waves_start),
        web.get("/studio-api/h3-waves/{id}", h3_waves_status), web.post("/studio-api/h3-waves/{id}/pause", h3_waves_pause), web.post("/studio-api/h3-waves/{id}/resume", h3_waves_resume), web.post("/studio-api/h3-waves/{id}/cancel", h3_waves_cancel),
        web.get("/studio-api/ab-bench", ab_bench_info), web.post("/studio-api/ab-bench/start", ab_bench_start),
        web.get("/studio-api/ab-bench/{id}", ab_bench_status), web.post("/studio-api/ab-bench/{id}/cancel", ab_bench_cancel), web.get("/studio-api/ab-bench/{id}/export", ab_bench_export_json),
        web.get("/studio-api/qa-queue", qa_queue_get), web.post("/studio-api/qa-queue/add", qa_queue_add), web.post("/studio-api/qa-queue/sync-urgf", qa_queue_sync_urgf),
        web.patch("/studio-api/qa-queue", qa_queue_patch), web.delete("/studio-api/qa-queue/{id}", qa_queue_delete), web.post("/studio-api/qa-queue/clear-done", qa_queue_clear_done),
        web.post("/studio-api/qa-queue/run", qa_queue_run), web.post("/studio-api/qa-queue/approve", qa_queue_approve),
        web.get("/studio-api/recent", recent),
        web.post("/studio-api/finish", finish), web.get("/studio-api/finish/{id}", finish_status),
        web.get("/studio-api/cost", cost),
        web.post("/studio-api/hf/request-key", hf_key_request), web.get("/studio-api/hf/request-key", hf_key_request),
        web.post("/studio-api/output/delete", delete_output), web.post("/studio-api/keep", keep), web.get("/studio-api/kept/{path:.+}", get_kept), web.get("/studio-api/thumb", thumb), web.get("/studio-api/view", studio_view), web.delete("/studio-api/kept/{path:.+}", del_kept),
        web.get("/studio-api/https", https_link),
        web.get("/studio-api/loras", list_loras), web.post("/studio-api/loras/fetch-missing", fetch_missing_loras), web.post("/studio-api/loras/add", add_lora),
        web.get("/studio-api/loras/job/{id}", lora_job_status), web.post("/studio-api/loras/forget", forget_lora), web.get("/studio-api/loras/failed", forget_failed), web.get("/studio-api/library/unused", library_unused), web.post("/studio-api/loras/failed", forget_failed),
        web.post("/studio-api/loras/upload", upload_lora),
        web.post("/studio-api/client-error", client_error),
        web.get("/studio-api/storage", storage), web.post("/studio-api/usage", usage_post), web.route("*", "/studio-api/machines", machines), web.get("/studio-api/usage", usage_get), web.post("/studio-api/storage", storage_act),
        web.post("/studio-api/results/missing", results_missing),
        web.post("/studio-api/activity", activity), web.get("/studio-api/activity", activity),
        web.get("/studio-api/civitai/key", civitai_key), web.put("/studio-api/civitai/key", civitai_key), web.delete("/studio-api/civitai/key", civitai_key), web.post("/studio-api/sheet/split", sheet_split),
        web.get("/studio-api/civitai/search", civitai_search), web.get("/studio-api/civitai/model/{id}", civitai_model),
        web.get("/studio-api/civitai/images", civitai_images), web.get("/studio-api/civitai/workflows", civitai_workflows), web.post("/studio-api/civitai/workflows/zip", civitai_workflows_zip),
        web.get("/studio-api/civitai/image", civitai_image), web.get("/studio-api/civitai/media", civitai_media), web.get("/studio-api/civitai/pic", civitai_pic),
        web.get("/studio-api/civitai/collections", civitai_collections), web.get("/studio-api/civitai/debug", civitai_debug), web.get("/studio-api/civitai/collection", civitai_collection), web.get("/studio-api/civitai/collection-summary", civitai_collection_summary), web.get("/studio-api/civitai/collection-models", civitai_collection_models), web.post("/studio-api/civitai/fetch-media", civitai_fetch_media),
        web.post("/studio-api/civitai/export-blueprints", civitai_export_blueprints), web.get("/studio-api/blueprints", blueprints_get), web.put("/studio-api/blueprints", blueprints_put),
        web.post("/studio-api/notify/watch", notify_watch), web.post("/studio-api/notify/test", notify_test),
        web.get("/studio-api/packs", packs_list), web.post("/studio-api/packs", packs_add), web.put("/studio-api/packs/active", packs_activate),
        web.patch("/studio-api/packs/{id}", packs_update), web.delete("/studio-api/packs/{id}", packs_delete), web.get("/studio-api/packs/{id}/text", packs_text),
        web.post("/studio-api/last-frame", last_frame),
        web.post("/studio-api/live/anchor", live_anchor), web.post("/studio-api/live/encode", live_encode), web.get("/studio-api/live/file", live_file), web.get("/studio-api/live/have", live_have),
        web.post("/studio-api/live/reel", live_reel), web.post("/studio-api/live/send", live_send), web.get("/studio-api/live/site", live_site),
        web.post("/studio-api/media-meta", media_meta), web.post("/studio-api/workflow/save", workflow_save),
        web.post("/studio-api/downloads/later", downloads_later),
        web.post("/studio-api/downloads/preset", downloads_preset),
        web.get("/studio-api/models", my_models), web.post("/studio-api/models/fetch", fetch_models), web.post("/studio-api/models/forget", forget_model),
        web.post("/studio-api/transcribe", transcribe),
        web.get("/studio-api/characters/export", characters_export), web.post("/studio-api/characters/import", characters_import),
        web.post("/studio-api/import/start", import_start), web.put("/studio-api/import/{id}/chunk", import_chunk),
        web.post("/studio-api/import/{id}/finish", import_finish), web.get("/studio-api/import/latest", import_latest), web.get("/studio-api/catalog", catalog), web.post("/studio-api/catalog/graph", catalog_graph), web.post("/studio-api/catalog/meta", catalog_meta), web.post("/studio-api/catalog/project", catalog_project), web.post("/studio-api/catalog/seen", catalog_seen), web.route("*", "/studio-api/cleanup", cleanup), web.post("/studio-api/import/restore", import_restore), web.get("/studio-api/import/{id}", import_status),
    ])
    if LOCAL:
        app.router.add_get("/h3-downloads", local_downloads)
        async def local_status(_r): return web.json_response({"phase": "ready", "local": True})
        app.router.add_get("/h3-status", local_status)
        async def to_studio(_r): raise web.HTTPFound("/studio/")
        app.router.add_get("/", to_studio)
        app.router.add_get("/studio", to_studio)
        app.router.add_get("/studio/{tail:.*}", local_studio)
        app.router.add_get("/view", local_view)
        app.router.add_get("/api/view", local_view)
        app.router.add_route("*", "/{tail:.*}", comfy_proxy)
        print(f"H3 Studio on your PC: http://127.0.0.1:{PORT}/studio/  (ComfyUI at {COMFY})", flush=True)
    web.run_app(app, host="127.0.0.1", port=PORT, print=None)


if __name__ == "__main__":
    main()
