"""Unit tests for Vast.ai fast-boot launcher guards (geo blocklist, NVMe fallback, stalled-pull auto-kill, :fast tag)."""
import pathlib
import sys
from unittest import mock

LAUNCHER_DIR = str(pathlib.Path(__file__).resolve().parents[1] / "launcher")
if LAUNCHER_DIR not in sys.path:
    sys.path.insert(0, LAUNCHER_DIR)

import h3  # noqa: E402


def test_blocked_geo_blocks_throttled_countries_without_us_state_false_positives():
    cfg = dict(h3.DEFAULTS)
    # Blocked regions (ISO2 codes and full names)
    assert h3._is_blocked_geo({"geolocation": "Beijing, CN"}, cfg) is True
    assert h3._is_blocked_geo({"geolocation": "Shenzhen, CN"}, cfg) is True
    assert h3._is_blocked_geo({"geolocation": "Hong Kong, HK"}, cfg) is True
    assert h3._is_blocked_geo({"geolocation": "Macau, MO"}, cfg) is True
    assert h3._is_blocked_geo({"geolocation": "Moscow, RU"}, cfg) is True
    assert h3._is_blocked_geo({"geolocation": "Minsk, BY"}, cfg) is True
    assert h3._is_blocked_geo({"geolocation": "Tehran, IR"}, cfg) is True
    assert h3._is_blocked_geo({"geolocation": "China"}, cfg) is True
    assert h3._is_blocked_geo({"country_code": "cn", "geolocation": ""}, cfg) is True

    # Allowed regions — especially US states whose 2-letter codes overlap (MO = Missouri vs MO = Macau!)
    assert h3._is_blocked_geo({"geolocation": "Kansas City, MO, US"}, cfg) is False
    assert h3._is_blocked_geo({"geolocation": "Missouri, US"}, cfg) is False
    assert h3._is_blocked_geo({"geolocation": "Dallas, TX, US"}, cfg) is False
    assert h3._is_blocked_geo({"geolocation": "Frankfurt, DE"}, cfg) is False
    assert h3._is_blocked_geo({"geolocation": "Tokyo, JP"}, cfg) is False
    assert h3._is_blocked_geo({"geolocation": "Warsaw, PL"}, cfg) is False

    # Empty BLOCKED_COUNTRIES disables filtering cleanly
    cfg_open = {**cfg, "BLOCKED_COUNTRIES": ""}
    assert h3._is_blocked_geo({"geolocation": "Beijing, CN"}, cfg_open) is False


def test_fast_image_tag_helper():
    assert h3._apply_fast_image_tag("ghcr.io/6littlechuddies/comfy-h3:latest") == "ghcr.io/6littlechuddies/comfy-h3:fast"
    assert h3._apply_fast_image_tag("ghcr.io/6littlechuddies/comfy-h3:abc1234") == "ghcr.io/6littlechuddies/comfy-h3:abc1234"
    assert h3._apply_fast_image_tag("ghcr.io/6littlechuddies/comfy-h3:fast") == "ghcr.io/6littlechuddies/comfy-h3:fast"


def test_pull_status_signal_classification():
    assert h3._pull_status_signal("f4c140106d1e: Retrying in 1 second") == ("retry", "f4c140106d1e")
    assert h3._pull_status_signal("unexpected EOF while pulling") == ("retry", "")
    assert h3._pull_status_signal("manifest unknown") == ("fatal", "")
    assert h3._pull_status_signal("unsupported media type application/vnd.oci.image.layer.v1.tar+zstd") == ("fatal", "")
    assert h3._pull_status_signal("f4c140106d1e: Extracting 412MB/3.05GB") == ("ok", "")
    assert h3._pull_status_signal("") == ("ok", "")


def test_wait_ready_kills_retrying_pull_fast_instead_of_15_min():
    cfg = {**h3.DEFAULTS, "PULL_STALL_SECONDS": "90", "PULL_TIMEOUT": "480"}
    clock = [1000.0]

    def fake_time():
        return clock[0]

    def fake_sleep(s):
        clock[0] += s

    stuck_inst = {
        "actual_status": "loading",
        "status_msg": "f4c140106d1e: Retrying in 1 second",
        "disk_usage": 0.0,
    }
    with mock.patch.object(h3, "show_instance", return_value=stuck_inst), \
         mock.patch.object(h3.time, "time", side_effect=fake_time), \
         mock.patch.object(h3.time, "sleep", side_effect=fake_sleep):
        url, why, pull_s, _ = h3.wait_ready(cfg, 64906229, "pod1#64906229")

    assert url is None
    assert "stalled retrying" in (why or "")
    assert "f4c140106d1e" in (why or "")
    # Same-layer retry kills right around 60s instead of burning 900s!
    assert 55 <= pull_s <= 66


def test_wait_ready_kills_fatal_pull_error_immediately():
    cfg = dict(h3.DEFAULTS)
    clock = [2000.0]
    fatal_inst = {
        "actual_status": "loading",
        "status_msg": "Error response from daemon: unsupported media type",
    }
    with mock.patch.object(h3, "show_instance", return_value=fatal_inst), \
         mock.patch.object(h3.time, "time", side_effect=lambda: clock[0]), \
         mock.patch.object(h3.time, "sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)):
        url, why, pull_s, _ = h3.wait_ready(cfg, 12345, "pod1#12345")

    assert url is None
    assert "fatal image pull error" in (why or "")
    assert pull_s < 5


def test_search_best_deals_filters_cn_and_relaxes_disk_bw_gracefully():
    cfg = {**h3.DEFAULTS, "VAST_API_KEY": "test-key", "MIN_DISK_BW": "2000"}
    seen_disk_reqs = []

    def fake_rest(_cfg, method, path, body=None, timeout=30):
        assert method == "POST" and path == "/bundles/"
        disk_req = (body.get("disk_bw") or {}).get("gte", 0)
        seen_disk_reqs.append(disk_req)
        # First tier (2000 MB/s) returns ONLY a blocked CN host -> must drop it and step down cleanly to 1000 MB/s!
        if disk_req >= 2000:
            return {"offers": [
                {"id": 1, "machine_id": 11, "num_gpus": 1, "dph_total": 0.40, "inet_down": 2800,
                 "inet_down_cost": 0.0, "disk_bw": 2500, "geolocation": "Beijing, CN"},
            ]}
        return {"offers": [
            {"id": 2, "machine_id": 22, "num_gpus": 1, "dph_total": 0.45, "inet_down": 2500,
             "inet_down_cost": 0.0, "disk_bw": 1600, "geolocation": "Dallas, US"},
        ]}

    with mock.patch.object(h3, "vast_rest", side_effect=fake_rest), \
         mock.patch.object(h3, "load_fast_hosts", return_value={}):
        deals = h3.search_best_deals(cfg, num_gpus=1, want_bid=False)

    assert seen_disk_reqs == [2000, 1000]
    assert len(deals) == 1
    assert deals[0]["offer"]["id"] == 2
    assert deals[0]["offer"]["geolocation"] == "Dallas, US"


def test_my_instances_uses_v1_api_and_paginates():
    cfg = {**h3.DEFAULTS, "VAST_API_KEY": "test-key"}
    seen = []

    def fake_rest(_cfg, method, path, body=None, timeout=30, *, api_ver="v0"):
        seen.append((method, path, api_ver))
        if not path.endswith("after_token=tok2"):
            return {"instances": [{"id": 1, "label": h3.LABEL}], "next_token": "tok2"}
        return {"instances": [{"id": 2, "label": "other"}, {"id": 3, "label": h3.LABEL}], "next_token": None}

    with mock.patch.object(h3, "vast_rest", side_effect=fake_rest):
        mine = h3.my_instances(cfg)

    assert seen == [("GET", "/instances/", "v1"), ("GET", "/instances/?after_token=tok2", "v1")]
    assert [i["id"] for i in mine] == [1, 3]

