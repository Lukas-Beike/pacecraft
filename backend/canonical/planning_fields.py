"""Provider-neutral keys stored in local planning records."""

from typing import Final

SESSION_FOCUS: Final = "session_focus"
STRENGTH_INTENSITY: Final = "strength_intensity"
STRENGTH_STRUCTURE: Final = "strength_structure"
# The heart-rate cap of an easy run unit: percent of the threshold HR plus bpm.
HR_CAP: Final = "hr_cap"
# The athlete's override of a run or ride's key session status: true or false;
# absent means the app's own rule (#4580).
KEY_SESSION: Final = "key_session"
# The undated library template a planned unit was planned from (#2379).
TEMPLATE_ID: Final = "template_id"
# The athlete's own labels of a planned unit: local only, never sent to a provider.
TAGS: Final = "tags"
# The two classification keys; the structure is a third local key of strength, the
# cap a fourth one of easy runs and the key session override a fifth of run and ride.
# The tags are local too but no focus key: they have their own key above.
FOCUS_ONLY_KEYS: Final = (SESSION_FOCUS, STRENGTH_INTENSITY)
SESSION_FOCUS_KEYS: Final = (*FOCUS_ONLY_KEYS, STRENGTH_STRUCTURE, HR_CAP, KEY_SESSION)
