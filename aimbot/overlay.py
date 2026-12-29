"""Transparent, click-through, always-on-top radar/minimap overlay.

Tkinter canvas + Win32 extended styles via ctypes.  The window is
``overrideredirect(True)`` (no title bar / taskbar button), ``-alpha``
from ``config.OVERLAY_OPACITY``, ``-topmost`` True, and -- when the Tk
HWND can be found -- ``WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST |
WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`` is OR-ed into ``GWL_EXSTYLE`` so
mouse clicks pass through to the game and the window never steals focus
(``WS_EX_NOACTIVATE``).  If the HWND lookup fails the Tk flags alone
still give a usable overlay; ``--self-test`` prints which path was used.

Layout: a header strip (status + counts), then the whole arena
(``0..1820 x 0..1024``) scaled into the remaining canvas.  The player is
a dot plus an aim vector; regular enemies are small dots, bosses are
larger double-ring markers, DEN nests are bright diamonds, mobile
spawners are bright squares.  A circle of ``VIEWPORT_RADIUS_WORLD``
world units around the player marks the "visible" area; enemies outside
it get a white edge tick + arrow on the circle boundary pointing
outward (the direction a distant threat comes from).  The active
aimbot target gets a yellow lock line from the player.

``--demo`` needs no game: fake player/enemies/nests move with
sin/cos patrols, the aimbot target is the closest live entity, and the
overlay runs until F8 / window close / ``--frames N`` ticks elapse.
"""

from __future__ import annotations

import argparse
import ctypes
import math
import time
import tkinter as tk
import tkinter.font as tkfont
from ctypes import POINTER, byref, windll
from ctypes.wintypes import DWORD, HWND, LONG, WPARAM

import numpy as np

import config
from config import (
    ARENA_X_MAX, ARENA_X_MIN, ARENA_Y_MAX, ARENA_Y_MIN,
    Entity, GameState, VIEWPORT_RADIUS_WORLD,
)
import winmem

user32 = windll.user32
gdi32 = windll.gdi32

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
# DWM transparency is not used: -alpha is enough and works headless.

user32.GetWindowLongW.restype = LONG
user32.GetWindowLongW.argtypes = [HWND, LONG]
user32.SetWindowLongW.restype = LONG
user32.SetWindowLongW.argtypes = [HWND, LONG, LONG]
user32.GetParent.restype = HWND
user32.GetParent.argtypes = [HWND]
user32.GetAncestor.restype = HWND
user32.GetAncestor.argtypes = [HWND, DWORD]
GA_PARENT, GA_ROOT, GA_ROOTOWNER = 1, 2, 3
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x0001, 0x0002, 0x0010, 0x0020

def _tk_hwnd(root: tk.Tk) -> int | None:
    """Real top-level HWND for a Tk toplevel (Windows).

    With ``overrideredirect(True)``, ``winfo_id()`` returns the inner
    frame HWND, not the top-level window -- applying GWL_EXSTYLE to
    the frame leaves the top-level window without WS_EX_LAYERED, so
    the layered surface never paints and the radar stays black.
    Prefer ``GetAncestor(wid, GA_ROOT)`` (the true top-level window),
    then ``GetParent``, then ``winfo_id()`` itself.
    """
    try:
        wid = int(root.winfo_id())
    except tk.TclError:
        return None
    if not wid:
        return None
    for candidate in (int(user32.GetAncestor(wid, GA_ROOT) or 0),
                      int(user32.GetParent(wid) or 0), wid):
        if candidate and user32.IsWindow(candidate):
            return candidate
    return wid

class RadarOverlay:
    """Radar window: a ``tk.Toplevel`` child when ``master`` is given
    (the gui.py case -- one shared Tk root, no orphan windows), or a
    standalone ``tk.Tk`` root when called directly (aimbot.py /
    --demo).  ``root=`` is kept as a backward-compatible alias for
    ``master=``.  ``self.root`` always names the window itself.
    """

    def __init__(self, master: tk.Misc | None = None, width: int | None = None,
                 height: int | None = None, anchor: str | None = None,
                 root: tk.Misc | None = None, opacity: float | None = None,
                 size_mode: str = "Auto", show_legend: bool | None = None):
        # Explicit width/height => manual size; otherwise Auto (the
        # default) computes from the live client_rect on first reposition.
        self.size_mode = "manual" if (width and height) else (size_mode or "Auto")
        self.width = int(width) if width else config.OVERLAY_WIDTH_PX
        self.height = int(height) if height else config.OVERLAY_HEIGHT_PX
        self.show_legend = config.OVERLAY_SHOW_LEGEND if show_legend is None else bool(show_legend)
        self.anchor = (anchor or config.OVERLAY_ANCHOR).lower()
        self.opacity = float(config.OVERLAY_OPACITY if opacity is None else opacity)
        self.hwnd: int | None = None
        self.style_applied = False
        self._canvas: tk.Canvas | None = None
        self._last_game_rect: tuple[int, int, int, int] | None = None
        self._client_rect: tuple[int, int, int, int] | None = None  # GetClientRect
        self._client_origin: tuple[int, int] | None = None           # ClientToScreen
        self._auto_size: tuple[int, int] | None = None              # last Auto (w, h)
        self.last_position: tuple[int, int, int, int] | None = None  # x, y, w, h
        self.last_bounds: tuple[int, int, int, int] | None = None    # work area used
        parent = master if master is not None else root
        winmem.set_process_dpi_aware()  # before any Tk window is created
        if parent is not None:
            self.root: tk.Toplevel | tk.Tk = tk.Toplevel(parent)
            self.master = parent
        else:
            self.root = tk.Tk()
            self.master = self.root
        self.root.withdraw()  # set style before showing
        self.root.title("Crimsonland radar")
        self.root.overrideredirect(True)
        self.root.geometry(f"{self.width}x{self.height}+0+0")
        try:
            self.root.attributes("-alpha", self.opacity)
        except tk.TclError:
            pass
        try:
            self.root.attributes("-topmost", True)
        except tk.TclError:
            pass
        self.root.configure(bg=config.OVERLAY_BG)
        self._canvas = tk.Canvas(
            self.root, width=self.width, height=self.height,
            bg=config.OVERLAY_BG, highlightthickness=0,
        )
        self._canvas.pack(fill="both", expand=True)
        self.root.deiconify()
        self.root.update_idletasks()
        self._canvas.update_idletasks()
        self._apply_win32_style()
        self.reposition(None)

    def _apply_win32_style(self) -> None:
        # Order matters: -alpha is already set in __init__; flush Tk
        # first so the layered surface exists, then OR the exstyles
        # into the real top-level HWND, then SWP_FRAMECHANGED forces
        # Windows to rebuild the (layered) frame -- without it the
        # surface stays black/unpainted.
        self.root.update_idletasks()
        if self._canvas is not None:
            self._canvas.update_idletasks()
        hwnd = _tk_hwnd(self.root)
        if not hwnd:
            return
        self.hwnd = hwnd
        style = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
        new = style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        if new != style:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new)
            self.style_applied = True
        try:
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        except Exception:
            pass
        self.root.update_idletasks()

    def apply_settings(self, width: int | None = None, height: int | None = None,
                       opacity: float | None = None, anchor: str | None = None,
                       size_mode: str | None = None, show_legend: bool | None = None) -> None:
        """Live resize / opacity / anchor change (gui.py controls)."""
        if size_mode is not None:
            self.size_mode = size_mode
        if show_legend is not None:
            self.show_legend = bool(show_legend)
        if width and height:
            self.size_mode = "manual"
            self.width, self.height = int(width), int(height)
            self._auto_size = None
            if self._canvas is not None:
                self._canvas.config(width=self.width, height=self.height)
        if opacity is not None:
            self.opacity = max(0.05, min(1.0, float(opacity)))
            try:
                self.root.attributes("-alpha", self.opacity)
            except tk.TclError:
                pass
        if anchor:
            self.anchor = anchor.lower()
        try:
            self.root.geometry(f"{self.width}x{self.height}+0+0")
        except tk.TclError:
            pass
        self.reposition_client()

    def set_opacity(self, opacity: float) -> None:
        self.apply_settings(opacity=opacity)

    def resize(self, width: int, height: int) -> None:
        self.apply_settings(width=width, height=height)

    def set_anchor(self, anchor: str) -> None:
        self.apply_settings(anchor=anchor)

    def set_size_mode(self, mode: str) -> None:
        """Auto (client_rect-driven) or manual (last preset size)."""
        if mode.lower() == "auto":
            self.size_mode = "Auto"
            self._auto_size = None
            self.reposition_client()
        else:
            preset = config.OVERLAY_SIZE_PRESETS.get(mode)
            if preset:
                self.resize(preset[0], preset[1])
            else:
                self.size_mode = "manual"

    def set_show_legend(self, value: bool) -> None:
        self.show_legend = bool(value)
        if self.size_mode == "Auto":
            self._auto_size = None  # legend_h changed: recompute total_h
        self.reposition_client()

    def _apply_auto_size(self, client_w: int, client_h: int) -> None:
        """Resize only when the computed (total_w, total_h) changes."""
        tw, th, _hh, _lh, _pw, _ph = config.auto_overlay_size(
            client_w, client_h, self.show_legend)
        if self._auto_size == (tw, th) and self.width == tw and self.height == th:
            return
        self._auto_size = (tw, th)
        self.width, self.height = tw, th
        if self._canvas is not None:
            self._canvas.config(width=tw, height=th)
        try:
            self.root.geometry(f"{tw}x{th}+0+0")
        except tk.TclError:
            pass

    def reposition_client(self, client_rect: tuple[int, int, int, int] | None = None,
                          origin: tuple[int, int] | None = None) -> None:
        """Anchor inside the live client area (ClientToScreen origin).

        Uses origin + (client_w, client_h) -- never window_rect -- so
        in windowed mode the radar sits below the titlebar (pad >= 8
        from the client edges), then clamps strictly inside the
        monitor work area.  With no client info, the work area itself
        is both the anchor bounds and the Auto sizing input.
        """
        if client_rect is not None:
            self._client_rect = client_rect
        if origin is not None:
            self._client_origin = origin
        bounds = winmem.work_area()
        self.last_bounds = bounds
        if (self._client_rect and self._client_origin
                and self._client_rect[2] > self._client_rect[0]
                and self._client_rect[3] > self._client_rect[1]):
            cw = self._client_rect[2] - self._client_rect[0]
            ch = self._client_rect[3] - self._client_rect[1]
            left, top = int(self._client_origin[0]), int(self._client_origin[1])
            right, bottom = left + cw, top + ch
        else:
            left, top, right, bottom = bounds
            cw, ch = right - left, bottom - top
        if self.size_mode == "Auto":
            self._apply_auto_size(cw, ch)
        m = max(config.OVERLAY_MARGIN_PX, 8)
        if self.anchor == "top-left":
            x, y = left + m, top + m
        elif self.anchor == "bottom-left":
            x, y = left + m, bottom - self.height - m
        elif self.anchor == "bottom-right":
            x, y = right - self.width - m, bottom - self.height - m
        else:  # top-right (default)
            x, y = right - self.width - m, top + m
        x, y = winmem.clamp_to_rect(x, y, self.width, self.height, bounds, pad=8)
        self.last_position = (int(x), int(y), int(self.width), int(self.height))
        try:
            self.root.geometry(f"{self.width}x{self.height}+{int(x)}+{int(y)}")
        except tk.TclError:
            pass

    def reposition(self, game_rect: tuple[int, int, int, int] | None = None) -> None:
        """Legacy alias: a rect is treated as client bounds (origin = its corner)."""
        if game_rect:
            self._last_game_rect = game_rect
            if game_rect[2] > game_rect[0] and game_rect[3] > game_rect[1]:
                self.reposition_client(
                    (0, 0, game_rect[2] - game_rect[0], game_rect[3] - game_rect[1]),
                    (game_rect[0], game_rect[1]))
                return
        self.reposition_client()

    def position(self) -> tuple[int, int, int, int] | None:
        """Current (x, y, w, h) as last applied by reposition()."""
        return self.last_position

    # ------------------------------------------------------------- drawing
    def _scale(self) -> float:
        """Marker/font scale vs the 380 px reference, clamped 0.5..1.35."""
        return max(0.5, min(1.35, self.width / 380.0))

    def _header_h(self) -> int:
        return config.overlay_header_height(self.width)

    def _legend_h(self) -> int:
        return config.overlay_legend_height(self.width, self.show_legend)

    def _radar_rect(self) -> tuple[float, float, float, float]:
        """Plot rect: header on top, legend strip below (outside plot)."""
        pad = 4
        top = self._header_h() + pad
        legend_h = self._legend_h()
        bottom = self.height - legend_h - pad if legend_h else self.height - pad
        return pad, float(top), float(self.width - pad), float(max(top + 1, bottom))

    def _legend_rect(self) -> tuple[float, float, float, float] | None:
        if not self._legend_h():
            return None
        return 0.0, float(self.height - self._legend_h()), float(self.width), float(self.height)

    def _world_to_canvas(self, x: float, y: float) -> tuple[float, float]:
        rx0, ry0, rx1, ry1 = self._radar_rect()
        fx = (x - ARENA_X_MIN) / (ARENA_X_MAX - ARENA_X_MIN)
        fy = (y - ARENA_Y_MIN) / (ARENA_Y_MAX - ARENA_Y_MIN)
        return rx0 + fx * (rx1 - rx0), ry0 + fy * (ry1 - ry0)

    def _font(self, size: int, bold: bool = False):
        return ("Consolas", max(6, size), "bold") if bold else ("Consolas", max(6, size))

    def _draw_header(self, c, state: GameState, rx0: float, rx1: float) -> None:
        cnt = state.counts
        narrow = self.width < 290
        s = self._scale()
        # Suspended reasons win over idle/aiming: PAUSED / PERK / MENU.
        if getattr(state, "suspended", False):
            word = ("PAUSED" if getattr(state, "paused", False)
                    else "PERK" if getattr(state, "perk_menu", False)
                    else (state.suspend_reason or "MENU").upper())
        elif state.aiming:
            word = "AIMING"
        else:
            word = "IDLE"
        counts = (f"E:{cnt['regular']} N:{cnt['nest']} S:{cnt['spawner']} B:{cnt['boss']}"
                  if config.OVERLAY_SHOW_COUNTS else "")
        if narrow:
            # One tight line only: no hotkey hint, no overlap at 190-260 px.
            font = self._font(max(7, min(9, round(8 * s))), bold=True)
            left = f"{'ON' if state.aimbot_enabled else 'off'} {word}"
            c.create_text(rx0 + 2, 4, anchor="nw", fill=config.OVERLAY_COLORS["legend"],
                          font=font, text=left)
            if counts:
                c.create_text(rx1 - 2, 4, anchor="ne", fill=config.OVERLAY_COLORS["legend"],
                              font=font, text=counts)
            return
        font_b = self._font(max(8, min(11, round(9 * s))), bold=True)
        font = self._font(max(7, min(11, round(9 * s))))
        c.create_text(rx0 + 2, 4, anchor="nw", fill=config.OVERLAY_COLORS["legend"],
                      font=font_b,
                      text=f"aimbot {'ON' if state.aimbot_enabled else 'off'}  {word}  "
                           f"{'focused' if state.focused else 'unfocused'}")
        if counts:
            c.create_text(rx1 - 2, 4, anchor="ne", fill=config.OVERLAY_COLORS["legend"],
                          font=font_b, text=counts)
            c.create_text(rx1 - 2, 19, anchor="ne", fill=config.OVERLAY_COLORS["legend"],
                          font=font,
                          text=(f"target {state.target.label or state.target.variant_id}"
                                if state.target else "target -"))
        c.create_text(rx0 + 2, 19, anchor="nw", fill=config.OVERLAY_COLORS["legend"],
                      font=self._font(max(7, min(10, round(8 * s)))),
                      text="F1 aim  F2 overlay  F8 exit")

    def _draw_legend(self, c) -> None:
        """Symbol legend in the strip below the plot (never over the map)."""
        rect = self._legend_rect()
        if rect is None:
            return
        x0, y0, x1, y1 = rect
        cols = config.OVERLAY_COLORS
        c.create_rectangle(x0, y0, x1, y1, fill="#0d0f14", outline="#333344", width=1)
        entries = [("You", "player"), ("Enemy", "regular"), ("Nest", "nest"),
                   ("Spawner", "spawner"), ("Boss", "boss"),
                   ("Off-screen", "edge"), ("Target", "target")]
        s = self._scale()
        size = max(7, min(10, round(8 * s))) if self.width >= 320 else 7
        try:
            font = tkfont.Font(family="Consolas", size=size)
        except tk.TclError:
            font = None
        def text_w(txt: str) -> int:
            return int(font.measure(txt)) if font else len(txt) * max(4, round(size * 0.6)) + 2
        rows = 1 if self.width >= 320 else 2
        row_h = (y1 - y0) / rows
        per_row = [entries[:4], entries[4:]] if rows == 2 else [entries]
        icon_r = max(3, min(6, round(5 * s)))
        for row_i, row_entries in enumerate(per_row):
            cy = y0 + row_h * (row_i + 0.5)
            cx = 6.0
            for label, kind in row_entries:
                if cx + 2 * icon_r + 3 + text_w(label) > x1 - 4:
                    break  # never let an entry spill into the next row's space
                self._legend_icon(c, kind, cx + icon_r, cy, icon_r, cols)
                c.create_text(cx + 2 * icon_r + 3, cy, anchor="w",
                              fill=cols["legend"], font=self._font(size), text=label)
                cx += 2 * icon_r + 3 + text_w(label) + 8

    def _legend_icon(self, c, kind: str, cx: float, cy: float, r: int, cols) -> None:
        if kind == "player":
            c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=cols["player"], outline=cols["player"])
        elif kind == "regular":
            c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=cols["regular"], outline=cols["regular"])
        elif kind == "nest":
            c.create_polygon(cx, cy - r, cx + r, cy, cx, cy + r, cx - r, cy,
                             fill=cols.get("nest_fill", "#ffea00"),
                             outline=cols.get("nest", "#ff00ff"), width=1)
        elif kind == "spawner":
            c.create_rectangle(cx - r, cy - r, cx + r, cy + r,
                               fill=cols.get("spawner", "#ff00ff"),
                               outline=cols.get("spawner_outline", "#ff8800"), width=1)
        elif kind == "boss":
            c.create_oval(cx - r - 2, cy - r - 2, cx + r + 2, cy + r + 2,
                          outline=cols["boss"], width=1)
            c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=cols["boss"], outline=cols["boss"])
        elif kind == "edge":
            c.create_line(cx - r - 2, cy, cx + r + 2, cy, fill=cols["edge"], width=1)
            c.create_oval(cx - r, cy - r, cx + r, cy + r, outline=cols["edge"], width=1)
        elif kind == "target":
            c.create_line(cx - r - 2, cy, cx + r + 2, cy, fill=cols["target"], width=1, dash=(2, 2))
            c.create_oval(cx - r, cy - r, cx + r, cy + r, outline=cols["target"], width=1)

    def draw(self, state: GameState) -> None:
        if self._canvas is None:
            return
        try:
            self._draw(state)
        except Exception:
            # Never swallow a draw error silently: a blank radar must
            # be debuggable, so print the traceback once to stderr.
            if not getattr(self, "_draw_error_reported", False):
                self._draw_error_reported = True
                import sys, traceback
                traceback.print_exc(file=sys.stderr)
            raise

    def _draw(self, state: GameState) -> None:
        c = self._canvas
        assert c is not None
        cols = config.OVERLAY_COLORS
        c.delete("all")
        rx0, ry0, rx1, ry1 = self._radar_rect()
        c.create_rectangle(rx0, ry0, rx1, ry1, outline=cols["arena"], width=2)
        # subtle arena grid (every 1/8 of the arena)
        for gx in range(1, 8):
            gx_px = rx0 + (rx1 - rx0) * gx / 8
            c.create_line(gx_px, ry0, gx_px, ry1, fill="#223344", width=1)
        for gy in range(1, 8):
            gy_px = ry0 + (ry1 - ry0) * gy / 8
            c.create_line(rx0, gy_px, rx1, gy_px, fill="#223344", width=1)
        self._draw_header(c, state, rx0, rx1)
        self._draw_legend(c)
        px, py = self._world_to_canvas(state.player.x, state.player.y)
        # live camera viewport rectangle (cam_left, cam_top, view_w, view_h)
        # -- exactly what is on screen, vs. the whole arena.
        vx0 = vy0 = vx1 = vy1 = None
        if state.view_w and state.view_h:
            vx0, vy0 = self._world_to_canvas(state.cam_left, state.cam_top)
            vx1, vy1 = self._world_to_canvas(state.cam_left + state.view_w,
                                             state.cam_top + state.view_h)
            c.create_rectangle(vx0, vy0, vx1, vy1, outline=cols["viewport"],
                               width=2, dash=(6, 3))
        # aim vector from the player dot
        aim_len = max(35.0, min(120.0, 90.0 * self._scale()))
        ax, ay = px + math.cos(state.aim_angle) * aim_len, py + math.sin(state.aim_angle) * aim_len
        c.create_line(px, py, ax, ay, fill=cols["aim"], width=2, dash=(3, 2))
        # entities: inside the viewport rectangle they are drawn in
        # full; outside it, a directional tick + arrow on the rect edge
        # pointing toward the threat (the rect is the on-screen area).
        for ent in state.entities:
            if not ent.alive:
                continue
            ex, ey = self._world_to_canvas(ent.x, ent.y)
            if vx0 is not None and (ex < vx0 or ex > vx1 or ey < vy0 or ey > vy1):
                ang = math.atan2(ent.y - state.player.y, ent.x - state.player.x)
                bx = min(max(ex, vx0), vx1)
                by = min(max(ey, vy0), vy1)
                if bx == ex and by == ey:
                    bx, by = px, py
                tick = max(6.0, min(14.0, 10.0 * self._scale()))
                er = max(3, min(6, round(4 * self._scale())))
                c.create_line(bx, by, bx + math.cos(ang) * tick, by + math.sin(ang) * tick,
                              fill=cols["edge"], width=2)
                c.create_oval(bx - er, by - er, bx + er, by + er, outline=cols["edge"], width=2)
                continue
            colour = cols.get(ent.kind, cols["regular"])
            if ent.kind == "nest":
                s = max(6, min(14, round(11 * self._scale())))
                c.create_polygon(ex, ey - s, ex + s, ey, ex, ey + s, ex - s, ey,
                                 fill=cols.get("nest_fill", "#ffea00"),
                                 outline=cols.get("nest", "#ff00ff"), width=2)
            elif ent.kind == "spawner":
                s = max(4, min(10, round(7 * self._scale())))
                c.create_rectangle(ex - s, ey - s, ex + s, ey + s,
                                   fill=cols.get("spawner", "#ff00ff"),
                                   outline=cols.get("spawner_outline", "#ff8800"), width=2)
            elif ent.kind == "boss":
                outer = max(6, min(14, round(10 * self._scale())))
                inner = max(3, min(8, round(5 * self._scale())))
                c.create_oval(ex - outer, ey - outer, ex + outer, ey + outer, outline=colour, width=2)
                c.create_oval(ex - inner, ey - inner, ex + inner, ey + inner, fill=colour, outline=colour)
            else:
                rr = max(2, min(6, round(4 * self._scale())))
                c.create_oval(ex - rr, ey - rr, ex + rr, ey + rr,
                              fill=colour, outline=colour)
            if ent.max_hp:
                bar_w = max(6.0, min(14.0, 10.0 * self._scale()))
                c.create_line(ex - bar_w / 2, ey + 7, ex + bar_w / 2, ey + 7,
                              fill=cols["dead"], width=2)
                c.create_line(ex - bar_w / 2, ey + 7,
                              ex - bar_w / 2 + bar_w * ent.hp_fraction, ey + 7,
                              fill=colour, width=2)
        # player + target lock
        pr = max(3, min(8, round(5 * self._scale())))
        c.create_oval(px - pr, py - pr, px + pr, py + pr, fill=cols["player"], outline=cols["player"])
        if state.target and state.target.alive:
            tx, ty = self._world_to_canvas(state.target.x, state.target.y)
            c.create_line(px, py, tx, ty, fill=cols["target"], width=1, dash=(4, 3))
            tr = max(4, min(10, round(7 * self._scale())))
            c.create_oval(tx - tr, ty - tr, tx + tr, ty + tr, outline=cols["target"], width=1)
        self.root.update_idletasks()
        self._canvas.update_idletasks()

    def show(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
        except tk.TclError:
            pass

    def hide(self) -> None:
        try:
            self.root.withdraw()
        except tk.TclError:
            pass

    def destroy(self) -> None:
        # Only this window: when the overlay is a Toplevel child of the
        # gui.py root, destroying it must not kill the control panel.
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self._canvas = None

# ---------------------------------------------------------------- demo data
def demo_state(t: float, rng: np.random.Generator | None = None) -> GameState:
    """Fake moving world for ``--demo``: no game, no offsets needed.

    Player circles the arena centre; enemies patrol with sin/cos offsets;
    one boss, one nest and one spawner are included, and two enemies
    stay deliberately outside the viewport radius so edge ticks show.
    """
    cx, cy = ARENA_X_MAX / 2, ARENA_Y_MAX / 2
    player = Entity(cx + 220 * math.cos(t * 0.35), cy + 160 * math.sin(t * 0.35),
                    kind="player", hp=100, max_hp=100)
    entities: list[Entity] = []
    def patrol(seed: float, radius: float, speed: float, kind: str, **kw) -> Entity:
        return Entity(
            cx + radius * math.cos(t * speed + seed),
            cy + radius * 0.6 * math.sin(t * speed * 1.3 + seed),
            kind=kind, **kw,
        )
    entities.append(patrol(0.0, 120, 0.7, "regular", hp=60, max_hp=70, variant_id="Variant_10", type_id="SPIDER1"))
    entities.append(patrol(2.1, 260, 0.5, "regular", hp=20, max_hp=68, variant_id="Variant_13", type_id="ALIEN"))
    entities.append(patrol(4.2, 520, 0.4, "regular", hp=90, max_hp=90, variant_id="Variant_30", type_id="LIZARD"))  # outside viewport
    entities.append(patrol(1.1, 180, 0.55, "boss", hp=3800, max_hp=4500, variant_id="Variant_38", type_id="SPIDER_BOSS", label="SpiderBoss"))
    entities.append(Entity(350.0, 250.0, kind="nest", hp=700, max_hp=1000, variant_id="Variant_45", type_id="DEN_ALIEN", label="DEN_ALIEN"))
    entities.append(Entity(1500.0, 800.0, kind="spawner", hp=2000, max_hp=3000, variant_id="Variant_74", type_id="MAGGOT", label="Maggot"))
    # closest live target (aimbot rule, lead prediction not included)
    best, best_d = None, float("inf")
    for ent in entities:
        if ent.alive:
            d = math.hypot(ent.x - player.x, ent.y - player.y)
            if d < best_d:
                best, best_d = ent, d
    angle = math.atan2(best.y - player.y, best.x - player.x) if best else 0.0
    # Camera centred on the demo player, with the live default view size.
    return GameState(player=player, entities=entities, aim_angle=angle,
                     target=best, aimbot_enabled=True, focused=True,
                     process_found=False, offsets_configured=False,
                     cam_left=player.x - 1137.7778 / 2,
                     cam_top=player.y - 640.0 / 2,
                     view_w=1137.7778, view_h=640.0,
                     player_x=player.x, player_y=player.y,
                     timestamp=t)

def run_demo(frames: int | None = None, width: int | None = None,
             height: int | None = None) -> int:
    overlay = RadarOverlay(width=width, height=height)
    print(f"overlay HWND={overlay.hwnd} exstyle_applied={overlay.style_applied} "
          f"anchor={overlay.anchor} {overlay.width}x{overlay.height}")
    keys = winmem.KeyTracker(config.HOTKEYS["exit"])
    ticks = 0
    def tick() -> None:
        nonlocal ticks
        ticks += 1
        state = demo_state(time.time())
        overlay.draw(state)
        if keys.pressed(config.HOTKEYS["exit"]):
            overlay.destroy()
            return
        if frames is not None and ticks >= frames:
            overlay.destroy()
            return
        overlay.root.after(config.AIMBOT_POLL_MS, tick)
    overlay.root.after(50, tick)
    try:
        overlay.root.mainloop()
    except KeyboardInterrupt:
        pass
    return 0

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Crimsonland radar overlay")
    ap.add_argument("--demo", action="store_true", help="fake moving entities, no game needed")
    ap.add_argument("--frames", type=int, default=None, help="demo: stop after N ticks (testing)")
    ap.add_argument("--width", type=int, default=None)
    ap.add_argument("--height", type=int, default=None)
    ap.add_argument("--self-test", action="store_true", help="draw one demo frame and exit")
    args = ap.parse_args()
    if args.self_test:
        overlay = RadarOverlay(width=args.width, height=args.height)
        overlay.draw(demo_state(0.0))
        print(f"self-test OK: HWND={overlay.hwnd} exstyle_applied={overlay.style_applied}")
        overlay.destroy()
        raise SystemExit(0)
    if args.demo:
        raise SystemExit(run_demo(frames=args.frames, width=args.width, height=args.height))
    ap.error("--demo (or --self-test) is required; the live loop lives in aimbot.py")