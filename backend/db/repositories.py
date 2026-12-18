"""Explicit persistence interfaces for application repositories."""

from __future__ import annotations

import builtins
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any


class NutritionTemplateRepository:
    """Persist reusable meals separately from consumed nutrition records."""

    def list(self, db: Any) -> list[dict[str, Any]]:
        return [
            json.loads(row["payload"])
            for row in db.execute(
                "SELECT payload FROM nutrition_templates ORDER BY name COLLATE NOCASE"
            ).fetchall()
        ]

    def get(self, db: Any, template_id: str) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT payload FROM nutrition_templates WHERE id=?", (template_id,)
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def save(self, db: Any, template: dict[str, Any]) -> None:
        db.execute(
            "INSERT INTO nutrition_templates(id, name, payload, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, payload=excluded.payload, updated_at=excluded.updated_at",
            (
                template["id"],
                template["name"],
                json.dumps(template, ensure_ascii=False),
                template["updated_at"],
            ),
        )

    def delete(self, db: Any, template_id: str) -> bool:
        return (
            db.execute(
                "DELETE FROM nutrition_templates WHERE id=?", (template_id,)
            ).rowcount
            > 0
        )


# Nutrient columns of a canonical product, relative to its basis amount and unit.
NUTRIENT_COLUMNS = (
    "kcal",
    "carbs_g",
    "protein_g",
    "fat_g",
    "sugar_g",
    "fiber_g",
    "salt_g",
    "saturated_fat_g",
)
# The columns whose gap makes a product incomplete: saturated fat is on few labels
# and databases, so unknown never counts as missing (#5045).
CORE_NUTRIENT_COLUMNS = tuple(
    key for key in NUTRIENT_COLUMNS if key != "saturated_fat_g"
)
# An own product's usual portion and package size, each in g or ml (#3452).
PRODUCT_SIZE_FIELDS = (
    "portion_amount",
    "portion_unit",
    "package_amount",
    "package_unit",
)
# An own product's caffeine in mg per basis, in ``details``; absent is unknown (#4930).
CAFFEINE_KEY = "caffeine_mg"
# "Nicht vorschlagen" of a product or stored database food, in ``details``;
# absent unless set (#4993).
NOT_SUGGEST_KEY = "not_suggest"
# An own product's manual food group (``food_groups.GROUPS``) in ``details``; absent
# unless set (#4993).
FOOD_GROUP_KEY = "food_group"
# The marks an own product's edit ended, each with the value it was written
# for, in ``details``; internal, never listed (#5099).
_DROPPED_FILLS_KEY = "dropped_fills"
_DATABASE_ORIGINS = {"off": "open_food_facts", "yazio": "yazio", "bls": "bls"}
# Origin of a field value the athlete entered; a re-check keeps it.
MANUAL_ORIGIN = "manual"
# The basis-JSON mark of a chosen Garmin activity link (#4912).
_GARMIN_LINK_CHOSEN = "garmin_link_chosen"


_UPDATE_PRODUCT = "UPDATE nutrition_products SET "


def database_origin(food_id: str) -> str:
    return _DATABASE_ORIGINS[food_id.split(":", 1)[0]]


def own_size_fields(marks: Mapping[str, Any]) -> tuple[str, ...]:
    """The size columns of a database food that hold the athlete's own size.

    A stored food keeps its database's sizes in ``details``; an edited size goes
    to the size columns and is marked ``manual``, so it wins, also when emptied,
    and a re-check keeps it (#4440).
    """
    return tuple(
        f"{size}_{part}"
        for size in ("portion", "package")
        if (marks.get(f"{size}_amount") or {}).get("origin") == MANUAL_ORIGIN
        for part in ("amount", "unit")
    )


def _store_fills(
    db: Any,
    product_id: str,
    raw_details: str,
    updates: Mapping[str, Any],
    origin: str,
    fetched_at: str,
    source_url: str | None = None,
    passed_on: Mapping[str, Any] | None = None,
) -> None:
    """Write filled fields and name each one's origin, source page and time.

    A value the source itself took from another database keeps that origin
    (``passed_on``, the source's own ``filled_fields``).
    """
    details = json.loads(raw_details)
    details.setdefault("filled_fields", {}).update(
        {
            key: (passed_on or {}).get(key)
            or {
                "origin": origin,
                "fetched_at": fetched_at,
                **({"source_url": source_url} if source_url else {}),
            }
            for key in updates
        }
    )
    # A new fill replaces a mark an earlier edit ended (#5099).
    for key in updates:
        details.get(_DROPPED_FILLS_KEY, {}).pop(key, None)
    db.execute(
        _UPDATE_PRODUCT
        + ", ".join(f"{key}=?" for key in updates)
        + ", details=? WHERE id=?",
        (*updates.values(), json.dumps(details, ensure_ascii=False), product_id),
    )


def fill_empty_product_fields(
    db: Any,
    product_id: str,
    food: Mapping[str, Any],
    fetched_at: str,
    *,
    origin: str | None = None,
    source_url: str | None = None,
) -> bool:
    """Fill the empty brand and nutrient fields of an own product from a database food.

    Existing values always win. Values per basis are scaled to the product's
    basis when both use the same unit; a product of another unit (a portion)
    takes no nutrient values. ``details.filled_fields`` names each field's
    origin, which defaults to the database of the food's id.
    """
    row = db.execute(
        "SELECT brand, basis_amount, basis_unit, details, "
        + ", ".join(NUTRIENT_COLUMNS)
        + " FROM nutrition_products WHERE id=?",
        (product_id,),
    ).fetchone()
    per_100 = food.get("per_100")
    same_unit = (
        food.get("basis_unit") is not None
        and food.get("basis_unit") == row["basis_unit"]
    )
    values = per_100 if same_unit and isinstance(per_100, dict) else {}
    scale = row["basis_amount"] / (food.get("basis_amount") or 100)
    updates: dict[str, Any] = {
        key: value if scale == 1 else round(value * scale, 3)
        for key in NUTRIENT_COLUMNS
        if row[key] is None
        and isinstance(value := values.get(key), int | float)
        and not isinstance(value, bool)
    }
    if not row["brand"] and food.get("brands"):
        updates["brand"] = str(food["brands"])
    if not updates:
        return False
    _store_fills(
        db,
        product_id,
        row["details"],
        updates,
        origin or database_origin(str(food["id"])),
        fetched_at,
        source_url,
        passed_on=food.get("filled_fields") or {},
    )
    return True


def fill_empty_nutrients(
    db: Any,
    product_id: str,
    values: Mapping[str, Any],
    *,
    origin: str,
    fetched_at: str,
    source_url: str | None = None,
) -> dict[str, Any]:
    """Write the given nutrient values into the product's empty columns.

    The values count on the product's own basis. Any row of the products table
    qualifies, an own product or a stored database food. Return the values
    written; a column that already holds a value keeps it.
    """
    row = db.execute(
        "SELECT details, "
        + ", ".join(NUTRIENT_COLUMNS)
        + " FROM nutrition_products WHERE id=?",
        (product_id,),
    ).fetchone()
    updates = {key: value for key, value in values.items() if row[key] is None}
    if updates:
        _store_fills(
            db, product_id, row["details"], updates, origin, fetched_at, source_url
        )
    return updates


# A food whose EAN an own product holds is listed as that product only.
_NOT_HELD_BY_OWN = (
    "(barcode IS NULL OR barcode NOT IN (SELECT barcode FROM "
    "nutrition_products WHERE origin = 'own' AND barcode IS NOT NULL))"
)
# Active own products and the database foods no active own product holds: an
# archived product's food is listed again.
_LISTED = (
    "(CASE WHEN origin = 'own' THEN status = 'active' ELSE "
    "(barcode IS NULL OR barcode NOT IN (SELECT barcode FROM nutrition_products "
    "WHERE origin = 'own' AND status = 'active' AND barcode IS NOT NULL)) END)"
)


def _term_clauses(
    query: str | None, *, barcodes: bool = False
) -> tuple[list[str], list[Any]] | None:
    """SQL conditions for a product search, or None when nothing can match.

    Every word must appear in the name or brand (or equal an EAN with
    ``barcodes``), so "Arla Skyr" finds the saved product "Skyr" of brand
    "Arla". An empty query lists all; a whitespace-only or overlong query
    matches nothing rather than a broader set. Words shorter than three
    characters must start a word, so "Ei" finds "Eier" but not "Reisnudeln".
    Separators around a word are ignored, so "Haferflocken, Banane" and
    "Müsli (Bio)" still match.
    """
    terms = [
        term for word in (query or "").split() if (term := word.strip(",.()/-!?:;+&"))
    ]
    if query and not 1 <= len(terms) <= 20:
        return None
    clauses: list[str] = []
    params: list[Any] = []
    for term in terms:
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        patterns = (
            (f"{escaped}%", *(f"%{sep}{escaped}%" for sep in " -/(,.+&"))
            if len(term) < 3
            else (f"%{escaped}%",)
        )
        ean = barcodes and term.isdigit()
        clauses.append(
            "("
            + " OR ".join(
                f"{column} LIKE ? ESCAPE '\\' COLLATE NOCASE"
                for column in ("name", "brand")
                for _ in patterns
            )
            + (" OR barcode = ?" if ean else "")
            + ")"
        )
        params.extend(patterns * 2)
        if ean:
            params.append(term)
    return clauses, params


def _name_key(name: str) -> str:
    """A product name as German readers sort it: no case, umlauts as vowels."""
    folded = unicodedata.normalize("NFKD", name.casefold().replace("ß", "ss"))
    return "".join(c for c in folded if not unicodedata.combining(c))


def _relevance(name: str, query: str | None) -> int:
    """How well a listed product's name answers a search, best first (#3435).

    0: the name is the search; 1: the name starts with it; 2: every searched
    word starts a word of the name; 3: any other hit (brand, inside a word, EAN).
    Without a search every product ranks the same.
    """
    term = _name_key(" ".join((query or "").split()))
    if not term:
        return 0
    key = _name_key(name)
    if key == term:
        return 0
    if key.startswith(term):
        return 1
    words = re.split(r"[^0-9a-z]+", key)
    if all(any(word.startswith(part) for word in words) for part in term.split()):
        return 2
    return 3


def row_values(row: Any) -> tuple[Any, ...]:
    """A row's values in column order: the app's rows are dicts, tests' sqlite3.Row."""
    return tuple(row.values()) if isinstance(row, Mapping) else tuple(row)


# One product's use in the meal log: how many meals, and the newest meal day.
type ProductUse = tuple[int, str]


def _merged_use(
    first: tuple[int, str | None] | None, second: tuple[int, str | None] | None
) -> tuple[int, str | None]:
    """Two uses as one: the counts added, the newer day kept."""
    days = [day for day in ((first or (0, None))[1], (second or (0, None))[1]) if day]
    return (
        (first or (0, None))[0] + (second or (0, None))[0],
        max(days) if days else None,
    )


def basis_product_ids(basis: Any) -> set[str]:
    """The saved products and database foods one logged meal used (#3435).

    A single product's basis names it under ``product``, a database meal its
    ``ingredients``, a composite meal each component's own basis.
    """
    if not isinstance(basis, dict):
        return set()
    ingredients = basis.get("ingredients")
    items = [
        basis.get("product"),
        basis.get("food"),
        *(ingredients if isinstance(ingredients, list) else []),
    ]
    found = {
        item["id"]
        for item in items
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    components = basis.get("components")
    for component in components if isinstance(components, list) else ():
        if isinstance(component, dict):
            found |= basis_product_ids(component.get("nutrition_basis"))
    return found


class NutritionProductRepository:
    """Persist athlete-confirmed food products independently from meal logs.

    Own products are the canonical products of origin ``own``; foods saved from
    a database lookup belong to FoodDatabaseEntryRepository.
    """

    _COLUMNS = (
        "id, barcode, name, brand, basis_amount, basis_unit, kcal, carbs_g, "
        "protein_g, fat_g, sugar_g, fiber_g, salt_g, saturated_fat_g, source, "
        "source_url, external_id, "
        "provenance, extraction_confidence, favorite, status, created_at, updated_at, details, "
        "portion_amount, portion_unit, package_amount, package_unit"
    )
    _SELECT = f"SELECT {_COLUMNS} FROM nutrition_products"
    # Listings of own and database products name where each product comes from.
    _LISTING_SELECT = f"SELECT {_COLUMNS}, origin, fetched_at FROM nutrition_products"

    @staticmethod
    def _row(row: Any) -> dict[str, Any]:
        product = dict(row)
        try:
            product["provenance"] = json.loads(product["provenance"])
        except KeyError, TypeError, ValueError:
            product["provenance"] = {"kind": product.get("source", "manual")}
        details = json.loads(product.pop("details"))
        # Which empty fields a database filled, with origin and fetch time.
        product["filled_fields"] = details.get("filled_fields", {})
        # "Nicht vorschlagen" (#4993) is present only while set.
        if details.get(NOT_SUGGEST_KEY) is True:
            product[NOT_SUGGEST_KEY] = True
        if product.get("origin", "own") != "own":
            # A database food's sizes are its database's, unless the athlete's own.
            own = own_size_fields(product["filled_fields"])
            product.update(
                (key, details.get(key)) for key in PRODUCT_SIZE_FIELDS if key not in own
            )
        else:
            # Caffeine from the label (#4930) lives in details: no column for it.
            product["caffeine_mg"] = details.get(CAFFEINE_KEY)
            if details.get(FOOD_GROUP_KEY):
                product[FOOD_GROUP_KEY] = details[FOOD_GROUP_KEY]
        return product

    @staticmethod
    def list_incomplete(
        db: Any,
        limit: int = 50,
        ids: Sequence[str] | None = None,
        *,
        saturated_fat: bool = False,
        after: str | None = None,
    ) -> list[dict[str, Any]]:
        """Active own products and stored database foods with an empty core field.

        A food whose EAN an own product holds is listed as that product only.
        Each row names its ``origin`` and the ``missing_fields``; ``ids`` narrows
        the list to those products. ``saturated_fat`` counts an empty saturated
        fat as a gap too. ``after`` starts behind that product in the list's
        order, so products filled between pages skip nothing (#5099); an unknown
        id starts from the top.
        """
        gaps = NUTRIENT_COLUMNS if saturated_fat else CORE_NUTRIENT_COLUMNS
        wanted = list(ids or ())
        start = (
            db.execute(
                "SELECT origin <> 'own' AS other, name, id FROM nutrition_products "
                "WHERE id = ?",
                (after,),
            ).fetchone()
            if after
            else None
        )
        rows = db.execute(
            "SELECT id, origin, name, brand, barcode, basis_amount, basis_unit, "
            + ", ".join(NUTRIENT_COLUMNS)
            + " FROM nutrition_products WHERE ("
            + " OR ".join(f"{key} IS NULL" for key in gaps)
            + f") AND {_LISTED} "
            + (f"AND id IN ({','.join('?' * len(wanted))}) " if ids is not None else "")
            + (
                "AND (origin <> 'own', name COLLATE NOCASE, id) > (?, ?, ?) "
                if start
                else ""
            )
            + "ORDER BY origin <> 'own', name COLLATE NOCASE, id LIMIT ?",
            (
                *wanted,
                *((start["other"], start["name"], start["id"]) if start else ()),
                max(1, min(int(limit), 100)),
            ),
        ).fetchall()
        found = [dict(row) for row in rows]
        return [
            {
                **{
                    key: value
                    for key, value in row.items()
                    if key not in NUTRIENT_COLUMNS
                },
                "missing_fields": [key for key in gaps if row[key] is None],
            }
            for row in found
        ]

    def list(
        self,
        db: Any,
        *,
        query: str | None = None,
        barcode: str | None = None,
        include_archived: bool = False,
        limit: int = 50,
        favorites_first: bool = False,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = ["origin = 'own'"]
        params: list[Any] = []
        if not include_archived:
            clauses.append("status = 'active'")
        if barcode:
            clauses.append("barcode = ?")
            params.append(barcode)
        if (found := _term_clauses(query)) is None:
            return []
        clauses.extend(found[0])
        params.extend(found[1])
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = db.execute(
            self._SELECT
            + where
            + (" ORDER BY favorite DESC," if favorites_first else " ORDER BY")
            + " updated_at DESC, name COLLATE NOCASE LIMIT ?",
            (*params, max(1, min(int(limit), 100))),
        ).fetchall()
        return [self._row(row) for row in rows]

    def list_all(
        self,
        db: Any,
        *,
        query: str | None = None,
        limit: int | None = 1000,
        usage: Mapping[str, ProductUse] | None = None,
    ) -> builtins.list[dict[str, Any]]:
        """Active own products and stored database foods together.

        The search covers name, brand and EAN. Each product names its
        ``origin``, ``fetched_at``, ``missing_fields`` and ``usage_count`` (the
        logged meals that used it, from ``usage``) and ``last_used`` (the newest
        meal day, or None; #3444). The order is the search's
        relevance, then the most used, then the name (#3435). ``limit`` None
        lists every product (the refresh-all run, #3299).
        """
        if (found := _term_clauses(query, barcodes=True)) is None:
            return []
        rows = db.execute(
            self._LISTING_SELECT
            + f" WHERE {_LISTED}"
            + "".join(f" AND {clause}" for clause in found[0]),
            found[1],
        ).fetchall()
        # Sorted before the cut: SQLite folds ASCII case only, and "Äpfel"
        # belongs under A, not after Z.
        uses = self._with_hidden_foods(db, usage) if usage else {}
        listed = [
            {
                **product,
                "usage_count": uses.get(product["id"], (0, None))[0],
                "last_used": uses.get(product["id"], (0, None))[1],
            }
            for product in (self._listed(row) for row in rows)
        ]
        listed.sort(
            key=lambda product: (
                _relevance(product["name"], query),
                -product["usage_count"],
                _name_key(product["name"]),
                product["id"],
            )
        )
        return listed if limit is None else listed[: max(1, min(int(limit), 1000))]

    @staticmethod
    def used_ids(db: Any, usage: Mapping[str, ProductUse]) -> set[str]:
        """The ids of the products and database foods a confirmed meal used, an
        own product counting the meals of the database food of its EAN (#4993)."""
        return set(NutritionProductRepository._with_hidden_foods(db, usage))

    @staticmethod
    def used_among(db: Any, ids: Iterable[str]) -> set[str]:
        """Those of ``ids`` a confirmed meal used, as ``used_ids`` answers for the
        whole catalog, but bounded by the number of ids (#4993): the meals are
        found by their quoted id in the stored basis, 100 ids a query, and only
        those rows are parsed; an own product also counts the meals of the
        database foods of its EAN."""
        wanted = sorted(set(ids))
        aliases = {product_id: {product_id} for product_id in wanted}
        for start in range(0, len(wanted), 100):
            chunk = wanted[start : start + 100]
            for row in db.execute(
                "SELECT own.id AS own_id, food.id AS food_id "
                "FROM nutrition_products own JOIN nutrition_products food "
                "ON food.barcode = own.barcode AND food.origin <> 'own' "
                "WHERE own.origin = 'own' AND own.status = 'active' "
                f"AND own.id IN ({','.join('?' * len(chunk))})",
                chunk,
            ):
                own_id, food_id = row_values(row)
                aliases[str(own_id)].add(str(food_id))
        searched = sorted(set().union(*aliases.values()))
        seen: set[str] = set()
        for start in range(0, len(searched), 100):
            chunk = searched[start : start + 100]
            clause = " OR ".join("instr(nutrition_basis, ?) > 0" for _ in chunk)
            for row in db.execute(
                f"SELECT nutrition_basis FROM nutrition_logs WHERE planned = 0 AND ({clause})",
                [json.dumps(product_id) for product_id in chunk],
            ):
                try:
                    seen |= basis_product_ids(json.loads(row_values(row)[0]))
                except TypeError, ValueError:
                    continue
        return {product_id for product_id, group in aliases.items() if group & seen}

    @staticmethod
    def _with_hidden_foods(
        db: Any, usage: Mapping[str, ProductUse]
    ) -> dict[str, tuple[int, str | None]]:
        """Usage where an own product also counts the database food of its EAN.

        The list hides such a food behind the own product (``_LISTED``), so the
        meals logged with the food stay counted and dated (#3435, #3444).
        """
        uses: dict[str, tuple[int, str | None]] = dict(usage)
        own: dict[str, str] = {}
        foods: dict[str, list[str]] = {}
        for row in db.execute(
            "SELECT id, barcode, origin FROM nutrition_products "
            "WHERE barcode IS NOT NULL AND (origin <> 'own' OR status = 'active')"
        ):
            product_id, barcode, origin = row_values(row)
            if origin == "own":
                own[str(barcode)] = str(product_id)
            else:
                foods.setdefault(str(barcode), []).append(str(product_id))
        for barcode, product_id in own.items():
            for food_id in foods.get(barcode, []):
                uses[product_id] = _merged_use(uses.get(product_id), usage.get(food_id))
        return uses

    def get_database(self, db: Any, product_id: str) -> dict[str, Any] | None:
        """A stored database food as a product, or None for any other id."""
        row = db.execute(
            self._LISTING_SELECT + " WHERE id = ? AND origin <> 'own'", (product_id,)
        ).fetchone()
        return self._listed(row) if row else None

    def get_any(self, db: Any, product_id: str) -> dict[str, Any] | None:
        """An own product, else a stored database food."""
        return self.get(db, product_id) or self.get_database(db, product_id)

    @staticmethod
    def group_hints(db: Any, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """What the meal plan's food groups read of the stored products of
        ``ids`` (#4993): the manual tag and the database's categories, kept in
        ``details``; a product with neither is absent."""
        wanted = sorted(set(ids))
        found: dict[str, dict[str, Any]] = {}
        for start in range(0, len(wanted), 500):
            chunk = wanted[start : start + 500]
            for row in db.execute(
                "SELECT id, details FROM nutrition_products WHERE id IN "
                f"({','.join('?' * len(chunk))})",
                chunk,
            ):
                details = json.loads(row["details"])
                if hint := {
                    key: details[key]
                    for key in ("food_group", "categories")
                    if details.get(key)
                }:
                    found[row["id"]] = hint
        return found

    def _listed(self, row: Any) -> dict[str, Any]:
        product = self._row(row)
        product["missing_fields"] = [
            key for key in CORE_NUTRIENT_COLUMNS if product[key] is None
        ]
        return product

    @staticmethod
    def active_ids_by_name(db: Any) -> dict[str, builtins.list[str]]:
        """The ids of the active own products by case-folded, trimmed name."""
        found: dict[str, builtins.list[str]] = {}
        for row in db.execute(
            "SELECT id, name FROM nutrition_products "
            "WHERE origin = 'own' AND status = 'active'"
        ):
            found.setdefault(str(row["name"]).strip().casefold(), []).append(row["id"])
        return found

    def get(self, db: Any, product_id: str) -> dict[str, Any] | None:
        row = db.execute(
            self._SELECT + " WHERE id = ? AND origin = 'own'", (product_id,)
        ).fetchone()
        return self._row(row) if row else None

    def save(
        self, db: Any, product: dict[str, Any], *, undo: bool = False
    ) -> dict[str, Any]:
        self._forget_changed_fills(db, product, undo=undo)
        columns = (
            "id",
            "barcode",
            "name",
            "brand",
            "basis_amount",
            "basis_unit",
            "kcal",
            "carbs_g",
            "protein_g",
            "fat_g",
            "sugar_g",
            "fiber_g",
            "salt_g",
            "saturated_fat_g",
            "source",
            "source_url",
            "external_id",
            "provenance",
            "extraction_confidence",
            "favorite",
            "status",
            "created_at",
            "updated_at",
            *PRODUCT_SIZE_FIELDS,
        )
        db.execute(
            "INSERT INTO nutrition_products("
            + ",".join(columns)
            + ") VALUES ("
            + ",".join("?" for _ in columns)
            + ") ON CONFLICT(id) DO UPDATE SET "
            + ",".join(
                f"{column}=excluded.{column}"
                for column in columns
                if column not in {"id", "favorite"}
            )
            + " WHERE nutrition_products.origin = 'own'",
            tuple(
                json.dumps(product.get(column), ensure_ascii=False)
                if column == "provenance"
                else int(bool(product.get(column)))
                if column == "favorite"
                else product.get(column)
                for column in columns
            ),
        )
        db.execute(
            "UPDATE nutrition_products SET details = CASE WHEN ?1 IS NULL "
            f"THEN json_remove(details, '$.{CAFFEINE_KEY}') "
            f"ELSE json_set(details, '$.{CAFFEINE_KEY}', ?1) END "
            "WHERE id = ?2 AND origin = 'own'",
            (product.get(CAFFEINE_KEY), product["id"]),
        )
        db.execute(
            "UPDATE nutrition_products SET details = CASE WHEN ?1 IS NULL "
            f"THEN json_remove(details, '$.{FOOD_GROUP_KEY}') "
            f"ELSE json_set(details, '$.{FOOD_GROUP_KEY}', ?1) END "
            "WHERE id = ?2 AND origin = 'own'",
            (product.get(FOOD_GROUP_KEY), product["id"]),
        )
        return self.get(db, str(product["id"])) or product

    @staticmethod
    def _forget_changed_fills(
        db: Any, product: dict[str, Any], *, undo: bool = False
    ) -> None:
        """A filled field the athlete edits or clears is no longer filled.

        Its mark is kept aside with the value it was written for; an ``undo``
        that brings that value back restores the mark with its origin and
        source page (#5099). A value typed again by hand stays the athlete's.
        """
        row = db.execute(
            "SELECT brand, details, "
            + ", ".join(NUTRIENT_COLUMNS)
            + " FROM nutrition_products WHERE id=? AND origin = 'own'",
            (product.get("id"),),
        ).fetchone()
        if row is None:
            return
        details = json.loads(row["details"])
        filled = details.setdefault("filled_fields", {})
        dropped = details.setdefault(_DROPPED_FILLS_KEY, {})
        changed = [key for key in filled if product.get(key) != row[key]]
        back = [
            key
            for key, mark in dropped.items()
            if undo
            and key not in filled
            and key in product
            and product[key] == mark["value"]
        ]
        if changed or back:
            for key in changed:
                dropped[key] = {**filled.pop(key), "value": row[key]}
            for key in back:
                filled[key] = {
                    name: value
                    for name, value in dropped.pop(key).items()
                    if name != "value"
                }
            db.execute(
                "UPDATE nutrition_products SET details=? WHERE id=?",
                (json.dumps(details, ensure_ascii=False), product["id"]),
            )

    @staticmethod
    def fill_from_database_entries(db: Any, product_id: str, barcode: str) -> bool:
        """Fill an own product's empty fields from the stored foods of its EAN.

        The newest food fills first; the foods stay stored, listed under the
        own product instead of as separate entries. Return whether any field
        was filled.
        """
        filled = False
        for entry in FoodDatabaseEntryRepository().by_barcode(db, barcode):
            filled |= fill_empty_product_fields(
                db, product_id, entry, entry["fetched_at"]
            )
        return filled

    def set_favorite(self, db: Any, product_id: str, favorite: bool) -> bool:
        # Only the flag changes: saving a product or re-checking a stored
        # database food never resets it.
        return (
            db.execute(
                "UPDATE nutrition_products SET favorite=? WHERE id=?",
                (int(favorite), product_id),
            ).rowcount
            > 0
        )

    @staticmethod
    def set_not_suggest(db: Any, product_id: str, value: bool) -> bool:
        """Set or clear "nicht vorschlagen" of a product or stored database
        food (#4993); only ``details`` changes, so a save or a re-check keeps it."""
        return (
            db.execute(
                "UPDATE nutrition_products SET details = "
                + (
                    f"json_set(details, '$.{NOT_SUGGEST_KEY}', json('true'))"
                    if value
                    else f"json_remove(details, '$.{NOT_SUGGEST_KEY}')"
                )
                + " WHERE id=?",
                (product_id,),
            ).rowcount
            > 0
        )

    @staticmethod
    def marked(db: Any) -> builtins.list[dict[str, Any]]:
        """The active products and stored database foods with a star or
        "nicht vorschlagen" (#4993), with their basis, nutrients and group
        hints; the newest first."""
        return [
            {
                **{
                    key: row[key]
                    for key in (
                        "id",
                        "origin",
                        "name",
                        "basis_amount",
                        "basis_unit",
                        "favorite",
                        *NUTRIENT_COLUMNS,
                    )
                },
                **{
                    key: details[key]
                    for key in ("food_group", "categories")
                    if details.get(key)
                },
                NOT_SUGGEST_KEY: details.get(NOT_SUGGEST_KEY) is True,
            }
            for row in db.execute(
                "SELECT id, origin, name, basis_amount, basis_unit, favorite, "
                + ", ".join(NUTRIENT_COLUMNS)
                + ", details FROM nutrition_products WHERE status = 'active' "
                f"AND (favorite = 1 OR json_extract(details, '$.{NOT_SUGGEST_KEY}') = 1)"
                " ORDER BY updated_at DESC, id"
            )
            for details in (json.loads(row["details"]),)
        ]

    def delete(self, db: Any, product_id: str) -> bool:
        return (
            db.execute(
                "DELETE FROM nutrition_products WHERE id=? AND origin = 'own'",
                (product_id,),
            ).rowcount
            > 0
        )

    def archive(self, db: Any, product_id: str, updated_at: str) -> bool:
        return (
            db.execute(
                "UPDATE nutrition_products SET status='archived', updated_at=? "
                "WHERE id=? AND status='active' AND origin = 'own'",
                (updated_at, product_id),
            ).rowcount
            > 0
        )


class FoodDatabaseEntryRepository:
    """Persist foods saved automatically from database lookups as canonical products.

    An entry is a nutrition_products row whose origin names its database and
    whose id is the database's food id. The fields the product columns do not
    hold stay in ``details``, so an entry reads back as the food it stored. The
    own product of an EAN wins: its foods stay stored for lookups but are not
    listed as entries of their own.
    """

    _SELECT = (
        "SELECT id, barcode, name, brand, basis_amount, basis_unit, "
        + ", ".join(NUTRIENT_COLUMNS)
        + ", source_url, details, fetched_at, "
        + ", ".join(PRODUCT_SIZE_FIELDS)
        + " FROM nutrition_products WHERE origin <> 'own'"
    )
    _COLUMN_FIELDS = frozenset(
        {
            "id",
            "name",
            "brands",
            "basis_amount",
            "basis_unit",
            "per_100",
            "source_url",
            "barcode",
        }
    )

    # Stored food fields a column holds only as text; others stay in details.
    _TEXT_FIELDS = (("brands", "brand"), ("source_url", "source_url"))

    @staticmethod
    def _entry(row: Any) -> dict[str, Any]:
        details = json.loads(row["details"])
        # Foods stored before sugar, fibre and salt were read lack those keys.
        # A filled one is present; undo empties it, so it is absent again.
        # Saturated fat (#5045) is absent while unknown: no stored food had it before.
        absent = {
            key for key in details.pop("absent_nutrients", ()) if row[key] is None
        } | ({"saturated_fat_g"} if row["saturated_fat_g"] is None else set())
        missing = details.pop("absent_fields", ())
        entry = {
            "id": row["id"],
            "name": row["name"],
            "brands": row["brand"],
            "basis_amount": row["basis_amount"],
            "basis_unit": row["basis_unit"],
            "per_100": {key: row[key] for key in NUTRIENT_COLUMNS if key not in absent},
            "source_url": row["source_url"],
            **details,
            "fetched_at": row["fetched_at"],
        }
        for field in missing:
            entry.pop(field, None)
        entry.update(
            (key, row[key]) for key in own_size_fields(details.get("filled_fields", {}))
        )
        if row["barcode"] and str(row["id"]).startswith("yazio:"):
            entry["barcode"] = row["barcode"]
        return entry

    def get(self, db: Any, food_id: str) -> dict[str, Any] | None:
        row = db.execute(self._SELECT + " AND id=?", (food_id,)).fetchone()
        return self._entry(row) if row else None

    def by_barcode(self, db: Any, barcode: str) -> list[dict[str, Any]]:
        """Return the entries of any source with this barcode, newest first."""
        if not barcode:
            return []
        rows = db.execute(
            self._SELECT + " AND barcode=? ORDER BY fetched_at DESC LIMIT 5",
            (barcode,),
        ).fetchall()
        return [self._entry(row) for row in rows]

    def search(
        self,
        db: Any,
        query: str,
        *,
        limit: int = 8,
        offset: int = 0,
        prefix: str = "",
    ) -> list[dict[str, Any]]:
        """Return entries whose name or brand contains every word of the query.

        A prefix such as "yazio:" restricts the entries to one source.

        An empty query lists everything, newest first. A query without any
        usable word matches nothing rather than a broader set.
        """
        terms = [
            term
            for word in query.split()
            if len(term := word.strip(",.()/-!?:;+&")) >= 2
        ][:20]
        if query.strip() and not terms:
            return []
        clauses = []
        params: list[Any] = []
        if prefix:
            clauses.append("id GLOB ?")
            params.append(
                prefix.replace("[", "[[]").replace("*", "[*]").replace("?", "[?]") + "*"
            )
        for term in terms:
            escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append(
                "(name LIKE ? ESCAPE '\\' COLLATE NOCASE "
                "OR brand LIKE ? ESCAPE '\\' COLLATE NOCASE)"
            )
            params.extend((f"%{escaped}%", f"%{escaped}%"))
        # A food whose EAN an own product holds is listed as that product.
        clauses.append(_NOT_HELD_BY_OWN)
        rows = db.execute(
            self._SELECT
            + "".join(f" AND {clause}" for clause in clauses)
            + " ORDER BY fetched_at DESC, id LIMIT ? OFFSET ?",
            (*params, max(1, min(int(limit), 100)), max(0, int(offset))),
        ).fetchall()
        return [self._entry(row) for row in rows]

    def upsert(
        self, db: Any, food: dict[str, Any], fetched_at: str, updated_at: str = ""
    ) -> bool:
        """Store or refresh a fetched food; return whether it was stored.

        An own product that holds the food's id keeps its row unchanged.
        """
        payload = {key: value for key, value in food.items() if key != "fetched_at"}
        food_id = str(payload["id"])
        origin = database_origin(food_id)
        # Only Yazio and Open Food Facts foods have an EAN; a BLS code is none.
        ean = ""
        if origin == "yazio":
            ean = str(payload.get("barcode") or "")
        elif origin == "open_food_facts":
            ean = food_id.removeprefix("off:")
        barcode = ean or None
        per_100 = payload.get("per_100")
        per_100 = per_100 if isinstance(per_100, dict) else {}
        details = {
            key: value
            for key, value in payload.items()
            if key not in self._COLUMN_FIELDS
        }
        if absent := [key for key in NUTRIENT_COLUMNS if key not in per_100]:
            details["absent_nutrients"] = absent
        for field, _column in self._TEXT_FIELDS:
            if field not in payload:
                details.setdefault("absent_fields", []).append(field)
            elif not isinstance(payload[field], str):
                details[field] = payload[field]
        # A refetch replaces the stored values; origin and identity stay.
        refreshed = {
            "name": payload["name"],
            "brand": str(payload.get("brands") or ""),
            "basis_amount": payload.get("basis_amount") or 100,
            "basis_unit": payload.get("basis_unit"),
            **{key: per_100.get(key) for key in NUTRIENT_COLUMNS},
            "source_url": str(payload.get("source_url") or ""),
            "details": json.dumps(details, ensure_ascii=False),
            "fetched_at": fetched_at,
            "updated_at": updated_at or fetched_at,
        }
        values = {
            "id": food_id,
            "barcode": barcode,
            **refreshed,
            "source": origin,
            "external_id": food_id,
            "provenance": json.dumps({"kind": origin}),
            "origin": origin,
            "created_at": updated_at or fetched_at,
        }
        return (
            db.execute(
                "INSERT INTO nutrition_products("
                + ", ".join(values)
                + ") VALUES ("
                + ", ".join("?" for _ in values)
                + ") ON CONFLICT(id) DO UPDATE SET "
                "barcode=COALESCE(excluded.barcode, barcode), "
                + ", ".join(f"{column}=excluded.{column}" for column in refreshed)
                + " WHERE nutrition_products.origin <> 'own'",
                tuple(values.values()),
            ).rowcount
            > 0
        )

    def restore_nutrients(
        self,
        db: Any,
        food_id: str,
        values: Mapping[str, Any],
        marks: Mapping[str, Any] | None = None,
    ) -> None:
        """Put nutrient values back, with the origin marks they had then.

        ``marks`` are the recorded marks when the undone change altered them;
        otherwise the marks stay, except that an emptied value has no origin.
        """
        row = db.execute(
            "SELECT details FROM nutrition_products WHERE id=? AND origin <> 'own'",
            (food_id,),
        ).fetchone()
        if row is None or not values:
            return
        details = json.loads(row["details"])
        if marks is not None:
            details["filled_fields"] = dict(marks)
        for key, value in values.items() if marks is None else ():
            if value is None:
                details.get("filled_fields", {}).pop(key, None)
        db.execute(
            _UPDATE_PRODUCT
            + ", ".join(f"{key}=?" for key in values)
            + ", details=? WHERE id=?",
            (*values.values(), json.dumps(details, ensure_ascii=False), food_id),
        )

    def edit_nutrients(
        self, db: Any, food_id: str, values: Mapping[str, Any], edited_at: str
    ) -> None:
        """Write the athlete's nutrient values and sizes; each is marked ``manual``.

        An emptied nutrient is no longer marked; an emptied size stays the
        athlete's, so the database's size does not return (#4440).
        """
        row = db.execute(
            "SELECT details FROM nutrition_products WHERE id=? AND origin <> 'own'",
            (food_id,),
        ).fetchone()
        if row is None or not values:
            return
        details = json.loads(row["details"])
        marks = details.setdefault("filled_fields", {})
        for key, value in values.items():
            if value is None and key in NUTRIENT_COLUMNS:
                marks.pop(key, None)
            else:
                marks[key] = {"origin": MANUAL_ORIGIN, "fetched_at": edited_at}
        db.execute(
            _UPDATE_PRODUCT
            + ", ".join(f"{key}=?" for key in values)
            + ", details=?, updated_at=? WHERE id=?",
            (
                *values.values(),
                json.dumps(details, ensure_ascii=False),
                edited_at,
                food_id,
            ),
        )

    def delete(self, db: Any, food_id: str) -> bool:
        return (
            db.execute(
                "DELETE FROM nutrition_products WHERE id=? AND origin <> 'own'",
                (food_id,),
            ).rowcount
            > 0
        )


class KeyValueRepository:
    """Read and write the application's durable key/value settings."""

    def __init__(self, now: Callable[[], str]):
        self._now = now

    def get(self, db: Any, key: str) -> str | None:
        row = db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def get_json_fields(self, db: Any, key: str, fields: tuple[str, ...]) -> str | None:
        """Read selected JSON fields without decoding unrelated data in Python."""
        if not fields:
            return "{}"
        arguments = ", ".join("?, value -> ?" for _ in fields)
        parameters = tuple(item for field in fields for item in (field, f"$.{field}"))
        row = db.execute(
            "SELECT CASE WHEN json_valid(value) THEN "
            f"json_object({arguments}) END AS value FROM kv WHERE key = ?",
            (*parameters, key),
        ).fetchone()
        return row["value"] if row else None

    def set(self, db: Any, key: str, value: str) -> None:
        db.execute(
            "INSERT INTO kv(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, self._now()),
        )

    def delete(self, db: Any, key: str) -> None:
        db.execute("DELETE FROM kv WHERE key = ?", (key,))

    def keys_with_prefix(self, db: Any, prefix: str) -> list[str]:
        rows = db.execute(
            "SELECT key FROM kv WHERE substr(key, 1, ?) = ? ORDER BY updated_at DESC",
            (len(prefix), prefix),
        ).fetchall()
        return [str(row["key"]) for row in rows]

    def delete_prefix(self, db: Any, prefix: str) -> None:
        # substr, not LIKE: "_" in a prefix would match any character.
        db.execute("DELETE FROM kv WHERE substr(key, 1, ?) = ?", (len(prefix), prefix))

    def delete_prefix_before(
        self, db: Any, prefix: str, cutoff: str, keep: int = 0
    ) -> None:
        """Delete the keys of ``prefix`` last written before ``cutoff`` (#3761),
        except the ``keep`` newest of them (#4402)."""
        db.execute(
            "DELETE FROM kv WHERE substr(key, 1, ?) = ? AND updated_at < ? "
            "AND key NOT IN (SELECT key FROM kv WHERE substr(key, 1, ?) = ? "
            "ORDER BY updated_at DESC LIMIT ?)",
            (len(prefix), prefix, cutoff, len(prefix), prefix, keep),
        )


class SessionRepository:
    """Persist authentication sessions without owning their transaction."""

    def cleanup_expired(self, db: Any, now: float, limit: int) -> int:
        return db.execute(
            "DELETE FROM sessions WHERE token_hash IN ("
            "SELECT token_hash FROM sessions WHERE expires_at <= ? LIMIT ?"
            ")",
            (now, limit),
        ).rowcount

    def get(self, db: Any, token_hash: str) -> Any:
        return db.execute(
            "SELECT csrf_hash, expires_at, last_seen FROM sessions WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()

    def delete(self, db: Any, token_hash: str) -> None:
        db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def touch(self, db: Any, token_hash: str, last_seen: str) -> None:
        db.execute(
            "UPDATE sessions SET last_seen = ? WHERE token_hash = ?",
            (last_seen, token_hash),
        )

    def create(
        self,
        db: Any,
        token_hash: str,
        csrf_hash: str,
        expires_at: float,
        created_at: str,
        last_seen: str,
    ) -> None:
        db.execute(
            "INSERT INTO sessions(token_hash, csrf_hash, expires_at, created_at, last_seen) "
            "VALUES (?, ?, ?, ?, ?)",
            (token_hash, csrf_hash, expires_at, created_at, last_seen),
        )

    def list_csrf(self, db: Any) -> list[Any]:
        return db.execute("SELECT csrf_hash, expires_at FROM sessions").fetchall()


class ReadinessRepository:
    """Provide the minimal persistence probe used by readiness checks."""

    def database_available(self, db: Any) -> bool:
        return bool(db.execute("SELECT 1").fetchone())


class StateVersionRepository:
    """Read compact counters used to version public state projections."""

    def counters(self, db: Any) -> dict[str, Any]:
        return {
            "observations": db.execute(
                "SELECT COUNT(*) AS count FROM observations"
            ).fetchone(),
        }


class ProfileRepository:
    """Persist the serialized athlete profile through the key/value store."""

    _KEY = "profile"

    def __init__(self, key_value: KeyValueRepository):
        self._key_value = key_value

    def get(self, db: Any) -> str | None:
        return self._key_value.get(db, self._KEY)

    def set(self, db: Any, payload: str) -> None:
        self._key_value.set(db, self._KEY, payload)


NUTRITION_MACRO_FIELDS = ("carbs_g", "protein_g", "fat_g")
_NUTRITION_ENTRY_COLUMNS = (
    "id, meal_date, logged_at, meal_type, description, kcal, carbs_g, protein_g, "
    "fat_g, source, nutrition_basis, sync_state, created_at, updated_at, "
    "logged_time_known, volume_ml, session_id, planned, template_id"
)


def nutrition_macro_totals(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Return complete daily macro totals and display-only sums of known values.

    A total_* field stays None unless every entry reports that macro, so sync,
    approval and Coach context never treat a partial sum as a daily total. A day
    without entries has no totals either: they are unknown, not zero.
    """
    totals: dict[str, Any] = {}
    known_totals: dict[str, float | None] = {}
    for field in NUTRITION_MACRO_FIELDS:
        known = [
            float(entry[field]) for entry in entries if entry.get(field) is not None
        ]
        known_totals[field] = round(sum(known), 1) if known else None
        totals[f"total_{field}"] = (
            round(sum(known), 1) if entries and len(known) == len(entries) else None
        )
    totals["known_macro_totals"] = known_totals
    totals["entries_without_macros"] = sum(
        1
        for entry in entries
        if any(entry.get(field) is None for field in NUTRITION_MACRO_FIELDS)
    )
    return totals


class NutritionRepository:
    """Persist and query logged meals and nutrition totals without owning a connection."""

    def __init__(self, now: Callable[[], str]):
        self._now = now

    @staticmethod
    def _entry(row: Any) -> dict[str, Any]:
        entry = dict(row)
        basis = json.loads(entry["nutrition_basis"])
        # The uncertain-meal flag rides in the basis JSON, no schema change (#3100).
        entry["estimate_uncertain"] = basis.pop("uncertain", False) is True
        # So is the mark that a write chose the Garmin activity or none (#4912);
        # the mark of a session link before v36 (#3234) means nothing any more.
        basis.pop("session_chosen", None)
        entry["session_chosen"] = basis.pop(_GARMIN_LINK_CHOSEN, False) is True
        entry["nutrition_basis"] = basis
        entry["logged_time_known"] = bool(entry["logged_time_known"])
        entry["planned"] = bool(entry["planned"])
        return entry

    @staticmethod
    def product_usage(db: Any) -> dict[str, ProductUse]:
        """Each saved product's or database food's logged meals and newest meal day.

        Read from the meal log every time, so logging, editing, deleting and
        undoing a meal keep it right without a stored count (#3435, #3444).
        """
        counts: Counter[str] = Counter()
        last: dict[str, str] = {}
        # A draft meal is no use of its products until it is eaten (#4932).
        for row in db.execute(
            "SELECT meal_date, nutrition_basis FROM nutrition_logs WHERE planned = 0"
        ):
            day, text = row_values(row)
            try:
                found = basis_product_ids(json.loads(text))
            except TypeError, ValueError:
                continue
            counts.update(found)
            for product_id in found:
                last[product_id] = max(last.get(product_id, ""), str(day))
        return {
            product_id: (count, last[product_id])
            for product_id, count in counts.items()
        }

    @staticmethod
    def _basis_json(entry: dict[str, Any]) -> str:
        basis = {
            key: value
            for key, value in (entry.get("nutrition_basis") or {}).items()
            if key not in {"uncertain", "session_chosen", _GARMIN_LINK_CHOSEN}
        }
        if entry.get("estimate_uncertain") is True:
            basis["uncertain"] = True
        if entry.get("session_chosen") is True:
            basis[_GARMIN_LINK_CHOSEN] = True
        return json.dumps(basis, ensure_ascii=False)

    def create(self, db: Any, entry: dict[str, Any]) -> dict[str, Any]:
        now = self._now()
        entry_id = str(entry["id"])
        db.execute(
            "INSERT INTO nutrition_logs(id, meal_date, logged_at, meal_type, description, kcal, carbs_g, protein_g, fat_g, source, nutrition_basis, sync_state, created_at, updated_at, logged_time_known, volume_ml, session_id, planned, template_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry_id,
                entry["meal_date"],
                entry["logged_at"],
                entry["meal_type"],
                entry["description"],
                entry["kcal"],
                entry.get("carbs_g"),
                entry.get("protein_g"),
                entry.get("fat_g"),
                entry.get("source", "manual"),
                self._basis_json(entry),
                entry.get("sync_state", "local"),
                now,
                now,
                1 if entry.get("logged_time_known", True) else 0,
                entry.get("volume_ml"),
                entry.get("session_id"),
                1 if entry.get("planned") is True else 0,
                entry.get("template_id"),
            ),
        )
        return self.get(db, entry_id) or entry

    def get(self, db: Any, entry_id: str) -> dict[str, Any] | None:
        row = db.execute(
            f"SELECT {_NUTRITION_ENTRY_COLUMNS} FROM nutrition_logs WHERE id = ?",
            (entry_id,),
        ).fetchone()
        return self._entry(row) if row else None

    def update(
        self, db: Any, entry_id: str, entry: dict[str, Any]
    ) -> dict[str, Any] | None:
        now = self._now()
        existing = self.get(db, entry_id)
        if not existing:
            return None
        cursor = db.execute(
            "UPDATE nutrition_logs SET meal_date=?, logged_at=?, meal_type=?, description=?, kcal=?, carbs_g=?, protein_g=?, fat_g=?, source=?, nutrition_basis=?, sync_state=?, logged_time_known=?, volume_ml=?, session_id=?, planned=?, template_id=?, updated_at=? "
            "WHERE id=?",
            (
                entry["meal_date"],
                entry["logged_at"],
                entry["meal_type"],
                entry["description"],
                entry["kcal"],
                entry.get("carbs_g"),
                entry.get("protein_g"),
                entry.get("fat_g"),
                entry.get("source", "manual"),
                self._basis_json(entry),
                entry.get("sync_state", "local"),
                1 if entry.get("logged_time_known", True) else 0,
                entry.get("volume_ml"),
                entry.get("session_id"),
                # An update keeps a draft a draft unless it names the state.
                1 if entry.get("planned", existing["planned"]) is True else 0,
                # An edit keeps the pot an entry was logged from (#5000).
                entry.get("template_id", existing["template_id"]),
                now,
                entry_id,
            ),
        )
        if cursor.rowcount == 0:
            return None
        return self.get(db, entry_id)

    def delete(self, db: Any, entry_id: str) -> bool:
        existing = self.get(db, entry_id)
        if not existing:
            return False
        cursor = db.execute("DELETE FROM nutrition_logs WHERE id = ?", (entry_id,))
        return cursor.rowcount > 0

    def list_by_date(
        self, db: Any, meal_date: str, *, planned: bool = False
    ) -> list[dict[str, Any]]:
        """The day's eaten entries, or with ``planned`` its draft meals only:
        a draft counts nowhere until it is confirmed (#4932)."""
        rows = db.execute(
            f"SELECT {_NUTRITION_ENTRY_COLUMNS} "
            "FROM nutrition_logs WHERE meal_date = ? AND planned = ? "
            "ORDER BY logged_at ASC, created_at ASC",
            (meal_date, int(planned)),
        ).fetchall()
        return [self._entry(row) for row in rows]

    def list_by_range(
        self, db: Any, start_date: str, end_date: str, *, planned: bool = False
    ) -> list[dict[str, Any]]:
        """The eaten entries of the days, or with ``planned`` the drafts only."""
        rows = db.execute(
            f"SELECT {_NUTRITION_ENTRY_COLUMNS} "
            "FROM nutrition_logs WHERE meal_date >= ? AND meal_date <= ? AND planned = ? "
            "ORDER BY meal_date ASC, logged_at ASC",
            (start_date, end_date, int(planned)),
        ).fetchall()
        return [self._entry(row) for row in rows]

    @staticmethod
    def count_on(db: Any, day: str) -> int:
        """The number of meals of one local day."""
        row = db.execute(
            "SELECT COUNT(*) AS count FROM nutrition_logs WHERE meal_date = ?", (day,)
        ).fetchone()
        return int(row["count"])

    def list_by_product(self, db: Any, product_id: str) -> list[dict[str, Any]]:
        """The meals that used a saved product or database food, newest first."""
        rows = db.execute(
            f"SELECT {_NUTRITION_ENTRY_COLUMNS} FROM nutrition_logs "
            "WHERE instr(nutrition_basis, ?) > 0 "
            "ORDER BY meal_date DESC, logged_at DESC, id",
            (product_id,),
        ).fetchall()
        entries = [self._entry(row) for row in rows]
        return [
            entry
            for entry in entries
            if product_id in basis_product_ids(entry["nutrition_basis"])
        ]

    def day_summary(self, db: Any, meal_date: str) -> dict[str, Any]:
        entries = self.list_by_date(db, meal_date)
        return {
            "date": meal_date,
            "total_kcal": sum(int(e["kcal"]) for e in entries),
            **nutrition_macro_totals(entries),
            "entry_count": len(entries),
            "entries": entries,
        }
