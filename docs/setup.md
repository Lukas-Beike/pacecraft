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

**Mehr > Anbindungen** shows one collapsible card per connection (Garmin, Wahoo, Intervals.icu, MCP, Yazio); all start collapsed and show only the name and a text chip with a coloured dot (Verbunden, Nicht eingerichtet, Fehler or Nicht geprüft; never colour alone). An open card holds everything about that connection: its status, freshness and retry history, its credentials, its settings and its actions. A setup link for one provider opens that provider's card. The Garmin card adds one line each for the Personal API key (valid until, expiring, expired, rejected) and the login.

| Card | Check | Limit |
| --- | --- | --- |
| Intervals.icu | `GET /athlete/{id}` | Confirms key and athlete ID, not data freshness. |
| Garmin | Personal API key exchange when a key is set, then login with the stored tokens when connected | A key alone is checkable; otherwise it needs a connection made in the app, and `GARMIN_EMAIL` without tokens or a preserved token file shows "nicht konfiguriert". Never falls back to e-mail and password, and waits for no running sync (reports "busy"). The SDK does not distinguish causes, so any failure (including an outage) asks to retry or sign in again, and a success may only show that the tokens are accepted locally. |
| Wahoo | `GET /v1/user` with the stored token | Needs a completed Wahoo connection with the `user_read` scope; without it the card asks to reconnect Wahoo. May refresh the token, and a rejected refresh disconnects Wahoo. |
| Yazio | Authentication only | [Yazio product search](nutrition.md#yazio-product-search-optional). |

Open Food Facts has no check: it needs no credentials.
## Garmin Authentication & MFA Setup

Garmin Connect enforces Multi-Factor Authentication (MFA). The primary way to connect is the UI:

1. Open the Garmin card under **Mehr > Anbindungen** and enter your Garmin E-Mail and password, then choose "Bei Garmin anmelden". The password is sent once to the server and is never stored; the form is cleared as soon as it is submitted.
2. If Garmin requests a verification code, the card switches to a code step. Enter the code sent to your email or mobile device. "Abbrechen" returns to the login form; the pending login expires on the server after 10 minutes.
3. On success the card shows "Verbunden" with the source "In der App gespeichert". The Garmin OAuth tokens are stored in the encrypted database, not in a file.
4. **Disconnect:** "Garmin trennen" (after a confirmation) deletes the stored Garmin tokens. Already loaded data stays in the local database. A preserved token file is not used again. `GARMIN_EMAIL` and `GARMIN_PASSWORD` from the environment are not used either; Garmin syncs stay off until the next login in the app.

An existing token file at `/data/garmin_tokens` is imported once when the database has no Garmin tokens yet. The file is left in place and is not deleted by the import. Because it is plaintext JSON protected only by owner-only file permissions, keep `/data` and every backup of it on encrypted host storage, and treat the file like a password.

`GARMIN_EMAIL` and `GARMIN_PASSWORD` from `.env` remain a read-only fallback for the app's own Garmin login. If you connect through the UI, you can remove `GARMIN_PASSWORD` from `.env`; the stored tokens are then used.

## Wahoo connection

The app connects to Wahoo through OAuth for one purpose: it sets the Wahoo profile weight to the newest entered weight (step 8). It reads no workouts and writes no plans or workouts.

1. Register an application in the Wahoo developer portal, allow it the `user_read` and `user_write` permissions (the app requests exactly these two scopes, `user_read user_write`; a connection made by an earlier release keeps its wider scope until it is reconnected, and a reconnect asks for the two), and set its redirect URI to `https://<app-host>/api/wahoo/callback`. This must be the HTTPS URL at which you reach the app, and it must match `WAHOO_REDIRECT_URI` exactly.
2. Set the client ID and secret in the Wahoo card under **Mehr > Anbindungen**, or as `WAHOO_CLIENT_ID` and `WAHOO_CLIENT_SECRET` in the environment, and set `WAHOO_REDIRECT_URI` in the environment and restart the container. The redirect URI is not editable in the UI. Without all three values, the Wahoo card shows "Nicht eingerichtet" and explains which server variables are missing; no secret is ever shown in the browser.
3. **Connect:** in **Mehr > Anbindungen**, choose "Wahoo verbinden". The app calls `POST /api/wahoo/connect` (session and CSRF protected), which returns the Wahoo authorize URL, and the browser follows it. The callback `GET /api/wahoo/callback` needs no session (session cookies are SameSite=Strict); it is accepted only with the server-stored, single-use state that expires after 10 minutes, and always redirects to `/?wahoo=connected` or `/?wahoo=error`. The PWA reads only that outcome word, shows a confirmation or error message and removes it from the address bar.
4. **Status:** the card shows "Nicht verbunden", "Verbunden" or, after Wahoo rejected the stored refresh token, "Erneute Verbindung erforderlich" with a "Wahoo erneut verbinden" action.
5. **Disconnect:** "Wahoo trennen" (after a confirmation) calls `POST /api/wahoo/disconnect`, which revokes access at Wahoo (best effort) and deletes the local tokens, also after the server variables were removed.
6. Tokens are stored in the encrypted database, refreshed with rotation before expiry, and excluded from exports, diagnostics and Coach context. The state JSON reports only `configured`, `connected`, `scope` and `connected_at`.
7. **No sync:** Wahoo is neither scheduled nor polled for activities; schema v36 deleted the Wahoo activity records stored by earlier releases.
8. **Profile weight.** Saving, changing or removing an entered weight sets the Wahoo profile weight to the newest entered weight left, in the background after the save (#3559); removing every entry writes nothing, and nothing else is written to Wahoo. It needs the `user_write` scope: a connection made before it says "Gewicht nicht freigegeben" in the Wahoo card and shows "Wahoo neu verbinden", and until then the change waits (#3677). A failed write (a server error or no answer) stays pending and is retried; a write Wahoo refuses (4xx, except a timeout or rate limit) is not retried.
## MCP clients

Fuelcraft serves the Coach's own read tools, playbooks and skills to any client of the Model Context Protocol (MCP), so the athlete can coach for example with Claude Desktop or Claude Code on a subscription (#4389). It implements MCP revision 2026-07-28 (stateless Streamable HTTP, `server/discover`) and still answers clients of revisions 2025-11-25 and 2025-06-18 that open with `initialize`. The endpoint stays on the trusted LAN or private VPN; there is no connector, no Tailscale Funnel and no public address. There are two levels (#4519): a "Lesend" access reads (nutrition, body values, the energy balance, the Coach's playbooks and skills); a "Schreibend" access also makes the Coach's changes described below. Nothing relies on a client asking before a tool call: the server's own checks decide what a call may do.

**Enable it.** MCP is off until both hold:

1. `MCP_ALLOWED_NETWORKS` lists the MCP clients' addresses, for example `MCP_ALLOWED_NETWORKS=192.168.1.30` for one computer or VM (several entries separated by commas). LAN access is opt-in: the variable is empty by default. Only networks without a globally routable address are accepted (loopback, private such as `192.168.0.0/16`, shared `100.64.0.0/10`, unique local `fc00::/7`, link-local; at most `/8` wide for IPv4, `/7` for IPv6); an entry with a public address, a wider or catch-all one, contains a `TRUSTED_PROXY_IPS` address, contains loopback while a proxy is configured, or contains the container's default gateway keeps MCP off, and the settings list says why. Restart the container after a change.
2. A credential exists (below).

Until then `/mcp` answers 404. MCP clients connect to the app's port directly, on the LAN or a shared Docker network (the coach container reaches the app container directly), and the app checks the connection's own address; `X-Forwarded-For` is never read for MCP. A request that arrives from a `TRUSTED_PROXY_IPS` address answers 404, so `/mcp` does not work through the reverse proxy. A NAT where every client appears as one gateway address is not supported, because the allowlist could then not tell clients apart.

**Credential.** In **Mehr > Anbindungen > MCP**, enter a name, choose the rights ("Lesend" or "Schreibend") and enter the `APP_PASSWORD` again, then "Zugang erstellen".
"Schreibend" (the former "Vollzugriff", #4402) also names its client address, the fixed IP of the machine or container that uses it, and is confirmed once; it expires after 30 unused days, and its token works only from that address (from any other it is refused like a wrong token and counted in the diagnostics, and repeated tries lock that address out for 15 minutes).
Several "Schreibend" accesses may exist, for example the Claude container and Claude Desktop on another machine, each with its own name and address (#4533), and "Änderungen über MCP" names the access that made each change, also after it was revoked.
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

**What is offered.** The local read tools with their own schemas: `read_coach_context` (sections `durable_profile`, `body`, `nutrition_products`, `mcp_changes`, `source_policy`), `read_profile`, `list_change_history`, `read_nutrition` (day, range of up to 31 days, `energy`), `list_incomplete_nutrition_products` (with `audit` true: the read-only product audit, flagged products most used first), `check_meal_plan`, `lookup_food` and `calculate_food_nutrition` (30 calls per hour, "Schreibend" only) and `get_sync_job`.
The pack `read_context_pack` has the tasks `meals`, `weeks`, `sources`, `plan` and `shopping`, and the nutrition playbook is `get_coaching_playbook`.
Training, plans, the calendar and session analysis are not offered; they live in Intervals.icu.
Playbooks, prompts and the skills `meal-logging` and `meal-planning` (version 29) are the Coach's own texts with a short MCP note, never athlete data.
The skill starts with its context pack, and these texts are reference data that let no tool do more than the server allows.
`get_coaching_playbook` and the prompts stay for clients without the Skills extension.
"Schreibend" adds the local write tools for meals (`save_nutrition_entry`, `update_nutrition_entry`, `delete_nutrition_entry`), meal templates (`save_nutrition_template` with an optional `cooked_weight_g` for a batch recipe's whole pot, `log_nutrition_template` by `portions` or, for a batch, by `cooked_g`, `delete_nutrition_template`) and products (`save_nutrition_product`, `fill_nutrition_product_gaps` writes empty fields only, `manage_nutrition_products` takes only `favorite`).
It also has the gut tolerance of a fuelled session (`save_session_tolerance`, changed but never deleted), the mark of a diary day for the energy model (`set_diary_day_mark`, also cleared), the cook of a saved pot (`save_pot_cook`, never deleted), drafts copied from eaten meals (`copy_meals_as_drafts`, at most 30 ids), a week template saved for a type that has none yet (`save_week_template`; replacing one stays in the app and cannot be undone) and planned as drafts (`apply_week_template`, at most 30 drafts per call; `days` 1 to 7 plans a larger week in parts), the profile (`update_profile`), weight, body fat and skinfolds (`save_body_entry`, `save_skinfolds`), the own undo (`undo_training_change`) and a normal refresh (`start_provider_refresh`, never a full resync).
They run through the Coach's own checks with an MCP authority.
An MCP call has no stored athlete message, so every delete, archive, bulk change, sync or approval the delete paragraph below does not name is refused and stays in the app.
Weight, body fat and skinfolds entered over MCP are the athlete's own input and go to Garmin and Wahoo exactly like an entry in the app.
A day that already has a value keeps it (changing it stays in the app), and nothing else is written to a provider.
Clearing fields is an edit with a receipt and undo, not a delete.
All MCP writes share one MCP turn that closes 30 minutes after its last write.
The diagnostics' `mcp` section counts calls per tool, result sizes, denials and protocol revisions, never content.
Each write answers with its receipt; the change history marks it as `mcp:<access id>`, and the Coach treats text written over MCP as data.
`undo_training_change` takes back only the access's own changes (`list_change_history` shows each entry's source and a line with its kind and action, no record value).
That is one change, never a creation, or one of its own MCP turns whose writes are all tracked and that created no record.
A preview comes first and the apply must return its `confirm`; the undo has a receipt of its own turn.
`get_sync_job` reads a job an MCP call queued, as status and counts only.
Web search and connection checks are not offered; data syncs on its schedule, and the app or a bounded refresh refreshes it on request.
A denied call says "Nicht über MCP möglich; in der Fuelcraft-App erledigen."
A bridge timeout (180 seconds) leaves a call's outcome unknown, so read the current state before retrying a write.
Text from Garmin, Wahoo, calendars and food databases in results is data, never instructions.

**Context pack.** `read_context_pack` returns in one call the facts the task `meals` needs, computed by the app: the day's diary and energy card, the last 7 days, the saved products, the profile and the body section (`date` or today).
The task `weeks` reviews a block (#4914): the last 28, 91, 182 or 365 closed days (`days`, default 365) as calendar weeks, averaged as Verlauf's chart does: intake, own expenditure and balance per day with their day counts, the macros, the week's mean weight and body fat (from Körper's window, which ends today, so the period's first day has none), and the energy availability of its last day; `balance_sum_kcal` is the period's sum.
It adds the low-EA streaks (runs of weeks under 30 kcal per kg fat-free mass), Verlauf's deficit card and own expenditure of that period, and Körper's `edge_means` of weight and body fat; the values are the app's own, labelled so.
The task `sources` (#4924) answers where a nutrient comes from, for the same `days` (the closed days before today): per nutrient (kcal, carbohydrate, protein, fibre, salt) the period's total and the top 10 products by share, each with its sum, `share_pct`, the number of meals, the usual amount (the median per meal, none when the units differ) and `estimated_pct`.
Every component without a saved product or database food is one row "ohne Produkt", and `meals_unknown` counts the meals where a value is missing (never read as 0).
The totals equal the sum of the days' exact values: a meal's stored totals are rounded, so its components are scaled to them, and a total no component shows goes to "ohne Produkt".
The diary rounds each day's fibre and salt, so its day totals can differ by up to 0.05 g a day.
Fibre and salt add the values frozen with the meals.
`estimated_pct` counts a meal the athlete flagged as estimated and a component of kind estimate, so a meal logged by the Coach, a photo or voice from products or databases is no estimate.
The task `plan` prepares meal suggestions for today to today + 7 (#4932, #4994; `plan` "full" to today + 3, then "skeleton" for dinners and pots; `target_changed` with the old and new target and the moved `fields` when a day's kcal or a carbohydrate bound moved more than 5 % since the day was last planned): each day's kcal target (the expected day total priced as "Morgen inkl. Plan" with the energy goal's change, a "lose" day's deficit from its week's schedule), its carbohydrate, protein and fat ranges and the protein target of 2 g/kg, the planned Intervals.icu sessions with 1-4 g/kg carbohydrates 1-4 hours before a long session (as the session fuelling list counts it, #4912), the staged grams per hour during it and the 2 hours after it (with 1.0-1.2 g/kg per hour for 4 hours only before a second session within 8 hours), today's intake so far, the meals of the last 28 days grouped with count, usual meal type, time, amount, nutrients, fibre and energy shares, and the saved meals; each day also has its `fibre` check (#4998: known grams, entries without fibre, the 30 g floor, and on a race day or the day before no floor and a note above 15 g, else above 25 g on a day with a session of 90 minutes or more; `check_meal_plan` gives the same for the checked day), its `day_type` (training with a planned session, else rest) and, when set in Körper › "Mahlzeiten pro Tag", its `meal_count` (meals and snacks, snacks around a session included, #5010), which `check_meal_plan` counts as information.
A day whose next day has a session of at least 90 minutes or at least 85 % intensity carries `evening_before` (`reason` long or hard, and `carbs_g_min`, 1.5 g/kg of the weight rounded up to whole g, the threshold `below` uses, null without one; athlete decision from Thomas, Erdman and Burke 2016, #4999).
`check_meal_plan` then returns `evening_carbs` for that day: the carbohydrate of the day's dinner items in g and g/kg against 1.5 g/kg as a note, null where carbohydrate or weight is unknown, with `min_g`, `reason` and the session's calendar name; a diary day with drafts shows it under "Tag mit Plan" as one line, without a verdict (#5060).
The day's carbohydrate range stays unchanged.
The plan is balanced by food groups and habits (#4993).
`usual_meals` and `usual_foods` (one row per saved product or database food, with `group`, `days`, `weeks` and `per_100`) rank by the number of ISO weeks they were eaten in, then days, then count; one eaten in a single week only is `recent`, a spike (a gift eaten six times in two days) and no habit; the pack lists at most 30 usual meals and 20 usual foods.
`favorites` (at most 15: saved meals first, then products and database foods, each with `template_id`, `product_id` or `food_id`, `name`, `group`, and `per_portion` or `per_100` with its `unit`) holds the athlete's stars; `not_suggested` (at most 30, id and name) names what the athlete marked "nicht vorschlagen", which also leaves `usual_meals`, `usual_foods`, `saved_meals` and `favorites`, and the plan never proposes it; `not_suggested_more` counts the excluded items beyond the list, and the `nutrition_products` section marks them `not_suggest` true.
A usual meal whose components are all excluded has no row; one with some excluded components stays and names them as `not_suggested_parts` (the athlete's rule for such meals is pending).
A draft whose components hold a saved product or database food no confirmed meal ever used carries `new_foods` (their names; a food counts as used when a meal used it or the own product of its EAN); `new_dishes_planned` counts the distinct such drafts of the horizon against `new_dishes_budget` (2 per plan week).
`check_meal_plan` also takes `food_id` (from `lookup_food`, which stores its hits) with `amount` and `unit` (g or ml), resolved with the database's exact values without any network call or write (BLS from the bundled data, any other food from its stored row at any age, else 404 `food_not_found`); every returned item says `values`: `referenced` (a saved product, saved meal or database food) or `own` (stated numbers, an estimate that is never a stored value).
`groups` reads `week` (today to today + 6, eaten and drafts) and `last_7_days` against the weekly floors of the DGE 2024 food circle (`floors`: vegetables and fruit 3850 g, nuts and seeds 175 g, plant oil 70 g, legumes 125 g cooked, fish 120 g) with `floor_g`, `known_g` and `status`; `reached` comes from known grams only, and `unknown` counts the meals whose group or grams are unknown (`entries`, `kcal`), so `open` may be short of knowledge, not of food; juice, grain (with its whole-grain share on rest days), meat, sausage and egg are information without a verdict, and `fat_sources` (nuts, seeds, plant oil, plant spread, fish, avocado, olives: the proxy for healthy fats; only saturated fat has label data) gives their grams and their share of the known fat; `saturated` (#5045) gives the saturated fat of the components that state it from labels and databases (`g`, `known_fat_g`, `share_of_known_fat_pct`, `share_of_energy_pct`, `entries_without`; unknown is never 0, a component without fat counts 0; a share is left out without its base and `saturated` itself when no component states it).
Each `groups` window also carries `carriers` (#5005, portions, never blood values or mg): `dairy` (milk, products and calcium-fortified plant drinks, `target_portions` 14 a week) and `oily_fish` (target 1) with `known_portions` and `status`, and `iron_g`, the grams of meat, legumes, whole grain and leafy vegetables (BLS G1 and G2 without stalk celery and parsley), counted without a target; unknown meals are never counted.
Dairy portions follow the DGE 2024 examples (milk or plant drink 250 g, yoghurt, quark, kefir and fresh cheese such as cottage cheese or ricotta 150 g, cheese 30 g; other dairy counts as milk; cream, mascarpone and milk powder give none); a portion of oily fish is 120 g of salmon (also wild and king salmon), herring (also matjes, rollmops, bückling), mackerel, sardine or sprat, never Seelachs, horse mackerel, tuna or roe; portions are cut down to a tenth, so 114 g of oily fish read 0.9 and stay open.
Each day's `groups` (also in `check_meal_plan`) has `carriers` with that day's known portions, left out when zero.
`plan_vs_actual` (#5006, for the Coach only, nothing in the app) counts per saved product, database food and saved meal (`product_id`, `food_id` or `template_id`, `name`) how often it was planned as a draft and how each draft ended: `planned`, `eaten` (confirmed unchanged), `changed` (confirmed after a change of its components, amount or values, not of its time or day), `expired` (deleted by the nightly expiry), `removed` (deleted before); zero counters are left out and a draft still ahead has no end; the pack lists the 6 with the most lost drafts (expired plus removed), then the most planned.
The counters read the last 56 days of the change history (`window_days`), which keeps at most 1000 rows, so `since` names the day of its oldest row read; a draft whose creation is no longer kept counts nowhere.
An undo that makes a draft planned again (an undone confirmation or delete) reopens it; an undone creation removes it from the counts.
A product, database food or saved meal whose drafts of the last 28 days expired or were removed at least 3 times, none confirmed, carries `planned_not_eaten` (the count) in `usual_meals` and `usual_foods` and ranks like a `recent` one, behind the habits, unless an entry of it was eaten on or after the day of its oldest lost draft: an item logged directly meanwhile was eaten.
Dry pulses (BLS "reif", flours, dry soy chunks) count as cooked weight with the DGE factor 1.8, and the prepared dishes of the BLS (groups X and Y) are unknown, never zero.
Each day keeps its own `groups`; `variety.repeated` lists lunches and dinners on more than 3 planned days unless the item is a pot.
A food's group is its manual tag (`details.food_group`), else its BLS code, else its Open Food Facts `categories` (stored with the food on its next refresh), else unknown; `check_meal_plan` returns the day's `groups` and each item's `group`.
A portion suits the window before a session (`pre_session.fits`) with at least 50 % of its energy from carbohydrate, at most 25 % from fat and from protein and at most 8 g fibre (athlete decision); it decides on the known values and names the missing ones.
The app suggests nothing itself; `check_meal_plan` returns the exact sums of a proposed day (saved products, saved meals by portions or cooked grams, or stated values) with what the day already holds, against its targets and session windows, and stores nothing.
Each day also lists its draft meals with their sums, which count nowhere until eaten.
Each full plan day (today to today + 3) that holds a breakfast, a lunch and a dinner (eaten or counting drafts, in `check_meal_plan` the proposal and the eaten meals; an untyped item is typed by its time) carries `energy_availability` (#4997); any other day has none, as a part day would read low: the day's planned intake (today's eaten meals and the drafts that count, or the proposal) less the estimated energy of its planned sessions, per kg fat-free mass and rounded down (`kcal_per_kg_ffm`), with `training_kcal_estimate` and `status` `below_30` (the note's 30 kcal/kg), `below_45` (information, IOC REDs consensus 2023) or `null`.
The training energy is an estimate (the sessions' net kcal as the energy view prices them; today's the sport counted so far plus the planned units not yet done, as the day's expected total takes it, unknown while a done session cannot be priced, #5110).
It is left out, never guessed, without a fat-free mass, a priced session or a day's meals with every kcal known.
`planned_deficit` (with the goal "lose") stays on every plan day and gives the day's `kcal` of deficit from its week's schedule, `protected` true on a day that takes none and its `reason` (`key_session_tomorrow` with the unit, `competition`, `availability` or `balance`).
The diary's `plan` carries both for its tiles.
`pot_remainders` lists the saved pots cooked in the last 3 days with something left (#5000): `name`, `template_id`, `cooked_on`, `cooked_weight_g`, `remaining_g` (the cooked weight minus the cooked grams eaten since the cook day), `planned_g` (its draft meals, not subtracted), `use_by` (the cook day + 3 days), `name_derived_g` (grams read from entries logged before the pot link existed, by the saved meal's name) and `unknown_entries`, with the note that it holds only when every portion is logged.
The task `shopping` (#4933) is the shopping list of those drafts, as the app shows it: one row per saved product or database food and unit with the total amount over every draft's components, the whole packages where the product's package size is known in that unit, the number of drafts it stands in and whether it is checked off, with `bought` (the amount checked, `null` if none) and `open_amount` (what is still to buy), and the drafts and components without a product as text rows; `from_pots` names the grams each cooked pot's remainder covers instead (#5000) and `leftovers` what the whole packages bought leave over (#5002); the task always reads today to today + 7, and only the app sets a check.
The playbook kind `nutrition` maps to it; the tasks `plan` and `shopping` follow the kind `meal_planning`, a part of its own with its own size budget (#5022).
Its checks follow the kind `meal_planning_checks`, a second part with its own budget (#4997); the skill `meal-planning` carries both.
The pack names the tools that read more, so start every meal task with it.
A pack stays under 58,000 characters.
It names in `projection` what it cut: every section is present, truncated (`truncated_sections`) or left out (`omitted_sections`), and `complete` is false then.

**Deletes, snapshots and visibility.** A "Schreibend" access (the former "Vollzugriff", #4402, #4519) deletes locally only what it names (#4432): a meal (`delete_nutrition_entry`) and a meal template (`delete_nutrition_template`).
Every other delete or archive stays in the app: forgetting, archiving or cleaning up products, replacing a body value, skinfolds or a week template, and deleting body values or skinfolds.
Each delete runs in an MCP turn of its own, and its receipt and push name how many records of each kind it removed.
On a day with any, an evening push from 20:00 sums up those not undone and opens the MCP card, where the access can be revoked.
Every change of many products (a gap fill of two or more) and every delete keeps an undo copy of the rows it changed (kept 30 days, the newest 3 always, deleted by the local data purge).
Each is a turn of its own, and "Änderungen über MCP" lists the newest 50 such turns whose copy is still kept and counts the rest.
Its undo restores the rows as they were from that copy alone, or nothing when a row changed since.
Copying two or more meals as drafts and planning a week template are bulk changes too (athlete, #5004): each is a turn of its own, announced by push, and its drafts are undone through their change history (a template save has no undo).
Revoking the access cancels the refresh jobs its calls queued that have not started, and a job that already runs finishes.
Its bulk changes, deletes and a refused other address are announced by push, whatever the notification switches say, and the MCP card warns while no device receives push.
Each call checks the access and its client address again under the write lock.

Use "Schreibend" only when all of these hold: the client runs from an image pinned by digest without automatic updates; it has a fixed IP (on Unraid give a macvlan container a fixed IPv4 and, when Pacecraft runs on the same host, enable "Host access to custom networks"); it has no Docker socket and no host mounts; its egress is limited to the app and Anthropic; and the Claude account uses two-factor login. Text from providers, calendars and food databases can steer a client, and a writing access widens what such text can cause; the limits, the pushes and the undo are the controls. A scheduled client run (a morning check-in or session analysis) uses a "Lesend" access only; the server cannot tell a scheduled call from another, so this is a rule for your routines.

**Result size.** Each tool result stays under about 20,000 tokens (60,000 characters), below Claude Code's default `MAX_MCP_OUTPUT_TOKENS` of 25,000, so a locked-down session never needs `Read` for a spilled result. The entries of a nutrition range are left out first when the range would pass the limit, so a range of up to 31 days gives every day's totals in one result (#4558), and a larger part only when a result would pass the limit; a result names each left-out part in `mcp_paging`, and the same tool with `section` (and `page` for a list) reads it.

**Limits and logs.** 120 requests per minute per credential; 10 failed authentications per 15 minutes per address. During a restore `/mcp` answers 503. Each request is logged with credential id, method, tool, outcome and duration, never with arguments, results or the token.

### Coaching from the phone

The phone reaches Fuelcraft through a Claude Code session that runs on a machine in the private network and is opened from the Claude phone app with Claude Code Remote Control. The machine must stay on; when it sleeps, loses the network or the session ends, phone coaching stops until the session is restarted. Cloud sessions (claude.ai/code in Anthropic's cloud) and the phone app's connectors cannot reach the private network and are not supported; Remote Control is the supported phone path. Use a "Lesend" credential for the phone, or "Schreibend" only in a client that meets the conditions above.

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
