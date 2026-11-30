## ADDED Requirements

### Requirement: MU18 No provider call while the in-app Coach is off
While `IN_APP_COACH` is not `on`, the server SHALL send no request to OpenAI or Anthropic from any path: chat, worker, impact classifier, packaging-label photo, product web search and connection checks. The model transport refuses with 409 `coach_off` before any network access. The only exception is the remote conversation delete of the athlete-confirmed local purge, pending the orchestrator's confirmation (design D8).

#### Scenario: Every model caller is refused without traffic
- **WHEN** the Coach is off and the chat, the label photo route, the product web search, the impact classifier or an OpenAI or Anthropic connection check is driven
- **THEN** no request reaches an OpenAI or Anthropic host, the label photo answers 409 `coach_off`, the web search returns its existing `unavailable` result, and the connection check reports "aus"

#### Scenario: Stored provider settings stay inert
- **WHEN** the Coach is off and OpenAI or Anthropic keys, model choices and usage counters are stored
- **THEN** they are neither used, shown as usable nor changed, and `IN_APP_COACH=on` uses them again

Evidence:
- `backend/nutrition/photo.py`
- `backend/nutrition/web_search.py`
- `backend/providers/connection_check_probes.py`
- `backend/providers/model_wiring.py` (`build_model_transport`)
