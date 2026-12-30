# Features

Fuelcraft covers nutrition, body values and the energy balance (Pacecraft-lite, #4866). Training, plans, the calendar and analyses live in Intervals.icu.

## Nutrition
- **Diary**: meals by type and time with calories, macros, sugar, fibre and salt, complete or known-subtotal totals, personal macro ranges, direct editing of a meal's components and an undo line for each change. [Details](nutrition.md).
- **Food databases**: the bundled BLS 4.0, the Open Food Facts product database and the optional Yazio search, searched locally first; every found food becomes a product with its origin.
- **Products and saved meals**: own and database products with portions and package sizes, favourites, gap filling (also over MCP), archive and clean-up, meals saved from a logged meal or composed from products.
- **Capture**: barcode scan, packaging photo with an editable label candidate (never saved without review) and manual entry.
- **History**: 4 weeks, 3, 6 and 12 months of intake against expenditure with the signed average daily balance.
- Nutrition entries stay local; no meal is sent to Garmin, Intervals.icu or any other provider (athlete decision, #4866).

## Energy
- **Day and week**: "Offene Kalorien" (what is left to eat against today's target), the day's expenditure by part (resting rate, steps and stairs, own activity, digestion), an expected day total (the next day's for Claude only), and the 12-week windows behind the adaptive expenditure ([methods M11 to M13](performance-methods/README.md)).
- **Session cost from the Garmin activity list** (athlete decision F1): a ride from average power times duration, a run or walk from pace and the activity's total ascent, strength from the watch RPE; Garmin's activity calories feed no term, and a ride recorded only on Wahoo is not counted.
- **Planned sessions from Intervals.icu** (F2, F4): the calendar of today to today plus 8 days is read read-only; workouts become planned units and RACE A/B/C entries competition days. A key session is a planned workout of at least 85 % intensity or a run of at least 90 minutes; a hard day has one, a completed activity with at least 10 minutes in heart-rate zones 4 and 5, or such a run. The day before a key session or a race takes no deficit, and a hard day raises the carbohydrate range.
- **Guards**: a non-blocking note for energy availability below 30 kcal/kg fat-free mass and for a weight falling faster than 1 % a week.
- **One Intervals.icu write** (#4867): after a diary change the day's kcal, carbohydrates, protein and fat go to that day's wellness record (an emptied day's four fields are cleared; the last 7 days once); no meal and no other field; a test allows exactly that. Without an API key the planned part of the day is unknown and nothing is sent.

## Body and profile
- **Körper**: weight, body fat and 3-site skinfolds with history charts, dated entries, Garmin's scale values (body water, muscle mass and more, read-only) and the energy rows that use them.
- **Pushes**: a saved, changed or removed weight, body fat or skinfold measurement writes the matching Garmin Connect body-composition entry (unofficial login) and the weight the Wahoo profile weight; a failed push is retried after the next refresh. Nothing else is written to Garmin or Wahoo.
- **Profile**: name, goals, height, sex, birth year, time zone, sleep target and energy goal; weight and body fat are no profile fields.

## Providers
- **Garmin**: the official read-only Personal API key serves the activity list summaries, the daily summaries (steps, floors, energy, hydration, intensity minutes) and the weigh-ins; the unofficial login (with MFA) adds the body writes. Either transport works alone; both write each activity and day once. The card warns 14 days before the entered key expiry and when the key was rejected, and "Verbindung prüfen" checks key and login.
- **Wahoo**: OAuth connection and the profile weight write only; no activity is read.
- **Intervals.icu**: API key and athlete id for the calendar window and the nutrition totals; "Verbindung prüfen" reads the athlete once.
- **Sync**: Garmin refreshes at startup, after its change check and on demand, with bounded history backfill, retry holds and a full resync only from the app ([synchronization](synchronization.md)).

## Coaching over MCP
- **Access**: Claude Desktop, Claude Code or any MCP client on the private network reaches `/mcp` with its own access under **Mehr › Anbindungen › MCP**. MCP is off until `MCP_ALLOWED_NETWORKS` names the client's address and an access exists. "Lesend" reads; "Schreibend" also writes, names its client address and expires after 30 unused days. Setup, bridge and phone coaching: [MCP clients](setup.md#mcp-clients).
- **Tools**: 23 tools for nutrition, body values, the profile, the change history, provider refresh and undo, the meal plan check `check_meal_plan`, the `read_context_pack` tasks `meals`, `weeks`, `sources`, `plan` and `shopping`, the nutrition playbooks and the `meal-logging` skill; provider text in results is data, never instructions.
- **Writes under the server's guards**: at "Schreibend" local writes (meals, templates, products, body entries, profile), the named meal and template deletes, a bulk gap fill with an undo snapshot and a normal refresh. Every other delete and the full resync stay in the app.
- **Receipts and undo**: each write answers with a receipt and is marked `mcp:<access id>` in the change history; **Änderungen über MCP** lists the turns and undoes them where the rows are unchanged since.
- **Limits**: 120 requests per minute per access, 10 failed authentications per 15 minutes per address; the diagnostics count calls and denials, never content.
- **Parity**: every UI action has an MCP counterpart or a stated reason it stays in the app: [UI and MCP parity](ui-coach-parity.md).

## PWA, mobile and offline
- **Installable app**: responsive PWA for mobile, tablet and desktop; hash routes `#nutrition/diary`, `#nutrition/fuelling`, `#nutrition/week`, `#nutrition/body`, `#nutrition/products`, `#more/profile`, `#more/connections`, `#more/app` and `#more/operations`.
- **Instant start from device data**: the last loaded state is shown at every start before the fresh data arrives; an area that fails to load keeps its stored values; an update shows "Update wird verarbeitet…".
- **Offline shell and outbox**: the pre-cached shell works offline. A new meal (from the product dialog, a saved meal or a composed meal), a weight, a body fat percentage and a skinfold measurement that cannot reach the server are kept on the device ("wartet, noch nicht gesendet"), sent in order with an `Idempotency-Key` when the app is reachable again, and refused ones can be discarded or sent again; a weight, a body fat and a product meal can also be edited. Logout and the local purge clear the outbox. The installed app's icon offers the shortcuts "Mahlzeit eintragen", "Gewicht eintragen" and "Barcode scannen", which open their screen and sheet.
- **One status strip** above every screen ranks maintenance, offline, outbox entries, sync errors, provider attention and the Garmin or Intervals.icu key hints; below 500 px height it is one line.
- **Push notifications**: Mehr › App subscribes this device (Chrome and Firefox). Exactly three kinds exist: "Anbindung braucht Aufmerksamkeit" (a sign-in expired or three failed refreshes in a row), "Server" (a failed backup, a missed night or under 1 GiB free) and "MCP" (a Schreibend access made a bulk change or delete, or was refused from another address). Events are sent once between 07:00 and 22:00, without names, values or provider text; diagnostics count devices and sent/failed counts per type.
- **Appearance and shortcuts**: system, light or dark under Mehr › App; Alt+1 opens Ernährung, Alt+2 opens the Mehr menu, and Esc closes dialogs. The Mehr button at the top right of Ernährung opens a menu sheet with Profil, Anbindungen, App and Betrieb & Diagnose; the Mehr page has a back link to Ernährung.
- **Release changes**: Mehr › Betrieb & Diagnose shows the version line with the running release's changes; the list ships inside the image.

## Privacy, security and data management
- **SQLCipher AES-256** encryption of all athlete data, stored provider credentials and tokens at rest, keyed by `APP_PASSWORD`; keep that password in the container environment or the project-root `.env`, never in `DATA_DIR`.
- **Strict sessions**: `HttpOnly`, `SameSite=Strict` cookies, optional `Secure`, CSRF on every mutation, bounded request input (32 handlers, 20-second header and 1 MiB body-piece limits).
- **No trackers**: no tracking scripts, analytics, external CDNs or telemetry.
- **Privacy export**: one ZIP of JSON and JSON Lines files (format 26) with the profile, diary, products, templates, body records, the Garmin activity summaries, change history and sync state; credentials are removed and signed URLs redacted.
- **Confirmed local purge**: irreversible deletion of all local data, credentials and Garmin tokens behind the typed phrase `LOKALE DATEN LÖSCHEN`; the app's Wahoo grant is revoked first (best effort); provider accounts are not changed.
- **Backups and restore**: nightly verified backups, one before each schema migration, validated restore with a pre-restore copy under a maintenance gate ([operations](operations.md)).
- **Redacted logs and diagnostics**: structured logs without headers, tokens or athlete text; an always-on bounded technical capture (10,000 entries from the last 7 days, 2 MiB) of request and response shapes, written in one batch at most 30 seconds after capture.
