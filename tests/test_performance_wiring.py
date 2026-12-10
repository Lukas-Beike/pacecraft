"""The athlete data builder hands its owners to profile, body entries and history."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from backend.athlete.body_entry import BODY_FAT_ENTRY
from backend.performance import wiring as performance_wiring


class AthleteDataBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = Mock(name="manager")
        self.database = Mock(name="database", return_value=self.manager)
        self.key_values = Mock(name="key_values")
        self.coordinator = Mock(name="coordinator")
        self.utc_now = Mock(name="utc_now")
        self.local_date = Mock(name="local_date")
        self.observations = Mock(name="observation_reader")
        self.services = performance_wiring.build_athlete_data(
            database_manager=self.database,
            key_values=self.key_values,
            profile_mutation_coordinator=self.coordinator,
            utc_now=self.utc_now,
            local_date=self.local_date,
            observation_reader=self.observations,
        )

    def test_building_resolves_no_owner(self) -> None:
        self.database.assert_not_called()
        self.local_date.assert_not_called()
        self.observations.assert_not_called()

    def test_the_profile_is_fresh_per_call_over_the_current_manager(self) -> None:
        with patch.object(performance_wiring, "ProfileService") as service:
            first = self.services.profile()
            second = self.services.profile()

        self.assertIs(first, service.return_value)
        self.assertIs(second, service.return_value)
        self.assertEqual(2, self.database.call_count)
        args, kwargs = service.call_args
        self.assertIs(args[0], self.manager)
        self.assertIs(args[2], self.key_values)
        self.assertIs(kwargs["mutation_coordinator"], self.coordinator)

    def test_the_profile_binds_the_manager_it_is_given(self) -> None:
        other = Mock(name="other manager")
        with patch.object(performance_wiring, "ProfileService") as service:
            self.services.profile_for(other)

        self.assertIs(service.call_args.args[0], other)
        self.database.assert_not_called()

    def test_body_services_carry_the_change_hook_and_the_metric(self) -> None:
        hook = Mock(name="on_change")
        with (
            patch.object(performance_wiring, "BodyEntryService") as entries,
            patch.object(performance_wiring, "SkinfoldService") as skinfolds,
        ):
            self.services.weight_entries(hook)
            self.services.body_fat_entries(hook)
            self.services.skinfolds(hook)

        weight, body_fat = entries.call_args_list
        self.assertEqual(
            (self.manager, self.utc_now, self.local_date),
            weight.args,
        )
        self.assertIs(weight.kwargs["on_change"], hook)
        self.assertEqual(BODY_FAT_ENTRY, body_fat.args[3])
        self.assertIs(body_fat.args[4], hook)
        self.assertIs(skinfolds.call_args.args[-1], hook)

    def test_the_entry_history_follows_an_undo_through_the_restore_hook(self) -> None:
        hook = Mock(name="on_restore")
        with patch.object(performance_wiring, "BodyEntryHistory") as history:
            self.services.body_entry_history(hook)

        history.assert_called_once_with(self.manager, self.utc_now, hook)

    def test_the_body_history_reads_the_requested_window(self) -> None:
        with patch.object(performance_wiring, "read_body_history") as read:
            result = self.services.body_history(182)

        self.assertIs(result, read.return_value)
        read.assert_called_once_with(
            self.manager,
            self.observations.return_value,
            self.local_date.return_value,
            182,
        )


if __name__ == "__main__":
    unittest.main()
