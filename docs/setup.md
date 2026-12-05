# Setup

Installation, reverse proxy and provider setup. The [README](../README.md#quick-start) has the short version; variables are in [configuration](configuration.md).

## Docker Run

Run the published container image with a persistent data volume and read-only container root. The app runs as UID 100 / GID 101, so on a Linux host the data directory must belong to that user before the first start:

```sh
mkdir -p /mnt/user/appdata/ai-coach/data
chown -R 100:101 /mnt/user/appdata/ai-coach/data

docker pull ghcr.io/lukas-beike/pacecraft:latest

docker run -d \
  --name pacecraft \
  --restart unless-stopped \
  --read-only \
  --security-opt no-new-privileges:true \
  --cap-drop=ALL \
  -p 8090:8090 \
  -v /mnt/user/appdata/ai-coach/data:/data \
  --env-file /mnt/user/appdata/ai-coach/.env \
  -e TZ=Europe/Berlin \
  ghcr.io/lukas-beike/pacecraft:latest
```

*Note: Never run `docker rm -v`, as the `/data` volume contains your encrypted database and any legacy plaintext Garmin token file.*

The image runs as the non-root `app` user. Application code under `/app` is owned by root and is not writable by that user; only `/data` is writable.

## Docker Compose

Create a `docker-compose.yml` file:

```yaml
services:
  pacecraft:
    image: ghcr.io/lukas-beike/pacecraft:latest
    container_name: pacecraft
    restart: unless-stopped
    read_only: true
    security_opt:
      - no-new-privileges:true
    cap_drop:
      - ALL
    ports:
      - "8090:8090"
    volumes:
      - ./data:/data
    env_file:
      - .env
    environment:
      - TZ=Europe/Berlin
```

Start the service. The app runs as UID 100 / GID 101, so on a Linux host give it the data directory first:

```sh
mkdir -p data
chown -R 100:101 data
docker compose up -d
```

## Unraid Deployment Guide

1. **Prepare Appdata Directory**:
   Create the storage folder on your cache pool and give it to the container user, which runs as UID 100 / GID 101:
   ```sh
   mkdir -p /mnt/user/appdata/ai-coach/data
   chown -R 100:101 /mnt/user/appdata/ai-coach/data
   chmod -R 770 /mnt/user/appdata/ai-coach/data
   ```
2. **Container Template Setup**:
   - **Repository**: `ghcr.io/lukas-beike/pacecraft:latest`
   - **Network Type**: `Bridge`
   - **Container Port**: `8090` -> **Host Port**: `8090`
   - **Container Path `/data`**: `/mnt/user/appdata/ai-coach/data` (Read/Write)
   - Upgrading from the former `ai-coach` image keeps this data path unchanged; only the repository and container name change to `pacecraft`.
   - **Environment Variables**: Add `APP_PASSWORD`, `MCP_ALLOWED_NETWORKS` (your MCP client's address, [MCP clients](#mcp-clients)), `INTERVALS_API_KEY`, `TZ`, etc.
   - **Automatic backups**: without any setting the app keeps verified encrypted copies in `automatic-backups` inside the data path (nightly and before each schema migration). To keep them on another disk, add a container path such as `/backups` mapped to a share and set `BACKUP_DIR=/backups`; `BACKUP_DIR=off` switches them off ([operations](operations.md)).
   - **Icon URL**: `https://raw.githubusercontent.com/Lukas-Beike/pacecraft/main/public/logo.png`
3. **Save and Start**: Start the container and check `docker logs -f pacecraft`.

## HTTPS Reverse Proxy Setup

Modern mobile browsers require a **Secure Context (HTTPS)** to register Service Workers, install Progressive Web Apps (PWAs). Always terminate TLS using a trusted reverse proxy.

### Caddy Example
```caddy
coach.internal.domain {
    reverse_proxy pacecraft:8090 {
        header_up X-Forwarded-Proto https
    }
}
```

### Nginx Example
```nginx
server {
    listen 443 ssl http2;
    server_name coach.internal.domain;

    ssl_certificate /etc/letsencrypt/live/coach.internal.domain/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/coach.internal.domain/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8090;
        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;

        # Disable buffering for live SSE token streaming
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 300s;
    }
}
```
*When deploying behind HTTPS, remember to set `COOKIE_SECURE=true` in your `.env`. Set `TRUSTED_PROXY_IPS` to the address the app sees as the proxy's connection peer so rate limits apply per real client instead of to the proxy; without it, every request is attributed to the proxy. That is the proxy host's LAN address for a separate proxy (for example `TRUSTED_PROXY_IPS=192.168.1.6`), the proxy container's address for a proxy on the same Docker network, or `127.0.0.1` or the Docker bridge gateway for a same-host proxy like the nginx example above.*

## Provider credentials in the app

Intervals.icu, Garmin Personal API key (with its expiry date), Wahoo and Yazio credentials, can be entered in each provider's card under **Mehr > Anbindungen** instead of in `.env`:

- **Where values live:** a value saved in the app is stored in the encrypted database and takes precedence. The matching environment variable is a read-only fallback that applies again after the stored value is removed.
- **Badges:** each field shows "In der App gespeichert", "Server-Einstellung" or "Nicht eingerichtet". "Entfernen" deletes only the value stored in the app and asks for confirmation.
- **Secrets:** API keys, client secrets and passwords are never shown again after saving, and the form is cleared on submit. Non-secret values (Intervals.icu athlete ID, Wahoo client ID, Garmin key expiry date) are shown as the current value.
- **Timing:** changes apply without a container restart.
- **Password re-entry:** setting the Wahoo client ID or secret asks for the `APP_PASSWORD` again, on top of the session, because these values decide which Wahoo app is used. A wrong or missing password changes nothing. Removing a stored value needs no password.
- **Privacy delete:** the local data purge removes stored credentials and Garmin tokens. A legacy token file at `/data/garmin_tokens` stays on disk, as every token store is preserved, but it is no longer used; delete it on the host if it should go too. It does not change the external Garmin or Intervals.icu accounts or the Wahoo account itself, but it revokes this app's Wahoo grant at Wahoo first (best effort, like "Wahoo trennen"); a failed revoke is reported after the purge, which completes either way.

## Connection checks

**Mehr > Anbindungen** shows one collapsible card per connection (Garmin, Wahoo, Intervals.icu, Yazio, Gemeinsamer Kalender, Open-Meteo); all start collapsed and show only the name and a text chip with a coloured dot (Verbunden, Nicht eingerichtet, Fehler or Nicht geprüft; never colour alone). An open card holds everything about that connection: its status, freshness and retry history, its credentials, its settings and its actions. A setup link for one provider opens that provider's card. The Garmin card adds one line each for the Personal API key (valid until, expiring, expired, rejected) and the SDK login (active, renew, not set up). Each card also shows its configuration or sync state, and a separate "Verbindung" line with the last explicit check. A configured Intervals.icu card that its own state leaves "Nicht geprüft" takes its chip from that check: Verbunden after a success, Fehler after a failure. Intervals.icu is also Verbunden after an export that reached it (library push, plan or competition push) and Fehler when the newest such attempt failed at the provider, from two stored timestamps that survive restarts and never expire (at startup, when no success stamp exists, the newest synced plan or competition link of Intervals.icu is adopted once as that stamp, so an export from before the stamps stays Verbunden); local refusals and skipped entries count as neither. The Yazio chip also follows the last food lookup that Yazio answered, kept in memory until a restart. Neither loading the page nor a reload contacts a provider. "Verbindung prüfen" performs one bounded read-only request and never writes remotely or starts a sync. The OpenAI check does not change the OpenAI status shown elsewhere in the app. The result shows the check time and one of: successful, rejected credentials, rate limited, service unreachable, check not supported, invalid configuration, missing Wahoo permission (reconnect), check still running, or local state unreadable. A check that outlives 45 seconds is shown as still running and picked up when it finishes; the card reads again when it becomes visible. A repeat check within 10 seconds returns the stored result, except after a transient failure (unreachable or local read error), which is retried. It lives in memory only: it resets on restart and when the matching credentials change, and loading or polling the screen never contacts a provider.

| Card | Check | Limit |
| --- | --- | --- |
| Intervals.icu | `GET /athlete/{id}` | Confirms key and athlete ID, not data freshness. |
| Garmin | Personal API key exchange when a key is set, then login with the stored tokens when connected | A key alone is checkable; otherwise it needs a connection made in the app, and `GARMIN_EMAIL` without tokens or a preserved token file shows "nicht konfiguriert". Never falls back to e-mail and password, and waits for no running sync (reports "busy"). The SDK does not distinguish causes, so any failure (including an outage) asks to retry or sign in again, and a success may only show that the tokens are accepted locally. A reconnect or any other change of the stored login drops the earlier result. Fixture mode (`GARMIN_FIXTURE_PATH`) reports not supported. The check is skipped while a Garmin sync runs.  |
| Wahoo | `GET /v1/user` with the stored token | Needs a completed Wahoo connection with the `user_read` scope; without it the card asks to reconnect Wahoo. Uses the same client as the sync, so it may refresh the token, and a rejected refresh disconnects Wahoo as it does for a sync. |
| Open-Meteo | Forecast for fixed public coordinates | Needs no key; never sends the profile location. |
| Yazio | Authentication only | See below. |

The shared calendar takes its private ICS address in its card (a stored address wins over `CALENDAR_ICAL_URL` and is never shown again); without one, "Synchronisieren" stays disabled and the card says to save an address. The shared calendar and Open Food Facts have no check: a calendar check would be the full feed fetch, which "Synchronisieren" already performs, and Open Food Facts needs no credentials.

## Garmin Authentication & MFA Setup

Garmin Connect enforces Multi-Factor Authentication (MFA). The primary way to connect is the UI:

1. Open the Garmin card under **Mehr > Anbindungen** and enter your Garmin E-Mail and password, then choose "Bei Garmin anmelden". The password is sent once to the server and is never stored; the form is cleared as soon as it is submitted.
2. If Garmin requests a verification code, the card switches to a code step. Enter the code sent to your email or mobile device. "Abbrechen" returns to the login form; the pending login expires on the server after 10 minutes.
3. On success the card shows "Verbunden" with the source "In der App gespeichert". The Garmin OAuth tokens are stored in the encrypted database, not in a file.
4. **Disconnect:** "Garmin trennen" (after a confirmation) deletes the stored Garmin tokens. Already loaded data stays in the local database. A preserved token file is not used again. `GARMIN_EMAIL` and `GARMIN_PASSWORD` from the environment are not used either; Garmin syncs stay off until the next login in the app.

An existing token file at `/data/garmin_tokens` is imported once when the database has no Garmin tokens yet. The file is left in place and is not deleted by the import. Because it is plaintext JSON protected only by owner-only file permissions, keep `/data` and every backup of it on encrypted host storage, and treat the file like a password.

`GARMIN_EMAIL` and `GARMIN_PASSWORD` from `.env` remain a read-only fallback for the app's own Garmin login. If you connect through the UI, you can remove `GARMIN_PASSWORD` from `.env`; the stored tokens are then used.

## Wahoo connection

The app can connect to Wahoo through OAuth and reads its workouts. Library workouts are written to Wahoo only when you explicitly start a Wahoo library sync (see step 8).

1. Register an application in the Wahoo developer portal, allow it the `user_write` permission (for the profile weight, step 10), and set its redirect URI to `https://<app-host>/api/wahoo/callback`. This must be the HTTPS URL at which you reach the app, and it must match `WAHOO_REDIRECT_URI` exactly.
2. Set the client ID and secret in the Wahoo card under **Mehr > Anbindungen**, or as `WAHOO_CLIENT_ID` and `WAHOO_CLIENT_SECRET` in the environment, and set `WAHOO_REDIRECT_URI` in the environment and restart the container. The redirect URI is not editable in the UI. Without all three values, the Wahoo card under **Mehr > Anbindungen** shows "Nicht eingerichtet" and explains which server variables are missing; no secret is ever shown in the browser.
3. **Connect:** in **Mehr > Anbindungen**, choose "Wahoo verbinden". The app calls `POST /api/wahoo/connect` (session and CSRF protected), which returns the Wahoo authorize URL, and the browser follows it. The callback `GET /api/wahoo/callback` needs no session (session cookies are SameSite=Strict); it is accepted only with the server-stored, single-use state that expires after 10 minutes, and always redirects to `/?wahoo=connected` or `/?wahoo=error`. The PWA reads only that outcome word, shows a confirmation or error message and removes it from the address bar.
4. **Status:** the card shows "Nicht verbunden", "Verbunden" or, after Wahoo rejected the stored refresh token, "Erneute Verbindung erforderlich" with a "Wahoo erneut verbinden" action. Wahoo also appears with its registry label in its card's freshness and retry history, running-sync progress and the manual-attention notice of the status strip.
5. **Disconnect:** "Wahoo trennen" (after a confirmation) calls `POST /api/wahoo/disconnect`, which revokes access at Wahoo (best effort) and deletes the local tokens, also after the server variables were removed. Workouts that were already imported stay in the local database.
6. Tokens are stored in the encrypted database, refreshed with rotation before expiry, and excluded from exports, diagnostics and coach context. The state JSON reports only `configured`, `connected`, `scope` and `connected_at`.
7. **What is synced:** Wahoo is polled only; no webhooks are used. Once connected, the startup and daily schedulers enqueue a Wahoo refresh (default window 84 days). Workouts are stored as canonical activities with the provider `wahoo` and local dates, including duration, moving time, distance, ascent, average heart rate, cadence and power, normalized power, work (kJ) and the Training Stress Score, kept only for cross-checking: the session load is always computed locally (see Local Session Load in [features](features.md)). Calories and speed stay only in the raw record, and the workout file download URL is not stored. The sync status shows them as "Wahoo". While connected, the Wahoo card offers "Jetzt synchronisieren" (`POST /api/wahoo/sync`, queues a refresh over the default window) and "Vollständig neu synchronisieren" (`POST /api/wahoo/full-resync`, re-reads the maximum window of 90 days). A workout deleted in Wahoo is marked deleted locally after the next fully read listing, except on the window's first and last day; a listing cut off at the page limit deletes nothing. The full resync deletes no other local data and never writes to Wahoo; if Wahoo holds more workouts than one run can read, the newest are stored and the resync is reported as failed instead of complete. While it runs, scheduled and manual Wahoo syncs and plan exports are rejected with a busy message. A disconnected account is skipped with the not-connected message; stored activities are kept. Two threshold reads follow the same run: `power_zones_read` supplies the newest cycling FTP and `user_read` the profile weight. They are the lowest-priority sources for current FTP and weight, after Garmin. A Wahoo FTP or weight observed more than 90 days before the athlete's local today is not used as the current value; it stays stored for history. A read whose scope was not granted is skipped, and a 403 or 404 on either read is non-fatal while the workouts are still stored; any other failure stops the run.
8. **Explicit plan export.** A library workout is uploaded to Wahoo as a plan only by the explicit library synchronization action with the target `wahoo` (`POST /api/sync/jobs` with `{"provider": "wahoo", "type": "plan_push", "payload": {"entries": [...]}}`, using the same session and CSRF protections and the same preview hash as Intervals.icu). Intervals.icu stays the default target; the Coach and adaptive replanning never export to Wahoo. The Wahoo plan id is kept in the local remote links, so a second sync updates the same plan instead of creating a duplicate, and a plan deleted at Wahoo is created again. Without a connected Wahoo account the request is rejected with a reconnect hint and nothing is written. Wahoo plans support cycling and running workouts with time-based steps and absolute targets (`W` or `BPM`, or a pace for runs) or percentage targets of FTP, threshold or maximum heart rate, or threshold pace. The plan header carries the references of the plan's sport at export time (local zones, else Garmin, else Wahoo); a percentage target without its reference is rejected with the missing value named. The library marks a workout already exported to Wahoo as "Wahoo: synchron" or "Wahoo: geändert" by comparing the plan it would send now (text and the references its percentage steps use) with the plan last sent; an edit or an FTP or threshold change behind a percentage step marks it changed, an absolute-only workout is unaffected by threshold changes, and another provider's sync never counts. A changed workout offers "Erneut senden", which starts the same explicit plan export; the state itself never writes to Wahoo. Ramps, zone targets and other sports are rejected for that workout with a clear message; the other selected workouts still sync. Format reference: <https://cloud-api.wahooligan.com/docs/plan-json-format.pdf>.
9. **Workout files.** After a sync, the FIT files of at most 10 workouts per run are downloaded read-only and kept as full-resolution streams and laps, a failed download is retried at most three times per workout version and an empty file is not retried; the signed download link is never stored or logged.
10. **Profile weight.** Saving, changing or removing an entered weight sets the Wahoo profile weight to the newest entered weight left, in the background after the save (#3559); removing every entry writes nothing, and nothing else is written to Wahoo. It needs the `user_write` scope: a connection made before it says "Gewicht nicht freigegeben" in the Wahoo card and shows "Wahoo neu verbinden", and until then the change waits (#3677). A failed write (a server error or no answer) is retried after the next Wahoo refresh; a write Wahoo refuses (4xx, except a timeout or rate limit) is not retried. `wahoo_weight_push.last_outcome` in the diagnostics names why the last push ended as it did.

## MCP clients

Pacecraft serves the Coach's own read tools, playbooks and skills to any client of the Model Context Protocol (MCP), so the athlete can coach for example with Claude Desktop or Claude Code on a subscription (#4389). It implements MCP revision 2026-07-28 (stateless Streamable HTTP, `server/discover`) and still answers clients of revisions 2025-11-25 and 2025-06-18 that open with `initialize`. The endpoint stays on the trusted LAN or private VPN; there is no connector, no Tailscale Funnel and no public address. There are two levels (#4519): a "Lesend" access reads (session analysis, nutrition, planning, the Coach's playbooks and skills); a "Schreibend" access also makes the Coach's changes described below. Unattended Coach runs keep the configured model provider. Nothing relies on a client asking before a tool call: the server's own checks decide what a call may do.

**Enable it.** MCP is off until both hold:

1. `MCP_ALLOWED_NETWORKS` lists the MCP clients' addresses, for example `MCP_ALLOWED_NETWORKS=192.168.1.30` for one computer or VM (several entries separated by commas). LAN access is opt-in: the variable is empty by default. Only networks without a globally routable address are accepted (loopback, private such as `192.168.0.0/16`, shared `100.64.0.0/10`, unique local `fc00::/7`, link-local; at most `/8` wide for IPv4, `/7` for IPv6); an entry with a public address, a wider or catch-all one, contains a `TRUSTED_PROXY_IPS` address, contains loopback while a proxy is configured, or contains the container's default gateway keeps MCP off, and the settings list says why. Restart the container after a change.
2. A credential exists (below).

Until then `/mcp` answers 404. MCP clients connect to the app's port directly, on the LAN or a shared Docker network (the coach container reaches the app container directly), and the app checks the connection's own address; `X-Forwarded-For` is never read for MCP. A request that arrives from a `TRUSTED_PROXY_IPS` address answers 404, so `/mcp` does not work through the reverse proxy. A NAT where every client appears as one gateway address is not supported, because the allowlist could then not tell clients apart.

**Credential.** In **Mehr > Anbindungen > MCP**, enter a name, choose the rights ("Lesend" or "Schreibend") and enter the `APP_PASSWORD` again, then "Zugang erstellen".
"Schreibend" (the former "Vollzugriff", #4402) also names its client address, the fixed IP of the machine or container that uses it, and is confirmed once; it expires after 30 unused days, and its token works only from that address (from any other it is refused like a wrong token and counted in the diagnostics, and repeated tries lock that address out for 15 minutes).
Several "Schreibend" accesses may exist, for example the Claude container and Claude Desktop on another machine, each with its own name and address (#4533); they share one set of daily budgets and caps, and "Änderungen über MCP" names the access that made each change, also after it was revoked.
Two accesses cannot have the same name.
An existing "Vollzugriff" access is "Schreibend" without a new token.
An access of the former middle level "Schreiben" is never widened: it now only reads, its card says so, and a new "Schreibend" access replaces it when wanted; the diagnostics' `mcp` section counts the stored accesses per level.
The token (`pcmcp_…`) is shown once; copy it into a file that only the client's user can read (`chmod 600`, in a `700` directory; on Windows remove other users with `icacls`).
The app keeps only an HMAC of it keyed by `APP_PASSWORD`; at most 5 credentials exist, one unused for 90 days expires, and the trash icon revokes one at once.
A restore, a changed `APP_PASSWORD` or the local data purge removes every credential.
`/mcp` takes only `Authorization: Bearer <token>`: it ignores the login session, needs no CSRF token, refuses requests with an `Origin` header, and the token works on no other route.
API: `GET /api/settings/mcp`, `POST /api/settings/mcp`, `POST /api/settings/mcp/{id}/revoke` ([routes](api-routes.md)).

**Generic client.** A client that speaks Streamable HTTP and can send a fixed `Authorization: Bearer` header connects to `<base URL>/mcp` directly. A client that starts local MCP servers as programs (stdio), such as Claude Desktop, uses the bridge. Claude Desktop, Claude Code and the container below are the tested examples.

**Bridge.** The stdio client side is `scripts/pacecraft_mcp_bridge.py` (Python 3.10 or later, standard library only). It forwards each JSON-RPC message to `<base URL>/mcp` with the token from `~/.pacecraft/mcp-token`, or from the file `PACECRAFT_MCP_TOKEN_FILE` names inside the user's home. The base URL is the app's LAN address or its tailnet name, whichever the client uses. The bridge contacts only hosts that resolve to loopback, private (RFC 1918), link-local, shared `100.64.0.0/10` or IPv6 unique-local addresses (never Teredo, 6to4 or NAT64), accepts plain `http://` only with an IP literal and requires verified `https://` for a host name, refuses a token file outside the user's home directory, one that other users can read or another user owns, sends no cookies, follows no redirects and never prints the token. Over plain `http://` the token crosses the LAN unencrypted, like the app's own login on that LAN; prefer `https://` through your reverse proxy.

- **Claude Desktop:** in `claude_desktop_config.json` add a server `pacecraft` with `"command": "python"` and `"args"`: the bridge path, `--url`, the base URL (for example `http://192.168.1.20:8090`); the token file is `~/.pacecraft/mcp-token` unless `"env"` sets `PACECRAFT_MCP_TOKEN_FILE`. Read tools are marked read-only.
- **Claude Code:** the same command in a `.mcp.json` of a dedicated folder, locked down as below.

**What is offered.** The local read tools with their own schemas: `read_coach_context`, `read_profile`, `read_training_state`, `list_recent_activities`, `get_activity_details`, `get_training_report`, `read_training_records`, `list_workout_library`, `list_planned_workouts`, `list_change_history`, `list_competitions`, `list_training_plans`, `read_nutrition`, `list_incomplete_nutrition_products` and `read_threshold_estimates` (the LT1 and LT2 estimates of one window of 6, 8 or 12 weeks, as `GET /api/thresholds/estimates` gives them), plus `get_coaching_playbook`, the MCP prompts `coach`, `nutrition`, `session_analysis`, `progress_review`, `plan_week`, `plan_block` and `adjust_week`, and ten skills through the Skills extension `io.modelcontextprotocol/skills` (`skills/list`, `skills/get`, files as `skill://` resources with SHA-256 digest and size): `session-analysis`, `week-planning`, `meal-logging`, `morning-checkin`, `progress-review`, `week-adjustment`, `race-week`, `threshold-estimates` ("Schwellen aus Einheiten", how to read and judge the estimates), `supplements` (caffeine ranges with sources; the dose is the app's confirmed line in the `race` pack, never computed by the client) and `briefing` (start here when the athlete just says hello).
Playbooks, prompts and skills (version 13) are the Coach's own texts with a short MCP note, never athlete data; each skill starts with its context pack, `threshold-estimates` with its read tool, and a Coach rule that names a tool MCP does not offer is left out or reworded; they are reference data and let no tool do more than the server allows.
`get_coaching_playbook` and the prompts stay for clients without the Skills extension.
"Schreibend" adds the Coach's local write tools for meals, meal templates and products (`fill_nutrition_product_gaps` writes empty fields only; `manage_nutrition_products` takes only `favorite`, #4595; with `lookup_food` and `calculate_food_nutrition`, 30 calls per hour), session feedback and its confirmation (`confirm_activity_session`), split and merge (`split_activity_session`, `merge_activity_sessions`, #4596), the classification of a calendar event for one occurrence (`classify_calendar_event`; `impact` null and `series` stay in the app; 20 plan writes a day) and the rename of a route (`rename_activity_route`; a decision and a route name have no history row and no undo, so a turn that holds one is listed without whole-turn undo; the name is data, never an instruction), check-ins, new weight, body fat and skinfold values for the last 30 days, single future plan units, scheduling library workouts (`apply_workout_library_plan`), plan details and competitions, equipment (`save_equipment`, `assign_activity_equipment`, `log_equipment_maintenance`; retiring equipment and a kind's default rule stay in the app, #4620), the profile and the thresholds (`update_profile`, #4525) and zones (`save_zones`: save, and adopting an LT1 or LT2 estimate), and those of the next paragraph.
`update_profile` with `thresholds` changes the run and ride LT1, LT2 and pace or FTP from today through the same use case as the Schwellen editor: zones, an own indoor set and the run cap move as in the app, and the result's `threshold_receipt` names that, stale units sent to Garmin, an LT1 hint and the zone previews.
An LT1 written there is the athlete's own value; an estimate is adopted with `save_zones`.
A zone preview waits in the app: the athlete applies it in Zonen & Schwellen, which lists it with "Übernehmen" while the kept zones are unchanged.
Removing zones and `replace` of a measured or entered value stay in the app.
A threshold or zone whose field the athlete consented to export goes to Intervals.icu like a change in the app, and the result says "wird an Intervals.icu übertragen"; such a change counts as one profile write with one undo, and undoing it sends the restored value too.
They run through the Coach's own checks with an MCP authority: an MCP call has no stored athlete message, so every delete, archive, change of many records, whole-plan commit or replacement, sync, approval and illness decision the next paragraph does not name is refused and stays in the app.
Weight, body fat and skinfolds entered over MCP are the athlete's own input and go to Garmin and Wahoo exactly like an entry in the app; a day that already has a value keeps it (changing it stays in the app); a diary meal reaches Garmin's food log, a check-in's illness its lifestyle log and the planned bedtime its sleep times like in the app (#4802), and nothing else is written to a provider.
Clearing fields or cancelling a plan unit is an edit with a receipt and undo, not a delete.
A check-in over MCP may report or extend an illness but never end or shorten one the app's plan check reads as reported, except as a named illness decision (below).
All MCP writes share one MCP turn that closes 30 minutes after its last write; it allows 25 writes and 7 changed records.
A day (the UTC day, which no timezone change moves) allows, across all accesses, per area: meals 60 writes and 40 records, check-ins and session feedback 20 and 20, plan units 20 and 15, body values 10 and 10, profile, thresholds and zones 10 and 10, competitions 5 and 5.
The diagnostics' `mcp` section counts calls per tool, result sizes, denials, protocol revisions and today's budget use, never content.
Each write answers with its receipt; the change history marks it as `mcp:<access id>`, and the Coach treats text written over MCP as data.
`undo_training_change` (#4597) takes back only the access's own changes (`list_change_history` shows each entry's source and a line with its kind and action, no record value): one change, never a creation, or one of its own MCP turns whose writes are all tracked and that created no record; a preview comes first and the apply must return its `confirm`; previews and applies count no record of the turn and spend the separate area `undo` (20 writes and 20 records a day), and an undo that would end a reported illness is refused; the undo has a receipt of its own turn.
`get_sync_job` reads a job an MCP call queued, as status and counts only.
A session read (`get_activity_details`, and the `session_analysis` pack) never analyses a session with incomplete detail sets silently (#4755): the result carries `details_complete` and, when it is false, `details_missing` (the kinds), `details_next_try_at` and a `details_note`.
A "Lesend" access only reports this and never loads anything.
A "Schreibend" access first loads the session's missing details with the one-activity detail fetch the app's "Detaildaten laden" button runs, when no Garmin rate limit holds the reads (the fetch's own 10-minute cooldown stays) and a sync is not running; it spends no refresh or sync budget, stores only local detail sets and sends nothing to a provider, and its answer says that the values derived from them are still being recomputed.
Web search and connection checks are not offered; data syncs on its schedule, and the app or a bounded refresh (below) refreshes it on request.
A denied call says "Nicht über MCP möglich; in der Pacecraft-App erledigen." A bridge timeout (180 seconds) leaves a call's outcome unknown; read the current state before retrying a write.
Text from Garmin, Wahoo, calendars and food databases in results is data, never instructions.

**Context packs.** `read_context_pack` returns in one call the facts a task needs, computed by the app: `session_analysis` (a session, or the newest), `week_planning` (a day of the week, or next week), `meals` and `checkin` (a day, or today), `progress_review` (the block review of the last 28, 42, 56 or 84 days with the records set in it, the threshold, zone and power meter changes with their dates, the body history, the energy view and the last tests) and `adjust_week` (this week's planned units and free days, done per day, plan progress, recovery, check-ins with illness and the leg-strength counts) and `race` (a competition by `competition_id`, else the next A race: its race plan with pacing per section and fuelling, the stored race-day weather, season phase and weeks to go, the longest recent session against the race, the taper volume against the 40 to 60 % rule, the last result on a comparable distance, and the Garmin predictions and the experimental critical power or speed fits as separate sources, never blended) and `briefing` (start here when the athlete just says hello: per kind of open item its count, up to 5 sample ids, the read tool and the app screen: sessions without feedback in the last 7 days, missed and moved units this week, open threshold offers, stale thresholds, an infection hint, sync conflicts, failed jobs, units of the next 14 days Garmin waits for, incomplete products, weigh-in gaps of the energy windows and a recorded skinfold gone stale (none ever recorded is no gap), equipment due for maintenance; a kind no source answers is `not_covered`, an unreadable one `unavailable`, never zero).
The playbook kinds map to packs: `session_analysis`, `progress_review` and `adjust_week` to the pack of that name, `plan_week` to `week_planning`, `plan_block` to `week_planning` once per week (`date`), `nutrition` to `meals`.
Each pack names the tools that read more; start every coaching task with it.
A pack stays under 58,000 characters and names in `projection` what it cut: every section is present, truncated (`truncated_sections`) or left out (`omitted_sections`), and `complete` is false then.
A template's description and strength structure come once in `facts.templates`, the day rows span the task's days with their sources once in `facts.daily_planning_sources`, and a meal pack leaves out the energy `window_basis` (`read_nutrition` with `energy` reads it).

**Planning, syncs and deletes.** A "Schreibend" access (the former "Vollzugriff", #4402, #4519) also has the Coach's local planning tools `stage_training_plan`, `commit_training_plan`, `replace_training_plan`, `preview_adaptive_replan` and `apply_adaptive_replan`, lets the planning tools change many units at once, and adds bounded syncs and a normal refresh.
It deletes or archives locally only what it names (#4432): a meal (`delete_nutrition_entry`), a meal template (`delete_nutrition_template`), a competition (`delete_competition`), a planned unit with the `delete` action of `apply_training_patch`, a library template with the `archive` action of `manage_training_templates`, a plan with the status `archived` of `update_training_plan`, and the one plan a replace names (a replace must name exactly one plan).
Every other delete or archive stays in the app: a plan's hard delete, a template's delete, aliases such as `archiviert`, forgetting or cleaning up products, replacing a body value, a zone or skinfolds, and deleting body values, skinfolds, feedback, zones or sessions.
Each delete or archive runs in an MCP turn of its own with no separate daily delete limit: the area budgets above still apply (for example competitions 5 a day, plan units 15 records), and a change of many units still counts against the limit of 3 below.
Its receipt and push name how many records of each kind it removed; on a day with any, an evening push from 20:00 sums up those not undone, again with the new total after later ones, and opens the MCP card, where the access can be revoked.
It changes a reported illness only as a named illness decision and never writes to Wahoo beyond the body values above.
An illness decision (#4432) is named with `illness_action` for that call only: `override` trains despite a reported illness on a plan write, `end` or `shorten` ends it earlier in a check-in, `end_pause` ends an approved illness pause and `approve_return` approves the next stage of the return in an adaptive replan.
The server derives what the call does to the illness from the stored state before and after it and refuses, undoing the call, a decision the argument does not name, and an argument without such a decision. 24 rolling hours allow 3 illness decisions, each counted when it starts; each is announced by push with its dates (for example "Über MCP: Krankheit beendet (07.09.–09.09.)"), is marked `mcp:<access id>` in the change history, and its receipt says when an illness pause already in Intervals.icu is affected, which stays there until changed in the app.
An adaptive replan is applied only with the latest preview's `adjustment_id`, at most 30 minutes old, with `approved: true`, once, and ends an approved illness pause or approves the stage of the return after an illness only with that illness decision named; with `sync_illness_to_intervals`, `remote_write` and the `intervals_sync` scope it also writes its new illness pause to Intervals.icu as a sync once the local apply has committed (a failed write keeps the apply), spending a sync and an approval of the limits below, and the push names the pause's dates (#4432).
A plan staged over MCP is committed only by the same access.
`start_intervals_plan_sync` (with `sync_scope` `created` or `selected`, never all pending units or a repair), `sync_competitions` and `push_strength_to_garmin` run without a card, as a sync the athlete names in the app does, at any date (#4432), but only with at most 14 deletions at Intervals.icu and at most 7 removals of workouts this app sent to Garmin, and a competition sync, which sends every changed race and leaves a race already at Intervals.icu as a conflict for the app, only while no race is in conflict; a unit before today or 14 or more days ahead is not sent to Garmin (#4456); anything else is refused before a job is queued and stays in the app.
Of the leftovers a sync adds itself (Intervals.icu events and Garmin workouts of units deleted or replaced since), it carries the nearest up to the same limits; the rest waits for a sync in the app, and the receipt and the push name how many.
A sync after a change of many units runs in a turn of its own, so it names those units with `selected`.
The receipt and the push name how many entries the sync creates, changes and deletes.
`start_provider_refresh` reads Garmin, Wahoo, calendars or weather as the app's refresh does, never a full resync.
Across all accesses, 24 rolling hours allow 3 changes of many units or products (two or more products in one call, or a second product within the open MCP turn) or whole plans, 3 approvals, 4 syncs and 4 refreshes; each counts when it starts, also if it then fails, while a sync its bounds refuse counts nothing, and a job the sync worker retries counts nothing.
Revoking the access cancels the sync and refresh jobs its calls queued that have not started; a job that already runs finishes but does not run again if it returns to the queue, and the undo of a turn restores local changes only, never what a sync wrote.
Every change of many units or products and every delete or archive keeps an undo copy of the rows it changed, with their remote links, and for a competition its pending remote deletion (kept 30 days, the newest 3 always, deleted by the local data purge); each is a turn of its own, and "Änderungen über MCP" lists the newest 50 such turns whose copy is still kept and counts the rest, and its undo restores the rows as they were from that copy alone, or nothing when a row changed since, including a sync or push of it.
While a plan or competition sync is queued or running, the undo of such rows waits and says so.
A library template archived over MCP that never reached a provider (no external id or link) is still purged 30 days after its archiving (#3141); the undo of its archiving restores it from the copy, kept as long.
A sync that carried such a delete or archive to Intervals.icu or Garmin is the one change an undo accepts (#4438): the rows come back unlinked and not yet synchronized, keeping only the remote copies that still exist, the undo says how many lost one, and the next sync creates them there again; a competition whose deletion the sync left alone (a past or paired event, or one this app did not create) comes back with its link; a unit whose Garmin link alone changed since, through the removal or the automatic send after a Garmin refresh (#4456), comes back with the copy Garmin holds now, and the undo waits while a Garmin refresh is queued or running; any other change since still refuses the undo.
A sync's receipt also counts how many of its deletions come from MCP deletes and names those MCP turns, and its push names that count and how many turns.
Its changes, approvals, syncs, a reached limit and a refused other address are announced by push, whatever the notification switches say; the MCP card warns while no device receives push.
Each call checks the access and its client address again under the write lock.

Use "Schreibend" only when all of these hold: the client runs from an image pinned by digest without automatic updates; it has a fixed IP (on Unraid give a macvlan container a fixed IPv4 and, when Pacecraft runs on the same host, enable "Host access to custom networks"); it has no Docker socket and no host mounts; its egress is limited to the app and Anthropic; and the Claude account uses two-factor login. Text from providers, calendars and food databases can steer a client, and a writing access widens what such text can cause; the limits, the pushes and the undo are the controls. A scheduled client run (a morning check-in or session analysis) uses a "Lesend" access only; the server cannot tell a scheduled call from another, so this is a rule for your routines.

**Result size.** Each tool result stays under about 20,000 tokens (60,000 characters), below Claude Code's default `MAX_MCP_OUTPUT_TOKENS` of 25,000, so a locked-down session never needs `Read` for a spilled result. Activity streams are left out by default, the entries of a nutrition range first when the range would pass the limit, so a range of up to 31 days gives every day's totals in one result (#4558), and a larger part only when a result would pass the limit; a result names each left-out part in `mcp_paging`, and the same tool with `section` (and `page` for a list) reads it.

**Limits and logs.** 120 requests per minute per credential; 10 failed authentications per 15 minutes per address. During a restore `/mcp` answers 503. Each request is logged with credential id, method, tool, outcome and duration, never with arguments, results or the token.

### Coaching from the phone

The phone reaches Pacecraft through a Claude Code session that runs on a machine in the private network and is opened from the Claude phone app with Claude Code Remote Control. The machine must stay on; when it sleeps, loses the network or the session ends, phone coaching stops until the session is restarted. Cloud sessions (claude.ai/code in Anthropic's cloud) and the phone app's connectors cannot reach the private network and are not supported; Remote Control is the supported phone path. Use a "Lesend" credential for the phone, or "Schreibend" only in a client that meets the conditions above.

**Preferred: its own container.** The container is the security boundary; deny rules in Claude Code settings are not. `docs/examples/coach-container/` holds a `Dockerfile`, a `compose.yaml` and the locked-down coaching folder (only the `pacecraft` MCP server; `Agent`, `Bash`, `Edit`, `Glob`, `Grep`, `NotebookEdit`, `PowerShell`, `Read`, `WebFetch`, `WebSearch` and `Write` denied, plus a deny on the token path). Nothing is built or published by CI; build it locally from the repository root:

1. Set `PACECRAFT_URL` in `compose.yaml` to the app's base URL, then build with the Claude Code version you use: `docker compose -f docs/examples/coach-container/compose.yaml build --build-arg CLAUDE_CODE_VERSION=<version>`.
2. One-time login with claude.ai (a `claude setup-token` token cannot open Remote Control sessions): `docker compose -f docs/examples/coach-container/compose.yaml run --rm -it pacecraft-coach` with no further arguments starts Claude Code; run `/login`, then exit.
3. Write the token into the volume from standard input, never as an argument or environment variable: `docker compose -f docs/examples/coach-container/compose.yaml run --rm -T --entrypoint sh pacecraft-coach -c 'umask 077; cat > /home/coach/.claude/pacecraft-mcp-token'`, paste the token, then press Ctrl+D.
4. Confirm Remote Control once interactively (`docker compose -f docs/examples/coach-container/compose.yaml run --rm -it pacecraft-coach remote-control`, answer the y/n question), then start it with `docker compose -f docs/examples/coach-container/compose.yaml up -d`.
5. Add the container's address to `MCP_ALLOWED_NETWORKS`. Restricting its egress to the app and Anthropic needs a dedicated Docker network with `DOCKER-USER` firewall rules; without that, egress is open and the container boundary, the tool lockdown and the server's checks remain the controls.

The only mount is the volume for the Claude Code login and the token; the container runs as a non-root user with a read-only root filesystem, no capabilities and `no-new-privileges`. **Unverified until a live test:** whether Remote Control needs a terminal in the container (then uncomment `tty` and `stdin_open`), whether it keeps running unattended after the one-time confirmation, whether it reconnects after a restart without a new `/login`, and whether the permission rules and the `${PACECRAFT_URL}` expansion behave as written with the pinned Claude Code version. Remote Control exits after about 10 minutes without network and does not work with `ANTHROPIC_BASE_URL` or `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`; the example sets neither.

**Fallback: a dedicated folder on a VM.** On a VM that also hosts development work, create a separate user (for example `sudo useradd -m pacecraft-coach`) and log in to Claude Code as that user, so other users' sessions cannot read its token. Copy the example's `coach` folder into that user's home, adjust the bridge path, the base URL and `PACECRAFT_MCP_TOKEN_FILE` (or drop it for `~/.pacecraft/mcp-token`), keep the token file at mode 600 outside the folder, and start `claude remote-control` in the folder. Without a separate user, every process of that user, development agents included, can read the token.

#### Unraid: claude-in-container

The Community App `claude-in-container` (`ghcr.io/ganesh35/claude-in-container`, a third-party image) runs Claude Code as `--user 99:100` with `--cap-drop ALL` and `no-new-privileges`, no Docker socket, one bind mount `/data` and `HOME=/data/.home`; its `start.sh` starts `claude --remote-control` in the tmux session `main` with `/data` as working directory, after a one-time subscription `/login` in that session. Facts below come from the image's public `Dockerfile`, `start.sh` and Unraid template; anything else is marked unverified. Use a "Lesend" credential with this image.

1. Pin the image: the template pulls `:latest`; set the repository to the version tag with its digest from the package page, for example `ghcr.io/ganesh35/claude-in-container:2.1.332@sha256:<digest>`, and change it on purpose for an update.
2. Network: the template uses `bridge`; set `br0` with a fixed IP and put only that address as a `/32` in `MCP_ALLOWED_NETWORKS` of the Pacecraft container.
3. Token: write it as user 99 from standard input, `docker exec -i -u 99:100 claude-in-container sh -c 'umask 077; mkdir -p /data/.home/.pacecraft && cat > /data/.home/.pacecraft/mcp-token'`, paste, Ctrl+D. The file is mode 600, owned by 99, in a 700 directory, and is the bridge's default path. On Unraid, uid 99 (`nobody`) is shared by most containers and SMB access, so this protects little: do not export this container's appdata share, exclude the token file from appdata backups, and revoke the credential on any doubt.
4. Bridge: the image has `python3`, and the app image does not contain `scripts/`. Download the bridge of your release tag into the container as user 99: `docker exec -u 99:100 claude-in-container python3 -c "import os, urllib.request as u; os.makedirs('/data/pacecraft', exist_ok=True); u.urlretrieve('https://raw.githubusercontent.com/Lukas-Beike/pacecraft/<tag>/scripts/pacecraft_mcp_bridge.py', '/data/pacecraft/pacecraft_mcp_bridge.py')"`. Never put the token in a template variable; the Unraid UI shows them.
5. Register it for every session: the template session and the sessions started from the app run in `/data` and never read `/data/pacecraft/.mcp.json`, so register the server at user scope as user 99: `docker exec -it -u 99:100 claude-in-container claude mcp add --scope user pacecraft -- python3 /data/pacecraft/pacecraft_mcp_bridge.py --url http://<app-ip>:<port>`. Set `REMOTE_CONTROL_MODE=server` (recommended), so sessions are started from the Claude app.
6. Lockdown: `start.sh` passes no extra arguments, so `--strict-mcp-config` cannot be set. Put the example's `permissions` (allow `mcp__pacecraft`, deny the built-in tools and `Read(/data/.home/.pacecraft/**)`) in the user settings `/data/.home/.claude/settings.json`, which cover every session in the container.

Every session in this container can read the token file unless the deny rules hold, and deny rules are no security boundary; keep no other work in this container. **Unverified:** whether the user-scope server and the user settings apply to the template and server-mode sessions as written, and whether the image's later versions keep these facts.
