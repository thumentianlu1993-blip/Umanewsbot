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
