## ADDED Requirements

### Requirement: MD22 MCP is the only coaching path, and the app works without it
The app SHALL contain no model provider client, model selection or chat. Coaching runs only in the athlete's MCP client over the MCP endpoint. Every MCP tool that reads or writes athlete data SHALL have a UI path, or the athlete has dropped the function explicitly; the deterministic facts a read tool computes SHALL be visible in the UI.

#### Scenario: No in-app Coach
- **WHEN** the athlete opens the app
- **THEN** it opens on the Kalender, the bottom navigation has Kalender, Analyse, Ernährung and Mehr, no screen offers a chat, a model choice, an API key field or a "Mit Coach besprechen" button, and `/api/chat/*` and `/api/coach/*` answer 404

#### Scenario: Parity is checked
- **WHEN** a tool spec with an MCP scope is added or changed
- **THEN** the parity test fails unless `docs/ui-coach-parity.md` names its UI place and an existing route; the values `MCP only` and `neither` are allowed only for the gaps `OPEN_GAPS` names (each with its issue, and `OPEN_GAPS` is empty before phase 6), and a function the athlete dropped has neither a row nor a tool

#### Scenario: Analysis facts are visible
- **WHEN** `session_report` gains a check or the plan guard gains a finding code
- **THEN** the parity test fails until the UI's finding map gives it a German label, so session details ("Befunde") and the Kalender ("Plan-Prüfung", receipts) show it

#### Scenario: The Coach texts stay one source
- **WHEN** an MCP client loads a playbook or the core coaching text
- **THEN** it comes from the module that used to feed the in-app Coach (`backend/coach/prompt.py`, `playbooks.py`, the dialogue rules and the morning check-in text, moved out of the removed turn modules), unchanged in content apart from the in-app-only passages the design names

#### Scenario: The context builder serves MCP
- **WHEN** an MCP client calls `read_coach_context`
- **THEN** the context comes from the same context service and selection with the same source labels, untrusted-data marking and per-task size budgets that the in-app Coach had, and the budget test runs on the MCP result

Evidence:
- `backend/coach/mcp_surface.py` (imports `dialogue.INSTRUCTIONS`, `auto_turns.MORNING_MESSAGE`, `prompt.COACH_PROMPT`)
- `docs/ui-coach-parity.md`
- `tests/test_api_routes_doc.py` (parity matrix guard)
- `tests/test_coach_context_budget.py`
