"""20-tick live read-only benchmark (aimbot OFF).

    py aimbot/benchmark.py            # 20 ticks against Crimsonland.exe
    py aimbot/benchmark.py --frames 20

Reports avg/max tick ms, FPS, player_x/y from prog.dll +0x1B9A30
(slot 0), world_to_screen(player) against the live client rect, entity
counts by category, and whether the player HP offset (+0x4C) was
confirmed.  No mouse is moved: aimbot_enabled is forced False and
Aimbot._aim() re-checks every gate each tick anyway.  Read-only:
PROCESS_VM_READ only, one bulk pool read per tick.
"""

from __future__ import annotations

import argparse
import math
import time

import config
import winmem
from aimbot import Aimbot, world_to_screen


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Crimsonland live read-only benchmark")
    ap.add_argument("--frames", type=int, default=20)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)

    if winmem.find_pid(config.PROCESS_NAME) is None:
        print(f"{config.PROCESS_NAME} not running -- skipping live benchmark")
        return 0

    bot = Aimbot(demo=False, overlay_enabled=False, debug=args.debug)
    bot.set_aimbot_enabled(False)  # aimbot OFF for the whole run
    times: list[float] = []
    read_times: list[float] = []
    for _ in range(max(1, args.frames)):
        t0 = time.perf_counter()
        if not bot.tick():
            break
        times.append((time.perf_counter() - t0) * 1000.0)
        read_times.append(bot.last_read_ms)
    st = bot.state
    bot.cleanup()

    if not times:
        print("no ticks completed")
        return 1
    avg = sum(times) / len(times)
    print(f"ticks: {len(times)}  aimbot_enabled={st.aimbot_enabled} "
          f"process_found={st.process_found} focused={st.focused}")
    print(f"tick ms: avg={avg:.3f} max={max(times):.3f} min={min(times):.3f} "
          f"-> FPS={1000.0 / avg:.1f}" if avg else "tick ms: n/a")
    if read_times and max(read_times) > 0:
        print(f"read ms: avg={sum(read_times) / len(read_times):.3f} max={max(read_times):.3f}")
    print(f"player_x/y (0x1B9A30 slot 0): {st.player_x:.2f}, {st.player_y:.2f} "
          f"active={st.player_active} hp={st.player_hp:.1f}/{st.player_max_hp:.1f} "
          f"hp_verified={st.player_hp_verified}")
    client = winmem.client_rect(bot.hwnd) if bot.hwnd else None
    origin = winmem.client_origin_screen(bot.hwnd) if bot.hwnd else None
    if client and origin and client[2] > client[0] and client[3] > client[1]:
        screen = world_to_screen(st.player_x, st.player_y, st,
                                 client[2] - client[0], client[3] - client[1],
                                 origin=origin)
        print(f"client_rect={client} origin={origin} "
              f"world_to_screen(player)={screen} "
              f"(expected centre: {origin[0] + (client[2] - client[0]) / 2:.0f}, "
              f"{origin[1] + (client[3] - client[1]) / 2:.0f})")
    else:
        print(f"world_to_screen(player): no client rect (hwnd={bot.hwnd})")
    print(f"camera=({st.cam_left:.2f}, {st.cam_top:.2f}) view={st.view_w:.1f}x{st.view_h:.1f}")
    print(f"screen: active={st.active_screen or '-'} ({st.screen_status}) "
          f"stack={st.screen_stack} paused={st.paused} perk={st.perk_menu} gameplay={st.gameplay_active} "
          f"suspended={st.suspended} reason={st.suspend_reason or '-'}")
    print(f"pool: limit={st.pool_limit} raw={st.pool_raw} alive_entities={len(st.entities)}")
    print(f"counts by category: {st.counts}")
    hp_confirmed = bool(st.player_hp_verified and st.player_hp > 0 and st.player_max_hp > 0
                        and math.isfinite(st.player_hp))
    print(f"player HP offset confirmed (+0x4C): {hp_confirmed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())