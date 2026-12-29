"""Find the TRUE alive / hp / type fields of the 0x10C creature struct.

    py diff_alive.py            # snapshot A, 0.8 s, snapshot B
    py diff_alive.py --wait 3   # 3 s to click Resume first, then A, 0.8 s, B

Read-only: attaches to Crimsonland.exe, reads all 120 slots at
``prog.dll +0x161160`` (stride 0x10C), waits ``--gap`` seconds while
the game is unpaused, reads them again, and splits slots by motion:

  MOVING  hypot(dx, dy) > 0.5  -- 100% real alive enemies
  STATIC  hypot(dx, dy) <= 0.5 -- corpses / stale demo slots / inactive

Then compares every 4-byte offset (0x00..0x108) int32 / uint8 /
float32 between the two groups and reports:

  * counts of MOVING vs STATIC slots;
  * offsets that cleanly separate 100% of MOVING from 100% of STATIC
    (the true ``alive`` / ``state`` field candidates);
  * offsets that changed on MOVING slots (timers, animation, hp, vel);
  * a full value summary over MOVING slots only (what regular
    early-Survival bugs share: type / variant / flags / hp).

Nothing is written to the game.  Run it in a fresh Survival round
(5-15 real bugs walking, no nests yet) for the cleanest signal.
"""

from __future__ import annotations

import argparse
import collections
import math
import struct
import time

import winmem

BASE_RVA, STRIDE, CAPACITY = 0x161160, 0x10C, 120
POS_OFF = 0x30  # pos_x / pos_y (verified Phase 2c)

def _snapshot(proc, base):
    slots = []
    for k in range(CAPACITY):
        data = proc.read(base + BASE_RVA + k * STRIDE, STRIDE)
        slots.append(data if data is not None and len(data) >= STRIDE else None)
    return slots

def _f32(data, off):
    return struct.unpack_from("<f", data, off)[0]

def _i32(data, off):
    return struct.unpack_from("<i", data, off)[0]

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="2-snapshot motion diff for the creature struct")
    ap.add_argument("--process", default="Crimsonland.exe")
    ap.add_argument("--wait", type=float, default=0.0,
                    help="seconds before Snapshot A (time to click Resume)")
    ap.add_argument("--gap", type=float, default=0.8,
                    help="seconds between Snapshot A and B (default 0.8)")
    ap.add_argument("--threshold", type=float, default=0.5,
                    help="hypot(dx, dy) > this counts as MOVING (default 0.5)")
    args = ap.parse_args(argv)
    pid = winmem.find_pid(args.process)
    if pid is None:
        print(f"{args.process} not running. Start the game first (offline, in a level).")
        return 2
    base = winmem.get_module_base(pid, "prog.dll")
    if base is None:
        print("prog.dll not loaded yet (menu?).")
        return 2
    print(f"attached: {args.process} pid={pid} prog.dll base=0x{base:X} "
          f"array +0x{BASE_RVA:X} x {CAPACITY} slots, stride 0x{STRIDE:X}")
    if args.wait:
        print(f"waiting {args.wait:.1f}s -- click Resume / unpause now ...", flush=True)
        time.sleep(args.wait)
    with winmem.Process(pid) as proc:
        print("Snapshot A ...", flush=True)
        a = _snapshot(proc, base)
        time.sleep(args.gap)
        print(f"Snapshot B ({args.gap:.1f}s later) ...", flush=True)
        b = _snapshot(proc, base)
    moving, static = [], []
    for k in range(CAPACITY):
        if a[k] is None or b[k] is None:
            continue
        dx = _f32(b[k], POS_OFF) - _f32(a[k], POS_OFF)
        dy = _f32(b[k], POS_OFF + 4) - _f32(a[k], POS_OFF + 4)
        (moving if math.hypot(dx, dy) > args.threshold else static).append(k)
    print(f"\nMOVING: {len(moving)} slot(s)  STATIC: {len(static)} slot(s)")
    print(f"MOVING slots: {moving}")
    print(f"STATIC slots: {static}")
    if not moving or not static:
        print("need both groups (one moving bug and one static slot) -- "
              "try a fresh round with --wait 3.")
        return 3
    print("\n== offsets separating 100% MOVING from 100% STATIC ==")
    found = False
    for off in range(0, STRIDE - 3, 4):
        m_i = [_i32(a[k], off) for k in moving]
        s_i = [_i32(a[k], off) for k in static]
        m_f = [_f32(a[k], off) for k in moving]
        s_f = [_f32(a[k], off) for k in static]
        if max(m_i) < min(s_i) or max(s_i) < min(m_i):
            print(f"  +0x{off:03X} int32: MOVING [{min(m_i)}, {max(m_i)}]  STATIC [{min(s_i)}, {max(s_i)}]  (disjoint ranges)")
            found = True
        elif len(set(m_i)) == 1 and len(set(s_i)) == 1 and m_i[0] != s_i[0]:
            print(f"  +0x{off:03X} int32: MOVING all {m_i[0]}  STATIC all {s_i[0]}  (constant split)")
            found = True
        elif len(set(m_f)) == 1 and len(set(s_f)) == 1 and m_f[0] != s_f[0]:
            print(f"  +0x{off:03X} float32: MOVING all {m_f[0]:.4f}  STATIC all {s_f[0]:.4f}  (constant split)")
            found = True
        if all(len({a[k][off + j] for k in moving}) == 1
               and len({a[k][off + j] for k in static}) == 1
               and {a[k][off + j] for k in moving} != {a[k][off + j] for k in static}
               for j in range(4)):
            print(f"  +0x{off:03X} uint8[4]: MOVING all {[a[moving[0]][off + j] for j in range(4)]}  "
                  f"STATIC all {[a[static[0]][off + j] for j in range(4)]}")
            found = True
    if not found:
        print("  (none -- no single 4-byte offset separates the groups;")
        print("   alive may be a combination, e.g. +0x10 == 1 AND +0x5C > 0)")
    print("\n== sign separation (all MOVING > 0, all STATIC <= 0, or vice versa) ==")
    for off in range(0, STRIDE - 3, 4):
        if all(_f32(a[k], off) > 0 for k in moving) and all(_f32(a[k], off) <= 0 for k in static):
            print(f"  +0x{off:03X} float32: MOVING all > 0  STATIC all <= 0")
        elif all(_f32(a[k], off) <= 0 for k in moving) and all(_f32(a[k], off) > 0 for k in static):
            print(f"  +0x{off:03X} float32: MOVING all <= 0  STATIC all > 0")
    print("\n== offsets that changed on MOVING slots (A -> B) ==")
    for off in range(0, STRIDE - 3, 4):
        changed = sum(1 for k in moving if _i32(a[k], off) != _i32(b[k], off))
        if changed:
            dmax = max(abs(_f32(b[k], off) - _f32(a[k], off)) for k in moving)
            print(f"  +0x{off:03X}: changed in {changed}/{len(moving)} MOVING slots, "
                  f"max |delta| (float view) = {dmax:.4f}")
    print("\n== value summary over MOVING slots only (regular early-Survival bugs) ==")
    print("offset   int32 (min..max, #distinct)   float32 (min..max)")
    for off in range(0, STRIDE - 3, 4):
        iv = [_i32(a[k], off) for k in moving]
        fv = [_f32(a[k], off) for k in moving]
        if len(set(iv)) == 1 and iv[0] == 0:
            continue
        print(f"  +0x{off:03X}  int32 [{min(iv)}, {max(iv)}] distinct={len(set(iv)):3d}   "
              f"float32 [{min(fv):10.3f}, {max(fv):10.3f}]")
    print("\nbyte view (uint8) over MOVING slots, only offsets with <= 4 distinct bytes:")
    for off in range(0, STRIDE - 3, 4):
        for j in range(4):
            vals = collections.Counter(a[k][off + j] for k in moving)
            if len(vals) <= 4:
                print(f"  +0x{off + j:03X} uint8: {dict(sorted(vals.items()))}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())