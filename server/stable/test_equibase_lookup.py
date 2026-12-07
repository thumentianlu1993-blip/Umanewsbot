from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone as tz
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection, connections
from django.test import TestCase, TransactionTestCase
from django.urls import NoReverseMatch, reverse

from stable.models import OperationLog, RaceEvent, RaceEventResult, RaceLiveHostBudget
from stable.services import equibase_lookup as eq

NOW = datetime(2026, 11, 21, 18, tzinfo=tz.utc)


def event(number=8):
    return RaceEvent.objects.create(
        year=2026,
        slug=f"chart-{number}",
        original_name="Example Stakes",
        country_region="united_states",
        racecourse="Keeneland",
        timezone_name="America/New_York",
        status="scheduled",
        local_date=NOW.date(),
        race_datetime=NOW - timedelta(minutes=35),
        source_refs={
            "us_target_v1": {
                "provider": "toba",
                "candidate_key": f"bound-{number}",
                "venue": "KEE",
                "local_date": NOW.date().isoformat(),
                "source_race_id": str(number),
                "race_name": "Example Stakes",
            }
        },
    )


class AutomaticChartTests(TestCase):
    def test_no_manual_query_route(self):
        for model in ("raceevent", "historicalraceeventtarget"):
            with self.assertRaises(NoReverseMatch):
                reverse(f"admin:stable_{model}_equibase_lookup", args=[1])

    def test_first_lookup_window_and_stop_conditions(self):
        race = event()
        self.assertIsNone(eq.chart_target(race, NOW - timedelta(microseconds=1)))
        self.assertEqual(eq.chart_target(race, NOW), ("KEE", 8))
        for status in ("postponed", "cancelled"):
            race.status = status
            self.assertIsNone(eq.chart_target(race, NOW))
        race.status = "finished"
        self.assertIsNone(eq.chart_target(race, NOW + timedelta(days=7)))
        RaceEventResult.objects.create(
            event=race, horse_name="Winner", finish_position=1, is_confirmed=True
        )
        self.assertIsNone(eq.chart_target(race, NOW))

    def test_two_clocks_use_last_admitted_attempt_and_skip_rejected_requests(self):
        a, b = event(), event(9)
        for race, minutes, ok in [
            (a, 0, True),
            (b, 29, False),
            (b, 30, True),
            (a, 59, False),
            (a, 60, True),
        ]:
            with self.subTest(race=race.pk, minutes=minutes):
                with patch.object(
                    eq, "database_now", return_value=NOW + timedelta(minutes=minutes)
                ):
                    if ok:
                        self.assertTrue(
                            eq.reserve_chart(
                                race,
                                "KEE",
                                int(race.source_refs["us_target_v1"]["source_race_id"]),
                            ).reserved
                        )
                    else:
                        with self.assertRaisesRegex(ValueError, "cooldown"):
                            eq.reserve_chart(
                                race,
                                "KEE",
                                int(race.source_refs["us_target_v1"]["source_race_id"]),
                            )
        self.assertEqual(
            OperationLog.objects.filter(action_type="equibase_chart_lookup").count(), 3
        )

    def test_private_chart_preserves_original_acquisition_clock_and_checks_digest(self):
        import hashlib
        from pathlib import Path
        from tempfile import TemporaryDirectory

        race = event()
        data = b"%PDF-sample"
        digest = hashlib.sha256(data).hexdigest()
        ref = dict(provider="equibase", url=eq.pdf_url(race.local_date, "KEE", 8),
                   sha256=digest, fetched_at=NOW.isoformat())
        race.source_refs["official_result_chart"] = ref
        with TemporaryDirectory() as folder, self.settings(RACE_DATA_RAW_ARTIFACT_ROOTS=(folder,)):
            path = Path(folder) / "equibase" / (digest + ".pdf")
            path.parent.mkdir()
            path.write_bytes(data)
            self.assertEqual(eq.archived_chart(race, "KEE", 8), (data, NOW, ref["url"]))
            ref.pop("fetched_at")
            self.assertIsNone(eq.archived_chart(race, "KEE", 8))
            path.write_bytes(b"%PDF-other")
            with self.assertRaisesRegex(ValueError, "校验"):
                eq.archived_chart(race, "KEE", 8)

    def test_actual_finish_takes_precedence_over_estimate_and_missing_time_skips(self):
        race = event()
        race.source_refs["us_race_metadata"] = dict(
            external_race_id=f"KEE:{race.local_date}:8",
            off_time=(NOW - timedelta(minutes=32)).isoformat(),
            winning_time="2:30.00",
        )
        self.assertIsNone(eq.chart_target(race, NOW))
        self.assertEqual(eq.chart_target(race, NOW + timedelta(seconds=30)), ("KEE", 8))
        race.race_datetime = None
        race.source_refs.pop("us_race_metadata")
        self.assertIsNone(eq.chart_target(race, NOW))

    def test_linked_historical_occurrence_disagreement_skips_chart(self):
        from stable.models import HistoricalRaceEventTarget
        race = event()
        HistoricalRaceEventTarget(event=race, country_region=race.country_region, local_date=race.local_date,
            racecourse=race.racecourse, expectation_status="held",
            source_refs={"us_target_v1": {"venue": "KEE", "race_number": 7}})
        self.assertIsNone(eq.chart_target(race, NOW, f"KEE:{race.local_date}:8"))

    def test_delayed_actual_start_without_winning_time_uses_five_minutes(self):
        race = event()
        race.source_refs["us_race_metadata"] = dict(external_race_id=f"KEE:{race.local_date}:8",
            off_time=(NOW - timedelta(minutes=5)).isoformat())
        self.assertIsNone(eq.chart_target(race, NOW + timedelta(minutes=29, seconds=59)))
        self.assertEqual(eq.chart_target(race, NOW + timedelta(minutes=30)), ("KEE", 8))

    def test_repeated_attempt_uses_later_of_both_deadlines(self):
        a, b = event(), event(9)
        for race, n, minutes, ok in [
            (a, 8, 0, True),
            (b, 9, 45, True),
            (a, 8, 60, False),
            (a, 8, 75, True),
        ]:
            with patch.object(
                eq, "database_now", return_value=NOW + timedelta(minutes=minutes)
            ):
                if ok:
                    self.assertTrue(eq.reserve_chart(race, "KEE", n).reserved)
                else:
                    with self.assertRaisesRegex(ValueError, "cooldown"):
                        eq.reserve_chart(race, "KEE", n)

    def test_old_manual_query_counts_for_both_clocks(self):
        a, b = event(), event(9)
        RaceLiveHostBudget.objects.create(
            host=eq.HOST,
            min_interval_ms=3600000,
            next_allowed_at=NOW + timedelta(minutes=30),
        )
        OperationLog.objects.create(
            action_type="equibase_chart_lookup",
            target_type="historicalraceeventtarget",
            target_id="123",
            detail=f"KEE {a.local_date} Race 8",
            created_at=NOW - timedelta(minutes=30),
        )
        with patch.object(eq, "database_now", return_value=NOW):
            with self.assertRaisesRegex(ValueError, "cooldown"):
                eq.reserve_chart(a, "KEE", 8)
            self.assertTrue(eq.reserve_chart(b, "KEE", 9).reserved)


@skipUnless(connection.vendor == "postgresql", "需要 PostgreSQL 行锁")
class EquibaseParallelLookupTests(TransactionTestCase):
    def test_concurrent_different_races_only_one_leaves(self):
        a, b = event(), event(9)
        barrier = Barrier(2)

        def run(race, n):
            try:
                barrier.wait(timeout=10)
                return eq.reserve_chart(race, "KEE", n).reserved
            except ValueError as exc:
                self.assertEqual(str(exc), "equibase_cooldown")
                return False
            finally:
                connections.close_all()

        with (
            patch.object(eq, "database_now", return_value=NOW),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            futures = [pool.submit(run, a, 8), pool.submit(run, b, 9)]
            self.assertEqual(sum(f.result(timeout=15) for f in futures), 1)


class ChartParsingTests(TestCase):
    def test_verified_title_alias_is_symmetric(self):
        from stable.services.equibase_chart import title_key
        self.assertEqual(title_key("KEE", "VISITLEX ELKHORN S."), title_key("KEE", "Elkhorn Stakes"))
        self.assertNotEqual(title_key("PIM", "Miss Preakness Stakes"), title_key("PIM", "Preakness S."))

    def test_wrapped_scratch_section_includes_all_horses(self):
        from stable.services.equibase_chart import _scratched_horses

        section = ("Scratched Horse(s): Example Bay (Trainer), Silent Tactic (Veterinarian),\n"
                   "The Puma (Trainer)\nTotal WPS Pool: $1,000\nPgm Horse Win Place")
        self.assertEqual(_scratched_horses(section), ["Example Bay", "Silent Tactic", "The Puma"])
        with self.assertRaisesRegex(ValueError, "scratch_entry_incomplete"):
            _scratched_horses("Scratched Horse(s): Example Bay (Trainer), Silent Tactic\nTotal WPS Pool: $100")

    def test_official_identity_and_roster_required(self):
        from pathlib import Path
        from datetime import date
        from stable.services.equibase_chart import parse_pdf

        raw = (
            Path(__file__).parent / "fixtures/us_flat_results/equibase-synthetic.pdf"
        ).read_bytes()
        args = dict(
            day=date(2026, 11, 7),
            track="CD",
            number=8,
            race_name="River City Stakes",
            card=[
                ("1", "Example Grey"),
                ("2", "Example Bay"),
                ("3", "Example Chestnut"),
            ],
        )
        rows, winning = parse_pdf(raw, **args)
        self.assertEqual(winning, "1:40.20")
        suffix_card = [(n, h + " (IRE)" if n == "2" else h) for n, h in args["card"]]
        checked, _ = parse_pdf(raw, **{**args, "card": suffix_card})
        self.assertEqual(checked[0]["horse_name"], "Example Bay (IRE)")
        self.assertEqual(
            [(r["number"], r["reported_finish_position"]) for r in rows],
            [("2", 1), ("1", 2), ("3", None)],
        )
        for overrides in (
            {"number": 7},
            {"track": "KEE"},
            {"day": NOW.date()},
            {"race_name": "Other Stakes"},
            {"race_name": "River Stakes"},
            {"race_name": "City Stakes"},
            {"card": args["card"][:2]},
            {"card": []},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                parse_pdf(raw, **{**args, **overrides})
        with self.assertRaisesRegex(ValueError, "not_pdf"):
            parse_pdf(b"<html>denied</html>", **args)

    def test_missing_baseline_or_duplicate_horse_cannot_publish(self):
        from pathlib import Path
        from datetime import date
        from stable.services.equibase_chart import parse_pdf

        raw = (Path(__file__).parent / "fixtures/us_flat_results/equibase-synthetic.pdf").read_bytes()
        raw = raw.replace(b"Scratched Horse", b"Unrelated Field")
        args = dict(day=date(2026, 11, 7), track="CD", number=8, race_name="River City Stakes",
                    card=[], starter_count=2)
        for malformed in (raw.replace(b"406 679 Td (2)", b"406 679 Td ( )"),
                          raw.replace(b"Example Grey", b"Example Bay ")):
            with self.subTest(), self.assertRaises(ValueError):
                parse_pdf(malformed, **args)

    def test_conflicting_explicit_horse_origins(self):
        from stable.services.us_flat_results import same_horse_name

        self.assertTrue(same_horse_name("Example Bay (IRE)", "Example Bay"))
        self.assertTrue(same_horse_name("Example Bay-Ire", "Example Bay (IRE)"))
        self.assertFalse(same_horse_name("Example Bay (IRE)", "Example Bay (GB)"))

    def test_independent_starter_count_and_no_unbound_scratches(self):
        from pathlib import Path
        from datetime import date
        from stable.services.equibase_chart import parse_pdf

        raw = (
            Path(__file__).parent / "fixtures/us_flat_results/equibase-synthetic.pdf"
        ).read_bytes()
        args = dict(
            day=date(2026, 11, 7),
            track="CD",
            number=8,
            race_name="River City Stakes",
            card=[],
        )
        with self.assertRaisesRegex(ValueError, "scratches_mismatch"):
            parse_pdf(raw, **args, starter_count=2)
        no_scratches = raw.replace(b"Scratched Horse", b"Unrelated Field")
        rows, _ = parse_pdf(no_scratches, **args, starter_count=2)
        self.assertEqual([row["number"] for row in rows], ["2", "1"])
        with self.assertRaisesRegex(ValueError, "card_missing"):
            parse_pdf(no_scratches, **args, starter_count=3)


class ChartTransportTests(TestCase):
    def test_failed_get_consumes_both_clocks_and_denial_preserves_regional_capacity(
        self,
    ):
        from tempfile import TemporaryDirectory
        from unittest.mock import MagicMock
        from django.test import override_settings
        from stable.models import RaceDataTransportCapacityLedger
        from stable.services.race_pre_race import _fetch_bounded_html
        from stable.test_race_data_sync_providers import RaceDataTransportCapacityTests

        a, b = event(), event(9)
        capacity = dict(RaceDataTransportCapacityTests._overridden_settings)
        capacity["RACE_DATA_RAW_ARTIFACT_ROOTS"] = (
            self.enterContext(TemporaryDirectory()),
        )
        self.enterContext(override_settings(**capacity))
        response = MagicMock(status_code=200, headers={"Content-Type": "text/html"})
        response.__enter__.return_value = response

        def fetch(race, number, when):
            return _fetch_bounded_html(
                eq.pdf_url(race.local_date, "KEE", number),
                now=when,
                provider="us_racing",
                region="united_states",
                validator=lambda url: None,
                enabled=lambda: True,
                binary=True,
                pdf_only=True,
                reserve_request=lambda host: eq.reserve_chart(race, "KEE", number),
            )

        with (
            patch("django.utils.timezone.now", return_value=NOW),
            patch.object(eq, "database_now", return_value=NOW),
            patch("requests.get", return_value=response) as request,
        ):
            with self.assertRaisesRegex(ValueError, "equibase_not_pdf"):
                fetch(a, 8, NOW)
            at_29 = NOW + timedelta(minutes=29)
            with patch.object(eq, "database_now", return_value=at_29), patch("django.utils.timezone.now",return_value=at_29):
                with self.assertRaisesRegex(ValueError, "equibase_cooldown"):
                    fetch(b, 9, at_29)
            self.assertEqual(RaceDataTransportCapacityLedger.objects.get().request_count, 1)
            at_30 = NOW + timedelta(minutes=30)
            # 判断时还差一微秒，记录租约失败时已到截止点，可在该时刻重新领取。
            with patch.object(eq, "database_now", return_value=at_30 - timedelta(microseconds=1)), patch("django.utils.timezone.now", return_value=at_30):
                with self.assertRaisesRegex(ValueError, "equibase_cooldown"):
                    fetch(b, 9, at_30)
            with patch.object(eq, "database_now",return_value=at_30), patch("django.utils.timezone.now",return_value=at_30):
                with self.assertRaisesRegex(ValueError, "equibase_not_pdf"):
                    fetch(b, 9, at_30)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(OperationLog.objects.count(), 2)
        self.assertEqual(RaceDataTransportCapacityLedger.objects.get().request_count, 2)
