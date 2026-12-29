"""Read-only live UI-state snapshot / differ for prog.dll (Phase 3b).

    py aimbot/find_ui_state.py --label play
    # in the game: pause (Esc -> GamePopMenu), then
    py aimbot/find_ui_state.py --label pause
    # trigger a level-up perk pick, then
    py aimbot/find_ui_state.py --label perk
    py aimbot/find_ui_state.py --label menu   # back at MainMenu
    py aimbot/find_ui_state.py --compare play pause
    py aimbot/find_ui_state.py --compare play perk
    py aimbot/find_ui_state.py --compare play menu
    py aimbot/find_ui_state.py --screen-only

Each --label run saves one tiny JSON file (./tmp_state_<label>.json,
in the current working directory) containing:

  * the screen stack, read exactly as the engine does it:
    array ptr at prog.dll+0x2686BC, count at +0x2686C0, top of stack
    is array[count-1], and a screen object's name is the C string at
    object+0x0C (see GetActiveScreenName at 0x100ca8f0 / 0x100ca7e0);
  * known globals (player hp/x/y, pool counts, camera);
  * the whole prog.dll .data section, zlib-compressed base64, so a
    later --compare can diff every dword/byte without re-attaching.

Nothing is ever written to the process (PROCESS_QUERY_INFORMATION |
PROCESS_VM_READ only).  --compare prints every dword that changed
between the two snapshots whose old/new value is a small flag
(0..10) or a pointer-sized value (into the image / a screen-name
string), plus any byte 0<->1 changes, so the authoritative
paused / perk_menu / active_screen offsets stand out from the
sea of unchanged gameplay fields.
"""

from __future__ import annotations

import argparse
import base64
import json
import struct
import sys
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config
import winmem

# Screen-stack globals (Phase 3b, capstone-verified).
STACK_ARRAY_OFFSET = 0x2686BC  # i32* screen-object array
STACK_COUNT_OFFSET = 0x2686C0  # i32 stack count; top = array[count-1]
SCREEN_NAME_OFFSET = 0x0C      # C string name in a screen object
MAX_STACK = 32


def _pe_data_section(path: Path) -> tuple[int, int]:
    """(rva, virtual_size) of the .data section from a PE file."""
    data = path.read_bytes()
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    num_sec = struct.unpack_from("<H", data, e_lfanew + 6)[0]
    opt_sz = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    sec_off = e_lfanew + 4 + 20 + opt_sz
    for i in range(num_sec):
        off = sec_off + i * 40
        name = data[off:off + 8].rstrip(b"\0").decode(errors="replace")
        vsize, va = struct.unpack_from("<II", data, off + 8)
        if name == ".data":
            return va, vsize
    raise ValueError(f"no .data section in {path}")


def read_screen_stack(proc: winmem.Process, base: int) -> dict:
    """Screen stack, top last.  Read-only, tolerant of a torn read."""
    raw = proc.read_bulk(base + STACK_ARRAY_OFFSET, 8)
    if raw is None or len(raw) < 8:
        return {"count": 0, "array_ptr": 0, "screens": []}
    array_ptr, count = struct.unpack_from("<ii", raw, 0)
    if count <= 0 or count > MAX_STACK or not array_ptr:
        return {"count": int(count), "array_ptr": int(array_ptr), "screens": []}
    raw_array = proc.read_bulk(array_ptr, count * 4)
    if raw_array is None or len(raw_array) < count * 4:
        return {"count": int(count), "array_ptr": int(array_ptr), "screens": []}
    screens: list[str] = []
    for k in range(count):
        obj = struct.unpack_from("<i", raw_array, k * 4)[0]
        name = ""
        if obj:
            name_ptr = proc.read_i32(obj + SCREEN_NAME_OFFSET)
            if name_ptr:
                chunk = proc.read(name_ptr, 64) or b""
                name = chunk.split(b"\0", 1)[0].decode(errors="replace")
        screens.append(name)
    return {"count": int(count), "array_ptr": int(array_ptr), "screens": screens}


def read_known(proc: winmem.Process, base: int) -> dict:
    """The already-proven globals, for context in every snapshot."""
    out: dict[str, object] = {}
    for key, rva in (("pool_c1", config.ENTITY_COUNT_OFFSET),
                     ("pool_c2", config.ENTITY_COUNT_ALT_OFFSET),
                     ("player_count", config.PLAYER_COUNT_OFFSET)):
        out[key] = proc.read_i32(base + int(rva)) if rva is not None else None
    for key, rva in (("cam_left", config.CAM_LEFT_OFFSET),
                     ("cam_top", config.CAM_TOP_OFFSET),
                     ("view_w", config.VIEW_W_OFFSET),
                     ("view_h", config.VIEW_H_OFFSET)):
        out[key] = proc.read_f32(base + int(rva)) if rva is not None else None
    # Player slot 0 (one bulk 0x3F0 read, same as Aimbot).
    if config.PLAYER_ARRAY_BASE_OFFSET is not None and config.PLAYER_STRIDE is not None:
        data = proc.read_bulk(base + int(config.PLAYER_ARRAY_BASE_OFFSET),
                              int(config.PLAYER_STRIDE))
        if data and len(data) >= int(config.PLAYER_STRIDE):
            try:
                out["player_active"] = struct.unpack_from(
                    "<i", data, int(config.PLAYER_ACTIVE_OFFSET))[0]
                out["player_x"] = struct.unpack_from(
                    "<f", data, int(config.PLAYER_X_OFFSET))[0]
                out["player_y"] = struct.unpack_from(
                    "<f", data, int(config.PLAYER_Y_OFFSET))[0]
                out["player_hp"] = struct.unpack_from(
                    "<f", data, int(config.PLAYER_HP_OFFSET))[0]
                out["player_max_hp"] = struct.unpack_from(
                    "<f", data, int(config.PLAYER_MAX_HP_OFFSET))[0]
            except struct.error:
                pass
    return out


def snapshot(label: str) -> dict:
    pid = winmem.find_pid(config.PROCESS_NAME)
    if pid is None:
        raise SystemExit(f"{config.PROCESS_NAME} not running")
    base = winmem.get_module_base(pid, "prog.dll")
    if base is None:
        raise SystemExit("prog.dll not found")
    proc = winmem.Process(pid)  # QUERY | VM_READ (never writes)
    try:
        rva, size = _pe_data_section(config.GAME_DLL)
        chunks: list[bytes] = []
        for off in range(0, size, 0x1000):
            chunk = proc.read_bulk(base + rva + off, min(0x1000, size - off))
            if chunk is None:  # unmapped tail: pad so offsets stay aligned
                chunk = b"\0" * min(0x1000, size - off)
            chunks.append(chunk)
        blob = b"".join(chunks)
        return {
            "label": label,
            "timestamp": time.time(),
            "pid": pid,
            "base": base,
            "data_rva": rva,
            "data_size": len(blob),
            "screen_stack": read_screen_stack(proc, base),
            "known": read_known(proc, base),
            "data_b64_zlib": base64.b64encode(zlib.compress(blob, 9)).decode(),
        }
    finally:
        proc.close()


def _load(label: str) -> dict:
    path = Path(f"tmp_state_{label}.json")
    if not path.is_file():
        raise SystemExit(f"missing {path} -- run --label {label} first")
    return json.loads(path.read_text())


def _decode(snap: dict) -> bytes:
    return zlib.decompress(base64.b64decode(snap["data_b64_zlib"]))


def compare(a_label: str, b_label: str) -> int:
    a, b = _load(a_label), _load(b_label)
    print(f"compare {a_label} (pid {a['pid']}, base 0x{a['base']:X}) "
          f"vs {b_label} (pid {b['pid']}, base 0x{b['base']:X})")
    sa, sb = a["screen_stack"], b["screen_stack"]
    print(f"  screen_stack {a_label}: {sa['screens']} (count {sa['count']})")
    print(f"  screen_stack {b_label}: {sb['screens']} (count {sb['count']})")
    if sa["screens"] != sb["screens"]:
        print(f"  -> ACTIVE SCREEN CHANGED: top "
              f"{sa['screens'][-1] if sa['screens'] else '-'} -> "
              f"{sb['screens'][-1] if sb['screens'] else '-'}")
    for key in sorted(set(a["known"]) | set(b["known"])):
        if a["known"].get(key) != b["known"].get(key):
            print(f"  known {key}: {a['known'].get(key)} -> {b['known'].get(key)}")
    da, db = _decode(a), _decode(b)
    n = min(len(da), len(db))
    print(f"  .data dword diffs (old/new in 0..10 or pointer-sized), "
          f"{n // 4} dwords scanned:")
    shown = 0
    for off in range(0, n - 3, 4):
        va, vb = struct.unpack_from("<i", da, off)[0], struct.unpack_from("<i", db, off)[0]
        if va == vb:
            continue
        if not (0 <= va <= 10 or 0 <= vb <= 10
                or (0x10000 <= (va & 0xFFFFFFFF) < 0x100000000)
                or (0x10000 <= (vb & 0xFFFFFFFF) < 0x100000000)):
            continue
        print(f"    +0x{a['data_rva'] + off:X}: {va} ({hex(va & 0xFFFFFFFF)}) -> "
              f"{vb} ({hex(vb & 0xFFFFFFFF)})")
        shown += 1
    print(f"  {shown} dword diff(s) in flag/pointer range")
    # Byte-only 0<->1 flips that are not part of a dword change above.
    byte_diffs = [(off, da[off], db[off]) for off in range(n)
                  if da[off] != db[off] and {da[off], db[off]} <= {0, 1}
                  and struct.unpack_from("<i", da, off - off % 4)[0]
                  == struct.unpack_from("<i", db, off - off % 4)[0]]
    for off, x, y in byte_diffs[:20]:
        print(f"    byte +0x{a['data_rva'] + off:X}: {x} -> {y}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only prog.dll UI-state snapshot/differ")
    ap.add_argument("--label", help="save ./tmp_state_<label>.json (play|pause|perk|menu...)")
    ap.add_argument("--compare", nargs=2, metavar=("A", "B"), help="diff two saved labels")
    ap.add_argument("--screen-only", action="store_true", help="print just the live screen stack")
    args = ap.parse_args(argv)
    if args.screen_only:
        pid = winmem.find_pid(config.PROCESS_NAME)
        if pid is None:
            print(f"{config.PROCESS_NAME} not running")
            return 1
        base = winmem.get_module_base(pid, "prog.dll")
        with winmem.Process(pid) as proc:
            stack = read_screen_stack(proc, base)
        print(f"screen_stack: {stack['screens']} (count {stack['count']}) "
              f"active={stack['screens'][-1] if stack['screens'] else '-'}")
        return 0
    if args.compare:
        return compare(*args.compare)
    if args.label:
        snap = snapshot(args.label)
        path = Path(f"tmp_state_{args.label}.json")
        path.write_text(json.dumps(snap))
        stack = snap["screen_stack"]
        print(f"saved {path} ({path.stat().st_size} bytes) "
              f"pid={snap['pid']} base=0x{snap['base']:X} "
              f"screen_stack={stack['screens']} "
              f"active={stack['screens'][-1] if stack['screens'] else '-'}")
        print(f"  known: {snap['known']}")
        return 0
    ap.error("--label, --compare A B, or --screen-only is required")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())