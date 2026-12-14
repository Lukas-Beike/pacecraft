"""Bind a model-selected Coach action to the user's live request and scopes."""

from __future__ import annotations

from typing import Any

from backend.coach.authorization import require_coach_scope, validate_request
from backend.db.manager import DatabaseManager
from backend.errors import AppError
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY

OBJECT_SCOPE_TABLES = {
    "change": ("change_history", "id"),
    "sync_job": ("sync_jobs", "id"),
    "nutrition_template": ("nutrition_templates", "id"),
    # Stored database foods share the table; only own products are objects,
    # except for the edit below.
    "nutrition_product": (
        "(SELECT id FROM nutrition_products WHERE origin = 'own')",
        "id",
    ),
}
# A stored database food is an object only for its edit: its nutrients and sizes
# change as in the app, its name, EAN and basis stay refused (#4446).
DATABASE_FOOD_EDIT = ("save_nutrition_product", "nutrition_product")
LOCAL_BROAD_SCOPES = frozenset(
    {
        "local_profile",
        "local_nutrition",
        "local_nutrition_product",
        "local_nutrition_gaps",
        # Körper's weight and body fat (#3640).
        "local_body",
        # The race fuelling plans (#4913).
        "local_race_plan",
    }
)
_NUTRITION_TOOLS = frozenset(
    {
        "save_nutrition_template",
        "save_nutrition_product",
        "fill_nutrition_product_gaps",
        "delete_nutrition_template",
        "log_nutrition_template",
        "save_nutrition_entry",
        "update_nutrition_entry",
        "delete_nutrition_entry",
        # A session's gut tolerance is nutrition data (#4925).
        "save_session_tolerance",
        # A day's mark for the energy model is nutrition data (#4922).
        "set_diary_day_mark",
        # A pot's cook day is nutrition data (#5000).
        "save_pot_cook",
        # Copied meals and week templates plan drafts (#5004).
        "copy_meals_as_drafts",
        "save_week_template",
        "apply_week_template",
    }
)


def broad_scope_tokens() -> frozenset[str]:
    """Return scope tokens naming a whole area, including each refresh target."""
    refresh = frozenset(
        f"{target}_refresh"
        for target in DEFAULT_PROVIDER_REGISTRY.coach_refresh_targets()
    )
    return LOCAL_BROAD_SCOPES | refresh


class CoachDialogueActionService:
    """Own request binding, target gates, and live object authorization.

    Pacecraft writes nothing remote through a tool (#4866): every write is
    local, a provider refresh only reads.
    """

    def __init__(self, database_manager: DatabaseManager) -> None:
        self._database_manager = database_manager
        self._broad_scopes = broad_scope_tokens()

    def classify(
        self,
        name: str,
        arguments: dict[str, Any],
        context: dict[str, Any],
        *,
        allow_mutations: bool,
    ) -> dict[str, Any]:
        if not allow_mutations:
            raise AppError(
                403,
                "Dieser Coach-Lauf dient ausschließlich der Beratung.",
                reason="intent_scope_denied",
            )
        user_ids = {
            item["id"] for item in context["messages"] if item["role"] == "user"
        }
        try:
            request = validate_request(
                arguments.pop("_request", None),
                user_ids,
                context["current_user_message_id"],
            )
        except (TypeError, ValueError) as exc:
            error = AppError(
                400,
                "Der Schritt benötigt einen gültigen Bezug zum aktuellen Auftrag. Prüfe die Werkzeugargumente erneut.",
                reason="request_invalid",
            )
            error.validation_reason = str(exc)
            raise error from exc
        target = request["target"]
        scope = set(request["scope"])
        if name in {"delete_nutrition_template", "log_nutrition_template"}:
            scope.add("nutrition_template:" + str(arguments.get("id") or ""))
        refresh = name == "start_provider_refresh"
        self._validate_target(request, target, scope, refresh)
        self._validate_objects(name, arguments, scope)
        action = {
            "intent": "remote_sync" if refresh else "local_action",
            "operation": name,
            "target_system": target,
            "authorization_scope": sorted(scope),
            "follow_up_operations": [],
            "artifact_id": arguments.get("artifact_id"),
            "request": request,
            "bulk_change": True,
        }
        self._apply_nutrition_object_scope(name, arguments, action)
        return action

    @staticmethod
    def _validate_target(
        request: dict[str, Any], target: str, scope: set[str], refresh: bool
    ) -> None:
        if request["remote_write"] or (not refresh and target != "local"):
            raise AppError(
                403,
                "Das Ziel passt nicht zu diesem Auftragsschritt.",
                reason="request_target",
            )
        if refresh and (
            target not in DEFAULT_PROVIDER_REGISTRY.coach_refresh_targets()
            or f"{target}_refresh" not in scope
        ):
            raise AppError(
                403,
                "Der Datenabruf benötigt ein eindeutiges Anbieterziel.",
                reason="request_target",
            )

    def _validate_objects(
        self, name: str, arguments: dict[str, Any], scope: set[str]
    ) -> None:
        with self._database_manager.unit_of_work() as db:
            self._validate_scope_tokens(db, name, scope, self._broad_scopes)
        self._validate_template_action_scope(name, arguments, scope)

    @staticmethod
    def _validate_scope_tokens(
        db: Any, name: str, scope: set[str], broad_scopes: frozenset[str]
    ) -> None:
        for token in scope:
            kind, _, object_id = token.partition(":")
            if kind in OBJECT_SCOPE_TABLES and object_id:
                table, column = OBJECT_SCOPE_TABLES[kind]
                if (name, kind) == DATABASE_FOOD_EDIT:
                    table = "nutrition_products"
                if not db.execute(
                    f"SELECT 1 FROM {table} WHERE {column}=?", (object_id,)
                ).fetchone():
                    raise AppError(
                        409,
                        "Das ausgewählte Objekt ist nicht mehr verfügbar. Lies den aktuellen Stand erneut.",
                        reason="request_object_missing",
                    )
            elif token not in broad_scopes:
                raise AppError(
                    400,
                    "Der Auftrag enthält einen ungültigen Objektbezug.",
                    reason="request_scope",
                )

    @staticmethod
    def _validate_template_action_scope(
        name: str, arguments: dict[str, Any], scope: set[str]
    ) -> None:
        if name not in {"delete_nutrition_template", "log_nutrition_template"}:
            return
        template_id = str(arguments.get("id") or "")
        if f"nutrition_template:{template_id}" not in scope:
            raise AppError(
                403,
                "Die Aktion umfasst diese gespeicherte Mahlzeit nicht.",
                reason="request_scope",
            )

    @staticmethod
    def _apply_nutrition_object_scope(
        name: str, arguments: dict[str, Any], action: dict[str, Any]
    ) -> None:
        if name == "save_race_fuelling_plan":
            require_coach_scope(action, "local_race_plan")
        if name not in _NUTRITION_TOOLS:
            return
        template_id = CoachDialogueActionService._nutrition_template_id(name, arguments)
        if name == "save_nutrition_product":
            product_id = str((arguments.get("payload") or {}).get("id") or "")
            require_coach_scope(
                action,
                f"nutrition_product:{product_id}"
                if product_id
                else "local_nutrition_product",
            )
        elif name == "fill_nutrition_product_gaps":
            require_coach_scope(action, "local_nutrition_gaps")
        elif name != "save_nutrition_template" or template_id is None:
            require_coach_scope(action, "local_nutrition")
        if template_id is not None:
            require_coach_scope(action, f"nutrition_template:{template_id}")

    @staticmethod
    def _nutrition_template_id(name: str, arguments: dict[str, Any]) -> str | None:
        """Return the template a tool call targets, or None for no template scope."""
        if name in {"delete_nutrition_template", "log_nutrition_template"}:
            return str(arguments.get("id") or "")
        if name != "save_nutrition_template":
            return None
        payload = arguments.get("payload")
        template_id = str(payload.get("id") or "") if isinstance(payload, dict) else ""
        return template_id or None
