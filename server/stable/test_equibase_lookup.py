from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from stable.models import (
    HistoricalRaceEventTarget,
    OperationLog,
    RaceEvent,
    RaceEventResult,
    RaceLiveHostBudget,
    RaceSeries,
)


class EquibaseLookupTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_superuser(username="chart-editor")
        cls.event = RaceEvent.objects.create(
            year=2024,
            slug="elkhorn",
            original_name="Elkhorn Stakes",
            country_region="united_states",
            racecourse="Keeneland",
            local_date=date(2024, 4, 20),
            status="finished",
        )
        series = RaceSeries.objects.create(
            key="elkhorn",
            canonical_name_original="Elkhorn S",
            country_region="united_states",
            review_status="approved",
        )
        cls.target = HistoricalRaceEventTarget.objects.create(
            race_series=series,
            year=2024,
            country_region="united_states",
            original_name="Elkhorn S",
            racecourse="Keeneland",
            local_date=date(2024, 4, 20),
            resolution_status="source_unavailable",
        )

    def setUp(self):
        self.client.force_login(self.staff)

    def lookup(self, obj):
        return reverse(f"admin:stable_{obj._meta.model_name}_equibase_lookup", args=[obj.pk])

    def test_details_lead_to_local_form_and_only_post_issues_official_chart(self):
        for obj in (self.event, self.target):
            detail = reverse(f"admin:stable_{obj._meta.model_name}_change", args=[obj.pk])
            self.assertContains(self.client.get(detail), self.lookup(obj))
            self.assertNotContains(self.client.get(self.lookup(obj)), "https://www.equibase.com")
        self.assertFalse(RaceLiveHostBudget.objects.exists())
        with patch("requests.sessions.Session.request", side_effect=AssertionError("server HTTP")):
            response = self.client.post(self.lookup(self.target), {"track": "KEE", "race_number": 8})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(
            response["Location"],
            "https://www.equibase.com/premium/chartEmb.cfm?track=KEE&raceDate=04/20/2024&cy=USA&rn=8",
        )
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertEqual(OperationLog.objects.filter(action_type="equibase_chart_lookup").count(), 1)

    def test_shared_cooldown_includes_other_races_and_expires(self):
        self.client.post(self.lookup(self.event), {"track": "KEE", "race_number": 8})
        self.target.local_date = date(2024, 4, 21)
        self.target.save()
        response = self.client.post(self.lookup(self.target), {"track": "KEE", "race_number": 6})
        self.assertEqual(response.status_code, 429)
        self.assertNotIn("Location", response)
        budget = RaceLiveHostBudget.objects.get(host="www.equibase.com")
        self.assertEqual(budget.min_interval_ms, 3_600_000)
        remaining = budget.next_allowed_at - timezone.now()
        self.assertGreater(remaining, timedelta(minutes=59))
        self.assertLessEqual(remaining, timedelta(hours=1))
        RaceLiveHostBudget.objects.filter(pk=budget.pk).update(
            next_allowed_at=timezone.now() - timedelta(seconds=1)
        )
        self.assertEqual(
            self.client.post(self.lookup(self.target), {"track": "KEE", "race_number": 6}).status_code,
            303,
        )

    def test_weekly_budget_uses_last_lookup_as_start_of_hour(self):
        week = timedelta(days=7)
        for elapsed, status in ((timedelta(minutes=30), 429), (timedelta(hours=1), 303)):
            with self.subTest(elapsed=elapsed):
                last_lookup = timezone.now() - elapsed
                budget, _ = RaceLiveHostBudget.objects.update_or_create(
                    host="www.equibase.com",
                    defaults={"min_interval_ms": 604_800_000, "next_allowed_at": last_lookup + week},
                )
                response = self.client.post(self.lookup(self.event), {"track": "KEE", "race_number": 8})
                self.assertEqual(response.status_code, status)
                budget.refresh_from_db()
                self.assertEqual(budget.min_interval_ms, 3_600_000)
                if status == 429:
                    self.assertEqual(budget.next_allowed_at, last_lookup + timedelta(hours=1))

    def test_ineligible_and_invalid_requests_never_reserve(self):
        for payload in ({"track": "CD", "race_number": 8}, {"track": "KEE", "race_number": 0}):
            self.assertNotIn("Location", self.client.post(self.lookup(self.event), payload))
        self.event.source_refs = {
            "us_target_v1": {"venue": "KEE", "local_date": "2024-04-20", "source_race_id": "8"}
        }
        self.event.save()
        self.assertNotIn(
            "Location", self.client.post(self.lookup(self.event), {"track": "KEE", "race_number": 7})
        )
        RaceEventResult.objects.create(event=self.event, finish_position=1, horse_name="Silver Knott")
        self.assertNotIn(
            "Location", self.client.post(self.lookup(self.event), {"track": "KEE", "race_number": 8})
        )
        for attr, value in (
            ("expectation_status", "cancelled"),
            ("country_region", "france"),
            ("local_date", date(2099, 1, 1)),
        ):
            with self.subTest(attr=attr):
                HistoricalRaceEventTarget.objects.filter(pk=self.target.pk).update(**{attr: value})
                self.assertNotIn(
                    "Location",
                    self.client.post(self.lookup(self.target), {"track": "KEE", "race_number": 8}),
                )
                HistoricalRaceEventTarget.objects.filter(pk=self.target.pk).update(
                    **{attr: getattr(self.target, attr)}
                )
        self.assertFalse(RaceLiveHostBudget.objects.exists())

    def test_existing_chart_or_corrupt_archive_never_uses_network_slot(self):
        from hashlib import sha256

        body = b"%PDF-1.4\narchived test chart\n%%EOF"
        with TemporaryDirectory() as root, self.settings(RACE_DATA_RAW_ARTIFACT_ROOTS=(root,)):
            digest = sha256(body).hexdigest()
            self.target.source_refs = {
                "official_result_chart": {
                    "provider": "equibase",
                    "sha256": digest,
                    "race_number": 8,
                    "url": "https://www.equibase.com/premium/chartEmb.cfm?rn=8&cy=USA&track=KEE&raceDate=04%2F20%2F2024",
                }
            }
            self.target.save()
            path = Path(root) / "equibase" / (digest + ".pdf")
            path.parent.mkdir()
            for contents, expected in ((body, 200), (b"broken", 409)):
                path.write_bytes(contents)
                response = self.client.post(self.lookup(self.target), {"track": "KEE", "race_number": 8})
                self.assertEqual(response.status_code, expected)
                if expected == 200:
                    self.assertEqual(response.content, body)
                    self.assertEqual(response["Content-Type"], "application/pdf")
                self.assertFalse(RaceLiveHostBudget.objects.exists())
            self.assertNotIn(
                "Location",
                self.client.post(self.lookup(self.target), {"track": "KEE", "race_number": 7}),
            )
            self.assertFalse(RaceLiveHostBudget.objects.exists())

    def test_bindings_on_linked_target_and_event_are_both_respected(self):
        self.target.event = self.event
        self.target.source_refs = {
            "us_target_v1": {"venue": "KEE", "local_date": "2024-04-20", "source_race_id": "8"}
        }
        self.target.save()
        for obj in (self.event, self.target):
            self.assertNotIn(
                "Location", self.client.post(self.lookup(obj), {"track": "KEE", "race_number": 7})
            )
        self.event.source_refs = {"track_code": "CD"}
        self.event.save()
        self.assertEqual(
            self.client.post(self.lookup(self.target), {"track": "KEE", "race_number": 8}).status_code,
            404,
        )
        self.assertFalse(RaceLiveHostBudget.objects.exists())

    def test_conflicting_linked_archive_url_rejects_both_entries(self):
        from stable.services.equibase_lookup import official_chart_url

        self.target.event = self.event
        for obj, number in ((self.target, 8), (self.event, 7)):
            obj.source_refs = {
                "official_result_chart": {
                    "provider": "equibase",
                    "sha256": "a" * 64,
                    "url": official_chart_url(obj.local_date, "KEE", number),
                }
            }
            obj.save()
        for obj in (self.event, self.target):
            self.assertEqual(
                self.client.post(self.lookup(obj), {"track": "KEE", "race_number": 8}).status_code, 409
            )
        self.assertFalse(RaceLiveHostBudget.objects.exists())

    def test_audited_duplicate_is_ineligible(self):
        from stable.models import RaceEventProductCanonicalLink

        canonical = RaceEvent.objects.create(
            year=2024,
            slug="canonical",
            country_region="united_states",
            racecourse="Keeneland",
            local_date=date(2024, 4, 20),
            status="finished",
        )
        RaceEventResult.objects.create(event=canonical, finish_position=1, horse_name="Silver Knott")
        RaceEventProductCanonicalLink.objects.create(
            duplicate_event=self.event,
            canonical_event=canonical,
            identity_sha256="a" * 64,
            manifest_sha256="b" * 64,
            approved_by=self.staff,
            approved_at=timezone.now(),
        )
        self.assertEqual(
            self.client.post(self.lookup(self.event), {"track": "KEE", "race_number": 8}).status_code,
            404,
        )
        self.assertFalse(RaceLiveHostBudget.objects.exists())

    def test_permission_and_csrf_required_to_consume_budget(self):
        from django.contrib.auth.models import Permission
        from django.test import Client

        url = self.lookup(self.target)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.staff)
        self.assertEqual(protected.post(url, {"track": "KEE", "race_number": 8}).status_code, 403)
        viewer = get_user_model().objects.create_user(username="chart-viewer", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_historicalraceeventtarget"))
        self.client.force_login(viewer)
        self.assertEqual(self.client.post(url, {"track": "KEE", "race_number": 8}).status_code, 403)
        self.assertFalse(RaceLiveHostBudget.objects.exists())


@skipUnless(connection.vendor == "postgresql", "需要 PostgreSQL 行锁")
class EquibaseParallelLookupTests(TransactionTestCase):
    def test_two_sessions_starting_with_empty_budget_issue_one_lookup(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from stable.services.equibase_lookup import reserve_chart

        record = RaceEvent.objects.create(
            year=2024,
            slug="parallel",
            original_name="Elkhorn S",
            country_region="united_states",
            racecourse="Keeneland",
            local_date=date(2024, 4, 20),
            status="finished",
        )
        barrier = Barrier(2)

        def reserve():
            try:
                barrier.wait(timeout=10)
                return reserve_chart(record=record, track="KEE", race_number=8, user=None)[0]
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(reserve) for _ in range(2)]
            self.assertEqual(sum(bool(f.result(timeout=12)) for f in futures), 1)
        self.assertEqual(OperationLog.objects.filter(action_type="equibase_chart_lookup").count(), 1)
