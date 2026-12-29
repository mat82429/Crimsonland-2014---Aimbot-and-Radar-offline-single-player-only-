"""Interactive mini-Cheat-Engine CLI (Phase 2b player/entity hunting).

Usage (game running, in a real game -- not a menu):

    py scanner.py
    py scanner.py --min -5000 --max 5000 --module prog.dll --show 30

Flow:
  1. Attaches to Crimsonland.exe (winmem.Process), enumerates committed
     writable regions only, scans them for float32 values in [min, max]
     (numpy vectorised, chunked reads).
  2. Prints candidates: address, module + RVA (for Crimsonland.exe /
     prog.dll, or "heap/unknown"), value, and the 64-byte hex/float dump
     around the hit.
  3. On Enter, pick a filter: ``i`` increased, ``d`` decreased,
     ``u`` unchanged, ``c`` changed (``q`` quits, ``r`` rescans from
     scratch).  Re-reads only the surviving candidates, so each filter
     is fast.  ``dump <index>`` re-dumps candidate N (0-based, from the
     last printed list).
  4. The game keeps moving while you type -- that is the point.  A
     player x should survive ``u`` while standing still and ``c`` while
     walking; an enemy x changes almost always.  Look for two float32
     neighbours (x and y) a few bytes apart, then check the neighbouring
     dwords for hp / variant-index / flags with the dump.

Only writable committed pages are scanned:
PAGE_READWRITE / PAGE_WRITECOPY / PAGE_EXECUTE_READWRITE (plus the
PAGE_GUARD flag is honoured separately).  Read-only pages
(PAGE_READONLY / PAGE_EXECUTE_READ, e.g. xinput1_3.dll +0x0) are
skipped -- game state lives in writable RAM, and scanning .text /
.rdata only floods the list with code-as-float constants.
--max-results is a storage cap (default 5_000_000); --show is
separate (default 30).  --exclude-zero (default ON) drops
abs(v) < 0.01 and non-finite/subnormal values so zero padding
never floods the list.  --module <name> restricts the scan to one
module's base..base+size range.  Regions larger than --region-cap
(default 64 MiB) are skipped; reading is chunked so a bad region
costs one failed read, not a crash.  All scanning is float32-only
for now (the X/Y fields are float32 in every other 10tons data file
and in the quest format); add int32 mode later if the dump shows an
integer variant index next to the floats.

Exit codes: 0 ok, 2 game not found / could not attach, 3 no candidates.
"""

from __future__ import annotations

import argparse
import struct
import sys
import time

import numpy as np

from config import PROCESS_NAME, MODULE_NAMES
import winmem

CHUNK = 1 << 20  # 1 MiB read chunks

WRITABLE_PROTECTS = frozenset({
    winmem.PAGE_READWRITE, winmem.PAGE_WRITECOPY, winmem.PAGE_EXECUTE_READWRITE,
})

def _writable(region) -> bool:
    """Committed, writable page only (see module docstring)."""
    _base, _size, protect, state, _type = region
    if state != winmem.MEM_COMMIT:
        return False
    if protect & winmem.PAGE_GUARD or protect & winmem.PAGE_NOACCESS:
        return False
    # Base protect is the low byte; PAGE_GUARD (0x100) may be set on top.
    return (protect & 0xFF) in WRITABLE_PROTECTS

def initial_scan(proc: winmem.Process, lo: float, hi: float,
                 max_results: int, region_cap: int,
                 exclude_zero: bool = True, module: str | None = None,
                 modules: dict[str, tuple[int, int]] | None = None) -> dict[int, float]:
    """addr -> value for every float32 in [lo, hi] in writable regions.

    Only addresses < 0x100000000 are walked when the target is a
    32-bit WoW64 process (``Process.query_regions`` caps itself), so
    a Crimsonland.exe / prog.dll scan never touches the empty upper
    4 GiB of a 64-bit address space.  ``max_results`` is a storage
    cap only (the walk runs to completion unless it is reached);
    printing is controlled separately by --show.  With ``module``
    set, only regions overlapping that module's range are scanned.
    """
    mod_range = None
    if module:
        info = (modules or {}).get(module.lower())
        if info:
            mod_range = (info[0], info[0] + info[1])
    hits: dict[int, float] = {}
    for base, size, protect, state, rtype in proc.query_regions():
        if not _writable((base, size, protect, state, rtype)):
            continue
        if size > region_cap:
            continue
        if mod_range and (base + size <= mod_range[0] or base >= mod_range[1]):
            continue
        off = 0
        while off < size:
            want = min(CHUNK, size - off)
            data = proc.read(base + off, want)
            if data:
                arr = np.frombuffer(data, dtype="<f4")
                # Only aligned float32 slots: arr is aligned if the
                # chunk start is 4-byte aligned.  Chunks start at a
                # region base, which VirtualQueryEx returns aligned.
                mask = np.isfinite(arr) & (arr >= lo) & (arr <= hi)
                if exclude_zero:
                    mask &= np.abs(arr) >= 0.01
                for idx in np.flatnonzero(mask):
                    addr = base + off + int(idx) * 4
                    hits[int(addr)] = float(arr[idx])
            off += want
        if len(hits) >= max_results:
            break
    return dict(sorted(hits.items())[:max_results])

def filter_scan(proc: winmem.Process, candidates: dict[int, float],
                op: str, exclude_zero: bool = True) -> dict[int, float]:
    out: dict[int, float] = {}
    for addr, old in candidates.items():
        new = proc.read_f32(addr)
        if new is None or not np.isfinite(new):
            continue
        if exclude_zero and abs(new) < 0.01:
            continue
        if op == "i" and new > old:
            out[addr] = new
        elif op == "d" and new < old:
            out[addr] = new
        elif op == "u" and new == old:
            out[addr] = new
        elif op == "c" and new != old:
            out[addr] = new
    return out

def show_candidates(candidates: dict[int, float],
                    modules: dict[str, tuple[int, int]], limit: int = 30) -> None:
    print(f"\n{len(candidates)} candidate(s) (showing up to {limit}):")
    for i, (addr, value) in enumerate(list(candidates.items())[:limit]):
        loc = winmem.module_offset(addr, modules)
        where = f"{loc[0]} +0x{loc[1]:X}" if loc else "heap/unknown"
        print(f"  [{i}] 0x{addr:08X}  {where:24s}  {value:12.4f}")
    if len(candidates) > limit:
        print(f"  ... and {len(candidates) - limit} more")

def dump(addr: int, proc: winmem.Process, total: int = 64, before: int = 32) -> None:
    data = proc.read(addr - before, total) if addr >= before else None
    start = addr - before if data else addr
    if not data:
        data = proc.read(addr, total)
    if not data:
        print(f"  dump 0x{addr:08X}: (unreadable)")
        return
    print(f"  dump 0x{start:08X}..0x{start + len(data) - 1:08X} ({len(data)} bytes):")
    for row in range(0, len(data), 16):
        chunk = data[row:row + 16]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        floats = "  ".join(
            f"{struct.unpack('<f', chunk[j:j+4])[0]:9.3f}" if j + 4 <= len(chunk) else ""
            for j in range(0, len(chunk) - 3, 4)
        )
        print(f"    0x{start + row:08X}: {hexs:<47s} | {floats}")

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Crimsonland float32 memory scanner")
    ap.add_argument("--process", default=PROCESS_NAME)
    ap.add_argument("--min", type=float, default=-5000.0, help="float32 lower bound (default -5000)")
    ap.add_argument("--max", type=float, default=5000.0, help="float32 upper bound (default 5000)")
    ap.add_argument("--max-results", type=int, default=5_000_000,
                    help="storage cap for candidates (default 5_000_000)")
    ap.add_argument("--show", type=int, default=30,
                    help="candidates printed per filter step (default 30)")
    ap.add_argument("--exclude-zero", action=argparse.BooleanOptionalAction, default=True,
                    help="skip abs(v) < 0.01 and non-finite/subnormal values (default on)")
    ap.add_argument("--module", default=None,
                    help="only scan one module, e.g. prog.dll (default: all writable regions)")
    ap.add_argument("--region-cap", type=int, default=64 * 1024 * 1024)
    ap.add_argument("--dump", type=int, default=3,
                    help="dump the first N candidates after the initial scan (default 3)")
    args = ap.parse_args(argv)

    pid = winmem.find_pid(args.process)
    if pid is None:
        print(f"{args.process} not running. Start the game first (offline, in a level).")
        return 2
    print(f"attached: {args.process} pid={pid}")
    try:
        proc = winmem.Process(pid)
    except OSError as exc:
        print(f"OpenProcess failed: {exc}")
        return 2

    with proc:
        modules = winmem.list_modules(pid)
        for name in MODULE_NAMES:
            if name.lower() in modules:
                base, size = modules[name.lower()]
                print(f"  module {name}: base=0x{base:08X} size=0x{size:X}")
            else:
                print(f"  module {name}: not loaded yet (menu?)")
        print(f"32-bit target (WoW64): {proc.is_32bit()} -- "
              f"{'only addresses < 0x100000000' if proc.is_32bit() else 'full address space'}")
        if args.module and args.module.lower() not in modules:
            print(f"module {args.module} not loaded (menu?) -- nothing to scan.")
            return 3
        print(f"scanning writable float32 in [{args.min}, {args.max}] "
              f"exclude_zero={args.exclude_zero}" + (f" module={args.module}" if args.module else "") + " ...")
        t0 = time.time()
        candidates = initial_scan(proc, args.min, args.max, args.max_results, args.region_cap,
                                  exclude_zero=args.exclude_zero, module=args.module, modules=modules)
        print(f"initial scan: {len(candidates)} hit(s) in {time.time() - t0:.1f}s")
        if not candidates:
            print("no candidates -- widen --min/--max or check the region cap.")
            return 3
        show_candidates(candidates, modules, limit=args.show)
        for i, addr in enumerate(list(candidates)[: max(0, args.dump)]):
            dump(addr, proc)
        while True:
            try:
                cmd = input(
                    "\nfilter [i]ncreased / [d]ecreased / [u]nchanged / [c]hanged "
                    "/ [r]escan / dump <idx> / [q]uit: "
                ).strip().lower()
            except EOFError:
                return 0
            if cmd == "q":
                return 0
            if cmd == "r":
                candidates = initial_scan(proc, args.min, args.max, args.max_results, args.region_cap,
                                          exclude_zero=args.exclude_zero, module=args.module, modules=modules)
                show_candidates(candidates, modules, limit=args.show)
                continue
            if cmd.startswith("dump"):
                parts = cmd.split()
                if len(parts) == 2 and parts[1].isdigit():
                    idx = int(parts[1])
                    keys = list(candidates)
                    if 0 <= idx < len(keys):
                        dump(keys[idx], proc)
                else:
                    print("usage: dump <index>")
                continue
            if cmd in ("i", "d", "u", "c"):
                before_n = len(candidates)
                candidates = filter_scan(proc, candidates, cmd, exclude_zero=args.exclude_zero)
                print(f"{cmd}: {before_n} -> {len(candidates)} candidate(s)")
                if candidates:
                    show_candidates(candidates, modules, limit=args.show)
                else:
                    print("none left. Try r to rescan.")
                continue
            print("unknown command -- i/d/u/c/r/dump <idx>/q")

if __name__ == "__main__":
    raise SystemExit(main())