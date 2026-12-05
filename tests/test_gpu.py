"""The GPU data: each OS's parsing on fixed input (so every OS tests every parser), the Linux
reader on fake /proc and /sys trees (no wall time: the clocks are the test's own), the Gpus part a
collector holds, and, on the real machine, that the reader never raises."""
import ctypes
import os
import struct
import subprocess
import sys

import pytest

from py_htop.collect import gpu as G
from py_htop.model import Gpu, Proc, SystemInfo

I915 = b"""pos:\t0
flags:\t02100002
drm-driver:\ti915
drm-client-id:\t674
drm-pdev:\t0000:00:02.0
drm-total-system0:\t0
drm-engine-render:\t%d ns
drm-engine-copy:\t0 ns
drm-engine-video:\t%d ns
drm-engine-capacity-video:\t2
drm-engine-video-enhance:\t0 ns
"""


# -- Windows: the counter instance names and the sums --------------------------------------
def test_pdh_instance_names():
    p = G.parse_pdh_instance("pid_1234_luid_0x00000000_0x0000D1E2_phys_0_eng_3_engtype_VideoDecode")
    assert p == (1234, 0xD1E2, 0, "3:VideoDecode")
    assert G.parse_pdh_instance("luid_0x00000001_0x0000D1E2_phys_0") == (None, 1 << 32 | 0xD1E2, 0,
                                                                         None)
    assert G.parse_pdh_instance("pid_7_luid_0x00000000_0x000149f5_phys_0_eng_0_engtype_3d") == (
        7, 0x149F5, 0, "0:3d")
    assert G.parse_pdh_instance("_Total") is None and G.parse_pdh_instance("") is None


def test_aggregate_engines_busiest_engine_and_sum_by_pid():
    items = [(10, 1, 0, "0:3D", 30.0), (11, 1, 0, "0:3D", 40.0),      # the same engine: 70
             (10, 1, 0, "1:Copy", 20.0),                                # another engine: 20
             (10, 2, 0, "0:3D", 5.0), (None, 1, 0, None, 99.0)]        # GPU 2; a memory item
    gpu, per_pid = G.aggregate_engines(items)
    assert gpu == {(1, 0): 70.0, (2, 0): 5.0}
    assert per_pid == {10: 55.0, 11: 40.0}
    gpu, _ = G.aggregate_engines([(1, 1, 0, "0:3D", 80.0), (2, 1, 0, "0:3D", 80.0)])
    assert gpu == {(1, 0): 100.0}                                       # an engine is capped


def test_decode_pdh_items_skips_invalid_and_zero():
    names = [ctypes.create_unicode_buffer(n) for n in ("a", "b", "c", "d")]
    rows = [(names[0], 0, 5.0), (names[1], 0, 0.0), (names[2], 0x800007D5, 9.0),   # invalid data
            (names[3], 1, 2.5)]
    buf = ctypes.create_string_buffer(
        b"".join(struct.pack("<QI4xd", ctypes.addressof(n), st, v) for n, st, v in rows))
    if ctypes.sizeof(ctypes.c_wchar) != 2 and sys.platform == "win32":
        pytest.skip("wide strings")
    assert G._decode_items(buf, 4) == [("a", 5.0), ("b", 0.0), ("d", 2.5)]
    assert G._decode_items(buf, 4, skip_zero=True) == [("a", 5.0), ("d", 2.5)]


# -- Linux: fdinfo -------------------------------------------------------------------------
def test_parse_fdinfo_i915_engines_and_capacity():
    info = G.parse_fdinfo(I915 % (1500, 700))
    assert info["driver"] == "i915" and info["pdev"] == "0000:00:02.0" and info["client"] == "674"
    assert info["engines"] == {"render": (1500, None), "copy": (0, None), "video": (700, None),
                               "video-enhance": (0, None)}      # capacity is not an engine
    assert G.parse_fdinfo(b"pos:\t0\nflags:\t02\nmnt_id:\t30\n") is None   # not a DRM fd


def test_parse_fdinfo_xe_cycles_need_their_total():
    info = G.parse_fdinfo(b"drm-driver:\txe\ndrm-pdev:\t0000:03:00.0\ndrm-client-id:\t9\n"
                          b"drm-cycles-rcs:\t500\ndrm-total-cycles-rcs:\t2000\n"
                          b"drm-cycles-bcs:\t7\n")
    assert info["engines"] == {"rcs": (500, 2000)}                 # bcs has no total: left out
    assert G.parse_fdinfo(b"drm-engine-gfx:\tnot a number ns\ndrm-driver:\tamdgpu\n")["engines"] == {}


# -- Linux: the reader on fake trees -------------------------------------------------------
class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def _card(root, n, vendor, device, driver, slot, files=()):
    d = root / f"card{n}" / "device"
    d.mkdir(parents=True)
    (d / "vendor").write_text(vendor + "\n", encoding="utf-8")
    (d / "device").write_text(device + "\n", encoding="utf-8")
    (d / "uevent").write_text(f"DRIVER={driver}\nPCI_SLOT_NAME={slot}\n", encoding="utf-8")
    drv = root / "drivers" / driver
    drv.mkdir(parents=True, exist_ok=True)
    os.symlink(drv, d / "driver")
    for name, text in files:
        (d / name).write_text(text, encoding="utf-8")
    (root / f"card{n}-DP-1").mkdir()                       # a connector, not a card
    return d


def _proc(root, pid, fds=(), ):
    """fds: [(fd, symlink target, fdinfo bytes)]"""
    d = root / str(pid)
    (d / "fd").mkdir(parents=True)
    (d / "fdinfo").mkdir()
    for fd, target, info in fds:
        os.symlink(target, d / "fd" / str(fd))
        (d / "fdinfo" / str(fd)).write_bytes(info)


def _procs(*pids):
    return [Proc(pid, 1, f"p{pid}", start_time=5.0) for pid in pids]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_linux_intel_from_fdinfo_rates(tmp_path):
    drm, proc = tmp_path / "drm", tmp_path / "proc"
    drm.mkdir(), proc.mkdir()
    _card(drm, 0, "0x8086", "0x5a85", "i915", "0000:00:02.0")
    _proc(proc, 10, [(5, "/dev/dri/renderD128", I915 % (0, 0)), (6, "/dev/null", b"pos:\t0\n"),
                     (7, "/dev/dri/renderD128", I915 % (0, 0))])    # the same client twice
    _proc(proc, 11)                                                  # no GPU
    clk, now = Clock(), Clock()
    r = G.LinuxGpu(str(proc), str(drm), clock=clk, now=now)
    procs = _procs(1, 10, 11)
    gpus, per = r.read(procs)
    assert per[10] == 0.0 and per[11] == 0.0
    # a second later: 10 used 0.5 s of its render engine and 0.2 s of video
    _proc_info = proc / "10" / "fdinfo"
    for fd in ("5", "7"):
        (_proc_info / fd).write_bytes(I915 % (500_000_000, 200_000_000))
    now.t += 1.0
    gpus, per = r.read(procs)
    assert per[10] == pytest.approx(50.0) and per[11] == 0.0        # the busiest engine, once
    assert len(gpus) == 1 and gpus[0].vendor == "intel" and gpus[0].util_pct == pytest.approx(50.0)
    assert gpus[0].mem_total is None and gpus[0].mem_used is None and gpus[0].name
    # nobody left: the meter stays, idle (a GPU that blinks out is worse)
    for pid in (10,):
        for fd in ("5", "6", "7"):
            os.unlink(proc / str(pid) / "fd" / fd)
    now.t += 1.0
    r._fds.clear()
    gpus, per = r.read(_procs(1, 11))
    assert gpus and gpus[0].util_pct == 0.0


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_linux_amd_from_sysfs_and_per_process(tmp_path):
    drm, proc = tmp_path / "drm", tmp_path / "proc"
    drm.mkdir(), proc.mkdir()
    _card(drm, 0, "0x1002", "0x73ff", "amdgpu", "0000:03:00.0",
          [("gpu_busy_percent", "37\n"), ("mem_info_vram_used", "1048576\n"),
           ("mem_info_vram_total", "8589934592\n")])
    amd = (b"drm-driver:\tamdgpu\ndrm-pdev:\t0000:03:00.0\ndrm-client-id:\t3\n"
           b"drm-engine-gfx:\t%d ns\ndrm-engine-compute:\t0 ns\n")
    _proc(proc, 20, [(4, "/dev/dri/card0", amd % 0)])
    now = Clock()
    r = G.LinuxGpu(str(proc), str(drm), clock=Clock(), now=now)
    r.read(_procs(20))
    (proc / "20" / "fdinfo" / "4").write_bytes(amd % 250_000_000)
    now.t += 1.0
    gpus, per = r.read(_procs(20))
    assert gpus == [Gpu(gpus[0].name, "amd", 37.0, 1048576, 8589934592)]   # sysfs wins for the GPU
    assert per[20] == pytest.approx(25.0)


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_linux_xe_cycles_and_unreadable_processes(tmp_path):
    drm, proc = tmp_path / "drm", tmp_path / "proc"
    drm.mkdir(), proc.mkdir()
    _card(drm, 0, "0x8086", "0x56a0", "xe", "0000:03:00.0")
    xe = (b"drm-driver:\txe\ndrm-pdev:\t0000:03:00.0\ndrm-client-id:\t1\n"
          b"drm-cycles-rcs:\t%d\ndrm-total-cycles-rcs:\t%d\n")
    _proc(proc, 30, [(9, "/dev/dri/renderD128", xe % (0, 0))])
    (proc / "31").mkdir()                    # a process whose fd directory we may not list: absent
    now = Clock()
    r = G.LinuxGpu(str(proc), str(drm), clock=Clock(), now=now)
    procs = _procs(30, 31)
    r.read(procs)
    (proc / "30" / "fdinfo" / "9").write_bytes(xe % (300, 1200))
    now.t += 1.0
    gpus, per = r.read(procs)
    assert per[30] == pytest.approx(25.0)    # 300 of 1200 cycles
    assert 31 not in per                     # unreadable: unknown (the collector leaves None)
    assert gpus[0].util_pct == pytest.approx(25.0)


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_linux_scan_budget_new_processes_first(tmp_path):
    drm, proc = tmp_path / "drm", tmp_path / "proc"
    drm.mkdir(), proc.mkdir()
    _card(drm, 0, "0x8086", "0x5a85", "i915", "0000:00:02.0")
    for pid in range(100, 140):
        _proc(proc, pid)
    _proc(proc, 140, [(3, "/dev/dri/renderD128", I915 % (0, 0))])
    tick = [0.0]

    def clk():
        tick[0] += 0.001          # every look at the clock costs 1 ms: a budget of 3 ms = 3 scans
        return tick[0]

    r = G.LinuxGpu(str(proc), str(drm), budget_ms=3.0, first_budget_ms=3.0, clock=clk, now=Clock())
    procs = _procs(*range(100, 141))
    for _ in range(25):
        r.read(procs)
    assert 140 in r._fds                      # found within a few rounds, though 41 > one budget
    assert len(r._none) == 40


def test_linux_no_usable_card_means_no_reader(tmp_path):
    drm = tmp_path / "drm"
    drm.mkdir()
    if sys.platform != "win32":
        _card(drm, 0, "0x1234", "0x1111", "bochs-drm", "0000:00:02.0")     # a display adapter
        _card(drm, 1, "0x10de", "0x2704", "nvidia", "0000:01:00.0")        # no NVML here
    with pytest.raises(OSError):
        G.LinuxGpu(str(tmp_path / "proc"), str(drm), nvml=False)


class FakeNvml:
    """Just enough of libnvidia-ml for _Nvml: a device list, util, memory, process samples."""

    def __init__(self):
        self.calls = 0

    def nvmlInit_v2(self):
        return 0

    def nvmlShutdown(self):
        return 0

    def nvmlDeviceGetCount_v2(self, p):
        ctypes.cast(p, ctypes.POINTER(ctypes.c_uint))[0] = 1
        return 0

    def nvmlDeviceGetHandleByIndex_v2(self, i, p):
        ctypes.cast(p, ctypes.POINTER(ctypes.c_void_p))[0] = 77
        return 0

    def nvmlDeviceGetPciInfo_v3(self, h, p):
        pci = ctypes.cast(p, ctypes.POINTER(G._Nvml._Pci))[0]
        pci.domain, pci.bus, pci.device = 0, 1, 0
        return 0

    def nvmlDeviceGetName(self, h, buf, n):
        buf.value = b"NVIDIA Test 5070"
        return 0

    def nvmlDeviceGetUtilizationRates(self, h, p):
        u = ctypes.cast(p, ctypes.POINTER(G._Nvml._Util))[0]
        u.gpu, u.memory = 42, 10
        return 0

    def nvmlDeviceGetMemoryInfo(self, h, p):
        m = ctypes.cast(p, ctypes.POINTER(G._Nvml._Mem))[0]
        m.total, m.free, m.used = 8 << 30, 6 << 30, 2 << 30
        return 0

    def nvmlDeviceGetProcessUtilization(self, h, arr, pn, last):
        n = ctypes.cast(pn, ctypes.POINTER(ctypes.c_uint))
        if not arr:
            n[0] = 2
            return 7                          # NVML_ERROR_INSUFFICIENT_SIZE: the size asked
        a = ctypes.cast(arr, ctypes.POINTER(G._Nvml._Sample))
        a[0].pid, a[0].timeStamp, a[0].smUtil = 4242, 5, 17
        a[1].pid, a[1].timeStamp, a[1].smUtil = 4243, 6, 3
        n[0] = 2
        return 0


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_linux_nvidia_through_nvml(tmp_path):
    drm, proc = tmp_path / "drm", tmp_path / "proc"
    drm.mkdir(), proc.mkdir()
    _card(drm, 0, "0x10de", "0x2d58", "nvidia", "0000:01:00.0")
    r = G.LinuxGpu(str(proc), str(drm), clock=Clock(), now=Clock(), nvml=G._Nvml(FakeNvml()))
    gpus, per = r.read(_procs(4242, 4243, 5))
    assert gpus == [Gpu("NVIDIA Test 5070", "nvidia", 42.0, 2 << 30, 8 << 30)]
    assert per[4242] == 17.0 and per[4243] == 3.0


def test_pci_names_from_pci_ids(tmp_path):
    ids = tmp_path / "pci.ids"
    ids.write_text("# comment\n8086  Intel Corporation\n\t5a84  Celeron N3350 Integrated Graphics\n"
                   "\t5a85  HD Graphics 500\n10de  NVIDIA Corporation\n"
                   "\t2d58  GB206M [GeForce RTX 5070 Mobile]\n", encoding="utf-8")
    assert G.read_pci_name(0x8086, 0x5A85, [str(ids)]) == "Intel HD Graphics 500"
    assert G.read_pci_name(0x10DE, 0x2D58, [str(ids)]) == "NVIDIA GeForce RTX 5070 Mobile"
    assert G.read_pci_name(0x10DE, 0x9999, [str(ids)]) is None
    assert G.read_pci_name(0x1002, 0x1, [str(ids)]) is None


# -- the part a collector holds ------------------------------------------------------------
class _Reader:
    default = 0.0

    def __init__(self, fail=False):
        self.fail, self.closed = fail, False

    def read(self, procs):
        if self.fail:
            raise RuntimeError("driver went away")
        return [Gpu("g", "other", 10.0)], {2: 33.0}

    def close(self):
        self.closed = True


def test_gpus_fill_sets_meters_and_process_values():
    procs = [Proc(1, 0, "a"), Proc(2, 0, "b")]
    system = SystemInfo()
    G.Gpus(_Reader()).fill(procs, system)
    assert system.gpus == [Gpu("g", "other", 10.0)]
    assert [p.gpu_pct for p in procs] == [0.0, 33.0]
    assert Proc(1, 0, "x").gpu_pct is None and SystemInfo().gpus == []     # the defaults


def test_gpus_gives_up_on_a_reader_that_keeps_failing():
    bad = _Reader(fail=True)
    g = G.Gpus(bad)
    system, procs = SystemInfo(), [Proc(1, 0, "a")]
    for _ in range(3):
        g.fill(procs, system)                 # never raises
    assert bad.closed and g.reader is None and system.gpus == [] and procs[0].gpu_pct is None
    g.fill(procs, system)                     # and stays quiet


def test_gpus_off_by_environment(monkeypatch):
    monkeypatch.setenv("PY_HTOP_NO_GPU", "1")
    assert G.Gpus().reader is None


def test_real_reader_never_raises_here():
    """On whatever machine this runs on (a VM without a GPU, a laptop with two): no exception,
    plausible numbers. macOS in a child: CoreFoundation starts threads, and the UI tests fork."""
    if sys.platform == "darwin":
        out = subprocess.run([sys.executable, "-c", (
            "from py_htop.collect import gpu; g = gpu.Gpus(); s = __import__('py_htop.model', "
            "fromlist=['x']).SystemInfo(); g.fill([], s); g.fill([], s); print(len(s.gpus))")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        assert out.returncode == 0, out.stderr
        return
    g = G.Gpus()
    procs = [Proc(os.getpid(), 0, "me")]
    for _ in range(3):
        s = SystemInfo()
        g.fill(procs, s)
        for x in s.gpus:
            assert x.util_pct is None or 0.0 <= x.util_pct <= 100.0
            assert x.mem_used is None or x.mem_used >= 0
    g.close()
