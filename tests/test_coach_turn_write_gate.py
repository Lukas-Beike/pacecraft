"""Contracts for the per-turn write gate."""

from __future__ import annotations

import logging
import unittest
from typing import Any
from unittest.mock import Mock

from backend.coach.turn_write_gate import CoachTurnWriteGate, CoachWriteGateService
from backend.coach.write_gate import (
    BULK_THRESHOLD,
    DOMAINS,
    WRITE_CAP,
    ImpactVerdict,
)

READ_ONLY = frozenset({"read_profile"})


def verdict(domains=(), delete=False, bulk=False, accepts=False) -> ImpactVerdict:
    listed = frozenset(domains)
    return ImpactVerdict(
        listed,
        listed if delete else frozenset(),
        listed if bulk else frozenset(),
        accepts,
    )


def context(
    messages: list[dict[str, object]] | None = None,
    *,
    current: int = 10,
    pending: dict[str, Any] | None = None,
) -> dict[str, object]:
    return {
        "current_user_message_id": current,
        "messages": messages or [],
        "pending_request": pending,
    }


def make_gate(
    message: str,
    ctx: dict[str, object] | None = None,
    *,
    classifier=None,
    model: str | None = "synthetic-model",
    receipts: list[dict[str, Any]] | None = None,
    logger: logging.Logger | None = None,
) -> tuple[CoachTurnWriteGate, Mock]:
    factory = Mock(return_value=classifier or Mock(return_value=verdict()))
    gate = CoachWriteGateService(
        READ_ONLY, logger or Mock(spec=logging.Logger), factory
    ).open_turn(
        message=message,
        context=ctx or context(),
        model=model,
        command_receipts=receipts or [],
    )
    return gate, factory


def denied(
    gate: CoachTurnWriteGate, tool_name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    denial = gate.denial(tool_name, arguments)
    if denial is None:
        raise AssertionError(f"{tool_name} was unexpectedly allowed")
    return denial


class TurnWriteGateTests(unittest.TestCase):
    def test_read_only_tools_are_never_gated(self) -> None:
        gate, factory = make_gate("Hallo")
        self.assertIsNone(gate.denial("read_profile", {}))
        factory.assert_not_called()

    def test_reversible_local_writes_pass_without_the_classifier(self) -> None:
        gate, factory = make_gate("Das war gestern lecker")
        self.assertIsNone(gate.denial("save_nutrition_entry", {}))
        self.assertIsNone(gate.denial("update_profile", {}))
        self.assertIsNone(
            gate.denial("apply_training_patch", {"changes": [{"action": "update"}]})
        )
        factory.assert_not_called()

    def test_turn_without_a_stored_athlete_message_writes_nothing(self) -> None:
        gate, _factory = make_gate("Hallo", context(current=0))
        denial = denied(gate, "update_profile", {})
        self.assertEqual(denial["status"], "not_performed")
        self.assertFalse(denial["ok"])
        self.assertEqual(denial["reason"], "write_not_authorized")
        self.assertEqual(denial["gate_reason"], "no_athlete_message")
        self.assertIn("Nothing was saved", denial["message"])

    def test_unknown_non_read_tool_fails_closed(self) -> None:
        gate, _factory = make_gate("Speichere mein Gewicht im Profil")
        denial = denied(gate, "brand_new_write_tool", {})
        self.assertEqual(denial["gate_reason"], "unknown_tool")

    def test_delete_asks_once_unless_the_classifier_confirms_it(self) -> None:
        gate, _factory = make_gate("Weg mit dem Rennen")
        denial = denied(gate, "delete_competition", {})
        self.assertEqual(denial["gate_reason"], "impact_not_confirmed")
        self.assertIn("clarify_coach_request", denial["message"])

        confirmed = Mock(return_value=verdict(["competition"], delete=True))
        gate, _factory = make_gate("Lösch das Rennen in Roth", classifier=confirmed)
        self.assertIsNone(gate.denial("delete_competition", {}))

    def test_classifier_runs_lazily_once_with_turn_model(self) -> None:
        classifier = Mock(return_value=verdict(["nutrition"], delete=True))
        gate, factory = make_gate("Lösch das Frühstück", classifier=classifier)
        self.assertIsNone(gate.denial("save_nutrition_entry", {}))
        factory.assert_not_called()
        self.assertIsNone(gate.denial("delete_nutrition_entry", {}))
        self.assertIsNone(gate.denial("delete_nutrition_template", {}))
        factory.assert_called_once_with("synthetic-model")
        classifier.assert_called_once_with("Lösch das Frühstück", "", "")
        self.assertIsNotNone(gate.denial("delete_competition", {}))
        classifier.assert_called_once()

    def test_classifier_failure_or_missing_model_fails_closed(self) -> None:
        broken = Mock(side_effect=RuntimeError("synthetic transport failure"))
        gate, _factory = make_gate("Lösch das Frühstück", classifier=broken)
        self.assertEqual(
            denied(gate, "delete_nutrition_entry", {})["reason"],
            "write_not_authorized",
        )
        no_model, factory = make_gate("Lösch das Frühstück", model=None)
        self.assertIsNotNone(no_model.denial("delete_nutrition_entry", {}))
        factory.assert_not_called()

    def test_bulk_budget_includes_records_of_resumed_receipts(self) -> None:
        receipts = [
            {"tool": "apply_training_patch", "changes": [{}] * BULK_THRESHOLD},
            {"tool": "read_profile", "changes": [{}] * 50},
        ]
        gate, _factory = make_gate("Verschieb die Woche", receipts=receipts)
        denial = denied(gate, "update_profile", {})
        self.assertEqual(denial["gate_reason"], "impact_not_confirmed")

    def test_resumed_budget_adds_up_the_gates_own_record_counts(self) -> None:
        # A 4-unit create stores 4 argument records, however many history rows it wrote.
        receipts = [
            {
                "tool": "apply_training_patch",
                "record_count": 4,
                "changes": [{}] * (BULK_THRESHOLD + 5),
            }
        ]
        gate, _factory = make_gate("Verschieb den Lauf", receipts=receipts)
        self.assertIsNone(gate.denial("update_profile", {}))

        full = [{"tool": "apply_training_patch", "record_count": BULK_THRESHOLD}]
        gate, _factory = make_gate("Verschieb die Woche", receipts=full)
        self.assertEqual(
            denied(gate, "update_profile", {})["gate_reason"], "impact_not_confirmed"
        )
        # A failed call saved nothing and spends no bulk budget (#2335).
        failed = [{**full[0], "result": {"ok": False, "reason": "tool_failed"}}]
        gate, _factory = make_gate("Verschieb die Woche", receipts=failed)
        self.assertIsNone(gate.denial("update_profile", {}))

    def test_a_failed_write_refunds_its_bulk_records_to_the_retry(self) -> None:
        # Repro of #2335: four workouts fail on a revision conflict; the
        # corrected retry of the same four needs no bulk confirmation, while a
        # turn that really writes more than the threshold still does.
        four = {"changes": [{"action": "create"} for _ in range(4)]}
        gate, factory = make_gate("Plane mir vier Einheiten")
        self.assertIsNone(gate.denial("apply_training_patch", four))
        gate.settle({"ok": False, "reason": "planning_revision_conflict"})
        self.assertIsNone(gate.denial("apply_training_patch", four))
        gate.settle({"ok": True})
        self.assertEqual(
            denied(gate, "apply_training_patch", four)["gate_reason"],
            "impact_not_confirmed",
        )
        factory.assert_called_once()

    def test_a_resumed_gap_fill_counts_each_product_once(self) -> None:
        # Receipts keep the product ids: two calls for p1 are one product, so a
        # further call for p1 is not bulk; a second product is (#2336).
        fill = "fill_nutrition_product_gaps"
        receipts = [
            {"tool": fill, "record_count": 1, "record_ids": ["p1"]},
            {"tool": fill, "record_count": 1, "record_ids": ["p1"]},
        ]
        for products, allowed in ((["p1"], True), (["p2"], False)):
            with self.subTest(products=products):
                gate, _factory = make_gate("Trag die Lücken ein", receipts=receipts)
                arguments = {"products": [{"id": item} for item in products]}
                self.assertEqual(gate.denial(fill, arguments) is None, allowed)

    def test_remote_writes_need_a_named_sync_and_never_the_classifier(self) -> None:
        classifier = Mock(return_value=verdict(sorted(DOMAINS), True, True))
        gate, factory = make_gate("Passt das so?", classifier=classifier)
        denial = denied(gate, "start_intervals_plan_sync", {})
        self.assertEqual(denial["gate_reason"], "remote_not_requested")
        self.assertIn("offer the sync", denial["message"])
        self.assertIsNotNone(
            gate.denial("apply_adaptive_replan", {"sync_illness_to_intervals": True})
        )
        factory.assert_not_called()

        named, _factory = make_gate("Synchronisier den Plan mit Intervals")
        self.assertIsNone(named.denial("start_intervals_plan_sync", {}))

    def test_a_denial_names_only_the_provider_the_call_targeted(self) -> None:
        garmin_push: dict[str, Any] = {"entries": [{"local_id": "unit-1"}]}
        retry: dict[str, Any] = {"job_id": "job-1"}
        cases: tuple[tuple[str, dict[str, Any], str, str, tuple[str, ...]], ...] = (
            (
                "push_strength_to_garmin",
                garmin_push,
                "remote_garmin_not_requested",
                "Garmin",
                ("Intervals", "Wahoo"),
            ),
            (
                "start_intervals_plan_sync",
                {},
                "remote_not_requested",
                "Intervals.icu",
                ("Garmin", "Wahoo"),
            ),
            (
                "resolve_training_sync_conflict",
                {**retry, "_request": {"target": "garmin", "remote_write": True}},
                "remote_garmin_not_requested",
                "Garmin",
                ("Intervals", "Wahoo"),
            ),
            (
                "resolve_training_sync_conflict",
                {**retry, "_request": {"target": "wahoo", "remote_write": True}},
                "remote_wahoo_not_requested",
                "Wahoo",
                ("Intervals", "Garmin"),
            ),
            (
                "resolve_training_sync_conflict",
                {**retry, "_request": {"target": "intervals", "remote_write": True}},
                "remote_not_requested",
                "Intervals.icu",
                ("Garmin", "Wahoo"),
            ),
        )
        for tool, arguments, reason, named, others in cases:
            with self.subTest(tool=tool, reason=reason):
                gate, _factory = make_gate("Wie sieht meine Woche aus?")
                denial = denied(gate, tool, arguments)
                self.assertEqual(denial["gate_reason"], reason)
                self.assertEqual(denial["reason"], "write_not_authorized")
                self.assertIn(named, denial["message"])
                for other in others:
                    self.assertNotIn(other, denial["message"])

    def test_a_read_retry_of_a_garmin_or_wahoo_job_is_not_denied(self) -> None:
        for provider in ("garmin", "wahoo"):
            with self.subTest(provider=provider):
                gate, factory = make_gate(f"Wiederhole den {provider}-Abruf")
                request = {"target": provider, "remote_write": False}
                self.assertIsNone(
                    gate.denial(
                        "resolve_training_sync_conflict",
                        {"job_id": "job-1", "_request": request},
                    )
                )
                factory.assert_not_called()

    def test_negated_sync_wording_never_opens_a_remote_write(self) -> None:
        for message in (
            "Passe die Woche an ohne Intervals zu synchronisieren.",
            "Ich will nicht, dass du mit Intervals synchronisierst.",
            "Ich will nicht, dass du mit Intervals.icu synchronisierst.",
            "Don\u2019t sync it to Intervals.",
            "Bitte keinesfalls zu Intervals hochladen.",
        ):
            with self.subTest(message=message):
                gate, factory = make_gate(message)
                denial = denied(gate, "start_intervals_plan_sync", {})
                self.assertEqual(denial["gate_reason"], "remote_not_requested")
                factory.assert_not_called()
        repair, _factory = make_gate(
            "Korrigiere den Lauf und gleiche alle Einheiten erneut mit Intervals ab, "
            "ohne doppelte Eintraege."
        )
        self.assertIsNone(repair.denial("start_intervals_plan_sync", {}))

    def test_a_reply_to_a_sync_offer_opens_it_only_without_a_negation(self) -> None:
        offer = "Soll ich die drei Einheiten zu Intervals.icu übertragen?"
        for reply, allowed in (
            ("ja, ohne zu synchronisieren", False),
            ("Ja, ohne Upload.", False),
            ("Yes, without uploading.", False),
            ("nein, nicht synchronisieren", False),
            ("Nein danke", False),
            ("ja", True),
            ("Ja, synchronisiere alle", True),
            ("ja, aber synchronisiere", True),
        ):
            with self.subTest(reply=reply):
                messages = [
                    {"id": 9, "role": "assistant", "content": offer},
                    {"id": 10, "role": "user", "content": reply},
                ]
                gate, _factory = make_gate(reply, context(messages))
                denial = gate.denial("start_intervals_plan_sync", {})
                self.assertEqual(denial is None, allowed, denial)

    def test_applying_a_preview_needs_the_classifier_to_confirm_the_request(
        self,
    ) -> None:
        gate, factory = make_gate("danke")
        denial = denied(gate, "apply_adaptive_replan", {})
        self.assertEqual(denial["gate_reason"], "approval_not_confirmed")
        self.assertIn("preview_adaptive_replan", denial["message"])
        factory.assert_called_once_with("synthetic-model")

        classifier = Mock(return_value=verdict(["planning"], accepts=True))
        gate, factory = make_gate("Ja, übernimm die Anpassung", classifier=classifier)
        self.assertIsNone(gate.denial("apply_adaptive_replan", {}))
        self.assertIsNone(gate.denial("update_profile", {}))
        factory.assert_called_once_with("synthetic-model")
        classifier.assert_called_once()

    def test_bare_affirmation_inherits_directly_preceding_sync_offer(self) -> None:
        offer = "Soll ich den Plan zu Intervals synchronisieren?"
        messages = [
            {"id": 8, "role": "user", "content": "Wie sieht meine Woche aus?"},
            {"id": 9, "role": "assistant", "content": offer},
            {"id": 10, "role": "user", "content": "ja"},
        ]
        gate, _factory = make_gate("ja", context(messages))
        self.assertIsNone(gate.denial("start_intervals_plan_sync", {}))

        interrupted = [
            {"id": 8, "role": "assistant", "content": offer},
            {"id": 9, "role": "user", "content": "Moment"},
            {"id": 10, "role": "user", "content": "ja"},
        ]
        gate, _factory = make_gate("ja", context(interrupted))
        self.assertIsNotNone(gate.denial("start_intervals_plan_sync", {}))

    def test_pending_retry_inherits_original_request(self) -> None:
        messages = [
            {"id": 4, "role": "user", "content": "Sync den Plan zu Intervals"},
            {"id": 5, "role": "assistant", "content": "Das hat nicht geklappt."},
            {"id": 10, "role": "user", "content": "nochmal"},
        ]
        pending = {"status": "failed", "source_message_ids": [4]}
        gate, _factory = make_gate("nochmal", context(messages, pending=pending))
        self.assertIsNone(gate.denial("start_intervals_plan_sync", {}))
        unrelated, _factory = make_gate("nochmal", context(messages))
        self.assertIsNotNone(unrelated.denial("start_intervals_plan_sync", {}))

        classifier = Mock(return_value=verdict(["competition"], delete=True))
        messages[0] = {"id": 4, "role": "user", "content": "Lösch das Rennen"}
        gate, _factory = make_gate(
            "nochmal", context(messages, pending=pending), classifier=classifier
        )
        self.assertIsNone(gate.denial("delete_competition", {}))
        classifier.assert_called_once_with(
            "nochmal", "Das hat nicht geklappt.", "Lösch das Rennen"
        )

    def test_a_cited_old_message_does_not_widen_the_pending_origin(self) -> None:
        messages = [
            {"id": 2, "role": "user", "content": "Sync den Plan zu Intervals"},
            {"id": 3, "role": "assistant", "content": "Erledigt."},
            {"id": 4, "role": "user", "content": "Lösch das Rennen"},
            {"id": 5, "role": "assistant", "content": "Welches Rennen?"},
            {"id": 10, "role": "user", "content": "nochmal"},
        ]
        pending = {
            "status": "needs_clarification",
            "source_message_ids": [2, 4],
            "origin_message_ids": [4],
        }
        classifier = Mock(return_value=verdict(["competition"], delete=True))
        gate, _factory = make_gate(
            "nochmal", context(messages, pending=pending), classifier=classifier
        )
        denial = denied(gate, "start_intervals_plan_sync", {})
        self.assertEqual(denial["gate_reason"], "remote_not_requested")
        self.assertIsNone(gate.denial("delete_competition", {}))
        classifier.assert_called_once_with(
            "nochmal", "Welches Rennen?", "Lösch das Rennen"
        )

    def test_a_pending_request_without_a_chain_trusts_only_its_newest_id(self) -> None:
        messages = [
            {"id": 2, "role": "user", "content": "Sync den Plan zu Intervals"},
            {"id": 4, "role": "user", "content": "die nächste"},
            {"id": 10, "role": "user", "content": "nochmal"},
        ]
        legacy = {"status": "failed", "source_message_ids": [2, 4]}
        gate, _factory = make_gate("nochmal", context(messages, pending=legacy))
        denial = denied(gate, "start_intervals_plan_sync", {})
        self.assertEqual(denial["gate_reason"], "remote_not_requested")

    def test_a_retried_clarified_request_keeps_the_original_wording(self) -> None:
        messages = [
            {"id": 2, "role": "user", "content": "Sync meinen Plan zu Intervals"},
            {"id": 3, "role": "assistant", "content": "Welche Woche?"},
            {"id": 4, "role": "user", "content": "die nächste"},
            {"id": 5, "role": "assistant", "content": "Das hat nicht geklappt."},
            {"id": 10, "role": "user", "content": "nochmal"},
        ]
        pending = {
            "status": "failed",
            "source_message_ids": [2, 4],
            "origin_message_ids": [2, 4],
        }
        gate, _factory = make_gate("nochmal", context(messages, pending=pending))
        self.assertIsNone(gate.denial("start_intervals_plan_sync", {}))

        delete = [
            {"id": 2, "role": "user", "content": "Lösch das Rennen"},
            {"id": 4, "role": "user", "content": "das am 12.5."},
            {"id": 5, "role": "assistant", "content": "Das hat nicht geklappt."},
            {"id": 10, "role": "user", "content": "nochmal"},
        ]
        classifier = Mock(return_value=verdict(["competition"], delete=True))
        gate, _factory = make_gate(
            "nochmal", context(delete, pending=pending), classifier=classifier
        )
        self.assertIsNone(gate.denial("delete_competition", {}))
        classifier.assert_called_once_with(
            "nochmal",
            "Das hat nicht geklappt.",
            "Lösch das Rennen\ndas am 12.5.",
        )

    def test_cap_counts_allowed_calls_and_resumed_receipts(self) -> None:
        gate, _factory = make_gate("Trainingsplan anpassen")
        for _ in range(WRITE_CAP):
            self.assertIsNone(gate.denial("stage_training_plan", {}))
        capped = denied(gate, "stage_training_plan", {})
        self.assertEqual(capped["reason"], "write_cap_exceeded")

        receipts = [{"tool": "stage_training_plan"} for _ in range(WRITE_CAP - 1)]
        receipts.append({"tool": "read_profile"})
        resumed, _factory = make_gate("Trainingsplan anpassen", receipts=receipts)
        self.assertIsNone(resumed.denial("stage_training_plan", {}))
        self.assertEqual(
            denied(resumed, "stage_training_plan", {})["reason"], "write_cap_exceeded"
        )

    def test_denial_is_logged_with_tool_domain_and_reason_only(self) -> None:
        logger = Mock(spec=logging.Logger)
        gate, _factory = make_gate(
            "Wie war mein Schlaf? synthetic-secret-token", logger=logger
        )
        gate.denial("delete_competition", {"note": "synthetic-secret-token"})
        logger.warning.assert_called_once_with(
            "Coach write denied",
            extra={
                "event": "coach_write_denied",
                "context": {
                    "tool": "delete_competition",
                    "domain": "competition",
                    "reason": "impact_not_confirmed",
                },
            },
        )
        gate.denial("synthetic-secret-token", {})
        self.assertEqual(
            logger.warning.call_args.kwargs["extra"]["context"]["tool"], "unknown"
        )
