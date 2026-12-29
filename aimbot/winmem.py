"""Minimal 32-bit process / window / input helpers (ctypes, stdlib only).

Everything is Windows-specific.  The game is a 32-bit PE32 process
(``Crimsonland.exe`` + ``prog.dll``, both ``DYNAMIC_BASE``/ASLR on, see
``phase2-prep.md``), so pointers are 4 bytes and module bases must be
resolved live -- never use the preferred bases from ``config`` directly.

Public API:
    find_pid(name) -> int | None
    get_module_base(pid, name) -> int | None
    get_module_info(pid, name) -> (base, size) | None
    list_modules(pid) -> {lower_name: (base, size)}
    class Process: open / close / query_regions / read / read_f32 / read_i32
    find_window(pid) -> HWND | None
    window_rect(hwnd) -> (left, top, right, bottom) | None
    is_foreground(hwnd) -> bool
    key_down(vk) -> bool, class KeyTracker (edge detection)
    set_cursor_pos(x, y), mouse_move(x, y) (SendInput), get_cursor_pos()
"""

from __future__ import annotations

import ctypes
import struct
from ctypes import POINTER, Structure, byref, sizeof, windll
from ctypes import c_char, c_int, c_long, c_short, c_size_t, c_ushort, c_void_p, c_wchar_p
from ctypes.wintypes import BOOL, DWORD, HANDLE, HINSTANCE, HWND, INT, LPVOID, RECT, UINT

# Python 3.13 has no ULONG_PTR in ctypes.wintypes; a pointer-sized
# unsigned integer is exactly c_size_t on this platform.
ULONG_PTR = c_size_t

user32 = windll.user32
kernel32 = windll.kernel32
gdi32 = windll.gdi32
shcore = windll.shcore if hasattr(windll, "shcore") else None
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
SPI_GETWORKAREA = 0x30

# ---------------------------------------------------------------- constants
PROCESS_ALL_ACCESS = 0x1F0FFF
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
PROCESS_VM_WRITE = 0x0020
PROCESS_VM_OPERATION = 0x0008
MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_FREE = 0x10000
PAGE_NOACCESS = 0x01
PAGE_READONLY = 0x02
PAGE_READWRITE = 0x04
PAGE_WRITECOPY = 0x08
PAGE_EXECUTE = 0x10
PAGE_EXECUTE_READ = 0x20
PAGE_EXECUTE_READWRITE = 0x40
PAGE_EXECUTE_WRITECOPY = 0x80
PAGE_GUARD = 0x100
TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010
INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
SM_CXSCREEN, SM_CYSCREEN = 0, 1
VK_F1, VK_F2, VK_F8 = 0x70, 0x71, 0x77
# Mouse buttons for GetAsyncKeyState hold checking (e.g. RMB-to-aim).
VK_LBUTTON, VK_RBUTTON, VK_MBUTTON = 0x01, 0x02, 0x04
VK_XBUTTON1, VK_XBUTTON2 = 0x05, 0x06  # Thumb Back / Thumb Forward
VK_ESCAPE = 0x1B
ERROR_BAD_LENGTH = 24
ERROR_INVALID_HANDLE = 6
# WoW64: a 32-bit process has addresses < 0x100000000 only, even when
# Python itself is 64-bit.  Scanning / querying above that is wasted
# work (and VirtualQueryEx on a 32-bit handle is defined only there).
ADDRESS_32BIT_MAX = 0x100000000

READABLE_PROTECTS = {
    PAGE_READONLY, PAGE_READWRITE, PAGE_WRITECOPY,
    PAGE_EXECUTE_READ, PAGE_EXECUTE_READWRITE, PAGE_EXECUTE_WRITECOPY,
}

# ---------------------------------------------------------------- structures
class MEMORY_BASIC_INFORMATION(Structure):
    _fields_ = [
        ("BaseAddress", c_void_p),
        ("AllocationBase", c_void_p),
        ("AllocationProtect", DWORD),
        ("RegionSize", c_size_t if False else ULONG_PTR),
        ("State", DWORD),
        ("Protect", DWORD),
        ("Type", DWORD),
    ]

class PROCESSENTRY32(Structure):
    _fields_ = [
        ("dwSize", DWORD), ("cntUsage", DWORD), ("th32ProcessID", DWORD),
        ("th32DefaultHeapID", ULONG_PTR), ("th32ModuleID", DWORD),
        ("cntThreads", DWORD), ("th32ParentProcessID", DWORD),
        ("pcPriClassBase", c_long), ("dwFlags", UINT),
        ("szExeFile", c_char * 260),
    ]

class MODULEENTRY32(Structure):
    _fields_ = [
        ("dwSize", DWORD), ("th32ModuleID", DWORD), ("th32ProcessID", DWORD),
        ("GlblcntUsage", DWORD), ("ProccntUsage", DWORD),
        ("modBaseAddr", LPVOID), ("modBaseSize", DWORD),
        ("hModule", HINSTANCE), ("szModule", c_char * 256),
        ("szExePath", c_char * 260),
    ]

class MOUSEINPUT(Structure):
    _fields_ = [
        ("dx", c_long), ("dy", c_long), ("mouseData", DWORD),
        ("dwFlags", DWORD), ("time", DWORD), ("dwExtraInfo", ULONG_PTR),
    ]

class INPUT_UNION(Structure):
    _fields_ = [("mi", MOUSEINPUT)]

class INPUT(Structure):
    _fields_ = [("type", DWORD), ("union", INPUT_UNION)]

# argtypes (avoid 32/64 surprises on the Python side; all PIDs are int)
kernel32.OpenProcess.restype = HANDLE
kernel32.OpenProcess.argtypes = [DWORD, BOOL, DWORD]
kernel32.CloseHandle.argtypes = [HANDLE]
kernel32.VirtualQueryEx.restype = c_size_t
kernel32.VirtualQueryEx.argtypes = [HANDLE, LPVOID, POINTER(MEMORY_BASIC_INFORMATION), c_size_t]
kernel32.ReadProcessMemory.restype = BOOL
kernel32.ReadProcessMemory.argtypes = [HANDLE, LPVOID, LPVOID, c_size_t, POINTER(c_size_t)]
kernel32.CreateToolhelp32Snapshot.restype = HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [DWORD, DWORD]
# ANSI (not W) variants: the structs below use c_char arrays, so the
# *W entries -- which expect a wchar-sized dwSize -- fail.  Verified:
# Process32FirstW returned 0 / dwSize mismatch, Process32First worked.
kernel32.Process32First.restype = BOOL
kernel32.Process32First.argtypes = [HANDLE, POINTER(PROCESSENTRY32)]
kernel32.Process32Next.restype = BOOL
kernel32.Process32Next.argtypes = [HANDLE, POINTER(PROCESSENTRY32)]
kernel32.Module32First.restype = BOOL
kernel32.Module32First.argtypes = [HANDLE, POINTER(MODULEENTRY32)]
kernel32.Module32Next.restype = BOOL
kernel32.Module32Next.argtypes = [HANDLE, POINTER(MODULEENTRY32)]
user32.FindWindowW.restype = HWND
user32.FindWindowW.argtypes = [c_wchar_p, c_wchar_p]
user32.GetForegroundWindow.restype = HWND
user32.GetWindowThreadProcessId.restype = DWORD
user32.GetWindowThreadProcessId.argtypes = [HWND, POINTER(DWORD)]
kernel32.IsWow64Process.restype = BOOL
kernel32.IsWow64Process.argtypes = [HANDLE, POINTER(BOOL)]
user32.GetClientRect.restype = BOOL
user32.GetClientRect.argtypes = [HWND, POINTER(RECT)]
user32.GetWindowRect.restype = BOOL
user32.GetWindowRect.argtypes = [HWND, POINTER(RECT)]
user32.ClientToScreen.restype = BOOL
user32.GetAsyncKeyState.restype = c_short
user32.GetAsyncKeyState.argtypes = [c_int]
user32.SendInput.restype = UINT
user32.SendInput.argtypes = [UINT, POINTER(INPUT), c_int]
user32.SetCursorPos.restype = BOOL
user32.SetCursorPos.argtypes = [c_int, c_int]
user32.GetCursorPos.restype = BOOL
user32.GetSystemMetrics.restype = c_int
user32.GetSystemMetrics.argtypes = [c_int]
user32.EnumWindows.restype = BOOL
user32.EnumWindows.argtypes = [ctypes.c_void_p, LPVOID]

class POINT(Structure):
    _fields_ = [("x", c_long), ("y", c_long)]

# POINT-dependent prototypes, set after POINT exists.
user32.ClientToScreen.argtypes = [HWND, POINTER(POINT)]
user32.GetCursorPos.argtypes = [POINTER(POINT)]

# ---------------------------------------------------------------- processes
def find_pid(name: str) -> int | None:
    """PID of the first process whose exe name matches (case-insensitive)."""
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == HANDLE(-1).value:
        return None
    try:
        entry = PROCESSENTRY32(); entry.dwSize = sizeof(entry)
        ok = kernel32.Process32First(snap, byref(entry))
        while ok:
            if entry.szExeFile.decode(errors="replace").lower() == name.lower():
                return int(entry.th32ProcessID)
            ok = kernel32.Process32Next(snap, byref(entry))
        return None
    finally:
        kernel32.CloseHandle(snap)

def is_wow64_process(pid: int) -> bool:
    """True when ``pid`` is a 32-bit process running under WoW64.

    A 64-bit Python process sees the same PID; IsWow64Process reports
    the *target's* flavour.  On failure (very old Windows) fall back
    to False -- the 32-bit cap is then only applied explicitly.
    """
    handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        ctypes.set_last_error(0)
        wow64 = BOOL(False)
        ok = kernel32.IsWow64Process(handle, byref(wow64))
        return bool(ok and wow64.value)
    finally:
        kernel32.CloseHandle(handle)

def is_32bit_process(pid: int) -> bool:
    """True for WoW64 / 32-bit targets; False for native 64-bit ones.

    Falls back to a module-base check when IsWow64Process is
    unavailable: every module of a 32-bit process sits below
    ``ADDRESS_32BIT_MAX`` (0x100000000).
    """
    try:
        if is_wow64_process(pid):
            return True
    except Exception:
        pass
    modules = list_modules(pid)
    return bool(modules) and all(base < ADDRESS_32BIT_MAX for base, _size in modules.values())

def list_modules(pid: int, retries: int = 5, retry_delay: float = 0.1) -> dict[str, tuple[int, int]]:
    """{module_name_lower: (base_address, size)} for a live process.

    Uses ``TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32`` (0x08 | 0x10) so
    both 32-bit (WoW64) and 64-bit targets are enumerated from a
    64-bit Python process -- the SNAPMODULE32 bit is what makes the
    32-bit Crimsonland.exe / prog.dll appear at all.  Retries briefly
    on ``ERROR_BAD_LENGTH`` (24): the snapshot handle can be
    INVALID_HANDLE_VALUE with that error while the target's module
    list is still being built right after OpenProcess / at load time.
    """
    import time as _time

    snap = None
    for attempt in range(max(1, retries)):
        ctypes.set_last_error(0)
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
        if snap and snap != HANDLE(-1).value:
            break
        if ctypes.get_last_error() != ERROR_BAD_LENGTH or attempt + 1 >= max(1, retries):
            break
        snap = None
        _time.sleep(retry_delay)
    if not snap or snap == HANDLE(-1).value:
        return {}
    out: dict[str, tuple[int, int]] = {}
    try:
        entry = MODULEENTRY32(); entry.dwSize = sizeof(entry)
        ctypes.set_last_error(0)
        ok = kernel32.Module32First(snap, byref(entry))
        # Module32First can also surface ERROR_BAD_LENGTH on a fresh
        # snapshot; retry the whole snapshot once in that case.
        if not ok and ctypes.get_last_error() == ERROR_BAD_LENGTH:
            kernel32.CloseHandle(snap)
            snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
            if not snap or snap == HANDLE(-1).value:
                return {}
            entry.dwSize = sizeof(entry)
            ok = kernel32.Module32First(snap, byref(entry))
        while ok:
            name = entry.szModule.decode(errors="replace")
            if name:
                out[name.lower()] = (int(entry.modBaseAddr or 0), int(entry.modBaseSize or 0))
            ok = kernel32.Module32Next(snap, byref(entry))
        return out
    finally:
        kernel32.CloseHandle(snap)

def get_module_base(pid: int, name: str) -> int | None:
    info = get_module_info(pid, name)
    return info[0] if info else None

def get_module_info(pid: int, name: str) -> tuple[int, int] | None:
    return list_modules(pid).get(name.lower())

def module_offset(addr: int, modules: dict[str, tuple[int, int]]) -> tuple[str, int] | None:
    """(module_name, rva) if addr lies inside a known module, else None."""
    for name, (base, size) in modules.items():
        if base and base <= addr < base + size:
            return name, addr - base
    return None

class Process:
    """OpenProcess + VirtualQueryEx + ReadProcessMemory wrapper."""

    def __init__(self, pid: int, access: int = PROCESS_QUERY_INFORMATION | PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_VM_OPERATION):
        self.pid = pid
        self.handle = kernel32.OpenProcess(access, False, pid)
        if not self.handle:
            raise OSError(f"OpenProcess({pid}) failed: {ctypes.get_last_error()}")

    @classmethod
    def attach(cls, name: str) -> "Process":
        pid = find_pid(name)
        if pid is None:
            raise FileNotFoundError(f"process not found: {name}")
        return cls(pid)

    def close(self) -> None:
        if getattr(self, "handle", None):
            kernel32.CloseHandle(self.handle)
            self.handle = None

    def __enter__(self): return self
    def __exit__(self, *exc): self.close()

    def is_32bit(self) -> bool:
        return is_32bit_process(self.pid)

    def query_regions(self, max_address: int | None = None):
        """Yield (base, size, protect, state, type) for every region.

        ``max_address`` defaults to 0x100000000 for a 32-bit (WoW64)
        target and to the full 64-bit space otherwise.  Capping a
        32-bit scan at 0x100000000 skips the empty upper half of the
        address space, which is what makes scanner.py fast against
        Crimsonland.exe / prog.dll.  Pass an explicit value to
        override (e.g. ``query_regions(max_address=0x100000000)``
        while testing against a 64-bit process).
        """
        if max_address is None:
            max_address = ADDRESS_32BIT_MAX if self.is_32bit() else 1 << 64
        addr = 0
        mbi = MEMORY_BASIC_INFORMATION()
        while addr < max_address:
            n = kernel32.VirtualQueryEx(self.handle, ctypes.c_void_p(addr), byref(mbi), sizeof(mbi))
            if not n:
                return
            base = int(mbi.BaseAddress or 0)
            size = int(mbi.RegionSize or 0)
            if size == 0 or base >= max_address:
                return
            yield base, min(size, max_address - base), int(mbi.Protect), int(mbi.State), int(mbi.Type)
            addr = base + size
            if addr <= base:  # wrapped around / hit end of address space
                return

    def read_bulk(self, addr: int, size: int) -> bytes | None:
        """One ReadProcessMemory call for ``size`` bytes (the pool slice)."""
        return self.read(addr, size)

    def read_u8(self, addr: int) -> int | None:
        data = self.read(addr, 1)
        return data[0] if data and len(data) == 1 else None

    def read(self, addr: int, size: int) -> bytes | None:
        # Guard against a 32-bit target being queried above its space;
        # VirtualQueryEx / ReadProcessMemory take the address as a
        # ULONG_PTR, so a 64-bit Python int is passed through cleanly
        # either way -- the cap only saves the walk above.
        if addr < 0 or size <= 0:
            return None
        buf = ctypes.create_string_buffer(size)
        read = c_size_t(0)
        ok = kernel32.ReadProcessMemory(self.handle, ctypes.c_void_p(addr), buf, size, byref(read))
        if not ok or read.value == 0:
            return None
        return buf.raw[: read.value]

    def read_f32(self, addr: int) -> float | None:
        data = self.read(addr, 4)
        return struct.unpack("<f", data)[0] if data and len(data) == 4 else None

    def read_i32(self, addr: int) -> int | None:
        data = self.read(addr, 4)
        return struct.unpack("<i", data)[0] if data and len(data) == 4 else None

    def read_u32(self, addr: int) -> int | None:
        data = self.read(addr, 4)
        return struct.unpack("<I", data)[0] if data and len(data) == 4 else None

    def read_f32_pair(self, x_addr: int, y_addr: int) -> tuple[float, float] | None:
        x, y = self.read_f32(x_addr), self.read_f32(y_addr)
        return (x, y) if x is not None and y is not None else None

    def dump(self, addr: int, total: int = 64, before: int = 32) -> bytes | None:
        """``total`` bytes centred-ish on addr (``before`` bytes precede it).

        Falls back to a forward-only read if the leading bytes straddle
        a guard page.
        """
        if addr >= before:
            data = self.read(addr - before, total)
            if data:
                return data
        return self.read(addr, total)

# ---------------------------------------------------------------- windows
def _enum_windows_for_pid(pid: int):
    found: list[int] = []

    @ctypes.WINFUNCTYPE(BOOL, HWND, LPVOID)
    def callback(hwnd, _lparam):
        proc_id = DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, byref(proc_id))
        if proc_id.value == pid and user32.IsWindowVisible(hwnd):
            found.append(int(hwnd))
        return True

    user32.EnumWindows(callback, 0)
    return found

def find_window(pid: int) -> int | None:
    """Best visible window for ``pid`` (largest client rect wins)."""
    best, best_area = None, -1
    for hwnd in _enum_windows_for_pid(pid):
        rect = window_rect(hwnd)
        if rect:
            area = max(0, rect[2] - rect[0]) * max(0, rect[3] - rect[1])
            if area > best_area:
                best, best_area = hwnd, area
    return best

def window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = RECT()
    if not user32.GetWindowRect(hwnd, byref(rect)):
        return None
    return rect.left, rect.top, rect.right, rect.bottom

def client_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = RECT()
    if not user32.GetClientRect(hwnd, byref(rect)):
        return None
    return rect.left, rect.top, rect.right, rect.bottom

def client_origin_screen(hwnd: int) -> tuple[int, int] | None:
    """Screen coordinates of the client-area origin (for cursor mapping)."""
    pt = POINT(0, 0)
    if not user32.ClientToScreen(hwnd, byref(pt)):
        return None
    return pt.x, pt.y

def get_foreground_window() -> int:
    return int(user32.GetForegroundWindow() or 0)

def is_foreground(hwnd: int) -> bool:
    return bool(hwnd) and get_foreground_window() == int(hwnd)

# ---------------------------------------------------------------- keys / mouse
def key_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)

def first_key_down(vks) -> int | None:
    """First VK in ``vks`` currently down, or None (custom-bind scan)."""
    for vk in vks:
        if key_down(vk):
            return int(vk)
    return None

def cached_module_base(cache: dict, pid: int, name: str) -> int | None:
    """get_module_base() through a {pid: {name: base}} cache dict.

    Cached until the pid changes; a fresh Toolhelp snapshot is only
    taken on a cache miss.  Invalidate by clearing ``cache``.
    """
    entry = cache.get(pid)
    if entry and name.lower() in entry:
        return entry[name.lower()]
    base = get_module_base(pid, name)
    if base is not None:
        cache.setdefault(pid, {})[name.lower()] = base
    return base

class KeyTracker:
    """Edge detection on top of GetAsyncKeyState (poll in the main loop)."""

    def __init__(self, *vks: int):
        self._prev = {vk: False for vk in vks}

    def pressed(self, vk: int) -> bool:
        now = key_down(vk)
        edge = now and not self._prev.get(vk, False)
        self._prev[vk] = now
        return edge

    def poll(self, vk: int) -> bool:
        return self.pressed(vk)

def set_process_dpi_aware() -> bool:
    """Make Win32 physical pixels match Tk window positioning 1:1.

    Call once, before any tk.Tk()/Toplevel is created.  shcore's
    SetProcessDpiAwareness(1) (PROCESS_SYSTEM_DPI_AWARE) is preferred;
    SetProcessDPIAware() is the fallback.  Without this, GetClientRect
    / ClientToScreen and Tk geometry disagree on scaled displays and
    the top-right radar lands past the right/top edges.
    """
    try:
        if shcore is not None:
            shcore.SetProcessDpiAwareness.restype = c_int
            shcore.SetProcessDpiAwareness.argtypes = [c_int]
            if shcore.SetProcessDpiAwareness(1) == 0:
                return True
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware.restype = BOOL
        user32.SetProcessDPIAware.argtypes = []
        return bool(user32.SetProcessDPIAware())
    except Exception:
        return False

def work_area() -> tuple[int, int, int, int]:
    """Visible work area (left, top, right, bottom), physical pixels."""
    rect = RECT()
    try:
        user32.SystemParametersInfoW.restype = BOOL
        user32.SystemParametersInfoW.argtypes = [UINT, UINT, LPVOID, UINT]
        if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        pass
    w, h = _screen_size()
    return 0, 0, w, h

def clamp_to_rect(x: int, y: int, w: int, h: int,
                  bounds: tuple[int, int, int, int], pad: int = 8) -> tuple[int, int]:
    """Clamp (x, y) so a w x h window stays inside bounds, pad px in.

    Guarantees bounds[0] <= x <= bounds[2] - w and the same for y
    (falling back to the bounds edge when the window is larger than
    the bounds, or when pad leaves no room).
    """
    left, top, right, bottom = bounds
    lo_x, hi_x = left + pad, right - w - pad
    lo_y, hi_y = top + pad, bottom - h - pad
    if lo_x > hi_x:
        lo_x, hi_x = left, max(left, right - w)
    if lo_y > hi_y:
        lo_y, hi_y = top, max(top, bottom - h)
    return max(lo_x, min(int(x), hi_x)), max(lo_y, min(int(y), hi_y))

def _screen_size() -> tuple[int, int]:
    return user32.GetSystemMetrics(SM_CXSCREEN), user32.GetSystemMetrics(SM_CYSCREEN)

def set_cursor_pos(x: int, y: int) -> bool:
    return bool(user32.SetCursorPos(int(x), int(y)))

def mouse_move(x: int, y: int) -> bool:
    """Absolute SendInput move (0..65535 normalised to the real screen)."""
    w, h = _screen_size()
    if not w or not h:
        return set_cursor_pos(x, y)
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.union.mi.dx = int(max(0, min(65535, round(x * 65535 / max(1, w - 1)))))
    inp.union.mi.dy = int(max(0, min(65535, round(y * 65535 / max(1, h - 1)))))
    inp.union.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE
    inp.union.mi.time = 0
    inp.union.mi.dwExtraInfo = ULONG_PTR(0).value
    return bool(user32.SendInput(1, byref(inp), sizeof(inp)))

def mouse_button(down: bool, left: bool = True) -> bool:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.union.mi.dwFlags = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
    return bool(user32.SendInput(1, byref(inp), sizeof(inp)))

def get_cursor_pos() -> tuple[int, int] | None:
    pt = POINT()
    if not user32.GetCursorPos(byref(pt)):
        return None
    return pt.x, pt.y