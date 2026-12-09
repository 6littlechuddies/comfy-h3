#!/usr/bin/env python3
"""
h3.py — one-command ComfyUI + MiniMax H3 on Vast.ai (with Smart Low-Bid & Anti-Outbid)

  python h3.py scout --bid                     preview live best deals ($0, rents nothing)
  python h3.py up --bid --max-bid 0.34         smart low-bid on an IDLE RTX 5090 (auto-upgrades to on-demand if within ~18%)
  python h3.py up --gpus 8 --bid --preset video  rent 1 multi-GPU 8x RTX 5090 pod for full H3 Action Waves
  python h3.py up --count 2                    rent 2 separate 1-GPU pods in parallel (on-demand)
  python h3.py status                          show your H3 instances, bid state & boot progress
  python h3.py watch                           re-attach: mirror outputs & guard interruptible bids
  python h3.py sync                            download new outputs once
  python h3.py down                            download outputs, then DESTROY all H3 instances (stops all billing)

Works with pure Python stdlib via Vast REST API v0 (no `pip install vastai` needed — just set VAST_API_KEY
in config.env, env var, or ~/.vast_api_key), OR falls back to the `vastai` CLI if installed.
"""
import argparse, base64, json, os, re, shutil, subprocess, sys, threading, time, webbrowser
import urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LABEL = "h3-kit"
OUT_ROOT = os.path.join(HERE, "outputs")
FAST_HOSTS_FILE = os.path.join(HERE, ".fast_hosts.json")
LAST_RENTAL_FILE = os.path.join(os.path.expanduser("~"), ".h3", "last_rental.json")
VAST_API_BASE = "https://console.vast.ai/api/v0"
VAST_API_V1_BASE = "https://console.vast.ai/api/v1"
PRINT_LOCK = threading.Lock()
PICK_LOCK = threading.Lock()

DEFAULTS = {
    "DOCKER_IMAGE": "ghcr.io/6littlechuddies/comfy-h3:latest",
    "COMFY_USER": "admin", "COMFY_PASSWORD": "",
    "VAST_API_KEY": "",
    "GPU": "RTX_5090", "NUM_GPUS": "1",
    "MAX_PRICE": "0.80", "MAX_BID": "0.35", "BID_CUSHION": "0.02", "BID_BUMP_STEP": "0.02",
    "BID_OD_RATIO": "0.82", "BID_OD_SPREAD": "0.06", "BOOT_DOWNLOAD_GB": "85",
    "MIN_INET_MBIT": "1500", "MIN_DISK_BW": "2000",
    "MIN_RAM_GB": "64", "DISK_GB": "180", "MAX_BW_COST_PER_TB": "5", "MIN_RELIABILITY": "0.98",
    "BLOCKED_COUNTRIES": "CN,HK,MO,RU,BY,IR",
    "PULL_TIMEOUT": "480", "PULL_STALL_SECONDS": "90",
    "MIN_MBPS": "25", "MAX_ATTEMPTS": "6", "IDLE_MINUTES": "45", "PREFER_FAST_HOSTS": "1",
    "H3_PRESET": "", "EXTRA_QUERY": "",
}
PULL_TIMEOUT = 8 * 60       # fallback cap for image download + container start (config: PULL_TIMEOUT)
PULL_STALL_SECONDS = 90     # abort retrying/stalled Docker pulls fast instead of burning 15 min
BOOT_TIMEOUT = 30 * 60      # model download + ComfyUI start
UNREACHABLE_LIMIT = 4 * 60  # running but port never answers
OUTBID_GRACE_S = 45         # seconds to recover from an outbid bump before destroying dud

_GEO_ALIASES = {
    "CN": ("CHINA", "PRC", "PEOPLE'S REPUBLIC OF CHINA"),
    "HK": ("HONG KONG",),
    "MO": ("MACAU", "MACAO"),
    "RU": ("RUSSIA", "RUSSIAN FEDERATION"),
    "BY": ("BELARUS",),
    "IR": ("IRAN",),
}
_PULL_FATAL_MARKERS = (
    "manifest unknown", "pull access denied", "unauthorized", "authentication required",
    "no space left on device", "failed to register layer", "unsupported media type",
    "invalid tar header", "toomanyrequests",
)
_PULL_RETRY_MARKERS = (
    "retrying in", "retrying", "unexpected eof", "connection reset",
    "i/o timeout", "tls handshake", "context deadline exceeded", "temporary failure",
)


def load_fast_hosts():
    try:
        d = json.load(open(FAST_HOSTS_FILE))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_fast_hosts(data):
    try:
        items = sorted(data.items(), key=lambda kv: (kv[1].get("pull_s", 999), -kv[1].get("last_ok", 0)))[:30]
        tmp = FAST_HOSTS_FILE + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(dict(items), fh, indent=2)
        os.replace(tmp, FAST_HOSTS_FILE)
    except OSError:
        pass


def record_fast_host(machine_id, cfg, pull_s, boot_s, offer):
    if not machine_id:
        return
    with PICK_LOCK:
        hosts = load_fast_hosts()
        hosts[str(machine_id)] = {
            "pull_s": round(pull_s, 1),
            "boot_s": round(boot_s, 1),
            "inet_down": round(float(offer.get("inet_down") or 0), 0),
            "disk_bw": round(float(offer.get("disk_bw") or 0), 0),
            "gpu": cfg["GPU"],
            "image": cfg["DOCKER_IMAGE"],
            "last_ok": int(time.time()),
        }
        save_fast_hosts(hosts)


def drop_fast_host(machine_id):
    if not machine_id:
        return
    with PICK_LOCK:
        hosts = load_fast_hosts()
        if hosts.pop(str(machine_id), None) is not None:
            save_fast_hosts(hosts)


def log(tag, msg):
    with PRINT_LOCK:
        print(f"[{time.strftime('%H:%M:%S')}] {tag:<10} {msg}", flush=True)


# ---------------------------------------------------------------- config & API key
def find_vast_api_key(cfg=None) -> str:
    """Resolve Vast API key from config.env, VAST_API_KEY env var, or ~/.vast_api_key."""
    for cand in (
        (cfg or {}).get("VAST_API_KEY", ""),
        os.environ.get("VAST_API_KEY", ""),
    ):
        if cand and cand.strip() and "your-vast-key" not in cand.lower():
            return cand.strip()
    for p in (
        os.path.expanduser("~/.vast_api_key"),
        os.path.expanduser("~/.config/vastai/vast_api_key"),
    ):
        try:
            k = open(p, encoding="utf-8").read().strip()
            if k:
                return k
        except OSError:
            pass
    return ""


def load_config(require_launch_secrets: bool = True):
    cfg = dict(DEFAULTS)
    path = os.path.join(HERE, "config.env")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.split(" #")[0].split("\t#")[0].strip()
    elif require_launch_secrets:
        sys.exit("config.env not found — copy config.env.example to config.env and fill in VAST_API_KEY + COMFY_PASSWORD.")

    if require_launch_secrets:
        for k in ("DOCKER_IMAGE", "COMFY_PASSWORD"):
            if not cfg.get(k) or "change-me" in cfg[k] or "yourgithubname" in cfg[k]:
                sys.exit(f"Set {k} in launcher/config.env first.")
    for k, v in cfg.items():
        if k in ("COMFY_PASSWORD", "COMFY_USER", "VAST_API_KEY", "EXTRA_NODES", "CIVITAI_TOKEN", "EXTRA_MODELS") or k.startswith("RCLONE_") or re.fullmatch(r"HF_TOKENS?(_?\d+)?", k):
            if " " in v:
                sys.exit(f"{k} must not contain spaces.")
    cfg["VAST_API_KEY"] = find_vast_api_key(cfg)
    return cfg


# ---------------------------------------------------------------- Vast REST API v0 (stdlib) + CLI fallback
def vast_rest(cfg, method: str, path: str, body: dict | None = None, timeout: int = 30, *, api_ver: str = "v0"):
    key = cfg.get("VAST_API_KEY") or find_vast_api_key(cfg)
    if not key:
        raise RuntimeError(
            "No Vast API key found. Paste your key from https://cloud.vast.ai/account into "
            "launcher/config.env (VAST_API_KEY=...) or ~/.vast_api_key (or set $env:VAST_API_KEY)."
        )
    base = VAST_API_V1_BASE if api_ver == "v1" else VAST_API_BASE
    url = f"{base}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
        "User-Agent": "comfy-h3-launcher/2.0",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", errors="replace").strip()[:400]
        raise RuntimeError(f"Vast API {method} {path} -> HTTP {e.code}: {msg}") from e


def vast_cli(*args, raw=True, check=True):
    if not shutil.which("vastai"):
        raise RuntimeError("Vast CLI not found and VAST_API_KEY not set.")
    cmd = ["vastai", *args] + (["--raw"] if raw else [])
    r = subprocess.run(cmd, capture_output=True, text=True, input="y\n")
    if r.returncode and check:
        raise RuntimeError(f"{' '.join(args[:3])} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    if not raw:
        return r.stdout
    out = r.stdout.strip()
    try:
        return json.loads(out) if out else None
    except json.JSONDecodeError:
        raise RuntimeError(f"unexpected output from vastai {' '.join(args[:3])}: {out[:300]}")


def _use_rest(cfg) -> bool:
    return bool(cfg.get("VAST_API_KEY") or find_vast_api_key(cfg))


def _api_gpu_name(name: str) -> str:
    """Vast REST /bundles/ expects 'RTX 5090' (spaces), while CLI accepts 'RTX_5090'."""
    return str(name or "RTX 5090").replace("_", " ").strip()


def show_instance(cfg, iid):
    try:
        if _use_rest(cfg):
            try:
                d = vast_rest(cfg, "GET", f"/instances/{iid}/")
            except RuntimeError as e:
                if "HTTP 410" in str(e):
                    d = vast_rest(cfg, "GET", f"/instances/{iid}/", api_ver="v1")
                else:
                    raise
        else:
            d = vast_cli("show", "instance", str(iid))
    except RuntimeError:
        return None
    if isinstance(d, dict) and "instances" in d:
        d = d["instances"]
    if isinstance(d, list):
        d = d[0] if d else None
    return d or None


def my_instances(cfg, all_instances: bool = False):
    if _use_rest(cfg):
        items = []
        token = None
        for _ in range(10):
            qs = f"?after_token={urllib.parse.quote(str(token))}" if token else ""
            d = vast_rest(cfg, "GET", f"/instances/{qs}", api_ver="v1")
            batch = d.get("instances", []) if isinstance(d, dict) else (d or [])
            items.extend(batch)
            token = d.get("next_token") if isinstance(d, dict) else None
            if not token:
                break
        d = items
    else:
        d = vast_cli("show", "instances") or []
    if all_instances:
        return list(d or [])
    return [i for i in (d or []) if (i.get("label") or "") == LABEL]


def destroy(cfg, iid, why=""):
    try:
        if _use_rest(cfg):
            vast_rest(cfg, "DELETE", f"/instances/{iid}/")
        else:
            vast_cli("destroy", "instance", str(iid), "-y", raw=False)
        log(f"#{iid}", f"destroyed {why}".strip())
    except RuntimeError as e:
        log(f"#{iid}", f"!! destroy failed ({e}). Destroy it in the Vast console to stop billing!")


def change_bid(cfg, iid, new_price: float) -> bool:
    """Raise bid price on an active interruptible instance."""
    p = round(float(new_price), 4)
    try:
        if _use_rest(cfg):
            vast_rest(cfg, "PUT", f"/instances/bid_price/{iid}/", {"client_id": "me", "price": p})
        else:
            vast_cli("change", "bid", str(iid), "--price", f"{p:.4f}", raw=False)
        log(f"#{iid}", f"raised interruptible bid -> ${p:.3f}/hr")
        return True
    except RuntimeError as e:
        log(f"#{iid}", f"bid bump failed: {e}")
        return False


def is_outbid(inst: dict | None) -> bool:
    if not isinstance(inst, dict):
        return False
    blob = " ".join(str(inst.get(k) or "") for k in ("actual_status", "intended_status", "status_msg", "cur_state")).lower()
    return "outbid" in blob or "preempt" in blob


def endpoint(inst):
    """public http://ip:port for container port 8188, or None"""
    ip = (inst.get("public_ipaddr") or "").strip()
    ports = inst.get("ports") or {}
    m = ports.get("8188/tcp")
    if ip and m:
        return f"http://{ip}:{m[0]['HostPort']}"
    return None


# ---------------------------------------------------------------- http helpers (basic auth)
def http_get(url, cfg, timeout=15):
    tok = base64.b64encode(f"{cfg['COMFY_USER']}:{cfg['COMFY_PASSWORD']}".encode()).decode()
    req = urllib.request.Request(url, headers={"Authorization": f"Basic {tok}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_json(url, cfg, timeout=15):
    return json.loads(http_get(url, cfg, timeout))


# ---------------------------------------------------------------- deal-hunter & anti-outbid ranking
def _boot_dl_cost(offer: dict, cfg: dict) -> float:
    """Hidden one-time download cost for pulling ~85 GB of H3 + MMAudio models on this host."""
    dl_gb = float(cfg.get("BOOT_DOWNLOAD_GB") or 85.0)
    return float(offer.get("inet_down_cost") or 0.0) * dl_gb


def _offer_effective_rate(offer: dict, cfg: dict, fast_hosts: dict, *, price_override: float | None = None, est_hours: float = 2.0) -> float:
    """All-in effective $/hr over an expected session: hourly rate + amortized boot download tax - speed/cache bonus."""
    num_gpus = max(1, int(offer.get("num_gpus") or cfg.get("NUM_GPUS") or 1))
    dph = float(price_override if price_override is not None else (offer.get("dph_total") or 99.0))
    dl_amort = _boot_dl_cost(offer, cfg) / max(0.5, est_hours)
    inet = float(offer.get("inet_down") or 0.0)
    disk = float(offer.get("disk_bw") or 0.0)
    # Up to $0.06/hr bonus for 10+ Gbps network + $0.04/hr bonus for 6+ GB/s NVMe (per pod)
    speed_bonus = min(0.06, (inet / 10000.0) * 0.04) + min(0.04, (disk / 6000.0) * 0.03)
    return (dph + dl_amort) / num_gpus - speed_bonus


def offer_rank_key(o, cfg, fast_hosts, *, price_override: float | None = None):
    mid = str(o.get("machine_id") or "")
    hit = fast_hosts.get(mid) if cfg.get("PREFER_FAST_HOSTS", "1") != "0" else None
    cached_match = bool(hit and hit.get("image") == cfg["DOCKER_IMAGE"])
    eff = _offer_effective_rate(o, cfg, fast_hosts, price_override=price_override)
    return (0 if cached_match else 1, hit.get("pull_s", 999) if cached_match else 0, eff)


def _is_blocked_geo(offer: dict, cfg: dict) -> bool:
    """Skip hosts in regions notorious for GHCR/Docker Hub TCP resets and GFW throttling (e.g. CN/HK/MO/RU).

    Checks ONLY the country field (last comma-separated segment of Vast's 'City, CC' geolocation, plus
    explicit country/country_code keys) so US states like 'Kansas City, MO, US' never false-match 'MO' (Macau).
    """
    raw_block = str(cfg.get("BLOCKED_COUNTRIES") or "").strip()
    if not raw_block:
        return False
    blocked = {t.strip().upper() for t in re.split(r"[\s,;]+", raw_block) if t.strip()}
    if not blocked:
        return False
    expanded = set(blocked)
    for code in list(blocked):
        expanded.update(_GEO_ALIASES.get(code, ()))

    candidates = []
    for k in ("country_code", "country"):
        v = str(offer.get(k) or "").strip().upper()
        if v:
            candidates.append(v)
    geo = str(offer.get("geolocation") or "").strip()
    if geo:
        # Vast geolocation is usually "City, CC" or "City, State, CC" (last segment is country).
        last_seg = geo.split(",")[-1].strip().upper()
        if last_seg:
            candidates.append(last_seg)
    return any(c in expanded for c in candidates)


def _apply_fast_image_tag(image: str) -> str:
    """Switch ':latest' -> ':fast' for --fast rentals without mangling pinned tags or digests."""
    img = str(image or "").strip()
    if img.endswith(":latest"):
        return img[:-len(":latest")] + ":fast"
    return img


def _pull_status_signal(status_msg: str) -> tuple[str, str]:
    """Classify Vast status_msg during image pull: ('fatal'|'retry'|'ok', layer_id_or_empty)."""
    low = (status_msg or "").strip().lower()
    if not low:
        return "ok", ""
    for m in _PULL_FATAL_MARKERS:
        if m in low:
            return "fatal", ""
    for m in _PULL_RETRY_MARKERS:
        if m in low:
            lm = re.match(r"^\s*([0-9a-f]{8,16})\s*:", low)
            return "retry", (lm.group(1) if lm else "")
    return "ok", ""


def _search_raw_offers(cfg: dict, offer_type: str, num_gpus: int, max_dph_total: float, inet_req: int, disk_req: int) -> list[dict]:
    """Query Vast.ai for either 'on-demand' or 'bid' (interruptible) offers."""
    disk_gb = int(float(cfg.get("DISK_GB") or 180))
    min_ram_gb = int(float(cfg.get("MIN_RAM_GB") or 64))
    min_rel = float(cfg.get("MIN_RELIABILITY") or 0.98)
    max_bw = float(cfg.get("MAX_BW_COST_PER_TB") or 5.0) / 1000.0  # $/GB

    if _use_rest(cfg):
        payload: dict = {
            "type": "bid" if offer_type == "bid" else "on-demand",
            "allocated_storage": disk_gb,
            "order": [["dph_total", "asc"]],
            "limit": 120,
            "verified": {"eq": True},
            "rentable": {"eq": True},
            "gpu_name": {"eq": _api_gpu_name(cfg["GPU"])},
            "num_gpus": {"eq": num_gpus},
            "direct_port_count": {"gte": 1},
            "inet_down": {"gte": inet_req},
            "reliability2": {"gte": min_rel},
            "disk_space": {"gte": disk_gb},
            "cpu_ram": {"gte": min_ram_gb * 1024},
            "cuda_max_good": {"gte": 13.0},
        }
        if disk_req > 0:
            payload["disk_bw"] = {"gte": disk_req}
        if offer_type == "bid":
            payload["min_bid"] = {"lte": max_dph_total}
        else:
            payload["dph_total"] = {"lte": max_dph_total}
        res = vast_rest(cfg, "POST", "/bundles/", payload)
        offers = (res.get("offers") if isinstance(res, dict) else res) or []
    else:
        disk_clause = f"disk_bw>={disk_req}" if disk_req > 0 else ""
        price_field = "min_bid" if offer_type == "bid" else "dph"
        q = (f"gpu_name={cfg['GPU']} num_gpus={num_gpus} rentable=true verified=true direct_port_count>=1 "
             f"inet_down>={inet_req} {disk_clause} reliability>{min_rel} "
             f"disk_space>={disk_gb} cpu_ram>={min_ram_gb} cuda_vers>=13.0 "
             f"{price_field}<={max_dph_total} {cfg['EXTRA_QUERY']}").strip()
        cli_args = ["search", "offers", q, "-o", "dph"]
        if offer_type == "bid":
            cli_args.insert(2, "--interruptible")
        offers = vast_cli(*cli_args) or []

    # Strictly filter out hidden bandwidth-tax traps ($/GB download fees!) and throttled geos
    clean = []
    for o in offers:
        if float(o.get("inet_down_cost") or 0.0) > max_bw:
            continue
        if _is_blocked_geo(o, cfg):
            continue
        # Ensure real GPU count & CUDA >= 13.0
        if int(o.get("num_gpus") or num_gpus) != num_gpus:
            continue
        clean.append(o)
    return clean


def search_best_deals(
    cfg: dict,
    *,
    num_gpus: int = 1,
    want_bid: bool = False,
    allow_occupied: bool = False,
    bad_machines: set | None = None,
    taken_offers: set | None = None,
) -> list[dict]:
    """Find best verified deals, cross-checking IDLE_NOW hosts for --bid and auto-upgrading to On-Demand when close!

    Returns ranked list of normalized deal dicts:
      {offer, mode: "bid"|"on-demand", price_total, price_per_gpu, idle_now, eff_per_gpu, boot_dl_cost, reason}
    """
    bad = bad_machines or set()
    taken = taken_offers or set()
    fast_hosts = load_fast_hosts()
    min_inet = int(float(cfg.get("MIN_INET_MBIT") or 1500))
    min_disk = int(float(cfg.get("MIN_DISK_BW") or 2000))
    max_od_total = float(cfg.get("MAX_PRICE") or 0.80) * num_gpus
    max_bid_total = float(cfg.get("MAX_BID") or 0.35) * num_gpus
    cushion_total = float(cfg.get("BID_CUSHION") or 0.02) * num_gpus
    od_ratio = float(cfg.get("BID_OD_RATIO") or 0.82)
    od_spread = float(cfg.get("BID_OD_SPREAD") or 0.06) * num_gpus

    tiers = [(min_inet, min_disk)]
    if min_disk > 1000:
        tiers.append((min_inet, 1000))
    if min_disk > 0:
        tiers.append((min_inet, 0))
    if min_inet > 800:
        tiers.append((800, 0))

    for inet_req, disk_req in tiers:
        od_raw = _search_raw_offers(cfg, "on-demand", num_gpus, max_od_total, inet_req, disk_req)
        od_raw = [o for o in od_raw if o.get("id") not in taken and o.get("machine_id") not in bad]
        idle_machine_ids = {o.get("machine_id") for o in od_raw if o.get("machine_id") is not None}

        od_deals = []
        for o in od_raw:
            dph = float(o.get("dph_total") or 99.0)
            od_deals.append({
                "offer": o,
                "mode": "on-demand",
                "price_total": round(dph, 4),
                "price_per_gpu": round(dph / num_gpus, 4),
                "idle_now": True,
                "eff_per_gpu": round(_offer_effective_rate(o, cfg, fast_hosts, price_override=dph), 4),
                "boot_dl_cost": round(_boot_dl_cost(o, cfg), 3),
                "reason": "on-demand (zero interruption)",
            })
        od_deals.sort(key=lambda d: offer_rank_key(d["offer"], cfg, fast_hosts, price_override=d["price_total"]))

        if not want_bid:
            if od_deals:
                return od_deals
            continue

        bid_raw = _search_raw_offers(cfg, "bid", num_gpus, max_bid_total, inet_req, disk_req)
        bid_raw = [o for o in bid_raw if o.get("id") not in taken and o.get("machine_id") not in bad]
        best_od_total = od_deals[0]["price_total"] if od_deals else 999.0

        bid_deals = []
        for o in bid_raw:
            idle_now = o.get("machine_id") in idle_machine_ids
            if not idle_now and not allow_occupied:
                continue  # CRITICAL: prevents instant "Outbid" on GPUs occupied by someone else!
            min_b = float(o.get("min_bid") or o.get("dph_total") or 99.0)
            # Add a tiny $0.02/GPU cushion above floor so casual floor bidders don't knock us off
            target_bid = min(max_bid_total, round(min_b + cushion_total, 4))
            if target_bid < min_b:
                continue
            # Smart Arbitrage: if this bid is already >= 82% of (or within $0.06/GPU of) the cheapest clean On-Demand,
            # prefer the clean On-Demand deal instead (zero preemption risk for pennies!)
            if od_deals and (target_bid >= od_ratio * best_od_total or (best_od_total - target_bid) <= od_spread):
                continue
            bid_deals.append({
                "offer": o,
                "mode": "bid",
                "price_total": target_bid,
                "price_per_gpu": round(target_bid / num_gpus, 4),
                "idle_now": idle_now,
                "eff_per_gpu": round(_offer_effective_rate(o, cfg, fast_hosts, price_override=target_bid), 4),
                "boot_dl_cost": round(_boot_dl_cost(o, cfg), 3),
                "reason": f"IDLE safe-bid (floor ${min_b / num_gpus:.3f} + ${cushion_total / num_gpus:.2f})" if idle_now else "occupied bid",
            })
        bid_deals.sort(key=lambda d: (0 if d["idle_now"] else 1, *offer_rank_key(d["offer"], cfg, fast_hosts, price_override=d["price_total"])))

        # Return smart-bids first, followed by best on-demand fallbacks (so if bids are close to OD, OD wins cleanly!)
        combined = bid_deals + od_deals
        if combined:
            return combined
    return []


def _env_dict(cfg: dict) -> dict[str, str]:
    env = {
        "-p 8188:8188": "1",
        "OPEN_BUTTON_PORT": "8188",
        "COMFY_USER": cfg["COMFY_USER"],
        "COMFY_PASSWORD": cfg["COMFY_PASSWORD"],
        "MIN_MBPS": str(cfg["MIN_MBPS"]),
        "IDLE_MINUTES": str(cfg["IDLE_MINUTES"]),
    }
    for k in [*sorted(x for x in cfg if re.fullmatch(r"HF_TOKENS?(_?\d+)?", x)),
              "EXTRA_NODES", "CIVITAI_TOKEN", "EXTRA_MODELS", "H3_PRESET", "WORKERS_PER_GPU", "H3_START", "SKIP_MODELS"]:
        if cfg.get(k):
            env[k] = str(cfg[k])
    for k, v in cfg.items():
        if k.startswith("RCLONE_") and v:
            env[k] = str(v)
    return env


def create(cfg: dict, offer_id: int, *, bid_price: float | None = None):
    env_map = _env_dict(cfg)
    if _use_rest(cfg):
        payload: dict = {
            "client_id": "me",
            "image": cfg["DOCKER_IMAGE"],
            "disk": int(float(cfg["DISK_GB"])),
            "runtype": "ssh_direct",
            "onstart": "bash /opt/h3/start.sh",
            "label": LABEL,
            "env": env_map,
        }
        if bid_price is not None:
            payload["price"] = round(float(bid_price), 4)
        r = vast_rest(cfg, "PUT", f"/asks/{offer_id}/", payload)
    else:
        env_cli = []
        for k, v in env_map.items():
            if k.startswith("-p "):
                env_cli.append(k)
            else:
                env_cli.append(f"-e {k}={v}")
        args = ["create", "instance", str(offer_id), "--image", cfg["DOCKER_IMAGE"],
                "--disk", str(cfg["DISK_GB"]), "--env", " ".join(env_cli),
                "--onstart-cmd", "bash /opt/h3/start.sh", "--ssh", "--direct", "--label", LABEL]
        if bid_price is not None:
            args += ["--bid", f"{float(bid_price):.4f}"]
        r = vast_cli(*args)
    if not r or not r.get("success"):
        raise RuntimeError(f"create failed: {r}")
    return r["new_contract"]


class Fleet:
    def __init__(self):
        self.bad_machines = set()
        self.taken_offers = set()


def wait_ready(cfg, iid, tag, *, bid_price: float | None = None, max_bid_total: float | None = None, num_gpus: int = 1):
    """Wait for pull + Studio boot, with LIVE anti-outbid auto-bump & instant dud detection."""
    t0 = time.time(); last_msg = ""
    cur_bid = float(bid_price) if bid_price is not None else None
    bump_step = float(cfg.get("BID_BUMP_STEP") or 0.02) * num_gpus
    bumps = 0
    outbid_since = None

    pull_timeout = max(60, int(float(cfg.get("PULL_TIMEOUT") or PULL_TIMEOUT)))
    stall_limit = max(30, int(float(cfg.get("PULL_STALL_SECONDS") or PULL_STALL_SECONDS)))
    same_layer_limit = max(30, min(60, stall_limit))
    retry_since = None
    retry_layer = ""
    healthy_since = None

    # Phase 1: container pull + start (with instant outbid guard & fast stalled-pull kill!)
    while True:
        inst = show_instance(cfg, iid)
        if inst is None:
            return None, "instance disappeared", time.time() - t0, 0.0
        now = time.time()
        st = inst.get("actual_status") or inst.get("status") or "?"
        status_msg = str(inst.get("status_msg") or "").strip()
        if is_outbid(inst):
            if outbid_since is None:
                outbid_since = now
            # Try bumping bid within user's hard max_bid cap; otherwise abort fast so zero storage fees accumulate!
            if cur_bid is not None and max_bid_total is not None and bumps < 3 and (cur_bid + bump_step) <= max_bid_total + 1e-6:
                cur_bid = round(cur_bid + bump_step, 4)
                bumps += 1
                log(tag, f"outbid detected during boot — bumping bid #{bumps} -> ${cur_bid:.3f}/hr (cap ${max_bid_total:.3f})")
                change_bid(cfg, iid, cur_bid)
                outbid_since = time.time()
                time.sleep(8)
                continue
            if now - outbid_since >= OUTBID_GRACE_S or cur_bid is None or (max_bid_total is not None and cur_bid + bump_step > max_bid_total):
                return None, f"outbid above --max-bid (${(max_bid_total or 0)/num_gpus:.3f}/GPU) — switching to next idle host", now - t0, 0.0
        else:
            outbid_since = None

        if st == "running" and endpoint(inst):
            break
        if st in ("exited", "offline", "unknown") and now - t0 > 90:
            return None, f"stuck in '{st}'", now - t0, 0.0

        sig, layer_id = _pull_status_signal(status_msg)
        if sig == "fatal":
            return None, f"fatal image pull error: {status_msg[:140]}", now - t0, 0.0
        if sig == "retry":
            healthy_since = None
            if retry_since is None:
                retry_since = now
                retry_layer = layer_id
            elif layer_id and retry_layer and layer_id != retry_layer:
                # Progressed to a different layer, but still watch overall retry stall
                retry_layer = layer_id
            limit = same_layer_limit if (layer_id and layer_id == retry_layer) else stall_limit
            if now - retry_since >= limit:
                return None, f"image pull stalled retrying ({status_msg[:100]}) for {int(now - retry_since)}s", now - t0, 0.0
        else:
            # Clear retry timer only after 15s of sustained non-retry progress so flapping retries still get caught
            if retry_since is not None:
                if healthy_since is None:
                    healthy_since = now
                elif now - healthy_since >= 15:
                    retry_since = None
                    retry_layer = ""

        if now - t0 > pull_timeout:
            return None, f"image pull too slow (still '{st}' after {pull_timeout // 60} min)", now - t0, 0.0
        msg = f"container: {st}" + (f" ({status_msg[:90]})" if status_msg else "")
        if msg != last_msg:
            log(tag, msg); last_msg = msg
        time.sleep(3)

    pull_s = time.time() - t0
    url = endpoint(inst)
    log(tag, f"container running in {pull_s:.0f}s — waiting for models ({url})")
    t1 = time.time(); last_ok = time.time(); last_print = 0
    while True:
        time.sleep(3)
        try:
            s = get_json(url + "/h3-status", cfg, timeout=10)
            last_ok = time.time()
        except urllib.error.HTTPError as e:
            if e.code == 401:
                return None, "password rejected (check COMFY_USER/COMFY_PASSWORD have no odd characters)", pull_s, time.time() - t1
            s = None
        except Exception:
            s = None
        if s is None:
            inst2 = show_instance(cfg, iid)
            if inst2 is None:
                return None, "instance gone (self-destroyed: likely failed the speed check)", pull_s, time.time() - t1
            if is_outbid(inst2):
                if cur_bid is not None and max_bid_total is not None and bumps < 3 and (cur_bid + bump_step) <= max_bid_total + 1e-6:
                    cur_bid = round(cur_bid + bump_step, 4)
                    bumps += 1
                    log(tag, f"outbid during model download — bumping bid #{bumps} -> ${cur_bid:.3f}/hr")
                    change_bid(cfg, iid, cur_bid)
                    time.sleep(8)
                    continue
                return None, "outbid during model download", pull_s, time.time() - t1
            if time.time() - last_ok > UNREACHABLE_LIMIT:
                return None, "port 8188 never became reachable", pull_s, time.time() - t1
            continue
        phase = s.get("phase")
        if phase in ("slow", "error"):
            return None, s.get("message", phase), pull_s, time.time() - t1
        if phase == "ready":
            try:
                get_json(url + "/system_stats", cfg)
                return url, None, pull_s, time.time() - t1
            except Exception:
                pass
        if time.time() - last_print > 20 or phase == "ready":
            log(tag, s.get("message", phase)); last_print = time.time()
        if time.time() - t1 > BOOT_TIMEOUT:
            return None, "boot took too long", pull_s, time.time() - t1


def provision(cfg, fleet, n, results, *, num_gpus: int = 1, want_bid: bool = False, allow_occupied: bool = False):
    tag = f"pod{n}"
    max_bid_total = float(cfg.get("MAX_BID") or 0.35) * num_gpus
    for attempt in range(1, int(cfg["MAX_ATTEMPTS"]) + 1):
        with PICK_LOCK:
            try:
                deals = search_best_deals(
                    cfg, num_gpus=num_gpus, want_bid=want_bid, allow_occupied=allow_occupied,
                    bad_machines=fleet.bad_machines, taken_offers=fleet.taken_offers,
                )
            except RuntimeError as e:
                log(tag, f"search failed: {e}"); time.sleep(15); continue
            if not deals:
                log(tag, "no matching good deals right now — raise --max-bid / MAX_PRICE or lower MIN_INET_MBIT. Retrying in 30s")
                time.sleep(30); continue
            deal = deals[0]
            o = deal["offer"]
            fleet.taken_offers.add(o["id"])
            cached = str(o.get("machine_id") or "") in load_fast_hosts()
        bid_p = deal["price_total"] if deal["mode"] == "bid" else None
        log(tag, f"try {attempt}: [{deal['mode'].upper()}] offer {o['id']} ({num_gpus}x {cfg['GPU']}) "
                 f"${deal['price_per_gpu']:.3f}/GPU-hr (${deal['price_total']:.3f}/hr total, dl=${deal['boot_dl_cost']:.2f}), "
                 f"{o.get('inet_down', 0):.0f} Mbit, {o.get('disk_bw', 0):.0f} MB/s NVMe, "
                 f"{o.get('geolocation', '?')} · {deal['reason']}{' [CACHED HOST]' if cached else ''}")
        try:
            iid = create(cfg, o["id"], bid_price=bid_p)
        except RuntimeError as e:
            log(tag, f"{e} — trying next deal"); continue
        tag_i = f"{tag}#{iid}"
        url, why, pull_s, boot_s = wait_ready(
            cfg, iid, tag_i, bid_price=bid_p, max_bid_total=max_bid_total if bid_p is not None else None, num_gpus=num_gpus
        )
        if url:
            record_fast_host(o.get("machine_id"), cfg, pull_s, boot_s, o)
            log(tag_i, f"READY in {pull_s + boot_s:.0f}s (pull {pull_s:.0f}s + boot {boot_s:.0f}s) -> {url} (user: {cfg['COMFY_USER']})")
            results[n] = {"id": iid, "url": url, "mode": deal["mode"], "bid": bid_p, "num_gpus": num_gpus}
            return
        log(tag_i, f"DUD: {why} — destroying & replacing")
        fleet.bad_machines.add(o.get("machine_id"))
        drop_fast_host(o.get("machine_id"))
        if show_instance(cfg, iid) is not None:
            destroy(cfg, iid, "(dud/outbid)")
    log(tag, f"gave up after {cfg['MAX_ATTEMPTS']} hosts")


# ---------------------------------------------------------------- outputs
def iter_outputs(history):
    for item in history.values():
        for node_out in (item.get("outputs") or {}).values():
            for files in node_out.values():
                if not isinstance(files, list):
                    continue
                for f in files:
                    if isinstance(f, dict) and f.get("filename") and f.get("type", "output") == "output":
                        yield f.get("subfolder", ""), f["filename"]


def sync_instance(cfg, iid, url):
    try:
        hist = get_json(url + "/history?max_items=10000", cfg, timeout=30)
    except Exception:
        return 0
    n = 0
    for sub, name in iter_outputs(hist):
        dest = os.path.join(OUT_ROOT, str(iid), sub, name)
        if os.path.exists(dest):
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        qs = urllib.parse.urlencode({"filename": name, "subfolder": sub, "type": "output"})
        try:
            data = http_get(f"{url}/view?{qs}", cfg, timeout=300)
        except Exception as e:
            log(f"#{iid}", f"download failed for {name}: {e}"); continue
        with open(dest + ".part", "wb") as fh:
            fh.write(data)
        os.replace(dest + ".part", dest)
        n += 1
    if n:
        log(f"#{iid}", f"saved {n} new output(s) -> {os.path.join(OUT_ROOT, str(iid))}")
    return n


def running_targets(cfg):
    out = []
    for i in my_instances(cfg):
        url = endpoint(i)
        if url and (i.get("actual_status") == "running"):
            out.append((i["id"], url))
    return out


def mirror_loop(cfg, targets):
    print(f"\nMirroring outputs to {OUT_ROOT} every 20s.  Press Ctrl+C to stop.\n", flush=True)
    max_bid_per_gpu = float(cfg.get("MAX_BID") or 0.35)
    bump_per_gpu = float(cfg.get("BID_BUMP_STEP") or 0.02)
    try:
        while targets:
            for iid, url in list(targets):
                inst = show_instance(cfg, iid)
                if inst is None:
                    log(f"#{iid}", "instance is gone (idle auto-destroy or manual)"); targets.remove((iid, url))
                    continue
                if is_outbid(inst):
                    ng = max(1, int(inst.get("num_gpus") or 1))
                    cur = float(inst.get("dph_base") or inst.get("dph_total") or 0.0)
                    cap = max_bid_per_gpu * ng
                    nxt = round(cur + bump_per_gpu * ng, 4)
                    if nxt <= cap + 1e-6:
                        log(f"#{iid}", f"OUTBID while running! Auto-bumping bid -> ${nxt:.3f}/hr (cap ${cap:.3f})")
                        change_bid(cfg, iid, nxt)
                    else:
                        log(f"#{iid}", f"OUTBID above cap ${cap:.3f}/hr — destroying to stop storage billing (finished outputs already saved!)")
                        destroy(cfg, iid, "(outbid)")
                        targets.remove((iid, url))
                    continue
                sync_instance(cfg, iid, url)
            time.sleep(20)
        print("No instances left.")
    except KeyboardInterrupt:
        print("\nFinal output sync…")
        for iid, url in targets:
            sync_instance(cfg, iid, url)
        ans = input(f"Destroy {len(targets)} instance(s) now and stop billing? [Y/n] ").strip().lower()
        if ans in ("", "y", "yes"):
            for iid, _ in targets:
                destroy(cfg, iid)
        else:
            print(f"Left running. They self-destroy after {cfg['IDLE_MINUTES']} idle minutes, "
                  f"or run:  python h3.py down")


# ---------------------------------------------------------------- commands
def cmd_scout(cfg, *, num_gpus: int = 1, want_bid: bool = True, allow_occupied: bool = False):
    """Preview the best live Vast.ai deals ($0, rents nothing)."""
    deals = search_best_deals(cfg, num_gpus=num_gpus, want_bid=want_bid, allow_occupied=allow_occupied)
    if not deals:
        print(f"No {num_gpus}x {cfg['GPU']} deals matched (CUDA>=13.0, MAX_BID=${cfg['MAX_BID']}/GPU, MAX_PRICE=${cfg['MAX_PRICE']}/GPU, <=${cfg['MAX_BW_COST_PER_TB']}/TB dl).")
        return
    print(f"\nTOP LIVE {num_gpus}x {cfg['GPU']} DEALS (CUDA >= 13.0, low bandwidth fee, ranked by true all-in $/GPU-hr):")
    print(f"{'#':>2}  {'MODE':9}  {'$/GPU-hr':>8}  {'TOTAL/hr':>8}  {'BOOT DL':>7}  {'NET':>7}  {'NVME':>7}  {'REL':>5}  {'IDLE':4}  NOTES")
    print("-" * 105)
    for idx, d in enumerate(deals[:10], 1):
        o = d["offer"]
        print(
            f"{idx:2d}  {d['mode'].upper():9}  ${d['price_per_gpu']:7.3f}  ${d['price_total']:7.3f}  "
            f"${d['boot_dl_cost']:6.2f}  {float(o.get('inet_down') or 0):5.0f}Mb  {float(o.get('disk_bw') or 0):5.0f}MB  "
            f"{float(o.get('reliability2') or 0):5.3f}  {'YES' if d['idle_now'] else 'NO':4}  "
            f"offer={o['id']} · {o.get('geolocation', '?')} · {d['reason']}"
        )
    best = deals[0]
    print(f"\nBEST PICK: {best['mode'].upper()} offer {best['offer']['id']} @ ${best['price_per_gpu']:.3f}/GPU-hr "
          f"(effective ${best['eff_per_gpu']:.3f}/GPU-hr after download + speed bonus).")


def save_last_rental(url: str, iid, cfg: dict):
    """Remember the active rental URL locally so Studio/CLI tools auto-connect without copy/pasting IP:port."""
    try:
        u = str(url or "").strip().rstrip("/")
        if u.startswith("https://"):
            u = "http://" + u[len("https://"):]
        if not u:
            return
        os.makedirs(os.path.dirname(LAST_RENTAL_FILE), exist_ok=True)
        payload = {
            "id": iid,
            "url": u,
            "studio_url": f"{u}/studio/",
            "user": cfg.get("COMFY_USER") or "admin",
            "password": cfg.get("COMFY_PASSWORD") or "123",
            "updated_at": time.time(),
        }
        tmp = LAST_RENTAL_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        os.replace(tmp, LAST_RENTAL_FILE)
    except OSError:
        pass


def get_active_rental(cfg: dict) -> tuple[int | None, str | None]:
    """Return (instance_id, http_url) of the currently running H3 rental from Vast API or ~/.h3/last_rental.json."""
    try:
        for i in my_instances(cfg):
            u = endpoint(i)
            if u and not is_outbid(i):
                save_last_rental(u, i.get("id"), cfg)
                return i.get("id"), u
    except Exception:
        pass
    try:
        d = json.load(open(LAST_RENTAL_FILE, encoding="utf-8"))
        if isinstance(d, dict) and d.get("url"):
            return d.get("id"), str(d["url"]).rstrip("/")
    except (OSError, ValueError):
        pass
    return None, None


def cmd_up(cfg, count, *, num_gpus: int = 1, want_bid: bool = False, allow_occupied: bool = False, open_browser: bool = True):
    fleet, results = Fleet(), {}
    threads = [
        threading.Thread(
            target=provision,
            args=(cfg, fleet, n, results),
            kwargs={"num_gpus": num_gpus, "want_bid": want_bid, "allow_occupied": allow_occupied},
            daemon=True,
        )
        for n in range(1, count + 1)
    ]
    for t in threads:
        t.start(); time.sleep(2)
    try:
        for t in threads:
            while t.is_alive():
                t.join(1)
    except KeyboardInterrupt:
        print("\nCancelled — destroying anything that was rented…")
        for i in my_instances(cfg):
            destroy(cfg, i["id"])
        return
    if not results:
        sys.exit("No GPU came up. Check the messages above.")
    print("\n" + "=" * 76)
    first_r = None
    for n, r in sorted(results.items()):
        if first_r is None:
            first_r = r
        save_last_rental(r["url"], r["id"], cfg)
        print(f"  POD {n} ({r['num_gpus']}x {cfg['GPU']} · {r['mode'].upper()}):  {r['url']}/studio/   login: {cfg['COMFY_USER']}")
    print("=" * 76)
    if open_browser and first_r:
        try:
            webbrowser.open(f"{first_r['url']}/studio/")
            print(f"Opened Studio in your browser -> {first_r['url']}/studio/ (saved to {LAST_RENTAL_FILE})")
        except Exception:
            pass
    mirror_loop(cfg, [(r["id"], r["url"]) for r in results.values()])


def cmd_open(cfg):
    _, url = get_active_rental(cfg)
    if not url:
        sys.exit("No running H3 rental found. Start one first with:  python launcher/h3.py up --bid")
    studio = f"{url}/studio/"
    print(f"Opening Studio -> {studio}")
    webbrowser.open(studio)


def cmd_ab(cfg, extra_args: list[str]):
    _, url = get_active_rental(cfg)
    if not url:
        sys.exit("No running H3 rental found. Start one first with:  python launcher/h3.py up --bid")
    bench = os.path.join(os.path.dirname(HERE), "scripts", "viggle_vs_h3_ab_benchmark.py")
    cmd = [
        sys.executable, bench,
        "--url", url,
        "--user", cfg.get("COMFY_USER") or "admin",
        "--password", cfg.get("COMFY_PASSWORD") or "123",
        *extra_args,
    ]
    print(f"Auto-connected to {url} -> running 6-Arm A/B Benchmark...")
    raise SystemExit(subprocess.call(cmd))


def cmd_status(cfg):
    inst = my_instances(cfg)
    if not inst:
        print("No H3 instances running (nothing is billing)."); return
    for i in inst:
        url = endpoint(i); extra = ""
        if is_outbid(i):
            extra = "OUTBID (stopped — run `python h3.py down` or bump bid!)"
        elif url:
            try:
                s = get_json(url + "/h3-status", cfg, timeout=8)
                extra = s.get("message", "")
                if s.get("auto_destroy_in_s") is not None:
                    extra += f" · auto-destroy in {s['auto_destroy_in_s']//60} min if idle"
            except Exception:
                extra = "(not reachable yet)"
        print(f"#{i['id']}  {i.get('actual_status')}  ${i.get('dph_total', 0):.3f}/hr  {url or ''}  {extra}")


def cmd_down(cfg):
    inst = my_instances(cfg)
    if not inst:
        print("Nothing to destroy."); return
    for i in inst:
        url = endpoint(i)
        if url:
            sync_instance(cfg, i["id"], url)
        destroy(cfg, i["id"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["scout", "up", "status", "watch", "sync", "down", "open", "ab"])
    ap.add_argument("--count", type=int, default=1, help="how many separate pods to rent (up)")
    ap.add_argument("--gpus", type=int, default=0, help="GPUs per pod (e.g. 1 for A/B test, 4 or 8 for full waves)")
    ap.add_argument("--bid", action="store_true", help="smart low-bid on IDLE hosts (auto-upgrades to on-demand if close)")
    ap.add_argument("--max-bid", type=float, default=None, help="hard max $/GPU-hr cap for --bid (default from config.env: 0.35)")
    ap.add_argument("--max-price", type=float, default=None, help="hard max $/GPU-hr cap for on-demand")
    ap.add_argument("--preset", default="", help="override H3_PRESET on rented pod (e.g. video, real, anime_fast)")
    ap.add_argument("--fast", action="store_true", help="use slim :fast image tag (skips only LoRA trainer + RTX VFX for faster cold pull)")
    ap.add_argument("--allow-blocked-geo", action="store_true", help="disable default BLOCKED_COUNTRIES filter (CN,HK,MO,RU,BY,IR)")
    ap.add_argument("--allow-occupied", action="store_true", help="allow bidding on already-occupied interruptible hosts")
    ap.add_argument("--no-open", action="store_true", help="do not auto-open Studio in browser when up finishes")
    a, unknown = ap.parse_known_args()

    cfg = load_config(require_launch_secrets=(a.command == "up"))
    if a.max_bid is not None:
        cfg["MAX_BID"] = str(a.max_bid)
    if a.max_price is not None:
        cfg["MAX_PRICE"] = str(a.max_price)
    if a.preset:
        cfg["H3_PRESET"] = a.preset.strip()
    if a.fast:
        cfg["DOCKER_IMAGE"] = _apply_fast_image_tag(cfg["DOCKER_IMAGE"])
    if a.allow_blocked_geo:
        cfg["BLOCKED_COUNTRIES"] = ""
    num_gpus = max(1, int(a.gpus or cfg.get("NUM_GPUS") or 1))

    if a.command == "scout":
        cmd_scout(cfg, num_gpus=num_gpus, want_bid=True if a.bid else True, allow_occupied=a.allow_occupied)
    elif a.command == "up":
        cmd_up(cfg, max(1, a.count), num_gpus=num_gpus, want_bid=a.bid, allow_occupied=a.allow_occupied, open_browser=not a.no_open)
    elif a.command == "status":
        cmd_status(cfg)
    elif a.command == "watch":
        mirror_loop(cfg, running_targets(cfg))
    elif a.command == "sync":
        for iid, url in running_targets(cfg):
            sync_instance(cfg, iid, url)
    elif a.command == "down":
        cmd_down(cfg)
    elif a.command == "open":
        cmd_open(cfg)
    elif a.command == "ab":
        cmd_ab(cfg, unknown)


if __name__ == "__main__":
    main()
