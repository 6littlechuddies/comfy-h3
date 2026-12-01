"""Unit tests for resilient Drive backup: split state/kept sync, fail-fast rclone, preemption & Save-End retries."""
import asyncio
import json
import os
import pathlib
import sys
import tempfile
import time
import types
import zipfile
from unittest import mock

# Stub aiohttp if not installed in the test environment (tests exercise Drive/rclone/asyncio paths directly)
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

TMP = tempfile.mkdtemp(prefix="h3-drive-test-")
os.environ["COMFY_DIR"] = TMP
os.environ["H3_STATE"] = os.path.join(TMP, "state")
os.environ["H3_KEPT"] = os.path.join(TMP, "kept")
os.environ["H3_WORK"] = os.path.join(TMP, "work")
os.environ["H3_RUN"] = os.path.join(TMP, "run")
os.environ["GDRIVE_TOKEN"] = '{"access_token":"tok","refresh_token":"ref"}'
os.environ["PROTON_FOLDER"] = "H3 Studio"
os.environ["CONTAINER_ID"] = "999999"
os.environ["PROTON_LAZY"] = "1"

SCRIPTS_DIR = str(pathlib.Path(__file__).resolve().parents[1] / "scripts")
sys.path.insert(0, SCRIPTS_DIR)
import studio_server as ss  # noqa: E402
import watchdog as wd  # noqa: E402


def reset_env():
    os.makedirs(ss.STATE, exist_ok=True)
    os.makedirs(os.path.join(ss.KEPT, "characters", "c1"), exist_ok=True)
    os.makedirs(os.path.join(ss.OUTPUT, "studio", "packs", "ellie"), exist_ok=True)
    os.makedirs(ss.WORK, exist_ok=True)
    with open(ss.CHAR_FILE, "w") as f:
        json.dump([{"id": "c1", "name": "Ellie", "age": 24, "updatedAt": 1000}], f)
    with open(os.path.join(ss.KEPT, "characters", "c1", "front.png"), "wb") as f:
        f.write(b"\x89PNG" + b"X" * 4096)
    with open(os.path.join(ss.OUTPUT, "studio", "packs", "ellie", "shot1.png"), "wb") as f:
        f.write(b"\x89PNG" + b"Y" * 2048)
    ss.set_last_change(time.time())
    ss.PROTON.clear()
    ss.PROTON.update(state="off", last_ok=None, last_try=None, error="", sent=0, running=False, phase="", phase_at=0.0, kept_synced=False)
    ss.PROTON_TASK.clear()
    ss.END.update(state="", error="", at=0.0)


async def test_1_build_export_split_and_compat():
    reset_env()
    p_full, _ = ss._build_export(set(), results=False, kept=True)
    p_split, _ = ss._build_export(set(), results=False, kept=False)
    try:
        with zipfile.ZipFile(p_full) as zf:
            names_full = zf.namelist()
            assert "characters.json" in names_full
            assert "pictures/c1/front.png" in names_full
        with zipfile.ZipFile(p_split) as zs:
            names_split = zs.namelist()
            assert "characters.json" in names_split
            assert "export_meta.json" in names_split
            assert not any(n.startswith("pictures/") for n in names_split)
            assert json.loads(zs.read("export_meta.json")).get("kept_split") is True
        assert os.path.getsize(p_split) < os.path.getsize(p_full)
    finally:
        os.remove(p_full)
        os.remove(p_split)


async def test_2_short_circuit_on_kept_and_export_failure():
    reset_env()
    calls = []

    async def fake_rclone_fail_kept(*args, timeout=1800):
        calls.append((args, timeout))
        if args[0] == "copy" and args[2].endswith("/kept"):
            return 124, "timed out"
        return 0, ""

    with mock.patch.object(ss, "_proton_setup", new=mock.AsyncMock()), \
         mock.patch.object(ss, "_rclone", side_effect=fake_rclone_fail_kept):
        await ss.proton_sync(full=True, force=True)

    assert ss.PROTON["state"] == "error"
    assert ss.PROTON["kept_synced"] is False
    assert ss.PROTON["running"] is False
    assert len(calls) == 1

    reset_env()
    calls.clear()

    async def fake_rclone_fail_export(*args, timeout=1800):
        calls.append((args, timeout))
        if args[0] == "copyto" and "/exports/" in args[2]:
            return 124, "timed out"
        return 0, ""

    with mock.patch.object(ss, "_proton_setup", new=mock.AsyncMock()), \
         mock.patch.object(ss, "_rclone", side_effect=fake_rclone_fail_export):
        await ss.proton_sync(full=True, force=True)

    assert ss.PROTON["state"] == "error"
    assert ss.PROTON["kept_synced"] is True
    assert not any(a[0] == "copy" and a[2].endswith("/results") for a, _ in calls)


async def test_3_happy_path_flags_and_incremental_wave_sync():
    reset_env()
    calls = []
    bundles_called = []

    async def fake_rclone(*args, timeout=1800):
        calls.append((args, timeout))
        if args[0] == "copy" and args[2].endswith("/results"):
            return 0, "Transferred:   5 / 5, 100%"
        if args[0] == "lsjson":
            return 0, "[]"
        return 0, ""

    async def fake_bundles(folder, force=False):
        bundles_called.append((folder, force))

    with mock.patch.object(ss, "_proton_setup", new=mock.AsyncMock()), \
         mock.patch.object(ss, "_rclone", side_effect=fake_rclone), \
         mock.patch.object(ss, "_update_results_bundle", side_effect=fake_bundles):
        await ss.proton_sync(full=False, force=False, bundles=False)

    assert ss.PROTON["state"] == "ok"
    assert ss.PROTON["kept_synced"] is True
    assert ss.PROTON["sent"] == 5
    assert bundles_called == []
    res_call = [a for a, _ in calls if a[0] == "copy" and a[2].endswith("/results")][0]
    assert "--fast-list" in res_call and "--tpslimit" in res_call
    exp_call = [a for a, _ in calls if a[0] == "copyto" and "/exports/" in a[2]][0]
    assert "32M" in exp_call

    calls.clear()
    with mock.patch.object(ss, "_proton_setup", new=mock.AsyncMock()), \
         mock.patch.object(ss, "_rclone", side_effect=fake_rclone), \
         mock.patch.object(ss, "_update_results_bundle", side_effect=fake_bundles):
        await ss.proton_sync(full=False, force=False, bundles=False)
    assert not any(a[0] == "copy" and a[2].endswith("/kept") for a, _ in calls)
    res_call2 = [a for a, _ in calls if a[0] == "copy" and a[2].endswith("/results")][0]
    assert "--max-age" in res_call2


async def test_4_save_end_preempts_wedged_sync_and_retries():
    reset_env()
    stuck_started = asyncio.Event()
    stuck_cancelled = asyncio.Event()
    save_attempts = [0]
    destroyed = []

    async def fake_rclone(*args, timeout=1800):
        if not stuck_started.is_set():
            stuck_started.set()
            try:
                await asyncio.sleep(600)
            except asyncio.CancelledError:
                stuck_cancelled.set()
                raise
        if args[0] == "copy" and args[2].endswith("/kept"):
            save_attempts[0] += 1
            if save_attempts[0] == 1:
                return 124, "timed out"
        if args[0] == "lsjson":
            return 0, "[]"
        return 0, ""

    orig_sleep = asyncio.sleep

    async def fast_sleep(s):
        await orig_sleep(min(s, 0.02))

    with mock.patch.object(ss, "_proton_setup", new=mock.AsyncMock()), \
         mock.patch.object(ss, "_rclone", side_effect=fake_rclone), \
         mock.patch.object(ss, "_update_results_bundle", new=mock.AsyncMock()), \
         mock.patch.object(ss, "push", new=mock.AsyncMock()), \
         mock.patch.object(ss.subprocess, "run", side_effect=lambda cmd, **kw: destroyed.append(cmd)):
        bg = asyncio.create_task(ss.proton_sync(full=False, force=False, bundles=False))
        await stuck_started.wait()
        t0 = time.time()
        with mock.patch.object(ss.asyncio, "sleep", side_effect=fast_sleep):
            await ss._save_and_end(end=True)
        elapsed = time.time() - t0
        try:
            await bg
        except asyncio.CancelledError:
            pass

    assert stuck_cancelled.is_set()
    assert elapsed < 3.0
    assert save_attempts[0] == 2
    assert ss.END["state"] == "ending"
    assert destroyed and "destroy" in destroyed[0]

    reset_env()
    full_attempts = [0]
    destroyed.clear()

    async def fake_rclone_full(*args, timeout=1800):
        full_attempts[0] += 1
        return 1, "googleapi: Error 403: The user's Drive storage quota has been exceeded, storageQuotaExceeded"

    with mock.patch.object(ss, "_proton_setup", new=mock.AsyncMock()), \
         mock.patch.object(ss, "_rclone", side_effect=fake_rclone_full), \
         mock.patch.object(ss, "push", new=mock.AsyncMock()), \
         mock.patch.object(ss.asyncio, "sleep", side_effect=fast_sleep), \
         mock.patch.object(ss.subprocess, "run", side_effect=lambda cmd, **kw: destroyed.append(cmd)):
        await ss._save_and_end(end=True)

    assert full_attempts[0] == 1
    assert ss.END["state"] == "failed"
    assert not destroyed


async def test_5_restore_split_and_legacy_compat():
    reset_env()
    p_split, zname = ss._build_export(set(), results=False, kept=False)
    os.remove(ss.CHAR_FILE)
    os.remove(os.path.join(ss.KEPT, "characters", "c1", "front.png"))

    async def fake_rclone_split(*args, timeout=1800):
        if args[0] == "lsjson":
            return 0, json.dumps([{"Name": zname, "Size": os.path.getsize(p_split), "IsDir": False, "ModTime": "2026-12-01T12:00:00Z"}])
        if args[0] == "copyto":
            with open(p_split, "rb") as src, open(args[2], "wb") as dst:
                dst.write(src.read())
            return 0, ""
        if args[0] == "copy" and args[1].endswith("/kept"):
            os.makedirs(os.path.join(args[2], "characters", "c1"), exist_ok=True)
            with open(os.path.join(args[2], "characters", "c1", "front.png"), "wb") as f:
                f.write(b"\x89PNG-RESTORED-FROM-KEPT")
            return 0, ""
        return 0, ""

    with mock.patch.object(ss, "_proton_setup", new=mock.AsyncMock()), \
         mock.patch.object(ss, "_rclone", side_effect=fake_rclone_split), \
         mock.patch.object(ss, "_proton_restore_lazy", new=mock.AsyncMock()):
        await ss._proton_restore(force=True)

    restored_pic = os.path.join(ss.KEPT, "characters", "c1", "front.png")
    assert os.path.isfile(restored_pic) and open(restored_pic, "rb").read() == b"\x89PNG-RESTORED-FROM-KEPT"
    assert ss.PROTON["kept_synced"] is True
    os.remove(p_split)

    reset_env()
    p_full, zname_full = ss._build_export(set(), results=False, kept=True)
    os.remove(ss.CHAR_FILE)
    os.remove(os.path.join(ss.KEPT, "characters", "c1", "front.png"))

    async def fake_rclone_legacy(*args, timeout=1800):
        if args[0] == "lsjson":
            return 0, json.dumps([{"Name": zname_full, "Size": os.path.getsize(p_full), "IsDir": False, "ModTime": "2026-12-01T12:00:00Z"}])
        if args[0] == "copyto":
            with open(p_full, "rb") as src, open(args[2], "wb") as dst:
                dst.write(src.read())
            return 0, ""
        if args[0] == "copy" and args[1].endswith("/kept"):
            return 3, "ERROR : directory not found"
        return 0, ""

    with mock.patch.object(ss, "_proton_setup", new=mock.AsyncMock()), \
         mock.patch.object(ss, "_rclone", side_effect=fake_rclone_legacy), \
         mock.patch.object(ss, "_proton_restore_lazy", new=mock.AsyncMock()):
        await ss._proton_restore(force=True)

    assert os.path.isfile(restored_pic) and os.path.getsize(restored_pic) == 4100
    assert ss.PROTON["kept_synced"] is False
    os.remove(p_full)


async def test_6_rclone_flags_and_cancel_cleanup():
    seen_cmds = []

    class FakeProc:
        def __init__(self):
            self.killed = False
            self.waited = False
            self.returncode = 0

        async def communicate(self):
            return b"ok", b""

        def kill(self):
            self.killed = True

        async def wait(self):
            self.waited = True
            return -9

    async def fake_exec(*cmd, **kw):
        seen_cmds.append(list(cmd))
        return FakeProc()

    with mock.patch.object(asyncio, "create_subprocess_exec", side_effect=fake_exec):
        await ss._rclone("copy", "a", "b")
        await ss._rclone("config", "create", "proton", "drive")

    assert "--contimeout" in seen_cmds[0] and "--timeout" in seen_cmds[0] and "--expect-continue-timeout" in seen_cmds[0]
    assert "--contimeout" not in seen_cmds[1] and "--timeout" not in seen_cmds[1]

    hanging = FakeProc()

    async def hang_comm():
        await asyncio.sleep(600)

    hanging.communicate = hang_comm
    with mock.patch.object(asyncio, "create_subprocess_exec", return_value=hanging):
        t = asyncio.create_task(ss._rclone("copy", "a", "b"))
        await asyncio.sleep(0.05)
        t.cancel()
        try:
            await t
            assert False, "Should have raised CancelledError"
        except asyncio.CancelledError:
            pass
    assert hanging.killed and hanging.waited


def test_7_watchdog_proton_final_preempt_and_retry():
    urls = []
    poll_seq = [
        {"running": False, "state": "error", "error": "timed out", "last_ok": 0},
        {"running": False, "state": "ok", "error": "", "last_ok": time.time() + 5},
    ]

    class FakeResp:
        def __init__(self, body):
            self._body = body

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    def fake_urlopen(req, timeout=30):
        if isinstance(req, str):
            return FakeResp(json.dumps(poll_seq.pop(0)).encode())
        urls.append(req.full_url)
        return FakeResp(b'{"ok":true}')

    with mock.patch.object(wd, "PROTON", True), \
         mock.patch.object(wd.urllib.request, "urlopen", side_effect=fake_urlopen), \
         mock.patch.object(wd.time, "sleep", lambda _s: None):
        ok = wd.proton_final(timeout=60)
    assert ok is True
    assert len(urls) == 2 and all("force=1&preempt=1" in u for u in urls)


async def main():
    for fn in (
        test_1_build_export_split_and_compat,
        test_2_short_circuit_on_kept_and_export_failure,
        test_3_happy_path_flags_and_incremental_wave_sync,
        test_4_save_end_preempts_wedged_sync_and_retries,
        test_5_restore_split_and_legacy_compat,
        test_6_rclone_flags_and_cancel_cleanup,
    ):
        await fn()
        print(f"PASS {fn.__name__}")
    test_7_watchdog_proton_final_preempt_and_retry()
    print("PASS test_7_watchdog_proton_final_preempt_and_retry")
    print("\nALL 7 DRIVE RESILIENCE TESTS PASSED!")


if __name__ == "__main__":
    asyncio.run(main())
