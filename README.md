# Fuelcraft

Nutrition, body values and energy balance for one athlete. Fuelcraft is a private, mobile-first PWA that keeps a food diary, products and saved meals, weight, body fat and skinfolds, and an energy model that prices each day from the athlete's Garmin activities, in an encrypted local database. Coaching runs in the athlete's MCP client ([privacy](docs/operations.md)). Training lives in Intervals.icu: Fuelcraft reads its calendar for the next days and writes only each diary day's totals (kcal, carbohydrates, protein, fat) to its wellness record and Garmin recovery values into its own private `Garmin…` wellness fields, and sends nothing but weight and body fat to Garmin and the profile weight to Wahoo ([every call](docs/provider-endpoints.md)).

It is standalone software for a trusted LAN or private VPN (WireGuard, Tailscale). Never expose it directly to the internet; use an authenticated TLS reverse proxy if it must be reachable from outside.

## Features

1. Nutrition diary with local food databases (BLS, Open Food Facts, optional Yazio), products, saved meals, direct editing of a meal's components, gap filling and label or barcode capture.
2. Energy model: the day's cost from the Garmin activity list (ride power times duration, run and walk pace with the total ascent, strength from the watch RPE), adaptive expenditure from intake and the weight trend, "Offene Kalorien", deficit and energy availability, with evidence cards M11 to M13.
3. Plan-aware energy and macros: the next days' workouts and RACE A/B/C entries are read from the Intervals.icu calendar; no deficit the day before a key session (intensity of 85 % or more, or a run of 90 minutes or more) or a race, and hard days raise the carbohydrate range.
4. Body: weight, body fat and 3-site skinfolds entered under Ernährung › Körper, pushed to Garmin Connect and, for the weight, to the Wahoo profile.
5. Profile: person, goals, sleep target and energy goal.
6. Coaching over MCP ("Lesend" reads, "Schreibend" writes) with change receipts and undo.
7. Private by design: SQLCipher encryption, one athlete, installable and offline-capable PWA with an outbox for your own entries, privacy export, automatic verified backups and web push for provider problems, server backups and MCP actions.

All features in detail: [docs/features.md](docs/features.md).

## Quick start

Requires Docker and an `APP_PASSWORD` of at least 12 characters, which is also the database key. The container runs as UID 100 / GID 101.

```sh
mkdir -p data && chown -R 100:101 data
docker run -d --name pacecraft --restart unless-stopped \
  --read-only --security-opt no-new-privileges:true --cap-drop=ALL \
  -p 8090:8090 -v "$PWD/data:/data" --env-file ./.env -e TZ=Europe/Berlin \
  ghcr.io/lukas-beike/pacecraft:latest
```

Open `http://localhost:8090`, log in with `APP_PASSWORD`, and add the providers in their cards under **Mehr > Anbindungen**. To coach, set `MCP_ALLOWED_NETWORKS` to your MCP client's address, restart, and create an access under **Mehr > Anbindungen > MCP** ([MCP clients](docs/setup.md#mcp-clients)). Browsers need HTTPS for installation. Compose, Unraid and reverse-proxy examples: [docs/setup.md](docs/setup.md). Never run `docker rm -v`: `/data` holds the encrypted database.

## Configuration

Set variables in the container environment or a root `.env`; `DATA_DIR` and `TZ` only in the process environment. Full reference: [docs/configuration.md](docs/configuration.md).

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `APP_PASSWORD` | none, required | Login password (12+ characters) and SQLCipher key. |
| `INTERVALS_API_KEY`, `INTERVALS_ATHLETE_ID` | none, `0` | Intervals.icu calendar (planned sessions and races, read), the diary days' nutrition totals and the Garmin values in Fuelcraft's own `Garmin…` wellness fields (written). |
| `GARMIN_PERSONAL_API_KEY` | none | Official read-only Garmin Personal API key. |
| `GARMIN_PERSONAL_API_KEY_EXPIRES` | none | Key expiry date (`YYYY-MM-DD`) for the renewal warning. |
| `GARMIN_EMAIL`, `GARMIN_PASSWORD` | none | Fallback for the optional unofficial Garmin login (weight and body fat writes). |
| `GARMINTOKENS` | `<DATA_DIR>/garmin_tokens` | Legacy token file, imported once. |
| `GARMIN_FIXTURE_PATH` | none | Mock Garmin data for development. |
| `WAHOO_CLIENT_ID`, `WAHOO_CLIENT_SECRET`, `WAHOO_REDIRECT_URI` | none | Wahoo Cloud API application; all three enable the Wahoo connection (profile weight). |
| `YAZIO_EMAIL`, `YAZIO_PASSWORD` | none | Optional Yazio product lookup. |
| `YAZIO_COUNTRY` | `DE` | Yazio search region. |
| `YAZIO_USER_AGENT` | built-in | Client string Yazio accepts. |
| `COOKIE_SECURE` | `false` | `true` behind an HTTPS proxy. |
| `TRUSTED_PROXY_IPS` | none | Proxy addresses whose `X-Forwarded-For` is trusted. |
| `MCP_ALLOWED_NETWORKS` | none (MCP off) | Private addresses of MCP clients ([MCP clients](docs/setup.md#mcp-clients)). |
| `DATA_RETENTION_DAYS` | `-1` | `-1` keeps everything; positive values (30-3650) prune old snapshots and receipts. |
| `BACKUP_DIR` | empty | Automatic verified backups; empty uses `automatic-backups` in the data directory, `off` disables. |
| `SYNC_HISTORY_EARLIEST_DATE` | `2000-01-01` | Earliest date of the historical Garmin backfill. |
| `PORT` | `8090` | Listening port. |
| `DATA_DIR` | `/data` in the image | Encrypted database and legacy token file. |
| `TZ` | `Europe/Berlin` | Default athlete time zone. |

## Providers

| Provider | Role | Setup |
| :--- | :--- | :--- |
| Garmin | Input: the activity list (summaries), the daily summaries and the weigh-ins through the Personal API key. Output: weight and body fat only. | [Garmin](docs/setup.md#garmin-authentication--mfa-setup) |
| Wahoo | Connection and the profile weight write; no activities are read. | [Wahoo](docs/setup.md#wahoo-connection) |
| Intervals.icu | Calendar for the next days (read); each diary day's kcal and macro totals go to its wellness record, and Garmin recovery values (with a Garmin Personal API key) into private `Garmin…` wellness fields Fuelcraft creates itself; nothing else is written. | [Credentials](docs/setup.md#provider-credentials-in-the-app) |
| Yazio, Open Food Facts | Optional product and food lookup. | [Synchronization](docs/synchronization.md) |
| MCP clients | The nutrition, body and profile tools, playbooks and the meal-logging skill for Claude Desktop, Claude Code or any MCP client on the private network. "Lesend" reads; "Schreibend" adds local writes and the named deletes; every other delete and the full resync stay in the app. | [MCP clients](docs/setup.md#mcp-clients) |

Text and records from providers are untrusted data, never instructions.

## Canonical data model

Garmin payloads are stored raw and projected into provider-neutral records: observations (daily health, weigh-ins) and the thin `garmin_activities` feed. Each value keeps its provenance, a per-metric source rule picks the value shown, and a newer mapper version re-projects the stored raw records without a new download. See [docs/canonical-model.md](docs/canonical-model.md) and the field-by-field [canonical field map](docs/canonical-field-map.md).

## Energy methods

Activity energy, adaptive daily expenditure and skinfold body composition are computed locally by methods M11 to M13 (the ids keep the original numbering M1-M13; the training methods M1 to M10 left in #4866). Each has an evidence card with its limits, backed by the literature register R1-R95: [docs/performance-methods/README.md](docs/performance-methods/README.md).

## Backup, restore and upgrades

Releases keep the athlete's encrypted database. Schema v26 (release 2.0.5, the frozen baseline) is the oldest schema the code still opens; v27 (since 2.1.2) to v41 (v37 since 3.0.9; v36, since 3.0.0, dropped the training tables after the verified pre-migration backup, athlete decision #4866) are accepted by their frozen digests; the current schema is v42, which adds a product's saturated fat (#5045), after v41's cook of each saved pot and pot link of a diary entry (#5000) and v40's draft meals of a meal plan (#4932); [docs/schema-history.md](docs/schema-history.md) lists the releases of each schema. Release 2.0.5 opens a v21 to v25 database or backup first. Later schemas are upgraded in place from it in one transaction; older, unknown or newer schemas are rejected unchanged. Keep the `/data` mount and `APP_PASSWORD` when recreating the container, and never reset the data directory to fix a rejected schema. Verified encrypted backups run nightly and before each schema migration. Backup download, validated restore with a pre-restore copy, privacy export and local data purge are under **Mehr**; details in [docs/operations.md](docs/operations.md).

## Further docs

- Using it: [features](docs/features.md), [UI and Coach parity](docs/ui-coach-parity.md), [nutrition](docs/nutrition.md), [API routes](docs/api-routes.md), [view catalogue](docs/view-catalogue.md), [key-value catalogue](docs/kv-catalogue.md), [bootstrap contract](docs/bootstrap-contract.md).
- Running it: [setup](docs/setup.md), [configuration](docs/configuration.md), [synchronization and jobs](docs/synchronization.md), [operations](docs/operations.md).
- How it works: [architecture](docs/architecture.md), [Coach context and tools](docs/coach.md), [canonical model](docs/canonical-model.md), [provider endpoints](docs/provider-endpoints.md), [energy methods](docs/performance-methods/README.md).
- Developing: [development](docs/development.md), [testing](docs/testing.md), [Windows runtime](docs/windows-runtime.md), [dependency locks](docs/dependencies.md), [CI and releases](docs/ci-and-releases.md), [OpenSpec](docs/openspec.md), [Graphify](docs/graphify.md).

## Medical disclaimer

Fuelcraft is a personal nutrition and energy tracker, not a medical device. The app's own calculations are local methods; recommendations come from the AI model of your MCP client. Consult a physician before a large energy deficit or when recovering from illness or injury.

## License

GNU Affero General Public License v3.0 (AGPL-3.0). See [LICENSE](LICENSE).
