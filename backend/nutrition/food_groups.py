"""Food groups of a meal's components, for the balanced meal plan (#4993).

The reference is the DGE 2024 "Gut essen und trinken" food circle (dge.de,
checked 2026-12-13); ``meal_plan`` reports its weekly floors. A component's
group comes from, in this order: the manual tag in its product's ``details``
(``food_group``, set by the athlete), its BLS code, its Open Food Facts
categories; otherwise it is unknown (None), never guessed as fulfilled.
``OTHER`` is a known food that belongs to no counted group (sauces, sweets,
dishes). Healthy fats have no fatty-acid data here (only saturated fat, #5045), so
the proxy is the group mark ``fat_source``: nuts and seeds, plant oil and spread,
fish, avocado, olives.
The calcium and iron carriers (#5005) are marks beside the group too: ``carrier``.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any, Final

from backend.db.repositories import basis_product_ids
from backend.nutrition.intake_totals import component_intake
from backend.nutrition.meal_components import entry_components

GROUPS: Final = (
    "vegetables",
    "fruit",
    "juice",
    "legumes",
    "nuts_seeds",
    "plant_oil",
    "plant_spread",
    "butter",
    "whole_grain",
    "grain",
    "potatoes",
    "dairy",
    "fish",
    "meat",
    "sausage",
    "egg",
)
OTHER: Final = "other"
FAT_SOURCE_GROUPS: Final = frozenset(
    {"nuts_seeds", "plant_oil", "plant_spread", "fish"}
)
# Vegetable oil in g per ml, for an amount in ml.
OIL_G_PER_ML: Final = 0.92
# The groups an amount in ml counts for; the grams of any other need a g size.
_ML_GROUPS: Final = frozenset({"juice", "dairy", "plant_oil"})

# BLS 4.0 (backend/nutrition/bls_4_0.json): a code is a letter, a subgroup digit
# and the food. Checked against the 7140 names; ``_BLS_EXCEPTIONS`` are the
# foods whose name says otherwise. Fruit and vegetable portions are fresh, so
# dried goods stay out, as do nectars, herbs, pickles and plant drinks.
_BLS_SUBGROUPS: Final = {
    "fruit": "F0 F1 F2 F3 F4 F5 F6 F9",
    "vegetables": "G1 G2 G3 G4 G5 G6 G7 G9 H5 H6 K7",
    "nuts_seeds": "H1 H2 H3 H4",
    "legumes": "H7",
    "plant_oil": "Q1 Q2 Q3",
    "plant_spread": "Q4",
    "butter": "Q6",
    "potatoes": "K1 K3 K4",
    "egg": "E1",
    "grain": "E4 E5 E6 E8",
    OTHER: "C6 E9 T9 Y8",
}
_BLS_BY_SUBGROUP: Final = {
    sub: group for group, subs in _BLS_SUBGROUPS.items() for sub in subs.split()
}
_BLS_BY_LETTER: Final = {
    **dict.fromkeys("BC", "grain"),
    "M": "dairy",
    "T": "fish",
    "U": "meat",
    "V": "meat",
    "W": "sausage",
}
# Letters whose other subgroups are known foods outside the counted groups: D
# baked goods, E pasta dishes, F dried fruit and bars, G herbs and pickles, H
# plant drinks and meat substitutes, K starch, N drinks, P alcohol, Q other
# fats, R seasonings, S sweets. The prepared dishes X and Y hold vegetables,
# legumes and meat in unknown shares, so they are unknown (None) except the
# named exceptions below: a dish is never a "known zero" for a floor.
_BLS_OTHER_LETTERS: Final = "DEFGHKNPQRS"
_DRIED: Final = r"^(?!.*gekocht).*(getrocknet|Trockenfrucht|Pulver)"
# One or two words and "gekocht"/"gedünstet": a plain cooked vegetable or
# legume side (X5), such as "Grüne Bohnen gekocht" or "Karotten/Möhren, gekocht".
_PLAIN_SIDE: Final = r"^[\w/-]+(?: [\w/-]+)?,? (?:gekocht|gedünstet)$"
# The mature pulses among them; the rest of the plain sides are vegetables.
_PLAIN_PULSE: Final = r"^(?:Linsen|Kidneybohnen)"
# Dry pulses (H7/G7 "reif", flours, dry soy chunks) are weighed dry; the floor
# counts them cooked, by the DGE factor 1.8 (dge.de, Ernährungskreis).
_DRY_PULSE: Final = re.compile(
    r"^(?!.*(?:gekocht|Konserve|eingeweicht)).*(?:(?<!un)reif|mehl|trocken)",
    re.IGNORECASE,
)
DRY_PULSE_FACTOR: Final = 1.8
# (code prefixes, name pattern, group, fat source); the first match wins.
_BLS_EXCEPTIONS: Final = tuple(
    (prefixes, re.compile(pattern, re.IGNORECASE), group, fat)
    for prefixes, pattern, group, fat in (
        # Avocado and olives are fat sources beside their fruit or vegetable.
        (("F5",), r"^Avocado", "fruit", True),
        (("H5",), r".", "vegetables", True),
        (("F9",), r"^Cashewnussmus", "nuts_seeds", False),
        (("F",), r"nektar(?!ine)|^Kochbanane|^(Zitronen|Limetten)saft", OTHER, False),
        (("F", "G", "K7"), _DRIED, OTHER, False),
        (("F",), r"^Smoothie", "juice", False),
        # "in Fruchtsaft, Konserve" is canned fruit, not juice.
        (("F",), r"^(?!.*Konserve).*saft", "juice", False),
        (("G",), r"^Gemüsesaft", OTHER, False),
        # G0 is herbs, but its mixtures and soup greens are vegetables.
        (("G0",), r"^(Gemüsemischung|Suppengrün)", "vegetables", False),
        # G7 holds green and mature pulses; mature ones are legumes.
        (("G7",), r"(?<!un)reif", "legumes", False),
        (("H1",), r"Kokos", OTHER, False),
        (("H2",), r"Kastanie", OTHER, False),
        (("H8",), r"tofu|tempeh", "legumes", False),
        # Plant drinks and yoghurt alternatives fortified with calcium stand in
        # for dairy (DGE 2024); vitamins alone do not.
        (("H8", "C6"), r"(?:drink|joghurtalternative).*calcium", "dairy", False),
        (("H8",), r"^Erdnussbutter", "nuts_seeds", False),
        (("H9",), r"^Hummus", "legumes", False),
        (("Q1",), r"^Palm", OTHER, False),
        (("Q9",), r"^Tahin", "nuts_seeds", False),
        (("Q9",), r"^Bratöl", "plant_oil", False),
        (("C",), r"^Gerstenmalzextrakt", OTHER, False),
        (("M8",), r"pudding|mousse|dessert", OTHER, False),
        # Breaded fish is mostly breading.
        (("T",), r"paniert|Backteig", OTHER, False),
        (("U9",), r"brühe|fond|soße|sauce", OTHER, False),
        (("V8",), r".", "sausage", False),
        (("V9",), r"pastete", "sausage", False),
        (("W0",), r"^Mürbeteig", OTHER, False),
        (("W9",), r"^(Champignon|Haselnuss)pastete", OTHER, False),
        # Tomato products are vegetables (R16: passiert, Püree, Mark).
        (("R16",), r".", "vegetables", False),
        # The dishes X and Y are unknown, but sauces, plain broths, compotes
        # and ice cream are known to hold no counted group (or, compote, fruit).
        (("X3",), r"^(?!.*suppe)", OTHER, False),
        (("X", "Y"), r"^\w+brühe(?: \(\w+\))?$", OTHER, False),
        (("Y8",), r"kompott", "fruit", False),
        (("Y9",), r"(?<![Rr])eis(?: |$)", OTHER, False),
        # Plain cooked vegetable and pulse sides are what they are called.
        (("X5",), rf"(?={_PLAIN_SIDE}){_PLAIN_PULSE}", "legumes", False),
        (("X5",), _PLAIN_SIDE, "vegetables", False),
    )
)
# Whole grain: bread and flour named Vollkorn, whole kernels, flakes, grits and
# meal (Schrot) of the grains, unpolished and wild rice, the whole-kernel
# pseudo-cereals; not flour, semolina or starch of them.
_WHOLE_GRAIN: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"Vollkorn|ganzes Korn|^Reis unpoliert|^Wildreis|Grütze|Schrot",
        r"(?:Hafer|Weizen|Roggen|Dinkel|Gerste|Hirse|Emmer|Einkorn) ?Flocken",
        r"^(?:Quinoa|Buchweizen|Hirse|Amaranth|Grünkern)\b(?! (?:Mehl|Grieß|Stärke))",
    )
)

# Open Food Facts category tags (an allow-list; the tags the athlete's foods
# carry are many and mostly generic): one group, or unknown.
_OFF_GROUPS: Final = {
    "en:fresh-vegetables": "vegetables",
    "en:vegetables": "vegetables",
    "en:olives": "vegetables",
    "en:fruits": "fruit",
    "en:fresh-fruits": "fruit",
    "en:avocados": "fruit",
    "en:fruit-juices": "juice",
    "en:legumes": "legumes",
    "en:nuts": "nuts_seeds",
    # Not en:seeds: it is the ancestor of the cereal grains and legume seeds.
    "en:chia-seeds": "nuts_seeds",
    "en:flax-seeds": "nuts_seeds",
    "en:linseeds": "nuts_seeds",
    "en:sunflower-seeds": "nuts_seeds",
    "en:pumpkin-seeds": "nuts_seeds",
    "en:sesame-seeds": "nuts_seeds",
    "en:hemp-seeds": "nuts_seeds",
    "en:olive-oils": "plant_oil",
    "en:rapeseed-oils": "plant_oil",
    "en:vegetable-oils": "plant_oil",
    "en:margarines": "plant_spread",
    "en:butters": "butter",
    "en:fishes": "fish",
    "en:smoked-salmons": "fish",
    "en:wholemeal-breads": "whole_grain",
    "en:whole-grain-pastas": "whole_grain",
    "en:breads": "grain",
    "en:pastas": "grain",
    "en:rices": "grain",
    "en:potatoes": "potatoes",
    "en:dairies": "dairy",
    "en:yogurts": "dairy",
    "en:cheeses": "dairy",
    "en:milks": "dairy",
    "en:eggs": "egg",
    "en:meats": "meat",
    "en:sausages": "sausage",
}
# Plant milks count as dairy only when the name says calcium (the stored
# categories carry no fortification); other plant milks stay unknown.
_OFF_PLANT_MILKS: Final = frozenset(
    {
        "en:plant-based-milk-alternatives",
        "en:plant-milks",
        "en:soy-milks",
        "en:oat-milks",
        "en:almond-milks",
        "en:rice-milks",
    }
)
# "ohne Calcium" or "calciumfrei" says the opposite.
_CALCIUM: Final = re.compile(
    r"^(?!.*(?:ohne [ck]al[cz]ium|[ck]al[cz]ium-?(?:frei|arm))).*[ck]al[cz]ium",
    re.IGNORECASE,
)
_OFF_FAT_TAGS: Final = frozenset({"en:avocados", "en:olives"})
# A processed product says nothing about its parts.
_OFF_PROCESSED: Final = frozenset(
    {
        "en:meals",
        "en:breakfast-cereals",
        "en:snacks",
        "en:sweet-snacks",
        "en:biscuits-and-cakes",
    }
)
# A specific group beats the general one that comes with it; every other tag
# (en:plant-based-foods, en:cereals-and-potatoes, en:seeds ...) is no group.
_OFF_SPECIFIC: Final = {
    "whole_grain": "grain",
    "juice": "fruit",
    "sausage": "meat",
    "legumes": "vegetables",
    "potatoes": "vegetables",
}


# Carriers (#5005), marks beside the group like the fat source. Dairy counts in
# portions by its kind, with the DGE 2024 examples (dge.de, checked 2026-12-15):
# milk or a fortified plant drink 250 g, yoghurt, quark or kefir 150 g, cheese
# 30 g. A dairy food of no clear kind counts as milk, the largest portion, so it
# never gives too many; cream and milk powder give none. Oily fish counts in
# 120 g portions, by the named list below (DGE "fettreicher Seefisch": salmon,
# herring, mackerel, sardine and their near kin), never tuna: BLS tuna is lean.
PORTION_G: Final = {"milk": 250.0, "yoghurt": 150.0, "cheese": 30.0, "oily_fish": 120.0}
_NO_PORTION: Final = re.compile(
    r"\b(?:sauerrahm|kondens)|pulver(?!zusatz)|mascarpone", re.IGNORECASE
)
# Cream and whey as any word of the name ("Bio Schlagsahne", "Saure Sahne"),
# never an ingredient ("Grießpudding mit Sahne") or a compound ("Sahnejoghurt").
_CREAM_WORD: Final = re.compile(
    r"(?<!mit )\b(?:\w*sahne(?:ersatz)?|schmand|\w*molke|cr[eè]me fra[iî]che)\b",
    re.IGNORECASE,
)
# The fresh cheeses (cottage, layered, ricotta) are eaten by the spoonful, in
# the yoghurt portion; the 30 g cheese portion is a slice.
_YOGHURT: Final = re.compile(
    r"quark|joghurt|yogh?urt|^skyr|kefir|dickmilch|sauermilch(?!käse)|ayran"
    r"|körniger frischkäse|hüttenkäse|cottage|schichtkäse|ricotta",
    re.IGNORECASE,
)
_CHEESE: Final = re.compile(
    r"käse|cheese|Fett i\. Tr\.|mozzarella|feta|parmesan", re.IGNORECASE
)
_OFF_YOGHURT: Final = frozenset({"en:yogurts", "en:quarks", "en:skyrs", "en:kefirs"})
_OILY_FISH: Final = re.compile(
    r"(?:(?<!see)lachs|hering|(?<!schild)makrele|sardine|sprotte|bückling|matjes"
    r"|rollmops|salmon|herring|mackerel)(?!\w*(?:rogen|roe|ersatz))",
    re.IGNORECASE,
)
_OFF_OILY_FISH: Final = frozenset(
    {
        "en:salmons",
        "en:smoked-salmons",
        "en:atlantic-salmons",
        "en:herrings",
        "en:smoked-herrings",
        "en:mackerels",
        "en:smoked-mackerels",
        "en:sardines",
    }
)
# Green leafy vegetables (iron): the BLS leaf and salad subgroups G1 and G2
# without stalk celery and parsley, and the OFF tags of leaves.
_NOT_LEAFY: Final = re.compile(r"Bleichsellerie|Petersilie", re.IGNORECASE)
_OFF_LEAFY: Final = frozenset(
    {"en:leaf-vegetables", "en:lettuces", "en:spinachs", "en:spinaches"}
)
DAIRY_KINDS: Final = ("milk", "yoghurt", "cheese")


def carrier(
    food: Mapping[str, Any], group: str | None, hint: Mapping[str, Any] | None = None
) -> str | None:
    """The carrier a food of ``group`` counts as, else None: a dairy kind
    (``DAIRY_KINDS``), ``oily_fish`` or ``leafy`` (a green leafy vegetable, an
    iron carrier). Iron's other carriers are the groups meat, legumes and whole
    grain themselves."""
    merged = {**food, **(hint or {})}
    name, tags = str(merged.get("name") or ""), _tags(merged.get("categories"))
    if group == "dairy":
        return _dairy_kind(name, tags)
    if group == "fish" and (_OILY_FISH.search(name) or tags & _OFF_OILY_FISH):
        return "oily_fish"
    code = str(merged.get("id") or "")
    leaf = code.startswith(("bls:G1", "bls:G2")) and not _NOT_LEAFY.search(name)
    return "leafy" if group == "vegetables" and (leaf or tags & _OFF_LEAFY) else None


def _dairy_kind(name: str, tags: set[str]) -> str | None:
    if _NO_PORTION.search(name) or _CREAM_WORD.search(name) or "en:creams" in tags:
        return None
    if _YOGHURT.search(name) or tags & _OFF_YOGHURT:
        return "yoghurt"
    return "cheese" if _CHEESE.search(name) or "en:cheeses" in tags else "milk"


def _bls_group(code: str, name: str) -> tuple[str | None, bool]:
    for prefixes, pattern, named, fat in _BLS_EXCEPTIONS:
        if code.startswith(prefixes) and pattern.search(name):
            return named, fat or named in FAT_SOURCE_GROUPS
    group: str | None = (
        _BLS_BY_SUBGROUP.get(code[:2])
        or _BLS_BY_LETTER.get(code[:1])
        or (OTHER if code[:1] in _BLS_OTHER_LETTERS else None)
    )
    if group == "grain" and any(p.search(name) for p in _WHOLE_GRAIN):
        group = "whole_grain"
    return group, group in FAT_SOURCE_GROUPS


def _tags(categories: Any) -> set[str]:
    return {t for t in categories if isinstance(t, str)} if categories else set()


def _off_group(categories: Any, name: str) -> tuple[str | None, bool]:
    tags = _tags(categories)
    if tags & _OFF_PROCESSED:
        return None, False
    if tags & _OFF_PLANT_MILKS:
        return ("dairy", False) if _CALCIUM.search(name) else (None, False)
    found = {_OFF_GROUPS[t] for t in tags if t in _OFF_GROUPS}
    found -= {
        general for specific, general in _OFF_SPECIFIC.items() if specific in found
    }
    if len(found) != 1:
        return None, False
    group = next(iter(found))
    return group, group in FAT_SOURCE_GROUPS or bool(tags & _OFF_FAT_TAGS)


def food_group(
    food: Mapping[str, Any], hint: Mapping[str, Any] | None = None
) -> tuple[str | None, bool]:
    """A stored product's or database food's group and whether it is a fat
    source; the group None is unknown. ``hint`` is the product's current manual
    tag and categories (they change after a meal froze its snapshot)."""
    merged = {**food, **(hint or {})}
    tag = merged.get("food_group")
    if tag in (*GROUPS, OTHER):
        return tag, tag in FAT_SOURCE_GROUPS
    food_id = str(merged.get("id") or "")
    if food_id.startswith("bls:"):
        return _bls_group(food_id[4:], str(merged.get("name") or ""))
    return _off_group(merged.get("categories"), str(merged.get("name") or ""))


def _food(component: Mapping[str, Any]) -> Mapping[str, Any]:
    basis = component.get("nutrition_basis") or {}
    food = basis.get("product") or basis.get("food")
    return food if isinstance(food, dict) else {}


def component_group(
    component: Mapping[str, Any], hints: Mapping[str, Mapping[str, Any]]
) -> tuple[str | None, bool]:
    """The group of one meal component; an estimate or manual one has none."""
    food = _food(component)
    return food_group(food, hints.get(str(food.get("id")))) if food else (None, False)


def _number(value: Any) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    return float(value) if ok and value > 0 else None


def _is_dry_pulse(component: Mapping[str, Any]) -> bool:
    food = _food(component)
    code = str(food.get("id") or "")
    return code[:6] in ("bls:H7", "bls:G7") and bool(
        _DRY_PULSE.search(str(food.get("name") or ""))
    )


def component_grams(component: Mapping[str, Any], group: str) -> float | None:
    """The grams of a component in its group, None when they are not known: ml
    only for juice, dairy and plant oil, a portion or package only with its
    size in g. Dry pulses (BLS) count as cooked, by ``DRY_PULSE_FACTOR``."""
    amount, unit = _number(component.get("amount")), component.get("unit")
    if amount is None:
        return None
    if unit == "g":
        return amount * (DRY_PULSE_FACTOR if _is_dry_pulse(component) else 1)
    if unit == "ml" and group in _ML_GROUPS:
        return amount * OIL_G_PER_ML if group == "plant_oil" else amount
    if unit in ("portion", "package"):
        food = _food(component)
        size = _number(food.get(f"{unit}_amount"))
        return amount * size if size and food.get(f"{unit}_unit") == "g" else None
    return None


def food_ids(entries: Iterable[Mapping[str, Any]]) -> set[str]:
    """The saved products and database foods the ``entries`` hold."""
    return {
        food_id
        for entry in entries
        for component in entry_components(dict(entry))
        for food_id in basis_product_ids(component.get("nutrition_basis"))
    }


def item_group(
    entry: Mapping[str, Any], hints: Mapping[str, Mapping[str, Any]]
) -> str | None:
    """The one group all components of ``entry`` share, else None."""
    found = {component_group(c, hints)[0] for c in entry_components(dict(entry))}
    return found.pop() if len(found) == 1 else None


def _parts(
    entry: Mapping[str, Any], hints: Mapping[str, Mapping[str, Any]]
) -> list[tuple[str | None, bool, float | None, float | None, str | None]]:
    """Each component of ``entry`` as its group, whether it is a fat source, its
    grams in that group (None unknown, or none for OTHER), its fat, scaled, and
    its carrier."""
    scale = _number(entry.get("scale")) or 1.0
    parts = []
    for component in entry_components(dict(entry)):
        group, source = component_group(component, hints)
        known = None
        if group is not None and group != OTHER:
            known = component_grams(component, group)
        fat = component.get("fat_g")
        food = _food(component)
        parts.append(
            (
                group,
                source,
                None if known is None else known * scale,
                fat * scale if isinstance(fat, (int, float)) else None,
                carrier(food, group, hints.get(str(food.get("id")))) if food else None,
            )
        )
    return parts


def _scaled_number(value: Any, scale: float) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    return float(value) * scale if ok else None


def saturated_fat(entries: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """The saturated fat of the components that state it (#5045), from their frozen
    snapshots, scaled like ``group_report``: ``g``, the fat of those same
    components, its share of that fat and of their energy (absent while that base
    is 0) and the entries with a component whose saturated fat is unknown, never
    counted as 0. A component without fat has none, one of unknown fat counts as
    unknown. Empty when no component states
    it: unknown stays unnamed, as the plan pack's size is bounded."""
    # Each stating component: (its saturated fat, its fat, its kcal), scaled.
    stated: list[tuple[float, float | None, float | None]] = []
    without = 0
    for entry in entries:
        scale = _number(entry.get("scale")) or 1.0
        # A component whose fat is unknown cannot be set against the fat: its
        # saturated fat counts as unknown too.
        found = [
            (
                component,
                component_intake(component, "saturated_fat_g")
                if _scaled_number(component.get("fat_g"), 1.0) is not None
                else None,
            )
            for component in entry_components(dict(entry))
        ]
        without += any(value is None for _, value in found)
        stated += [
            (
                value * scale,
                _scaled_number(component.get("fat_g"), scale),
                _scaled_number(component.get("kcal"), scale),
            )
            for component, value in found
            if value is not None
        ]
    if not stated:
        return {}
    grams = sum(item[0] for item in stated)
    fat = sum(item[1] or 0.0 for item in stated)
    with_kcal = [item for item in stated if item[2] is not None]
    kcal = sum(item[2] or 0.0 for item in with_kcal)
    kcal_grams = sum(item[0] for item in with_kcal)
    shares = {
        "share_of_known_fat_pct": round(grams / fat * 100) if fat > 0 else None,
        "share_of_energy_pct": round(kcal_grams * 9 / kcal * 100) if kcal > 0 else None,
    }
    return {
        "g": round(grams, 1),
        "known_fat_g": round(fat, 1),
        **{key: value for key, value in shares.items() if value is not None},
        "entries_without": without,
    }


def group_report(
    entries: Iterable[Mapping[str, Any]], hints: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """The grams per group of ``entries`` (diary or draft meals, or a checked
    item: ``scale`` multiplies its stored components), the fat sources and what
    stays unknown.

    ``unknown`` counts the entries with a component whose group or grams are
    unknown, and their kcal: a floor reads reached from the known grams only.
    ``fat_from_sources_pct`` is the share of the known fat that comes from the
    fat-source groups. ``carriers`` (#5005) are the known dairy and oily-fish
    portions and the grams of leafy vegetables, left out when zero. ``saturated``
    (#5045) is the saturated fat of the components that state it, left out when
    none does.
    """
    meals = [(entry, _parts(entry, hints)) for entry in entries]
    parts = [part for _, one in meals for part in one]
    saturated = saturated_fat(entry for entry, _ in meals)
    grams: defaultdict[str, float] = defaultdict(float)
    by_carrier: defaultdict[str, float] = defaultdict(float)
    for group, _, known, _, mark in parts:
        if group is not None and known is not None:
            grams[group] += known
            if mark:
                by_carrier[mark] += known
    fat = sum(p[3] for p in parts if p[3] is not None)
    source_fat = sum(p[3] for p in parts if p[1] and p[3] is not None)
    # A component with no group, or with a group but no grams, is unknown.
    unknown = [
        entry
        for entry, one in meals
        if any(g is None or (g != OTHER and k is None) for g, _, k, *_ in one)
    ]
    # Portions are cut down to a tenth, never rounded up: a target reads
    # reached only when the portions really are there (114 g of oily fish are
    # 0.9, not 1.0). The tiny addend only absorbs float error.
    carried = {
        "dairy_portions": sum(by_carrier[k] / PORTION_G[k] for k in DAIRY_KINDS),
        "oily_fish_portions": by_carrier["oily_fish"] / PORTION_G["oily_fish"],
    }
    carried = {k: math.floor(v * 10 + 1e-6) / 10 for k, v in carried.items()}
    carried["leafy_vegetables_g"] = round(by_carrier["leafy"], 1)
    return {
        "grams": {name: round(value, 1) for name, value in sorted(grams.items())},
        "carriers": {k: v for k, v in carried.items() if v},
        "fat_sources_g": round(sum(p[2] for p in parts if p[1] and p[2]), 1),
        "fat_from_sources_pct": round(source_fat / fat * 100) if fat > 0 else None,
        **({"saturated": saturated} if saturated else {}),
        "unknown": {
            "entries": len(unknown),
            "kcal": round(sum(_scaled_kcal(entry) for entry in unknown)),
        },
    }


def _scaled_kcal(entry: Mapping[str, Any]) -> float:
    kcal = entry.get("kcal")
    scale = _number(entry.get("scale")) or 1.0
    return kcal * scale if isinstance(kcal, (int, float)) else 0.0
