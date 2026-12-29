#!/usr/bin/env python3
"""Phase 2h: find what marks a creature slot as belonging to THIS game.

Strictly read-only: the game is never written to.  Takes two snapshots
of the 120-slot creature array (prog.dll +0x161160, stride 0x10C),
classifies every slot passing the current alive filter
(+0x10 == 1, +0x24 == 1, +0x2C >= 15.5, +0x5C > 0) into

    MOVING      -- moved > 0.5 world units between snapshots (real enemy)
    NEST        -- (flags & 4) and damage <= 0.01 (real stationary nest)
    STALE_GHOST -- passes the filter, not a nest, and did not move

then tests two hypotheses for why STALE_GHOST slots survive a
mode/level reset:

  (a) a global creature_count / active_count / high_water int32 in
      .data, so only 0..count-1 is iterated: report the max index of
      MOVING+NEST vs min/max index of STALE_GHOST, and scan
      +0x15F000..+0x161160 and +0x168F00..+0x16A000 for int32 values
      within +/-5 of len(MOVING)+len(NEST), flagging which of those
      changed between snapshots (a spawn/death should bump a count).
  (b) a per-slot field/byte the ghosts did not clear: every 4-byte
      offset (0x00..0x108) and every single byte compared between
      MOVING and STALE_GHOST -- print offsets/bytes that separate
      100% of MOVING from 100% of STALE_GHOST (disjoint ranges, a
      constant on one side, or a constant byte).

Usage:
    py aimbot/find_stale_filter.py --wait 4
    py aimbot/find_stale_filter.py --wait 4 --gap 0.8
"""

import argparse
import math
import struct
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, "aimbot")

import winmem  # noqa: E402

BASE_RVA = 0x161160
STRIDE = 0x10C
CAPACITY = 120
POS_OFF = 0x30          # pos_x / pos_y
ACTIVE_OFF, ALIVE_OFF = 0x10, 0x24
LIFE_OFF, HP_OFF = 0x2C, 0x5C
DAMAGE_OFF, FLAGS_OFF = 0xA8, 0x108


def _passes_filter(raw: bytes) -> bool:
    try:
        return (
            struct.unpack_from("<i", raw, ACTIVE_OFF)[0] == 1
            and struct.unpack_from("<i", raw, ALIVE_OFF)[0] == 1
            and struct.unpack_from("<f", raw, LIFE_OFF)[0] >= 15.5
            and struct.unpack_from("<f", raw, HP_OFF)[0] > 0.0
        )
    except struct.error:
        return False


def _is_nest(raw: bytes) -> bool:
    try:
        return bool(struct.unpack_from("<i", raw, FLAGS_OFF)[0] & 4) and \
            struct.unpack_from("<f", raw, DAMAGE_OFF)[0] <= 0.01
    except struct.error:
        return False


def _pos(raw: bytes):
    try:
        return struct.unpack_from("<ff", raw, POS_OFF)
    except struct.error:
        return (None, None)


def _read_slots(proc: winmem.Process, base: int) -> list[bytes]:
    slots = []
    for k in range(CAPACITY):
        raw = proc.read(base + BASE_RVA + k * STRIDE, STRIDE)
        slots.append(raw if raw is not None else b"\x00" * STRIDE)
    return slots


def _read_region(proc: winmem.Process, base: int, start_rva: int, size: int) -> bytes:
    raw = proc.read(base + start_rva, size)
    return raw if raw is not None else b"\x00" * size


def _separators(moving: list[bytes], ghosts: list[bytes], step: int, fmt: str):
    """Offsets where `moving` and `ghosts` have disjoint value sets."""
    found = []
    for off in range(0, STRIDE, step):
        try:
            mv = {struct.unpack_from(fmt, r, off)[0] for r in moving}
            gv = {struct.unpack_from(fmt, r, off)[0] for r in ghosts}
        except struct.error:
            continue
        if not mv or not gv:
            continue
        if mv.isdisjoint(gv):
            found.append((off, mv, gv))
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description="Find the stale-slot filter (read-only).")
    ap.add_argument("--process", default="Crimsonland.exe")
    ap.add_argument("--wait", type=float, default=0.0, help="seconds before Snapshot A (click Resume)")
    ap.add_argument("--gap", type=float, default=0.8, help="seconds between snapshots")
    ap.add_argument("--threshold", type=float, default=0.5, help="motion threshold (world units)")
    args = ap.parse_args()

    pid = winmem.find_pid(args.process)
    if not pid:
        print(f"ERROR: {args.process} not found.")
        return 2
    base = winmem.get_module_base(pid, "prog.dll")
    if not base:
        print("ERROR: prog.dll not loaded.")
        return 2
    print(f"pid={pid} prog.dll base=0x{base:X}")

    if args.wait > 0:
        print(f"Waiting {args.wait:.1f} s before Snapshot A -- click Resume now ...")
        time.sleep(args.wait)

    with winmem.Process(pid) as proc:
        print("Snapshot A ...")
        snap_a = _read_slots(proc, base)
        region_a = {
            "low": _read_region(proc, base, 0x15F000, 0x161160 - 0x15F000),
            "high": _read_region(proc, base, 0x168F00, 0x16A000 - 0x168F00),
        }
        print(f"Sleeping {args.gap:.1f} s ...")
        time.sleep(args.gap)
        print("Snapshot B ...")
        snap_b = _read_slots(proc, base)
        region_b = {
            "low": _read_region(proc, base, 0x15F000, 0x161160 - 0x15F000),
            "high": _read_region(proc, base, 0x168F00, 0x16A000 - 0x168F00),
        }

    moving, nests, ghosts = [], [], []
    print("\nSlots passing the current filter:")
    print("  k    class         motion     pos A                     pos B")
    for k in range(CAPACITY):
        if not _passes_filter(snap_a[k]) and not _passes_filter(snap_b[k]):
            continue
        xa, ya = _pos(snap_a[k])
        xb, yb = _pos(snap_b[k])
        motion = math.hypot(xb - xa, yb - ya) if None not in (xa, ya, xb, yb) else float("nan")
        if _is_nest(snap_a[k]) or _is_nest(snap_b[k]):
            cls = "NEST"
            nests.append(k)
        elif motion > args.threshold:
            cls = "MOVING"
            moving.append(k)
        else:
            cls = "STALE_GHOST"
            ghosts.append(k)
        print(f"  {k:3d}  {cls:12s} {motion:9.4f}  ({xa:9.2f},{ya:9.2f})  ({xb:9.2f},{yb:9.2f})")

    print(f"\nMOVING: {len(moving)}  NEST: {len(nests)}  STALE_GHOST: {len(ghosts)}")
    print(f"MOVING slots: {moving}")
    print(f"NEST slots: {nests}")
    print(f"STALE_GHOST slots: {ghosts}")
    real = moving + nests
    if real:
        print(f"(a) max index of MOVING+NEST = {max(real)} (real count = {len(real)})")
    if ghosts:
        print(f"(a) STALE_GHOST index range = {min(ghosts)}..{max(ghosts)}")

    # (a) global count candidates near the real count
    if real:
        target = len(real)
        print(f"\n(a) int32 values within +/-5 of real count {target}:")
        hits = 0
        for name, base_rva in (("low", 0x15F000), ("high", 0x168F00)):
            for off in range(0, len(region_a[name]) - 3, 4):
                va = struct.unpack_from("<i", region_a[name], off)[0]
                if abs(va - target) <= 5:
                    vb = struct.unpack_from("<i", region_b[name], off)[0]
                    hits += 1
                    print(f"  prog.dll +0x{base_rva + off:06X} ({name})  A={va} B={vb}"
                          f"{'  <-- CHANGED' if va != vb else ''}")
        if not hits:
            print("  (none) -- no int32 in the scanned windows is near the real count.")

    # (b) per-slot separators, MOVING vs STALE_GHOST
    if moving and ghosts:
        m_raw = [snap_a[k] for k in moving]
        g_raw = [snap_a[k] for k in ghosts]
        print("\n(b) 4-byte offsets separating 100% MOVING from 100% STALE_GHOST:")
        for off, mv, gv in _separators(m_raw, g_raw, 4, "<i"):
            print(f"  +0x{off:03X} int32   MOVING {sorted(mv)}  GHOST {sorted(gv)}")
        for off, mv, gv in _separators(m_raw, g_raw, 4, "<f"):
            print(f"  +0x{off:03X} float32 MOVING {sorted(round(v, 4) for v in mv)}"
                  f"  GHOST {sorted(round(v, 4) for v in gv)}")
        print("\n(b) single-byte offsets separating 100% MOVING from 100% STALE_GHOST:")
        found = False
        for off in range(STRIDE):
            mv = {r[off] for r in m_raw}
            gv = {r[off] for r in g_raw}
            if mv and gv and mv.isdisjoint(gv):
                found = True
                print(f"  +0x{off:03X} byte  MOVING {sorted(mv)}  GHOST {sorted(gv)}")
        if not found:
            print("  (none)")
    elif not moving or not ghosts:
        print("\n(b) skipped: need both MOVING and STALE_GHOST groups.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())