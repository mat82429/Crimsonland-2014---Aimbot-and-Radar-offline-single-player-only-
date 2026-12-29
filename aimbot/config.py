"""Shared configuration for the Option B aimbot / radar overlay.

Stdlib only.  Everything that still has to be discovered by ``scanner.py``
(Phase 2b/2c) is a placeholder: ``None`` means "not found yet" and the code
checks for it before touching memory.  Do not hard-code guesses here.

Arena bounds come from ``unpacked/custom-quests/myset/quest-1.xml``:
``x`` is the position on a 0..1820 area, ``y`` on a 0..1024 area.
See ``phase2-prep.md`` for the PE / AI / spawner findings these defaults
were derived from.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------- paths
# aimbot/ lives directly under the workspace root (D:\\Tools\\Crimsonland_Lab).
def _find_workspace_root() -> Path:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates = [exe_dir, exe_dir.parent, exe_dir.parent.parent,
                      Path.cwd()]
    else:
        candidates = [Path(__file__).resolve().parents[1]]
    for cand in candidates:
        if (cand / "unpacked" / "weapons" / "weapons.xml").is_file():
            return cand
    return candidates[0]


WORKSPACE_ROOT = _find_workspace_root()
UNPACKED_DIR = WORKSPACE_ROOT / "unpacked"
WEAPONS_XML = UNPACKED_DIR / "weapons" / "weapons.xml"
CREATURES_XML = UNPACKED_DIR / "creatures" / "creatures.xml"
CREATURE_VARIANTS_XML = UNPACKED_DIR / "creatures" / "creature-variants.xml"
AI_PLAYER_XML = UNPACKED_DIR / "ai-player.xml"

GAME_DIR = Path(os.environ["CRIMSONLAND_DIR"]) if "CRIMSONLAND_DIR" in os.environ else None
GAME_EXE = GAME_DIR / "Crimsonland.exe"
GAME_DLL = GAME_DIR / "prog.dll"
PROG_XML = GAME_DIR / "prog.xml"

# ---------------------------------------------------------------- process
PROCESS_NAME = "Crimsonland.exe"          # main executable (32-bit PE32)
MODULE_NAMES = ("Crimsonland.exe", "prog.dll")  # both 32-bit PE32, ASLR on
# Preferred bases (from PE headers; ASLR is enabled, so resolve at runtime
# with winmem.get_module_base -- never assume these are the live bases).
PREFERRED_BASE = {"Crimsonland.exe": 0x400000, "prog.dll": 0x10000000}
IMAGE_SIZE = {"Crimsonland.exe": 0x29E000, "prog.dll": 0x281000}

# ---------------------------------------------------------------- arena
ARENA_X_MIN, ARENA_X_MAX = 0.0, 1820.0
ARENA_Y_MIN, ARENA_Y_MAX = 0.0, 1024.0
# Radius (world units) of the "visible" circle drawn around the player on
# the radar.  Enemies outside it get edge ticks/arrows on the circle.
# Placeholder: calibrate against the real camera once the player struct
# is found; prog.xml reference resolution is 960x640.
VIEWPORT_RADIUS_WORLD = 450.0

# ---------------------------------------------------------------- offsets
# Verified live (Phase 2c/2d, see phase2c-structs.md): all static RVAs
# into prog.dll, resolved against the live ASLR base at runtime.
#
# Camera/view model (Phase 2d review -- the previous mapping was wrong):
#   +0x15FE70/+0x15FE74  cam_left / cam_top  (camera top-left, world)
#   +0x160EB0/+0x160EB4  view_w / view_h     (viewport size, world units;
#                        1137.7778 = 640 * 16/9 for 2560x1440)
#   +0x160EA8/+0x160EAC  player_x / player_y == cam + view/2 exactly
# The +0x160EA0/+0x160EA4 pair is a duplicate of cam_left/cam_top, not
# the player.  Chasing creatures have target_x/y == player_x/y, which is
# why the old "aim" offsets were really the player position.
#
# Phase 3 -- true 4-player array (verified live, read-only, 2026-12-27):
#   prog.dll +0x1B9A30, stride 0x3F0, count (i32) at +0x16004C (== 1
#   live).  Slot 0: +0x00 active (i32, == 1), +0x20/+0x24 player_x/y
#   (f32) -- slot 0 read (910.0, 512.0), exactly cam_left+view_w/2 and
#   cam_top+view_h/2 on the same sample, while inactive slots 1..3
#   hold preset (830,432)/(1070,672)/(670,272).  HP (f32) at +0x4C
#   and max_hp at +0x50 -- both 100.0 on every slot (preset values,
#   so +0x4C is taken as hp by field order, +0x48 == 10.0 beside it).
#   PLAYER_X/Y/Hp offsets below are therefore SLOT-RELATIVE (add
#   PLAYER_ARRAY_BASE_OFFSET + slot*PLAYER_STRIDE), not absolute RVAs.
PLAYER_MODULE = "prog.dll"
PLAYER_ARRAY_BASE_OFFSET: Optional[int] = 0x1B9A30  # slot 0 start
PLAYER_COUNT_OFFSET: Optional[int] = 0x16004C        # i32 player count (0..4)
PLAYER_STRIDE: Optional[int] = 0x3F0                # 1008 bytes / player
PLAYER_ACTIVE_OFFSET: Optional[int] = 0x00          # i32 active: != 0
PLAYER_X_OFFSET: Optional[int] = 0x20               # f32 player_x (slot-relative)
PLAYER_Y_OFFSET: Optional[int] = 0x24               # f32 player_y (slot-relative)
PLAYER_HP_OFFSET: Optional[int] = 0x4C              # f32 hp (slot-relative)
PLAYER_MAX_HP_OFFSET: Optional[int] = 0x50          # f32 max_hp (slot-relative)
PLAYER_COUNT_DEFAULT = 4
PLAYER_HP_VERIFIED = True  # +0x4C/+0x50 read 100.0 live; see header note
CAMERA_MODULE = "prog.dll"
CAM_LEFT_OFFSET: Optional[int] = 0x15FE70
CAM_TOP_OFFSET: Optional[int] = 0x15FE74
VIEW_W_OFFSET: Optional[int] = 0x160EB0
VIEW_H_OFFSET: Optional[int] = 0x160EB4
DEFAULT_VIEW_W = 640.0 * 16 / 9            # 1137.7778 world units
DEFAULT_VIEW_H = 640.0                     # world units
AIM_MODULE = "prog.dll"
AIM_ANGLE_OFFSET: Optional[int] = None      # no radians pair found; atan2 used
AIM_X_OFFSET: Optional[int] = 0x160EA8      # == player_x (view centre)
AIM_Y_OFFSET: Optional[int] = 0x160EAC

# ---------------------------------------------------------------- UI state (Phase 3b)
# Screen stack in prog.dll .data -- capstone-verified against the
# Lua bindings (GetActiveScreenName at 0x100ca8f0, 0x100ca7e0):
#   +0x2686BC  i32* array of screen objects (bottom -> top)
#   +0x2686C0  i32 stack count; top of stack is array[count-1]
#   screen object +0x0C  C-string name (e.g. "GameCrimsonland")
# The top screen alone is authoritative: combat is *only* when the
# top is "GameCrimsonland" (Lua pushes GamePopMenu on Pause,
# PickAPerk on level-up, Options/MainMenu/LevelCompleted/...
# for every other modal).  Live proof: stack
# ["GameCrimsonland", "PickAPerk"] (count 2) during a perk pick.
SCREEN_STACK_ARRAY_OFFSET: Optional[int] = 0x2686BC
SCREEN_STACK_COUNT_OFFSET: Optional[int] = 0x2686C0
SCREEN_NAME_OFFSET: Optional[int] = 0x0C
MAX_SCREEN_STACK = 32
COMBAT_SCREEN = "GameCrimsonland"
PAUSE_SCREENS = frozenset({"GamePopMenu"})          # "Game Paused"
PERK_SCREENS = frozenset({"PickAPerk", "PerkUnlocked", "PerkDetails"})
GAMEPLAY_SCREENS = frozenset({COMBAT_SCREEN})

def screen_status(name: str) -> str:
    """combat | paused | perk | menu | unknown -- from the top screen."""
    if name == COMBAT_SCREEN:
        return "combat"
    if name in PAUSE_SCREENS:
        return "paused"
    if name in PERK_SCREENS:
        return "perk"
    if name:
        return "menu"
    return "unknown"

# Phase 3 -- true C++ struct start / allocator capacity (all offsets
# relative to 0x161168, i.e. the old 0x161160 base + 0x08):
#   +0x04 i32 slot_index, +0x08 u8 alloc_byte (== 1),
#   +0x28/+0x2C f32 pos, +0x30/+0x34 f32 vel, +0x48 u8 life_death
#   (0 alive / 1 dead), +0x54/+0x58 f32 hp/max_hp,
#   +0xA0 f32 contact_damage, +0xA4 f32 move_speed,
#   +0xB0 i32 reward_xp, +0xB8 i32 native_type_id, +0x100 i32 flags.
# Alive: alloc_byte == 1 AND life_death == 0 AND hp > 0 AND finite pos.
# The whole limit*0x10C slice is read in ONE bulk ReadProcessMemory
# call per tick (see Aimbot._read_entities).
ENTITY_BASE_MODULE = "prog.dll"
ENTITY_BASE_OFFSET: Optional[int] = 0x161168  # true Slot 0 start (idx 0 at +0x04)
ENTITY_COUNT_OFFSET: Optional[int] = 0x160F44  # int32 pool count (primary)
ENTITY_COUNT_ALT_OFFSET: Optional[int] = 0x160F48  # int32 pool count (secondary/high-water)
ENTITY_COUNT_DEFAULT = 0x480                  # 1152 allocator slots
ENTITY_STRIDE: Optional[int] = 0x10C         # 268 bytes per creature struct
ENTITY_X_OFFSET: Optional[int] = 0x28        # f32 pos_x
ENTITY_Y_OFFSET: Optional[int] = 0x2C        # f32 pos_y
ENTITY_VEL_X_OFFSET: Optional[int] = 0x30    # f32 vel_x
ENTITY_VEL_Y_OFFSET: Optional[int] = 0x34    # f32 vel_y
ENTITY_TARGET_X_OFFSET: Optional[int] = 0x90  # f32 target_x
ENTITY_TARGET_Y_OFFSET: Optional[int] = 0x94  # f32 target_y
ENTITY_ALLOC_OFFSET: Optional[int] = 0x08    # u8 alloc_byte: == 1
ENTITY_LIFE_DEATH_OFFSET: Optional[int] = 0x48  # u8 life_death: 0 alive, 1 dead
ENTITY_HP_OFFSET: Optional[int] = 0x54       # f32 hp
ENTITY_MAX_HP_OFFSET: Optional[int] = 0x58   # f32 max_hp
ENTITY_DAMAGE_OFFSET: Optional[int] = 0xA0   # f32 contact_damage (0.0 on DEN nests)
ENTITY_SPEED_OFFSET: Optional[int] = 0xA4    # f32 move_speed
ENTITY_XP_OFFSET: Optional[int] = 0xB0       # int32 reward_xp (experience_worth)
ENTITY_TYPE_ID_OFFSET: Optional[int] = 0xB8  # int32 native_type_id
ENTITY_FLAGS_OFFSET: Optional[int] = 0x100   # int32 flags: & 4 spawner, & 16 boss
ENTITY_IDX_OFFSET: Optional[int] = 0x04      # int32 slot_index; sanity iff == slot no.
# Back-compat aliases for the pre-Phase-3 names (same semantics, new offsets).
ENTITY_ACTIVE_OFFSET = ENTITY_ALLOC_OFFSET
ENTITY_ALIVE_FLAG_OFFSET = ENTITY_ALLOC_OFFSET
ENTITY_LIFE_STATE_OFFSET = ENTITY_LIFE_DEATH_OFFSET
# Native type ids (exact classification, see classify_entity()).
NEST_TYPE_IDS = frozenset({7, 8, 9})        # DEN_ALIEN / DEN_SPIDER / DEN_LIZARD
SPIDER_BOSS_TYPE_ID = 6
TYPE_NAMES = {7: "DEN_ALIEN", 8: "DEN_SPIDER", 9: "DEN_LIZARD", 6: "SPIDER_BOSS"}

def classify_entity(native_type_id: int, flags: int, max_hp: float, xp: int) -> str:
    """Exact native classification from native_type_id / flags / hp / xp.

    7/8/9 -> "nest"; 6 (SPIDER_BOSS) or (flags & 16) or max_hp >= 4000
    or xp >= 4000 -> "boss"; (flags & 4) -> "spawner"; else "regular".
    Order matters: a nest type wins even if it also carries flag 4.
    """
    try:
        tid = int(native_type_id)
    except (TypeError, ValueError):
        tid = 0
    if tid in NEST_TYPE_IDS:
        return "nest"
    if tid == SPIDER_BOSS_TYPE_ID or (int(flags) & 16) or max_hp >= 4000.0 or int(xp) >= 4000:
        return "boss"
    if int(flags) & 4:
        return "spawner"
    return "regular"
# How entity X/Y are stored once the struct is known.  Keep float32 as the
# scanner default; switch only with evidence.
ENTITY_X_FORMAT = "f32"

def offsets_configured() -> bool:
    """True only when the player array can actually be read."""
    return (PLAYER_ARRAY_BASE_OFFSET is not None and PLAYER_X_OFFSET is not None
            and PLAYER_Y_OFFSET is not None and PLAYER_ACTIVE_OFFSET is not None)

def entity_offsets_configured() -> bool:
    """True only when the entity array can actually be walked."""
    return (
        ENTITY_BASE_OFFSET is not None
        and ENTITY_STRIDE is not None
        and ENTITY_X_OFFSET is not None
        and ENTITY_Y_OFFSET is not None
    )

# ---------------------------------------------------------------- overlay
# Anchor is one of: top-left, top-right, bottom-left, bottom-right.
# The overlay follows the game window (winmem.window_rect); if the game
# window cannot be found it stays at a fixed screen position.
OVERLAY_ANCHOR = "top-right"
OVERLAY_MARGIN_PX = 12
# Size presets for gui.py (total width, total height).  "Auto" is
# the default: its size is computed from the live client_rect (see
# auto_overlay_size below), so a 380x340 radar never covers a
# 1024x600 playfield.  Small/Medium/Large are manual (total) sizes.
OVERLAY_SIZE_PRESETS = {
    "Auto": None,
    "Small": (280, 260),
    "Medium": (380, 340),
    "Large": (520, 460),
}
OVERLAY_WIDTH_PX = 380
OVERLAY_HEIGHT_PX = 340

def overlay_header_height(plot_w: int) -> int:
    return 28 if int(plot_w) < 280 else 34

def overlay_legend_height(plot_w: int, show_legend: bool = True) -> int:
    """Legend strip height, outside the plot: 0 / 20 / 32 px."""
    if not show_legend:
        return 0
    return 20 if int(plot_w) >= 320 else 32

def auto_overlay_size(client_w: int, client_h: int,
                      show_legend: bool = True) -> tuple[int, int, int, int, int, int]:
    """(total_w, total_h, header_h, legend_h, plot_w, plot_h) for Auto.

    plot_w = clamp(round(client_w * 0.20), 190, 500); plot_h keeps
    the true arena aspect (1820:1024); total = header + plot +
    legend.  client_h is accepted for callers that have the full
    client_rect, but the width alone drives the formula.
    """
    try:
        cw = int(client_w)
    except (TypeError, ValueError):
        cw = 0
    if cw <= 0:
        cw = 1280  # fallback: a 256-wide Auto radar
    plot_w = max(190, min(500, round(cw * 0.20)))
    plot_h = round(plot_w * (ARENA_Y_MAX - ARENA_Y_MIN) / (ARENA_X_MAX - ARENA_X_MIN))
    header_h = overlay_header_height(plot_w)
    legend_h = overlay_legend_height(plot_w, show_legend)
    return plot_w, header_h + plot_h + legend_h, header_h, legend_h, plot_w, plot_h
OVERLAY_OPACITY = 0.88          # tkinter '-alpha'
OVERLAY_BG = "#101014"          # near-opaque, layered window key is off-black
OVERLAY_FG = "#e8e8e8"
OVERLAY_COLORS = {
    "player": "#00ff88",        # player dot (radius 5)
    "aim": "#ffff00",           # aim vector / lock line
    "regular": "#ff4444",       # regular enemy dot (radius 4)
    "boss": "#ff8800",          # boss: large double ring
    "nest": "#ff00ff",          # DEN_* spawn nest: diamond outline
    "nest_fill": "#ffea00",     # DEN_* spawn nest: diamond fill
    "spawner": "#ff00ff",       # mobile spawner: square fill
    "spawner_outline": "#ff8800",  # mobile spawner: square outline
    "edge": "#ffffff",          # off-viewport edge ticks/arrows
    "arena": "#00d5ff",         # bright cyan/slate outer border
    "viewport": "#00ffff",      # camera viewport box, dashed
    "target": "#ffff00",
    "legend": "#cccccc",
    "dead": "#444444",
}
OVERLAY_SHOW_LEGEND = True
OVERLAY_SHOW_COUNTS = True

# ---------------------------------------------------------------- hotkeys
# Virtual-key codes (GetAsyncKeyState).  F1/F2 are edge-triggered toggles,
# F8 is an immediate exit -- see aimbot.py KeyTracker usage.
VK_F1, VK_F2, VK_F8 = 0x70, 0x71, 0x77
# Mouse buttons, also polled with GetAsyncKeyState (winmem.key_down).
# VK_RBUTTON is the hold-to-aim gate: when HOLD_RMB_TO_AIM is on, the
# cursor only moves while it is held AND the aimbot is on AND the
# game window is focused (see Aimbot._aim).
VK_LBUTTON, VK_RBUTTON, VK_MBUTTON = 0x01, 0x02, 0x04
VK_XBUTTON1, VK_XBUTTON2 = 0x05, 0x06  # Thumb Back (Mouse 4) / Thumb Forward (Mouse 5)
VK_ESCAPE = 0x1B
HOTKEYS = {"aimbot": VK_F1, "overlay": VK_F2, "exit": VK_F8}
HOLD_RMB_TO_AIM = True  # legacy: True == trigger is RMB, False == Always On
# ---------------------------------------------------------------- aim trigger
# One bound VK gates the cursor (Aimbot._aim).  0 is the Always-On
# sentinel (no key held needed -- focus + alive alone gate it).
AIM_TRIGGER_ALWAYS_ON = 0
# (label, vk) in display order; the GUI combobox uses these verbatim.
AIM_TRIGGER_PRESETS: tuple[tuple[str, int], ...] = (
    ("Right Mouse (RMB)", VK_RBUTTON),
    ("Thumb Back (Mouse 4)", VK_XBUTTON1),
    ("Thumb Forward (Mouse 5)", VK_XBUTTON2),
    ("Left Mouse (LMB)", VK_LBUTTON),
    ("Middle Mouse (MMB)", VK_MBUTTON),
    ("Always On (while focused & alive)", AIM_TRIGGER_ALWAYS_ON),
)
DEFAULT_AIM_TRIGGER_VK = VK_RBUTTON
DEFAULT_AIM_TRIGGER_LABEL = "Right Mouse (RMB)"
TRIGGER_LABEL_TO_VK = dict(AIM_TRIGGER_PRESETS)
TRIGGER_VK_TO_LABEL = {vk: label for label, vk in AIM_TRIGGER_PRESETS}
# VK codes scanned by gui.py "Bind custom key..." (mouse first, then
# the printable / navigation keyboard range).
CUSTOM_BIND_VKS: tuple[int, ...] = (
    VK_LBUTTON, VK_RBUTTON, VK_MBUTTON, VK_XBUTTON1, VK_XBUTTON2,
) + tuple(range(0x08, 0x100))

def trigger_name_for_vk(vk: int) -> str:
    """Display name for a bound VK; custom keys get a stable label."""
    if vk in TRIGGER_VK_TO_LABEL:
        return TRIGGER_VK_TO_LABEL[vk]
    return f"Custom key (VK 0x{vk:02X})"

def is_always_on(vk: int) -> bool:
    return int(vk) == AIM_TRIGGER_ALWAYS_ON
# Target priority for Aimbot.select_target: "closest" (nearest valid
# entity), "nests" (nearest DEN nest first, then closest of the rest),
# or "bosses" (nearest boss first, then closest of the rest).
TARGET_PRIORITIES = ("closest", "nests", "bosses")
TARGET_PRIORITY = "closest"
# Only move the cursor when the game window is foreground (focus check in
# winmem.is_foreground / winmem.find_window).  Keeps the overlay/aimbot
# from stealing the mouse while scanning in another window.
AIMBOT_REQUIRE_FOCUS = True
AIMBOT_POLL_MS = 16  # ~60 FPS GUI / aim tick
AIMBOT_SMOOTHING = 1.0          # 1.0 = instant; <1.0 eases toward target (later)

# ---------------------------------------------------------------- data model
@dataclass
class Entity:
    """One world entity (player, enemy, boss, nest/spawner) on the radar."""
    x: float
    y: float
    kind: str = "regular"       # regular | boss | nest | spawner | player
    hp: float = 0.0
    max_hp: float = 0.0
    variant_id: str = ""        # e.g. "Variant_38", "SpiderBoss", "" if unknown
    type_id: str = ""           # e.g. "SPIDER_BOSS", "DEN_ALIEN" (or str(type enum))
    flags: int = 0
    damage: float = 0.0         # contact_damage (+0xA0), 0.0 on DEN nests
    speed: float = 0.0          # move_speed (+0xA4)
    xp: int = 0                 # reward_xp (+0xB0, experience_worth)
    vel_x: float = 0.0
    vel_y: float = 0.0
    life_death: int = 0         # u8 +0x48: 0 alive, 1 dead
    alloc_byte: int = 0         # u8 +0x08: == 1 allocated
    address: int = 0            # memory address of the struct, 0 in demo mode
    alive: bool = True
    label: str = ""

    @property
    def hp_fraction(self) -> float:
        if not self.max_hp:
            return 0.0
        return max(0.0, min(1.0, self.hp / self.max_hp))

@dataclass
class GameState:
    """Shared snapshot passed between aimbot.py and overlay.py each tick."""
    player: Entity = field(
        default_factory=lambda: Entity(ARENA_X_MAX / 2, ARENA_Y_MAX / 2, "player")
    )
    entities: list[Entity] = field(default_factory=list)
    aim_angle: float = 0.0
    cam_left: float = 0.0        # live camera top-left (prog.dll +0x15FE70)
    cam_top: float = 0.0         # live camera top-left (prog.dll +0x15FE74)
    view_w: float = DEFAULT_VIEW_W  # live viewport size, world units (+0x160EB0)
    view_h: float = DEFAULT_VIEW_H  # live viewport size, world units (+0x160EB4)
    player_x: float = 0.0        # live world position (+0x160EA8) == view centre
    player_y: float = 0.0        # live world position (+0x160EAC)
    aim_x: float = 0.0           # == player_x (view centre)
    aim_y: float = 0.0
    target: Optional[Entity] = None
    aimbot_enabled: bool = False
    overlay_enabled: bool = True
    hold_rmb: bool = True  # legacy mirror: trigger_vk != Always-On
    target_priority: str = "closest"
    rmb_held: bool = False
    trigger_vk: int = DEFAULT_AIM_TRIGGER_VK
    trigger_name: str = DEFAULT_AIM_TRIGGER_LABEL
    trigger_held: bool = False  # bound trigger down (True for Always On)
    player_active: bool = False
    player_hp: float = 0.0
    player_max_hp: float = 0.0
    player_hp_verified: bool = False
    active_screen: str = ""     # top of the screen stack (Phase 3b)
    screen_stack: list[str] = field(default_factory=list)  # bottom -> top
    screen_status: str = "unknown"  # combat | paused | perk | menu | unknown
    paused: bool = False
    perk_menu: bool = False
    gameplay_active: bool = False  # top screen == GameCrimsonland
    suspended: bool = False     # enabled but auto-released by a gate
    suspend_reason: str = ""    # Paused | Perk | Menu | No pool | ...
    pool_limit: int = 0         # clamped max(c1, c2) entity slots scanned
    pool_raw: tuple[int, int] = (0, 0)  # (c1, c2) raw counters
    aiming: bool = False
    focused: bool = False
    process_found: bool = False
    offsets_configured: bool = False
    window_rect: tuple[int, int, int, int] | None = None  # left, top, right, bottom
    timestamp: float = 0.0

    @property
    def counts(self) -> dict[str, int]:
        out = {"regular": 0, "boss": 0, "nest": 0, "spawner": 0}
        for e in self.entities:
            if e.alive and e.kind in out:
                out[e.kind] += 1
        return out