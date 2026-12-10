"""The Coach builders read the live owners from the application context (#2102)."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import ANY, DEFAULT, Mock, patch

from backend.coach import tool_wiring, wiring


def _ctx() -> Mock:
    ctx = Mock(name="context")
    ctx.clock.now.return_value.date.return_value = "2026-09-26"
    return ctx


class CoachReadToolBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = _ctx()
        self.history = Mock(name="history")
        self.services = wiring.build_coach_read_tools(self.ctx, history=self.history)

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.database.assert_not_called()
        self.ctx.athlete.profile.assert_not_called()

    def test_the_read_service_takes_the_owner_factories_unresolved(self) -> None:
        ctx = self.ctx
        with patch.object(wiring, "CoachReadToolService") as factory:
            self.services.read_service()

        args = factory.call_args.args
        self.assertIs(args[0], ctx.athlete.profile)
        self.assertIs(args[1], self.history.change_history_service)
        self.assertIs(args[2], ctx.nutrition.diary_service)
        self.assertIs(args[3], ctx.nutrition.meal_library_service)
        self.assertIs(args[4], self.services.context_service)
        self.assertIs(
            factory.call_args.kwargs["energy_view"], ctx.nutrition.energy_view
        )
        ctx.athlete.profile.assert_not_called()
        ctx.nutrition.diary_service.assert_not_called()

    def test_the_context_reads_the_named_owners(self) -> None:
        ctx = self.ctx
        with patch.object(wiring, "CoachContextService") as factory:
            self.services.context_service()
        kwargs = factory.call_args.kwargs
        ctx.athlete.profile.return_value.get.return_value = {"name": "A"}
        self.assertEqual({"name": "A"}, kwargs["profile"]())
        kwargs["products"](5)
        catalog = ctx.nutrition.meal_library_service.return_value.product_catalog
        catalog.list_products.assert_called_once_with(limit=5)
        self.assertEqual("2026-09-26", kwargs["today"]())


class CoachCommandToolBuilderTests(unittest.TestCase):
    def test_factories_are_lazy_and_pass_the_owners_in_order(self) -> None:
        ctx, commands = _ctx(), Mock(name="sync_commands")
        services = tool_wiring.build_coach_command_tools(ctx, sync_commands=commands)
        ctx.database.assert_not_called()
        commands.provider_refresh.assert_not_called()

        with patch.multiple(
            tool_wiring,
            CoachSyncToolService=DEFAULT,
            CoachAthleteRecordToolService=DEFAULT,
            CoachProfileUpdateService=DEFAULT,
        ) as constructors:
            services.sync_tool_service()
            services.athlete_record_tool_service()
            services.profile_update_service()

        constructors["CoachSyncToolService"].assert_called_once_with(
            ctx.sync_job_queue.service.return_value,
            commands.provider_refresh.return_value,
            full_resync=ctx.provider_resync.full_resync_service.return_value,
            operation_id=ctx.ids,
        )
        constructors["CoachAthleteRecordToolService"].assert_called_once_with(
            ctx.nutrition.diary_service.return_value,
            ctx.nutrition.meal_library_service.return_value,
            body_entries=ANY,
            nutrition_services=ctx.nutrition,
        )
        # #3640: the Körper entry services, built lazily per kind.
        body_entries = constructors["CoachAthleteRecordToolService"].call_args.kwargs[
            "body_entries"
        ]
        ctx.athlete.weight_entries.assert_not_called()
        self.assertIs(ctx.athlete.weight_entries.return_value, body_entries("weight"))
        self.assertIs(
            ctx.athlete.body_fat_entries.return_value, body_entries("body_fat")
        )
        self.assertIs(ctx.athlete.skinfolds.return_value, body_entries("skinfolds"))
        constructors["CoachProfileUpdateService"].assert_called_once_with(
            ctx.athlete.profile.return_value,
            ctx.database.return_value,
        )

    def test_a_body_entry_pushes_to_garmin_and_a_weight_to_wahoo_after_commit(
        self,
    ) -> None:
        ctx = _ctx()
        services = tool_wiring.build_coach_command_tools(ctx, sync_commands=Mock())
        with patch.object(tool_wiring, "CoachAthleteRecordToolService") as factory:
            services.athlete_record_tool_service()
        body_entries = factory.call_args.kwargs["body_entries"]
        for kind, wahoo in (("weight", 1), ("body_fat", 0)):
            with self.subTest(kind=kind):
                ctx.reset_mock()
                body_entries(kind)
                owner = (
                    ctx.athlete.weight_entries
                    if kind == "weight"
                    else ctx.athlete.body_fat_entries
                )
                changed = owner.call_args.args[0]
                self.assertEqual("scheduled", changed("2026-09-26"))
                push = ctx.database.return_value.after_commit.call_args.args[0]
                ctx.garmin.body_push_service.assert_not_called()
                push()
                ctx.garmin.body_push_service.return_value.push.assert_called_once_with(
                    "2026-09-26"
                )
                self.assertEqual(
                    wahoo, ctx.wahoo.weight_push_service.return_value.start.call_count
                )


class CoachToolDispatchBuilderTests(unittest.TestCase):
    def test_one_dispatcher_is_built_on_first_use_over_unresolved_factories(
        self,
    ) -> None:
        ctx, history = _ctx(), Mock(name="history")
        services = tool_wiring.build_coach_tool_dispatch(ctx, history=history)
        ctx.coach_read_tools.read_service.assert_not_called()
        with patch.multiple(
            tool_wiring,
            CoachUndoToolService=DEFAULT,
            CoachToolDispatchService=DEFAULT,
        ) as built:
            first, second = services.service(), services.service()

        self.assertIs(first, second)
        built["CoachToolDispatchService"].assert_called_once()
        commands = ctx.coach_command_tools
        self.assertEqual(
            built["CoachToolDispatchService"].call_args.args,
            (
                ctx.coach_read_tools.read_service,
                commands.profile_update_service,
                commands.athlete_record_tool_service,
                commands.sync_tool_service,
                built["CoachUndoToolService"].return_value,
            ),
        )
        built["CoachUndoToolService"].assert_called_once_with(
            history.undo_service, mcp_undo=ANY
        )
        ctx.database.assert_not_called()


class CoachToolRoundBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = _ctx()
        self.ctx.coach_dialogue_tools = ({"name": "read_tool"}, {"name": "write_tool"})
        self.root = Path("repository-root")
        self.services = tool_wiring.build_coach_tool_rounds(
            self.ctx, root=self.root, read_only_tools=frozenset({"read_tool"})
        )

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.database.assert_not_called()
        self.ctx.coach_tool_dispatch.service.assert_not_called()

    def test_the_write_gate_takes_only_the_read_tools_and_the_logger(self) -> None:
        ctx = self.ctx
        with patch.object(tool_wiring, "CoachWriteGateService") as gate:
            self.services.mcp_writes()

        gate.assert_called_once_with(frozenset({"read_tool"}), ctx.logger)


if __name__ == "__main__":
    unittest.main()
