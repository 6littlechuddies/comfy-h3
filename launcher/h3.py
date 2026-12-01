#!/usr/bin/env python3
"""
h3.py — one-command ComfyUI + MiniMax H3 on Vast.ai

  python h3.py up              rent 1 fast GPU, wait until ComfyUI is ready, mirror outputs locally
  python h3.py up --count 3    rent 3 in parallel
  python h3.py status          show your H3 instances and their boot progress
  python h3.py watch           re-attach: keep mirroring outputs from running instances
  python h3.py sync            download new outputs once
  python h3.py down            download outputs, then DESTROY all H3 instances (stops all billing)

Requires: Python 3.8+, and the Vast CLI (`pip install vastai`, then `vastai set api-key YOUR_KEY`).
Settings live in config.env next to this file (copy config.env.example).
"""
import argparse, base64, json, os, re, shutil, subprocess, sys, threading, time
import urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LABEL = "h3-kit"
OUT_ROOT = os.path.join(HERE, "outputs")
FAST_HOSTS_FILE = os.path.join(HERE, ".fast_hosts.json")
PRINT_LOCK = threading.Lock()
PICK_LOCK = threading.Lock()

DEFAULTS = {
    "DOCKER_IMAGE": "", "COMFY_USER": "admin", "COMFY_PASSWORD": "",
    "GPU": "RTX_5090", "MAX_PRICE": "0.80", "MIN_INET_MBIT": "2000", "MIN_DISK_BW": "1000",
    "MIN_RAM_GB": "64", "DISK_GB": "180", "MAX_BW_COST_PER_TB": "5", "MIN_RELIABILITY": "0.98",
    "MIN_MBPS": "25", "MAX_ATTEMPTS": "6", "IDLE_MINUTES": "45", "PREFER_FAST_HOSTS": "1",
    "EXTRA_QUERY": "",
}
PULL_TIMEOUT = 15 * 60      # image download + container start
BOOT_TIMEOUT = 30 * 60      # model download + ComfyUI start
UNREACHABLE_LIMIT = 4 * 60  # running but port never answers


def load_fast_hosts():
    try:
        d = json.load(open(FAST_HOSTS_FILE))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_fast_hosts(data):
    try:
        # Keep top 30 most recent/fastest verified machine_ids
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


# ---------------------------------------------------------------- config
def load_config():
    cfg = dict(DEFAULTS)
    path = os.path.join(HERE, "config.env")
    if not os.path.exists(path):
        sys.exit("config.env not found — copy config.env.example to config.env and fill it in.")
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.split(" #")[0].split("\t#")[0].strip()
    for k in ("DOCKER_IMAGE", "COMFY_PASSWORD"):
        if not cfg.get(k) or "change-me" in cfg[k] or "yourgithubname" in cfg[k]:
            sys.exit(f"Set {k} in config.env first.")
    for k, v in cfg.items():
        if k in ("COMFY_PASSWORD", "COMFY_USER", "EXTRA_NODES", "CIVITAI_TOKEN", "EXTRA_MODELS") or k.startswith("RCLONE_") or re.fullmatch(r"HF_TOKENS?(_?\d+)?", k):
            if " " in v:
                sys.exit(f"{k} must not contain spaces.")
    return cfg


# ---------------------------------------------------------------- vast CLI wrapper
def vast(*args, raw=True, check=True):
    if not shutil.which("vastai"):
        sys.exit("Vast CLI not found. Run:  pip install vastai   then   vastai set api-key YOUR_KEY")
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


def show_instance(iid):
    try:
        d = vast("show", "instance", str(iid))
    except RuntimeError:
        return None
    if isinstance(d, dict) and "instances" in d:
        d = d["instances"]
    if isinstance(d, list):
        d = d[0] if d else None
    return d or None


def my_instances():
    d = vast("show", "instances") or []
    if isinstance(d, dict):
        d = d.get("instances", [])
    return [i for i in d if (i.get("label") or "") == LABEL]


def destroy(iid, why=""):
    try:
        vast("destroy", "instance", str(iid), "-y", raw=False)
        log(f"#{iid}", f"destroyed {why}".strip())
    except RuntimeError as e:
        log(f"#{iid}", f"!! destroy failed ({e}). Destroy it in the Vast console to stop billing!")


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


# ---------------------------------------------------------------- renting
def offer_rank_key(o, cfg, fast_hosts):
    """Prefer remembered fast hosts (Docker image already cached -> ~10s start!), then rank by speed-adjusted
    effective $/hr so 5-10 Gbps NVMe hosts beat sluggish 1 Gbps SATA hosts when only pennies apart."""
    mid = str(o.get("machine_id") or "")
    hit = fast_hosts.get(mid) if cfg.get("PREFER_FAST_HOSTS", "1") != "0" else None
    cached_match = bool(hit and hit.get("image") == cfg["DOCKER_IMAGE"])
    dph = float(o.get("dph_total") or 99.0)
    inet = float(o.get("inet_down") or 0.0)
    disk = float(o.get("disk_bw") or 0.0)
    # Up to $0.06/hr bonus for 10+ Gbps network + $0.04/hr bonus for 6+ GB/s NVMe (capped at $0.10/hr total)
    speed_bonus = min(0.06, (inet / 10000.0) * 0.04) + min(0.04, (disk / 6000.0) * 0.03)
    return (0 if cached_match else 1, hit.get("pull_s", 999) if cached_match else 0, dph - speed_bonus)


def search_offers(cfg):
    min_inet = int(float(cfg.get("MIN_INET_MBIT") or 2000))
    min_disk = int(float(cfg.get("MIN_DISK_BW") or 1000))
    max_bw = float(cfg["MAX_BW_COST_PER_TB"]) / 1000.0  # $/GB
    fast_hosts = load_fast_hosts()

    # Try strict fast-boot criteria first (CUDA >= 13.0 for cu130 PyTorch + fast NVMe + fast network),
    # then relax disk_bw / inet_down smoothly if market supply is tight.
    tiers = [(min_inet, min_disk)]
    if min_disk > 0:
        tiers.append((min_inet, 0))
    if min_inet > 1000:
        tiers.append((1000, 0))

    for inet_req, disk_req in tiers:
        disk_clause = f"disk_bw>={disk_req}" if disk_req > 0 else ""
        q = (f"gpu_name={cfg['GPU']} num_gpus=1 rentable=true verified=true direct_port_count>=1 "
             f"inet_down>={inet_req} {disk_clause} reliability>{cfg['MIN_RELIABILITY']} "
             f"disk_space>={cfg['DISK_GB']} cpu_ram>={cfg['MIN_RAM_GB']} cuda_vers>=13.0 "
             f"dph<={cfg['MAX_PRICE']} {cfg['EXTRA_QUERY']}").strip()
        offers = vast("search", "offers", q, "-o", "dph") or []
        offers = [o for o in offers if (o.get("inet_down_cost") or 0) <= max_bw]
        if offers:
            offers.sort(key=lambda o: offer_rank_key(o, cfg, fast_hosts))
            return offers
    return []


def create(cfg, offer_id):
    env = ["-p 8188:8188", "-e OPEN_BUTTON_PORT=8188",
           f"-e COMFY_USER={cfg['COMFY_USER']}", f"-e COMFY_PASSWORD={cfg['COMFY_PASSWORD']}",
           f"-e MIN_MBPS={cfg['MIN_MBPS']}", f"-e IDLE_MINUTES={cfg['IDLE_MINUTES']}"]
    for k in [*sorted(x for x in cfg if re.fullmatch(r"HF_TOKENS?(_?\d+)?", x)),
              "EXTRA_NODES", "CIVITAI_TOKEN", "EXTRA_MODELS", "H3_PRESET", "WORKERS_PER_GPU", "H3_START", "SKIP_MODELS"]:
        if cfg.get(k):
            env.append(f"-e {k}={cfg[k]}")
    env += [f"-e {k}={v}" for k, v in cfg.items() if k.startswith("RCLONE_") and v]
    r = vast("create", "instance", str(offer_id), "--image", cfg["DOCKER_IMAGE"],
             "--disk", str(cfg["DISK_GB"]), "--env", " ".join(env),
             "--onstart-cmd", "bash /opt/h3/start.sh", "--ssh", "--direct", "--label", LABEL)
    if not r or not r.get("success"):
        raise RuntimeError(f"create failed: {r}")
    return r["new_contract"]


class Fleet:
    def __init__(self):
        self.bad_machines = set()
        self.taken_offers = set()


def wait_ready(cfg, iid, tag):
    """returns (url, None, pull_s, boot_s) on success or (None, reason, pull_s, boot_s) on failure"""
    t0 = time.time(); last_msg = ""
    # phase 1: container pull + start (3s polling instead of 15s for snappy handoff)
    while True:
        inst = show_instance(iid)
        if inst is None:
            return None, "instance disappeared", time.time() - t0, 0.0
        st = inst.get("actual_status") or inst.get("status") or "?"
        if st == "running" and endpoint(inst):
            break
        if st in ("exited", "offline", "unknown") and time.time() - t0 > 90:
            return None, f"stuck in '{st}'", time.time() - t0, 0.0
        if time.time() - t0 > PULL_TIMEOUT:
            return None, f"image pull too slow (still '{st}' after {PULL_TIMEOUT//60} min)", time.time() - t0, 0.0
        msg = f"container: {st}"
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
            if show_instance(iid) is None:
                return None, "instance gone (self-destroyed: likely failed the speed check)", pull_s, time.time() - t1
            if time.time() - last_ok > UNREACHABLE_LIMIT:
                return None, "port 8188 never became reachable", pull_s, time.time() - t1
            continue
        phase = s.get("phase")
        if phase in ("slow", "error"):
            return None, s.get("message", phase), pull_s, time.time() - t1
        # (the instance judges its own speed — best stretch of its first 2 minutes — and reports phase "slow")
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


def provision(cfg, fleet, n, results):
    tag = f"gpu{n}"
    for attempt in range(1, int(cfg["MAX_ATTEMPTS"]) + 1):
        with PICK_LOCK:
            try:
                offers = search_offers(cfg)
            except RuntimeError as e:
                log(tag, f"search failed: {e}"); time.sleep(15); continue
            offers = [o for o in offers if o["id"] not in fleet.taken_offers
                      and o.get("machine_id") not in fleet.bad_machines]
            if not offers:
                log(tag, "no matching offers right now — raise MAX_PRICE or lower MIN_INET_MBIT. Retrying in 45s")
                time.sleep(45); continue
            o = offers[0]
            fleet.taken_offers.add(o["id"])
            cached = str(o.get("machine_id") or "") in load_fast_hosts()
        log(tag, f"try {attempt}: renting offer {o['id']} ${o.get('dph_total', 0):.3f}/hr, "
                 f"{o.get('inet_down', 0):.0f} Mbit, {o.get('disk_bw', 0):.0f} MB/s disk, "
                 f"{o.get('geolocation', '?')}{' [CACHED HOST]' if cached else ''}")
        try:
            iid = create(cfg, o["id"])
        except RuntimeError as e:
            log(tag, f"{e} — trying another"); continue
        tag_i = f"{tag}#{iid}"
        url, why, pull_s, boot_s = wait_ready(cfg, iid, tag_i)
        if url:
            record_fast_host(o.get("machine_id"), cfg, pull_s, boot_s, o)
            log(tag_i, f"READY in {pull_s + boot_s:.0f}s (pull {pull_s:.0f}s + boot {boot_s:.0f}s) -> {url} (user: {cfg['COMFY_USER']})")
            results[n] = {"id": iid, "url": url}
            return
        log(tag_i, f"DUD: {why} — replacing")
        fleet.bad_machines.add(o.get("machine_id"))
        drop_fast_host(o.get("machine_id"))
        if show_instance(iid) is not None:
            destroy(iid, "(dud)")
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


def running_targets():
    out = []
    for i in my_instances():
        url = endpoint(i)
        if url and (i.get("actual_status") == "running"):
            out.append((i["id"], url))
    return out


def mirror_loop(cfg, targets):
    print(f"\nMirroring outputs to {OUT_ROOT} every 20s.  Press Ctrl+C to stop.\n", flush=True)
    try:
        while targets:
            for iid, url in list(targets):
                if show_instance(iid) is None:
                    log(f"#{iid}", "instance is gone (idle auto-destroy or manual)"); targets.remove((iid, url))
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
                destroy(iid)
        else:
            print(f"Left running. They self-destroy after {cfg['IDLE_MINUTES']} idle minutes, "
                  f"or run:  python h3.py down")


# ---------------------------------------------------------------- commands
def cmd_up(cfg, count):
    fleet, results = Fleet(), {}
    threads = [threading.Thread(target=provision, args=(cfg, fleet, n, results), daemon=True)
               for n in range(1, count + 1)]
    for t in threads:
        t.start(); time.sleep(2)
    try:
        for t in threads:
            while t.is_alive():
                t.join(1)
    except KeyboardInterrupt:
        print("\nCancelled — destroying anything that was rented…")
        for i in my_instances():
            destroy(i["id"])
        return
    if not results:
        sys.exit("No GPU came up. Check the messages above.")
    print("\n" + "=" * 70)
    for n, r in sorted(results.items()):
        print(f"  GPU {n}:  {r['url']}      login: {cfg['COMFY_USER']} / (your COMFY_PASSWORD)")
    print("=" * 70)
    mirror_loop(cfg, [(r["id"], r["url"]) for r in results.values()])


def cmd_status(cfg):
    inst = my_instances()
    if not inst:
        print("No H3 instances running (nothing is billing)."); return
    for i in inst:
        url = endpoint(i); extra = ""
        if url:
            try:
                s = get_json(url + "/h3-status", cfg, timeout=8)
                extra = s.get("message", "")
                if s.get("auto_destroy_in_s") is not None:
                    extra += f" · auto-destroy in {s['auto_destroy_in_s']//60} min if idle"
            except Exception:
                extra = "(not reachable yet)"
        print(f"#{i['id']}  {i.get('actual_status')}  ${i.get('dph_total', 0):.3f}/hr  {url or ''}  {extra}")


def cmd_down(cfg):
    inst = my_instances()
    if not inst:
        print("Nothing to destroy."); return
    for i in inst:
        url = endpoint(i)
        if url:
            sync_instance(cfg, i["id"], url)
        destroy(i["id"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["up", "status", "watch", "sync", "down"])
    ap.add_argument("--count", type=int, default=1, help="how many GPUs to rent (up)")
    a = ap.parse_args()
    cfg = load_config()
    if a.command == "up":
        cmd_up(cfg, max(1, a.count))
    elif a.command == "status":
        cmd_status(cfg)
    elif a.command == "watch":
        mirror_loop(cfg, running_targets())
    elif a.command == "sync":
        for iid, url in running_targets():
            sync_instance(cfg, iid, url)
    elif a.command == "down":
        cmd_down(cfg)


if __name__ == "__main__":
    main()
