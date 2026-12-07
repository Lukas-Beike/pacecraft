import threading
import unittest
import uuid
from datetime import date
from unittest.mock import Mock

from support import temp_database

from backend import change_history
from backend.db.repositories import CompetitionRepository, KeyValueRepository
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.planning.competition_service import CompetitionService
from backend.planning.race_caffeine import RaceCaffeineService
from backend.planning.race_plan import (
    course_sections,
    race_plan,
    read_race_plan,
    target_seconds,
)
from backend.planning.race_readiness import race_readiness

HALF = {
    "id": "race-1",
    "sport": "run",
    "distance": "21100",
    "target": "Unter 1:45:00 bleiben",
    "planned_duration_s": None,
    "course_profile": "km 0–8 flach\nkm 8–11 +4 %\nkm 11–15 −80 Hm\nkm 15–21,1",
}


class RacePlanTests(unittest.TestCase):
    def test_course_profile_lines_become_sections(self):
        sections, rejected = course_sections(HALF["course_profile"], 21.1)
        self.assertFalse(rejected)
        self.assertEqual(
            [(0, 8, 0), (8, 11, 4), (11, 15, -2), (15, 21.1, 0)],
            [(s["from_km"], s["to_km"], s["grade_pct"]) for s in sections],
        )
        for profile, expected in [
            ("km 0-5 flach, km 5-10 +3 %", [(0, 5, 0), (5, 10, 3)]),
            ("km 0–4 –2 %; km 4–10 — 60 Hm", [(0, 4, -2), (4, 10, -1)]),
            ("km 0-30 +1.200 Hm", [(0, 30, 4)]),
            ("km 0-2 120Hm bis 8 %", [(0, 2, 6)]),
            ("km 0-4 −80 Hm (Gefälle bis 5 %)", [(0, 4, -2)]),
        ]:
            with self.subTest(profile=profile):
                found, _ = course_sections(profile, None)
                self.assertEqual(
                    expected,
                    [(s["from_km"], s["to_km"], s["grade_pct"]) for s in found],
                )
        for profile, distance in [
            ("km 0-8 flach\nkm 9-21,1 +1 %", 21.1),  # gap
            ("km 0-8 flach; km 8-15 +1 %", 21.1),  # short of the distance
            ("km 3-8 flach", None),  # does not start at 0
        ]:
            with self.subTest(profile=profile):
                self.assertEqual(([], True), course_sections(profile, distance))
        self.assertEqual(([], False), course_sections("Wellig, Ziel bergauf", 10))

    def test_target_time_forms(self):
        for text, expected in [
            ("Unter 1:45:00 bleiben", 6300),
            ("3:30 h", 12600),
            ("Sub 45", None),
            ('{"distance":21100}', None),
        ]:
            with self.subTest(text=text):
                self.assertEqual(expected, target_seconds(text))

    def test_running_splits_the_target_time_by_equal_effort(self):
        # Minetti et al. (2002) cost, evaluated by hand: C(0) = 3.6,
        # C(+0.04) = 4.451247 (ratio 1.236457), C(-0.02) = 3.228861 (0.896906).
        # Weighted length 21.396995 km over 6300 s; the running totals 2355.43,
        # 3447.61, 4503.92 and 6300 round to section times that sum to 6300 s.
        pacing = race_plan(HALF, None)["pacing"]
        self.assertEqual(
            ("ready", "equal_effort", "course_profile"),
            (pacing["status"], pacing["method"], pacing["sections_from"]),
        )
        self.assertEqual(
            [(2355, 294), (1093, 364), (1056, 264), (1796, 294)],
            [(s["time_s"], s["pace_s_per_km"]) for s in pacing["sections"]],
        )

    def test_cycling_varies_target_power_by_five_percent(self):
        ride = {
            **HALF,
            "sport": "ride",
            "distance": "",
            "target": "Ziel 230 W",
        }
        pacing = race_plan(ride, None)["pacing"]
        self.assertEqual(230, pacing["target_w"])
        self.assertEqual(
            [(0, 230), (5, 242), (-5, 218), (0, 230)],
            [(s["power_pct"], s["power_w"]) for s in pacing["sections"]],
        )
        no_watts = race_plan({**ride, "target": ""}, None)["pacing"]["sections"]
        self.assertEqual([None] * 4, [s["power_w"] for s in no_watts])

    def test_missing_inputs_leave_their_part_unavailable(self):
        even = race_plan({**HALF, "course_profile": "km 2-9 wellig"}, None)
        self.assertEqual(
            ("even", True),
            (even["pacing"]["sections_from"], even["pacing"]["profile_rejected"]),
        )
        self.assertEqual(
            [(0, 21.1, 0)],
            [
                (s["from_km"], s["to_km"], s["grade_pct"])
                for s in even["pacing"]["sections"]
            ],
        )
        for change, reason in [
            ({"sport": "swim"}, "sport"),
            ({"distance": "Halbmarathon", "course_profile": ""}, "distance"),
            ({"target": "schnell"}, "duration"),
        ]:
            with self.subTest(reason=reason):
                plan = race_plan({**HALF, **change}, None)
                self.assertEqual(
                    {"status": "unavailable", "reason": reason}, plan["pacing"]
                )
        planned = race_plan({**HALF, "target": "", "planned_duration_s": 5400}, None)
        self.assertEqual(
            {"seconds": 5400, "source": "planned_duration"}, planned["duration"]
        )
        unknown = race_plan({**HALF, "target": ""}, None)["carbohydrates"]
        self.assertEqual(
            (None, [], None), (unknown["during"], unknown["before"], unknown["weight"])
        )

    def test_weight_and_its_source_reach_the_carbohydrates(self):
        weight = {"value": 70, "source": "Garmin"}
        carbohydrates = race_plan(HALF, weight)["carbohydrates"]
        self.assertEqual({"kg": 70, "source": "Garmin"}, carbohydrates["weight"])
        self.assertEqual([700, 840], carbohydrates["before"][0]["grams"])
        self.assertEqual("Thomas, Erdman und Burke 2016", carbohydrates["source"])

    def test_read_race_plan_reads_the_competition_and_its_weight(self):
        competitions = Mock()
        competitions.get.side_effect = {"race-1": HALF}.get
        weight = Mock(return_value={"value": 70, "source": "Manuell"})
        weather = Mock(return_value={"status": "pending"})
        confirmed = Mock(return_value=None)
        plan = read_race_plan(
            lambda: competitions, weight, weather, confirmed, "race-1"
        )
        self.assertEqual("Manuell", plan["carbohydrates"]["weight"]["source"])
        self.assertEqual({"status": "pending"}, plan["weather"])
        weather.assert_called_once_with(HALF)
        confirmed.assert_called_once_with("race-1")
        self.assertIsNone(
            read_race_plan(lambda: competitions, weight, weather, confirmed, "x")
        )
        self.assertEqual(1, weight.call_count)


MARATHON = {**HALF, "target": "3:30:00", "distance": "42195"}


class CaffeineProposalTests(unittest.TestCase):
    def proposal(self, competition, kg):
        weight = None if kg is None else {"value": kg, "source": "Garmin"}
        return race_plan(competition, weight)["caffeine"]["proposal"]

    def test_a_short_race_gets_three_mg_per_kg_an_hour_before_the_start(self):
        # 3 mg/kg x 70 kg = 210 mg; 3 x 72.4 = 217.2, rounded to the nearest 10.
        for kg, mg in ((70, 210), (72.4, 220), (55.5, 170), (81.6, 240)):
            with self.subTest(kg=kg):
                proposal = self.proposal(HALF, kg)
                self.assertEqual("ready", proposal["status"])
                (pre,) = proposal["doses"]
                self.assertEqual(
                    ("pre", mg, -60),
                    (pre["kind"], pre["mg"], pre["minutes_from_start"]),
                )
        # The limit of all doses is 6 mg/kg: 6 x 70 = 420 mg.
        self.assertEqual(420, self.proposal(HALF, 70)["max_mg"])

    def test_the_efsa_single_dose_flag_follows_200_mg(self):
        self.assertFalse(self.proposal(HALF, 66)["doses"][0]["above_efsa_single_dose"])
        self.assertTrue(self.proposal(HALF, 70)["doses"][0]["above_efsa_single_dose"])

    def test_a_race_of_two_hours_or_more_adds_a_late_dose_range(self):
        proposal = self.proposal(MARATHON, 70)
        pre, late = proposal["doses"]
        self.assertEqual(210, pre["mg"])
        # 1.5 mg/kg x 70 = 105 -> 110 mg, shown with 1-2 mg/kg = 70-140 mg; two
        # thirds of 12600 s = 140 min after the start.
        self.assertEqual(
            ("late", 110, 140), (late["kind"], late["mg"], late["minutes_from_start"])
        )
        self.assertEqual([70, 140], late["mg_range"])
        self.assertLessEqual(pre["mg"] + late["mg"], proposal["max_mg"])
        # Just below two hours there is no late dose, at two hours there is.
        under = {**HALF, "target": "1:59:59"}
        self.assertEqual(1, len(self.proposal(under, 70)["doses"]))
        exact = {**HALF, "target": "2:00:00"}
        self.assertEqual(2, len(self.proposal(exact, 70)["doses"]))

    def test_without_a_weight_there_is_no_proposal_and_a_confirmed_line_is_carried(
        self,
    ):
        self.assertEqual({"status": "no_weight"}, self.proposal(MARATHON, None))
        line = {"doses": [{"kind": "pre", "mg": 200, "minutes_from_start": -60}]}
        caffeine = race_plan(MARATHON, {"value": 70}, line)["caffeine"]
        self.assertEqual(line, caffeine["confirmed"])
        self.assertEqual(200, caffeine["efsa_single_dose_mg"])
        self.assertIsNone(race_plan(MARATHON, {"value": 70})["caffeine"]["confirmed"])

    def test_a_confirmed_line_is_checked_against_todays_weight(self):
        # 420 mg is 6.0 mg/kg at 70 kg and 6.2 mg/kg at 68 kg.
        line = {"doses": [{"kind": "pre", "mg": 420, "minutes_from_start": -60}]}
        for kg, per_kg, above in ((70, 6.0, False), (68, 6.2, True), (80, 5.2, False)):
            with self.subTest(kg=kg):
                caffeine = race_plan(MARATHON, {"value": kg}, line)["caffeine"]
                self.assertEqual(
                    {"weight_kg": kg, "mg_per_kg": per_kg, "above_limit": above},
                    caffeine["confirmed_now"],
                )
        self.assertEqual(6, caffeine["max_mg_per_kg"])
        # Nothing to check without a line or a weight.
        self.assertIsNone(
            race_plan(MARATHON, {"value": 70})["caffeine"]["confirmed_now"]
        )
        self.assertIsNone(race_plan(MARATHON, None, line)["caffeine"]["confirmed_now"])


def pre(mg, minutes=-60):
    return {"kind": "pre", "mg": mg, "minutes_from_start": minutes}


def late(mg, minutes=140):
    return {"kind": "late", "mg": mg, "minutes_from_start": minutes}


class RaceCaffeineServiceTests(unittest.TestCase):
    def setUp(self):
        self.manager = temp_database(self, "caffeine.db", schema=True)
        self.weight = {"value": 70, "source": "Garmin"}
        competitions = CompetitionService(
            self.manager,
            CompetitionRepository(),
            lambda: "2026-12-01T08:00:00+00:00",
            lambda: date(2026, 12, 1),
        )
        self.competition_id = competitions.save(
            {
                "name": "Marathon",
                "event_date": "2027-04-18",
                "sport": "Run",
                "priority": "A",
                "target": "3:30:00",
            }
        )["competition"]["id"]
        self.service = RaceCaffeineService(
            self.manager,
            KeyValueRepository(lambda: "2026-12-01T08:00:00+00:00"),
            lambda: "2026-12-01T08:00:00+00:00",
            lambda: competitions,
            lambda: self.weight,
        )

    def test_a_confirmation_stores_the_line_and_the_plan_and_readiness_carry_it(self):
        self.assertIsNone(self.service.confirmed(self.competition_id))
        saved = self.service.save(self.competition_id, [late(110), pre(210)])
        stored = self.service.confirmed(self.competition_id)
        self.assertEqual(saved["caffeine"], stored)
        # Sorted by time; 320 mg of 70 kg is 4.6 mg/kg.
        self.assertEqual([-60, 140], [d["minutes_from_start"] for d in stored["doses"]])
        self.assertEqual((70.0, 4.6), (stored["weight_kg"], stored["mg_per_kg"]))
        competition = {**MARATHON, "id": self.competition_id}
        plan = race_plan(competition, self.weight, stored)
        self.assertEqual(stored, plan["caffeine"]["confirmed"])
        # The readiness takes the race plan whole, so the MCP race pack carries it.
        read = Mock(return_value={"competitions": [competition]})
        readiness = race_readiness(
            read,
            lambda _id: plan,
            lambda rows: rows,
            date(2027, 4, 1),
            self.competition_id,
        )
        self.assertEqual(stored, readiness["race_plan"]["caffeine"]["confirmed"])
        with self.manager.reader() as db:
            (row,) = db.execute(
                "SELECT entity_type, entity_id, action FROM change_history "
                "WHERE entity_type = 'race_caffeine'"
            ).fetchall()
        self.assertEqual(
            ("race_caffeine", self.competition_id, "create"), tuple(row.values())
        )

    def test_the_proposal_of_the_longest_race_can_be_confirmed(self):
        # A race lasts at most 7 days (604800 s); its late dose falls at two
        # thirds, 6720 min after the start, and must still be accepted.
        longest = {**MARATHON, "target": "", "planned_duration_s": 604800}
        proposal = race_plan(longest, self.weight)["caffeine"]["proposal"]
        self.assertEqual(6720, proposal["doses"][1]["minutes_from_start"])
        doses = [
            {k: d[k] for k in ("kind", "mg", "minutes_from_start")}
            for d in proposal["doses"]
        ]
        saved = self.service.save(self.competition_id, doses)
        self.assertEqual(6720, saved["caffeine"]["doses"][1]["minutes_from_start"])
        with self.assertRaises(AppError):
            self.service.save(self.competition_id, [pre(210), late(110, 10081)])

    def test_more_than_six_mg_per_kg_is_refused_and_nothing_is_stored(self):
        # 6 x 70 kg = 420 mg is allowed, 430 mg is not.
        self.service.save(self.competition_id, [pre(420)])
        for doses in ([pre(430)], [pre(300), late(130)], [pre(400), late(30)]):
            with self.subTest(doses=doses), self.assertRaises(AppError) as refused:
                self.service.save(self.competition_id, doses)
            self.assertEqual(
                (400, "caffeine_above_limit"),
                (refused.exception.status, refused.exception.reason),
            )
        self.assertEqual(
            420, self.service.confirmed(self.competition_id)["doses"][0]["mg"]
        )

    def test_malformed_doses_a_missing_weight_and_an_unknown_race_are_refused(self):
        for doses in (None, [], [pre(100), late(50), pre(10)], [pre(100), pre(50)],
                      [{"kind": "x", "mg": 100, "minutes_from_start": 0}],
                      [pre(0)], [pre(-5)], [pre(True)], [pre("100")], [pre(100, 99999)], ["pre"], [pre(100, 140)], [late(50, -10)]):  # fmt: skip
            with self.subTest(doses=doses), self.assertRaises(AppError) as refused:
                self.service.save(self.competition_id, doses)
            self.assertEqual(400, refused.exception.status)
        self.weight = None
        with self.assertRaises(AppError) as refused:
            self.service.save(self.competition_id, [pre(100)])
        self.assertEqual("no_weight", refused.exception.reason)
        self.weight = {"value": 70}
        with self.assertRaises(AppError) as unknown:
            self.service.save(str(uuid.uuid4()), [pre(100)])
        self.assertEqual(404, unknown.exception.status)
        self.assertIsNone(self.service.confirmed(self.competition_id))

    def test_an_edit_and_a_removal_are_recorded_and_undo_puts_them_back(self):
        history = {"race_caffeine": self.service}

        def changed(write):
            with change_history.collect_changes() as changes:
                write()
            return changes

        def undo(changes):
            service = HistoryUndoService(
                self.manager,
                ChangeHistoryService(self.manager, None, record_services=history),
                *(None,) * 6,
                record_services=history,
                profile_mutation_coordinator=threading.RLock(),
            )
            with self.manager.unit_of_work() as db:
                service.apply_many(db, changes)

        first = changed(lambda: self.service.save(self.competition_id, [pre(210)]))
        edit = changed(lambda: self.service.save(self.competition_id, [pre(180)]))
        removed = changed(lambda: self.service.remove(self.competition_id))
        self.assertIsNone(self.service.confirmed(self.competition_id))
        undo(removed)
        self.assertEqual(
            180, self.service.confirmed(self.competition_id)["doses"][0]["mg"]
        )
        undo(edit)
        restored = self.service.confirmed(self.competition_id)
        self.assertEqual(
            (210, 3.0), (restored["doses"][0]["mg"], restored["mg_per_kg"])
        )
        undo(first)
        self.assertIsNone(self.service.confirmed(self.competition_id))
        with self.assertRaises(AppError) as empty:
            self.service.remove(self.competition_id)
        self.assertEqual(404, empty.exception.status)


if __name__ == "__main__":
    unittest.main()
