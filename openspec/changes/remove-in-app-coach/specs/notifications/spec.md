## MODIFIED Requirements

### Requirement: Each event is sent once, lock-screen safe, per-type switchable
The server SHALL send each event key at most once, only to subscribed devices, only for types switched on (all on by default) and only between 07:00 and 22:00 athlete-local time; an event found at night waits. A switched-off type's event is recorded as handled, so switching it on replays nothing; an event that stays current is never announced again. Bodies SHALL carry no names, values, places, provider error text or coaching content, except as the scenarios say.

#### Scenario: Delivery
- **WHEN** a claimed event reaches no device (no answer, 5xx or 429)
- **THEN** it is tried again on the next check; each notification has its own tag, and the network calls run outside the maintenance gate

#### Scenario: Provider problem
- **WHEN** a Garmin, Wahoo or Intervals.icu sign-in expires, or an area fails three refreshes in a row, after the subscription
- **THEN** one "Anbindung braucht Aufmerksamkeit" notification per provider and streak opens `#more/connections`

#### Scenario: Upcoming competition
- **WHEN** a competition is zero to three days away
- **THEN** one "Wettkampf steht bevor" notification per competition and date opens `#plan/season`

#### Scenario: Step test due
- **WHEN** a threshold turns stale (older than eight weeks, the existing staleness hint) after the subscription
- **THEN** one "Stufentest fällig" notification per set of newly stale values opens `#more/profile`; a value already stale at subscription is not announced

#### Scenario: Infection hint
- **WHEN** today's infection hint shows and is unanswered
- **THEN** one notification asks the athlete to confirm how they feel and opens `#plan/overview`

#### Scenario: Morning plan
- **WHEN** today has a planned unit
- **THEN** from 07:00 one "Heute" notification a day lists each non-rest unit of today as "{title} · {duration} · {key target}", a part the unit does not store left out: the key target is the stored heart-rate cap in bpm of a recovery, easy, endurance or long unit, the first repeat block of an interval unit unless its title names it, and none for strength; it opens `#plan/overview`

#### Scenario: New session
- **WHEN** a Garmin or Wahoo session started within two days is stored after the subscription
- **THEN** one "Neue Einheit" notification stands for all sessions new at that check and opens `#plan/overview`

#### Scenario: Morning data
- **WHEN** sleep, HRV or resting heart rate observations dated today are stored
- **THEN** one "Morgenwerte" notification a day opens `#analysis/recovery`

#### Scenario: Check-in reminder
- **WHEN** sleep observations dated today are stored and today has no check-in
- **THEN** from 07:00 one "Check-in" notification a day ("Wie fühlst du dich heute?") opens `#plan/checkin`, which shows the calendar and opens the check-in form for today; none is sent once today has a check-in, and the type has its own switch

#### Scenario: Maintenance due
- **WHEN** active equipment reaches its maintenance interval
- **THEN** one "Wartung fällig" notification per item and last maintenance opens `#more/equipment`

#### Scenario: Personal best
- **WHEN** Analyse › Rekorde shows a record dated on or after the subscription day, while a session stored after the subscription is recent
- **THEN** one "Neue Bestleistung" notification stands for the new records and opens `#analysis/records`

#### Scenario: Missing feedback
- **WHEN** from 20:00 a session of today has no effective session RPE
- **THEN** one "Feedback" notification a day opens `#plan/overview`

#### Scenario: Server attention
- **WHEN** the automatic backup failed since its newest copy, the newest copy is over 36 hours old (a missed night), or the data directory has under 1 GiB free
- **THEN** one "Server" notification per problem and day opens `#more/operations`

#### Scenario: Weather warning
- **WHEN** a planned outdoor unit today (from 07:00) or tomorrow (from 18:00) has a forecast with heat from 25 °C apparent, European AQI above 60 (the app's "schlecht"), DWD pollen level 3 (not "2-3") or a storm (weather code 95 or more)
- **THEN** one "Wetter" notification per unit and day opens `#plan/overview`

#### Scenario: Coach answer
- **WHEN** a device subscribed under a release with the in-app Coach and its stored preferences still name the Coach answer type
- **THEN** that type is ignored: the app has no Coach turn (#4404), so no "Coach", "Analyse fertig" or "Morgen-Check-in" notification is sent, and every other type keeps its switch

#### Scenario: Coach answer while the Coach is open
- **WHEN** any push arrives while an app window is visible and focused
- **THEN** the service worker shows it as before; no push kind is held back by route, because the Coach route no longer exists
