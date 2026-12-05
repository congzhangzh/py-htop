"""The GPU data: one meter per GPU and a GPU % per process, optional everywhere. Owner: comp-collect.

No GPU, no driver, no permission, a missing library: the readers return nothing, never an error
(`Gpus.fill` catches everything, and gives up on a reader that keeps failing). Data only; the UI
draws it. `PY_HTOP_NO_GPU=1` turns the whole thing off.

- Windows (any vendor, as Task Manager): PDH counters through ctypes (pdh.dll), the query kept open
  between refreshes because a rate counter needs two samples:
  `\\GPU Engine(*)\\Utilization Percentage` (an instance is
  `pid_<n>_luid_0x<hi>_0x<lo>_phys_<p>_eng_<e>_engtype_<t>`: the GPU's load is its busiest engine,
  summed over the processes; a process's is the sum over its engines) and
  `\\GPU Adapter Memory(*)\\Dedicated Usage`; the names, vendors and the memory size per LUID come
  from the registry (HKLM\\SOFTWARE\\Microsoft\\DirectX\\<adapter>: Description, VendorId,
  DedicatedVideoMemory, AdapterLuid), which costs nothing per refresh.
- Linux: per process /proc/<pid>/fdinfo/<fd> of the DRM fds (`drm-engine-<name>: N ns`, or
  `drm-cycles-<name>` over `drm-total-cycles-<name>` for xe), a rate between refreshes per
  `drm-pdev`; per GPU amdgpu's sysfs (gpu_busy_percent, mem_info_vram_used / _total), NVIDIA's NVML
  through ctypes (libnvidia-ml.so.1, if present), Intel and the rest from the sum of the clients'
  engine time (what we can read: other users' processes are not ours to read, so it is a lower bound).
  Finding which fds are DRM costs a readlink per fd, so each refresh spends a small budget on
  scanning (new processes first, then the others in turn) and reads only the known DRM fds.
- macOS: IOKit's IOAccelerator -> PerformanceStatistics ("Device Utilization %", memory if the
  driver gives it) through ctypes on IOKit and CoreFoundation; no per-process data (gpu_pct None).
  CoreFoundation starts native threads: fine in the app, which never forks.
"""
from __future__ import annotations

import ctypes
import os
import re
import struct
import sys
import time
from collections.abc import Callable, Iterable

from py_htop.model import Gpu, Proc, SystemInfo

__all__ = ["Gpus", "make_reader", "parse_pdh_instance", "parse_fdinfo", "LinuxGpu", "WindowsGpu",
           "MacGpu", "vendor_of"]

_VENDOR_IDS = {0x10DE: "nvidia", 0x1002: "amd", 0x1022: "amd", 0x8086: "intel", 0x106B: "apple"}


def vendor_of(vendor_id: int) -> str:
    return _VENDOR_IDS.get(vendor_id, "other")


def _clamp(v: float) -> float:
    return 0.0 if v < 0 else (100.0 if v > 100 else v)


# -- what the collectors hold ----------------------------------------------------------------
_AUTO = object()


class Gpus:
    """A collector's GPU part: fill() puts `system.gpus` and each `Proc.gpu_pct` in a snapshot."""

    def __init__(self, reader=_AUTO):
        """reader: this OS's own (the default), a reader of the caller's, or None for none."""
        if reader is _AUTO:
            reader = None
            if not os.environ.get("PY_HTOP_NO_GPU"):
                try:
                    reader = make_reader()
                except Exception:     # no GPU, no driver, no library: normal, not an error
                    reader = None
        self.reader = reader
        self._fails = 0

    def fill(self, procs: list[Proc], system: SystemInfo) -> None:
        r = self.reader
        if r is None:
            return
        try:
            gpus, per_pid = r.read(procs)
        except Exception:   # a reader must not raise; one that does is counted, then dropped
            self._fails += 1
            if self._fails >= 3:
                self.close()
            return
        self._fails = 0
        system.gpus = gpus
        default = getattr(r, "default", None)
        if per_pid or default is not None:
            get = per_pid.get
            for p in procs:
                p.gpu_pct = get(p.pid, default)

    def close(self) -> None:
        r, self.reader = self.reader, None
        if r is not None:
            try:
                r.close()
            except Exception:
                pass


def make_reader():
    """This OS's reader, or None."""
    if sys.platform.startswith("linux"):
        return LinuxGpu()
    if sys.platform == "win32":
        return WindowsGpu()
    if sys.platform == "darwin":
        return MacGpu()
    return None


# =============================================================================================
# Windows
# =============================================================================================
_PDH_INSTANCE = re.compile(
    r"^(?:pid_(\d+)_)?luid_0x([0-9a-fA-F]+)_0x([0-9a-fA-F]+)_phys_(\d+)(?:_eng_(\d+)_engtype_(.+))?$")


def parse_pdh_instance(name: str) -> tuple[int | None, int, int, str | None] | None:
    """A GPU Engine / GPU Adapter Memory counter instance name -> (pid or None, luid, phys, engine).

    `pid_1234_luid_0x00000000_0x0000D1E2_phys_0_eng_3_engtype_VideoDecode` ->
    (1234, 0xD1E2, 0, "3:VideoDecode"); a memory instance has no pid and no engine:
    `luid_0x00000000_0x0000D1E2_phys_0` -> (None, 0xD1E2, 0, None). The luid is high << 32 | low,
    the number the registry holds as AdapterLuid. None when the name is not one of ours."""
    m = _PDH_INSTANCE.match(name)
    if not m:
        return None
    pid, hi, lo, phys, eng, typ = m.groups()
    luid = int(hi, 16) << 32 | int(lo, 16)
    return (int(pid) if pid else None, luid, int(phys), f"{eng}:{typ}" if eng is not None else None)


def aggregate_engines(items: Iterable[tuple[int | None, int, int, str | None, float]]):
    """(pid, luid, phys, engine, %) samples -> ({(luid, phys): busiest engine %}, {pid: sum %}).

    An engine's load is the sum over processes (capped at 100); the GPU's is its busiest engine
    (what Task Manager graphs); a process's is the sum over its engines."""
    engines: dict[tuple[int, int, str], float] = {}
    per_pid: dict[int, float] = {}
    for pid, luid, phys, eng, v in items:
        if eng is None:
            continue
        k = (luid, phys, eng)
        engines[k] = engines.get(k, 0.0) + v
        if pid is not None:
            per_pid[pid] = per_pid.get(pid, 0.0) + v
    gpu: dict[tuple[int, int], float] = {}
    for (luid, phys, _eng), v in engines.items():
        gpu[(luid, phys)] = max(gpu.get((luid, phys), 0.0), _clamp(v))
    return gpu, per_pid


class _Adapter:
    __slots__ = ("luid", "name", "vendor", "mem_total")

    def __init__(self, luid: int, name: str, vendor: str, mem_total: int | None):
        self.luid, self.name, self.vendor, self.mem_total = luid, name, vendor, mem_total


def _registry_adapters() -> dict[int, _Adapter]:
    """The adapters Windows knows, by LUID (HKLM\\SOFTWARE\\Microsoft\\DirectX\\<guid>)."""
    import winreg
    out: dict[int, _Adapter] = {}
    base = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\DirectX")
    try:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(base, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(base, sub) as k:
                    luid = int(winreg.QueryValueEx(k, "AdapterLuid")[0])
                    name = str(winreg.QueryValueEx(k, "Description")[0])
                    vid = int(winreg.QueryValueEx(k, "VendorId")[0])
                    try:
                        mem = int(winreg.QueryValueEx(k, "DedicatedVideoMemory")[0]) or None
                    except OSError:
                        mem = None
            except (OSError, ValueError):
                continue
            if vid == 0x1414:   # Microsoft: the Basic Render Driver, not a GPU
                continue
            out[luid] = _Adapter(luid, name, vendor_of(vid), mem)
    finally:
        winreg.CloseKey(base)
    return out


class WindowsGpu:
    """PDH through ctypes; see the module docstring. `default` 0.0: a process with no engine
    instance uses no GPU (once a sample is valid)."""

    PDH_FMT_DOUBLE, PDH_FMT_NOCAP100, PDH_MORE_DATA = 0x200, 0x8000, 0x800007D2
    default: float | None = None

    def __init__(self, adapters: dict[int, _Adapter] | None = None):
        if sys.platform != "win32":
            raise OSError("PDH is Windows only")
        self.adapters = _registry_adapters() if adapters is None else adapters
        if not self.adapters:
            raise OSError("no GPU adapter in the registry")
        self.pdh = ctypes.WinDLL("pdh")
        pdh = self.pdh
        pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_size_t, ctypes.c_void_p]
        pdh.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_size_t,
                                              ctypes.c_void_p]
        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhGetFormattedCounterArrayW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        for f in (pdh.PdhOpenQueryW, pdh.PdhAddEnglishCounterW, pdh.PdhCollectQueryData,
                  pdh.PdhGetFormattedCounterArrayW, pdh.PdhCloseQuery):
            f.restype = ctypes.c_uint32
        self.query = ctypes.c_void_p()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.query)):
            raise OSError("PdhOpenQuery")
        self.eng = ctypes.c_void_p()
        self.mem = ctypes.c_void_p()
        if pdh.PdhAddEnglishCounterW(self.query, r"\GPU Engine(*)\Utilization Percentage", 0,
                                     ctypes.byref(self.eng)):
            raise OSError("no GPU Engine counters (Windows 10 1709 or later)")
        if pdh.PdhAddEnglishCounterW(self.query, r"\GPU Adapter Memory(*)\Dedicated Usage", 0,
                                     ctypes.byref(self.mem)):
            self.mem = None
        self._bufs: dict[int, ctypes.Array] = {}
        self._parsed: dict[str, tuple | None] = {}
        pdh.PdhCollectQueryData(self.query)       # the first sample: the next read is the rate
        self._t0 = time.monotonic()
        self._valid = False

    def _items(self, counter, skip_zero: bool = False) -> list[tuple[str, float]]:
        """The (instance name, value) of a wildcard counter, valid values only."""
        key = id(counter)
        buf = self._bufs.get(key) or ctypes.create_string_buffer(1 << 16)
        size, count = ctypes.c_uint32(len(buf)), ctypes.c_uint32()
        fmt = self.PDH_FMT_DOUBLE | self.PDH_FMT_NOCAP100
        st = self.pdh.PdhGetFormattedCounterArrayW(counter, fmt, ctypes.byref(size),
                                                   ctypes.byref(count), buf)
        if st == self.PDH_MORE_DATA:
            buf = ctypes.create_string_buffer(size.value + 4096)
            size = ctypes.c_uint32(len(buf))
            st = self.pdh.PdhGetFormattedCounterArrayW(counter, fmt, ctypes.byref(size),
                                                       ctypes.byref(count), buf)
        if st:
            return []
        self._bufs[key] = buf
        return _decode_items(buf, count.value, skip_zero)

    def read(self, procs: list[Proc]) -> tuple[list[Gpu], dict[int, float]]:
        if self.pdh.PdhCollectQueryData(self.query):
            return [], {}
        if not self._valid:
            if time.monotonic() - self._t0 < 0.25:    # two samples too close: a noisy rate
                return [], {}
            self._valid = True
            self.default = 0.0
        parsed = self._parsed
        samples = []
        for name, v in self._items(self.eng, True):
            if name not in parsed:
                parsed[name] = parse_pdh_instance(name)
            p = parsed[name]
            if p is not None:
                samples.append((*p, v))
        gpu_pct, per_pid = aggregate_engines(samples)
        used: dict[int, float] = {}
        if self.mem is not None:
            for name, v in self._items(self.mem):
                p = parse_pdh_instance(name)
                if p is not None:
                    used[p[1]] = used.get(p[1], 0.0) + v
        by_luid: dict[int, float] = {}
        for (luid, _phys), v in gpu_pct.items():
            by_luid[luid] = max(by_luid.get(luid, 0.0), v)
        gpus = []
        for luid, a in self.adapters.items():
            if luid not in by_luid and luid not in used:
                continue                                  # a registry entry that is not live
            gpus.append(Gpu(a.name, a.vendor, by_luid.get(luid, 0.0),
                            int(used[luid]) if luid in used else None, a.mem_total))
        if len(parsed) > 20000:                           # instance names come and go: bound it
            parsed.clear()
        return gpus, per_pid

    def close(self) -> None:
        q, self.query = self.query, None
        if q is not None:
            self.pdh.PdhCloseQuery(q)


_ITEM = struct.Struct("<QI4xd")   # PDH_FMT_COUNTERVALUE_ITEM_W: LPWSTR name; DWORD CStatus; double


def _decode_items(buf, count: int, skip_zero: bool = False) -> list[tuple[str, float]]:
    """A PDH counter array's (instance name, value), valid values only; with skip_zero the idle
    instances (most of ~700) are not even named: they add nothing to a sum."""
    out = []
    wstring_at = ctypes.wstring_at
    for ptr, status, value in _ITEM.iter_unpack(memoryview(buf).cast("B")[:count * 24]):
        if status in (0, 1) and ptr and (value or not skip_zero):   # VALID_DATA, NEW_DATA
            out.append((wstring_at(ptr), value))
    return out


# =============================================================================================
# Linux
# =============================================================================================
def parse_fdinfo(data: bytes) -> dict | None:
    """One /proc/<pid>/fdinfo/<fd> -> {"pdev", "client", "driver", "engines"} if it is a DRM fd.

    engines: {name: (value, total)}: `drm-engine-<n>: V ns` gives (V, None) (ns of busy time),
    `drm-cycles-<n>: V` with `drm-total-cycles-<n>: T` (xe) gives (V, T). None for any other fd."""
    if b"drm-" not in data:
        return None
    info: dict = {"pdev": "", "client": None, "driver": "", "engines": {}}
    cycles: dict[str, int] = {}
    totals: dict[str, int] = {}
    for line in data.decode("utf-8", "replace").splitlines():
        k, sep, v = line.partition(":")
        if not sep or not k.startswith("drm-"):
            continue
        v = v.strip()
        try:
            if k == "drm-pdev":
                info["pdev"] = v
            elif k == "drm-client-id":
                info["client"] = v
            elif k == "drm-driver":
                info["driver"] = v
            elif k.startswith("drm-engine-capacity-"):
                continue
            elif k.startswith("drm-engine-"):
                info["engines"][k[11:]] = (int(v.split()[0]), None)
            elif k.startswith("drm-total-cycles-"):
                totals[k[17:]] = int(v.split()[0])
            elif k.startswith("drm-cycles-"):
                cycles[k[11:]] = int(v.split()[0])
        except (ValueError, IndexError):
            continue
    for n, c in cycles.items():
        if n in totals:
            info["engines"][n] = (c, totals[n])
    return info


def read_pci_name(vendor_id: int, device_id: int, paths: Iterable[str] = (
        "/usr/share/hwdata/pci.ids", "/usr/share/misc/pci.ids", "/usr/share/pci.ids")) -> str | None:
    """A device's name from pci.ids, e.g. 'Intel HD Graphics 500' ('[Radeon ...]' preferred)."""
    vkey, dkey = f"{vendor_id:04x}", f"\t{device_id:04x}  "
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                in_vendor, vname = False, ""
                for line in f:
                    if not line.startswith(("\t", "#")) and line.strip():
                        if in_vendor:
                            return None
                        if line.startswith(vkey + "  "):
                            in_vendor, vname = True, line[6:].strip()
                    elif in_vendor and line.startswith(dkey):
                        dev = line[len(dkey):].strip()
                        m = re.search(r"\[([^\]]+)\]\s*$", dev)
                        dev = m.group(1) if m else dev
                        vs = {"nvidia": "NVIDIA", "intel": "Intel", "advanced micro": "AMD"}
                        short = next((v for k, v in vs.items() if k in vname.lower()), vname)
                        return f"{short} {dev}"
        except OSError:
            continue
    return None


def _read(path: str) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read(1 << 16)
    except OSError:
        return None


_FDINFO_DRIVERS = {"msm", "panfrost", "panthor", "v3d", "vc4", "etnaviv", "lima", "nouveau",
                   "asahi", "xe", "i915", "amdgpu", "radeon"}


class _Card:
    __slots__ = ("slot", "driver", "vendor", "name", "dir", "has_busy", "has_vram")

    def __init__(self, slot, driver, vendor, name, dir_, has_busy, has_vram):
        self.slot, self.driver, self.vendor, self.name = slot, driver, vendor, name
        self.dir, self.has_busy, self.has_vram = dir_, has_busy, has_vram


class _Nvml:
    """NVML through ctypes: names, util, memory and per-process SM utilisation of NVIDIA GPUs."""

    class _Util(ctypes.Structure):
        _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

    class _Mem(ctypes.Structure):
        _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong),
                    ("used", ctypes.c_ulonglong)]

    class _Pci(ctypes.Structure):
        _fields_ = [("busIdLegacy", ctypes.c_char * 16), ("domain", ctypes.c_uint),
                    ("bus", ctypes.c_uint), ("device", ctypes.c_uint),
                    ("pciDeviceId", ctypes.c_uint), ("pciSubSystemId", ctypes.c_uint),
                    ("busId", ctypes.c_char * 32)]

    class _Sample(ctypes.Structure):
        _fields_ = [("pid", ctypes.c_uint), ("timeStamp", ctypes.c_ulonglong),
                    ("smUtil", ctypes.c_uint), ("memUtil", ctypes.c_uint),
                    ("encUtil", ctypes.c_uint), ("decUtil", ctypes.c_uint)]

    def __init__(self, lib=None):
        if lib is None:
            lib = ctypes.CDLL("libnvidia-ml.so.1")
        self.lib = lib
        if lib.nvmlInit_v2() != 0:
            raise OSError("nvmlInit")
        n = ctypes.c_uint()
        if lib.nvmlDeviceGetCount_v2(ctypes.byref(n)) != 0:
            raise OSError("nvmlDeviceGetCount")
        self.devs: dict[str, tuple] = {}     # "0000:01:00.0" -> (handle, name)
        for i in range(n.value):
            h = ctypes.c_void_p()
            if lib.nvmlDeviceGetHandleByIndex_v2(i, ctypes.byref(h)) != 0:
                continue
            pci = self._Pci()
            if lib.nvmlDeviceGetPciInfo_v3(h, ctypes.byref(pci)) != 0:
                continue
            name = ctypes.create_string_buffer(96)
            lib.nvmlDeviceGetName(h, name, 96)
            slot = f"{pci.domain & 0xFFFF:04x}:{pci.bus:02x}:{pci.device:02x}.0"
            self.devs[slot] = (h, name.value.decode("utf-8", "replace") or "NVIDIA GPU")
        self._seen: dict[str, int] = {}

    def gpu(self, slot: str) -> Gpu | None:
        d = self.devs.get(slot)
        if d is None:
            return None
        h, name = d
        u, m = self._Util(), self._Mem()
        util = used = total = None
        if self.lib.nvmlDeviceGetUtilizationRates(h, ctypes.byref(u)) == 0:
            util = float(u.gpu)
        if self.lib.nvmlDeviceGetMemoryInfo(h, ctypes.byref(m)) == 0:
            used, total = int(m.used), int(m.total)
        return Gpu(name, "nvidia", util, used, total)

    def per_pid(self, slot: str) -> dict[int, float]:
        d = self.devs.get(slot)
        if d is None:
            return {}
        h = d[0]
        n = ctypes.c_uint(0)
        last = ctypes.c_ulonglong(self._seen.get(slot, 0))
        self.lib.nvmlDeviceGetProcessUtilization(h, None, ctypes.byref(n), last)  # the size
        if not n.value:
            return {}
        arr = (self._Sample * (n.value + 8))()
        n = ctypes.c_uint(len(arr))
        if self.lib.nvmlDeviceGetProcessUtilization(h, arr, ctypes.byref(n), last) != 0:
            return {}
        out: dict[int, float] = {}
        newest = last.value
        for s in arr[:n.value]:
            newest = max(newest, s.timeStamp)
            out[s.pid] = out.get(s.pid, 0.0) + s.smUtil
        self._seen[slot] = newest
        return out

    def close(self) -> None:
        try:
            self.lib.nvmlShutdown()
        except Exception:
            pass


class LinuxGpu:
    """sysfs + fdinfo + NVML; see the module docstring. `default` None: unknown unless scanned."""

    default = None

    def __init__(self, proc: str = "/proc", drm: str = "/sys/class/drm", budget_ms: float = 3.0,
                 first_budget_ms: float = 20.0, clock: Callable[[], float] = time.perf_counter,
                 now: Callable[[], float] = time.monotonic, nvml=None, rescan_every: int = 10):
        self.proc, self.drm = proc, drm
        self.budget, self.first_budget = budget_ms / 1000.0, first_budget_ms / 1000.0
        self.clock, self.now = clock, now
        self.cards = self._cards()
        self.nvml = None
        if any(c.vendor == "nvidia" for c in self.cards):
            try:
                self.nvml = (None if nvml is False else nvml) if nvml is not None else _Nvml()
            except Exception:
                self.nvml = None
        # a card that can give nothing is not worth scanning every process for: NVIDIA's own
        # driver without NVML, and a display adapter (bochs, virtio, simpledrm...) with no engines
        self.cards = [c for c in self.cards if
                      (c.vendor == "nvidia" and c.driver == "nvidia" and self.nvml is not None)
                      or (c.vendor == "nvidia" and c.driver != "nvidia")
                      or c.vendor in ("amd", "intel")
                      or c.driver in _FDINFO_DRIVERS]
        if not self.cards:
            raise OSError("no GPU with data to read")
        self._rounds = 0
        self._fds: dict[int, tuple[tuple, list[str]]] = {}   # pid -> (start key, its DRM fds)
        self._none: dict[int, tuple] = {}                    # pid -> key: scanned, no DRM fd
        self._denied: dict[int, tuple] = {}                  # pid -> key: not ours to read
        self._queue: list[int] = []                          # still to scan this cycle
        self._prev: dict[tuple[int, str], dict] = {}         # (pid, pdev) -> engines at last read
        self._prev_t = 0.0
        self._known: set[str] = set()
        self.rescan_every = rescan_every

    # -- the cards ---------------------------------------------------------------------------
    def _cards(self) -> list[_Card]:
        cards = []
        try:
            names = sorted(n for n in os.listdir(self.drm) if re.fullmatch(r"card\d+", n))
        except OSError:
            return []
        for n in names:
            d = os.path.join(self.drm, n, "device")
            try:
                driver = os.path.basename(os.readlink(os.path.join(d, "driver")))
            except OSError:
                continue                      # no driver bound: nothing to show
            vid = _read(os.path.join(d, "vendor"))
            did = _read(os.path.join(d, "device"))
            uev = _read(os.path.join(d, "uevent")) or b""
            m = re.search(rb"PCI_SLOT_NAME=(\S+)", uev)
            slot = m.group(1).decode() if m else ""
            try:
                v, dev = int(vid, 16), int(did, 16)
            except (TypeError, ValueError):
                v, dev = 0, 0
            vendor = vendor_of(v)
            name = read_pci_name(v, dev) or f"{vendor.upper() if vendor != 'other' else 'GPU'} ({driver})"
            cards.append(_Card(slot, driver, vendor, name, d,
                               os.path.exists(os.path.join(d, "gpu_busy_percent")),
                               os.path.exists(os.path.join(d, "mem_info_vram_total"))))
        return cards

    @staticmethod
    def _int_file(path: str) -> int | None:
        b = _read(path)
        try:
            return int(b) if b is not None else None
        except ValueError:
            return None

    # -- the processes' DRM fds --------------------------------------------------------------
    def _scan(self, pid: int) -> list[str] | None:
        """The DRM fd numbers of a process: [] none, None not readable."""
        base = f"{self.proc}/{pid}/fd"
        try:
            fds = os.listdir(base)
        except OSError:
            return None
        out = []
        for fd in fds:
            try:
                t = os.readlink(f"{base}/{fd}")
            except OSError:
                continue
            if t.startswith("/dev/dri/"):
                out.append(fd)
        return out

    def _engines(self, pid: int, fds: list[str]) -> dict[str, dict[str, tuple]]:
        """{pdev: {engine: (value, total)}} summed over the process's distinct clients."""
        out: dict[str, dict[str, tuple]] = {}
        seen = set()
        for fd in fds:
            data = _read(f"{self.proc}/{pid}/fdinfo/{fd}")
            info = parse_fdinfo(data) if data else None
            if info is None:
                continue
            ck = (info["pdev"], info["client"] or fd)
            if ck in seen:
                continue
            seen.add(ck)
            eng = out.setdefault(info["pdev"], {})
            for n, (v, t) in info["engines"].items():
                v0, t0 = eng.get(n, (0, 0))
                eng[n] = (v0 + v, (t0 + t) if t is not None else None)
        return out

    def read(self, procs: list[Proc]) -> tuple[list[Gpu], dict[int, float]]:
        self._rounds += 1
        deadline = self.clock() + (self.first_budget if self._rounds == 1 else self.budget)
        keys = {p.pid: (p.pid, p.start_time) for p in procs}
        # forget the processes gone, and a pid that came back as a new process
        for d in (self._none, self._denied):
            for pid in [k for k, v in d.items() if keys.get(k) != v]:
                del d[pid]
        for pid in [k for k, v in self._fds.items() if keys.get(k) != v[0]]:
            del self._fds[pid]
        # scan: the new processes first, then the unscanned ones in turn, within the budget
        new = [p.pid for p in procs if p.pid not in self._fds and p.pid not in self._none
               and p.pid not in self._denied]
        if not self._queue:
            self._queue = [pid for pid in self._none if self._rounds % self.rescan_every == 0]
        todo = new + [pid for pid in self._queue if pid in keys and pid not in new]
        self._queue = []
        for i, pid in enumerate(todo):
            if self.clock() >= deadline:
                self._queue = todo[i:]
                break
            if pid not in keys:
                continue
            if pid in (1, 2):
                self._none[pid] = keys[pid]
                continue
            fds = self._scan(pid)
            if fds is None:
                self._denied[pid] = keys[pid]
            elif fds:
                self._fds[pid] = (keys[pid], fds)
                self._none.pop(pid, None)
            else:
                self._none[pid] = keys[pid]
        # read the known DRM fds and turn them into rates
        t = self.now()
        dt = t - self._prev_t if self._prev_t else 0.0
        self._prev_t = t
        cur: dict[tuple[int, str], dict] = {}
        for pid, (_key, fds) in list(self._fds.items()):
            eng = self._engines(pid, fds)
            if not eng:
                del self._fds[pid]
                continue
            for pdev, e in eng.items():
                cur[(pid, pdev)] = e
        per_pid: dict[int, float] = {}
        gpu_engines: dict[str, dict[str, float]] = {}   # pdev -> engine -> summed delta (as a %)
        if dt > 0:
            for (pid, pdev), e in cur.items():
                prev = self._prev.get((pid, pdev))
                if prev is None:
                    continue
                best = 0.0
                for n, (v, tot) in e.items():
                    if n not in prev:
                        continue
                    v0, t0 = prev[n]
                    if tot is not None and t0 is not None:
                        pct = (v - v0) / (tot - t0) * 100.0 if tot > t0 else 0.0
                    else:
                        pct = (v - v0) / (dt * 1e9) * 100.0
                    pct = max(0.0, pct)
                    best = max(best, _clamp(pct))
                    g = gpu_engines.setdefault(pdev, {})
                    g[n] = g.get(n, 0.0) + pct
                per_pid[pid] = per_pid.get(pid, 0.0) + best
        self._prev = cur
        pdevs = {pdev for _pid, pdev in cur}
        # per GPU
        gpus: list[Gpu] = []
        for c in self.cards:
            util = used = total = None
            if c.vendor == "nvidia" and self.nvml is not None:
                g = self.nvml.gpu(c.slot)
                if g is not None:
                    gpus.append(g)
                    for pid, v in self.nvml.per_pid(c.slot).items():
                        per_pid[pid] = per_pid.get(pid, 0.0) + v
                continue
            if c.has_busy:
                v = self._int_file(os.path.join(c.dir, "gpu_busy_percent"))
                util = float(v) if v is not None else None
            if c.has_vram:
                used = self._int_file(os.path.join(c.dir, "mem_info_vram_used"))
                total = self._int_file(os.path.join(c.dir, "mem_info_vram_total"))
            if util is None and dt > 0:     # Intel and the rest: what the clients' engines say
                eng = gpu_engines.get(c.slot) or (
                    gpu_engines.get("") if len(self.cards) == 1 else None)
                if eng is not None:
                    util = _clamp(max(eng.values()))
                elif (c.slot in pdevs or (len(self.cards) == 1 and "" in pdevs)
                      or c.slot in self._known):
                    util = 0.0                 # readable clients none busy, or none left: idle
                if util is not None:
                    self._known.add(c.slot)    # seen once: an idle GPU stays on the meter
            if util is None and used is None:
                continue                       # nothing known: show nothing
            gpus.append(Gpu(c.name, c.vendor, util, used, total))
        # a process we scanned and that has no DRM fd uses no GPU; one we could not read: unknown
        for pid in self._none:
            per_pid.setdefault(pid, 0.0)
        for pid in self._fds:
            per_pid.setdefault(pid, 0.0)
        return gpus, per_pid

    def close(self) -> None:
        if self.nvml is not None:
            self.nvml.close()


# =============================================================================================
# macOS
# =============================================================================================
class MacGpu:
    """IOKit's IOAccelerator PerformanceStatistics through ctypes; no per-process data."""

    default = None
    _UTF8 = 0x08000100

    def __init__(self):
        if sys.platform != "darwin":
            raise OSError("IOKit is macOS only")
        self.io = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        self.cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        io, cf = self.io, self.cf
        vp = ctypes.c_void_p
        io.IOServiceMatching.argtypes, io.IOServiceMatching.restype = [ctypes.c_char_p], vp
        io.IOServiceGetMatchingServices.argtypes = [ctypes.c_uint, vp, ctypes.POINTER(ctypes.c_uint)]
        io.IOServiceGetMatchingServices.restype = ctypes.c_int
        io.IOIteratorNext.argtypes, io.IOIteratorNext.restype = [ctypes.c_uint], ctypes.c_uint
        io.IOObjectRelease.argtypes = [ctypes.c_uint]
        io.IORegistryEntryCreateCFProperties.argtypes = [ctypes.c_uint, ctypes.POINTER(vp), vp,
                                                         ctypes.c_uint]
        io.IORegistryEntryCreateCFProperties.restype = ctypes.c_int
        io.IORegistryEntryCreateCFProperty.argtypes = [ctypes.c_uint, vp, vp, ctypes.c_uint]
        io.IORegistryEntryCreateCFProperty.restype = vp
        cf.CFStringCreateWithCString.argtypes = [vp, ctypes.c_char_p, ctypes.c_uint]
        cf.CFStringCreateWithCString.restype = vp
        cf.CFDictionaryGetValue.argtypes, cf.CFDictionaryGetValue.restype = [vp, vp], vp
        cf.CFGetTypeID.argtypes, cf.CFGetTypeID.restype = [vp], ctypes.c_ulong
        for n in ("CFNumberGetTypeID", "CFStringGetTypeID", "CFDictionaryGetTypeID",
                  "CFDataGetTypeID"):
            getattr(cf, n).restype = ctypes.c_ulong
        cf.CFNumberGetValue.argtypes = [vp, ctypes.c_int, vp]
        cf.CFNumberGetValue.restype = ctypes.c_ubyte
        cf.CFStringGetCString.argtypes = [vp, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint]
        cf.CFStringGetCString.restype = ctypes.c_ubyte
        cf.CFDataGetLength.argtypes, cf.CFDataGetLength.restype = [vp], ctypes.c_long
        cf.CFDataGetBytePtr.argtypes, cf.CFDataGetBytePtr.restype = [vp], vp
        cf.CFRelease.argtypes = [vp]
        self._keys: dict[str, int] = {}
        self._t_num, self._t_str = cf.CFNumberGetTypeID(), cf.CFStringGetTypeID()
        self._t_dict, self._t_data = cf.CFDictionaryGetTypeID(), cf.CFDataGetTypeID()
        self._entries: list[tuple[int, str, str]] | None = None
        if not self.read([])[0]:
            self.close()
            raise OSError("no IOAccelerator with statistics")

    def _key(self, s: str):
        k = self._keys.get(s)
        if k is None:   # kept for the life of the reader (a few CFStrings)
            k = self._keys[s] = self.cf.CFStringCreateWithCString(None, s.encode(), self._UTF8)
        return k

    def _value(self, d, key: str):
        cf = self.cf
        v = cf.CFDictionaryGetValue(d, self._key(key))
        if not v:
            return None
        t = cf.CFGetTypeID(v)
        if t == self._t_num:
            i = ctypes.c_longlong()
            if cf.CFNumberGetValue(v, 4, ctypes.byref(i)):    # kCFNumberSInt64Type
                return int(i.value)
            f = ctypes.c_double()
            if cf.CFNumberGetValue(v, 13, ctypes.byref(f)):   # kCFNumberDoubleType
                return float(f.value)
        elif t == self._t_str:
            b = ctypes.create_string_buffer(256)
            if cf.CFStringGetCString(v, b, len(b), self._UTF8):
                return b.value.decode("utf-8", "replace")
        elif t == self._t_data:
            n = cf.CFDataGetLength(v)
            return ctypes.string_at(cf.CFDataGetBytePtr(v), n).split(b"\0")[0].decode("utf-8",
                                                                                     "replace")
        elif t == self._t_dict:
            return v
        return None

    def _find(self) -> list[tuple[int, str, str]]:
        """The accelerators: (registry entry, name, vendor). The entries are kept (retained) for
        the reader's life, so a refresh asks each for its one property, not a copy of them all
        (the whole property table is 43 KB and cost 7 ms on an M5)."""
        io, cf = self.io, self.cf
        it = ctypes.c_uint()
        match = io.IOServiceMatching(b"IOAccelerator")       # consumed by the call below
        if not match or io.IOServiceGetMatchingServices(0, match, ctypes.byref(it)) != 0:
            return []
        found = []
        try:
            while True:
                entry = io.IOIteratorNext(it.value)
                if not entry:
                    break
                props = ctypes.c_void_p()
                if io.IORegistryEntryCreateCFProperties(entry, ctypes.byref(props), None, 0) == 0 \
                        and props:
                    try:
                        name = str(self._value(props, "model") or self._value(props, "IOClass")
                                   or "GPU")
                    finally:
                        cf.CFRelease(props)
                    low = name.lower()
                    vendor = ("apple" if low.startswith("apple") or "agx" in low else
                              "nvidia" if "nvidia" in low or "geforce" in low else
                              "amd" if "amd" in low or "radeon" in low else
                              "intel" if "intel" in low else "other")
                    found.append((entry, name, vendor))
                else:
                    io.IOObjectRelease(entry)
        finally:
            io.IOObjectRelease(it.value)
        return found

    def read(self, procs: list[Proc]) -> tuple[list[Gpu], dict[int, float]]:
        io, cf = self.io, self.cf
        if self._entries is None:
            self._entries = self._find()
        gpus: list[Gpu] = []
        for entry, name, vendor in self._entries:
            stats = io.IORegistryEntryCreateCFProperty(entry, self._key("PerformanceStatistics"),
                                                       None, 0)
            if not stats:
                continue
            try:
                util = self._value(stats, "Device Utilization %")
                used = self._value(stats, "In use system memory")
                total = None
                vu, vf = self._value(stats, "vramUsedBytes"), self._value(stats, "vramFreeBytes")
                if vu is not None and vf is not None:
                    used, total = vu, vu + vf
            finally:
                cf.CFRelease(stats)
            if util is None and used is None:
                continue
            gpus.append(Gpu(name, vendor, None if util is None else float(util),
                            None if used is None else int(used), total))
        return gpus, {}

    def close(self) -> None:
        for entry, _n, _v in self._entries or []:
            self.io.IOObjectRelease(entry)
        self._entries = []
