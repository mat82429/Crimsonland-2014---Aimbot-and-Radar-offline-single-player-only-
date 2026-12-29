"""Desktop control panel for the Option B aimbot (dark tkinter, stdlib only).

    py gui.py                 # waits for Crimsonland.exe
    py gui.py --demo          # fake world + animated radar, no game needed
    py gui.py --demo --frames 5

One shared tick loop: this window is the only ``tk.Tk`` root; the
radar is a managed ``tk.Toplevel`` child created by ``RadarOverlay``
(``master=root``), so closing the panel -- or F8 -- destroys the
child first and then the root, leaving no orphan windows.  The loop
is driven from ``root.after`` (``Aimbot.tick``), the same 30 ms tick
``aimbot.py`` uses.

Hotkeys F1 / F2 / F8 are polled inside ``Aimbot.tick`` (edge
detected); the checkboxes / dropdown are synced back to the
``Aimbot`` state on every GUI refresh, and the GUI variables are
synced from the state in the other direction, so clicking a control
and pressing its hotkey stay in step.  RMB hold is polled with
``GetAsyncKeyState(VK_RBUTTON)`` each tick (see ``Aimbot._aim``).

Overlay settings (corner, opacity, size preset) call
``RadarOverlay.apply_settings`` live -- no restart.  ``Demo Mode``
toggles the fake world on/off at runtime.
"""

from __future__ import annotations

import argparse
import math
import tkinter as tk
from tkinter import ttk

import config
from config import (
    AIM_TRIGGER_PRESETS, CUSTOM_BIND_VKS, OVERLAY_SIZE_PRESETS,
    TARGET_PRIORITIES, VK_ESCAPE, VK_RBUTTON,
)
import winmem
from aimbot import Aimbot

# Dark theme palette (ttk styles are local to this window).
BG = "#14161c"
PANEL = "#1d2029"
FG = "#e8e8e8"
DIM = "#9aa0b0"
ACCENT = "#00ff88"
WARN = "#ffcc00"
BAD = "#ff5555"

PRIORITY_LABELS = {
    "closest": "Closest enemy",
    "nests": "Spawn nests first",
    "bosses": "Bosses first",
}
LABEL_TO_PRIORITY = {v: k for k, v in PRIORITY_LABELS.items()}

class ControlPanel:
    def __init__(self, demo: bool = False, debug: bool = False,
                 frames: int | None = None, overlay_enabled: bool = True):
        self.frames = frames
        self._done = False
        winmem.set_process_dpi_aware()  # before tk.Tk(): physical == Tk pixels
        self.root = tk.Tk()
        self.root.title("Crimsonland Aimbot")
        self.root.configure(bg=BG)
        self.root.resizable(True, True)
        self._theme()
        # Aimbot owns the GameState + the overlay Toplevel.  on_change
        # is a no-op here because _refresh() polls the state anyway;
        # the callback exists so Aimbot stays GUI-agnostic.
        self.aimbot = Aimbot(demo=demo, overlay_enabled=overlay_enabled,
                             debug=debug, master=self.root)
        if not overlay_enabled:
            self.aimbot.state.overlay_enabled = False
        self._build()
        # Initialise the controls from the Aimbot's defaults.
        self.aimbot_var.set(self.aimbot.state.aimbot_enabled)
        self.trigger_var.set(self.aimbot.state.trigger_name)
        self.overlay_var.set(self.aimbot.state.overlay_enabled)
        self.demo_var.set(self.aimbot.demo)
        self.priority_var.set(PRIORITY_LABELS[self.aimbot.target_priority])
        self.anchor_var.set(config.OVERLAY_ANCHOR)
        self.opacity_var.set(config.OVERLAY_OPACITY)
        self.size_var.set("Auto")
        if self.aimbot.overlay is not None:
            self.aimbot.overlay.set_size_mode("Auto")
            self.aimbot.overlay.set_show_legend(True)
            self.aimbot.overlay.apply_settings(
                opacity=config.OVERLAY_OPACITY, anchor=config.OVERLAY_ANCHOR)
            pos = self.aimbot.overlay.position()
            bounds = self.aimbot.overlay.last_bounds or winmem.work_area()
            print(f"radar position (x, y, w, h)={pos} within work area {bounds}"
                  f" (screen {winmem._screen_size()})")
        self.root.protocol("WM_DELETE_WINDOW", self.shutdown)
        # Auto-fit: size the window to its requested size after every
        # widget is packed, so Status / Controls / Overlay / Live /
        # Emergency Stop are never clipped (a fixed 430x560 cut the
        # bottom section and the right edge of the status lines).
        self.root.update_idletasks()
        w = max(430, self.root.winfo_reqwidth() + 24)
        h = self.root.winfo_reqheight() + 24
        self.root.geometry(f"{w}x{h}")
        self._step()

    # ------------------------------------------------------------ theme
    def _theme(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=FG, font=("Consolas", 10))
        style.configure("Panel.TLabel", background=PANEL, foreground=FG, font=("Consolas", 10))
        style.configure("Head.TLabel", background=PANEL, foreground=ACCENT,
                        font=("Consolas", 11, "bold"))
        style.configure("TCheckbutton", background=BG, foreground=FG, font=("Consolas", 10))
        style.configure("TRadiobutton", background=BG, foreground=FG, font=("Consolas", 10))
        # Dark combobox: field + popup readable on dark (never
        # white-on-white).  clam renders the dropdown list with the
        # same fieldbackground/select colours.
        style.configure("TCombobox", font=("Consolas", 10), fieldbackground=PANEL,
                        background=PANEL, foreground=FG, selectbackground="#2f6b45",
                        selectforeground="white", padding=4, arrowcolor=FG)
        style.map("TCombobox", fieldbackground=[("readonly", PANEL), ("disabled", PANEL)],
                  background=[("readonly", PANEL)], foreground=[("readonly", FG)])
        style.configure("Trigger.TButton", background="#26304a", foreground="white",
                        font=("Consolas", 10, "bold"), padding=6)
        style.configure("Accent.TButton", background="#1f5c38", foreground="white",
                        font=("Consolas", 10, "bold"), padding=6)
        style.configure("Danger.TButton", background="#7a2020", foreground="white",
                        font=("Consolas", 10, "bold"), padding=6)
        style.configure("TScale", background=BG, foreground=FG)

    def _section(self, parent, title: str) -> ttk.Frame:
        frame = ttk.Frame(parent, style="Panel.TFrame", padding=10)
        frame.pack(fill="x", padx=10, pady=(10, 0))
        ttk.Label(frame, text=title, style="Head.TLabel").pack(anchor="w")
        return frame

    def _label(self, parent, text: str, style: str = "Panel.TLabel") -> ttk.Label:
        label = ttk.Label(parent, text=text, style=style)
        label.pack(anchor="w", fill="x")
        return label

    # ------------------------------------------------------------ build
    def _build(self) -> None:
        # Status
        status = self._section(self.root, "STATUS")
        self.status_game = self._label(status, "Game: Waiting for game")
        self.status_focus = self._label(status, "Window focused: No")
        self.status_offsets = self._label(status, "Offsets configured: Missing — Demo available")
        self.status_mode = self._label(status, "Mode: Real")

        # Controls
        controls = self._section(self.root, "CONTROLS")
        self.aimbot_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(controls, text="Aimbot ON/OFF  (F1)",
                        variable=self.aimbot_var,
                        command=self._on_aimbot).pack(anchor="w", fill="x")
        # Aim Trigger: preset combobox (dark) + custom bind capture.
        # No embedded radar preview -- the radar is the overlay only.
        ttk.Label(controls, text="Aim Trigger:", style="Panel.TLabel").pack(anchor="w", pady=(8, 0))
        self.trigger_var = tk.StringVar(value=config.DEFAULT_AIM_TRIGGER_LABEL)
        self.trigger_box = ttk.Combobox(
            controls, textvariable=self.trigger_var, state="readonly",
            values=[label for label, _vk in AIM_TRIGGER_PRESETS])
        self.trigger_box.pack(fill="x", pady=(2, 0))
        self.trigger_box.bind("<<ComboboxSelected>>", lambda _e: self._on_trigger())
        ttk.Button(controls, text="Bind custom key...", style="Trigger.TButton",
                   command=self._start_bind_capture).pack(fill="x", pady=(6, 0))
        self.bind_hint = ttk.Label(controls, text="", style="Panel.TLabel")
        self.bind_hint.pack(anchor="w", fill="x")
        self.always_hint = ttk.Label(
            controls, text="⚠ Always on: press F1 or Alt-Tab to release",
            style="Panel.TLabel")
        self.always_hint.pack(anchor="w", fill="x")
        self._bind_listening = False
        self._bind_initial: set[int] = set()
        ttk.Label(controls, text="Target priority:", style="Panel.TLabel").pack(anchor="w", pady=(6, 0))
        self.priority_var = tk.StringVar(value="Closest enemy")
        for label in PRIORITY_LABELS.values():
            ttk.Radiobutton(controls, text=label, variable=self.priority_var,
                            value=label, command=self._on_priority).pack(anchor="w")
        self.overlay_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(controls, text="Minimap Overlay ON/OFF  (F2)",
                        variable=self.overlay_var,
                        command=self._on_overlay).pack(anchor="w", fill="x", pady=(6, 0))
        self.demo_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(controls, text="Demo Mode (no game needed)",
                        variable=self.demo_var,
                        command=self._on_demo).pack(anchor="w", fill="x")

        # Overlay settings
        overlay = self._section(self.root, "OVERLAY")
        ttk.Label(overlay, text="Corner:", style="Panel.TLabel").pack(anchor="w")
        self.anchor_var = tk.StringVar(value=config.OVERLAY_ANCHOR)
        anchor_box = ttk.Combobox(overlay, textvariable=self.anchor_var, state="readonly",
                                  values=["top-right", "top-left", "bottom-right", "bottom-left"])
        anchor_box.pack(fill="x", pady=(2, 6))
        anchor_box.bind("<<ComboboxSelected>>", lambda _e: self._on_anchor())
        ttk.Label(overlay, text="Opacity (0.4–1.0):", style="Panel.TLabel").pack(anchor="w")
        self.opacity_var = tk.DoubleVar(value=config.OVERLAY_OPACITY)
        opacity = ttk.Scale(overlay, from_=0.4, to=1.0, orient="horizontal",
                            variable=self.opacity_var, length=300)
        opacity.pack(fill="x", pady=(2, 6))
        opacity.bind("<ButtonRelease-1>", lambda _e: self._on_opacity())
        ttk.Label(overlay, text="Size preset:", style="Panel.TLabel").pack(anchor="w")
        self.size_var = tk.StringVar(value="Auto")
        size_box = ttk.Combobox(overlay, textvariable=self.size_var, state="readonly",
                                values=list(OVERLAY_SIZE_PRESETS))
        size_box.pack(fill="x", pady=(2, 6))
        size_box.bind("<<ComboboxSelected>>", lambda _e: self._on_size())
        self.legend_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(overlay, text="Show radar legend", style="TCheckbutton",
                        variable=self.legend_var, command=self._on_show_legend).pack(anchor="w", pady=(2, 6))

        # Live counters
        live = self._section(self.root, "LIVE")
        self.live_player = self._label(live, "Player: (—, —)")
        self.live_counts = self._label(live, "Regular: 0   Nests: 0   Spawners: 0   Bosses: 0")
        self.live_trigger = self._label(live, "Trigger: Right Mouse (RMB) — Idle")
        self.live_screen = self._label(live, "Screen: — (gameplay: —)")
        self.live_pool = self._label(live, "Pool: limit 0 • alive 0")
        self.live_target = self._label(live, "Target: —")
        # Back-compat alias (older code referenced live_rmb).
        self.live_rmb = self.live_trigger

        # Emergency stop
        stop = ttk.Frame(self.root, style="TFrame")
        stop.pack(fill="x", padx=10, pady=12)
        ttk.Button(stop, text="Emergency Stop  (F8)", style="Danger.TButton",
                   command=self.shutdown).pack(fill="x")

    # ------------------------------------------------------------ callbacks
    def _on_aimbot(self) -> None:
        self.aimbot.set_aimbot_enabled(self.aimbot_var.get())

    def _on_trigger(self) -> None:
        self.aimbot.set_trigger_by_label(self.trigger_var.get())

    # ------------------------------------------------ custom bind capture
    def _start_bind_capture(self) -> None:
        """Listen for the next mouse button / key (Esc cancels)."""
        if self._bind_listening:
            return
        self._bind_listening = True
        # Ignore keys already held from the button click itself.
        self._bind_initial = {vk for vk in CUSTOM_BIND_VKS if winmem.key_down(vk)}
        self.bind_hint.config(text="Press a mouse button or key... (Esc to cancel)")
        try:
            self.trigger_box.configure(state="disabled")
        except tk.TclError:
            pass

    def _stop_bind_capture(self) -> None:
        self._bind_listening = False
        self.bind_hint.config(text="")
        try:
            self.trigger_box.configure(state="readonly")
        except tk.TclError:
            pass

    def _poll_bind_capture(self) -> None:
        if not self._bind_listening:
            return
        for vk in CUSTOM_BIND_VKS:
            if vk not in self._bind_initial and winmem.key_down(vk):
                self._stop_bind_capture()
                if vk == VK_ESCAPE:
                    self.trigger_var.set(self.aimbot.state.trigger_name)
                else:
                    name = config.trigger_name_for_vk(vk)
                    # trigger_name_for_vk gives the preset label for
                    # preset VKs and a stable "Custom key (VK 0x..)"
                    # label otherwise; set_trigger keeps it verbatim.
                    self.aimbot.set_trigger(vk, name=name)
                    self.trigger_var.set(name)
                return

    def _on_priority(self) -> None:
        self.aimbot.set_priority(LABEL_TO_PRIORITY[self.priority_var.get()])

    def _on_overlay(self) -> None:
        self.aimbot.set_overlay_enabled(self.overlay_var.get())

    def _on_demo(self) -> None:
        self.aimbot.set_demo(self.demo_var.get())

    def _on_anchor(self) -> None:
        if self.aimbot.overlay is not None:
            self.aimbot.overlay.set_anchor(self.anchor_var.get())

    def _on_opacity(self) -> None:
        if self.aimbot.overlay is not None:
            self.aimbot.overlay.set_opacity(float(self.opacity_var.get()))

    def _on_size(self) -> None:
        if self.aimbot.overlay is not None:
            self.aimbot.overlay.set_size_mode(self.size_var.get())

    def _on_show_legend(self) -> None:
        if self.aimbot.overlay is not None:
            self.aimbot.overlay.set_show_legend(self.legend_var.get())

    # ------------------------------------------------------------ loop
    def _step(self) -> None:
        if self._done:
            return
        self._poll_bind_capture()
        try:
            alive = self.aimbot.tick()
        except Exception:
            # Never silently swallow a tick error (e.g. a draw
            # AttributeError) -- print the traceback once, keep looping.
            if not getattr(self, "_tick_error_reported", False):
                self._tick_error_reported = True
                import sys, traceback
                traceback.print_exc(file=sys.stderr)
            alive = True
        if not alive:
            self.shutdown()
            return
        if self.frames is not None and self.aimbot._frames >= self.frames:
            self.shutdown()
            return
        try:
            self._refresh()
        except Exception:
            if not getattr(self, "_refresh_error_reported", False):
                self._refresh_error_reported = True
                import sys, traceback
                traceback.print_exc(file=sys.stderr)
        self.root.after(config.AIMBOT_POLL_MS, self._step)

    def _refresh(self) -> None:
        st = self.aimbot.state
        # Sync controls from the state (F1/F2 hotkeys changed it).
        if self.aimbot_var.get() != st.aimbot_enabled:
            self.aimbot_var.set(st.aimbot_enabled)
        if not self._bind_listening and self.trigger_var.get() != st.trigger_name:
            self.trigger_var.set(st.trigger_name)
        if self.overlay_var.get() != st.overlay_enabled:
            self.overlay_var.set(st.overlay_enabled)
        if self.demo_var.get() != self.aimbot.demo:
            self.demo_var.set(self.aimbot.demo)
        if self.priority_var.get() != PRIORITY_LABELS.get(st.target_priority, "Closest enemy"):
            self.priority_var.set(PRIORITY_LABELS.get(st.target_priority, "Closest enemy"))
        # Status
        if st.process_found and self.aimbot.pid:
            info = winmem.get_module_info(self.aimbot.pid, "prog.dll")
            base = f"prog.dll base 0x{info[0]:08X}" if info else "prog.dll base ?"
            self.status_game.config(text=f"Game attached: Crimsonland.exe PID {self.aimbot.pid} ({base})")
        elif self.aimbot.demo:
            self.status_game.config(text="Game: Demo mode (no game attached)")
        else:
            self.status_game.config(text="Game: Waiting for game")
        self.status_focus.config(text=f"Window focused: {'Yes' if st.focused else 'No'}")
        self.status_offsets.config(text="Offsets configured: Yes" if st.offsets_configured
                                   else "Offsets configured: Missing — Demo available")
        self.status_mode.config(text=f"Mode: {'Demo' if self.aimbot.demo else 'Real'}")
        # Live counters
        self.live_player.config(text=f"Player: ({st.player_x:.1f}, {st.player_y:.1f})  "
                                   f"camera: ({st.cam_left:.1f}, {st.cam_top:.1f})  view: {st.view_w:.1f}x{st.view_h:.1f}")
        c = st.counts
        self.live_counts.config(text=f"Regular: {c['regular']}   Nests: {c['nest']}   "
                                     f"Spawners: {c['spawner']}   Bosses: {c['boss']}")
        if st.aiming:
            status = "Aiming"
        elif st.suspended:
            status = f"Suspended ({st.suspend_reason or 'Menu/Paused'})"
        else:
            status = "Idle"
        self.live_trigger.config(
            text=f"Trigger: {st.trigger_name} — {status}"
            + (" (held)" if st.trigger_held else "")
            + (" (Always On)" if config.is_always_on(st.trigger_vk) else ""))
        stack = " -> ".join(s for s in st.screen_stack if s) or "-"
        self.live_screen.config(text=f"Screen: {st.active_screen or '-'} ({st.screen_status}) "
                                f"stack [{stack}] gameplay: {'Yes' if st.gameplay_active else 'No'}")
        self.live_pool.config(text=f"Pool: limit {st.pool_limit} • alive {len(st.entities)} "
                              f"• player active={st.player_active} hp={st.player_hp:.1f}")
        # Always-On warning: visible only for the Always On trigger.
        try:
            if config.is_always_on(st.trigger_vk):
                self.always_hint.pack(anchor="w", fill="x", after=self.bind_hint)
            else:
                self.always_hint.pack_forget()
        except tk.TclError:
            pass
        if st.target:
            dist = math.hypot(st.target.x - st.player.x, st.target.y - st.player.y)
            self.live_target.config(text=f"Target: {st.target.label or st.target.variant_id or st.target.type_id or '?'}  "
                                         f"distance {dist:.1f}  ({st.target.x:.1f}, {st.target.y:.1f})")
        else:
            self.live_target.config(text="Target: —")

    def shutdown(self) -> None:
        if self._done:
            return
        self._done = True
        self.aimbot.cleanup()  # overlay Toplevel first, then the process
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self) -> int:
        try:
            self.root.mainloop()
        except KeyboardInterrupt:
            pass
        return 0

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Crimsonland aimbot control panel")
    ap.add_argument("--demo", action="store_true", help="fake world, no game needed")
    ap.add_argument("--no-overlay", action="store_true", help="start with the radar hidden (F2 toggles it)")
    ap.add_argument("--debug", action="store_true", help="print debug stats every tick")
    ap.add_argument("--frames", type=int, default=None, help="stop after N ticks (testing)")
    args = ap.parse_args(argv)
    panel = ControlPanel(demo=args.demo, debug=args.debug, frames=args.frames,
                         overlay_enabled=not args.no_overlay)
    return panel.run()

if __name__ == "__main__":
    raise SystemExit(main())