"""How the Garmin collection payload is split between raw-layer rows and small state.

The payload is a mapping from section name to a record or a list of records, plus
a few scalar and bookkeeping keys. Every section below is stored one raw-layer row
per element (see ``section_items``); every other key is small state that stays in
one key/value entry. This module is pure and stdlib-only so the schema migration,
the writer and the readers share one definition.

A *merge* section accumulates: an element of a read window is added or replaced
and elements of earlier windows stay. A *replace* section holds the provider's
current answer: a non-empty read replaces the stored elements, so elements it no
longer returns are removed.
"""

from __future__ import annotations

from typing import Final

GARMIN_PROVIDER: Final = "garmin"
ACTIVITIES_SECTION: Final = "activities"
# Each element of a health section is a ``health`` raw record.
HEALTH_RECORD_KIND: Final = "health"
ACTIVITY_RECORD_KIND: Final = "activity"

# Bounded read windows accumulate across syncs.
MERGE_SECTIONS: Final = (ACTIVITIES_SECTION, "daily_stats")
# The provider's current answer replaces the stored one.
REPLACE_SECTIONS: Final = ("weight", "weigh_ins", "weighIns")
SECTIONS: Final = frozenset((*MERGE_SECTIONS, *REPLACE_SECTIONS))

# Sections that are not raw health records: activities have their own record kind.
ITEM_SECTIONS: Final = SECTIONS - {ACTIVITIES_SECTION}

# The key/value entry that holds everything outside the sections.
STATE_KEY: Final = "garmin_state"
RETIRED_SNAPSHOT_KEY: Final = "garmin_snapshot_legacy"
