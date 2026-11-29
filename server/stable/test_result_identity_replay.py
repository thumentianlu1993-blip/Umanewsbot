"""11 月 29 日原件经真实 collector / claim / writer 离线回放；所有外取均拒绝。"""
from copy import deepcopy
from datetime import datetime, date, timedelta, timezone
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from django.test import TestCase, override_settings
from stable import models
from stable.test_race_multisource_identity import policy_payload
from stable.services.race_data_source_adapters import (
    parse_multisource_policy, parse_jra_observation, fetch_bound_observation, run_multisource_claim,
)
from stable.services.race_data_sync_enrollment import attach_multisource_observation
from stable.services.race_data_sync_control import claim_due_enrollments
from stable.services.race_source_identity import identity_key

ROOT = Path(__file__).parent / 'fixtures/result_identity_20261129'
CASES = json.loads((ROOT / 'cases.json').read_text())
DOCUMENTS = json.loads((ROOT / 'documents.json').read_text())
NOW = datetime(2026, 11, 29, 16, 10, tzinfo=timezone.utc)


@override_settings(
    RACE_DATA_RESULT_IDENTITY_REPAIR_ENABLED=True,
    RACE_DATA_MULTISOURCE_APPLY_ENABLED=True, RACE_DATA_SYNC_ENABLED=True,
    RACE_DATA_SYNC_SCHEDULER_ENABLED=True, RACE_DATA_SYNC_ALLOW_NETWORK=True,
    RACE_DATA_SYNC_LIFECYCLE_APPLY_ENABLED=True, RACE_DATA_SYNC_RESULT_APPLY_ENABLED=True,
    RACE_DATA_SYNC_RESULT_PUBLIC_ENABLED=True, RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED=True,
    RACE_DATA_SYNC_ENABLED_PROVIDERS=('jra', 'us_racing'),
    RACE_DATA_SYNC_ENABLED_REGIONS=('japan_jra', 'united_states'),
    RACE_DATA_SYNC_ENABLED_DATA_KINDS=('result',),
)
class ResultIdentityReplayTests(TestCase):
    def setUp(self):
        self.clock = patch('django.utils.timezone.now', return_value=NOW)
        self.clock.start(); self.addCleanup(self.clock.stop)
        self.network = patch('requests.sessions.Session.request', side_effect=AssertionError('network forbidden'))
        self.network.start(); self.addCleanup(self.network.stop)
        self.calls = []
        self.page_clock = ''
        self.artifacts = TemporaryDirectory()
        self.addCleanup(self.artifacts.cleanup)
        self.settings_context = override_settings(RACE_DATA_RAW_ARTIFACT_ROOTS=(self.artifacts.name,))
        self.settings_context.enable(); self.addCleanup(self.settings_context.disable)

    def fetch(self, url, **kwargs):
        self.calls.append(url)
        if url == 'https://toba.org/graded-stakes/2026-races/':
            return b'cached catalogue represented by reviewed target fixture'
        key = hashlib.sha256(url.encode()).hexdigest()
        self.assertIn(key, DOCUMENTS, url)
        doc = DOCUMENTS[key]
        raw = (ROOT / doc['file']).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), doc['fixture_sha256'])
        if self.page_clock and doc['file'].endswith('.html'):
            raw = raw.replace(b'</body>', ('<footer>'+self.page_clock+'</footer></body>').encode())
        from stable.services.race_collection_failures import observe_response
        value = raw.decode() if self.case['id'] == 131 else raw
        return observe_response(value, url=url, provider=self.route.provider, region=self.route.region)

    def prepare(self, event_id):
        self.case = deepcopy(next(c for c in CASES if c['id'] == event_id))
        c = self.case; src = c['source']
        self.event = models.RaceEvent.objects.create(
            id=c['id'], year=2026, slug='replay-'+str(c['id']), original_name=c['name'],
            country_region=c['country_region'], racecourse=c['racecourse'],
            local_date=date.fromisoformat(c['date']), timezone_name=c['timezone_name'],
            race_datetime=datetime.fromisoformat(c['race_datetime']),
            status='running', visibility_status='published',
            source_refs={'us_target_v1': c['target']} if c['target'] else {},
        )
        p = policy_payload(src['source_key'], src['region_code'])
        p.update(valid_from=(NOW-timedelta(days=10)).isoformat(), valid_until=(NOW+timedelta(days=30)).isoformat())
        r=p['routes'][0];r.update(valid_from=p['valid_from'],valid_until=p['valid_until'],
            country_region=c['country_region'], identity_namespace=src['identity_namespace'],
            timezone=c['timezone_name'],venue_aliases={'tokyo':['東京']} if event_id==131 else {'DMR':['Del Mar']},
            operator='jra' if event_id==131 else 'us_racing',
            allowed_hosts=['www.jra.go.jp'] if event_id==131 else ['toba.org','www1.drf.com','www.sportinglife.com','www.dmtc.com'],
            allowed_path_prefixes=['/JRADB/'] if event_id==131 else ['/graded-stakes/', '/StakesResults/', '/displayChart.do', '/racing/'])
        self.policy=parse_multisource_policy(p,now=NOW);self.route=self.policy.routes[0]
        loader=patch('stable.services.race_data_source_adapters.load_multisource_policy',return_value=self.policy)
        loader.start();self.addCleanup(loader.stop)
        catalogue=patch('stable.services.us_flat_collection.parse_toba_calendar',return_value={'items':[c['target']], 'unresolved':[]})
        catalogue.start();self.addCleanup(catalogue.stop)
        if event_id==131:
            url='https://www.jra.go.jp/JRADB/accessS.html?CNAME=pw01sde1005202605081220261129/D8'
            value=parse_jra_observation(self.fetch(url),url=url,route=self.route,now=NOW)
        else:
            from stable.services.us_race_source import fetch_us_observation
            value=fetch_us_observation(event=self.event,route=self.route,now=NOW,fetcher=self.fetch,kind='result')
        models.RaceEventIdentityKey.objects.create(event=self.event,**identity_key(value),
            evidence={'raw_sha256':value['raw_sha256']},matcher_version='v2')
        decision=attach_multisource_observation(value,policy=self.policy,now=NOW)
        self.assertEqual(decision.action,'acquired',decision)
        self.source=models.RaceResultSourceIdentity.objects.get(event=self.event)
        for i,r in enumerate(c['runners'],1):
            models.RaceEventRunner.objects.create(event=self.event,sort_order=i,**r)
        self.assertEqual(self.source.external_race_id,src['external_race_id'])

    def run_claim(self):
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event).update(next_poll_at=NOW)
        models.RaceEventLiveTracking.objects.filter(event=self.event).update(next_poll_at=NOW)
        claims=claim_due_enrollments(now=NOW,batch_size=10,ttl_seconds=240,
            enabled_providers=(self.route.provider,),enabled_regions=(self.route.region,),enabled_data_kinds=('result',))
        self.assertEqual(len(claims),1)
        return run_multisource_claim(claim=claims[0],now=NOW,fetcher=self.fetch)

    def verify(self, event_id):
        self.prepare(event_id)
        original_names=list(self.event.runners.order_by('horse_number').values_list('horse_name',flat=True))
        result=self.run_claim();self.assertTrue(result['processed'],result)
        self.event.refresh_from_db()
        self.assertIsNotNone(self.event.result_confirmed_at)
        self.assertEqual(self.event.results.count(),len(self.case['expected']))
        revision=models.RaceEventRevision.objects.get(event=self.event)
        actual=list(self.event.results.values_list('horse_name','running_status','reported_finish_position'))
        expected=[(r['horse_name'],r['status'],r['reported_finish_position']) for r in self.case['expected']]
        self.assertCountEqual(actual,expected)
        self.assertEqual(list(self.event.runners.order_by('horse_number').values_list('horse_name',flat=True)),original_names)
        self.assertTrue(self.run_claim()['processed'])
        self.assertEqual(models.RaceEventRevision.objects.filter(event=self.event).count(),1)
        self.assertEqual(models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).count(),1)

    def test_japan_cup(self): self.verify(131)
    def test_jimmy_durante(self): self.verify(599)
    def test_hollywood_turf_cup(self): self.verify(603)
    def test_hollywood_derby(self): self.verify(605)

    def test_name_conflict_repeated_semantics_skips_writer_but_input_change_retries(self):
        self.prepare(599)
        runner=self.event.runners.get(horse_number='5')
        runner.horse_name='Different Horse (GB)';runner.save()
        first=self.run_claim()
        self.assertEqual(first['reason'],'result_runner_identity_name_conflict')
        before = models.RaceEventLiveProviderCheckpoint.objects.get(tracking__event=self.event).failure_diagnostic
        self.assertEqual(before['result_gate_details']['number'], '5')
        self.assertEqual(before['result_gate_details']['recovery_action'], 'review_runner_identity')
        self.page_clock = '2026-11-30T01:02:03'
        observations=models.RaceResultObservation.objects.filter(source_identity=self.source).count()
        with patch('stable.services.race_data_sync_results.apply_data_sync_result_observation',side_effect=AssertionError('same failed gate')):
            second=self.run_claim()
        self.assertEqual(second['reason'],first['reason'])
        self.assertTrue(second['duplicate_evidence'])
        after = models.RaceEventLiveProviderCheckpoint.objects.get(tracking__event=self.event).failure_diagnostic
        self.assertEqual(after['fingerprint'], before['fingerprint'])
        self.assertNotEqual(after['evidence']['sha256'], before['evidence']['sha256'])
        self.assertEqual(after['attempts'], 2)
        self.assertTrue(after['repeated_content'])
        self.assertEqual(models.RaceResultObservation.objects.filter(source_identity=self.source).count(),observations)
        runner.horse_name='River In Paradise (GB)';runner.save()
        self.assertTrue(self.run_claim()['processed'])

    def test_unknown_name_origin_collision_and_wrong_number_stay_closed(self):
        self.prepare(605)
        for change, expected in [
            ({'horse_name':'Path To Power (IRE)'}, 'result_runner_identity_name_conflict'),
            ({'horse_name':'Path To Power (ZZZ)'}, 'result_runner_identity_name_conflict'),
            ({'horse_name':'Other Horse'}, 'result_runner_identity_name_conflict'),
            ({'horse_number':'20'}, 'result_incomplete'),
        ]:
            # IRE vs absent cannot prove a conflict alone; inject explicit GB in source result below.
            runner=self.event.runners.get(source_refs__us_racing='number:2')
            original={k:getattr(runner,k) for k in change}
            for k,v in change.items():setattr(runner,k,v)
            runner.save()
            if change.get('horse_name')=='Path To Power (IRE)':
                other=self.event.runners.get(horse_number='1');other.horse_name='Path To Power (GB)';other.save()
            result=self.run_claim();self.assertEqual(result['reason'],expected,result)
            self.assertEqual(self.event.results.count(),0)
            for k,v in original.items():setattr(runner,k,v)
            runner.save()
            if change.get('horse_name')=='Path To Power (IRE)':
                other.horse_name='Title Role (GB)';other.save()

    def test_missing_and_duplicate_roster_stay_closed(self):
        self.prepare(131)
        runner=self.event.runners.get(horse_number='18');runner.delete()
        result=self.run_claim();self.assertEqual(result['reason'],'result_incomplete')
        self.assertEqual(self.event.results.count(),0)

    def test_jra_mapping_is_exact_race_and_name_not_prefix_rule(self):
        self.prepare(131)
        runner=self.event.runners.get(horse_number='18');runner.horse_name='エシカルダイヤモンダ';runner.save()
        result=self.run_claim();self.assertEqual(result['reason'],'result_runner_identity_name_conflict')
        self.assertEqual(self.event.results.count(),0)

    def test_changed_adapter_mapping_and_result_content_retry_failed_gate(self):
        from stable.services import race_data_sync_results as writer, result_runner_identity as identity
        self.prepare(131)
        runner=self.event.runners.get(horse_number='18');runner.horse_name='Other Horse';runner.save()
        self.assertEqual(self.run_claim()['reason'],'result_runner_identity_name_conflict')
        for change in (
            patch.object(identity,'RESULT_PROCESSING_VERSION','synthetic-next-adapter'),
            patch.object(identity,'JRA_REVIEWED_NAMES',{}),
        ):
            with change, patch.object(writer,'apply_data_sync_result_observation',wraps=writer.apply_data_sync_result_observation) as apply:
                result=self.run_claim()
                self.assertFalse(result['duplicate_evidence']);self.assertEqual(apply.call_count,1)
        # 同一原件中的真实赛果字段变动，与页脚时钟变动区分。
        fetch=self.fetch
        def updated(url, **kwargs):
            return fetch(url,**kwargs).replace('2:24.5','2:24.6')
        with patch.object(self,'fetch',side_effect=updated), patch.object(writer,'apply_data_sync_result_observation',wraps=writer.apply_data_sync_result_observation) as apply:
            result=self.run_claim()
            self.assertFalse(result['duplicate_evidence']);self.assertEqual(apply.call_count,1)

    def test_jra_wrong_race_missing_duplicate_and_unproven_scratch(self):
        from bs4 import BeautifulSoup
        self.prepare(131)
        fetch=self.fetch
        def mutation(kind):
            def changed(url, **kwargs):
                page=fetch(url,**kwargs);soup=BeautifulSoup(page,'html.parser')
                rows=soup.select('tbody > tr')
                if kind=='wrong_race':
                    return page.replace('2026年11月29日','2026年11月28日')
                if kind=='missing':rows[-1].decompose()
                if kind=='duplicate':rows[-1].select_one('.num').string=rows[0].select_one('.num').get_text()
                if kind=='unknown_status':rows[-1].select_one('.place').string='未確認'
                return str(soup)
            return changed
        for kind, reason in [('wrong_race','jra_header_url_disagreement'),('missing','result_incomplete'),
                             ('duplicate','jra_roster_invalid'),('unknown_status','result_runner_status_unresolved')]:
            with self.subTest(kind=kind), patch.object(self,'fetch',side_effect=mutation(kind)):
                result=self.run_claim();self.assertEqual(result['reason'],reason,result)
                self.assertEqual(self.event.results.count(),0)
                self.event.refresh_from_db();self.assertIsNone(self.event.result_confirmed_at)
                if kind == 'unknown_status':
                    state=models.RaceEventLiveProviderCheckpoint.objects.get(tracking__event=self.event).failure_diagnostic
                    self.assertEqual(state['category'],'parser')
                    self.assertEqual(state['result_gate_details']['raw_status'],'未確認')
                    with patch('stable.services.race_data_sync_results.apply_data_sync_result_observation',side_effect=AssertionError('same unknown status')):
                        self.assertTrue(self.run_claim()['duplicate_evidence'])

    def test_fetch_failures_keep_categories_and_do_not_reuse_identity_gate(self):
        self.prepare(599)
        for reason, category in [('not_published','not_published'),('timeout','network'),('http_403','access'),('us_chart_identity','identity')]:
            with patch.object(self,'fetch',side_effect=ValueError(reason)):
                result=self.run_claim();self.assertEqual(result['reason'],reason)
            state=models.RaceEventLiveProviderCheckpoint.objects.get(tracking__event=self.event).failure_diagnostic
            self.assertEqual(state['category'],category)
            self.assertNotIn('result_gate_sha256',state)
            self.assertEqual(self.event.results.count(),0)
        self.assertTrue(self.run_claim()['processed'])

    def test_other_event_is_unchanged(self):
        other=models.RaceEvent.objects.create(year=2026,slug='untouched',original_name='Untouched',country_region='japan',status='scheduled')
        before=models.RaceEvent.objects.filter(pk=other.pk).values().get()
        self.verify(131)
        self.assertEqual(models.RaceEvent.objects.filter(pk=other.pk).values().get(),before)
        self.assertFalse(other.results.exists())

    def test_explicit_country_conflict_and_duplicate_numbers_rejected_by_writer(self):
        self.prepare(605)
        original=fetch_bound_observation
        for kind, reason in [('country','result_runner_identity_name_conflict'),('number','result_runner_identity_duplicate'),
                             ('id','result_runner_identity_number_conflict')]:
            def changed(**kwargs):
                value=original(**kwargs)
                row=next(r for r in value['roster'] if r['number']=='2')
                if kind=='country':row['horse_name']='Path To Power (IRE)'
                elif kind=='number':row['number']='1'
                else:row['external_runner_id']='number:99'
                return value
            with self.subTest(kind=kind), patch('stable.services.race_data_source_adapters.fetch_bound_observation',side_effect=changed):
                result=self.run_claim();self.assertEqual(result['reason'],reason)
                self.assertEqual(self.event.results.count(),0)

    def test_jra_reviewed_pair_is_supported_by_both_full_official_tables(self):
        from stable.services.race_data_source_adapters import SourceRoute
        self.prepare(131)
        route=SourceRoute({**self.route.payload,'allowed_hosts':['jra.jp'],'allowed_path_prefixes':['/datafile/seiseki/']}, self.route.digest)
        official=parse_jra_observation((ROOT/'jra-static.html').read_text(),
            url='https://jra.jp/datafile/seiseki/g1/jc/result/jc2026.html',route=route,now=NOW)
        from stable.services.result_runner_identity import JRA_REVIEWED_NAMES
        proof = JRA_REVIEWED_NAMES[(self.source.external_race_id, '18')]
        self.assertEqual(proof['evidence_sha256'], json.loads((ROOT/'provenance.json').read_text())['static_jra']['sha256'])
        self.assertEqual(official['external_race_id'],self.source.external_race_id)
        self.assertEqual(len(official['roster']),18)
        short={r['number']:r for r in self.case['expected']}
        for row in official['roster']:
            prior=short[row['number']]
            self.assertEqual((row['reported_finish_position'],row['status']),
                             (prior['reported_finish_position'],prior['status']))
            self.assertEqual(row['horse_name'], 'エシカルダイヤモンド' if row['number']=='18' else prior['horse_name'])

    def test_repair_flag_off_preserves_strict_matching_then_on_replays(self):
        self.prepare(131)
        with override_settings(RACE_DATA_RESULT_IDENTITY_REPAIR_ENABLED=False):
            self.assertEqual(self.run_claim()['reason'],'result_roster_incomplete')
            state=models.RaceEventLiveProviderCheckpoint.objects.get(tracking__event=self.event).failure_diagnostic
            self.assertNotIn('result_gate_sha256',state)
            self.assertEqual(self.event.results.count(),0)
        self.assertTrue(self.run_claim()['processed'])
        item=models.RaceEventRevisionItem.objects.get(revision__event=self.event,horse_number='18')
        proof=item.field_provenance['runner_identity_match']
        self.assertEqual(proof['method'],'reviewed_event_name_pair')
        self.assertEqual(proof['result_name'],'エシカルダイヤモン')
        self.assertEqual(proof['roster_name'],'エシカルダイヤモンド')


@override_settings(**ResultIdentityReplayTests._overridden_settings)
class ResultIdentityFlagCompatibilityTests(TestCase):
    """固定生产等价基线的入口收据；变体是合成负例，不是线上观测。"""
    setUp = ResultIdentityReplayTests.setUp
    fetch = ResultIdentityReplayTests.fetch
    prepare = ResultIdentityReplayTests.prepare
    run_claim = ResultIdentityReplayTests.run_claim
    cases = ('count', 'count_writer', 'name', 'unknown', 'duplicate_html', 'duplicate_identity',
             'row_number', 'runner_number', 'duplicate_runner_number', 'normal')

    def snapshot(self, kind, enabled):
        from bs4 import BeautifulSoup
        self.prepare(131)
        # 消除已知短名差异，单独隔离被测试的故障。
        self.event.runners.filter(horse_number='18').update(horse_name='エシカルダイヤモン')
        if kind in ('count', 'count_writer'):
            models.RaceEventRunner.objects.create(event=self.event, horse_number='19', horse_name='Extra Horse')
        if kind == 'name':
            self.event.runners.filter(horse_number='1').update(horse_name='Other Horse')
        if kind == 'duplicate_identity':
            self.event.runners.filter(horse_number='2').update(source_refs={'jra': 'number:1'})
        if kind == 'runner_number':
            self.event.runners.filter(horse_number='1').update(horse_number='99')
        if kind == 'duplicate_runner_number':
            self.event.runners.filter(horse_number='1').update(horse_number='2')
        fetch = self.fetch
        def changed_page(url, **kwargs):
            page = fetch(url, **kwargs)
            if kind not in ('unknown', 'duplicate_html'):
                return page
            soup = BeautifulSoup(page, 'html.parser')
            rows = soup.select('tbody > tr')
            if kind == 'unknown':
                rows[-1].select_one('.place').string = '未確認'
            else:
                rows[-1].select_one('.num').string = rows[0].select_one('.num').get_text()
            return str(soup)
        def changed_value(**kwargs):
            value = fetch_bound_observation(**kwargs)
            if kind == 'count_writer':
                value['roster_complete'] = True
                value['result_phase'] = 'official'
            if kind == 'row_number':
                # parser 之后注入号码/来源 ID 分歧，以覆盖 writer 的校验。
                next(r for r in value['roster'] if r['number'] == '1')['number'] = '99'
            return value
        snapshots = []
        with patch.object(self, 'fetch', side_effect=changed_page), \
                patch('stable.services.race_data_source_adapters.fetch_bound_observation', side_effect=changed_value):
            for active in enabled if isinstance(enabled, tuple) else (enabled,) * 3:
                with override_settings(RACE_DATA_RESULT_IDENTITY_REPAIR_ENABLED=active):
                    result = self.run_claim()
                checkpoint = models.RaceEventLiveProviderCheckpoint.objects.get(tracking__event=self.event)
                tracking = models.RaceEventLiveTracking.objects.get(event=self.event)
                state = checkpoint.failure_diagnostic
                self.event.refresh_from_db()
                snapshots.append({
                    'processed': result['processed'], 'reason': result.get('reason', ''),
                    'diagnostic': {k: state.get(k) for k in ('reason', 'category', 'fault', 'needs_attention',
                        'attempts', 'category_attempts', 'repeated_content')},
                    'circuit_reason': checkpoint.circuit_reason,
                    'failures': checkpoint.consecutive_failures,
                    'tracking_failures': tracking.consecutive_failures,
                    'next_poll_seconds': (checkpoint.next_poll_at-NOW).total_seconds() if checkpoint.next_poll_at else None,
                    'tracking_next_poll_seconds': (tracking.next_poll_at-NOW).total_seconds() if tracking.next_poll_at else None,
                    'results': self.event.results.count(),
                    'confirmed': self.event.result_confirmed_at is not None,
                    'revisions': models.RaceEventRevision.objects.filter(event=self.event).count(),
                    'publications': models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).count(),
                    'alerts': list(models.RaceLiveAlertIncident.objects.values_list('alert_type', 'status')),
                })
                if not active:
                    self.assertNotIn('result_gate_sha256', state)
                    self.assertNotIn('result_gate_details', state)
        return snapshots

    def test_flag_off_matches_production_equivalent_baseline(self):
        from django.db import transaction
        expected = json.loads((ROOT / 'flag-off-baseline.json').read_text())
        actual = {}
        for kind in self.cases:
            with transaction.atomic():
                actual[kind] = self.snapshot(kind, False)
                transaction.set_rollback(True)
        print('FLAG_OFF_RECEIPT=' + json.dumps(actual, ensure_ascii=False, sort_keys=True))
        self.assertEqual(actual, expected)


    def test_flag_on_keeps_new_diagnostics_and_blocks_synthetic_number_conflict(self):
        from django.db import transaction
        baseline = json.loads((ROOT / 'flag-off-baseline.json').read_text())
        changes = {
            'count_writer': ('result_roster_count_mismatch', 'parser', 0),
            'name': ('result_runner_identity_name_conflict', 'identity', 0),
            'unknown': ('result_runner_status_unresolved', 'parser', 1),
            'duplicate_identity': ('result_runner_identity_duplicate', 'identity', 0),
            'row_number': ('result_runner_identity_number_conflict', 'identity', 0),
        }
        actual = {}
        for kind in self.cases:
            with transaction.atomic():
                actual[kind] = self.snapshot(kind, True)
                transaction.set_rollback(True)
            expected = deepcopy(baseline[kind])
            if kind in changes:
                reason, category, revisions = changes[kind]
                for attempt, row in enumerate(expected, 1):
                    row.update(processed=False, reason=reason, circuit_reason=reason,
                        failures=attempt, tracking_failures=attempt, results=0, confirmed=False,
                        publications=0, revisions=revisions,
                        next_poll_seconds=3600 if category == 'identity' or attempt > 1 else 900,
                        tracking_next_poll_seconds=3600 if category == 'identity' or attempt > 1 else 900)
                    row['diagnostic'].update(reason=reason, category=category, fault=True,
                        needs_attention=category == 'identity' or attempt == 3,
                        attempts=attempt, category_attempts=attempt, repeated_content=attempt > 1)
            with self.subTest(kind=kind):
                self.assertEqual(actual[kind], expected)
        print('FLAG_ON_RECEIPT=' + json.dumps(actual, ensure_ascii=False, sort_keys=True))

    def test_switch_off_discards_semantic_gate_and_resumes_legacy_retry(self):
        actual = self.snapshot('name', (True, False, False, False))
        self.assertEqual(actual[0]['reason'], 'result_runner_identity_name_conflict')
        self.assertTrue(actual[0]['diagnostic']['needs_attention'])
        baseline = json.loads((ROOT / 'flag-off-baseline.json').read_text())['name']
        for index, (row, expected) in enumerate(zip(actual[1:], baseline), 1):
            # 已有累计故障保留；错误码/分类改变后，内容次数及 parser 告警阈值重新计数。
            expected['failures'] = expected['tracking_failures'] = index + 1
            self.assertEqual(row, expected)
        print('FLAG_ROLLBACK_RECEIPT=' + json.dumps(actual, ensure_ascii=False, sort_keys=True))


from django.test import TransactionTestCase
from django.db import connection, close_old_connections, connections
from unittest import skipUnless
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier


@skipUnless(connection.vendor == 'postgresql', 'requires PostgreSQL row locks')
@override_settings(**ResultIdentityReplayTests._overridden_settings)
class ResultIdentityConcurrentReplayTests(TransactionTestCase):
    setUp = ResultIdentityReplayTests.setUp
    fetch = ResultIdentityReplayTests.fetch
    prepare = ResultIdentityReplayTests.prepare

    def test_two_workers_same_claim_publish_once(self):
        self.prepare(131)
        claim=claim_due_enrollments(now=NOW,batch_size=10,ttl_seconds=240,
            enabled_providers=('jra',),enabled_regions=('japan_jra',),enabled_data_kinds=('result',))[0]
        barrier=Barrier(2)
        def fetch(url, **kwargs):
            value=self.fetch(url,**kwargs)
            barrier.wait(timeout=15)
            return value
        def run():
            close_old_connections()
            try:return run_multisource_claim(claim=claim,now=NOW,fetcher=fetch)
            finally:connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(run) for _ in range(2)]
            results=[f.result(timeout=30) for f in futures]
        self.assertEqual(sum(bool(r['processed']) for r in results),1,results)
        self.assertEqual(self.event.results.count(),18)
        self.assertEqual(models.RaceEventRevision.objects.filter(event=self.event).count(),1)
        self.assertEqual(models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).count(),1)
