"""纽约赛场离线回放，不访问网络。"""

import hashlib
import json
from datetime import date, datetime, timezone
from unittest.mock import patch

from django.test import TestCase, override_settings
from stable import models, test_us_release, test_us_workflow
from stable.services.race_data_source_adapters import parse_multisource_policy
from stable.services.us_release import execute, snapshot
from stable.test_race_multisource_identity import policy_payload

NOW = datetime(2026, 12, 27, 3, tzinfo=timezone.utc)


@override_settings(**test_us_workflow.USWorkflowTests._overridden_settings)
@override_settings(RACE_DATA_SYNC_SCHEDULE_APPLY_ENABLED=True)
class NyraArchiveTests(TestCase):
    def setUp(self):
        data = policy_payload("us_racing", "united_states")
        data.update(valid_from="2026-01-01T00:00:00Z", valid_until="2028-01-01T00:00:00Z")
        data["routes"][0].update(
            country_region="united_states",
            operator="us",
            timezone="America/New_York",
            venue_aliases={"BEL": ["Belmont Park"]},
            source_class="trusted_publisher",
            allowed_hosts=["www.nyra.com"],
            allowed_path_prefixes=["/belmont/"],
            valid_from=data["valid_from"],
            valid_until=data["valid_until"],
        )
        self.policy = parse_multisource_policy(data, now=NOW)
        self.enterContext(patch("django.utils.timezone.now", return_value=NOW))
        for module in ("us_release", "race_data_source_adapters"):
            self.enterContext(
                patch("stable.services." + module + ".load_multisource_policy", return_value=self.policy)
            )
        self.target = dict(
            provider="toba",
            venue="BEL",
            race_name="EXAMPLE S.",
            grade="G2",
            local_date="2026-12-26",
            candidate_key="a" * 64,
            distance_raw="9.5",
            race_kind="flat",
        )
        self.event = models.RaceEvent.objects.create(
            year=2026,
            slug="example-bel",
            original_name="EXAMPLE S.",
            chinese_name="测试锦标",
            country_region="united_states",
            racecourse="Belmont Park",
            local_date=date(2026, 12, 26),
            timezone_name="America/New_York",
            visibility_status="published",
            source_refs={"us_target_v1": self.target},
        )
        self.review = dict(
            race_number=5,
            candidate_key=self.target["candidate_key"],
            recap="https://www.nyra.com/belmont/news/example/",
            event_id=self.event.pk,
            finish=["6", "5", "7", "2", "1", "3"],
            pulled_up=["4"],
        )
        header = (
            "<div>December 2026</div><button data-dropdown-trigger>Saturday, December 26</button>"
            "<header>Race 5</header>1 3/16M Tapeta Fast 1:12p at Belmont Park Example Stakes (G2)"
        )
        self.result = "https://www.nyra.com/belmont/racing/results/?day=2026-12-26&limit=results&race=5"
        self.card = self.result.replace("results", "entries")
        self.docs = {
            self.card: (
                header
                + "".join(
                    f'<div><div class="order-3"><div><a>Horse{n}</a></div>'
                    f"<div>Rider{n} • Trainer{n}</div><div>124lbs • 4/C</div></div>"
                    f'<div class="saddle-{n}">{n}</div></div>'
                    for n in "1234567"
                )
            ).encode(),
            self.result: (
                header
                + "<table><tbody>"
                + "".join(f"<tr><td>{n}</td><td><a>Horse{n}</a></td></tr>" for n in "6572")
                + "</tbody></table><div><h3>Also Rans</h3>"
                + "".join(f"<div><strong>{n}</strong> - <a>Horse{n}</a></div>" for n in "2134")
                + "</div>Favorite"
            ).encode(),
            self.review[
                "recap"
            ]: b"<p>Dec 26 2026 Belmont Park Example Horse6 post 6-of-7 final time of 1:57.28.</p>"
            b"<p>Horse5 led Horse7 with Horse2, Horse1 and Horse3 completing the order of finish.</p>"
            b"<p>Horse4 was pulled up.</p>",
        }

    def packet(self):
        path, _ = test_us_release.USReleaseTests.packet(self)
        manifest = json.loads(path.read_bytes())
        archive = path.parent / "archive.json"
        obj = json.loads(archive.read_bytes())
        for doc in obj["documents"]:
            doc["fetched_at"] = NOW.isoformat()
        obj["nyra_review"] = self.review
        archive.write_text(json.dumps(obj))
        manifest["archive"]["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        manifest["items"][0]["result_rows"] = 7
        path.write_text(json.dumps(manifest))
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def test_replay_and_restore(self):
        path, sha = self.packet()
        old = snapshot([self.event.pk])
        self.assertEqual(execute(path, sha, now=NOW)["action"], "dry_run_rolled_back")
        self.assertEqual(snapshot([self.event.pk]), old)
        self.assertEqual(execute(path, sha, now=NOW, apply=True)["result_rows"], 7)
        self.assertEqual(execute(path, sha, now=NOW, apply=True)["action"], "replay")
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, "finished")
        self.assertEqual(self.event.race_datetime, datetime(2026, 12, 26, 18, 12, tzinfo=timezone.utc))
        self.assertEqual(self.event.source_refs["us_race_metadata"]["winning_time"], "1:57.28")
        proof = (
            self.event.projection_control.current_result_revision.primary_observation.field_provenance
        )
        self.assertEqual(proof["result_source"], "nyra_archive")
        self.assertEqual(proof["roster_evidence"]["runner_count_evidence"]["count"], 7)
        rows = list(
            self.event.results.order_by("finish_position").values_list(
                "horse_number", "reported_finish_position", "running_status"
            )
        )
        self.assertEqual(
            [(n, rank) for n, rank, _ in rows], list(zip("6572134", [1, 2, 3, 4, 5, 6, None]))
        )
        self.assertEqual(rows[-1][2], "did_not_finish")
        response = self.client.get(self.event.public_path)
        self.assertContains(response, "1分57.28秒")
        self.assertContains(response, "未完赛")
        self.assertContains(response, "02:12")
        self.assertEqual(self.event.source_refs["us_race_metadata"]["surface"], "synthetic")
        self.assertEqual(execute(path, sha, now=NOW, apply=True, restore=True)["action"], "restored")
        self.event.refresh_from_db()
        restored = snapshot([self.event.pk])
        for key in (
            "RaceEvent",
            "RaceEventRunner",
            "RaceEventResult",
            "RaceEventIdentityKey",
            "RaceDataSyncEnrollment",
            "RaceDataSyncSourceBinding",
            "RaceEventFieldAuthority",
        ):
            self.assertEqual(restored[key], old[key])
        self.assertFalse(self.event.live_tracking.tracking_enabled)
        self.assertEqual(self.event.projection_control.write_owner, "unmanaged")
        self.assertTrue(models.RaceEventRevision.objects.filter(event=self.event).exists())

    def test_reject_results_before_possible_finish(self):
        too_early = datetime(2026, 12, 26, 18, 12, 10, tzinfo=timezone.utc)
        with patch(__name__ + ".NOW", too_early):
            path, sha = self.packet()
        with self.assertRaisesRegex(ValueError, "nyra"):
            execute(path, sha, now=NOW)

    def test_preserve_newer_schedule(self):
        for field, value in (("local_start_time", NOW.time()), ("race_datetime", NOW)):
            with self.subTest(field=field):
                self.event.local_start_time = self.event.race_datetime = None
                setattr(self.event, field, value)
                self.event.save()
                self.check_existing_time()

    def check_existing_time(self):
        with self.assertRaisesRegex(ValueError, "nyra_existing_data"):
            execute(*self.packet(), now=NOW)
        self.assertFalse(self.event.results.exists())

    def test_no_mixed_field_edits_or_rebind(self):
        path, _ = self.packet()
        m = json.loads(path.read_bytes())
        m["items"][0]["fields"] = {"status": "finished"}
        path.write_text(json.dumps(m))
        with self.assertRaisesRegex(ValueError, "nyra_archive_scope"):
            execute(path, hashlib.sha256(path.read_bytes()).hexdigest(), now=NOW)

    def test_reject_unconfirmed_or_wrong_race(self):
        for url, old, new in [
            (self.card, b"Race 5", b"Race 6"),
            (self.result, b"26</button>", b"25</button>"),
            (self.result, b"Belmont Park", b"Saratoga"),
            (self.result, b"Example Stakes", b"Other Stakes"),
            (self.review["recap"], b"6-of-7", b"6-of-6"),
            (self.review["recap"], b"pulled up", b"last"),
            (self.card, b"Horse3", b"Horse9"),
            (self.result, b"Horse4", b"Horse3"),
            (self.result, b"Favorite", b"Favorite. Horse5 disqualified"),
            (self.card, b"Horse5", b"Horse5 SCR"),
            (self.card, b"saddle-1", b"missing-1"),
            (self.review["recap"], b"Horse4 was", b"Horse4 ran while Horse3 was"),
            (self.review["recap"], b"pulled up.", b"pulled up. Horse2 was pulled up."),
            (self.review["recap"], b"Horse5 led", b"Horse5 dead-heated with"),
            (self.review["recap"], b"post 6-of-7 final", b"post 6-of-7.</p><p>Elsewhere final"),
        ]:
            with self.subTest(field=old), patch.dict(self.docs, {url: self.docs[url].replace(old, new)}):
                with self.assertRaisesRegex(ValueError, "nyra"):
                    execute(*self.packet(), now=NOW)
        for wrong in [
            dict(finish=list("6572134"), pulled_up=[]),
            dict(finish=list("657231")),
            dict(event_id=self.event.pk + 1),
            dict(candidate_key="b" * 64),
        ]:
            with self.subTest(wrong=wrong), patch.dict(self.review, wrong):
                with self.assertRaisesRegex(ValueError, "nyra"):
                    execute(*self.packet(), now=NOW)

    def test_belmont_automatic_url_requires_approved_shape_and_switch(self):
        from stable.services.us_prerelease_collection import prerelease_url_allowed

        with override_settings(RACE_DATA_SYNC_US_NYRA_RESULTS_ENABLED=False):
            self.assertFalse(prerelease_url_allowed(self.result))
        with override_settings(RACE_DATA_SYNC_US_NYRA_RESULTS_ENABLED=True):
            self.assertTrue(prerelease_url_allowed(self.result))
            self.assertTrue(prerelease_url_allowed(self.card))
            for bad in (self.result + "&race=6", self.result.replace("limit=results", "limit=entries"),
                        self.result.replace("belmont", "saratoga"), self.result.replace("race=5", "race=0")):
                self.assertFalse(prerelease_url_allowed(bad))

    def test_belmont_chart_needs_independent_entire_nyra_order(self):
        from types import SimpleNamespace
        from stable.services.us_operator_results import belmont_documents

        card = dict(active_count=7, declared_count=7, off_time="2026-12-26T13:12:00-05:00",
                    runners=[dict(program_number=n, horse_name="Horse"+n, jockey_name="J"+n, trainer_name="T"+n)
                             for n in "1234567"])
        store = SimpleNamespace(route=self.policy.routes[0], get=lambda url: dict(body=self.docs[url]))
        with patch("stable.services.us_prerace_documents.parse_nyra_card", return_value=card):
            def check():
                return belmont_documents(store, self.event.local_date, self.target, "5")

            self.target["surface_raw"] = "T"  # 官方已经转至 Tapeta
            self.assertEqual(check()[2], list("6572134"))
            self.assertEqual(check()[-2:], ("synthetic", "Fast"))
            with patch.dict(self.docs, {u:self.docs[u].replace(b"1 3/16M", b"7F")
                                        for u in (self.card, self.result)}), patch.dict(self.target, distance_raw="7"):
                self.assertEqual(check()[2], list("6572134"))
            original = self.docs[self.result]
            for before, after in [(b"Race 5", b"Race 6"), (b"December 26", b"December 25"),
                                  (b"Horse4", b"Horse3"), (b"Example Stakes", b"Other Stakes"),
                                  (b"Favorite", b"Inquiry"), (b"Favorite", b"Unofficial Results"),
                                  (b"Favorite", b"REVISED RESULTS - NO CONTEST"),
                                  (b"Favorite", b"Results Not Final"), (b"Favorite", b"Race Voided"),
                                  (b"Favorite", b"Cancelled"), (b"Favorite", b"Provisional"), (b"Tapeta", b"Dirt")]:
                self.docs[self.result] = original.replace(before, after)
                with self.assertRaises(ValueError):
                    check()

    def test_nyra_dnf_requires_full_order_and_no_placing(self):
        from copy import deepcopy
        from stable.services.us_operator_results import reconcile

        entries = [dict(betting_interest_program_number=n, betting_interest_name="Horse"+n,
                        jockey="Jockey", trainer="Trainer") for n in "12345"]
        chart = dict(scratches=[], runners=[
            dict(chart_name="Horse"+str(i), jockey_raw="Jockey", trainer_raw="Trainer",
                 dead_heat=False, demotion_marker=False, status="finished",
                 placing=i, finish_position=i) for i in range(1, 6)])
        chart["runners"][-1].update(placing=None, finish_position=None, status="did_not_finish")
        def check(order):
            return reconcile(deepcopy(chart), entries, list("1234"), {}, full_order=order)
        self.assertEqual(check(list("12345"))["runners"][-1]["status"], "did_not_finish")
        for order in (None, list("1234"), list("12354")):
            with self.assertRaises(ValueError):
                check(order)
        chart["runners"][-1]["placing"] = 5
        with self.assertRaises(ValueError):
            check(list("12345"))

    def test_belmont_ineligible_charts_do_not_trigger_requests(self):
        from stable.services.us_flat_collection import nyra_chart_eligible
        row = dict(placing=1, finish_position=1, status="finished", dead_heat=False, demotion_marker=False)
        chart = dict(scratches=[], correction_marker="", runners=[
            dict(row, placing=i, finish_position=i) for i in range(1, 7)])
        self.assertTrue(nyra_chart_eligible(chart))
        self.assertFalse(nyra_chart_eligible(dict(chart, scratches=["Extra"])))
        self.assertFalse(nyra_chart_eligible(dict(chart, correction_marker="REVISED CHART")))
        for field in ("dead_heat", "demotion_marker"):
            with patch.dict(chart["runners"][0], {field:True}):
                self.assertFalse(nyra_chart_eligible(chart))
        with patch.dict(chart["runners"][-1], status="did_not_finish", placing=None, finish_position=None):
            self.assertTrue(nyra_chart_eligible(chart))

    def test_belmont_time_keeps_drf_seconds(self):
        from stable.services.us_operator_results import belmont_time_matches
        actual = datetime.fromisoformat("2026-12-26T15:45:00-05:00")
        self.assertTrue(belmont_time_matches("2026-12-26T15:45:12-05:00", actual))
        self.assertFalse(belmont_time_matches("2026-12-26T15:44:59-05:00", actual))
