# View catalogue

Every route of the PWA's hash router, with the panel it shows and its view
contract, plus the state texts and the
confirmation texts the views show. Everything between the markers is generated
by `node tests/navigation-state.test.cjs --write`; a test per section fails when
it is out of date. An unknown route opens the default route.

## Views

The router's tables in `public/navigation.js` (`NAV_ROUTES`,
the segment lists and `ROUTE_ALIASES`) give the routes. `NAV_VIEWS` holds one
descriptor per route, for documentation only: `Loads` are the API reads the
view relies on, the areas of the start load (profile, body) included.
`Actions` the German labels
of its main controls as rendered, and `States` the states it can show
(`loading`, `empty`, `error`, `notConfigured`, `offline`). A test fails when a
route has no descriptor, a descriptor names no route, or a read path or control
label appears in none of the public sources.

<!-- BEGIN GENERATED VIEWS -->
Default route: `#nutrition/diary`.

| Route | Panel | Loads | Actions | States |
| --- | --- | --- | --- | --- |
| `#more` | `profilePanel` | `/api/logs?limit=250`, `/api/profile` | Profil speichern | empty, offline |
| `#more/app` | `settingsPanel` | `/api/logs?limit=250`, `/api/push` | System, Hell, Dunkel, Benachrichtigungen aktivieren | loading, offline |
| `#more/connections` | `settingsPanel` | `/api/logs?limit=250`, `/api/providers/connections`, `/api/nutrition/yazio/status` | Verbindung prüfen, Mit Garmin anmelden, Garmin trennen, Wahoo verbinden, Garmin synchronisieren, Speichern, Entfernen | loading, error, notConfigured, offline |
| `#more/operations` | `settingsPanel` | `/api/logs?limit=250` | Logs herunterladen, Daten exportieren, Lokale Daten löschen, Backup herunterladen, Backup wiederherstellen, Diagnose herunterladen, Diagnose löschen, Abmelden | loading, empty, error, offline |
| `#more/profile` | `profilePanel` | `/api/logs?limit=250`, `/api/profile` | Profil speichern | empty, offline |
| `#nutrition` | `nutritionPanel` | `/api/nutrition/day`, `/api/nutrition/frequent`, `/api/nutrition/plan/groups`, `/api/body/energy` | Ernährung aktualisieren, Vorheriger Tag, Nächster Tag, Heute, Mahlzeit bearbeiten, Mahlzeit löschen, Einheit ändern, Als geschätzt markieren, Markierung entfernen, Als Mahlzeit speichern, Rückgängig, Erneut laden | loading, empty, error, offline |
| `#nutrition/body` | `nutritionPanel` | `/api/body/history`, `/api/body/skinfolds`, `/api/body/energy` | Ernährung aktualisieren, 4 Wochen, 3 Monate, 6 Monate, 12 Monate, Gewicht eintragen, Körperfett eintragen, Prozent, Hautfalten, Speichern, Löschen, Abbrechen | loading, empty, error, offline |
| `#nutrition/diary` | `nutritionPanel` | `/api/nutrition/day`, `/api/nutrition/frequent`, `/api/nutrition/plan/groups`, `/api/body/energy` | Ernährung aktualisieren, Vorheriger Tag, Nächster Tag, Heute, Mahlzeit bearbeiten, Mahlzeit löschen, Einheit ändern, Als geschätzt markieren, Markierung entfernen, Als Mahlzeit speichern, Rückgängig, Erneut laden | loading, empty, error, offline |
| `#nutrition/fuelling` | `nutritionPanel` | `/api/nutrition/race-week`, `/api/nutrition/session-fuelling` | Ernährung aktualisieren, Verpflegungsplan bearbeiten, Speichern, Eintragen, Magen-Eintrag ändern | loading, empty, error, offline |
| `#nutrition/products` | `nutritionPanel` | `/api/nutrition/products?scope=all`, `/api/nutrition/products/refresh-all` | Barcode scannen, Produkt manuell erfassen, Suchen, Online suchen, Alle aktualisieren, Aufräumen | loading, empty, error, offline |
| `#nutrition/week` | `nutritionPanel` | `/api/nutrition/week` | Ernährung aktualisieren, 4 Wochen, 3 Monate, 6 Monate, 12 Monate, Tageswerte anzeigen | loading, empty, error, offline |

Mehr segments: `profile`, `connections`, `app`, `operations`.

Former routes that open another view:

- `#more/appearance` opens `#more/app`
- `#more/coach` opens `#more/connections`
- `#more/profile/ride` opens `#more/profile`
- `#more/profile/run` opens `#more/profile`
<!-- END GENERATED VIEWS -->

## State texts

Every call of the state helpers of `public/components.js` (`createEmptyState`,
`createLoadingState`, `createErrorState` with its fixed heading and retry
button, `markValueMissing`) and every paragraph drawn with an empty-state class
(`h(.empty)`, `h(.context-empty)`) with its text arguments, per file and
function. A text that is not a literal is listed as `(computed)` with its
expression. Other inline status lines are not listed.

<!-- BEGIN GENERATED STATES -->
### `public/body-charts.js`

| Function | Helper | Text | Detail |
| --- | --- | --- | --- |
| `analysisChart` | `h(.empty)` | Ein einzelner Messwert zeigt noch keinen Verlauf; mindestens zwei datierte Werte sind erforderlich. |  |
| `renderBodyAnalysis` | `h(.empty)` | Noch keine Körper-Historie verfügbar. |  |

### `public/energy.js`

| Function | Helper | Text | Detail |
| --- | --- | --- | --- |
| `energyPending` | `h(.empty)` | Tag liegt in der Zukunft |  |
| `energyPending` | `createLoadingState` | Energieverbrauch wird geladen… |  |
| `energyPending` | `h(.empty)` | Energieverbrauch konnte nicht geladen werden. |  |

### `public/nutrition.js`

| Function | Helper | Text | Detail |
| --- | --- | --- | --- |
| `nutritionTotalValue` | `markValueMissing` | nicht erfasst |  |
| `nutritionStatTile` | `markValueMissing` | nicht erfasst |  |
| `nutritionBalanceCard` | `markValueMissing` | nicht erfasst |  |
<!-- END GENERATED STATES -->

## Terms

One word per thing (athlete decision, #3933). `tests/copy-labels.test.cjs`
fails when the client source holds a word on the right.

| Thing | Term | Not |
| --- | --- | --- |
| Heart rate | Herzfrequenz, Herzfrequenzzonen | Puls, HF, Pulszonen, HF-Zonen |
| Cadence | Trittfrequenz (bike), Schrittfrequenz (run) | Kadenz |
| Speed | Geschwindigkeit | Tempo (Pace stays for pace sports) |
| Power zones | Leistungszonen | Power-Zonen |
| Local training load (TSS) | Belastung | Trainingsbelastung |
| Garmin's training load | Garmin-Belastung, akute Garmin-Belastung | Belastung (for Garmin's value), Trainingsbelastung, akute Belastung |
| Garmin training effect and load focus | Trainingseffekt, Belastungsfokus | Training Effect, Load-Focus |
| Elevation gain | Höhenmeter | Anstieg |
| Threshold heart rate | LSHF (Laktatschwellen-Herzfrequenz) | Schwellenpuls, LTHR |
| Resting heart rate | Ruhepuls (athlete decision 2026-12-06, #4725; was Ruheherzfrequenz) | Ruheherzfrequenz |
| Garmin training readiness | Trainingsbereitschaft | Readiness |
| Pace (running, also in server sentences) | Pace | Tempo |
| Garmin key and login | API-Schlüssel, Garmin-Anmeldung | Personal API, SDK-Login |
| Negative number | Minus sign "−" (U+2212) | Hyphen |
| Session-RPE metric | RPE-Belastung, in RPE-Punkten | Session-RPE-Last, Kurzzeitbelastung, Langzeitbelastung, AU |
| Value the athlete entered | Eingetragen | Lokal |
| Strength | Kraft | Krafttraining |
| Profile | Profil, Profil speichern | Athletenkontext |
| Not set up | Nicht eingerichtet (setup), Nicht verbunden (connection), Nicht geprüft (check) | nicht konfiguriert, Nicht gesetzt, Noch nicht getestet |

## Copy deck

Every confirmation the app asks for through `requestConfirmation`, the single
confirmation dialog (also behind `confirmDiscardChanges` and
`confirmDiscardDraft`): title, message and confirm button, with the dialog's
defaults where a call gives none. Computed texts are listed as in the state
texts.

<!-- BEGIN GENERATED COPY -->
| Where | Title | Message | Button |
| --- | --- | --- | --- |
| `public/auth.js` `logout` | Abmelden? | (computed) `` `Du wirst auf diesem Gerät abgemeldet. Deine Daten bleiben verschlüsselt gespeichert.${outboxLossNote()}` `` | Abmelden |
| `public/body-charts.js` `bindBodyFatDialog` | (computed) `` `${name} löschen?` `` | (computed) `` `${name} vom ${dateLabel(day)} wird gelöscht.` `` | Löschen |
| `public/body-charts.js` `bindWeightDialog` | Gewicht löschen? | (computed) `` `Das Gewicht vom ${dateLabel(day)} wird gelöscht.` `` | Löschen |
| `public/diagnostics.js` `undoChangeHistoryEntry` | Änderung zurücknehmen? | (computed) `` `Die Änderung „${change.line \|\| "Änderung"}“ wird zurückgenommen. Anbieter bleiben unverändert.` `` | Zurücknehmen |
| `public/diagnostics.js` `deleteServerLogs` | Server-Logs löschen? | Alle gespeicherten Server-Logs werden gelöscht. | Löschen |
| `public/diagnostics.js` `deleteDiagnostics` | Diagnose löschen? | Alle gespeicherten Diagnosedaten werden gelöscht. | Löschen |
| `public/nutrition-meal-edit.js` `saveNutritionMealEdit` | Mahlzeit löschen? | (computed) `` `Die Mahlzeit „${item.description}“ wird gelöscht, weil keine Zutat übrig ist.` `` | Löschen |
| `public/nutrition-race.js` `deleteNutritionRacePlan` | Verpflegungsplan löschen? | (computed) `` `Der Verpflegungsplan für ${plan.race_name} wird gelöscht.` `` | Löschen |
| `public/nutrition-templates.js` `openNutritionWeekTemplates` | (computed) `` `Vorlage „${kind.name}“ ersetzen?` `` | Sie wird durch die letzten 7 Tage ersetzt. | Ersetzen |
| `public/nutrition.js` `deleteNutritionProduct` | Datenbankeintrag entfernen? | (computed) `` `Der Eintrag „${product.name}“ wird aus der Datenbank entfernt. Eigene Produkte bleiben erhalten.` `` | Entfernen |
| `public/provider-connections.js` `clearProviderCredential` | (computed) `` `${label} entfernen?` `` | Danach gilt wieder der Wert aus der Server-Einstellung, falls dort einer gesetzt ist. | Entfernen |
| `public/provider-connections.js` `disconnectGarmin` | Garmin trennen? | Die in der App gespeicherten Garmin-Tokens werden gelöscht. Bereits geladene Daten bleiben erhalten. | Trennen |
| `public/provider-connections.js` `undoMcpTurn` | Änderungen zurücknehmen? | Alle lokalen Änderungen dieser Operation werden zurückgenommen. | Zurücknehmen |
| `public/provider-connections.js` `revokeMcpCredential` | Zugang widerrufen? | (computed) `` `„${credential.label}“ wird sofort gesperrt.` `` | Widerrufen |
| `public/settings.js` `restoreDatabaseBackup` | Datenbank-Backup wiederherstellen? | Das aktuelle Datenbank-Backup wird vorher gesichert und durch die ausgewählte Datei ersetzt. | Wiederherstellen |
| `public/settings.js` `deletePrivacyData` | Lokale Daten endgültig löschen? | (computed) ` scope ` | Endgültig löschen |
| `public/shared.js` `confirmDiscardDraft` | Änderungen verwerfen? | Deine Eingaben auf dieser Seite gehen verloren. | Verwerfen |
| `public/sync-actions.js` `fullResync` | (computed) ` confirmation.title ` | (computed) ` confirmation.message ` | Neu laden |
| `public/wahoo-connection.js` `disconnectWahoo` | (computed) `` `${label} trennen?` `` | (computed) `` `Der Zugriff wird bei ${label} widerrufen und die lokalen Zugangsdaten werden gelöscht.` `` | Trennen |
<!-- END GENERATED COPY -->
