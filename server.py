from __future__ import annotations

import faulthandler
import json
import logging
import os
import signal
import sqlite3
import sys
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

from backend import config as app_config
from backend import observability
from backend.app.context import AppContext
from backend.athlete.clock import AthleteLocalClock
from backend.athlete.profile import DEFAULT_PROFILE
from backend.athlete.sessions import AthleteSessionService
from backend.backup.staging_sweep import remove_orphaned_staging_files
from backend.backup.wiring import build_backup
from backend.canonical.vocabulary import GARMIN_ID, WAHOO_ID
from backend.coach.authorization import dialogue_tools
from backend.coach.tool_registry import build_tool_contracts
from backend.coach.tool_wiring import (
    build_coach_command_tools,
    build_coach_tool_dispatch,
    build_coach_tool_rounds,
)
from backend.coach.wiring import build_coach_read_tools
from backend.config import ConfigHolder, load_config
from backend.db import row_factory as database_row_factory
from backend.db.bootstrap import (
    initialize_application_database,
)
from backend.db.key_value import KeyValueService
from backend.db.manager import (
    DatabaseHolder,
    background_writer,
)
from backend.db.repositories import KeyValueRepository
from backend.db.schema import configure_cipher
from backend.diagnostics.wiring import DiagnosticsServices, build_diagnostics
from backend.history.wiring import build_history
from backend.http_api import server as http_server
from backend.http_api.auth import (
    SessionAuthService,
    get_session_auth_service,
)
from backend.http_api.wiring import (
    PublicStateServices,
    build_http_api,
    build_public_state,
)
from backend.nutrition.wiring import NutritionServices, build_nutrition
from backend.performance.wiring import build_athlete_data
from backend.privacy import build_privacy
from backend.provider_credentials import (
    GARMIN_SOURCE_DB,
    GARMIN_TOKENS_KEY,
    GARMIN_TOKENSTORE_STATE_KEY,
    PROVIDER_CREDENTIALS_KEY,
    WAHOO_TOKENS_KEY,
    ProviderCredentialService,
)
from backend.providers.connection_check_probes import (
    build_probes as build_connection_probes,
)
from backend.providers.connection_checks import ProviderConnectionChecks
from backend.providers.transport_wiring import (
    ProviderTransportServices,
    build_provider_transport,
)
from backend.push.checks import PushChecks
from backend.push.service import PushService
from backend.runtime import clock as runtime_clock
from backend.runtime import maintenance as runtime_maintenance
from backend.sync import observation as sync_observation
from backend.sync import scheduler as sync_scheduler_runtime
from backend.sync import worker as sync_worker_runtime
from backend.sync.canonical_table_reader import CanonicalTableReader
from backend.sync.daily import DailySyncMarkerService
from backend.sync.execution_wiring import (
    build_sync_job_execution,
    provider_configured_checks,
)
from backend.sync.garmin_login import (
    GarminLoginService,
    GarminSecretRegistry,
    GarminTokenStore,
)
from backend.sync.garmin_service import shared_garmin_sync_lock
from backend.sync.garmin_wiring import GarminServices, build_garmin
from backend.sync.gates import GARMIN_RESYNC_GATE, INTERVALS_RESYNC_GATE
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.resync_wiring import build_provider_resync
from backend.sync.retry_hold import ProviderRetryHold
from backend.sync.scheduler_wiring import SyncSchedulerServices, build_sync_schedulers
from backend.sync.state import (
    SyncStateRepository,
    settle_interrupted_sync_state,
)
from backend.sync.wahoo_connection import WahooSecretRegistry
from backend.sync.wahoo_wiring import (
    WahooConnectionServices,
    build_wahoo_connection,
    build_wahoo_sync,
)
from backend.sync.wiring import (
    SyncWindow,
    build_provider_sync,
    build_sync_commands,
    build_sync_job_queue,
    build_sync_persistence,
    build_sync_worker,
    coach_synchronous_refreshes,
)

try:
    from sqlcipher3 import dbapi2 as sqlite_backend

    SQLCIPHER_AVAILABLE = True
except ImportError:  # Local unit tests may run without optional DB crypto.
    sqlite_backend = sqlite3
    SQLCIPHER_AVAILABLE = False


ROOT = Path(__file__).resolve().parent
PUBLIC_DIR = ROOT / "public"
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
DB_PATH = DATA_DIR / "intervals-coach.db"
LOG_PATH = DATA_DIR / "intervals-coach.log"
APP_NAME = "Pacecraft"
APP_VERSION = "3.0.14"
MAX_BODY_BYTES = 1_000_000


ENV_CONFIG = load_config(ROOT, DATA_DIR)
# Runtime configuration: environment values overlaid with stored credentials.
CONFIG_HOLDER = ConfigHolder(ENV_CONFIG)


LOGGER = logging.getLogger("intervals_coach")
GARMIN_SECRET_REGISTRY = GarminSecretRegistry()
WAHOO_SECRET_REGISTRY = WahooSecretRegistry()


def _nutrition_secret_values() -> tuple[str, ...]:
    # Logging starts before NUTRITION_SERVICES exists.
    nutrition = globals().get("NUTRITION_SERVICES")
    return () if nutrition is None else nutrition.secret_values()


# Environment secrets stay redacted while a stored credential overrides them.
REDACTOR = observability.Redactor(
    CONFIG_HOLDER,
    extra_secrets=lambda: (
        *GARMIN_SECRET_REGISTRY.values(),
        *WAHOO_SECRET_REGISTRY.values(),
        *_nutrition_secret_values(),
        *observability.config_secret_values(ENV_CONFIG),
    ),
)


KEY_VALUE_REPOSITORY = KeyValueRepository(runtime_clock.utc_now)
ATHLETE_SESSION_SERVICE = AthleteSessionService()


GARMIN_LOCK_WAIT_SECONDS = 120


database_manager = DatabaseHolder(
    data_dir=lambda: DATA_DIR,
    database_path=lambda: DB_PATH,
    config=CONFIG_HOLDER,
    sqlcipher_available=lambda: SQLCIPHER_AVAILABLE,
    encrypted_backend=sqlite_backend,
    plain_backend=sqlite3,
    configure=configure_cipher,
    row_factory=database_row_factory,
)


def session_auth_service() -> SessionAuthService:
    """Compose the HTTP session owner from the active persistence and security configuration."""
    return get_session_auth_service(
        database_manager(),
        CONFIG_HOLDER.value,
        SQLCIPHER_AVAILABLE,
        ATHLETE_SESSION_SERVICE,
    )


PROFILE_MUTATION_COORDINATOR = threading.RLock()

# Declared ahead of their first lambda reference; assigned by their builders below.
PUBLIC_STATE: PublicStateServices
PROVIDER_TRANSPORT: ProviderTransportServices
WAHOO_CONNECTION: WahooConnectionServices
DIAGNOSTICS: DiagnosticsServices
PROVIDER_CREDENTIAL_SERVICE: ProviderCredentialService
APP: AppContext
ATHLETE_CLOCK: AthleteLocalClock
ATHLETE_DATA = build_athlete_data(
    database_manager=database_manager,
    key_values=KEY_VALUE_REPOSITORY,
    profile_mutation_coordinator=PROFILE_MUTATION_COORDINATOR,
    utc_now=runtime_clock.utc_now,
    local_date=lambda: ATHLETE_CLOCK.now().date(),
    observation_reader=lambda: APP.canonical_read,
)
ATHLETE_PROFILE_SERVICE = ATHLETE_DATA.profile_for(database_manager)

ATHLETE_CLOCK = AthleteLocalClock(ATHLETE_PROFILE_SERVICE)

# The application context the domain builders read (#2069). Owners whose
# builder step has not run yet are set as they are created.
APP = AppContext(
    config=CONFIG_HOLDER,
    database=database_manager,
    key_values=KEY_VALUE_REPOSITORY,
    clock=ATHLETE_CLOCK,
    ids=lambda: uuid.uuid4().hex,
    logger=LOGGER,
    maintenance=runtime_maintenance.MAINTENANCE_GATE,
    redactor=REDACTOR,
    operation_context=sync_observation.OPERATION_CONTEXT,
    data_dir=lambda: DATA_DIR,
    database_path=lambda: DB_PATH,
    sqlcipher_available=lambda: SQLCIPHER_AVAILABLE,
    sqlite_backend=sqlite_backend,
    profile_mutation_coordinator=PROFILE_MUTATION_COORDINATOR,
    # Defined below; looked up when a provider client is built or on use.
    refresh_config=lambda: PROVIDER_CREDENTIAL_SERVICE.refresh(),
    observed_opener=lambda service: PROVIDER_TRANSPORT.observed_opener(service),
    log_path=lambda: LOG_PATH,
    app_name=APP_NAME,
    app_version=APP_VERSION,
    athlete=ATHLETE_DATA,
    athlete_profile=ATHLETE_PROFILE_SERVICE,
)
PROVIDER_SYNC = build_provider_sync(APP)
APP.provider_sync = PROVIDER_SYNC
HISTORY = build_history(APP)
BACKUP = build_backup(APP)


PRIVACY = build_privacy(
    database_manager=database_manager,
    profile_service=ATHLETE_DATA.profile,
    local_now=lambda: ATHLETE_CLOCK.now(),
    diagnostics_suspended=lambda: APP.diagnostic_capture.suspended(),
    refresh_credentials=lambda: PROVIDER_CREDENTIAL_SERVICE.refresh(),
    cancel_garmin_login=lambda: GARMIN_LOGIN.cancel(),
    disconnect_wahoo=lambda: WAHOO_CONNECTION.service().disconnect(),
    files_beside_database=lambda: (
        DIAGNOSTICS.recent_log_entries_service(),
        BACKUP.automatic_backup_copies(),
    ),
)


def initialise_database() -> None:
    automatic = BACKUP.automatic_backups()
    with database_manager().unit_of_work() as db:
        initialize_application_database(
            db,
            key_values=KEY_VALUE_REPOSITORY,
            now=runtime_clock.utc_now(),
            current_time=datetime.now(UTC),
            default_profile_json=json.dumps(DEFAULT_PROFILE),
            settle_interrupted=settle_interrupted_sync_state,
            retention_days=int(getattr(CONFIG_HOLDER.value, "data_retention_days", -1)),
            before_migration=None if automatic is None else automatic.before_migration,
        )
    PROVIDER_CREDENTIAL_SERVICE.refresh()


def key_value_service() -> KeyValueService:
    return KeyValueService(database_manager, KEY_VALUE_REPOSITORY)


SYNC_PERIOD_DEFAULTS = DEFAULT_PROVIDER_REGISTRY.sync_period_defaults()
ALL_SYNC_DAYS = -1
SYNC_CHUNK_DAYS = 90
SYNC_EARLIEST_DATE = CONFIG_HOLDER.value.sync_history_earliest_date
SYNC_WINDOW = SyncWindow(
    SYNC_PERIOD_DEFAULTS, ALL_SYNC_DAYS, SYNC_CHUNK_DAYS, SYNC_EARLIEST_DATE
)


PROVIDER_CREDENTIAL_SERVICE = ProviderCredentialService(
    env_config=ENV_CONFIG,
    database_manager=database_manager,
    key_values=KEY_VALUE_REPOSITORY,
    apply_config=CONFIG_HOLDER.apply,
    garmin_connection=lambda: GARMIN_LOGIN.status(),
    current_config=CONFIG_HOLDER,
)


# Each flush rewrites the whole capture (at most 2 MiB), so captures are merged
# on a timer and written as background work that yields to Coach and athlete writes.
DIAGNOSTIC_CAPTURE_FLUSH_DELAY_SECONDS = 30.0
DIAGNOSTIC_CAPTURE = observability.DiagnosticCapture(
    lambda key: key_value_service().get(key),
    lambda key, value: key_value_service().set(key, value),
    REDACTOR,
    flush_delay_seconds=DIAGNOSTIC_CAPTURE_FLUSH_DELAY_SECONDS,
    timer_context=background_writer,
)
APP.diagnostic_capture = DIAGNOSTIC_CAPTURE

SYNC_PERSISTENCE = build_sync_persistence(APP)
APP.sync_persistence = SYNC_PERSISTENCE


def sync_state_repository() -> SyncStateRepository:
    """Return the sync state repository bound to the active database."""
    return SYNC_PERSISTENCE.state_repository()


def sync_daily_markers() -> DailySyncMarkerService:
    """Return the daily sync marker service bound to the active database."""
    return SYNC_PERSISTENCE.daily_markers()


GARMIN_TOKENS = GarminTokenStore(
    database_manager=database_manager,
    key_values=KEY_VALUE_REPOSITORY,
    tokenstore_path=lambda: CONFIG_HOLDER.value.garmin_tokenstore,
    registry=GARMIN_SECRET_REGISTRY,
    env_credentials=lambda: bool(
        CONFIG_HOLDER.value.garmin_email and CONFIG_HOLDER.value.garmin_password
    ),
)
GARMIN_LOGIN: GarminLoginService = GarminLoginService(
    config=CONFIG_HOLDER,
    client_factory=lambda email, password, **options: (
        GARMIN_ASSEMBLY.client_factory().create(email, password, **options)
    ),
    tokens=GARMIN_TOKENS,
    registry=GARMIN_SECRET_REGISTRY,
    on_connected=lambda: SYNC_SCHEDULERS.backfill_resumer().resume_provider(
        GARMIN_ID, requested_by="connection"
    ),
)
GARMIN_ASSEMBLY: GarminServices = build_garmin(
    APP,
    root=ROOT,
    earliest_date=SYNC_EARLIEST_DATE,
    sync_chunk_days=SYNC_CHUNK_DAYS,
    all_sync_days=ALL_SYNC_DAYS,
    sync_state_repository=sync_state_repository,
    daily_sync_markers=sync_daily_markers,
    resync_gate=GARMIN_RESYNC_GATE,
    lock_wait_seconds=GARMIN_LOCK_WAIT_SECONDS,
    tokens=GARMIN_TOKENS,
)
APP.garmin = GARMIN_ASSEMBLY


SYNC_JOB_QUEUE = build_sync_job_queue(
    APP, all_sync_days=ALL_SYNC_DAYS, daily_sync_markers=sync_daily_markers
)
APP.sync_job_queue = SYNC_JOB_QUEUE


PROVIDER_TRANSPORT = build_provider_transport(
    app_version=APP_VERSION,
    logger=LOGGER,
    diagnostic_capture=DIAGNOSTIC_CAPTURE,
    redact_text=REDACTOR.redact_text,
    operation_context=sync_observation.operation_context,
    current_config=CONFIG_HOLDER,
    athlete_now=ATHLETE_CLOCK.now,
    intervals_operation=INTERVALS_RESYNC_GATE.operation,
)
APP.provider_transport = PROVIDER_TRANSPORT
WAHOO_CONNECTION = build_wahoo_connection(APP, secret_registry=WAHOO_SECRET_REGISTRY)
WAHOO_SYNC = build_wahoo_sync(APP, connection=WAHOO_CONNECTION.service)
APP.wahoo = WAHOO_SYNC
# The canonical observations (daily health, weigh-ins, body composition).
CANONICAL_READ = CanonicalTableReader()
APP.canonical_read = CANONICAL_READ
NUTRITION_SERVICES: NutritionServices = build_nutrition(APP)
APP.nutrition = NUTRITION_SERVICES

PROVIDER_RESYNC = build_provider_resync(
    APP, garmin_resync_gate=GARMIN_RESYNC_GATE, all_sync_days=ALL_SYNC_DAYS
)

PROVIDER_CONFIGURED = provider_configured_checks(APP)

SYNC_JOB_EXECUTION = build_sync_job_execution(APP, window=SYNC_WINDOW)


SYNC_WORKERS = build_sync_worker(APP, executor=SYNC_JOB_EXECUTION.executor)


# The daily schedule follows the history's next_retry_at; an auth failure waits
# for the athlete (manual refresh, restart or changed credentials).
PROVIDER_RETRY_HOLD = ProviderRetryHold(
    lambda: database_manager(),
    lambda: datetime.now(UTC),
    credential_keys={
        GARMIN_ID: (
            PROVIDER_CREDENTIALS_KEY,
            GARMIN_TOKENS_KEY,
            GARMIN_TOKENSTORE_STATE_KEY,
        ),
        WAHOO_ID: (PROVIDER_CREDENTIALS_KEY, WAHOO_TOKENS_KEY),
    },
)

SYNC_SCHEDULERS: SyncSchedulerServices = build_sync_schedulers(
    APP,
    window=SYNC_WINDOW,
    garmin_resync_gate=GARMIN_RESYNC_GATE,
    retry_held=PROVIDER_RETRY_HOLD.held,
    retry_due=PROVIDER_RETRY_HOLD.retry_due,
)

SYNC_COMMANDS = build_sync_commands(
    APP,
    synchronous_refreshes=lambda: coach_synchronous_refreshes(APP, SYNC_WINDOW),
)
APP.sync_commands = SYNC_COMMANDS


(
    COACH_CANONICAL_TOOL_NAMES,
    COACH_STRUCTURED_TOOLS,
    STRUCTURED_READ_ONLY_TOOLS,
    COACH_DIALOGUE_TOOLS,
    COACH_TOOL_CAPABILITIES,
) = build_tool_contracts(
    default_profile=DEFAULT_PROFILE,
    dialogue_tools=dialogue_tools,
)
APP.coach_dialogue_tools = COACH_DIALOGUE_TOOLS


COACH_READ_TOOLS = build_coach_read_tools(APP, history=HISTORY)
APP.coach_read_tools = COACH_READ_TOOLS
COACH_COMMAND_TOOLS = build_coach_command_tools(APP, sync_commands=SYNC_COMMANDS)
APP.coach_command_tools = COACH_COMMAND_TOOLS
COACH_TOOL_DISPATCH = build_coach_tool_dispatch(APP, history=HISTORY)
APP.coach_tool_dispatch = COACH_TOOL_DISPATCH
COACH_TOOL_ROUNDS = build_coach_tool_rounds(
    APP, root=ROOT, read_only_tools=STRUCTURED_READ_ONLY_TOOLS
)
APP.coach_tool_rounds = COACH_TOOL_ROUNDS


PUBLIC_STATE = build_public_state(
    APP,
    key_value_service=key_value_service,
    provider_credentials=lambda: PROVIDER_CREDENTIAL_SERVICE,
    provider_resync=lambda: PROVIDER_RESYNC,
    running_probes={GARMIN_ID: shared_garmin_sync_lock().locked},
    sync_period_defaults=lambda: SYNC_PERIOD_DEFAULTS,
    all_sync_days=ALL_SYNC_DAYS,
)

DIAGNOSTICS = build_diagnostics(APP)


PROVIDER_CONNECTION_CHECKS = ProviderConnectionChecks(
    build_connection_probes(
        config=CONFIG_HOLDER,
        intervals_get=lambda path: APP.provider_transport.intervals_client().get(path),
        wahoo_status=lambda: WAHOO_CONNECTION.service().status(),
        wahoo_user=lambda: WAHOO_SYNC.client().user(),
        garmin_connected=lambda: GARMIN_TOKENS.source() == GARMIN_SOURCE_DB,
        garmin_fingerprint=GARMIN_TOKENS.fingerprint,
        garmin_login=lambda: GARMIN_ASSEMBLY.check_stored_login(),
    ),
    operation=lambda: runtime_maintenance.MAINTENANCE_GATE.operation(),
)
# The owners the HTTP routes read from the context.
APP.public_state = PUBLIC_STATE
APP.history = HISTORY
APP.backup = BACKUP
APP.privacy = PRIVACY
APP.diagnostics = DIAGNOSTICS
APP.provider_resync = PROVIDER_RESYNC
APP.provider_credential_service = PROVIDER_CREDENTIAL_SERVICE
APP.provider_connection_checks = PROVIDER_CONNECTION_CHECKS
APP.wahoo_connection = WAHOO_CONNECTION
APP.garmin_login = GARMIN_LOGIN
APP.push = PushService(APP.database, APP.key_values, lambda: datetime.now(UTC))
APP.push_checks = PushChecks(
    APP.push,
    APP.database,
    APP.clock.now,
    server_state=lambda: APP.backup.server_state(),
    operation=lambda: APP.maintenance.operation(),
)
HTTP_API = build_http_api(
    APP,
    session_auth_service=session_auth_service,
    max_body_bytes=MAX_BODY_BYTES,
    public_dir=PUBLIC_DIR,
    sync_period_defaults=SYNC_PERIOD_DEFAULTS,
    all_sync_days=ALL_SYNC_DAYS,
    provider_configured=PROVIDER_CONFIGURED,
)


def main() -> None:
    observability.configure_logging(LOGGER, DATA_DIR, LOG_PATH, REDACTOR)
    configuration_error = app_config.security_configuration_error(
        CONFIG_HOLDER.value, sqlcipher_available=SQLCIPHER_AVAILABLE
    )
    if configuration_error:
        LOGGER.critical(
            "Secure startup refused",
            extra={
                "event": "secure_startup_refused",
                "context": {"reason": configuration_error},
            },
        )
        raise SystemExit(configuration_error)
    storage_warning = app_config.data_dir_env_warning(DATA_DIR)
    if storage_warning:
        LOGGER.warning(
            "APP_PASSWORD stored in the data directory",
            extra={
                "event": "app_password_in_data_dir",
                "context": {"reason": storage_warning},
            },
        )
    proxy_warning = app_config.proxy_list_warning(
        CONFIG_HOLDER.value.invalid_trusted_proxies
    )
    if proxy_warning:
        LOGGER.warning(
            "Invalid trusted proxy entries ignored",
            extra={
                "event": "config_invalid_trusted_proxy",
                "context": {"setting": "TRUSTED_PROXY_IPS", "reason": proxy_warning},
            },
        )
    LOGGER.info(
        f"{APP_NAME} starting",
        extra={
            "event": "server_start",
            "context": {"version": APP_VERSION, "port": CONFIG_HOLDER.value.port},
        },
    )
    try:
        initialise_database()
    except Exception as error:
        app_config.refuse_unopenable_database(error, LOGGER)
        raise
    remove_orphaned_staging_files(DATA_DIR, LOGGER)
    server = http_server.CoachHTTPServer(
        ("0.0.0.0", CONFIG_HOLDER.value.port), HTTP_API.request_handler_class()
    )
    server.allow_reuse_address = True
    sync_worker: sync_worker_runtime.SyncJobWorker | None = None
    daily_loop: sync_scheduler_runtime.DailySyncLoop | None = None
    daily_thread: threading.Thread | None = None
    # `docker stop` sends SIGTERM; shut down like Ctrl+C so pending work is written.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    # `docker kill -s USR1` writes every thread's stack (code locations only, no
    # values) to stderr, so a stalled server can be diagnosed before a restart.
    if sys.platform != "win32":
        faulthandler.register(signal.SIGUSR1, all_threads=True)
    try:
        SYNC_JOB_QUEUE.service().resume_interrupted()
        SYNC_SCHEDULERS.startup_scheduler().schedule()
        sync_worker = SYNC_WORKERS.create()
        sync_worker.start()
        daily_loop = SYNC_SCHEDULERS.daily_loop()
        daily_thread = threading.Thread(target=daily_loop.run, daemon=True)
        daily_thread.start()
        LOGGER.info(
            f"{APP_NAME} listening",
            extra={
                "event": "server_ready",
                "context": {"port": CONFIG_HOLDER.value.port},
            },
        )
        server.serve_forever()  # NOSONAR - HTTP is intentionally LAN-only behind the documented HTTPS proxy.
    except KeyboardInterrupt:
        pass
    finally:
        if daily_loop is not None:
            daily_loop.stop()
        if sync_worker is not None:
            sync_worker.stop()
        NUTRITION_SERVICES.product_refresh.stop()
        server.server_close()
        DIAGNOSTIC_CAPTURE.close()
        if daily_thread is not None:
            daily_thread.join(timeout=5)
        if sync_worker is not None:
            sync_worker.join(timeout=5)
        NUTRITION_SERVICES.product_refresh.join(timeout=5)
        DIAGNOSTIC_CAPTURE.flush()


if __name__ == "__main__":
    main()
