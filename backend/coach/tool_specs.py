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
CONTROL = "control"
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
PLAN_ARTIFACTS = "CoachPlanArtifactToolService"
PLANNING_CHANGES = "CoachPlanningChangeToolService"
TRAINING_PATCH = "CoachTrainingPatchService"
TEMPLATES = "TrainingTemplateToolService"
LIBRARY_PLANS = "CoachLibraryPlanToolService"
SYNC = "CoachSyncToolService"
PLANNING_ACTIONS = "CoachPlanningActionToolService"
CLARIFICATION = "CoachClarificationService"
EXECUTION = "CoachStructuredToolExecutionService"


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
    needs_approval: bool = False  # the classifier confirms an approved preview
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
    _read("read_training_state", mcp=MCP_READ, requirements=(TL6,)),
    _read("list_recent_activities", mcp=MCP_READ, requirements=(CP7,)),
    _read("get_activity_details", mcp=MCP_READ, requirements=(CP7,)),
    _read(
        "get_training_report",
        mcp=MCP_READ,
        requirements=(
            CP7,
            "competitions-and-seasons/CS7",
        ),
    ),
    _read(
        "read_training_records",
        mcp=MCP_READ,
        requirements=(
            "athlete-profile-and-checkins/AP8",
            AP9,
            "athlete-profile-and-checkins/AP10",
        ),
    ),
    _read("list_workout_library", mcp=MCP_READ, requirements=(TL6,)),
    _read(
        "list_planned_workouts",
        mcp=MCP_READ,
        requirements=("training-library/TL5", TL6),
    ),
    _read(
        "list_change_history",
        mcp=MCP_READ,
        requirements=("change-history-and-undo/HU2",),
    ),
    _read(
        "list_competitions",
        mcp=MCP_READ,
        requirements=(
            "competitions-and-seasons/CS2",
            "coach-context-and-provenance/CP1",
        ),
    ),
    _read(
        "list_training_plans",
        mcp=MCP_READ,
        requirements=("training-plans-and-adaptation/TP4",),
    ),
    _read(
        "read_threshold_estimates",
        mcp=MCP_READ,
        requirements=(
            "athlete-profile-and-checkins/Zones and thresholds on one page per sport",
        ),
    ),
    # Over MCP only a job an MCP call queued, as status and counts (#4402).
    _read(
        "get_sync_job",
        SYNC,
        mcp=MCP_FULL,
        requirements=("coach-context-and-provenance/CP6",),
    ),
    # It contacts the provider (a Garmin check logs in), so it is no plain read:
    # only a turn started by the athlete's own message offers it.
    ToolSpec(
        "check_provider_connection",
        SYNC,
        PROVIDER_READ_JOB,
        done="Verbindung geprüft",
        action="Verbindung prüfen",
        requirements=("provider-connections/Coach connection checks and full resync",),
    ),
    _read(
        "read_nutrition",
        mcp=MCP_READ,
        requirements=(CA1, CA2),
    ),
    _read(
        "list_incomplete_nutrition_products",
        mcp=MCP_READ,
        requirements=(
            "food-catalog-and-meal-library/Coach fills empty product fields",
            CA1,
        ),
    ),
    _read(
        "search_web_for_product_values",
        external_food_lookup=True,
        requirements=(
            "food-catalog-and-meal-library/Coach web search for missing product values",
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
        "save_checkin",
        ATHLETE_RECORDS,
        domain=CHECKIN,
        done="Tages-Check-in gespeichert",
        action="Tages-Check-in speichern",
        mcp=MCP_FULL,
        requirements=(
            "athlete-profile-and-checkins/AP4",
            "athlete-profile-and-checkins/AP5",
            "athlete-profile-and-checkins/AP6",
        ),
    ),
    ToolSpec(
        "save_activity_feedback",
        ATHLETE_RECORDS,
        domain=CHECKIN,
        done="Aktivitätsfeedback gespeichert",
        action="Aktivitätsfeedback speichern",
        mcp=MCP_FULL,
        requirements=("athlete-profile-and-checkins/AP7",),
    ),
    ToolSpec(
        "delete_activity_feedback",
        ATHLETE_RECORDS,
        domain=CHECKIN,
        done="Aktivitätsfeedback entfernt",
        action="Aktivitätsfeedback entfernen",
        deletes=True,
        requirements=("athlete-profile-and-checkins/AP7", CA4),
    ),
    ToolSpec(
        "save_competition",
        ATHLETE_RECORDS,
        domain=COMPETITION,
        done="Wettkampf gespeichert",
        action="Wettkampf speichern",
        mcp=MCP_FULL,
        requirements=("competitions-and-seasons/CS1", "competitions-and-seasons/CS2"),
    ),
    ToolSpec(
        "delete_competition",
        ATHLETE_RECORDS,
        domain=COMPETITION,
        done="Wettkampf entfernt",
        action="Wettkampf entfernen",
        deletes=True,
        mcp=MCP_FULL,
        requirements=("competitions-and-seasons/CS4", CA4),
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
        "refresh_nutrition_products",
        ATHLETE_RECORDS,
        domain=NUTRITION,
        done="Produkte aktualisiert",
        action="Produkte aktualisieren",
        # The food database answers outside the turn's write transaction.
        external_food_lookup=True,
        requirements=("food-catalog-and-meal-library/Coach product management",),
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
        "delete_body_entry",
        ATHLETE_RECORDS,
        domain=BODY,
        done="Körperwert entfernt",
        action="Körperwert entfernen",
        deletes=True,
        requirements=(BODY_ENTRIES, CA4),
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
        "delete_skinfolds",
        ATHLETE_RECORDS,
        domain=BODY,
        done="Hautfalten entfernt",
        action="Hautfalten entfernen",
        deletes=True,
        requirements=(BODY_ENTRIES, CA4),
    ),
    ToolSpec(
        "save_zones",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Zonen gespeichert",
        action="Zonen speichern",
        # Adopting the first threshold saves the profile: its lock comes first.
        mutates_profile=True,
        # Its replace stays a delete MCP never confirms; delete_zones stays off.
        mcp=MCP_FULL,
        requirements=("athlete-profile-and-checkins/Coach zone changes",),
    ),
    ToolSpec(
        "delete_zones",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Zonen entfernt",
        action="Zonen entfernen",
        deletes=True,
        requirements=("athlete-profile-and-checkins/Coach zone changes", CA4),
    ),
    ToolSpec(
        "classify_calendar_event",
        PLANNING_ACTIONS,
        domain=PLANNING,
        done="Termin eingeordnet",
        action="Termin einordnen",
        mcp=MCP_FULL,
        requirements=("external-calendars/Athlete decision per event", CA2),
    ),
    ToolSpec(
        "save_equipment",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Ausrüstung lokal gespeichert",
        action="Ausrüstung speichern",
        mcp=MCP_FULL,
        requirements=("athlete-profile-and-checkins/AP8", CA4),
    ),
    ToolSpec(
        "assign_activity_equipment",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Ausrüstung zugeordnet",
        action="Ausrüstung zuordnen",
        mcp=MCP_FULL,
        requirements=(AP9, CA2),
    ),
    ToolSpec(
        "confirm_activity_session",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Aufzeichnungen bestätigt",
        action="Aufzeichnungen bestätigen",
        mcp=MCP_FULL,
        requirements=(
            ATHLETE_SESSION_CORRECTIONS,
            CA2,
        ),
    ),
    ToolSpec(
        "split_activity_session",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Aufzeichnung getrennt",
        action="Aufzeichnung trennen",
        mcp=MCP_FULL,
        requirements=(
            ATHLETE_SESSION_CORRECTIONS,
            CA2,
        ),
    ),
    ToolSpec(
        "merge_activity_sessions",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Aktivitäten zusammengeführt",
        action="Aktivitäten zusammenführen",
        mcp=MCP_FULL,
        requirements=(
            ATHLETE_SESSION_CORRECTIONS,
            CA2,
        ),
    ),
    ToolSpec(
        "delete_activity_session",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Aktivität gelöscht",
        action="Aktivität löschen",
        deletes=True,
        requirements=(ATHLETE_SESSION_CORRECTIONS, CA4),
    ),
    ToolSpec(
        "rename_activity_route",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Strecke umbenannt",
        action="Strecke umbenennen",
        mcp=MCP_FULL,
        requirements=(
            "activity-analysis-and-feedback/Recognised routes of outdoor sessions",
            CA2,
        ),
    ),
    ToolSpec(
        "set_equipment_rule",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Ausrüstungsregel gespeichert",
        action="Ausrüstungsregel speichern",
        requirements=(AP9, CA4),
    ),
    ToolSpec(
        "log_equipment_maintenance",
        ATHLETE_RECORDS,
        domain=PROFILE,
        done="Wartung lokal erfasst",
        action="Wartung erfassen",
        mcp=MCP_FULL,
        requirements=("athlete-profile-and-checkins/AP10", CA2),
    ),
    ToolSpec(
        "stage_training_plan",
        PLAN_ARTIFACTS,
        domain=PLANNING,
        done="Planentwurf gespeichert",
        action="Planentwurf erstellen",
        no_record=True,
        mcp=MCP_FULL,
        requirements=("training-plans-and-adaptation/TP1",),
    ),
    ToolSpec(
        "commit_training_plan",
        PLAN_ARTIFACTS,
        domain=PLANNING,
        done="Trainingsplan gespeichert",
        action="Trainingsplan speichern",
        whole_plan=True,
        plan_checked=True,
        mcp=MCP_FULL,
        requirements=("training-plans-and-adaptation/TP2", CA4),
    ),
    ToolSpec(
        "replace_training_plan",
        PLANNING_CHANGES,
        domain=PLANNING,
        done="Trainingsplan ersetzt",
        action="Trainingsplan vollständig ersetzen",
        whole_plan=True,
        plan_checked=True,
        mcp=MCP_FULL,
        requirements=("training-plans-and-adaptation/TP6", CA4),
    ),
    ToolSpec(
        "apply_training_changes",
        PLANNING_CHANGES,
        domain=PLANNING,
        done="Geplante Einheiten bearbeitet",
        action="Geplante Einheiten bearbeiten",
        record_lists=("changes",),
        plan_checked=True,
        requirements=("training-plans-and-adaptation/TP5", CA2),
    ),
    ToolSpec(
        "apply_training_patch",
        TRAINING_PATCH,
        domain=PLANNING,
        done="Geplante Einheiten angepasst",
        action="Geplante Einheiten anpassen",
        record_lists=("changes", "workouts"),
        plan_checked=True,
        mcp=MCP_FULL,
        requirements=("training-plans-and-adaptation/TP5", CA2),
    ),
    ToolSpec(
        "manage_training_templates",
        TEMPLATES,
        domain=PLANNING,
        done="Trainingsvorlagen bearbeitet",
        action="Trainingsvorlagen bearbeiten",
        record_lists=("templates",),
        mcp=MCP_FULL,
        requirements=(
            "training-library/TL1",
            "training-library/TL2",
            CA4,
        ),
    ),
    ToolSpec(
        "apply_workout_library_plan",
        LIBRARY_PLANS,
        domain=PLANNING,
        done="Vorlagen eingeplant",
        action="Vorlagen einplanen",
        record_lists=("entries",),
        plan_checked=True,
        mcp=MCP_FULL,
        requirements=("training-library/TL3", "training-library/TL4"),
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
        "start_intervals_plan_sync",
        SYNC,
        REMOTE_WRITE,
        REMOTE_INTERVALS,
        done="Plansynchronisierung beauftragt",
        action="Plan synchronisieren",
        mcp=MCP_FULL,
        requirements=(
            "training-library/TL10",
            "training-library/TL11",
            "training-library/TL12",
            "training-library/TL13",
            "training-library/TL14",
            "training-library/TL15",
            CA5,
            CA6,
        ),
    ),
    ToolSpec(
        "push_strength_to_garmin",
        SYNC,
        REMOTE_WRITE,
        REMOTE_GARMIN,
        done="Garmin-Einheiten beauftragt",
        action="Kraft- und Laufeinheiten an Garmin senden",
        mcp=MCP_FULL,
        requirements=(
            "garmin-strength-workout-push/Explicit Garmin strength push",
            CA5,
        ),
    ),
    ToolSpec(
        "sync_competitions",
        SYNC,
        REMOTE_WRITE,
        REMOTE_INTERVALS,
        done="Wettkampfsynchronisierung beauftragt",
        action="Wettkämpfe synchronisieren",
        mcp=MCP_FULL,
        requirements=(
            "competitions-and-seasons/CS5",
            CA5,
            CA6,
        ),
    ),
    ToolSpec(
        "resolve_training_sync_conflict",
        SYNC,
        CONDITIONAL_REMOTE_WRITE,
        REMOTE_INTERVALS,
        done="Synchronisierungskonflikt bearbeitet",
        action="Synchronisierungskonflikt bearbeiten",
        requirements=("training-library/TL10", CA5),
    ),
    ToolSpec(
        "preview_adaptive_replan",
        PLANNING_ACTIONS,
        domain=PLANNING,
        done="Plananpassung vorgeschlagen",
        action="Plananpassung vorschlagen",
        no_record=True,
        mcp=MCP_FULL,
        requirements=("training-plans-and-adaptation/TP8",),
    ),
    ToolSpec(
        "apply_adaptive_replan",
        PLANNING_ACTIONS,
        CONDITIONAL_REMOTE_WRITE,
        # Applying is local; the sync_illness_to_intervals flag adds
        # remote_intervals (write_gate._remote_effect).
        PLANNING,
        done="Freigegebene Plananpassung angewendet",
        action="Freigegebene Plananpassung anwenden",
        no_record=True,
        needs_approval=True,
        plan_checked=True,
        self_guarded=True,
        mcp=MCP_FULL,
        requirements=(
            "training-plans-and-adaptation/TP9",
            "training-plans-and-adaptation/TP10",
            "training-plans-and-adaptation/TP11",
            CA6,
        ),
    ),
    ToolSpec(
        "update_training_plan",
        PLANNING_ACTIONS,
        domain=PLANNING,
        done="Planinformationen bearbeitet",
        action="Planinformationen bearbeiten",
        mcp=MCP_FULL,
        requirements=("training-plans-and-adaptation/TP4", CA4),
    ),
    ToolSpec(
        "undo_training_change",
        PLANNING_ACTIONS,
        domain=UNDO,
        done="Rückgängig-Vorschau vorbereitet",
        action="Rückgängig-Vorschau erstellen",
        mutates_profile=True,
        # An undo counts no record of the turn, so a full turn never locks its
        # own correction out (#4597); the undo domain's daily budget bounds it.
        no_record=True,
        mcp=MCP_FULL,
        requirements=(
            "change-history-and-undo/HU3",
            "change-history-and-undo/HU4",
            "change-history-and-undo/HU6",
        ),
    ),
    ToolSpec(
        "clarify_coach_request",
        CLARIFICATION,
        CONTROL,
        requirements=("coach-conversation/CC6", "coach-tool-authority/CA8"),
    ),
    ToolSpec(
        "cancel_coach_request",
        EXECUTION,
        CONTROL,
        requirements=("coach-conversation/CC6", "coach-tool-authority/CA8"),
    ),
)
SPECS = {spec.name: spec for spec in TOOL_SPECS}


def _names(predicate: Callable[[ToolSpec], bool]) -> frozenset[str]:
    return frozenset(spec.name for spec in TOOL_SPECS if predicate(spec))


READ_ONLY_TOOLS = _names(lambda spec: spec.effect == READ)
CONTROL_TOOLS = _names(lambda spec: spec.effect == CONTROL)
PROVIDER_READ_JOB_TOOLS = _names(lambda spec: spec.effect == PROVIDER_READ_JOB)
REMOTE_WRITE_TOOLS = _names(lambda spec: spec.effect == REMOTE_WRITE)
CONDITIONAL_REMOTE_WRITE_TOOLS = _names(
    lambda spec: spec.effect == CONDITIONAL_REMOTE_WRITE
)
UNGATED_TOOLS = CONTROL_TOOLS | PROVIDER_READ_JOB_TOOLS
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
