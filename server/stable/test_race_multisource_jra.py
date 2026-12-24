from stable import test_race_multisource_identity as fixtures
from pathlib import Path
from unittest.mock import patch
from datetime import timedelta
from django.test import TestCase, override_settings
from stable import models
from stable.test_race_multisource_identity import policy_payload, NOW
from stable.services.race_data_source_adapters import (
    parse_multisource_policy,
    fetch_bound_observation,
    run_multisource_claim,
)
from stable.services.race_data_sync_enrollment import attach_multisource_observation
from stable.services.race_data_sync_control import claim_due_enrollments
from stable.services.race_pre_race import baseline, parse_jra_card

CARD = "https://www.jra.go.jp/JRADB/accessD.html?CNAME=pw01dde0106202604061120260920/D6"
RESULT = (
    "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde0106202604061120260920/92"
)


@override_settings(
    RACE_DATA_MULTISOURCE_APPLY_ENABLED=True,
    RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED=True,
    RACE_DATA_SYNC_ENABLED=True,
    RACE_DATA_SYNC_SCHEDULER_ENABLED=True,
    RACE_DATA_SYNC_ALLOW_NETWORK=True,
    RACE_DATA_SYNC_LIFECYCLE_APPLY_ENABLED=True,
    RACE_DATA_SYNC_RESULT_APPLY_ENABLED=True,
    RACE_DATA_SYNC_RESULT_PUBLIC_ENABLED=True,
    RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED=True,
    RACE_DATA_SYNC_ENABLED_PROVIDERS=("jra",),
    RACE_DATA_SYNC_ENABLED_REGIONS=("japan_jra",),
    RACE_DATA_SYNC_ENABLED_DATA_KINDS=("result",),
)
class JraColdStartTests(TestCase):
    def setUp(self):
        fixtures.IdentityTests.setUp(self)
        self.event.original_name = "産経賞オールカマー"
        self.event.save()
        root = Path(__file__).parent / "fixtures/jra_pre_race"
        self.card = (root / "all_comers_official_card.html").read_text()
        self.result = (root / "all_comers_official_result.html").read_text()
        payload = parse_jra_card(self.card, event=self.event, url=CARD)
        self.candidate = models.RaceEventDataCandidate.objects.create(
            event=self.event,
            module="runners",
            source_name="jra_pre_race_v1",
            source_url=CARD,
            candidate_payload=payload,
            raw_payload={
                "jra_pre_race_v1": {
                    "validated": True,
                    "baseline": baseline(self.event),
                    "raw_sha256": "d" * 64,
                    "stage": "numbered",
                }
            },
            fetched_at=NOW - timedelta(days=1),
        )
        self.policy = parse_multisource_policy(policy_payload(), now=NOW)
        self.loader = patch(
            "stable.services.race_data_source_adapters.load_multisource_policy",
            return_value=self.policy,
        )
        self.loader.start()
        self.addCleanup(self.loader.stop)
        self.clock = patch("django.utils.timezone.now", return_value=NOW)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.calls = []

    def fetch(self, url, **kwargs):
        self.calls.append(url)
        if url == CARD:
            return self.card
        if url == RESULT:
            return self.result
        raise AssertionError(url)

    def enroll(self):
        value = fetch_bound_observation(
            event=self.event, route=self.policy.routes[0], now=NOW, fetcher=self.fetch
        )
        self.assertEqual(value["result_phase"], "official")
        decision = attach_multisource_observation(value, policy=self.policy, now=NOW)
        self.assertEqual(decision.action, "acquired", decision)

    def claim(self):
        return claim_due_enrollments(
            now=NOW,
            batch_size=20,
            ttl_seconds=240,
            enabled_providers=("jra",),
            enabled_regions=("japan_jra",),
            enabled_data_kinds=("result",),
        )[0]

    def _assert_selector_priority(self, *, failures, expected_queue, expected_priority, expired=False):
        from stable.tasks import select_due_race_data_sync_task
        self.enroll()
        if expired:
            self.claim()
        tracking = models.RaceEventLiveTracking.objects.get(event=self.event)
        if expired:
            tracking.claim_expires_at = NOW - timedelta(seconds=1)
            tracking.save(update_fields=("claim_expires_at",))
        tracking.consecutive_failures = failures
        tracking.save(update_fields=("consecutive_failures",))
        with patch("stable.tasks.sync_race_event_provider_task.apply_async") as dispatch, \
                self.captureOnCommitCallbacks(execute=True):
            result = select_due_race_data_sync_task()
        self.assertEqual(result["dispatched"], 1)
        self.assertEqual(dispatch.call_args.kwargs["queue"], expected_queue)
        self.assertEqual(dispatch.call_args.kwargs["priority"], expected_priority)

    def test_selector_sends_new_result_with_lower_message_priority(self):
        self._assert_selector_priority(failures=0, expected_queue="race_realtime", expected_priority=3)

    def test_selector_sends_retry_with_high_message_priority(self):
        self._assert_selector_priority(failures=1, expected_queue="race_realtime_retry", expected_priority=0)

    def test_expired_worker_claim_is_reissued_at_retry_priority(self):
        self._assert_selector_priority(failures=0, expired=True,
                                      expected_queue="race_realtime_retry", expected_priority=0)

    def test_cold_start_result_only_full_chain(self):
        self.enroll()
        self.assertEqual(models.RaceEventIdentityKey.objects.count(), 1)
        self.assertEqual(self.event.runners.count(), 0)
        result = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
        self.assertTrue(result["processed"], result)
        self.event.refresh_from_db()
        self.assertEqual(
            (self.event.status, self.event.results.count(), self.event.runners.count()),
            ("finished", 13, 13),
        )
        self.assertIsNotNone(self.event.result_confirmed_at)
        self.assertEqual(models.RaceEventRevisionPublication.objects.count(), 1)

    def detached_result(self):
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(self.result, "html.parser")
        header = soup.select_one(".race_header")
        table = header.find_parent("table")
        unit = soup.new_tag("div", attrs={"class": "race_result_unit"})
        table.wrap(unit)
        unit.insert(0, header.extract())
        table.caption.string = "レース結果 11レース"
        return soup, table

    def test_detached_result_publishes_from_bound_card(self):
        soup, table = self.detached_result()
        # 同一页还有退款表，同一赛事区域外也可能有带马号的表。
        from copy import deepcopy
        table.parent.insert_before(deepcopy(table))
        table.insert_before(soup.new_tag("table"))
        self.result = str(soup)
        from bs4 import BeautifulSoup
        card = BeautifulSoup(self.card, "html.parser")
        header = card.select_one(".race_header")
        card_table = header.find_parent("table")
        card_table.wrap(card.new_tag("div", id="syutsuba"))
        card_table.insert_before(header.extract())
        card_table.caption.string = "出馬表"
        self.card = str(card)
        self.enroll()
        outcome = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
        self.assertTrue(outcome["processed"], outcome)
        self.event.refresh_from_db()
        self.assertEqual((self.event.status, self.event.results.count()), ("finished", 13))

    def test_detached_result_requires_unique_table_for_header_race(self):
        from copy import deepcopy
        from stable.services.race_data_source_adapters import parse_jra_observation

        for case in ("duplicate", "wrong_number", "outside_unit", "nested_caption"):
            with self.subTest(case=case):
                soup, table = self.detached_result()
                if case == "duplicate":
                    table.insert_after(deepcopy(table))
                elif case == "wrong_number":
                    table.caption.string = "レース結果 10レース"
                elif case == "nested_caption":
                    nested = soup.new_tag("table")
                    nested.append(table.caption.extract())
                    table.select_one("td.horse").append(nested)
                else:
                    table.parent.insert_after(table.extract())
                with self.assertRaisesMessage(ValueError, "jra_roster_missing"):
                    parse_jra_observation(str(soup), url=RESULT, route=self.policy.routes[0], now=NOW)

    def test_header_and_runner_cells_belong_to_the_roster_table(self):
        from bs4 import BeautifulSoup
        from stable.services.race_data_source_adapters import parse_jra_observation

        for url, page in ((CARD, self.card), (RESULT, self.result)):
            for case in ("header_in_data_cell", "nested_runner"):
                with self.subTest(url=url, case=case):
                    soup = BeautifulSoup(page, "html.parser")
                    header = soup.select_one(".race_header")
                    table = header.find_parent("table")
                    first = table.select_one("tbody > tr")
                    if case == "header_in_data_cell":
                        first.td.append(header.extract())
                        with self.assertRaisesMessage(ValueError, "jra_roster_missing"):
                            parse_jra_observation(str(soup), url=url, route=self.policy.routes[0], now=NOW)
                    else:
                        outer = soup.new_tag("tr")
                        first.wrap(outer)
                        first.wrap(soup.new_tag("td"))
                        first.wrap(soup.new_tag("table"))
                        with self.assertRaises(ValueError):
                            parse_jra_observation(str(soup), url=url, route=self.policy.routes[0], now=NOW)

    def test_current_jra_display_mode_links_share_one_strong_identity(self):
        from stable.services.race_data_source_adapters import jra_race_key

        current = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1006202604061120260920/71"
        card = self.card.replace(RESULT, current).replace(
            "pw01sde0106202604061120260920/92", "pw01sde1006202604061120260920/71"
        )
        # 当前实网页同时有往绩及其他比赛的结果链接，只能跟随完整赛事键相同的一条。
        card = card.replace(
            "</body>",
            '<a href="/JRADB/accessS.html?CNAME=pw01sde1006202504071120250921/9A">往绩</a></body>',
        )
        calls = []

        def fetch(url, **kwargs):
            calls.append(url)
            if url == CARD:
                return card
            self.assertEqual(url, current)
            return self.result

        self.assertEqual(jra_race_key(CARD), jra_race_key(current))
        value = fetch_bound_observation(
            event=self.event, route=self.policy.routes[0], now=NOW, fetcher=fetch
        )
        self.assertEqual(calls, [CARD, current])
        self.assertEqual(value["result_phase"], "official")
        self.assertTrue(value["roster_complete"])
        first = attach_multisource_observation(value, policy=self.policy, now=NOW)
        self.assertEqual(first.action, "acquired", first)
        repeat = fetch_bound_observation(
            event=self.event, route=self.policy.routes[0], now=NOW, fetcher=fetch
        )
        again = attach_multisource_observation(repeat, policy=self.policy, now=NOW)
        self.assertEqual(models.RaceDataSyncEnrollment.objects.count(), 1, again)
        self.assertEqual(models.RaceResultSourceIdentity.objects.count(), 1, again)

    def test_jra_identity_rejects_url_header_disagreement_and_duplicate_query(self):
        from stable.services.race_data_source_adapters import (
            parse_jra_observation,
            jra_race_key,
        )

        for url in (
            RESULT.replace("01062026", "01092026"),
            RESULT.replace("01062026", "01062025"),
            RESULT.replace("2026040611", "2026050611"),
            RESULT.replace("2026040611", "2026040711"),
            RESULT.replace("2026040611", "2026040612"),
            RESULT.replace("20260920", "20260921"),
        ):
            with self.subTest(url=url), self.assertRaisesMessage(
                ValueError, "jra_header_url_disagreement"
            ):
                parse_jra_observation(
                    self.result, url=url, route=self.policy.routes[0], now=NOW
                )
        for url in (
            RESULT + "&CNAME=",
            RESULT + "&CNAME=bad",
            RESULT.replace("pw01sde01", "pw01sde99"),
            RESULT.replace("accessS", "accessD"),
        ):
            with self.subTest(url=url), self.assertRaisesMessage(
                ValueError, "jra_identity_invalid"
            ):
                jra_race_key(url)

    def test_stale_old_baseline_cannot_seed(self):
        self.event.original_name = "other"
        self.event.save()
        with self.assertRaisesMessage(ValueError, "source_identity_missing"):
            fetch_bound_observation(
                event=self.event,
                route=self.policy.routes[0],
                now=NOW,
                fetcher=self.fetch,
            )
        self.assertEqual(self.calls, [])

    def test_public_read_survives_write_disabled_and_binding_expiry(self):
        from stable.services.race_events import resolve_race_live_public_read

        self.enroll()
        result = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
        self.assertTrue(result["processed"], result)
        self.event.refresh_from_db()
        with override_settings(
            RACE_DATA_MULTISOURCE_APPLY_ENABLED=False,
            RACE_DATA_SYNC_ALLOW_NETWORK=False,
            RACE_DATA_SYNC_RESULT_APPLY_ENABLED=False,
        ):
            decision = resolve_race_live_public_read(
                event_id=self.event.pk, now=NOW + timedelta(days=40)
            )
        self.assertTrue(decision.visible, decision)

    def test_late_discovery_does_not_stop_at_start_or_t_plus_five(self):
        from stable.services.race_data_sync_enrollment import (
            discover_multisource_events,
        )

        self.event.race_datetime = NOW - timedelta(hours=1)
        self.event.save()
        result = discover_multisource_events(
            now=NOW, policy=self.policy, fetcher=self.fetch
        )
        self.assertEqual(result["coverage"]["counts"]["enrollment_missing"], 1)
        self.assertEqual(models.RaceDataSyncEnrollment.objects.count(), 1, result)

    def test_partial_result_never_bootstraps_half_roster(self):
        self.enroll()
        self.result = self.result.replace("</html>", "")
        result = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
        self.assertFalse(result["processed"])
        self.assertEqual(self.event.runners.count(), 0)
        self.assertEqual(self.event.results.count(), 0)

    def test_complete_html_with_missing_runner_does_not_publish(self):
        from bs4 import BeautifulSoup

        self.enroll()
        soup = BeautifulSoup(self.result, "html.parser")
        soup.select("tbody > tr")[-1].decompose()
        self.result = str(soup)
        result = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
        self.assertFalse(result["processed"], result)
        self.assertEqual(self.event.runners.count(), 0)
        self.assertEqual(self.event.results.count(), 0)
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, "finished")
        self.assertIsNone(self.event.result_confirmed_at)
        self.assertEqual(self.event.live_tracking.next_poll_at, NOW + timedelta(minutes=2))
        checkpoint=self.event.live_tracking.provider_checkpoints.get(source_key='jra', data_kind='result')
        self.assertEqual(checkpoint.consecutive_failures, 0)
        self.assertEqual(checkpoint.failure_diagnostic['category'], 'incomplete')

    def test_winner_with_pending_other_positions_advances_state_only(self):
        from bs4 import BeautifulSoup
        self.enroll()
        soup = BeautifulSoup(self.result, "html.parser")
        soup.select("tbody > tr")[-1].select_one("td.place").string = ""
        self.result = str(soup)
        result = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
        self.assertFalse(result["processed"])
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, "finished")
        self.assertIsNone(self.event.result_confirmed_at)
        self.assertEqual(self.event.results.count(), 0)

    def test_explicit_source_block_hides_published_result(self):
        from stable.services.race_events import resolve_race_live_public_read

        self.enroll()
        self.assertTrue(
            run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)[
                "processed"
            ]
        )
        source = models.RaceResultSourceIdentity.objects.get(event=self.event)
        source.terms_status = "blocked"
        source.automation_allowed = False
        source.save()
        decision = resolve_race_live_public_read(event_id=self.event.pk, now=NOW)
        self.assertFalse(decision.visible, decision)

    def test_bootstrap_cannot_replace_horse_using_same_number(self):
        self.enroll()
        self.result = self.result.replace("メイショウゲキリン", "まったく別の馬")
        result = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
        self.assertFalse(result["processed"], result)
        self.assertFalse(self.event.runners.exists())

    def test_cancellation_after_claim_cannot_be_overwritten(self):
        self.enroll()
        claim = self.claim()
        self.event.status = "cancelled"
        self.event.save()
        result = run_multisource_claim(claim=claim, now=NOW, fetcher=self.fetch)
        self.assertFalse(result["processed"], result)
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, "cancelled")
        self.assertFalse(self.event.results.exists())

    def _delayed_discovery(self, *, warm):
        import hashlib
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from django.utils import timezone
        from stable.services.race_data_sync_enrollment import discover_multisource_events

        def browser(url):
            page = self.fetch(url)
            return dict(html=page, observed_at=timezone.now().isoformat(),
                        raw_sha256=hashlib.sha256(page.encode()).hexdigest())

        with (TemporaryDirectory() as root,
              override_settings(RACE_DATA_RAW_ARTIFACT_ROOTS=(root,), JRA_BROWSER_URL="http://mock",
                                RACE_DATA_RAW_MAX_UNCOMPRESSED_BYTES=8 * 1024 * 1024),
              patch("stable.services.race_data_sync_providers.reserve_race_data_transport_capacity",
                    return_value=SimpleNamespace(allowed=True)),
              patch("stable.services.race_events.ensure_race_live_host_budget_floor"),
              patch("stable.services.race_pre_race._reserve_pre_race_request",
                    return_value=SimpleNamespace(reservation_version=1)),
              patch("stable.services.race_events.record_race_live_host_outcome"),
              patch("stable.services.jra_browser_transport.fetch_browser_document", side_effect=browser)):
            if warm:
                # 批次开始时可复用的快照，轮到本场时已经过期。
                previous = NOW - timedelta(seconds=170)
                with patch("django.utils.timezone.now", return_value=previous):
                    fetch_bound_observation(event=self.event, route=self.policy.routes[0], now=previous)
                self.calls.clear()
            result = discover_multisource_events(now=NOW - timedelta(seconds=93 if warm else 121),
                policy=self.policy)
        self.assertEqual(models.RaceDataSyncEnrollment.objects.count(), 1, result)
        self.assertEqual(self.calls, [CARD, RESULT])
        self.event.refresh_from_db()
        self.assertEqual(self.event.source_refs["source_discovery_v2"]["last_checked_at"], NOW.isoformat())

    def test_discovery_lease_starts_at_individual_claim(self):
        self._delayed_discovery(warm=False)

    def test_delayed_discovery_refreshes_expired_snapshots(self):
        self._delayed_discovery(warm=True)

    def test_expired_discovery_lease_cannot_attach(self):
        value = fetch_bound_observation(
            event=self.event, route=self.policy.routes[0], now=NOW, fetcher=self.fetch
        )
        self.event.source_refs = {
            "source_discovery_v2": {
                "token": "old",
                "lease_until": (NOW - timedelta(seconds=1)).isoformat(),
            }
        }
        self.event.save()
        decision = attach_multisource_observation(
            value, policy=self.policy, now=NOW, discovery_token="old"
        )
        self.assertEqual(decision.reason_code, "discovery_lease_stale")
        self.assertFalse(models.RaceDataSyncEnrollment.objects.exists())

    def test_card_and_schedule_use_bound_source_writer(self):
        from stable.services.race_data_sync_pipeline import _ROSTER_ALLOWED_FIELDS

        before = NOW - timedelta(hours=1)
        self.clock.stop()
        self.clock = patch("django.utils.timezone.now", return_value=before)
        self.clock.start()
        self.event.race_datetime = NOW - timedelta(minutes=15)
        self.event.save()
        policy = parse_multisource_policy(
            policy_payload(kinds=("race_time", "racecard")), now=before
        )
        self.loader.stop()
        self.loader = patch(
            "stable.services.race_data_source_adapters.load_multisource_policy",
            return_value=policy,
        )
        self.loader.start()
        with override_settings(
            RACE_DATA_SYNC_SCHEDULE_APPLY_ENABLED=True,
            RACE_DATA_SYNC_RACECARD_APPLY_ENABLED=True,
            RACE_DATA_SYNC_ENABLED_DATA_KINDS=("race_time", "racecard"),
            RACE_DATA_SYNC_ENABLED_FIELDS=tuple(_ROSTER_ALLOWED_FIELDS),
        ):
            value = fetch_bound_observation(
                event=self.event,
                route=policy.routes[0],
                now=before,
                fetcher=self.fetch,
                kind="racecard",
            )
            decision = attach_multisource_observation(value, policy=policy, now=before)
            self.assertEqual(decision.action, "acquired", decision)
            claims = claim_due_enrollments(
                now=before,
                batch_size=20,
                ttl_seconds=240,
                enabled_providers=("jra",),
                enabled_regions=("japan_jra",),
                enabled_data_kinds=("race_time", "racecard"),
            )
            self.assertEqual(len(claims), 1)
            result = run_multisource_claim(
                claim=claims[0], now=before, fetcher=self.fetch
            )
            self.assertTrue(result["processed"], result)
        self.assertEqual(self.event.runners.count(), 13)
        self.assertFalse(self.event.results.exists())

    def test_formal_number_slot_is_not_stable_horse_identity(self):
        self.enroll()
        value = fetch_bound_observation(
            event=self.event, route=self.policy.routes[0], now=NOW, fetcher=self.fetch
        )
        for row in value["roster"]:
            models.RaceEventRunner.objects.create(
                event=self.event,
                horse_name=row["horse_name"],
                horse_number=row["number"],
                source_refs={"jra": row["external_runner_id"]},
            )
        self.result = self.result.replace("メイショウゲキリン", "まったく別の馬")
        result = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
        self.assertFalse(result["processed"], result)
        self.assertFalse(self.event.results.exists())

    def test_new_source_set_does_not_reuse_stale_observation_authority(self):
        from copy import deepcopy
        from stable.services.race_data_sync_results import DataSyncResultApplyDecision

        payload = policy_payload()
        other = deepcopy(payload["routes"][0])
        other.update(provider="alternate", identity_namespace="alternate-race-v1")
        payload["routes"].append(other)
        self.policy = parse_multisource_policy(payload, now=NOW)
        self.loader.stop()
        self.loader = patch(
            "stable.services.race_data_source_adapters.load_multisource_policy",
            return_value=self.policy,
        )
        self.loader.start()
        with override_settings(RACE_DATA_SYNC_ENABLED_PROVIDERS=("jra", "alternate")):
            self.enroll()
            with patch(
                "stable.services.race_data_sync_results.apply_data_sync_result_observation",
                return_value=DataSyncResultApplyDecision("rejected", "injected"),
            ):
                self.assertFalse(
                    run_multisource_claim(
                        claim=self.claim(), now=NOW, fetcher=self.fetch
                    )["processed"]
                )
            value = fetch_bound_observation(
                event=self.event,
                route=self.policy.routes[0],
                now=NOW,
                fetcher=self.fetch,
            )
            value.update(provider="alternate", identity_namespace="alternate-race-v1")
            self.assertEqual(
                attach_multisource_observation(
                    value, policy=self.policy, now=NOW
                ).action,
                "attached",
            )
            later = NOW + timedelta(hours=1)
            with patch("django.utils.timezone.now", return_value=later):
                claims = claim_due_enrollments(
                    now=later,
                    batch_size=20,
                    ttl_seconds=240,
                    enabled_providers=("jra",),
                    enabled_regions=("japan_jra",),
                    enabled_data_kinds=("result",),
                )
                self.assertEqual(len(claims), 1)
                result = run_multisource_claim(
                    claim=claims[0], now=later, fetcher=self.fetch
                )
            self.assertTrue(result["processed"], result)
        self.assertEqual(models.RaceResultObservation.objects.count(), 2)
        self.assertEqual(models.RaceEventRevisionPublication.objects.count(), 1)

    def test_publication_failure_rolls_back_whole_bootstrap(self):
        self.enroll()
        with patch(
            "stable.models.RaceEventRevisionPublication.objects.create",
            side_effect=RuntimeError("publication_injected"),
        ):
            result = run_multisource_claim(
                claim=self.claim(), now=NOW, fetcher=self.fetch
            )
        self.assertFalse(result["processed"], result)
        for model in (
            models.RaceEventRunner,
            models.RaceEventResult,
            models.RaceEventRevision,
            models.RaceEventParticipant,
            models.RaceEventRevisionPublication,
        ):
            self.assertEqual(model.objects.count(), 0, model)

    def test_late_preview_retained_until_formal_roster_takes_over(self):
        from stable.services.race_pre_race import public_jra_preview

        self.event.race_datetime = NOW - timedelta(hours=1)
        self.event.save()
        with override_settings(
            RACE_DATA_SYNC_RACECARD_APPLY_ENABLED=True,
            RACE_DATA_SYNC_ENABLED_FIELDS=("participants.horse_name",),
        ):
            preview = public_jra_preview(self.event, now=NOW)
            self.assertIsNotNone(preview)
            self.assertEqual(len(preview["rows"]), 13)
            with override_settings(RACE_DATA_MULTISOURCE_APPLY_ENABLED=False):
                self.assertIsNone(public_jra_preview(self.event, now=NOW))
            models.RaceEventRunner.objects.create(
                event=self.event, horse_name="Formal", horse_number="1"
            )
            self.assertIsNone(public_jra_preview(self.event, now=NOW))

    @override_settings(
        RACE_DATA_SYNC_RACECARD_APPLY_ENABLED=True,
        RACE_DATA_SYNC_ENABLED_DATA_KINDS=("racecard",),
        RACE_DATA_SYNC_ENABLED_FIELDS=(
            "participants.horse_name",
            "participants.number",
            "participants.draw",
            "participants.status",
            "participants.jockey_name",
            "participants.trainer_name",
            "participants.carried_weight",
        ),
    )
    def _check_card_slot_change(self, *, reviewed):
        policy = parse_multisource_policy(policy_payload(kinds=("racecard",)), now=NOW)
        self.event.race_datetime = NOW + timedelta(hours=1)
        self.event.save()
        self.candidate.raw_payload["jra_pre_race_v1"]["baseline"] = baseline(self.event)
        self.candidate.save()
        with patch(
            "stable.services.race_data_source_adapters.load_multisource_policy",
            return_value=policy,
        ):
            value = fetch_bound_observation(
                event=self.event,
                route=policy.routes[0],
                now=NOW,
                fetcher=self.fetch,
                kind="racecard",
            )
            attach_multisource_observation(value, policy=policy, now=NOW)

            def claim(at):
                return claim_due_enrollments(
                    now=at,
                    batch_size=20,
                    ttl_seconds=240,
                    enabled_providers=("jra",),
                    enabled_regions=("japan_jra",),
                    enabled_data_kinds=("racecard",),
                )[0]

            first = run_multisource_claim(claim=claim(NOW), now=NOW, fetcher=self.fetch)
            self.assertTrue(first["processed"], first)
            runners = list(self.event.runners.order_by("pk"))
            before = [(r.horse_name, r.trainer_name) for r in runners]
            target = runners[-1]
            self.card = self.card.replace(target.horse_name, "まったく別の馬")
            if runners[0].trainer_name:
                self.card = self.card.replace(runners[0].trainer_name, "別の調教師", 1)
            if reviewed:
                source = models.RaceResultSourceIdentity.objects.get(
                    event=self.event, source_key="jra"
                )
                source.identity_fields["reviewed_runner_crosswalk"] = {
                    "event_id": self.event.pk,
                    "evidence_sha256": "e" * 64,
                    "runners": {target.external_runner_id: target.pk},
                }
                source.save(update_fields=("identity_fields",))
            later = NOW + timedelta(minutes=11)
            with patch("django.utils.timezone.now", return_value=later):
                result = run_multisource_claim(
                    claim=claim(later), now=later, fetcher=self.fetch
                )
            self.assertEqual(result["processed"], reviewed, result)
            self.assertEqual(self.event.runners.count(), 13)
            if reviewed:
                target.refresh_from_db()
                self.assertEqual(target.horse_name, "まったく別の馬")
            else:
                self.assertEqual(
                    list(
                        self.event.runners.order_by("pk").values_list(
                            "horse_name", "trainer_name"
                        )
                    ),
                    before,
                )
                self.assertTrue(
                    models.RaceEventFieldChange.objects.filter(
                        event=self.event,
                        rejection_reason="runner_identity_mapping_required",
                        applied=False,
                    ).exists()
                )

    def test_number_replacement(self):
        self._check_card_slot_change(reviewed=False)

    def test_reviewed_card_crosswalk_allows_name_change(self):
        self._check_card_slot_change(reviewed=True)

    def test_result_not_due_before_start(self):
        self.event.race_datetime = NOW + timedelta(hours=2)
        self.event.save()
        self.candidate.raw_payload["jra_pre_race_v1"]["baseline"] = baseline(self.event)
        self.candidate.save()
        value = fetch_bound_observation(
            event=self.event,
            route=self.policy.routes[0],
            now=NOW,
            fetcher=self.fetch,
            kind="racecard",
        )
        attach_multisource_observation(value, policy=self.policy, now=NOW)
        opening = self.event.race_datetime + timedelta(minutes=3)
        checkpoint = models.RaceEventLiveProviderCheckpoint.objects.get(
            tracking__event=self.event, data_kind="result"
        )
        self.assertEqual(checkpoint.next_poll_at, opening)
        # 历史/故障路径即使错误把checkpoint提前，selector也必须重新约束窗口。
        for at in (NOW, NOW + timedelta(minutes=5), opening - timedelta(seconds=1)):
            checkpoint.next_poll_at = at
            checkpoint.save()
            models.RaceEventLiveTracking.objects.filter(event=self.event).update(
                next_poll_at=at
            )
            with patch("django.utils.timezone.now", return_value=at):
                claims = claim_due_enrollments(
                    now=at,
                    batch_size=20,
                    ttl_seconds=240,
                    enabled_providers=("jra",),
                    enabled_regions=("japan_jra",),
                    enabled_data_kinds=("result",),
                )
            self.assertEqual(claims, ())
            checkpoint.refresh_from_db()
            self.assertEqual(checkpoint.next_poll_at, opening)
            self.assertEqual(checkpoint.consecutive_failures, 0)
        with patch("django.utils.timezone.now", return_value=opening):
            claims = claim_due_enrollments(
                now=opening,
                batch_size=20,
                ttl_seconds=240,
                enabled_providers=("jra",),
                enabled_regions=("japan_jra",),
                enabled_data_kinds=("result",),
            )
        self.assertEqual(len(claims), 1)

    def test_date_only_result_opens_on_local_race_day(self):
        from stable.services.race_data_sync_control import multisource_initial_poll_at
        from datetime import datetime
        from zoneinfo import ZoneInfo

        self.event.race_datetime = None
        self.event.local_date = (NOW + timedelta(days=1)).date()
        opening = datetime.combine(
            self.event.local_date,
            datetime.min.time(),
            tzinfo=ZoneInfo(self.event.timezone_name),
        )
        self.assertEqual(
            multisource_initial_poll_at(event=self.event, kind="result", now=NOW),
            opening,
        )
        self.assertEqual(
            multisource_initial_poll_at(event=self.event, kind="result", now=opening),
            opening,
        )

    def _check_result_correction(
        self, *, explicit, field="finish_time", value_text="2:09.9", unchanged=False
    ):
        self.enroll()
        self.event.race_datetime = NOW - timedelta(minutes=15)
        self.event.save()
        first = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
        self.assertTrue(first["processed"], first)
        self.event.refresh_from_db()
        control = models.RaceEventProjectionControl.objects.get(event=self.event)
        current = control.current_result_revision_id
        value = fetch_bound_observation(
            event=self.event, route=self.policy.routes[0], now=NOW, fetcher=self.fetch
        )
        value["result_phase"] = "corrected" if explicit else "official"
        if not unchanged:
            value["roster"][0][field] = value_text
        later = NOW + timedelta(hours=6, minutes=1)
        value["fetched_at"] = later.isoformat()
        with patch("django.utils.timezone.now", return_value=later):
            claim = claim_due_enrollments(
                now=later,
                batch_size=20,
                ttl_seconds=240,
                enabled_providers=("jra",),
                enabled_regions=("japan_jra",),
                enabled_data_kinds=("result",),
            )[0]
            with patch(
                "stable.services.race_data_source_adapters.fetch_bound_observation",
                return_value=value,
            ):
                result = run_multisource_claim(
                    claim=claim, now=later, fetcher=self.fetch
                )
        control.refresh_from_db()
        published_correction = explicit and not unchanged
        self.assertEqual(result["processed"], explicit or unchanged, result)
        self.assertEqual(
            control.current_result_revision_id != current, published_correction
        )
        self.assertEqual(
            models.RaceEventRevisionPublication.objects.count(),
            2 if published_correction else 1,
        )
        if unchanged:
            self.assertEqual(self.event.revisions.count(), 1)
            self.assertEqual(
                models.RaceEventRevisionEvidence.objects.filter(
                    role="supporting"
                ).count(),
                1 if explicit else 0,
            )
        if published_correction:
            from stable.services.race_events import resolve_race_live_public_read

            public = resolve_race_live_public_read(event_id=self.event.pk, now=later)
            self.assertTrue(public.visible, public)
            self.assertTrue(self.event.results.filter(**{field: value_text}).exists())

    def test_explicit_correction(self):
        self._check_result_correction(explicit=True)

    def test_changed_official_result_does_not_invent_correction(self):
        self._check_result_correction(explicit=False)

    def test_jockey_name_explicit_correction(self):
        self._check_result_correction(
            explicit=True, field="jockey_name", value_text="Corrected Jockey"
        )

    def test_jockey_name_unmarked_conflict(self):
        self._check_result_correction(
            explicit=False, field="jockey_name", value_text="Corrected Jockey"
        )

    def test_trainer_name_explicit_correction(self):
        self._check_result_correction(
            explicit=True, field="trainer_name", value_text="Corrected Trainer"
        )

    def test_trainer_name_unmarked_conflict(self):
        self._check_result_correction(
            explicit=False, field="trainer_name", value_text="Corrected Trainer"
        )

    def test_carried_weight_explicit_correction(self):
        self._check_result_correction(
            explicit=True, field="carried_weight", value_text="57.5"
        )

    def test_carried_weight_unmarked_conflict(self):
        self._check_result_correction(
            explicit=False, field="carried_weight", value_text="57.5"
        )

    def test_barrier_explicit_correction(self):
        self._check_result_correction(explicit=True, field="barrier", value_text="14")

    def test_barrier_unmarked_conflict(self):
        self._check_result_correction(explicit=False, field="barrier", value_text="14")

    @override_settings(RACE_DATA_COVERAGE_ALERTS_ENABLED=True)
    def test_unknown_timezone_does_not_block_valid_event_discovery(self):
        from stable.services.race_data_sync_enrollment import (
            discover_multisource_events,
        )

        invalid = models.RaceEvent.objects.get(pk=self.event.pk)
        invalid.pk = None
        invalid.slug = "missing-timezone"
        invalid.timezone_name = ""
        invalid.save()
        result = discover_multisource_events(
            now=NOW, policy=self.policy, fetcher=self.fetch
        )
        self.assertEqual(result["coverage"]["counts"]["missing_timezone"], 1)
        self.assertTrue(
            models.RaceDataSyncEnrollment.objects.filter(event=self.event).exists()
        )
        self.assertFalse(
            models.RaceDataSyncEnrollment.objects.filter(event=invalid).exists()
        )

    @override_settings(RACE_DATA_SYNC_ENABLED_PROVIDERS=("jra", "alternate"))
    def test_same_result_crosslanguage_alternate(self):
        from stable.services.race_data_sync_control import finish_multisource_claim

        payload = policy_payload()
        payload["routes"] += policy_payload("alternate")["routes"]
        self.policy = parse_multisource_policy(payload, now=NOW)
        with patch(
            "stable.services.race_data_source_adapters.load_multisource_policy",
            return_value=self.policy,
        ):
            self.enroll()
            self.event.race_datetime = NOW - timedelta(minutes=15)
            self.event.save()
            self.assertTrue(
                run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)[
                    "processed"
                ]
            )
            self.event.refresh_from_db()
            value = fetch_bound_observation(
                event=self.event,
                route=self.policy.routes[0],
                now=NOW,
                fetcher=self.fetch,
            )
            value.update(provider="alternate", identity_namespace="alternate-race-v1")
            for r in value["roster"]:
                r["external_runner_id"] = "alt:" + r["number"]
                r["horse_name"] = "English Horse " + r["number"]
                r["jockey_name"] = "English Rider " + r["number"]
                r["trainer_name"] = "English Trainer " + r["number"]
            result = attach_multisource_observation(value, policy=self.policy, now=NOW)
            self.assertEqual(result.action, "attached")
            source = models.RaceResultSourceIdentity.objects.get(
                event=self.event, source_key="alternate"
            )
            source.identity_fields["reviewed_runner_crosswalk"] = {
                "event_id": self.event.pk,
                "evidence_sha256": "e" * 64,
                "runners": {
                    "alt:" + r.horse_number: r.pk for r in self.event.runners.all()
                },
            }
            source.save()
            later = NOW + timedelta(hours=6, minutes=1)
            value["fetched_at"] = later.isoformat()

            def claim():
                return claim_due_enrollments(
                    now=later,
                    batch_size=20,
                    ttl_seconds=240,
                    enabled_providers=("jra", "alternate"),
                    enabled_regions=("japan_jra",),
                    enabled_data_kinds=("result",),
                )[0]

            with patch("django.utils.timezone.now", return_value=later):
                a = claim()
                self.assertEqual(a.checkpoint_plan[0]["source_key"], "jra")
                finish_multisource_claim(
                    claim=a, now=later, success=False, reason_code="http_403"
                )
                b = claim()
                self.assertEqual(b.checkpoint_plan[0]["source_key"], "alternate")
                with patch(
                    "stable.services.race_data_source_adapters.fetch_bound_observation",
                    return_value=value,
                ):
                    result = run_multisource_claim(
                        claim=b, now=later, fetcher=self.fetch
                    )
            self.assertTrue(result["processed"], result)
            self.assertEqual(models.RaceEventRevisionPublication.objects.count(), 1)

            self.assertEqual(self.event.revisions.count(), 1)

    def test_identical_official_result_reuses_observation_without_republication(self):
        self._check_result_correction(explicit=False, unchanged=True)

    def test_identical_corrected_result_adds_evidence_without_republication(self):
        self._check_result_correction(explicit=True, unchanged=True)


    def test_scratched_card_number_does_not_block_linked_result(self):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(self.card, 'html.parser')
        result_soup = BeautifulSoup(self.result, 'html.parser')
        result_row = result_soup.select_one('.race_header').find_parent('table').select('tbody > tr')[-1]
        number = result_row.select_one('td.num').get_text(strip=True)
        row = next(tr for tr in soup.select_one('.race_header').find_parent('table').select('tbody > tr')
            if tr.select_one('td.num').get_text(strip=True) == number)
        row.select_one('td.num').string = '取消'
        result_row.select_one('td.place').string = '取消'
        self.result = str(result_soup)
        self.card = str(soup)
        self.enroll()
        result = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
        self.assertTrue(result['processed'], result)
        self.event.refresh_from_db()
        self.assertEqual((self.event.status, self.event.results.count()), ('finished', 13))


    @override_settings(RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED=True, RACE_DATA_COVERAGE_ALERTS_ENABLED=True)
    def test_automatic_recovery_publishes_and_resolves_sent_incident(self):
        from stable.test_race_multisource_enrollment import MultisourceClaimTests
        from stable.services.race_data_sync_enrollment import discover_multisource_events
        from stable.services.race_events import resolve_race_live_public_read
        from stable.services.race_public_coverage import reconcile_public_race_coverage
        from stable.tasks import select_due_race_data_sync_task, sync_race_event_provider_task
        self.enroll()
        MultisourceClaimTests._legacy_overwrite(self)
        incident=models.RaceLiveAlertIncident.objects.create(alert_type='official_overdue',
            scope_type='data_sync_event',scope_key=str(self.event.pk),dedupe_key='automatic-recovery',
            status='sent',opened_at=NOW-timedelta(hours=1),last_seen_at=NOW,
            alert_sent_at=NOW-timedelta(minutes=30))
        self.assertEqual(discover_multisource_events(now=NOW,policy=self.policy)['outcomes'][0]['action'],'recovered')
        # 恢复检查点不提前清除业务告警；仍须正式结果发布。
        incident.refresh_from_db();self.assertEqual(incident.status,'sent')
        with patch('stable.tasks.sync_race_event_provider_task.apply_async') as dispatch, self.captureOnCommitCallbacks(execute=True):
            selected=select_due_race_data_sync_task()
        self.assertEqual(selected['dispatched'],1)
        # worker用同一claim校验链消费；重复旧claim不能再发布。
        kwargs=dispatch.call_args.kwargs['kwargs']
        with patch('stable.services.race_data_source_adapters.fetch_source_page', side_effect=self.fetch):
            result=sync_race_event_provider_task(**kwargs)
        self.assertTrue(result['processed'],result)
        self.assertTrue(resolve_race_live_public_read(event_id=self.event.pk,now=NOW).visible)
        reconcile_public_race_coverage(now=NOW)
        incident.refresh_from_db();self.assertEqual(incident.status,'resolved')
        with patch('stable.services.race_data_source_adapters.fetch_source_page', side_effect=AssertionError('stale claim')):
            sync_race_event_provider_task(**kwargs)
        self.assertEqual(models.RaceEventRevisionPublication.objects.count(),1)


def policy_payload_v2():
    """同一 route 的 venue/有效期扩版：digest 必然漂移，用于换绑测试。"""
    payload = policy_payload()
    payload["policy_id"] = "test-v2"
    payload["valid_until"] = (NOW + timedelta(days=60)).isoformat()
    route = dict(payload["routes"][0])
    route["valid_until"] = payload["valid_until"]
    route["proof_digest"] = "e" * 64
    route["venue_aliases"] = dict(route["venue_aliases"], hanshin=["阪神", "Hanshin"])
    payload["routes"] = [route]
    return payload


class MultisourceRebindTests(JraColdStartTests):
    """policy 扩版后既有 v2 登记经 rebind 换绑恢复刷新（digest 闭集合同）。"""

    def policy_v2(self):
        return parse_multisource_policy(policy_payload_v2(), now=NOW)

    def binding(self):
        return models.RaceDataSyncSourceBinding.objects.get(
            enrollment__event=self.event, state="active")

    def test_policy_upgrade_breaks_claim_then_rebind_restores(self):
        from stable.services.race_data_sync_admission import binding_admission_reason
        from stable.services.race_data_sync_enrollment import rebind_multisource_enrollment
        self.enroll()
        old_route_digest = self.binding().route_digest
        policy_v2 = self.policy_v2()
        self.assertNotEqual(old_route_digest, policy_v2.routes[0].digest)
        enrollment = models.RaceDataSyncEnrollment.objects.get(event=self.event)
        checkpoint = models.RaceEventLiveProviderCheckpoint.objects.get(
            tracking__event=self.event)
        with patch("stable.services.race_data_source_adapters.load_multisource_policy",
                   return_value=policy_v2):
            self.assertNotEqual(checkpoint.registry_digest, policy_v2.routes[0].digest)
            dry = rebind_multisource_enrollment(
                event_id=self.event.pk, policy=policy_v2, now=NOW,
                expected_route_digest=old_route_digest, apply=False)
            self.assertEqual(dry["action"], "dry_run")
            self.assertEqual(self.binding().route_digest, old_route_digest)
            self.assertFalse(models.OperationLog.objects.filter(
                action_type="multisource_rebind").exists())
            applied = rebind_multisource_enrollment(
                event_id=self.event.pk, policy=policy_v2, now=NOW,
                expected_route_digest=old_route_digest, apply=True)
            self.assertEqual(applied["action"], "rebound")
            binding = self.binding()
            self.assertEqual(binding.route_digest, policy_v2.routes[0].digest)
            self.assertEqual(binding.binding_manifest_sha256,
                             __import__("stable.services.race_data_source_adapters",
                                        fromlist=["canonical_sha"]).canonical_sha(
                                            binding.binding_manifest))
            self.assertEqual(binding_admission_reason(
                binding=binding, route=policy_v2.routes[0], now=NOW,
                check_runtime=False), "")
            enrollment.refresh_from_db()
            self.assertEqual(enrollment.standing_policy_digest, policy_v2.digest)
            self.assertEqual(enrollment.route_digest, policy_v2.routes[0].digest)
            checkpoint.refresh_from_db()
            self.assertEqual(checkpoint.registry_digest, policy_v2.routes[0].digest)
            result = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
            self.assertTrue(result["processed"], result)
        self.event.refresh_from_db()
        self.assertEqual(self.event.results.count(), 13)
        self.assertEqual(models.RaceEventRevisionPublication.objects.count(), 1)
        self.assertEqual(models.OperationLog.objects.filter(
            action_type="multisource_rebind").count(), 1)
        again = rebind_multisource_enrollment(
            event_id=self.event.pk, policy=policy_v2, now=NOW,
            expected_route_digest=old_route_digest, apply=True)
        self.assertEqual(again["action"], "replay")
        self.assertEqual(models.OperationLog.objects.filter(
            action_type="multisource_rebind").count(), 1)

    def test_rebind_preserves_traceable_legacy_checkpoint_without_claiming_it(self):
        from stable.services.race_data_sync_enrollment import rebind_multisource_enrollment
        self.enroll()
        models.RaceResultSourceIdentity.objects.create(
            event=self.event, source_key="the_racing_api", external_race_id="legacy-race",
            registry_digest="a" * 64,
        )
        checkpoint = models.RaceEventLiveProviderCheckpoint.objects.create(
            tracking=self.event.live_tracking, source_key="the_racing_api", data_kind="result",
            registry_digest="a" * 64, contract_digest="b" * 64,
            next_poll_at=NOW - timedelta(days=1),
        )
        before = models.RaceEventLiveProviderCheckpoint.objects.filter(pk=checkpoint.pk).values().get()
        policy = self.policy_v2()
        with patch("stable.services.race_data_source_adapters.load_multisource_policy", return_value=policy):
            result = rebind_multisource_enrollment(
                event_id=self.event.pk, policy=policy, now=NOW,
                expected_route_digest=self.binding().route_digest, apply=True,
            )
            self.assertEqual(result["action"], "rebound")
            claim_result = run_multisource_claim(claim=self.claim(), now=NOW, fetcher=self.fetch)
            self.assertTrue(claim_result["processed"], claim_result)
        self.assertEqual(
            models.RaceEventLiveProviderCheckpoint.objects.filter(pk=checkpoint.pk).values().get(), before,
        )
        self.assertEqual(set(self.calls), {CARD, RESULT})

    def test_rebind_rejects_untraceable_checkpoint_in_dry_run_and_apply(self):
        from stable.services.race_data_sync_enrollment import rebind_multisource_enrollment
        self.enroll()
        models.RaceResultSourceIdentity.objects.create(
            event=self.event, source_key="the_racing_api", external_race_id="legacy-race",
            registry_digest="a" * 64,
        )
        models.RaceEventLiveProviderCheckpoint.objects.create(
            tracking=self.event.live_tracking, source_key="the_racing_api", data_kind="result",
            registry_digest="c" * 64, contract_digest="b" * 64,
        )
        old = self.binding().route_digest
        for apply in (False, True):
            with self.subTest(apply=apply), self.assertRaisesMessage(ValueError, "rebind_checkpoint_orphan"):
                rebind_multisource_enrollment(
                    event_id=self.event.pk, policy=self.policy_v2(), now=NOW,
                    expected_route_digest=old, apply=apply,
                )
            self.assertEqual(self.binding().route_digest, old)
        self.assertFalse(models.OperationLog.objects.filter(action_type="multisource_rebind").exists())

    def test_rebind_replay_rejects_new_untraceable_checkpoint(self):
        from stable.services.race_data_sync_enrollment import rebind_multisource_enrollment
        self.enroll()
        old = self.binding().route_digest
        policy = self.policy_v2()
        rebind_multisource_enrollment(
            event_id=self.event.pk, policy=policy, now=NOW,
            expected_route_digest=old, apply=True,
        )
        models.RaceEventLiveProviderCheckpoint.objects.create(
            tracking=self.event.live_tracking, source_key="unknown", data_kind="result",
            registry_digest="c" * 64, contract_digest="b" * 64,
        )
        for apply in (False, True):
            with self.subTest(apply=apply), self.assertRaisesMessage(ValueError, "rebind_checkpoint_orphan"):
                rebind_multisource_enrollment(
                    event_id=self.event.pk, policy=policy, now=NOW,
                    expected_route_digest=old, apply=apply,
                )
        self.assertEqual(models.OperationLog.objects.filter(action_type="multisource_rebind").count(), 1)

    def test_rebind_rejects_baseline_drift_without_writes(self):
        from stable.services.race_data_sync_enrollment import rebind_multisource_enrollment
        self.enroll()
        old_route_digest = self.binding().route_digest
        with self.assertRaisesMessage(ValueError, "rebind_baseline_drift"):
            rebind_multisource_enrollment(
                event_id=self.event.pk, policy=self.policy_v2(), now=NOW,
                expected_route_digest="f" * 64, apply=True)
        self.assertEqual(self.binding().route_digest, old_route_digest)
        self.assertFalse(models.OperationLog.objects.filter(
            action_type="multisource_rebind").exists())

    def test_rebind_rejects_missing_enrollment(self):
        from stable.services.race_data_sync_enrollment import rebind_multisource_enrollment
        with self.assertRaisesMessage(ValueError, "rebind_enrollment_missing"):
            rebind_multisource_enrollment(
                event_id=self.event.pk, policy=self.policy_v2(), now=NOW,
                expected_route_digest="f" * 64, apply=True)

    def test_rebind_rejects_when_policy_lacks_route(self):
        from stable.services.race_data_sync_enrollment import rebind_multisource_enrollment
        self.enroll()
        payload = policy_payload_v2()
        payload["routes"][0]["provider"] = "other_provider"
        policy_v2 = parse_multisource_policy(payload, now=NOW)
        with self.assertRaisesMessage(ValueError, "rebind_route_unavailable"):
            rebind_multisource_enrollment(
                event_id=self.event.pk, policy=policy_v2, now=NOW,
                expected_route_digest=self.binding().route_digest, apply=True)

    def test_rebind_command_manifest_sha_dry_run_and_apply(self):
        import hashlib
        import json
        import tempfile
        from django.core.management import call_command
        from django.core.management.base import CommandError
        self.enroll()
        policy_v2 = self.policy_v2()
        old = self.binding().route_digest
        manifest = {"schema_version": 1, "policy_digest": policy_v2.digest,
                    "events": [{"event_id": self.event.pk, "old_route_digest": old,
                                "new_route_digest": policy_v2.routes[0].digest}]}
        raw = json.dumps(manifest, ensure_ascii=False).encode()
        sha = hashlib.sha256(raw).hexdigest()
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as fh:
            fh.write(raw)
            path = fh.name
        with patch("stable.management.commands.rebind_multisource_enrollments.load_multisource_policy",
                   return_value=policy_v2):
            with self.assertRaises(CommandError):
                call_command("rebind_multisource_enrollments", manifest=path, sha256="0" * 64)
            call_command("rebind_multisource_enrollments", manifest=path, sha256=sha)
            self.assertEqual(self.binding().route_digest, old)
            call_command("rebind_multisource_enrollments", manifest=path, sha256=sha, apply=True)
            self.assertEqual(self.binding().route_digest, policy_v2.routes[0].digest)

    def test_rebind_fails_closed_when_runtime_flags_off(self):
        from stable.services.race_data_sync_enrollment import rebind_multisource_enrollment
        self.enroll()
        old = self.binding().route_digest
        with override_settings(RACE_DATA_SYNC_ENABLED_PROVIDERS=()):
            with self.assertRaisesMessage(ValueError, "rebind_selection_lost"):
                rebind_multisource_enrollment(
                    event_id=self.event.pk, policy=self.policy_v2(), now=NOW,
                    expected_route_digest=old, apply=True)
        self.assertEqual(self.binding().route_digest, old)
        self.assertFalse(models.OperationLog.objects.filter(
            action_type="multisource_rebind").exists())

    def test_rebind_rejects_missing_lifecycle(self):
        from stable.services.race_data_sync_enrollment import rebind_multisource_enrollment
        self.enroll()
        models.RaceEventLifecycleControl.objects.filter(event=self.event).delete()
        with self.assertRaisesMessage(ValueError, "rebind_lifecycle_missing"):
            rebind_multisource_enrollment(
                event_id=self.event.pk, policy=self.policy_v2(), now=NOW,
                expected_route_digest=self.binding().route_digest, apply=True)

class JapanExpiredPolicyUpgradeTests(JraColdStartTests):
    def test_expired_binding_upgrade_refreshes_source_and_adds_checkpoints(self):
        from stable.services.race_data_sync_enrollment import rebind_multisource_enrollment
        from stable.services.race_data_sync_admission import binding_admission_reason
        self.enroll()
        binding=models.RaceDataSyncSourceBinding.objects.get(enrollment__event=self.event)
        old=binding.route_digest
        binding.valid_until=NOW-timedelta(seconds=1);binding.save()
        source=binding.source_identity;source.valid_until=NOW-timedelta(seconds=1);source.save()
        payload=policy_payload_v2();payload['routes'][0]['capabilities']=['race_time','racecard','result']
        policy=parse_multisource_policy(payload,now=NOW)
        rebind_multisource_enrollment(event_id=self.event.pk,policy=policy,now=NOW,expected_route_digest=old,apply=True)
        binding.refresh_from_db()
        self.assertEqual(binding.capabilities,['race_time','racecard','result'])
        self.assertEqual(binding_admission_reason(binding=binding,route=policy.routes[0],now=NOW,check_runtime=False),'')
        self.assertEqual(set(models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event).values_list('data_kind',flat=True)),{'race_time','racecard','result'})
