"""Provider-neutral keys stored in local planning records."""

from typing import Final

PLANNED_LOAD: Final = "planned_load"
PLANNED_INTENSITY: Final = "planned_intensity"
SESSION_FOCUS: Final = "session_focus"
STRENGTH_INTENSITY: Final = "strength_intensity"
STRENGTH_STRUCTURE: Final = "strength_structure"
# A read-only key of a served planned unit, never stored: its earlier strength
# structures with the time each was replaced, oldest first (#3521).
STRENGTH_STRUCTURE_VERSIONS: Final = "strength_structure_versions"
# The heart-rate cap of an easy run unit: percent of the threshold HR plus bpm.
HR_CAP: Final = "hr_cap"
# The athlete's override of a run or ride's key session status: true or false;
# absent means the app's own rule (#4580).
KEY_SESSION: Final = "key_session"
# The undated library template a planned unit was planned from (#2379).
TEMPLATE_ID: Final = "template_id"
# The athlete's own labels of a planned unit: local only, never sent to a provider.
TAGS: Final = "tags"
# Starts the last description line of a Garmin workout the app sent for a unit,
# followed by the unit's local id (#4456, read back by #4797).
UNIT_TOKEN_PREFIX: Final = "pacecraft:"
# The label of a control run: an easy run at a fixed heart rate on one route.
CONTROL_RUN_TAG: Final = "control_run"
# The two classification keys; the structure is a third local key of strength, the
# cap a fourth one of easy runs and the key session override a fifth of run and ride.
# The tags are local too but no focus key: they have their own key above.
FOCUS_ONLY_KEYS: Final = (SESSION_FOCUS, STRENGTH_INTENSITY)
SESSION_FOCUS_KEYS: Final = (*FOCUS_ONLY_KEYS, STRENGTH_STRUCTURE, HR_CAP, KEY_SESSION)

ENDURANCE_FOCI: Final = (
    "recovery",
    "easy",
    "endurance",
    "long",
    "tempo",
    "threshold",
    "vo2max",
    "anaerobic",
    "race",
    "test",
)
RIDE_FOCI: Final = (*ENDURANCE_FOCI[:6], "sweet_spot", *ENDURANCE_FOCI[6:])
# The German label of each endurance focus, as the calendar shows it (#4292).
FOCUS_LABELS_DE: Final = {
    "recovery": "Regeneration",
    "easy": "Locker",
    "endurance": "Grundlage",
    "long": "Lang",
    "tempo": "Tempo",
    "threshold": "Schwelle",
    "sweet_spot": "Sweet Spot",
    "vo2max": "VO2max",
    "anaerobic": "Anaerob",
    "race": "Wettkampf",
    "test": "Test",
}
STRENGTH_FOCI: Final = (
    "legs",
    "upper",
    "full_body",
    "core",
    "plyometrics",
    "mobility",
)
