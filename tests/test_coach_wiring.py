"""The Coach builders read the live owners from the application context (#2102)."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import ANY, DEFAULT, Mock, patch

from backend.coach import tool_wiring, wiring
from backend.errors import AppError
from backend.runtime import clock as runtime_clock
from backend.runtime import events as runtime_events


def _ctx() -> Mock:
    ctx = Mock(name="context")
    ctx.clock.now.return_value.date.return_value = "2026-09-26"
    return ctx


class CoachLocalBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = _ctx()
        self.services = wiring.build_coach_local(self.ctx)

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.database.assert_not_called()

    def test_dialogue_and_clarification_keep_the_shared_state(self) -> None:
        ctx = self.ctx
        with (
            patch.object(wiring, "CoachDialogueActionService") as action,
            patch.object(wiring, "CoachDialoguePlanScopeService") as scope,
            patch.object(wiring, "CoachClarificationService") as clarification,
        ):
            self.services.dialogue_action_service()
            self.services.clarification_service()

        manager = ctx.database.return_value
        scope.assert_called_once_with(manager)
        args = action.call_args.args
        self.assertIs(args[0], manager)
        # The queue accessor is passed on, not resolved.
        self.assertIs(args[1], ctx.sync_job_queue.service)
        self.assertIs(args[2], scope.return_value)
        self.assertEqual(args[3](), "2026-09-26")
        clarification.assert_called_once_with(manager, ctx.key_values)


class CoachContextBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = _ctx()
        self.warnings, self.guard = Mock(name="threshold"), Mock(name="plan_guard")
        self.services = wiring.build_coach_context(
            self.ctx, threshold_warnings=self.warnings, plan_guard=self.guard
        )

    def test_building_resolves_no_owner(self) -> None:
        for owner in (self.ctx.athlete.checkin, self.ctx.weather.service):
            owner.assert_not_called()
        self.warnings.assert_not_called()
        self.guard.plan_guard_service.assert_not_called()

    def test_the_structured_context_reads_the_named_owners(self) -> None:
        ctx = self.ctx
        with patch.object(wiring, "CoachStructuredContextService") as factory:
            self.services.structured_context_service()

        args, kwargs = factory.call_args
        self.assertIs(args[0], ctx.athlete.checkin.return_value)
        self.assertIs(args[1], ctx.weather.service.return_value)
        self.assertIs(args[2], ctx.athlete.activity_feedback.return_value)
        planning, performance = args[3], args[4]
        self.assertIs(planning._planned_unit_service, ctx.planning.planned_unit())
        self.assertIs(
            planning._daily_planning_context_service,
            ctx.planning_workflows.daily_planning_context_service(),
        )
        self.assertIs(
            planning._external_calendar_reader, ctx.external_calendar.reader()
        )
        self.assertIs(performance._profile_service, ctx.athlete.profile.return_value)
        self.assertIs(
            performance._garmin_payload_service, ctx.garmin.payload_service.return_value
        )
        self.assertIs(
            kwargs["nutrition_meal_library"], ctx.nutrition.meal_library_service
        )
        self.assertIs(kwargs["threshold_warnings"], self.warnings)
        self.assertEqual(kwargs["today"](), "2026-09-26")

    def test_the_canonical_and_curve_sources_are_read_when_used(self) -> None:
        ctx = self.ctx
        with patch.object(wiring, "CoachStructuredContextService") as factory:
            self.services.structured_context_service()
        performance = factory.call_args.args[4]

        canonical = performance._canonical
        self.assertIs(canonical.database_manager, ctx.database)
        self.assertIs(canonical.observation_reader(), ctx.canonical_read)
        self.assertIs(canonical.serving(), ctx.canonical_read)
        ctx.performance.curve_records.assert_not_called()
        performance._lt1_session_records(90)
        # The curve records come without building the whole report bundle.
        ctx.performance.curve_records.assert_called_once_with(90)
        ctx.performance.training_reports.assert_not_called()
        self.assertIs(
            factory.call_args.kwargs["planning_brief"](),
            self.guard.plan_guard_service().brief(),
        )

    def test_limits_are_read_on_each_call(self) -> None:
        limits = {
            "local_planned_limit": 20,
            "library_limit": 30,
            "library_description_limit": 200,
            "section_limits": {"planning": 1000},
            "total_char_limit": 10000,
            "activity_limit_per_sport": 5,
            "planned_event_limit": 25,
        }
        with (
            patch.object(wiring, "_context_limits", return_value=limits) as read,
            patch.object(wiring, "CoachStructuredContextService"),
            patch.object(wiring, "CoachTrainingContextService") as training,
        ):
            self.services.training_context_service()
            limits["total_char_limit"] = 12000
            self.services.training_context_service()

        self.assertEqual(training.call_args_list[0].kwargs["total_char_limit"], 10000)
        self.assertEqual(training.call_args_list[1].kwargs["total_char_limit"], 12000)
        self.assertEqual(
            training.call_args.kwargs["section_limits"], {"planning": 1000}
        )
        self.assertEqual(read.call_count, 2)


class CoachReadToolBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = _ctx()
        self.activity_read = Mock(name="activity_read")
        self.history, self.guard = Mock(name="history"), Mock(name="plan_guard")
        self.services = wiring.build_coach_read_tools(
            self.ctx,
            activity_read=self.activity_read,
            history=self.history,
            plan_guard=self.guard,
        )

    def test_the_read_service_takes_the_owner_factories_unresolved(self) -> None:
        ctx = self.ctx
        with patch.object(wiring, "CoachReadToolService") as factory:
            self.services.read_service()

        args = factory.call_args.args
        self.assertIs(args[0], ctx.athlete.profile)
        self.assertIs(args[1], ctx.planning_workflows.structured_training_state_service)
        self.assertIs(args[3], ctx.planning.workout_library)
        self.assertIs(args[4], ctx.planning.planned_unit)
        self.assertIs(args[5], self.history.change_history_service)
        self.assertEqual(args[8], wiring.coach_limits.COACH_TRAINING_CHANGE_LIMIT)
        self.assertIs(args[9], ctx.nutrition.diary_service)
        self.assertIs(args[11], ctx.coach_context.structured_context_service)
        self.activity_read.assert_not_called()
        ctx.coach_context.structured_context_service.assert_not_called()

    def test_the_activity_reads_use_the_injected_and_live_owners(self) -> None:
        ctx = self.ctx
        with patch.object(wiring, "CoachReadToolService") as read_factory:
            self.services.read_service()
        activity_reads = read_factory.call_args.args[2]
        with patch.object(wiring, "CoachActivityReadToolService") as factory:
            self.assertIs(activity_reads(), factory.return_value)

        args = factory.call_args.args
        self.assertEqual(
            args[:3],
            (
                self.activity_read.return_value,
                ctx.garmin.payload_service.return_value,
                ctx.athlete.profile.return_value,
            ),
        )
        self.assertEqual(args[3](), "2026-09-26")
        self.assertEqual(
            args[4:],
            (
                ctx.performance.training_reports.return_value,
                ctx.planning.planned_unit.return_value,
                self.guard.planned_unit_estimator.return_value,
                ctx.athlete.session_corrections.return_value,
                ctx.session_report_counts,
                ctx.planning.competition,
                # The days before a session's balance (#4136).
                ctx.nutrition.energy_before,
                ctx.clock.now,
                factory.call_args.args[-1],
            ),
        )

    def test_the_detail_fetch_is_one_bounded_garmin_fetch_the_ladder_can_refuse(
        self,
    ) -> None:
        # #4755: it loads one Garmin activity's details and never during a rate limit.
        garmin = self.ctx.garmin
        hook = Mock()
        services = wiring.build_coach_read_tools(
            self.ctx,
            activity_read=self.activity_read,
            history=self.history,
            plan_guard=self.guard,
            after_details=hook,
        )
        with patch.object(wiring, "CoachActivityReadToolService") as factory:
            services.activity_read_service()
        fetch = factory.call_args.args[-1]
        garmin.sync_state_service.return_value.rate_limit_until.return_value = None
        refresh = garmin.activity_detail_service.return_value.refresh
        refresh.return_value = {"status": "completed"}

        self.assertTrue(fetch("garmin", "g1"))
        refresh.assert_called_once_with("g1")
        # The derived passes start, as after a sync job.
        hook.assert_called_once_with({"provider": "garmin", "type": "activity_details"})
        # Inside the cooldown nothing was loaded: no load, no derived pass.
        hook.reset_mock()
        refresh.return_value = {"status": "unchanged"}
        self.assertFalse(fetch("garmin", "g1"))
        hook.assert_not_called()
        # Another provider, a rate limit, a busy sync or a failed fetch load nothing.
        refresh.reset_mock()
        self.assertFalse(fetch("wahoo", "w1"))
        garmin.sync_state_service.return_value.rate_limit_until.return_value = object()
        self.assertFalse(fetch("garmin", "g1"))
        refresh.assert_not_called()
        garmin.sync_state_service.return_value.rate_limit_until.return_value = None
        for error in (AppError(503, "busy", reason="provider_busy"), ValueError("id")):
            refresh.side_effect = error
            self.assertFalse(fetch("garmin", "g1"))


class CoachProposalBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = _ctx()
        self.services = wiring.build_coach_proposals(self.ctx)

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.database.assert_not_called()

    def test_creation_uses_the_current_manager(self) -> None:
        ctx = self.ctx
        with patch.object(wiring, "CoachProposalCreationService") as create:
            self.services.creation_service()

        self.assertIs(create.call_args.args[0], ctx.database.return_value)
        kwargs = create.call_args.kwargs
        self.assertNotIn("nutrition_diary_service", kwargs)
        self.assertEqual(kwargs["today"](), "2026-09-26")
        with patch.object(wiring.time, "time", return_value=42.0):
            self.assertEqual(kwargs["now"](), 42.0)


class CoachPlanningToolBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = _ctx()
        self.guard, self.commands = Mock(name="plan_guard"), Mock(name="sync_commands")
        self.services = tool_wiring.build_coach_planning_tools(
            self.ctx, plan_guard=self.guard, sync_commands=self.commands
        )

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.database.assert_not_called()
        self.ctx.planning_workflows.local_plan_creation_service.assert_not_called()
        self.commands.illness_pause.assert_not_called()

    def test_the_artifact_and_library_plan_tools_use_the_workflows(self) -> None:
        ctx = self.ctx
        with (
            patch.object(tool_wiring, "TrainingPlanArtifactService") as artifact,
            patch.object(tool_wiring, "CoachLibraryPlanToolService") as library,
        ):
            self.services.training_plan_artifact_service()
            self.services.library_plan_tool_service()

        args = artifact.call_args.args
        self.assertEqual(
            args[:2],
            (
                ctx.database.return_value,
                ctx.planning_workflows.local_plan_creation_service.return_value,
            ),
        )
        self.assertEqual(args[2](), "2026-09-26")
        self.assertIs(args[3], runtime_clock.utc_now)
        library.assert_called_once_with(
            ctx.planning_workflows.workout_library_plan_service.return_value
        )

    def test_the_patch_service_binds_the_limit_and_the_event_buffer(self) -> None:
        ctx, workflows = self.ctx, self.ctx.planning_workflows
        with patch.object(tool_wiring, "CoachTrainingPatchService") as factory:
            self.services.training_patch_service()

        args = factory.call_args.args
        self.assertEqual(
            args[:7],
            (
                ctx.database.return_value,
                workflows.structured_training_change_validator.return_value,
                workflows.structured_training_change_service.return_value,
                workflows.local_plan_creation_service.return_value,
                workflows.calendar_conflict_service.return_value,
                ctx.key_values,
                runtime_events.STATE_EVENT_BUFFER,
            ),
        )
        self.assertEqual(args[7](), "2026-09-26")
        self.assertEqual(args[8], tool_wiring.coach_limits.COACH_TRAINING_CHANGE_LIMIT)

    def test_the_adaptive_apply_takes_the_plan_guard_accessor_unresolved(self) -> None:
        ctx = self.ctx
        with patch.object(tool_wiring, "CoachAdaptiveApplyService") as factory:
            self.services.adaptive_apply_service()

        factory.assert_called_once_with(
            ctx.planning_workflows.adaptive_replan_preview_service.return_value,
            self.commands.illness_pause.return_value,
            ctx.database.return_value,
            self.guard.plan_guard_service,
        )
        self.guard.plan_guard_service.assert_not_called()


class CoachCommandToolBuilderTests(unittest.TestCase):
    def test_factories_are_lazy_and_pass_the_owners_in_order(self) -> None:
        ctx, commands = _ctx(), Mock(name="sync_commands")
        services = tool_wiring.build_coach_command_tools(ctx, sync_commands=commands)
        ctx.database.assert_not_called()
        commands.authority.assert_not_called()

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
            commands.authority.return_value,
            commands.conflicts.return_value,
            commands.structured_plan_sync.return_value,
            commands.repair_manifest.return_value,
            commands.plan_push.return_value,
            commands.provider_refresh.return_value,
            connection_checks=ctx.provider_connection_checks,
            yazio_check=ANY,
            full_resync=ctx.provider_resync.full_resync_service.return_value,
            operation_id=ctx.ids,
        )
        # #3960: the Yazio check reads the food database only when called.
        yazio_check = constructors["CoachSyncToolService"].call_args.kwargs[
            "yazio_check"
        ]
        database = ctx.nutrition.meal_library_service.return_value.food_database
        database.check_yazio_connection.assert_not_called()
        self.assertIs(database.check_yazio_connection.return_value, yazio_check())
        constructors["CoachAthleteRecordToolService"].assert_called_once_with(
            ctx.athlete.checkin.return_value,
            ctx.athlete.activity_feedback.return_value,
            ctx.planning.competition.return_value,
            ctx.nutrition.diary_service.return_value,
            ctx.nutrition.meal_library_service.return_value,
            equipment=ctx.athlete.equipment.return_value,
            session_corrections=ctx.athlete.session_corrections.return_value,
            body_entries=ANY,
            athlete=ctx.athlete,
            second_threshold=ANY,
            step_test=ANY,
            activity_routes=ANY,
            nutrition_services=ctx.nutrition,
        )
        # #3956: the LT2 service reads the performance curves, lazily.
        kwargs = constructors["CoachAthleteRecordToolService"].call_args.kwargs
        ctx.athlete.second_threshold.assert_not_called()
        self.assertIs(
            ctx.athlete.second_threshold.return_value, kwargs["second_threshold"]()
        )
        ctx.athlete.second_threshold.assert_called_once_with(
            ctx.performance.curve_records
        )
        # #3957: the route index is read when the Coach renames a route.
        routes = constructors["CoachAthleteRecordToolService"].call_args.kwargs[
            "activity_routes"
        ]
        self.assertIs(ctx.activity_routes, routes())
        # #3640: the Körper entry services, built lazily per kind.
        body_entries = constructors["CoachAthleteRecordToolService"].call_args.kwargs[
            "body_entries"
        ]
        ctx.athlete.weight_entries.assert_not_called()
        self.assertIs(ctx.athlete.weight_entries.return_value, body_entries("weight"))
        self.assertIs(
            ctx.athlete.body_fat_entries.return_value, body_entries("body_fat")
        )
        constructors["CoachProfileUpdateService"].assert_called_once_with(
            ctx.athlete.profile.return_value,
            ctx.database.return_value,
        )


class CoachToolDispatchBuilderTests(unittest.TestCase):
    def test_one_dispatcher_is_built_on_first_use_over_unresolved_factories(
        self,
    ) -> None:
        ctx, history = _ctx(), Mock(name="history")
        services = tool_wiring.build_coach_tool_dispatch(ctx, history=history)
        ctx.coach_read_tools.read_service.assert_not_called()
        constructors = (
            "CoachPlanArtifactToolService",
            "CoachPlanningChangeToolService",
            "TrainingTemplateToolService",
            "CoachPlanningActionToolService",
            "CoachToolDispatchService",
        )
        with patch.multiple(
            tool_wiring, **{name: DEFAULT for name in constructors}
        ) as built:
            first, second = services.service(), services.service()

        self.assertIs(first, second)
        built["CoachToolDispatchService"].assert_called_once()
        args = built["CoachToolDispatchService"].call_args.args
        planning, commands, workflows = (
            ctx.coach_planning_tools,
            ctx.coach_command_tools,
            ctx.planning_workflows,
        )
        self.assertEqual(
            args,
            (
                ctx.coach_read_tools.read_service,
                commands.profile_update_service,
                commands.athlete_record_tool_service,
                built["CoachPlanArtifactToolService"].return_value,
                built["CoachPlanningChangeToolService"].return_value,
                built["TrainingTemplateToolService"].return_value,
                planning.library_plan_tool_service,
                commands.sync_tool_service,
                built["CoachPlanningActionToolService"].return_value,
            ),
        )
        built["CoachPlanArtifactToolService"].assert_called_once_with(
            planning.training_plan_artifact_service
        )
        built["CoachPlanningChangeToolService"].assert_called_once_with(
            workflows.structured_training_plan_replacement_service,
            workflows.structured_training_change_service,
        )
        built["TrainingTemplateToolService"].assert_called_once_with(
            ctx.database, ctx.planning.workout_library
        )
        built["CoachPlanningActionToolService"].assert_called_once_with(
            workflows.adaptive_replan_preview_service,
            planning.adaptive_apply_service,
            ctx.planning.training_plan,
            history.undo_service,
            ctx.coach_proposals.creation_service,
            calendar_decisions=ANY,
            mcp_undo=ANY,
        )
        # #3959: the decision service is built only when the Coach classifies.
        decisions = built["CoachPlanningActionToolService"].call_args.kwargs[
            "calendar_decisions"
        ]
        ctx.external_calendar.decisions.assert_not_called()
        self.assertIs(ctx.external_calendar.decisions.return_value, decisions())
        ctx.database.assert_not_called()
        planning.training_plan_artifact_service.assert_not_called()


class CoachToolRoundBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = _ctx()
        self.ctx.coach_dialogue_tools = ({"name": "read_tool"}, {"name": "write_tool"})
        self.guard, self.commands = Mock(name="plan_guard"), Mock(name="sync_commands")
        self.root = Path("repository-root")
        self.services = tool_wiring.build_coach_tool_rounds(
            self.ctx,
            root=self.root,
            read_only_tools=frozenset({"read_tool"}),
            plan_guard=self.guard,
            sync_commands=self.commands,
        )

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.database.assert_not_called()
        self.ctx.coach_planning_tools.training_patch_service.assert_not_called()

    def test_the_write_gate_has_no_classifier(self) -> None:
        ctx = self.ctx
        with patch.object(tool_wiring, "CoachWriteGateService") as gate:
            self.services.mcp_writes()

        gate.assert_called_once_with(frozenset({"read_tool"}), ctx.logger)
