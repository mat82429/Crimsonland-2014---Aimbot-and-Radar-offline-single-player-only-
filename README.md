# Crimsonland (2014) — External Radar Overlay & Aimbot (Learning Project)

An open-source, **strictly offline / single-player** educational tool for **Crimsonland (2014) v1.3.1.8** written in Python (`ctypes`, `tkinter`, `numpy`). It reads live game state (`ReadProcessMemory`, strictly read-only — never writes to process memory or patches game files) to draw a transparent, click-through minimap radar and provide an optional trigger-gated mouse aimbot.

> **Disclaimer:** This project is for **offline single-player learning and reverse-engineering study only**. Do **not** use it with online leaderboards or submit modified runs. No game assets or copyrighted binaries are included.

## Screenshots

<img width="2559" height="1439" alt="Aimbot_Screenshjot" src="https://github.com/user-attachments/assets/ce077a2e-4bfc-4c01-94dd-48244cdf36c7" />
<img width="427" height="973" alt="Aimbot_Gui" src="https://github.com/user-attachments/assets/91c55e51-7b03-45a2-ac62-822f033117ce" />

## Why I actually built this

Sure, it started as a reverse-engineering learning project — **but mainly I was just tired of standing around at the end of every level waiting for that one last, painfully slow bug to finally waddle onto my screen.**

With the full-arena radar (plus the white off-screen direction ticks clinging to the camera box so you can spot lurkers outside your view), I can now politely sprint straight over to greet it myself instead. And well… **since I already had all the coordinates open anyway, I figured I might as well see if I could bolt on an aimbot too.** Quality of life: saved.

---

## Features

- **Read-only memory reader (WoW64 / ASLR-safe):** Resolves the live `prog.dll` base via `CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32)` and reads the entire active creature pool in one bulk `ReadProcessMemory` call (**~0.47 ms/tick, ~60 FPS**).
- **Zero-ghost filtering:** Uses the engine's pool high-water mark (`prog.dll + 0x160F44`), allocation/active flags, dying state decay (`life_state >= 15.5`), and `hp > 0` so corpses and leftover slots from previous Survival/Quest rounds never appear.
- **Exact entity classification:** Separates regular enemies, stationary **DEN spawn nests**, **mobile spawners**, and **bosses** using native type IDs, bitmask flags, damage, HP, and XP.
- **Responsive transparent radar overlay (`Auto` scaling):**
  - Click-through, always-on-top, non-activating Win32 layered `tk.Toplevel` window (anchored strictly inside the game's `client_rect`, below the titlebar).
  - Scales proportionally with any game resolution (`800×600` → `4K`) while preserving the `1820:1024` arena aspect ratio.
  - Shows arena bounds, live camera viewport box, player + aim vector, enemy/nest/spawner/boss markers, off-screen direction ticks, target-lock line, and a toggleable compact symbol legend outside the map area.
- **Safe, configurable aimbot:**
  - Trigger options: `Right Mouse (RMB)` *(default)*, `Mouse 4` / `Mouse 5` (thumb buttons), `LMB`, `MMB`, `Always On`, or **bind any custom mouse/keyboard key**.
  - **6 safety gates** before moving the cursor: Aimbot enabled (`F1`), game window focused (`GetForegroundWindow`), target inside client rect, `pool_count > 0`, player active & `hp > 0`, and **active combat screen only** (reads `GetActiveScreenName`'s screen stack so the cursor auto-releases instantly during **Perk selection**, **Pause**, and **Main Menu**).
- **Dark control panel GUI** with live counters, target priority selector (`Closest`, `Spawn nests first`, `Bosses first`), overlay corner/opacity/size controls, Demo mode, and global emergency stop (`F8`).

---

## Requirements & Tested Version

- **OS:** Windows 11 (Windowed or Borderless Windowed mode required for Win32 layered overlays)
- **Game:** Crimsonland (2014) **v1.3.1.8** *(RVAs are specific to this build; other builds require re-analysis)*
- **From source:** Python 3.10+ (tested on 3.13) with `numpy` (`tkinter` and `ctypes` are stdlib)

---

## Usage

### Option 1: Run from source (recommended)
```powershell
cd aimbot
python gui.py
```

Demo mode (no game required):
```powershell
python gui.py --demo
```

### Option 2: Prebuilt Windows executable
Download `CrimsonlandAimbot.exe` from the **Releases** page and verify its checksum:
```powershell
Get-FileHash .\CrimsonlandAimbot.exe -Algorithm SHA256
# Expected: BAFC660A82167DB8779AD59427A8651238BB55F47ACCBE6A7370E3705A583DE3
```
*(Note: PyInstaller single-file executables occasionally trigger false positives in Windows Defender. If you prefer, simply run from source via `python gui.py`.)*

### Hotkeys
| Key | Action |
|---|---|
| `F1` | Toggle Aimbot ON/OFF |
| `F2` | Toggle Minimap Overlay ON/OFF |
| `F8` | Emergency Stop / Exit |
| `RMB` *(configurable)* | Hold to aim (default trigger) |

---

## Reverse-Engineered `prog.dll` RVAs (v1.3.1.8, ASLR-safe)

All offsets are relative to the live runtime base of `prog.dll` (preferred base `0x10000000`, `DYNAMIC_BASE` enabled):

| Symbol | RVA / Struct Offset | Notes |
|---|---|---|
| `CAM_LEFT / CAM_TOP` | `0x15FE70 / 0x15FE74` | `float32` world-space camera top-left |
| `VIEW_W / VIEW_H` | `0x160EB0 / 0x160EB4` | `float32` visible world viewport size |
| `PLAYER_COUNT` | `0x16004C` | `int32` |
| `PLAYER_ARRAY` | `0x1B9A30` (stride `0x3F0`) | `+0x00` active, `+0x20/24` pos X/Y, `+0x4C` raw HP float |
| `POOL_COUNT` | `0x160F44 / 0x160F48` | `int32` high-water creature pool count |
| `CREATURE_ARRAY` | `0x161168` (stride `0x10C`, cap `1152`) | `+0x04` idx, `+0x08` alloc, `+0x28/2C` pos, `+0x30/34` vel, `+0x48` death byte, `+0x54/58` hp/max_hp, `+0xA0` dmg, `+0xA4` speed, `+0xB0` xp, `+0xB8` native type (`7/8/9` = DEN), `+0x100` flags |
| `SCREEN_STACK` | `0x2686BC` (ptr) / `0x2686C0` (count) | Top screen name C-string at `screen_obj + 0x0C` (`GameCrimsonland`, `PickAPerk`, `GamePopMenu`, etc.) |

---

## Building the `.exe` yourself

```powershell
pip install pyinstaller
pyinstaller --onefile --noconsole --name CrimsonlandAimbot aimbot/gui.py
```

---

## How this was built

This tool was built iteratively as a learning project using a **local 30B model (`Muse-Glimmer-1.5-30B-Unbound-IQ4R`)** running on 1× AMD Radeon AI PRO R9700 (32 GB) via Brilliance + Pi, with a cloud LLM acting purely as a reviewer/prompt orchestrator (never touching the filesystem or executing commands directly). The same problem was also turned into a 7-run blind static-RE benchmark comparing local models against Frontier.

---

## License

MIT License — see [LICENSE](LICENSE).
