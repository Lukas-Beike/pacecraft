"""One description per Coach tool; the tool tables are derived from it.

A ``ToolSpec`` names the Coach tool service the dispatch calls, the effect
class, the write-gate domain and gate facts, the plan and transaction traits,
and the German receipt and action labels. The schema sent to the model stays in
``backend/coach/tool_schemas.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

# Effect classes (backend/coach/capabilities.py).
READ = "read"
# The MCP credential scope that offers a tool (#4389); a tool without one is
# never offered over MCP, so a new tool stays excluded until reviewed. Two
# levels (#4519): "Lesend" reads, "Schreibend" (the former Vollzugriff,
# #4402) also writes under the full-scope rules.
MCP_READ = "read"
MCP_FULL = "full"
PROVIDER_READ_JOB = "provider_read_job"
REMOTE_WRITE = "remote_write"
CONDITIONAL_REMOTE_WRITE = "conditional_remote_write"
LOCAL_WRITE = "local_write"

# Write-gate domains (backend/coach/write_gate.py).
PLANNING = "planning"
PROFILE = "profile"
COMPETITION = "competition"
CHECKIN = "checkin"
NUTRITION = "nutrition"
# Körper's weight, body fat and skinfolds (#3640).
BODY = "body"
UNDO = "undo"
REMOTE_INTERVALS = "remote_intervals"
REMOTE_GARMIN = "remote_garmin"

# The Coach tool service the dispatch calls (it may delegate further).
READS = "CoachReadToolService"
PROFILE_UPDATE = "CoachProfileUpdateService"
ATHLETE_RECORDS = "CoachAthleteRecordToolService"
SYNC = "CoachSyncToolService"
UNDO_TOOLS = "CoachUndoToolService"


# Requirements several tools serve.
ATHLETE_SESSION_CORRECTIONS = (
    "activity-ingestion-and-storage/Athlete session corrections"
)
AP9 = "athlete-profile-and-checkins/AP9"
BODY_ENTRIES = "athlete-profile-and-checkins/Coach body entries"
CA1 = "coach-tool-authority/CA1"
CA2 = "coach-tool-authority/CA2"
CA4 = "coach-tool-authority/CA4"
CA5 = "coach-tool-authority/CA5"
CA6 = "coach-tool-authority/CA6"
CP7 = "coach-context-and-provenance/CP7"
TL6 = "training-library/TL6"


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    owner: str
    effect: str = LOCAL_WRITE
    # Write-gate domain; None for reads and for the ungated control and
    # provider-refresh tools.
    domain: str | None = None
    done: str | None = None  # receipt label
    action: str | None = None  # proposal action label
    deletes: bool = False  # needs a confirmed delete request
    whole_plan: bool = False  # creates, replaces or archives a whole plan
    no_record: bool = False  # a draft or preview; changes no record
    record_lists: tuple[str, ...] = ()  # argument lists with one record per item
    bulk_from: int | None = None  # a call reaching this many records counts as bulk
    # Items naming the same record id count once (values of one product
    # from several origins are one product).
    distinct_records: bool = False
    needs_approval: bool = False  # MCP_FULL_ALLOWED must name the approval
    plan_checked: bool = False  # the resulting plan is checked
    self_guarded: bool = False  # the plan check runs inside the tool
    mutates_profile: bool = False  # runs under the profile coordinator
    external_food_lookup: bool = False  # may call the food database
    mcp: str | None = None  # the lowest MCP scope offering it; None: not offered
    # The specification requirements the tool serves, as
    # "<capability>/<requirement id>" or "<capability>/<requirement title>".
    requirements: tuple[str, ...] = ()


def _read(
    name: str,
    owner: str = READS,
    *,
    external_food_lookup: bool = False,
    mcp: str | None = None,
    requirements: tuple[str, ...] = (),
) -> ToolSpec:
    return ToolSpec(
        name,
        owner,
        READ,
        external_food_lookup=external_food_lookup,
        mcp=mcp,
        requirements=requirements,
    )


TOOL_SPECS: tuple[ToolSpec, ...] = (
    _read(
        "read_coach_context",
        mcp=MCP_READ,
        requirements=("coach-context-and-provenance/CP4",),
    ),
    _read(
        "read_profile",
        mcp=MCP_READ,
        requirements=(
            "athlete-profile-and-checkins/AP1",
            "athlete-profile-and-checkins/AP2",
        ),
    ),
    _read(
        "list_change_history",
        mcp=MCP_READ,
        requirements=("change-history-and-undo/HU2",),
    ),
    # Over MCP only a job an MCP call queued, as status and counts (#4402).
    _read(
        "get_sync_job",
        SYNC,
        mcp=MCP_FULL,
        requirements=("coach-context-and-provenance/CP6",),
    ),
    _read(
        "read_nutrition",
        mcp=MCP_READ,
        requirements=(CA1, CA2),
    ),
    _read(
        "check_meal_plan",
        mcp=MCP_READ,
        requirements=(
            "nutrition-diary-and-targets/The check of a proposed meal day",
            CA1,
        ),
    ),
    _read(
        "list_incomplete_nutrition_products",
        mcp=MCP_READ,
        requirements=(
            "food-catalog-and-meal-library/Coach fills empty product fields",
            "food-catalog-and-meal-library/Read-only product audit",
            CA1,
        ),
    ),
    _read(
        "lookup_food",
        external_food_lookup=True,
        mcp=MCP_FULL,
        requirements=(CA1, "coach-context-and-provenance/CP8"),
    ),
    _read(
        "calculate_food_nutrition",
        external_food_lookup=True,
        mcp=MCP_FULL,
        requirements=(CA1, CA2),
    ),
    ToolSpec(
        "update_profile",
        PROFILE_UPDATE,
        domain=PROFILE,
        done="Profil aktualisiert",
        action="Profil aktualisieren",
        mutates_profile=True,
        # Profile and thresholds over MCP through the threshold change (#4525).
        mcp=MCP_FULL,
        requirements=("athlete-profile-and-checkins/AP2",),
    ),
    ToolSpec(
        "save_nutrition_template",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Mahlzeitvorlage gespeichert",
        action="Mahlzeitvorlage speichern",
        external_food_lookup=True,
        mcp=MCP_FULL,
        requirements=(CA6, "coach-tool-authority/CA10"),
    ),
    ToolSpec(
        "save_nutrition_product",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Produkt lokal gespeichert",
        action="Produkt lokal speichern",
        external_food_lookup=True,
        mcp=MCP_FULL,
        requirements=(CA6, "coach-tool-authority/CA10"),
    ),
    ToolSpec(
        "manage_nutrition_products",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Produkte geändert",
        action="Produkte ändern",
        # Over MCP only the favourite (write_gate.MCP_FULL_ACTIONS, #4595).
        mcp=MCP_FULL,
        requirements=("food-catalog-and-meal-library/Coach product management", CA4),
    ),
    ToolSpec(
        "fill_nutrition_product_gaps",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Produktlücken gefüllt",
        action="Produktlücken füllen",
        record_lists=("products",),
        bulk_from=2,
        distinct_records=True,
        mcp=MCP_FULL,
        requirements=(
            "food-catalog-and-meal-library/Coach fills empty product fields",
            "coach-tool-authority/Tool-specific bulk threshold",
            CA4,
        ),
    ),
    ToolSpec(
        "delete_nutrition_template",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Mahlzeitvorlage entfernt",
        action="Mahlzeitvorlage entfernen",
        deletes=True,
        mcp=MCP_FULL,
        requirements=(CA2, CA4),
    ),
    ToolSpec(
        "log_nutrition_template",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Verzehr gespeichert",
        action="Verzehr erfassen",
        mcp=MCP_FULL,
        requirements=(CA2, "coach-tool-authority/CA9"),
    ),
    ToolSpec(
        "save_nutrition_entry",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Ernährungseintrag gespeichert",
        action="Ernährungseintrag speichern",
        mcp=MCP_FULL,
        requirements=(
            CA2,
            "coach-tool-authority/CA3",
            "coach-tool-authority/CA9",
        ),
    ),
    ToolSpec(
        "update_nutrition_entry",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Ernährungseintrag korrigiert",
        action="Ernährungseintrag korrigieren",
        mcp=MCP_FULL,
        requirements=(CA2, "coach-tool-authority/CA3"),
    ),
    ToolSpec(
        "delete_nutrition_entry",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Ernährungseintrag entfernt",
        action="Ernährungseintrag entfernen",
        deletes=True,
        mcp=MCP_FULL,
        requirements=(CA2, CA4),
    ),
    ToolSpec(
        "save_body_entry",
        ATHLETE_RECORDS,
        domain=BODY,
        done="Körperwert gespeichert",
        action="Körperwert speichern",
        mcp=MCP_FULL,
        requirements=(BODY_ENTRIES,),
    ),
    ToolSpec(
        "save_race_fuelling_plan",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Verpflegungsplan gespeichert",
        action="Verpflegungsplan speichern",
        mcp=MCP_FULL,
        requirements=(CA6, "nutrition-diary-and-targets/Race fuelling plan"),
    ),
    ToolSpec(
        "save_session_tolerance",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Verträglichkeit gespeichert",
        action="Verträglichkeit speichern",
        mcp=MCP_FULL,
        requirements=(CA6, "nutrition-diary-and-targets/Gut tolerance per session"),
    ),
    ToolSpec(
        "set_diary_day_mark",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Tageswertung gespeichert",
        action="Tageswertung speichern",
        mcp=MCP_FULL,
        requirements=(CA6, "nutrition-diary-and-targets/Diary day mark"),
    ),
    ToolSpec(
        "save_pot_cook",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Topf als gekocht gespeichert",
        action="Topf als gekocht speichern",
        mcp=MCP_FULL,
        requirements=(CA6, "nutrition-diary-and-targets/Pot remainders"),
    ),
    ToolSpec(
        "copy_meals_as_drafts",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Mahlzeiten als Entwurf kopiert",
        action="Mahlzeiten als Entwurf kopieren",
        # Two or more meals at once are a reviewed bulk (#5004).
        record_lists=("ids",),
        bulk_from=2,
        mcp=MCP_FULL,
        requirements=(CA6, "nutrition-diary-and-targets/Copy meals into drafts"),
    ),
    ToolSpec(
        "save_week_template",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Wochenvorlage gespeichert",
        action="Wochenvorlage speichern",
        mcp=MCP_FULL,
        requirements=(CA6, "nutrition-diary-and-targets/Week templates"),
    ),
    ToolSpec(
        "apply_week_template",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Wochenvorlage als Entwürfe geplant",
        action="Wochenvorlage planen",
        # Plans up to a week of drafts, whatever the arguments: always bulk (#5004).
        bulk_from=1,
        mcp=MCP_FULL,
        requirements=(CA6, "nutrition-diary-and-targets/Week templates"),
    ),
    ToolSpec(
        "save_skinfolds",
        ATHLETE_RECORDS,
        domain=BODY,
        done="Hautfalten gespeichert",
        action="Hautfalten speichern",
        mcp=MCP_FULL,
        requirements=(BODY_ENTRIES,),
    ),
    ToolSpec(
        "start_provider_refresh",
        SYNC,
        PROVIDER_READ_JOB,
        done="Datenabruf beauftragt",
        action="Datenabruf starten",
        mcp=MCP_FULL,
        requirements=("coach-context-and-provenance/CP6",),
    ),
    ToolSpec(
        "undo_training_change",
        UNDO_TOOLS,
        domain=UNDO,
        done="Rückgängig-Vorschau vorbereitet",
        action="Rückgängig-Vorschau erstellen",
        mutates_profile=True,
        mcp=MCP_FULL,
        requirements=(
            "change-history-and-undo/HU3",
            "change-history-and-undo/HU4",
            "change-history-and-undo/HU6",
        ),
    ),
)
SPECS = {spec.name: spec for spec in TOOL_SPECS}


def _names(predicate: Callable[[ToolSpec], bool]) -> frozenset[str]:
    return frozenset(spec.name for spec in TOOL_SPECS if predicate(spec))


READ_ONLY_TOOLS = _names(lambda spec: spec.effect == READ)
PROVIDER_READ_JOB_TOOLS = _names(lambda spec: spec.effect == PROVIDER_READ_JOB)
REMOTE_WRITE_TOOLS = _names(lambda spec: spec.effect == REMOTE_WRITE)
CONDITIONAL_REMOTE_WRITE_TOOLS = _names(
    lambda spec: spec.effect == CONDITIONAL_REMOTE_WRITE
)
UNGATED_TOOLS = PROVIDER_READ_JOB_TOOLS
TOOL_DOMAIN = {spec.name: spec.domain for spec in TOOL_SPECS if spec.domain}
DELETE_TOOLS = _names(lambda spec: spec.deletes)
WHOLE_PLAN_TOOLS = _names(lambda spec: spec.whole_plan)
NO_RECORD_TOOLS = _names(lambda spec: spec.no_record)
RECORD_LISTS = {
    spec.name: spec.record_lists for spec in TOOL_SPECS if spec.record_lists
}
APPROVAL_TOOLS = _names(lambda spec: spec.needs_approval)
BULK_FROM = {spec.name: spec.bulk_from for spec in TOOL_SPECS if spec.bulk_from}
DISTINCT_RECORD_TOOLS = _names(lambda spec: spec.distinct_records)
PLAN_CHECKED_TOOLS = _names(lambda spec: spec.plan_checked)
SELF_GUARDED_TOOLS = _names(lambda spec: spec.self_guarded)
PROFILE_MUTATING_TOOLS = _names(lambda spec: spec.mutates_profile)
EXTERNAL_FOOD_LOOKUP_TOOLS = _names(lambda spec: spec.external_food_lookup)
SYNC_TOOL_NAMES = _names(lambda spec: spec.owner == SYNC)
OPERATION_LABELS = {spec.name: spec.done for spec in TOOL_SPECS if spec.done}
ACTION_LABELS = {spec.name: spec.action for spec in TOOL_SPECS if spec.action}
MCP_SCOPES = {spec.name: spec.mcp for spec in TOOL_SPECS if spec.mcp}
