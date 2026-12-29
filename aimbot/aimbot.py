"""Single main loop: aimbot + overlay, sharing one GameState per tick.

    py aimbot.py --demo              # fake world, no game needed
    py aimbot.py                     # waits for Crimsonland.exe, F1/F2/F8
    py aimbot.py --demo --frames 5   # smoke test, exits after 5 ticks

Real mode:
  * waits for the game window (winmem.find_window), polls F1 (aimbot
    toggle), F2 (overlay toggle), F8 (exit) with GetAsyncKeyState edge
    detection;
  * reads player / entity memory only when config offsets are set
    (``offsets_configured()``) -- before that it draws a placeholder
    player at the arena centre and reports that clearly;
  * aims at the closest *valid* target (alive, in arena, hp > 0)
    only when aimbot is enabled **and** the game window is foreground;
  * the cursor is moved with winmem.mouse_move() (SendInput absolute),
    mapping world -> client rect linearly.  NOTE: the real camera is
    centred on the player, not the whole arena, so this mapping is a
    placeholder to be calibrated once the player struct is found
    (Phase 2b).  The overlay radar, by contrast, always shows the
    whole arena, so it is correct regardless of the camera.
  * prints live debug stats (player pos, target, angle, counts) every
    tick with --debug, or once a second without it when offsets are set.

The overlay is driven from the Tk main loop (root.after) so the
window never blocks; aimbot.py is the only place that owns the
GameState.  ``--no-overlay`` runs the same loop with time.sleep
instead, which is enough to check hotkeys and memory reads headless.
"""

from __future__ import annotations

import argparse
import math
import struct
import time
import tkinter as tk

import config as _config
from config import (
    AIM_TRIGGER_ALWAYS_ON, ARENA_X_MAX, ARENA_X_MIN, ARENA_Y_MAX, ARENA_Y_MIN,
    DEFAULT_AIM_TRIGGER_VK, Entity, GameState, HOLD_RMB_TO_AIM, HOTKEYS,
    PROCESS_NAME, TARGET_PRIORITY, VK_RBUTTON, classify_entity,
    is_always_on, offsets_configured, entity_offsets_configured,
    trigger_name_for_vk,
)
import winmem
import xml_data
from overlay import RadarOverlay, demo_state

def _valid(ent: Entity) -> bool:
    return bool(ent.alive and ent.hp > 0 and ARENA_X_MIN <= ent.x <= ARENA_X_MAX
                and ARENA_Y_MIN <= ent.y <= ARENA_Y_MAX)

def _closest(player: Entity, pool: list[Entity]) -> Entity | None:
    best, best_d = None, float("inf")
    for ent in pool:
        if _valid(ent):
            d = math.hypot(ent.x - player.x, ent.y - player.y)
            if d < best_d:
                best, best_d = ent, d
    return best

def select_target(player: Entity, entities: list[Entity],
                  priority: str = "closest") -> Entity | None:
    """Closest valid target, with priority pools for nests / bosses.

    ``closest``: nearest valid entity of any kind.  ``nests``: nearest
    DEN nest first (``kind == "nest"``), falling back to the closest
    of the rest -- a spawner is not a nest, so it never pre-empts a
    nest here.  ``bosses``: nearest boss first, falling back the same
    way.  Nests and bosses are usually worth more than the nearest
    regular enemy (see phase2-prep.md: nests keep spawning, bosses
    carry big HP / EXP), which is what the GUI priority dropdown
    selects between.
    """
    if priority == "nests":
        pick = _closest(player, [e for e in entities if e.kind == "nest"])
        return pick or _closest(player, entities)
    if priority == "bosses":
        pick = _closest(player, [e for e in entities if e.kind == "boss"])
        return pick or _closest(player, entities)
    return _closest(player, entities)

def closest_target(player: Entity, entities: list[Entity]) -> Entity | None:
    return select_target(player, entities, "closest")

def world_to_screen(wx: float, wy: float, state, client_w: int, client_h: int,
                    origin: tuple[int, int] = (0, 0)) -> tuple[int, int] | None:
    """World -> client mapping (Phase 2d, exact camera/view model).

    ``sx = (wx - state.cam_left) / state.view_w * client_w``
    ``sy = (wy - state.cam_top)  / state.view_h * client_h``

    ``cam_left``/``cam_top`` are the camera top-left in world units
    (``prog.dll +0x15FE70/+0x15FE74``) and ``view_w``/``view_h`` the
    viewport size in world units (``+0x160EB0/+0x160EB4``).  Rightward
    world X gives positive screen X.  ``origin`` is the client-area
    origin in desktop coordinates (``winmem.client_origin_screen`` via
    ``GetClientRect`` + ``ClientToScreen``), added so windowed-mode
    titlebars/borders never offset the aim.  Returns ``None`` when the
    view size is not known yet.
    """
    if not state.view_w or not state.view_h:
        return None
    return (int(origin[0] + (wx - state.cam_left) / state.view_w * client_w),
            int(origin[1] + (wy - state.cam_top) / state.view_h * client_h))

class Aimbot:
    def __init__(self, demo: bool = False, overlay_enabled: bool = True,
                 debug: bool = False, master: tk.Misc | None = None,
                 hold_rmb: bool | None = None, target_priority: str | None = None,
                 on_change=None, trigger_vk: int | None = None):
        self.demo = demo
        self.debug = debug
        # Trigger resolution: explicit trigger_vk wins; legacy hold_rmb
        # maps True -> RMB (default), False -> Always On.
        if trigger_vk is not None:
            self.trigger_vk = int(trigger_vk)
        elif hold_rmb is not None and not hold_rmb:
            self.trigger_vk = AIM_TRIGGER_ALWAYS_ON
        else:
            self.trigger_vk = DEFAULT_AIM_TRIGGER_VK
        self.hold_rmb = not is_always_on(self.trigger_vk)
        self.target_priority = TARGET_PRIORITY if target_priority is None else target_priority
        self.on_change = on_change  # called after every state change (gui sync)
        self.state = GameState(hold_rmb=self.hold_rmb,
                               target_priority=self.target_priority,
                               trigger_vk=self.trigger_vk,
                               trigger_name=trigger_name_for_vk(self.trigger_vk))
        self.keys = winmem.KeyTracker(*HOTKEYS.values())
        self.overlay: RadarOverlay | None = None
        self._root: tk.Misc | None = None
        self._tk = False
        self._exit_requested = False
        if overlay_enabled:
            self.overlay = RadarOverlay(master=master)
            self._root = master if master is not None else self.overlay.root
            self._tk = True
        elif master is not None:
            self._root = master
        self.variants = xml_data.load_variants()
        self.pid: int | None = None
        self.hwnd: int | None = None
        self.proc: winmem.Process | None = None
        self._base_cache: dict = {}  # winmem.cached_module_base cache
        self.pool_count = 0          # clamped entity limit (int)
        self.pool_raw: tuple[int, int] = (0, 0)
        self.last_read_ms = 0.0
        self.last_tick_ms = 0.0
        self._last_print = 0.0
        self._frames = 0

    # ------------------------------------------------------------ helpers
    def _module_base(self, name: str) -> int | None:
        if self.pid is None:
            return None
        return winmem.cached_module_base(self._base_cache, self.pid, name)

    def trigger_held(self) -> bool:
        """True for Always On, else the bound VK is down right now."""
        return True if is_always_on(self.trigger_vk) else winmem.key_down(self.trigger_vk)

    # ------------------------------------------------------------ reading
    def _read_real(self) -> None:
        st = self.state
        t0 = time.perf_counter()
        try:
            self._read_real_inner()
        finally:
            self.last_read_ms = (time.perf_counter() - t0) * 1000.0

    def _read_real_inner(self) -> None:
        st = self.state
        if self.pid is None:
            self.pid = winmem.find_pid(PROCESS_NAME)
            if self.pid is None:
                return
            try:
                self.proc = winmem.Process(self.pid)
            except OSError:
                self.proc = None
                return
        if self.hwnd is None:
            self.hwnd = winmem.find_window(self.pid)
        st.process_found = self.pid is not None
        # Strict foreground check, re-evaluated every tick (and again
        # in _aim() at the exact moment of aiming).
        st.focused = bool(self.hwnd and winmem.is_foreground(self.hwnd))
        st.window_rect = winmem.window_rect(self.hwnd) if self.hwnd else None
        if self.overlay is not None:
            self.overlay.reposition_client(
                winmem.client_rect(self.hwnd) if self.hwnd else None,
                winmem.client_origin_screen(self.hwnd) if self.hwnd else None)
        if self.proc is None or not offsets_configured():
            st.offsets_configured = False
            st.gameplay_active = False
            st.active_screen = ""
            st.screen_status = "unknown"
            st.player = Entity(ARENA_X_MAX / 2, ARENA_Y_MAX / 2, kind="player")
            st.player_active = False
            st.player_hp = 0.0
            st.player_max_hp = 0.0
            st.player_hp_verified = False
            st.entities = []
            return
        st.offsets_configured = True
        base = self._module_base(_config.PLAYER_MODULE)  # cached handle+base
        if base is None or self.proc is None:
            return
        # Camera top-left + viewport size (Phase 2d model, unchanged).
        cam_left = self.proc.read_f32(base + int(_config.CAM_LEFT_OFFSET)) if _config.CAM_LEFT_OFFSET is not None else None
        cam_top = self.proc.read_f32(base + int(_config.CAM_TOP_OFFSET)) if _config.CAM_TOP_OFFSET is not None else None
        if cam_left is not None and cam_top is not None and math.isfinite(cam_left) and math.isfinite(cam_top):
            st.cam_left, st.cam_top = cam_left, cam_top
        view_w = self.proc.read_f32(base + int(_config.VIEW_W_OFFSET)) if _config.VIEW_W_OFFSET is not None else None
        view_h = self.proc.read_f32(base + int(_config.VIEW_H_OFFSET)) if _config.VIEW_H_OFFSET is not None else None
        if view_w and view_h and math.isfinite(view_w) and math.isfinite(view_h):
            st.view_w, st.view_h = view_w, view_h
        self._read_player_array(base)
        self._read_screen_stack(base)
        if entity_offsets_configured() and self.proc is not None:
            st.entities = self._read_entities(base)
        else:
            st.entities = []

    def _read_screen_stack(self, base: int) -> None:
        """Top screen from the engine's screen stack (Phase 3b).

        One 8-byte read for array ptr + count, one bulk read of the
        array, then each object's name C-string at +0x0C.  Combat is
        only when the top screen is "GameCrimsonland"; anything else
        (GamePopMenu / PickAPerk / Options / MainMenu / ...) suspends
        the aim while leaving F1 ON.  Any read failure => not combat.
        """
        st = self.state
        cfg = _config
        st.screen_stack = []
        st.active_screen = ""
        st.screen_status = "unknown"
        st.paused = False
        st.perk_menu = False
        st.gameplay_active = False
        if (cfg.SCREEN_STACK_ARRAY_OFFSET is None or cfg.SCREEN_STACK_COUNT_OFFSET is None
                or cfg.SCREEN_NAME_OFFSET is None or self.proc is None):
            return
        raw = self.proc.read_bulk(base + int(cfg.SCREEN_STACK_ARRAY_OFFSET), 8)
        if raw is None or len(raw) < 8:
            return
        array_ptr, count = struct.unpack_from("<ii", raw, 0)
        if count <= 0 or count > cfg.MAX_SCREEN_STACK or not array_ptr:
            return
        raw_array = self.proc.read_bulk(array_ptr, count * 4)
        if raw_array is None or len(raw_array) < count * 4:
            return
        names: list[str] = []
        for k in range(count):
            obj = struct.unpack_from("<i", raw_array, k * 4)[0]
            name = ""
            if obj:
                name_ptr = self.proc.read_i32(obj + int(cfg.SCREEN_NAME_OFFSET))
                if name_ptr:
                    chunk = self.proc.read(name_ptr, 64) or b""
                    name = chunk.split(b"\0", 1)[0].decode(errors="replace")
            names.append(name)
        if not names or not names[-1]:
            return
        st.screen_stack = names
        st.active_screen = names[-1]
        st.screen_status = _config.screen_status(st.active_screen)
        st.paused = st.active_screen in _config.PAUSE_SCREENS
        st.perk_menu = st.active_screen in _config.PERK_SCREENS
        st.gameplay_active = st.active_screen == _config.COMBAT_SCREEN

    def _read_player_array(self, base: int) -> None:
        """Slot 0 of the 4-player array (one bulk 0x3F0 read).

        Falls back to the view centre (cam + view/2) only if the
        array cannot be read at all; the fallback leaves
        player_active=False so the safety gates refuse to aim.
        """
        st = self.state
        cfg = _config
        if (cfg.PLAYER_ARRAY_BASE_OFFSET is None or cfg.PLAYER_STRIDE is None
                or cfg.PLAYER_X_OFFSET is None or cfg.PLAYER_Y_OFFSET is None
                or self.proc is None):
            return
        count = 1
        if cfg.PLAYER_COUNT_OFFSET is not None:
            raw = self.proc.read_i32(base + int(cfg.PLAYER_COUNT_OFFSET))
            if raw is not None:
                count = max(0, min(cfg.PLAYER_COUNT_DEFAULT, raw))
        data = self.proc.read_bulk(base + int(cfg.PLAYER_ARRAY_BASE_OFFSET),
                                   int(cfg.PLAYER_STRIDE))  # slot 0 only
        if data is not None and len(data) >= int(cfg.PLAYER_STRIDE):
            try:
                active = struct.unpack_from("<i", data, int(cfg.PLAYER_ACTIVE_OFFSET))[0] if cfg.PLAYER_ACTIVE_OFFSET is not None else 0
                x = struct.unpack_from("<f", data, int(cfg.PLAYER_X_OFFSET))[0]
                y = struct.unpack_from("<f", data, int(cfg.PLAYER_Y_OFFSET))[0]
            except struct.error:
                x = y = None
                active = 0
            if x is not None and math.isfinite(x) and math.isfinite(y):
                hp = (struct.unpack_from("<f", data, int(cfg.PLAYER_HP_OFFSET))[0]
                      if cfg.PLAYER_HP_OFFSET is not None else 0.0)
                max_hp = (struct.unpack_from("<f", data, int(cfg.PLAYER_MAX_HP_OFFSET))[0]
                          if cfg.PLAYER_MAX_HP_OFFSET is not None else 0.0)
                st.player_active = bool(count >= 1 and active != 0)
                st.player_hp = hp if math.isfinite(hp) else 0.0
                st.player_max_hp = max_hp if math.isfinite(max_hp) else 0.0
                st.player_hp_verified = bool(cfg.PLAYER_HP_VERIFIED
                                             and math.isfinite(hp) and math.isfinite(max_hp)
                                             and st.player_max_hp > 0)
                st.player = Entity(x, y, kind="player",
                                   hp=st.player_hp or 0.0,
                                   max_hp=st.player_max_hp or 0.0)
                st.player_x, st.player_y = x, y
                st.aim_x, st.aim_y = x, y
                return
        # Fallback: view centre (still exact -- player IS the centre).
        if st.view_w and st.view_h:
            x, y = st.cam_left + st.view_w / 2, st.cam_top + st.view_h / 2
            st.player = Entity(x, y, kind="player", hp=0.0, max_hp=0.0)
            st.player_active = False
            st.player_hp = 0.0
            st.player_max_hp = 0.0
            st.player_hp_verified = False
            st.player_x, st.player_y = x, y
            st.aim_x, st.aim_y = x, y

    def _read_entities(self, module_base: int) -> list[Entity]:
        cfg = _config
        assert self.proc is not None
        # Counters are adjacent (0x160F44 / 0x160F48): one 8-byte read.
        # limit = max(0, min(1152, max(c1, c2))) -- see config.
        c1 = c2 = 0
        if cfg.ENTITY_COUNT_OFFSET is not None and cfg.ENTITY_COUNT_ALT_OFFSET is not None:
            raw = self.proc.read_bulk(module_base + int(cfg.ENTITY_COUNT_OFFSET), 8)
            if raw is not None and len(raw) >= 8:
                c1, c2 = struct.unpack_from("<ii", raw, 0)
            else:
                c1 = self.proc.read_i32(module_base + int(cfg.ENTITY_COUNT_OFFSET)) or 0
                c2 = self.proc.read_i32(module_base + int(cfg.ENTITY_COUNT_ALT_OFFSET)) or 0
        c1, c2 = int(c1 or 0), int(c2 or 0)
        self.pool_raw = (c1, c2)
        limit = max(0, min(int(cfg.ENTITY_COUNT_DEFAULT), max(c1, c2)))
        self.pool_count = limit
        self.state.pool_raw = (c1, c2)
        self.state.pool_limit = limit
        if limit == 0 or cfg.ENTITY_BASE_OFFSET is None or cfg.ENTITY_STRIDE is None:
            return []
        # ONE bulk ReadProcessMemory for the entire pool slice.
        data = self.proc.read_bulk(module_base + int(cfg.ENTITY_BASE_OFFSET),
                                   limit * int(cfg.ENTITY_STRIDE))
        if not data:
            return []
        usable = len(data) // int(cfg.ENTITY_STRIDE)
        if usable == 0:
            return []
        out: list[Entity] = []
        for i in range(min(limit, usable)):
            off = i * int(cfg.ENTITY_STRIDE)
            def F(o: int) -> float:
                return struct.unpack_from("<f", data, off + o)[0]
            def I(o: int) -> int:
                return struct.unpack_from("<i", data, off + o)[0]
            x, y = F(int(cfg.ENTITY_X_OFFSET)), F(int(cfg.ENTITY_Y_OFFSET))
            if not (math.isfinite(x) and math.isfinite(y)):
                continue
            alloc = data[off + int(cfg.ENTITY_ALLOC_OFFSET)] if cfg.ENTITY_ALLOC_OFFSET is not None else 1
            life_death = data[off + int(cfg.ENTITY_LIFE_DEATH_OFFSET)] if cfg.ENTITY_LIFE_DEATH_OFFSET is not None else 0
            hp = F(int(cfg.ENTITY_HP_OFFSET))
            # Alive: alloc == 1 AND life_death == 0 AND hp > 0 (+ finite pos).
            if alloc != 1 or life_death != 0 or hp <= 0:
                continue
            if cfg.ENTITY_IDX_OFFSET is not None and I(int(cfg.ENTITY_IDX_OFFSET)) != i:
                continue
            max_hp = F(int(cfg.ENTITY_MAX_HP_OFFSET))
            if not max_hp or max_hp <= 0 or not math.isfinite(max_hp):
                max_hp = hp
            flags = I(int(cfg.ENTITY_FLAGS_OFFSET)) if cfg.ENTITY_FLAGS_OFFSET is not None else 0
            type_id = I(int(cfg.ENTITY_TYPE_ID_OFFSET)) if cfg.ENTITY_TYPE_ID_OFFSET is not None else 0
            damage = F(int(cfg.ENTITY_DAMAGE_OFFSET)) if cfg.ENTITY_DAMAGE_OFFSET is not None else 0.0
            speed = F(int(cfg.ENTITY_SPEED_OFFSET)) if cfg.ENTITY_SPEED_OFFSET is not None else 0.0
            xp = I(int(cfg.ENTITY_XP_OFFSET)) if cfg.ENTITY_XP_OFFSET is not None else 0
            vel_x = F(int(cfg.ENTITY_VEL_X_OFFSET)) if cfg.ENTITY_VEL_X_OFFSET is not None else 0.0
            vel_y = F(int(cfg.ENTITY_VEL_Y_OFFSET)) if cfg.ENTITY_VEL_Y_OFFSET is not None else 0.0
            if not (ARENA_X_MIN - 50 <= x <= ARENA_X_MAX + 50
                    and ARENA_Y_MIN - 50 <= y <= ARENA_Y_MAX + 50):
                continue
            kind = classify_entity(type_id, flags, max_hp, xp)
            name = _config.TYPE_NAMES.get(type_id, "")
            out.append(Entity(x, y, kind=kind, hp=hp, max_hp=max_hp,
                              variant_id="", type_id=name or str(type_id), flags=flags,
                              address=module_base + int(cfg.ENTITY_BASE_OFFSET) + off,
                              alive=True, label=name or f"type{type_id}",
                              damage=damage, speed=speed, xp=xp,
                              vel_x=vel_x, vel_y=vel_y,
                              life_death=int(life_death), alloc_byte=int(alloc)))
        return out

    # ------------------------------------------------------------ control
    def _notify(self) -> None:
        if self.on_change:
            self.on_change(self.state)

    def set_aimbot_enabled(self, value: bool) -> None:
        self.state.aimbot_enabled = bool(value)
        self._notify()

    def set_overlay_enabled(self, value: bool) -> None:
        self.state.overlay_enabled = bool(value)
        if self.overlay is not None:
            self.overlay.show() if value else self.overlay.hide()
        self._notify()

    def set_hold_rmb(self, value: bool) -> None:
        # Legacy: True -> RMB gate, False -> Always On.
        self.set_trigger(DEFAULT_AIM_TRIGGER_VK if value else AIM_TRIGGER_ALWAYS_ON)

    def set_trigger(self, vk: int, name: str | None = None) -> None:
        self.trigger_vk = int(vk)
        self.hold_rmb = not is_always_on(self.trigger_vk)
        self._trigger_name = name or trigger_name_for_vk(self.trigger_vk)
        self.state.trigger_vk = self.trigger_vk
        self.state.trigger_name = self._trigger_name
        self.state.hold_rmb = self.hold_rmb
        self._notify()

    def set_trigger_by_label(self, label: str) -> bool:
        if label not in _config.TRIGGER_LABEL_TO_VK:
            return False
        self.set_trigger(_config.TRIGGER_LABEL_TO_VK[label], name=label)
        return True

    def set_priority(self, value: str) -> None:
        self.target_priority = value
        self.state.target_priority = value
        self._notify()

    def set_demo(self, value: bool) -> None:
        self.demo = bool(value)
        self._notify()

    def request_exit(self) -> None:
        self._exit_requested = True

    # ------------------------------------------------------------ ticking
    def _aim(self) -> None:
        """Move the cursor ONLY if every safety gate holds *now*.

        1. aimbot_enabled (F1)  2. GetForegroundWindow() == game_hwnd
        (re-checked here, not the cached tick value)  3. target inside
        the live client rect and pool_limit > 0 / entities present
        4. Player 1 active and (hp > 0 when hp offset verified)
        5. bound trigger held, or Always On.  Any failure: no move.
        F1/F8 are polled before _aim() in tick(), so they stay
        responsive even while the cursor is being held on target.
        """
        st = self.state
        st.trigger_held = self.trigger_held()
        st.rmb_held = winmem.key_down(VK_RBUTTON)
        st.aiming = False
        st.suspended = False
        st.suspend_reason = ""
        # Gameplay gate first: the header must show PAUSED / PERK /
        # MENU as soon as the screen changes, not only while a
        # trigger is held.  The mouse still only moves below, after
        # every other gate (focus, trigger, alive, on-screen).
        if st.aimbot_enabled and not st.gameplay_active:
            st.suspended = True
            st.suspend_reason = ("Paused" if st.paused else "Perk" if st.perk_menu
                                 else st.active_screen or "Menu")
            return
        if not st.aimbot_enabled or not st.target or not st.target.alive:
            return
        focused = bool(self.hwnd and winmem.is_foreground(self.hwnd))
        st.focused = focused
        if not focused or not st.trigger_held:
            return
        if not st.player_active:
            return
        if st.player_hp_verified and not (st.player_hp > 0):
            return
        # Phase 3b gameplay gate (re-read every tick by _read_real):
        # paused / perk / any non-combat modal auto-releases the
        # cursor immediately; F1 stays ON, so combat resumes at once.
        if not st.gameplay_active:
            st.suspended = True
            st.suspend_reason = ("Paused" if st.paused else "Perk" if st.perk_menu
                                 else st.active_screen or "Menu")
            return
        if not (self.pool_count > 0 and st.pool_limit > 0 and st.entities):
            st.suspended = True
            st.suspend_reason = "No pool"
            return
        if not (math.isfinite(st.target.x) and math.isfinite(st.target.y)):
            return
        client = winmem.client_rect(self.hwnd) if self.hwnd else None
        origin = winmem.client_origin_screen(self.hwnd) if self.hwnd else None
        if not client or not origin or client[2] <= client[0] or client[3] <= client[1]:
            return
        cw, ch = client[2] - client[0], client[3] - client[1]
        screen = world_to_screen(st.target.x, st.target.y, st, cw, ch, origin=origin)
        if not screen:
            return
        # Gate 3 (client-relative): target must be inside the client rect.
        if not (origin[0] <= screen[0] < origin[0] + cw
                and origin[1] <= screen[1] < origin[1] + ch):
            return
        st.aiming = True
        winmem.mouse_move(*screen)

    def _debug_print(self) -> None:
        st = self.state
        now = time.time()
        if not self.debug and now - self._last_print < 1.0:
            return
        self._last_print = now
        tgt = f"{st.target.variant_id or st.target.type_id} @ ({st.target.x:.1f},{st.target.y:.1f})" if st.target else "-"
        print(f"[{now:.1f}] player=({st.player.x:.1f},{st.player.y:.1f}) "
              f"aim={math.degrees(st.aim_angle):.1f}deg target={tgt} "
              f"enabled={st.aimbot_enabled} focused={st.focused} "
              f"counts={st.counts} pool_count={getattr(self, 'pool_count', (0, 0))} offsets={st.offsets_configured} "
              f"screen={st.active_screen or '-'}({st.screen_status}) gameplay={st.gameplay_active} suspended={st.suspended}")

    def tick(self) -> bool:
        """One loop iteration.  Returns False when F8 was pressed."""
        if self._exit_requested or self.keys.pressed(HOTKEYS["exit"]):
            return False
        if self.keys.pressed(HOTKEYS["aimbot"]):
            self.state.aimbot_enabled = not self.state.aimbot_enabled
            print(f"aimbot {'ON' if self.state.aimbot_enabled else 'off'}")
            self._notify()
        if self.keys.pressed(HOTKEYS["overlay"]):
            self.state.overlay_enabled = not self.state.overlay_enabled
            if self.overlay is not None:
                self.overlay.show() if self.state.overlay_enabled else self.overlay.hide()
            self._notify()
        if self.demo:
            demo = demo_state(time.time())
            self.state.player, self.state.entities = demo.player, demo.entities
            if self._frames == 0:
                # Demo starts with the aimbot on so the lock line is
                # visible before F1 is ever pressed.
                self.state.aimbot_enabled = True
            self.state.focused = True
            self.state.process_found = False
            self.state.offsets_configured = False
            self.state.window_rect = None
            # Demo camera is centred on the demo player (view centre),
            # with the live default view size.
            self.state.view_w, self.state.view_h = 1137.7778, 640.0
            self.state.cam_left = demo.player.x - self.state.view_w / 2
            self.state.cam_top = demo.player.y - self.state.view_h / 2
            self.state.player_x, self.state.player_y = demo.player.x, demo.player.y
            if self.overlay is not None:
                self.overlay.reposition_client(None, None)
        else:
            self._read_real()
        t_start = time.perf_counter()
        target = select_target(self.state.player, self.state.entities,
                               self.target_priority)
        self.state.target = target
        self.state.target_priority = self.target_priority
        self.state.hold_rmb = self.hold_rmb
        self.state.trigger_vk = self.trigger_vk
        self.state.trigger_name = getattr(self, '_trigger_name', trigger_name_for_vk(self.trigger_vk))
        self.state.aim_angle = (
            math.atan2(target.y - self.state.player.y, target.x - self.state.player.x)
            if target else 0.0
        )
        if not self.demo:
            self._aim()
        else:
            # Demo: same gate logic, no cursor move without a game
            # window.  Demo player is active/alive by construction.
            self.state.trigger_held = self.trigger_held()
            self.state.rmb_held = winmem.key_down(VK_RBUTTON)
            self.state.player_active = True
            self.state.player_hp = 100.0
            self.state.player_max_hp = 100.0
            self.state.player_hp_verified = True
            self.state.pool_limit = len(self.state.entities)
            self.state.gameplay_active = True
            self.state.active_screen = _config.COMBAT_SCREEN
            self.state.screen_status = "combat"
            self.state.paused = False
            self.state.perk_menu = False
            self.state.suspended = False
            self.state.suspend_reason = ""
            self.state.aiming = bool(self.state.aimbot_enabled and self.state.focused
                                     and target and self.state.trigger_held
                                     and self.state.entities)
        self.state.timestamp = time.time()
        self._debug_print()
        if self.overlay is not None and self.state.overlay_enabled:
            self.overlay.draw(self.state)
        self.last_tick_ms = (time.perf_counter() - t_start) * 1000.0 if 't_start' in locals() else self.last_tick_ms
        self._frames += 1
        return True

    def cleanup(self) -> None:
        """Destroy only the overlay window (not a master root) and close."""
        if self.overlay is not None:
            self.overlay.destroy()
            self.overlay = None
        if self.proc is not None:
            self.proc.close()
            self.proc = None
        self._base_cache.clear()

    def run(self, frames: int | None = None) -> int:
        if self._tk and self._root is not None:
            def step() -> None:
                if not self.tick():
                    self.cleanup()
                    return
                if frames is not None and self._frames >= frames:
                    self.cleanup()
                    return
                self._root.after(_config.AIMBOT_POLL_MS, step)  # type: ignore[union-attr]
            self._root.after(50, step)
            try:
                self._root.mainloop()  # type: ignore[union-attr]
            except KeyboardInterrupt:
                pass
        else:
            try:
                while frames is None or self._frames < frames:
                    if not self.tick():
                        break
                    time.sleep(_config.AIMBOT_POLL_MS / 1000.0)
            except KeyboardInterrupt:
                pass
        if self.proc is not None:
            self.proc.close()
        return 0

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Crimsonland aimbot + radar overlay")
    ap.add_argument("--demo", action="store_true", help="fake world, no game needed")
    ap.add_argument("--no-overlay", action="store_true")
    ap.add_argument("--debug", action="store_true", help="print debug stats every tick")
    ap.add_argument("--frames", type=int, default=None, help="stop after N ticks (testing)")
    args = ap.parse_args(argv)
    aimbot = Aimbot(demo=args.demo, overlay_enabled=not args.no_overlay, debug=args.debug)
    return aimbot.run(frames=args.frames)

if __name__ == "__main__":
    raise SystemExit(main())