## 1. Gate

- [ ] 1.1 Start only after #4397 is merged; re-check every touch point of design D2–D5 on that revision

## 2. Backend

- [ ] 2.1 `IN_APP_COACH` in `backend/config.py` (default off) and in the diagnostics configuration
- [ ] 2.2 `CoachOffTransport` and its wiring in `server.py`; worker and resume start only when on; scheduler without automatic turns when off
- [ ] 2.3 Interrupted-turn outcome for queued or running in-app turns at the first start with the Coach off
- [ ] 2.4 Route guard (409 `coach_off`) per D4, after authentication and CSRF; credential route refuses only the OpenAI and Anthropic fields
- [ ] 2.5 Bootstrap `coach.in_app` and the omitted fields; push checks read the effective automatic-turn value; connection probes return "aus" without a request

## 3. Tests

- [ ] 3.1 Recorder test: with the Coach off, chat, worker, classifier, label photo, web search and connection checks send no request to an OpenAI or Anthropic host
- [ ] 3.2 Route tests: 409 `coach_off` per route, unchanged session/CSRF failures, unchanged MCP, change-history and undo routes
- [ ] 3.3 Reversibility: off → on → off leaves messages, keys, settings, receipts and drafts byte-identical; on restores the bootstrap fields
- [ ] 3.4 Push: "Morgenwerte" and "Neue Einheit" are sent at once with a stored automatic-turn setting while off
- [ ] 3.5 Default-off test and explicit `on` in each existing Coach suite
- [ ] 3.6 Browser specs: four tabs, `#coach` redirect, no Coach buttons, conflict "Verschieben", no label photo; run the affected browser selection

## 4. Docs and validation

- [ ] 4.1 `docs/configuration.md`, README row (word count not grown), `docs/features.md`, bootstrap contract and view catalogue
- [ ] 4.2 `npm run openspec -- validate --all --strict --no-interactive`; archive this change in the PR
