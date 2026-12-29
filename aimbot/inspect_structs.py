"""Read-only live dump of the static prog.dll structs (Phase 2c).

    py inspect_structs.py            # one pass: camera / player / array walk
    py inspect_structs.py --watch 3  # repeat the camera+player sample 3x (1 s apart)
    py inspect_structs.py --slots 5  # full-dump this many active slots

Attaches to the running Crimsonland.exe, resolves the live prog.dll
base (ASLR -- never assumed), and prints hex + float32 + int32 for:

  (a) camera region  prog.dll +0x15FE40 .. 0x15FEF0
  (b) player region  prog.dll +0x160DF0 .. 0x161150
  (c) creature array: walks backward/forward in 0x10C steps from the
      known target_x hit at +0x1611F8, reports the Slot 0 start and
      capacity, then dumps N active slots in full.

Nothing is written to the game -- OpenProcess is PROCESS_VM_READ only
(via winmem.Process), the game stays untouched/read-only.  The offsets
printed here are the evidence behind phase2c-structs.md; do not trust
a field that was not seen moving / repeating across slots.
"""

from __future__ import annotations

import argparse
import struct
import time

import winmem

CAMERA_RVA, CAMERA_LEN = 0x15FE40, 0xB0
PLAYER_RVA, PLAYER_LEN = 0x160DF0, 0x260
TARGET_ANCHOR_RVA = 0x1611F8          # known target_x hit (first slot)
STRIDE = 0x10C
# Struct layout found by the walk (see phase2c-structs.md):
SLOT_IDX_OFF, SLOT_FLAG10_OFF = 0x0C, 0x10  # flag at +0x10: alive iff == 1
SLOT_POS_OFF, SLOT_VEL_OFF = 0x30, 0x38
SLOT_TARGET_OFF = 0x98

def _f(proc, addr):
    return proc.read_f32(addr)

def _i(proc, addr):
    return proc.read_i32(addr)

def dump_range(proc, base, rva, length, label):
    data = proc.read(base + rva, length)
    print(f"\n=== {label}: prog.dll +0x{rva:X} .. +0x{rva + length - 1:X} (addr 0x{base + rva:X}) ===")
    if not data:
        print("  (unreadable)")
        return
    for off in range(0, len(data), 16):
        chunk = data[off:off + 16]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        vals = "  ".join(
            f"f={struct.unpack('<f', chunk[j:j+4])[0]:10.4f} i={struct.unpack('<i', chunk[j:j+4])[0]:10d}"
            for j in range(0, len(chunk) - 3, 4))
        print(f"  +0x{rva + off:05X}: {hexs:<47s} | {vals}")

def sample_camera_player(proc, base):
    print(f"  cam=({proc.read_f32(base + 0x15FE70):.3f}, {proc.read_f32(base + 0x15FE74):.3f})"
          f" +0x15FE78={proc.read_f32(base + 0x15FE78):.3f} +0x15FE7C={proc.read_f32(base + 0x15FE7C):.3f} +0x15FE80={proc.read_f32(base + 0x15FE80):.3f}"
          f"  player=({proc.read_f32(base + 0x160EA0):.3f}, {proc.read_f32(base + 0x160EA4):.3f})"
          f" aim=({proc.read_f32(base + 0x160EA8):.3f}, {proc.read_f32(base + 0x160EAC):.3f})"
          f" 0x160EB0=({proc.read_f32(base + 0x160EB0):.3f}, {proc.read_f32(base + 0x160EB4):.3f})")

def walk_array(proc, base, slots_to_dump):
    """Find Slot 0 by walking back from the anchor, then forward."""
    # The anchor is a target_x (+0x98 inside its slot).  Walk back in
    # stride steps while the slot at -0x98.. looks creature-like; the
    # start is the first slot whose +0x0C index reads 0.
    anchor_slot_start = TARGET_ANCHOR_RVA - SLOT_TARGET_OFF
    start = anchor_slot_start
    # Walk back while the previous slot's +0x0C reads exactly one less
    # than the current slot's index; the first slot (idx 0) is Slot 0.
    for _ in range(16):
        cur_idx = _i(proc, base + start + SLOT_IDX_OFF)
        prev = start - STRIDE
        if _i(proc, base + prev + SLOT_IDX_OFF) == cur_idx - 1:
            start = prev
            continue
        break
    print(f"\n=== creature array walk (stride 0x{STRIDE:X}) ===")
    print(f"  anchor target_x 0x{TARGET_ANCHOR_RVA:X} -> slot start 0x{anchor_slot_start:X}; Slot 0 start RVA 0x{start:X}")
    # Capacity: forward while +0x0C reads the running index.
    cap = 0
    while cap < 512:
        if _i(proc, base + start + cap * STRIDE + SLOT_IDX_OFF) != cap:
            break
        cap += 1
    print(f"  capacity: {cap} slots (idx 0..{cap - 1} verified; slot {cap} is zeroed)")
    print(f"  array spans prog.dll +0x{start:X} .. +0x{start + cap * STRIDE - 1:X}")
    # Alive-only summary (Phase 2d): +0x10 == 1, with +0x5C/+0x60 hp/max_hp.
    n_alive = 0
    for k in range(cap):
        slot = start + k * STRIDE
        if _i(proc, base + slot + SLOT_FLAG10_OFF) != 1:
            continue
        n_alive += 1
        hp, mhp = _f(proc, base + slot + 0x5C), _f(proc, base + slot + 0x60)
        print(f"  alive k={k:3d} +0x00={_f(proc, base + slot):8.3f} +0x10=1 "
              f"+0x20={_i(proc, base + slot + 0x20):6d} pos=({_f(proc, base + slot + SLOT_POS_OFF):9.2f}," 
              f"{_f(proc, base + slot + SLOT_POS_OFF + 4):9.2f}) hp={hp:9.3f} max_hp={mhp:9.3f} +0xB8={_i(proc, base + slot + 0xB8):5d}")
    print(f"  alive (+0x10==1): {n_alive} of {cap} slots")
    dumped = 0
    for k in range(cap):
        slot = start + k * STRIDE
        x, y = _f(proc, base + slot + SLOT_POS_OFF), _f(proc, base + slot + SLOT_POS_OFF + 4)
        if x is None or y is None or (x == 0.0 and y == 0.0):
            continue
        if dumped < slots_to_dump:
            print(f"\n--- slot {k} full dump: prog.dll +0x{slot:X} (0x{STRIDE:X} bytes) ---")
            data = proc.read(base + slot, STRIDE)
            for off in range(0, len(data), 4):
                chunk = data[off:off + 4]
                if chunk == b"\0\0\0\0":
                    print(f"  +0x{off:03X}  (zero)")
                else:
                    print(f"  +0x{off:03X}  f={struct.unpack('<f', chunk)[0]:14.4f}  i={struct.unpack('<i', chunk)[0]:12d}  hex={chunk.hex()}")
            dumped += 1
        else:
            print(f"  slot {k}: pos=({x:.2f}, {y:.2f})")
    return start, cap

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Phase 2c read-only struct dump")
    ap.add_argument("--process", default="Crimsonland.exe")
    ap.add_argument("--watch", type=int, default=1, help="camera+player samples (1 s apart)")
    ap.add_argument("--slots", type=int, default=3, help="active slots to dump in full")
    args = ap.parse_args(argv)
    pid = winmem.find_pid(args.process)
    if pid is None:
        print(f"{args.process} not running. Start the game first (offline, in a level).")
        return 2
    base = winmem.get_module_base(pid, "prog.dll")
    if base is None:
        print("prog.dll not loaded yet (menu?).")
        return 2
    print(f"attached: {args.process} pid={pid} prog.dll base=0x{base:X} (WoW64={winmem.is_wow64_process(pid)})")
    with winmem.Process(pid) as proc:
        dump_range(proc, base, CAMERA_RVA, CAMERA_LEN, "camera")
        dump_range(proc, base, PLAYER_RVA, PLAYER_LEN, "player")
        for _ in range(max(1, args.watch)):
            sample_camera_player(proc, base)
            if args.watch > 1:
                time.sleep(1)
        walk_array(proc, base, args.slots)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())