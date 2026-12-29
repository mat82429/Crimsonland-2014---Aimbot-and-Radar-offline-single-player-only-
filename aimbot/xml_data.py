"""Parsers for the unpacked XML data (weapons, creature variants, base types).

Read-only: nothing here writes to ``unpacked/`` or the game folder.  The
weapons file uses ``<node id=... attr=.../>`` elements and the variant file
does the same inside one ``<array id="VARIANTS">``; attribute values are
strings, so numeric fields are converted defensively (missing -> None).

Classification (see ``phase2-prep.md`` for the evidence):

* ``nest``     -- base ``type`` is ``DEN_ALIEN`` / ``DEN_SPIDER`` /
  ``DEN_LIZARD``.  These are the three "Den" arrays in
  ``creatures.xml:14,34,54`` (Alien/Lizard/Spider Den) and the only
  variants with ``flags=4`` and ``damage=0``.  They carry
  ``spawner_*`` attributes: they sit still and spawn a child variant.
* ``spawner``  -- any non-DEN variant carrying ``spawner_*`` attributes
  (``Variant_53`` ZombieBoss, ``Variant_73``-``75`` Maggots,
  ``Variant_77``-``78`` Crabflies).  Mobile spawners, not nests.
* ``boss``     -- ``type == "SPIDER_BOSS"`` (``Variant_38``, ``Variant_69``,
  ``SpiderBoss``, ``SpiderQueen``), or a very large variant by the
  ``health >= 4000 and experience_worth >= 4000`` heuristic
  (``Variant_53``, ``Variant_59``, ``Variant_67``, ``Variant_75``).
  The heuristic is only a fallback for variants whose ``type`` alone
  does not say "boss" -- it is *not* a memory-level rule.
* ``regular``  -- everything else (the 58 ``CLASSIC`` variants, plus
  ``IDLE``/``SIMPLE``/``RUSH``/``WANDERER`` specials).

Priority is nest > spawner > boss > regular, so a DEN variant is drawn as
a nest even though it also spawns, and ``Variant_53`` is a spawner even
though it is boss-sized.  In memory, the fastest discriminator is the
``flags`` field: ``4`` = DEN nest (all 8 DEN variants), ``16`` = the two
canonical Spider Bosses, any ``spawner_*``-carrying variant has
``flags`` 68/452/2116/2372 in the XML.  Use ``classify_from_memory``
when only a raw ``type``/``flags``/``hp`` tuple is available.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from config import (
    CREATURES_XML,
    CREATURE_VARIANTS_XML,
    WEAPONS_XML,
)

NEST_TYPES = {"DEN_ALIEN", "DEN_SPIDER", "DEN_LIZARD"}
BOSS_TYPES = {"SPIDER_BOSS"}

def _f(value: Optional[str]) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None

def _i(value: Optional[str]) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None

# ---------------------------------------------------------------- weapons
@dataclass
class Weapon:
    id: str
    name: str = ""
    index: Optional[int] = None
    clip_size: Optional[int] = None
    shoot_interval: Optional[float] = None
    reload_time: Optional[float] = None
    recoil: Optional[float] = None
    num_projectiles: Optional[int] = None
    projectile_speed: Optional[float] = None
    projectile_damage: Optional[float] = None
    projectile_range: Optional[float] = None
    stat_damage: Optional[float] = None
    stat_accuracy: Optional[float] = None
    raw: dict[str, str] = field(default_factory=dict)

    @property
    def has_spread(self) -> bool:
        """No weapon in weapons.xml has a spread attribute (Phase 1)."""
        return "spread" in self.raw or "angle_spread" in self.raw

def parse_weapons(path: Path | str = WEAPONS_XML) -> dict[str, Weapon]:
    root = ET.parse(path).getroot()
    out: dict[str, Weapon] = {}
    for node in root.iter("node"):
        a = node.attrib
        if "id" not in a:
            continue
        w = Weapon(
            id=a["id"], name=a.get("name", ""), raw=dict(a),
            index=_i(a.get("index")), clip_size=_i(a.get("clip_size")),
            shoot_interval=_f(a.get("shoot_interval")),
            reload_time=_f(a.get("reload_time")), recoil=_f(a.get("recoil")),
            num_projectiles=_i(a.get("num_projectiles")),
            projectile_speed=_f(a.get("projectile_speed")),
            projectile_damage=_f(a.get("projectile_damage")),
            projectile_range=_f(a.get("projectile_range")),
            stat_damage=_f(a.get("stat_damage")),
            stat_accuracy=_f(a.get("stat_accuracy")),
        )
        out[w.id] = w
    return out

def load_weapons(path: Path | str = WEAPONS_XML) -> dict[str, Weapon]:
    try:
        return parse_weapons(path)
    except (FileNotFoundError, OSError):
        return {}

# ---------------------------------------------------------------- variants
@dataclass
class Variant:
    id: str
    type: str = ""
    ai: str = ""
    legacy_variant_index: Optional[int] = None
    flags: int = 0
    health: Optional[float] = None
    damage: Optional[float] = None
    speed: Optional[float] = None
    scale: Optional[float] = None
    experience_worth: Optional[float] = None
    weapon_id: str = ""
    spawner_max: Optional[int] = None
    spawner_interval: Optional[float] = None
    spawner_child: str = ""
    raw: dict[str, str] = field(default_factory=dict)

    @property
    def is_nest_type(self) -> bool:
        return self.type in NEST_TYPES

    @property
    def is_spawner(self) -> bool:
        return bool(self.spawner_child)

def parse_variants(path: Path | str = CREATURE_VARIANTS_XML) -> dict[str, Variant]:
    root = ET.parse(path).getroot()
    out: dict[str, Variant] = {}
    for node in root.iter("node"):
        a = node.attrib
        if "id" not in a:
            continue
        out[a["id"]] = Variant(
            id=a["id"], type=a.get("type", ""), ai=a.get("ai", ""), raw=dict(a),
            legacy_variant_index=_i(a.get("legacy_variant_index")),
            flags=_i(a.get("flags")) or 0,
            health=_f(a.get("health")), damage=_f(a.get("damage")),
            speed=_f(a.get("speed")), scale=_f(a.get("scale")),
            experience_worth=_f(a.get("experience_worth")),
            weapon_id=a.get("weapon_id", ""),
            spawner_max=_i(a.get("spawner_max_creatures_to_spawn")),
            spawner_interval=_f(a.get("spawner_spawn_interval")),
            spawner_child=a.get("spawner_creature_variant_to_spawn", ""),
        )
    return out

def load_variants(path: Path | str = CREATURE_VARIANTS_XML) -> dict[str, Variant]:
    try:
        return parse_variants(path)
    except (FileNotFoundError, OSError, ET.ParseError):
        # Frozen exe launched away from the workspace: XML data is
        # optional (classification is memory-based since Phase 2g),
        # so degrade to an empty table instead of crashing.
        return {}

def classify_variant(v: Variant) -> str:
    """Return 'nest' | 'spawner' | 'boss' | 'regular' (see module docstring)."""
    if v.is_nest_type:
        return "nest"
    if v.is_spawner:
        return "spawner"
    if v.type in BOSS_TYPES:
        return "boss"
    if (
        v.health is not None and v.health >= 4000
        and v.experience_worth is not None and v.experience_worth >= 4000
    ):
        return "boss"
    return "regular"

def classify_from_memory(
    type_id: str = "", flags: int = 0, hp: float = 0.0, max_hp: float = 0.0,
) -> str:
    """Classify a memory-read entity when only type/flags/hp are known.

    ``flags & 4`` is the DEN-nest signature (all 8 DEN variants, and no
    regular variant uses flag 4 alone); ``flags & 16`` matches the two
    canonical Spider Bosses.  Spawners cannot be told apart from a
    flags/hp tuple alone -- they need the variant id (or the
    ``spawner_*`` child lookup via ``load_variants``).
    """
    if type_id in NEST_TYPES or flags == 4:
        return "nest"
    if type_id in BOSS_TYPES or flags & 16:
        return "boss"
    if max_hp and max_hp >= 4000:
        return "boss"
    return "regular"

def variant_by_legacy_index(
    variants: dict[str, Variant], legacy_index: int,
) -> Variant | None:
    for v in variants.values():
        if v.legacy_variant_index == legacy_index:
            return v
    return None

# ---------------------------------------------------------------- base types
def parse_creature_types(path: Path | str = CREATURES_XML) -> dict[str, dict[str, str]]:
    """{array_id: {node_id: value}} for creatures.xml (DEN_*, ALIEN, ...)."""
    root = ET.parse(path).getroot()
    out: dict[str, dict[str, str]] = {}
    for array in root.iter("array"):
        entries: dict[str, str] = {}
        for node in array.findall("node"):
            if "id" in node.attrib and "value" in node.attrib:
                entries[node.attrib["id"]] = node.attrib["value"]
        if array.attrib.get("id"):
            out[array.attrib["id"]] = entries
    return out

def load_creature_types(path: Path | str = CREATURES_XML) -> dict[str, dict[str, str]]:
    try:
        return parse_creature_types(path)
    except (FileNotFoundError, OSError, ET.ParseError):
        return {}

# ---------------------------------------------------------------- summaries
def summarize(variants: dict[str, Variant]) -> dict[str, int]:
    counts = {"regular": 0, "boss": 0, "nest": 0, "spawner": 0}
    for v in variants.values():
        counts[classify_variant(v)] += 1
    return counts

def ids_of_kind(variants: dict[str, Variant], kind: str) -> list[str]:
    return sorted(v.id for v in variants.values() if classify_variant(v) == kind)

if __name__ == "__main__":
    weapons = load_weapons()
    variants = load_variants()
    types = load_creature_types()
    print(f"weapons: {len(weapons)}  variants: {len(variants)}  base types: {len(types)}")
    print("variant kinds:", summarize(variants))
    for kind in ("nest", "spawner", "boss"):
        print(f"{kind}: {ids_of_kind(variants, kind)}")
    for wid in ("PISTOL", "ASSAULT_RIFLE", "SHOTGUN"):
        w = weapons.get(wid)
        if w:
            print(w.id, f"speed={w.projectile_speed} range={w.projectile_range} "
                        f"recoil={w.recoil} n={w.num_projectiles} spread={w.has_spread}")
    print("DEN types:", {k: v.get("name") for k, v in types.items() if k in NEST_TYPES})