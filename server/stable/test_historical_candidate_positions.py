from django.test import TestCase

from stable.models import RaceEvent
from stable.services.race_events import _replace_results


class HistoricalCandidatePositionsTests(TestCase):
    def test_official_positions_survive_unique_storage_order(self):
        event = RaceEvent.objects.create(year=2026, slug="rank-test", original_name="Rank test")
        rows = [
            {"horse_name": "Winner", "finish_position": 1},
            {"horse_name": "Second", "finish_position": 2, "source_refs": {"official_finish_position": 2}},
            {"horse_name": "Joint second", "finish_position": 3, "source_refs": {"official_finish_position": 2}},
            {"horse_name": "Pulled up", "finish_position": 4, "running_status": "pulled_up",
             "source_refs": {"official_finish_position": None}},
        ]
        _replace_results(event, rows)
        self.assertEqual(list(event.results.order_by("finish_position").values_list(
            "finish_position", "official_finish_position", "running_status"
        )), [(1, 1, ""), (2, 2, "dead_heat"), (3, 2, "dead_heat"), (4, None, "pulled_up")])

    def test_reference_rank_stays_reported_and_storage_only_row_stays_unranked(self):
        event = RaceEvent.objects.create(year=2026, slug="reference-test", original_name="Reference")
        _replace_results(event, [
            {"horse_name": "Reported", "finish_position": 1, "source_refs": {"official_finish_position": 1}},
            {"horse_name": "Unknown", "finish_position": 2},
        ], source_name="sporting_life")
        self.assertEqual(list(event.results.values_list("reported_finish_position", "official_finish_position")),
                         [(1, None), (None, None)])

    def test_invalid_numeric_source_does_not_replace_existing_rows(self):
        event = RaceEvent.objects.create(year=2026, slug="invalid-test", original_name="Invalid")
        existing = event.results.create(finish_position=1, horse_name="Original")
        with self.assertRaises(ValueError):
            _replace_results(event, [
                {"horse_name": "Sentinel", "finish_position": 1, "source_refs": {"official_finish_position": 1007}}
            ], source_name="sporting_life")
        self.assertEqual(list(event.results.values_list("pk", flat=True)), [existing.pk])

    def test_legacy_pdf_order_and_invalid_tie_are_rejected(self):
        from stable.services.historical_candidate_positions import historical_result_positions

        ordered = [{"finish_position": i, "source_refs": {"official_finish_position": n}}
                   for i, n in enumerate((1, 1, 2), 1)]
        with self.assertRaisesMessage(ValueError, "invalid_position_after_dead_heat"):
            historical_result_positions(ordered, "jra_official_result_page")
        with self.assertRaisesMessage(ValueError, "equibase_chart_requires_verified_fin_column"):
            historical_result_positions(ordered, "equibase_pdf_chart")

    def test_third_party_or_explicit_empty_official_rank_cannot_leak_from_refs(self):
        from stable.services.historical_candidate_positions import historical_result_positions
        from stable.services.race_information_display import _position

        row = {"finish_position": 1, "source_refs": {"official_finish_position": 1}}
        parsed, = historical_result_positions([row], "just_horse_racing_results")
        self.assertEqual(parsed["reported_finish_position"], 1)
        self.assertIsNone(parsed["source_refs"]["official_finish_position"])
        parsed, = historical_result_positions([{**row, "official_finish_position": None}],
                                              "jra_official_result_page")
        self.assertIsNone(parsed["official_finish_position"])
        self.assertEqual(_position(parsed).state, "missing")


    def test_complete_tied_ranks_include_non_finishers(self):
        from stable.services.historical_candidate_positions import historical_result_positions
        rows = [{"reported_finish_position": rank} for rank in (1, 1, 4, 4)]
        fallen = {"running_status": "fell", "reported_finish_position": None}
        with self.assertRaisesMessage(ValueError, "invalid_position_after_dead_heat"):
            historical_result_positions(rows + [fallen], "equibase_pdf_chart")
        self.assertIsNone(historical_result_positions([fallen], "equibase_pdf_chart")[0]["reported_finish_position"])
