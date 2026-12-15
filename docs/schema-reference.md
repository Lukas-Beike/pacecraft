# Database schema reference

The normative storage contract of the current build. Everything between the
markers is generated from the live DDL (`backend/db/schema.py:initialize_schema`)
by `python tests/test_db_migrations.py --write`; a test fails when it is out of
date. The supported baseline (version 26, release 2.0.5) is frozen as
`tests/fixtures/schema_v26.sql.txt` with its digest in
`backend/db/schema_history.py`; [schema-history.md](schema-history.md) lists the
releases and what each version added.
The keys of the `kv` table are listed in [kv-catalogue.md](kv-catalogue.md).

## Accepting a database

- **Signature:** every `sqlite_master` row with SQL whose name does not start
  with `sqlite_`, ordered by type and name, as the tuple (type, name, table
  name, SQL with every run of whitespace collapsed to one space).
- **Digest:** SHA-256 of the UTF-8 JSON array of those tuples, serialized with
  `ensure_ascii=False` and the separators `,` and `:`.
- **Current:** `PRAGMA user_version` is the schema version below, the table and
  index sets are exactly those below and the signature equals the one the DDL
  below produces. A database whose version and digest match the baseline or a
  released later schema (v27 to v35) is upgraded in one transaction; any other
  version, digest or pair is refused unchanged.
- **New database:** `PRAGMA journal_mode=WAL`, then the DDL below in one
  `BEGIN IMMEDIATE` transaction that also sets `PRAGMA user_version`. A database
  with version 0 that already holds tables is not new and is refused.
- **Startup state:** on every start and after a restore, the `kv` key
  `profile` is set to the default profile when absent, and each provider's full
  resync `running` key is set to `"0"` and its `status` key to `""`.

## Current schema

<!-- BEGIN GENERATED SCHEMA -->
Schema version: `42` (`PRAGMA user_version`).

Shape digest: `a531160d9ba46bef1c8cecd7c53ea8e5aa01d178113b87758592381387997876`.

21 tables and 20 named indexes, in signature order.

### index `idx_change_history_created_at`

```sql
CREATE INDEX idx_change_history_created_at ON change_history(created_at DESC);
```

### index `idx_change_history_entity`

```sql
CREATE INDEX idx_change_history_entity ON change_history(entity_type, entity_id, created_at DESC);
```

### index `idx_garmin_activities_local_date`

```sql
CREATE INDEX idx_garmin_activities_local_date ON garmin_activities(local_date);
```

### index `idx_nutrition_logs_date`

```sql
CREATE INDEX idx_nutrition_logs_date ON nutrition_logs(meal_date, logged_at DESC);
```

### index `idx_nutrition_logs_planned`

```sql
CREATE INDEX idx_nutrition_logs_planned ON nutrition_logs(meal_date) WHERE planned = 1;
```

### index `idx_nutrition_logs_session`

```sql
CREATE INDEX idx_nutrition_logs_session ON nutrition_logs(session_id) WHERE session_id IS NOT NULL;
```

### index `idx_nutrition_products_database`

```sql
CREATE INDEX idx_nutrition_products_database ON nutrition_products(barcode, fetched_at DESC) WHERE origin <> 'own';
```

### index `idx_nutrition_products_name`

```sql
CREATE INDEX idx_nutrition_products_name ON nutrition_products(name COLLATE NOCASE);
```

### index `idx_nutrition_products_own_barcode`

```sql
CREATE UNIQUE INDEX idx_nutrition_products_own_barcode ON nutrition_products(barcode) WHERE origin = 'own';
```

### index `idx_nutrition_products_status`

```sql
CREATE INDEX idx_nutrition_products_status ON nutrition_products(status, updated_at DESC);
```

### index `idx_observations_metric_date`

```sql
CREATE INDEX idx_observations_metric_date ON observations(metric, observed_on);
```

### index `idx_observations_owner`

```sql
CREATE INDEX idx_observations_owner ON observations(provider, owner_record_id);
```

### index `idx_provider_records_observed`

```sql
CREATE INDEX idx_provider_records_observed ON provider_records(provider, record_kind, observed_on);
```

### index `idx_provider_records_reprojection`

```sql
CREATE INDEX idx_provider_records_reprojection ON provider_records(provider, record_kind, mapped_version);
```

### index `idx_provider_refresh_area`

```sql
CREATE INDEX idx_provider_refresh_area ON provider_refresh_history(provider, area, started_at DESC);
```

### index `idx_provider_refresh_created_at`

```sql
CREATE INDEX idx_provider_refresh_created_at ON provider_refresh_history(started_at DESC);
```

### index `idx_remote_links_remote_id`

```sql
CREATE UNIQUE INDEX idx_remote_links_remote_id
ON remote_links(provider, entity_kind, remote_id) WHERE remote_id IS NOT NULL;
```

### index `idx_sync_job_items_status`

```sql
CREATE INDEX idx_sync_job_items_status ON sync_job_items(job_id, status);
```

### index `idx_sync_jobs_backfill_end`

```sql
CREATE INDEX idx_sync_jobs_backfill_end
ON sync_jobs(provider, type, json_extract(payload, '$.end_date'), created_at)
WHERE requested_by = 'backfill';
```

### index `idx_sync_jobs_status_available`

```sql
CREATE INDEX idx_sync_jobs_status_available
ON sync_jobs(status, available_at, created_at);
```

### table `change_history`

```sql
CREATE TABLE change_history (
    id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    before_hash TEXT NOT NULL,
    after_hash TEXT NOT NULL,
    diff TEXT NOT NULL
);
```

### table `coach_commands`

```sql
CREATE TABLE coach_commands (
    id TEXT PRIMARY KEY,
    client_turn_id TEXT NOT NULL UNIQUE,
    conversation_id TEXT,
    intent TEXT NOT NULL,
    target_system TEXT NOT NULL,
    artifact_id TEXT,
    status TEXT NOT NULL,
    receipt TEXT,
    error_class TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

### table `diary_day_marks`

```sql
CREATE TABLE diary_day_marks (
    day TEXT PRIMARY KEY CHECK (day IS date(day)),
    mark TEXT NOT NULL CHECK (mark IN ('complete', 'exclude')),
    updated_at TEXT NOT NULL
);
```

### table `garmin_activities`

```sql
CREATE TABLE garmin_activities (
    garmin_activity_id TEXT PRIMARY KEY CHECK (length(garmin_activity_id) BETWEEN 1 AND 64),
    started_at TEXT NOT NULL,
    started_at_local TEXT,
    local_date TEXT NOT NULL,
    sport TEXT NOT NULL CHECK (length(sport) BETWEEN 1 AND 64),
    environment TEXT,
    moving_duration_s REAL,
    elapsed_duration_s REAL,
    distance_m REAL,
    elevation_gain_m REAL,
    avg_hr REAL,
    avg_power REAL,
    avg_cadence REAL,
    steps REAL,
    step_length_m REAL,
    energy_kcal REAL,
    water_estimated_ml REAL,
    workout_rpe REAL,
    high_zone_s REAL,
    fetched_at TEXT NOT NULL
);
```

### table `kv`

```sql
CREATE TABLE kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

### table `nutrition_logs`

```sql
CREATE TABLE nutrition_logs (
    id TEXT PRIMARY KEY,
    nutrition_basis TEXT NOT NULL DEFAULT '{}',
    meal_date TEXT NOT NULL,
    logged_at TEXT NOT NULL,
    meal_type TEXT NOT NULL CHECK(meal_type IN ('breakfast', 'lunch', 'dinner', 'snack', 'pre_session', 'during_session')),
    description TEXT NOT NULL,
    kcal INTEGER NOT NULL CHECK(kcal >= 0),
    carbs_g REAL,
    protein_g REAL,
    fat_g REAL,
    source TEXT NOT NULL DEFAULT 'manual',
    sync_state TEXT NOT NULL DEFAULT 'local',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    logged_time_known INTEGER NOT NULL DEFAULT 1,
    volume_ml REAL CHECK(volume_ml IS NULL OR (typeof(volume_ml) IN ('integer', 'real') AND volume_ml >= 0)),
    session_id TEXT CHECK(session_id IS NULL OR (session_id <> '' AND meal_type IN ('pre_session', 'during_session')))
, planned INTEGER NOT NULL DEFAULT 0 CHECK (planned IN (0, 1)), template_id TEXT CHECK (template_id IS NULL OR length(template_id) BETWEEN 1 AND 64));
```

### table `nutrition_products`

```sql
CREATE TABLE nutrition_products (
    id TEXT PRIMARY KEY,
    barcode TEXT,
    name TEXT NOT NULL,
    brand TEXT NOT NULL DEFAULT '',
    basis_amount REAL NOT NULL CHECK (basis_amount > 0),
    basis_unit TEXT CHECK (basis_unit IN ('g', 'ml', 'portion')),
    kcal REAL,
    carbs_g REAL,
    protein_g REAL,
    fat_g REAL,
    sugar_g REAL,
    fiber_g REAL,
    salt_g REAL,
    source TEXT NOT NULL CHECK (source IN ('packaging_label', 'manual', 'open_food_facts', 'yazio', 'bls', 'fddb_export')),
    source_url TEXT NOT NULL DEFAULT '',
    external_id TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL DEFAULT 'manual',
    extraction_confidence REAL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    favorite INTEGER NOT NULL DEFAULT 0 CHECK (favorite IN (0, 1)),
    origin TEXT NOT NULL DEFAULT 'own' CHECK (origin GLOB '[a-z]*' AND length(origin) <= 32),
    fetched_at TEXT,
    details TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details) AND json_type(details) = 'object'), portion_amount REAL CHECK (portion_amount IS NULL OR (typeof(portion_amount) IN ('integer', 'real') AND portion_amount > 0)), portion_unit TEXT CHECK ((portion_unit IS NULL) = (portion_amount IS NULL) AND (portion_unit IS NULL OR portion_unit IN ('g', 'ml'))), package_amount REAL CHECK (package_amount IS NULL OR (typeof(package_amount) IN ('integer', 'real') AND package_amount > 0)), package_unit TEXT CHECK ((package_unit IS NULL) = (package_amount IS NULL) AND (package_unit IS NULL OR package_unit IN ('g', 'ml'))), saturated_fat_g REAL CHECK (saturated_fat_g IS NULL OR (typeof(saturated_fat_g) IN ('integer', 'real') AND saturated_fat_g >= 0)),
    CHECK (origin <> 'own' OR basis_unit IS NOT NULL)
);
```

### table `nutrition_sync_dates`

```sql
CREATE TABLE nutrition_sync_dates (
    meal_date TEXT PRIMARY KEY,
    revision INTEGER NOT NULL DEFAULT 1,
    sync_state TEXT NOT NULL DEFAULT 'pending' CHECK(sync_state IN ('pending', 'synced')),
    updated_at TEXT NOT NULL
);
```

### table `nutrition_templates`

```sql
CREATE TABLE nutrition_templates (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

### table `observations`

```sql
CREATE TABLE observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    natural_key TEXT NOT NULL UNIQUE CHECK (length(natural_key) BETWEEN 1 AND 512),
    metric TEXT NOT NULL CHECK (length(metric) BETWEEN 1 AND 64),
    value REAL NOT NULL,
    unit TEXT NOT NULL CHECK (length(unit) BETWEEN 1 AND 16),
    method TEXT,
    aggregation TEXT,
    source_kind TEXT NOT NULL CHECK (length(source_kind) BETWEEN 1 AND 64),
    recorded_by TEXT NOT NULL CHECK (length(recorded_by) BETWEEN 1 AND 64),
    provider TEXT CHECK (provider IS NULL OR length(provider) BETWEEN 1 AND 64),
    source_record_id TEXT CHECK (source_record_id IS NULL OR length(source_record_id) BETWEEN 1 AND 256),
    sport TEXT,
    observed_on TEXT NOT NULL,
    observed_at TEXT,
    retrieved_at TEXT,
    label TEXT,
    details TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details) AND json_type(details) = 'object'),
    mapper_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
, state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'retired')), owner_record_id TEXT CHECK (owner_record_id IS NULL OR length(owner_record_id) BETWEEN 1 AND 256));
```

### table `pot_cooks`

```sql
CREATE TABLE pot_cooks (
    template_id TEXT PRIMARY KEY CHECK (length(template_id) BETWEEN 1 AND 64),
    cooked_on TEXT NOT NULL CHECK (cooked_on IS date(cooked_on)),
    cooked_weight_g REAL NOT NULL CHECK (typeof(cooked_weight_g) IN ('integer', 'real') AND cooked_weight_g > 0 AND cooked_weight_g <= 50000),
    updated_at TEXT NOT NULL
);
```

### table `provider_records`

```sql
CREATE TABLE provider_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL CHECK (length(provider) BETWEEN 1 AND 64),
    record_kind TEXT NOT NULL CHECK (length(record_kind) BETWEEN 1 AND 64),
    source_record_id TEXT NOT NULL CHECK (length(source_record_id) BETWEEN 1 AND 256),
    payload TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload) AND json_type(payload) = 'object'),
    payload_hash TEXT NOT NULL CHECK (length(payload_hash) = 64),
    fetched_at TEXT NOT NULL,
    mapped_version INTEGER,
    state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'deleted')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    observed_on TEXT,
    UNIQUE (provider, record_kind, source_record_id)
);
```

### table `provider_refresh_history`

```sql
CREATE TABLE provider_refresh_history (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    area TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    trigger TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    phase TEXT NOT NULL,
    status TEXT NOT NULL,
    error_code TEXT,
    next_retry_at TEXT
);
```

### table `provider_sync_cursors`

```sql
CREATE TABLE provider_sync_cursors (
    provider TEXT NOT NULL,
    stream TEXT NOT NULL,
    cursor TEXT,
    high_water_mark TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (provider, stream)
);
```

### table `race_fuelling_plans`

```sql
CREATE TABLE race_fuelling_plans (
    race_date TEXT PRIMARY KEY CHECK (race_date IS date(race_date)),
    race_name TEXT NOT NULL CHECK (length(race_name) BETWEEN 1 AND 200),
    start_time TEXT CHECK (start_time IS NULL OR (length(start_time) = 5 AND start_time GLOB '[0-2][0-9]:[0-5][0-9]')),
    duration_s REAL CHECK (duration_s IS NULL OR (duration_s > 0 AND duration_s <= 86400)),
    target_carbs_g_per_h REAL CHECK (target_carbs_g_per_h IS NULL OR (target_carbs_g_per_h >= 0 AND target_carbs_g_per_h <= 150)),
    items TEXT NOT NULL CHECK (json_valid(items) AND json_type(items) = 'array' AND json_array_length(items) <= 60),
    updated_at TEXT NOT NULL
);
```

### table `remote_links`

```sql
CREATE TABLE remote_links (
    entity_kind TEXT NOT NULL CHECK (length(entity_kind) BETWEEN 1 AND 64),
    local_id TEXT NOT NULL CHECK (length(local_id) >= 1),
    provider TEXT NOT NULL CHECK (length(provider) BETWEEN 1 AND 64),
    remote_id TEXT,
    remote_external_id TEXT,
    baseline_hash TEXT,
    sync_state TEXT NOT NULL CHECK (length(sync_state) BETWEEN 1 AND 64),
    last_synced_at TEXT,
    PRIMARY KEY (entity_kind, local_id, provider)
);
```

### table `session_tolerance`

```sql
CREATE TABLE session_tolerance (
    garmin_activity_id TEXT PRIMARY KEY CHECK (length(garmin_activity_id) BETWEEN 1 AND 64),
    mark TEXT NOT NULL CHECK (mark IN ('good', 'mild', 'stopped')),
    symptoms TEXT NOT NULL CHECK (json_valid(symptoms) AND json_type(symptoms) = 'array' AND json_array_length(symptoms) <= 5),
    updated_at TEXT NOT NULL
);
```

### table `sessions`

```sql
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    csrf_hash TEXT NOT NULL,
    expires_at REAL NOT NULL,
    created_at TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
```

### table `snapshots`

```sql
CREATE TABLE snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    synced_at TEXT NOT NULL DEFAULT '',
    recent_activity_count INTEGER NOT NULL DEFAULT 0
);
```

### table `sync_job_items`

```sql
CREATE TABLE sync_job_items (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    item_key TEXT NOT NULL,
    operation TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    remote_id TEXT,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    error_class TEXT,
    error_detail TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(job_id, item_key),
    FOREIGN KEY (job_id) REFERENCES sync_jobs(id) ON DELETE CASCADE
);
```

### table `sync_jobs`

```sql
CREATE TABLE sync_jobs (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    type TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'partial', 'failed')),
    payload TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    progress_completed INTEGER NOT NULL DEFAULT 0,
    error_class TEXT,
    available_at TEXT,
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```
<!-- END GENERATED SCHEMA -->
