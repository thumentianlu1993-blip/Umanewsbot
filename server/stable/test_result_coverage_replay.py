"""PR 2 本地入口回放：原件复用和合成故障明确分离，所有真实 HTTP 均拒绝。"""
import json
from datetime import timedelta
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings
from stable import models
from stable import test_result_identity_replay as replay
NOW = replay.NOW
from stable.services import race_data_sync_control as control, race_data_sync_providers as providers


@override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=True,
                   RACE_DATA_RAW_MAX_UNCOMPRESSED_BYTES=1024*1024)
class ResultSnapshotRecoveryTests(TestCase):
    def setUp(self):
        self.root = TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        settings = override_settings(RACE_DATA_RAW_ARTIFACT_ROOTS=(self.root.name,))
        settings.enable(); self.addCleanup(settings.disable)
        self.at = NOW
        self.kw = dict(provider='jra', region='japan_jra', scope_key='same-event-result-url',
                       data_kind='result', registry_digest='a'*64)
        self.capacity = patch.object(providers, 'reserve_race_data_transport_capacity',
                                     return_value=SimpleNamespace(allowed=True))
        self.reserve = self.capacity.start(); self.addCleanup(self.capacity.stop)
        network = patch('requests.sessions.Session.request', side_effect=AssertionError('network forbidden'))
        network.start(); self.addCleanup(network.stop)

    def run_fetch(self, fetch):
        return providers._get_or_fetch_shared_snapshot(**self.kw, run_id='old-worker', now=NOW,
            proposed_requests=1, clock=lambda:self.at, sleeper=lambda _:None, fetcher=fetch, waiter_max_polls=0)

    def publish_new(self, scope=None):
        self.at = NOW + timedelta(seconds=providers._SNAPSHOT_LEASE_TTL_SECONDS+1)
        kw = {**self.kw, **({'scope_key':scope} if scope else {})}
        claim = control.claim_snapshot_lease(**kw, owner_token='new-worker', now=self.at, ttl_seconds=60)
        cache_key = control.build_snapshot_cache_key(**kw)
        payload = {'html':'verified new response', 'scope':kw['scope_key']}
        _, sha = providers._write_snapshot_artifact(cache_key=cache_key, owner_token='new-worker', payload=payload)
        manifest = dict(schema_version=1, complete=True, cache_key=cache_key, artifact_sha256=sha,
                        registry_digest=kw['registry_digest'], fetched_at=self.at.isoformat(), page_count=1,item_count=1)
        self.assertEqual(control.publish_snapshot(**kw, owner_token='new-worker', expected_generation=claim.generation,
            artifact_sha256=sha, manifest=manifest, now=self.at).action,'published')
        return payload, sha

    def test_stale_publisher_reads_current_generation_without_refetch(self):
        expected = []
        def fetch():
            expected.append(self.publish_new())
            return {'html':'stale response'},1,1
        self.assertEqual(self.run_fetch(fetch), expected[0] if expected else (None,None))
        self.assertEqual(self.reserve.call_count,1)
        row = models.RaceDataSnapshotLease.objects.get(cache_key=control.build_snapshot_cache_key(**self.kw))
        self.assertEqual((row.lease_generation,row.state,row.error_code),(2,'complete',''))

    def test_expired_generation_reacquires_once_and_reserves_again(self):
        calls=[]
        def fetch():
            calls.append(1)
            if len(calls)==1:self.at=NOW+timedelta(seconds=providers._SNAPSHOT_LEASE_TTL_SECONDS+1)
            return {'attempt':len(calls)},1,1
        self.assertEqual(self.run_fetch(fetch)[0],{'attempt':2})
        self.assertEqual((len(calls),self.reserve.call_count),(2,2))

    def test_other_scope_cannot_supply_recovery(self):
        calls=[]
        def fetch():
            calls.append(1)
            if len(calls)==1:self.publish_new('different-event-result-url')
            return {'correct_scope':len(calls)},1,1
        self.assertEqual(self.run_fetch(fetch)[0],{'correct_scope':2})
        self.assertEqual(len(calls),2)

    def test_off_preserves_stale_failure_and_does_not_overwrite_winner(self):
        def fetch():
            self.publish_new()
            return {'html':'stale response'},1,1
        with override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False):
            with self.assertRaisesRegex(providers._ProviderSyncError,'snapshot_publish_cas_stale'):
                self.run_fetch(fetch)
        row=models.RaceDataSnapshotLease.objects.get(cache_key=control.build_snapshot_cache_key(**self.kw))
        self.assertEqual((row.lease_generation,row.state,row.error_code),(2,'complete',''))

    def test_recovery_capacity_rejection_does_not_fetch_again(self):
        self.reserve.side_effect=[SimpleNamespace(allowed=True),SimpleNamespace(allowed=False,reason_code='artifact_daily_requests_exceeded')]
        calls=[]
        def fetch():
            calls.append(1);self.at+=timedelta(seconds=providers._SNAPSHOT_LEASE_TTL_SECONDS+1)
            return {'attempt':1},1,1
        with self.assertRaisesRegex(providers._ProviderSyncError,'artifact_daily_requests_exceeded'):
            self.run_fetch(fetch)
        self.assertEqual((len(calls),self.reserve.call_count),(1,2))

    def test_recovery_does_not_change_racecard_snapshot_failure(self):
        self.kw['data_kind'] = 'racecard'
        def fetch():
            self.publish_new()
            return {'html':'stale racecard'},1,1
        with self.assertRaisesRegex(providers._ProviderSyncError,'snapshot_publish_cas_stale'):
            self.run_fetch(fetch)
        self.assertEqual(self.reserve.call_count,1)

    def test_recovery_still_obeys_capacity_and_stops_after_one_retry(self):
        calls=[]
        def fetch():
            calls.append(1);self.at+=timedelta(seconds=providers._SNAPSHOT_LEASE_TTL_SECONDS+1)
            return {'attempt':len(calls)},1,1
        with self.assertRaisesRegex(providers._ProviderSyncError,'snapshot_publish_cas_stale'):
            self.run_fetch(fetch)
        self.assertEqual(len(calls),2)


@override_settings(**{**replay.ResultIdentityReplayTests._overridden_settings,
    'RACE_DATA_RESULT_COVERAGE_SHADOW_ENABLED':True, 'RACE_DATA_RESULT_RECOVERY_ENABLED':True,
    'RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED':True})
class ResultCoverageReplayTests(TestCase):
    setUp=replay.ResultIdentityReplayTests.setUp
    fetch=replay.ResultIdentityReplayTests.fetch
    prepare=replay.ResultIdentityReplayTests.prepare
    run_claim=replay.ResultIdentityReplayTests.run_claim

    def unenroll(self, event_id=599, no_roster=False):
        self.prepare(event_id)
        models.RaceDataSyncSourceBinding.objects.filter(enrollment__event=self.event).delete()
        models.RaceDataSyncEnrollment.objects.filter(event=self.event).delete()
        models.RaceEventLifecycleControl.objects.filter(event=self.event).delete()
        models.RaceEventLiveTracking.objects.filter(event=self.event).delete()
        models.RaceEventProjectionControl.objects.filter(event=self.event).delete()
        if no_roster:self.event.runners.all().delete()

    def report(self, now=NOW, apply=False):
        from stable.services.result_coverage import reconcile_result_coverage
        return reconcile_result_coverage(now=now, policy=self.policy, apply=apply, fetcher=self.fetch)

    def test_shadow_four_layers_has_no_network_or_database_writes(self):
        from django.db import connection
        self.unenroll()
        def readonly(execute, sql, params, many, context):
            self.assertNotRegex(sql.lower(),r'^\s*(insert|update|delete|alter|create)\b')
            return execute(sql,params,many,context)
        with connection.execute_wrapper(readonly), patch.object(self,'fetch',side_effect=AssertionError('shadow fetch')):
            result=self.report()
        row=next(r for r in result['entries'] if r['event_id']==599)
        self.assertEqual(row.get('gap'),'not_scheduled')
        self.assertEqual(row['action'],'discover_approved_result')
        self.assertEqual(set(row['layers']),{'identity','scheduling','formal','public'})
        self.assertEqual(self.event.results.count(),0)
        print('PR2_SHADOW_RECEIPT='+json.dumps(result,sort_keys=True))

    def test_recovery_registers_missing_time_and_roster_then_normal_claim_publishes_once(self):
        self.unenroll(no_roster=True)
        self.event.race_datetime=None;self.event.local_start_time=None;self.event.save()
        self.assertEqual(self.report(apply=True).get('recovery',{}).get('attempted'),1)
        self.assertTrue(models.RaceDataSyncEnrollment.objects.filter(event=self.event).exists())
        self.assertEqual(self.event.results.count(),0)
        claims=control.claim_due_enrollments(now=NOW,batch_size=10,ttl_seconds=240,
            enabled_providers=('us_racing',),enabled_regions=('united_states',),enabled_data_kinds=('result',))
        self.assertEqual(len(claims),1)
        from stable.services.race_data_source_adapters import run_multisource_claim
        self.assertTrue(run_multisource_claim(claim=claims[0],now=NOW,fetcher=self.fetch)['processed'])
        self.assertTrue(self.run_claim()['processed'])
        self.assertEqual(self.event.results.count(),9)
        self.assertEqual(self.event.results.filter(running_status='scratched').count(),2)
        self.assertEqual(models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).count(),1)
        self.assertEqual(next(r for r in self.report()['entries'] if r['event_id']==599)['gap'],'complete')
        print('PR2_RECOVERY_RECEIPT='+json.dumps(self.report(),sort_keys=True))

    def test_off_returns_disabled_without_running_discovery(self):
        self.unenroll()
        with override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False), patch.object(self,'fetch',side_effect=AssertionError('off fetch')):
            self.assertEqual(self.report(apply=True).get('reason'),'recovery_disabled')
        self.assertFalse(models.RaceDataSyncEnrollment.objects.filter(event=self.event).exists())

    def test_pr1_four_real_fixtures_remain_complete_in_new_report(self):
        for event_id, count, scratched in ((131,18,0),(599,9,2),(605,9,1),(603,6,1)):
            with self.subTest(event_id=event_id):
                self.prepare(event_id)
                self.assertTrue(self.run_claim()['processed'])
                row=next(r for r in self.report()['entries'] if r['event_id']==event_id)
                self.assertEqual(row['gap'],'complete')
                self.assertEqual(row['layers']['formal']['rows'],count)
                self.assertEqual(row['layers']['public']['rows'],count)
                self.assertEqual(self.event.results.filter(running_status='scratched').count(),scratched)

    def test_t15_t30_cancelled_future_and_duplicate_are_not_results(self):
        self.unenroll()
        self.event.race_datetime=NOW-timedelta(minutes=15);self.event.save()
        row=self.report()['entries'][0]
        self.assertEqual(row.get('checkpoint'),'T+15')
        self.event.race_datetime=NOW-timedelta(minutes=30);self.event.save()
        self.assertEqual(self.report()['entries'][0]['checkpoint'],'T+30')
        self.event.race_datetime=NOW+timedelta(minutes=5);self.event.save()
        self.assertEqual(self.report()['entries'][0]['gap'],'awaiting_start')
        self.event.status='cancelled';self.event.save()
        self.assertEqual(self.report()['entries'][0]['action'],'none')
        self.assertEqual(self.report(apply=True).get('recovery',{}).get('attempted'),0)


    def test_network_failure_remains_visible_and_recovers_when_existing_retry_is_due(self):
        self.unenroll()
        with patch.object(self,'fetch',side_effect=ValueError('snapshot_fetch_failed')):
            failed=self.report(apply=True)
        self.assertEqual(failed['recovery']['outcomes'][0]['sources'][0]['reason'],'snapshot_fetch_failed')
        self.assertFalse(models.RaceDataSyncEnrollment.objects.filter(event=self.event).exists())
        with patch.object(self,'fetch',side_effect=AssertionError('must obey next_poll')):
            self.assertEqual(self.report(apply=True)['recovery']['attempted'],0)
        later=NOW+timedelta(hours=6,seconds=1)
        with patch('django.utils.timezone.now',return_value=later):
            recovered=self.report(now=later,apply=True)
        self.assertEqual(recovered['recovery']['outcomes'][0]['sources'][0]['reason'],'acquired')
        self.assertEqual(models.RaceDataSyncSourceBinding.objects.filter(enrollment__event=self.event).count(),1)
        self.assertEqual(self.report(now=later,apply=True)['recovery']['attempted'],0)

    def test_public_rows_match_official_fixture_and_formal_projection(self):
        from bs4 import BeautifulSoup
        from django.urls import reverse
        self.prepare(599)
        self.assertTrue(self.run_claim()['processed'])
        response=self.client.get(reverse('public-race-detail',kwargs={'year':2026,'slug':self.event.slug}))
        self.assertEqual(response.status_code,200)
        shown=response.context['results']
        expected={r['number']:(r['horse_name'],r['status'],r['reported_finish_position']) for r in self.case['expected']}
        self.assertEqual({r.horse_number:(r.horse_name,r.running_status,r.reported_finish_position) for r in shown},expected)
        soup=BeautifulSoup(response.content,'html.parser')
        table=next(t for t in soup.select('table') if t.select_one('th').get_text(strip=True)=='名次')
        actual=table.select('tbody > tr')
        self.assertEqual(len(actual),9)
        for row in actual:
            cells=row.select('td');number=cells[1].get_text(strip=True)
            self.assertIn(number,expected)
            self.assertIn(expected[number][0],cells[2].get_text(' ',strip=True))
            if expected[number][1]=='scratched':self.assertIn('退赛',cells[0].get_text())
            else:self.assertIn(str(expected[number][2]),cells[0].get_text())
        print('PR2_PUBLIC_RECEIPT='+json.dumps({'fixture_event':599,'rows':expected,'html_rows':len(actual)},sort_keys=True))
        models.RaceEventResult.objects.filter(event=self.event,horse_number='1').update(horse_name='Wrong Horse')
        self.assertFalse(self.report()['entries'][0]['layers']['formal']['complete'])

    def test_projection_exists_but_public_switch_off_is_separate_gap(self):
        self.prepare(599)
        self.assertTrue(self.run_claim()['processed'])
        with override_settings(RACE_DATA_SYNC_RESULT_PUBLIC_ENABLED=False):
            row=self.report()['entries'][0]
        self.assertTrue(row['layers']['formal']['complete'])
        self.assertFalse(row['layers']['public']['visible'])
        self.assertEqual((row['gap'],row['action']),('ingested_not_public','review_publication'))

    def test_no_denominator_shrink_on_policy_failure_or_deleted_checkpoint(self):
        self.prepare(599)
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event).delete()
        self.assertEqual(self.report()['entries'][0]['gap'],'scheduling_incomplete')
        from stable.services.result_coverage import build_result_coverage
        with patch('stable.services.race_data_source_adapters.load_multisource_policy',side_effect=ValueError('expired')):
            result=build_result_coverage(now=NOW)
        self.assertEqual((result['total'],result['entries'][0]['event_id']),(1,599))
        self.assertEqual(result['entries'][0]['reason'],'multisource_policy_unavailable')

    def test_duplicate_and_nonpublic_regions_do_not_expand_denominator(self):
        from django.contrib.auth import get_user_model
        self.unenroll()
        duplicate=models.RaceEvent.objects.create(year=2026,slug='duplicate',original_name=self.event.original_name,
            country_region='united_states',racecourse=self.event.racecourse,local_date=self.event.local_date,
            timezone_name=self.event.timezone_name,visibility_status='published')
        models.RaceEventProductCanonicalLink.objects.create(duplicate_event=duplicate,canonical_event=self.event,
            identity_sha256='a'*64,manifest_sha256='b'*64,
            approved_by=get_user_model().objects.create(username='reviewer'),approved_at=NOW)
        models.RaceEvent.objects.create(year=2026,slug='nonpublic',original_name='Ireland',country_region='ireland',visibility_status='published')
        self.assertEqual([r['event_id'] for r in self.report()['entries']],[599])

    def test_changed_date_cannot_register_or_publish(self):
        self.unenroll()
        self.event.local_date+=timedelta(days=1);self.event.save()
        result=self.report(apply=True)
        self.assertFalse(models.RaceDataSyncEnrollment.objects.filter(event=self.event).exists())
        self.assertFalse(self.event.results.exists())
        self.assertFalse(models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).exists())

    def test_unfinished_source_can_register_but_never_publishes_without_complete_terminal_roster(self):
        from stable.services.race_data_source_adapters import fetch_bound_observation
        self.unenroll(no_roster=True)
        def unfinished(**kwargs):
            value=fetch_bound_observation(**kwargs)
            value['result_phase']='provisional';value['roster_complete']=False
            return value
        with patch('stable.services.race_data_source_adapters.fetch_bound_observation',side_effect=unfinished):
            self.assertEqual(self.report(apply=True)['recovery']['outcomes'][0]['sources'][0]['reason'],'acquired')
            self.assertEqual(self.run_claim()['reason'],'result_incomplete')
        self.assertEqual(self.event.results.count(),0)
        self.assertFalse(models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).exists())
        self.assertEqual(self.report()['entries'][0]['gap'],'scheduled_pending')

    def test_command_shadow_is_explicit_and_independent_of_recovery(self):
        from io import StringIO
        import json
        from django.core.management import call_command
        self.unenroll()
        with override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False):
            out=StringIO();call_command('reconcile_result_coverage',event_ids=[599],stdout=out)
        result=json.loads(out.getvalue())
        self.assertEqual((result['mode'],result['total']),('shadow',1))
        self.assertFalse(models.RaceDataSyncEnrollment.objects.filter(event=self.event).exists())


from stable import test_us_flat_results as flat_tests

@override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=True)
class USResultPathRecoveryTests(TestCase):
    FIX=flat_tests.USDirectoryLagTests.FIX
    collect=flat_tests.USDirectoryLagTests.collect
    mutate_document=staticmethod(flat_tests.USDirectoryLagTests.mutate_document)

    def absent_name(self, documents, targets, final=False):
        from stable.services.us_flat_collection import SL_INDEX
        targets[:] = [t for t in targets if t['venue']=='BEL']
        # 合成“目录中有同场号码但标题不含赛名/等级”；终报原件仍保留原始全部行。
        detail=next(k for k in documents if '/belmont-park/' in k)
        documents[detail.rsplit('/',1)[0]+'/race-9']=documents[detail]
        def mutate(data):
            for meeting in data['meetings']:
                if meeting['meeting_summary']['course']['name']=='Belmont Park':
                    for summary in meeting['races']:
                        if summary['name'].startswith('Race 9 '):summary['name']='Race 9'
        self.mutate_document(documents,SL_INDEX+'2026-11-21',mutate)
        if final:targets[0].update(source_race_id='9',winner='Ground Support',field_size_raw='10')

    def test_path_miss_is_not_claimed_to_mean_unpublished(self):
        with self.assertRaisesRegex(ValueError,'^us_result_path_unresolved$'):
            self.collect(replace=self.absent_name,observe=True)

    def test_final_catalogue_anchor_can_use_only_existing_approved_chart_path(self):
        value,requested=self.collect(replace=lambda d,t:self.absent_name(d,t,True),observe=True)
        self.assertEqual((value['external_race_id'],len(value['roster'])),('BEL:2026-11-21:9',10))
        self.assertEqual(value['result_phase'],'official')
        self.assertIn('identity',value['roster_evidence']['sources'])
        self.assertLessEqual(len(requested),5)
        print('PR2_US_PATH_RECEIPT='+json.dumps({'synthetic_catalogue_anchor':True,'source':value['external_race_id'],
            'roster_count':len(value['roster']),'requests':requested},sort_keys=True))

    def test_flag_off_retains_old_not_published_contract(self):
        with override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False):
            with self.assertRaisesRegex(ValueError,'^not_published$'):
                self.collect(replace=lambda d,t:self.absent_name(d,t,True),observe=True)

    def test_explicit_unfinished_summary_remains_not_published(self):
        from stable.services.us_flat_collection import SL_INDEX
        def change(documents,targets):
            targets[:]=[t for t in targets if t['venue']=='BEL']
            def mutate(data):
                for meeting in data['meetings']:
                    for row in meeting['races']:row['race_stage']='RESULT'
            self.mutate_document(documents,SL_INDEX+'2026-11-21',mutate)
        with self.assertRaisesRegex(ValueError,'^not_published$'):
            self.collect(replace=change,observe=True)

    def test_conflicting_final_winner_never_passes(self):
        def change(documents,targets):
            self.absent_name(documents,targets,True)
            targets[0]['winner']='Different Horse'
        with self.assertRaisesRegex(ValueError,'^us_catalogue_winner_conflict$'):
            self.collect(replace=change,observe=True)


from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest import skipUnless
from django.db import connection, close_old_connections, connections
from django.test import TransactionTestCase

@skipUnless(connection.vendor == 'postgresql','requires PostgreSQL concurrency')
@override_settings(**ResultCoverageReplayTests._overridden_settings)
class ResultCoverageConcurrentTests(TransactionTestCase):
    setUp=replay.ResultIdentityReplayTests.setUp
    fetch=replay.ResultIdentityReplayTests.fetch
    prepare=replay.ResultIdentityReplayTests.prepare
    unenroll=ResultCoverageReplayTests.unenroll
    report=ResultCoverageReplayTests.report

    def test_two_recovery_workers_acquire_only_one_registration(self):
        self.unenroll(no_roster=True)
        barrier=Barrier(2)
        def run():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return self.report(apply=True)
            finally:connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=[f.result(timeout=30) for f in [pool.submit(run),pool.submit(run)]]
        self.assertEqual(models.RaceDataSyncEnrollment.objects.filter(event=self.event).count(),1)
        self.assertEqual(models.RaceDataSyncSourceBinding.objects.filter(enrollment__event=self.event).count(),1)
        self.assertEqual(models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').count(),1)
        self.assertEqual(sum(o['recovery']['attempted'] for o in outcomes),1)
        print('PR2_CONCURRENT_REGISTRATION_RECEIPT='+json.dumps([o['recovery'] for o in outcomes],sort_keys=True))
        self.assertEqual(self.event.results.count(),0)
        self.assertFalse(models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).exists())

    @override_settings(RACE_DATA_SYNC_FUTURE_DISCOVERY_ENABLED=False)
    def test_two_periodic_workers_restore_one_owned_missing_checkpoint(self):
        self.prepare(599)
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').delete()
        barrier=Barrier(2)
        def run():
            close_old_connections()
            try:
                from stable.tasks import discover_future_race_data_sync_task
                barrier.wait(timeout=10)
                return discover_future_race_data_sync_task()['result_coverage']
            finally:connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=[f.result(timeout=30) for f in [pool.submit(run),pool.submit(run)]]
        self.assertEqual(models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').count(),1)
        self.assertEqual(sum(r['action']=='checkpoint_restored' for o in outcomes for r in o['repairs']),1)
        self.assertEqual(self.event.results.count(),0)
        print('PR2_CONCURRENT_CHECKPOINT_RECEIPT='+json.dumps([o['repairs'] for o in outcomes],sort_keys=True))



@skipUnless(connection.vendor == 'postgresql','requires PostgreSQL concurrency')
@override_settings(**ResultSnapshotRecoveryTests._overridden_settings)
class ResultSnapshotConcurrentTests(TransactionTestCase):
    setUp=ResultSnapshotRecoveryTests.setUp
    run_fetch=ResultSnapshotRecoveryTests.run_fetch

    def test_new_worker_publishes_while_old_worker_is_fetching(self):
        ready,done=Event(),Event()
        def old():
            close_old_connections()
            def fetch():
                ready.set();self.assertTrue(done.wait(timeout=15))
                return {'worker':'old'},1,1
            try:return self.run_fetch(fetch)
            finally:connections.close_all()
        def new():
            close_old_connections()
            try:
                self.assertTrue(ready.wait(timeout=15))
                self.at=NOW+timedelta(seconds=providers._SNAPSHOT_LEASE_TTL_SECONDS+1)
                return providers._get_or_fetch_shared_snapshot(**self.kw,run_id='new-worker',now=self.at,
                    proposed_requests=1,clock=lambda:self.at,sleeper=lambda _:None,
                    fetcher=lambda:({'worker':'new'},1,1),waiter_max_polls=0)
            finally:
                done.set();connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first,second=pool.submit(old),pool.submit(new)
            winner=second.result(timeout=30);reused=first.result(timeout=30)
        self.assertEqual(reused,winner)
        self.assertEqual(winner[0],{'worker':'new'})
        print('PR2_CONCURRENT_SNAPSHOT_RECEIPT='+json.dumps({'old_worker_returned':reused,'new_worker_published':winner,'reservations':self.reserve.call_count},sort_keys=True))
        self.assertEqual(self.reserve.call_count,2)
        row=models.RaceDataSnapshotLease.objects.get(cache_key=control.build_snapshot_cache_key(**self.kw))
        self.assertEqual((row.lease_generation,row.state,row.error_code),(2,'complete',''))


@override_settings(**{**ResultCoverageReplayTests._overridden_settings,
                     'RACE_DATA_SYNC_FUTURE_DISCOVERY_ENABLED':False})
class ResultCoveragePeriodicTests(TestCase):
    setUp = ResultCoverageReplayTests.setUp
    fetch = ResultCoverageReplayTests.fetch
    prepare = ResultCoverageReplayTests.prepare
    run_claim = ResultCoverageReplayTests.run_claim
    unenroll = ResultCoverageReplayTests.unenroll

    def cycle(self, now=NOW):
        from stable.tasks import discover_future_race_data_sync_task
        with patch('django.utils.timezone.now',return_value=now):
            return discover_future_race_data_sync_task()

    @override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False,
                       RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED=False)
    def test_actual_periodic_shadow_entry_never_writes_or_fetches(self):
        from django.db import connection
        self.unenroll()
        def readonly(execute,sql,params,many,context):
            self.assertNotRegex(sql.lower(),r'^\s*(insert|update|delete|alter|create)\b')
            return execute(sql,params,many,context)
        with connection.execute_wrapper(readonly):
            result=self.cycle()
        self.assertEqual(result['result_coverage']['mode'],'shadow')
        self.assertEqual(result['result_coverage']['entries'][0]['event_id'],599)
        self.assertEqual(self.event.results.count(),0)

    @override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False,
                       RACE_DATA_RESULT_COVERAGE_SHADOW_ENABLED=False,
                       RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED=False)
    def test_both_off_preserve_actual_task_result_and_no_extra_queries(self):
        with self.assertNumQueries(0):
            self.assertEqual(self.cycle(),{'enabled':False,'status':'disabled'})

    @override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False,
                       RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED=False)
    def test_known_clock_t15_first_check_t30_triage_not_start_time(self):
        self.unenroll()
        start=NOW-timedelta(minutes=14)
        self.event.race_datetime=start;self.event.save()
        self.assertEqual(self.cycle()['result_coverage']['entries'],[])
        first=self.cycle(start+timedelta(minutes=15))['result_coverage']['entries'][0]
        self.assertEqual((first['checkpoint'],first['triage']),('T+15',''))
        late=self.cycle(start+timedelta(minutes=30))['result_coverage']['entries'][0]
        self.assertEqual((late['checkpoint'],late['triage']),('T+30','registration_missing'))

    def test_existing_owned_missing_checkpoint_is_restored_once_then_normal_task_claims(self):
        self.prepare(599)
        enrollment=models.RaceDataSyncEnrollment.objects.get(event=self.event)
        before=(enrollment.enrollment_generation,enrollment.source_set_digest)
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').delete()
        result=self.cycle()['result_coverage']
        self.assertEqual(result['repairs'][0]['action'],'checkpoint_restored')
        self.assertEqual(self.event.results.count(),0)
        self.cycle()
        self.assertEqual(models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').count(),1)
        enrollment.refresh_from_db()
        self.assertEqual((enrollment.enrollment_generation,enrollment.source_set_digest),before)
        from stable.tasks import select_due_race_data_sync_task
        with patch('stable.tasks.sync_race_event_provider_task.apply_async') as dispatch, self.captureOnCommitCallbacks(execute=True):
            selected=select_due_race_data_sync_task()
        self.assertEqual(selected['claimed'],1)
        self.assertEqual(dispatch.call_args.kwargs['kwargs']['event_id'],599)

    def test_partial_rows_do_not_mask_failed_collection_as_ingested(self):
        self.prepare(599);self.assertTrue(self.run_claim()['processed'])
        self.event.results.filter(horse_number='1').update(is_confirmed=False)
        self.event.result_confirmed_at=None;self.event.save()
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event).update(
            consecutive_failures=1,failure_diagnostic={'category':'network','fault':True})
        from stable.services.result_coverage import build_result_coverage
        row=build_result_coverage(now=NOW,policy=self.policy)['entries'][0]
        self.assertEqual(row['gap'],'scheduled_failed')
        self.assertFalse(row['layers']['formal']['complete'])
        self.assertFalse(row['layers']['public']['visible'])

    def add_event(self, event_id, priority='P2'):
        return models.RaceEvent.objects.create(id=event_id, year=2026, slug=f'cycle-{event_id}',
            original_name=f'Other race {event_id}', country_region=self.event.country_region,
            racecourse=self.event.racecourse, local_date=self.event.local_date,
            timezone_name=self.event.timezone_name, race_datetime=self.event.race_datetime,
            status='running', visibility_status='published', priority=priority)

    def test_priority_batch_rotates_and_unselected_event_is_untouched(self):
        self.unenroll()
        high=self.add_event(60001,'P0');middle=self.add_event(60002,'P1')
        original=models.RaceEvent.objects.get(pk=599).source_refs
        with patch('stable.services.result_coverage.CYCLE_BATCH_SIZE',2), patch(
                'stable.services.race_data_source_adapters.fetch_bound_observation',side_effect=OSError('snapshot_fetch_failed')) as fetch:
            first=self.cycle()['result_coverage']
            self.assertEqual([r['event_id'] for r in first['entries']],[high.pk,middle.pk])
            self.assertEqual((first['recovery']['attempted'],fetch.call_count),(2,2))
            self.assertEqual(models.RaceEvent.objects.get(pk=599).source_refs,original)
            second=self.cycle(NOW+timedelta(minutes=10))['result_coverage']
            self.assertIn(599,[r['event_id'] for r in second['entries']])
        self.assertEqual(models.RaceEventResult.objects.count(),0)
        print('PR2_PERIODIC_BUDGET_RECEIPT='+json.dumps({'first':first,'second':second},sort_keys=True))

    @override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False,
                       RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED=False)
    def test_readonly_page_bounds_queries_and_does_not_scan_all_history(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.unenroll()
        for event_id in range(60001,60026):
            self.add_event(event_id)
        ancient=self.add_event(60030)
        ancient.local_date-=timedelta(days=20);ancient.save()
        with CaptureQueriesContext(connection) as queries:
            report=self.cycle()['result_coverage']
        self.assertEqual(report['window_total'],26)
        self.assertLessEqual(report['total'],20)
        self.assertLessEqual(len(queries),18)
        self.assertNotIn(ancient.pk,[r['event_id'] for r in report['entries']])
        print('PR2_SHADOW_QUERY_RECEIPT='+json.dumps({'query_count':len(queries),'window_total':26,'page_rows':report['total']}))

    def test_active_claim_and_owner_drift_do_not_restore_checkpoint(self):
        self.prepare(599)
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event).delete()
        tracking=models.RaceEventLiveTracking.objects.get(event=self.event)
        tracking.active_attempt_token='other-worker';tracking.claim_expires_at=NOW+timedelta(minutes=2);tracking.save()
        self.assertEqual(self.cycle()['result_coverage']['repairs'],[])
        tracking.active_attempt_token='';tracking.claim_expires_at=None;tracking.save()
        models.RaceEventProjectionControl.objects.filter(event=self.event).update(owner_generation=99)
        self.assertEqual(self.cycle()['result_coverage']['repairs'],[])
        self.assertFalse(models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event).exists())

    def test_unknown_time_provisional_discovery_does_not_register(self):
        self.unenroll(no_roster=True)
        self.event.race_datetime=None;self.event.local_start_time=None;self.event.save()
        from stable.services import race_data_source_adapters as adapters
        real=adapters.fetch_bound_observation
        def unfinished(**kwargs):
            value=real(**{**kwargs,'fetcher':self.fetch})
            value['result_phase']='provisional';value['roster_complete']=False
            return value
        with patch.object(adapters,'fetch_bound_observation',side_effect=unfinished):
            report=self.cycle()['result_coverage']
        self.assertEqual(report['recovery']['outcomes'][0]['sources'][0]['reason'],'not_published')
        self.assertFalse(models.RaceDataSyncEnrollment.objects.filter(event=self.event).exists())
        self.assertEqual(self.event.results.count(),0)

    def test_periodic_t30_does_not_bypass_provider_retry_after(self):
        self.unenroll()
        self.event.race_datetime=NOW-timedelta(minutes=15);self.event.save()
        error=ValueError('http_429');error.retry_after=NOW+timedelta(hours=2)
        with patch('stable.services.race_data_source_adapters.fetch_bound_observation',side_effect=error) as fetch:
            first=self.cycle()['result_coverage']
            late=self.cycle(NOW+timedelta(minutes=15))['result_coverage']
            self.assertEqual(fetch.call_count,1)
        state=models.RaceEvent.objects.get(pk=599).source_refs['source_discovery_v2']
        self.assertGreaterEqual(state['next_poll_at'],error.retry_after.isoformat())
        self.assertEqual(self.event.results.count(),0)
        print('PR2_PERIODIC_RETRY_RECEIPT='+json.dumps({'first':first,'t30':late,'next_poll_at':state['next_poll_at']},sort_keys=True))

    def test_recovery_task_waits_until_t15_then_rechecks_at_t30(self):
        self.unenroll()
        start=NOW-timedelta(minutes=14)
        self.event.race_datetime=start;self.event.save()
        with patch('stable.services.race_data_source_adapters.fetch_bound_observation',
                   side_effect=OSError('snapshot_fetch_failed')) as fetch:
            early=self.cycle()['result_coverage']
            self.assertEqual((early['entries'],fetch.call_count),([],0))
            first=self.cycle(start+timedelta(minutes=15))['result_coverage']
            self.assertEqual((first['recovery']['attempted'],fetch.call_count),(1,1))
            self.cycle(start+timedelta(minutes=25))
            self.assertEqual(fetch.call_count,1)
            late=self.cycle(start+timedelta(minutes=30))['result_coverage']
            self.assertEqual((late['recovery']['attempted'],fetch.call_count),(1,2))
            self.assertEqual(late['entries'][0]['triage'],'discovery_network_retry')
        self.assertFalse(models.RaceDataSyncEnrollment.objects.filter(event=self.event).exists())
        self.assertEqual(self.event.results.count(),0)
        print('PR2_T15_T30_RECOVERY_RECEIPT='+json.dumps({'first':first,'t30':late},sort_keys=True))

    def test_restored_checkpoint_keeps_tracking_not_before_boundary(self):
        self.prepare(599)
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').delete()
        not_before=NOW+timedelta(hours=2)
        models.RaceEventLiveTracking.objects.filter(event=self.event).update(next_poll_at=not_before,consecutive_failures=1)
        self.assertEqual(self.cycle()['result_coverage']['repairs'][0]['action'],'checkpoint_restored')
        cp=models.RaceEventLiveProviderCheckpoint.objects.get(tracking__event=self.event,data_kind='result')
        self.assertEqual(cp.next_poll_at,not_before)
        self.assertFalse(control.claim_due_enrollments(now=NOW,batch_size=10,ttl_seconds=240,
            enabled_providers=('us_racing',),enabled_regions=('united_states',),enabled_data_kinds=('result',)))

    def test_bound_admission_batch_does_not_add_queries_per_event(self):
        from django.test.utils import CaptureQueriesContext
        from stable.services.result_coverage import build_result_coverage
        self.prepare(599)
        with CaptureQueriesContext(connection) as one:
            first=build_result_coverage(now=NOW,policy=self.policy)
        self.prepare(603);self.prepare(605)
        with CaptureQueriesContext(connection) as three:
            report=build_result_coverage(now=NOW,policy=self.policy)
        self.assertTrue(all(r['layers']['scheduling']['ready'] for r in report['entries']))
        self.assertEqual((first['total'],report['total']),(1,3))
        self.assertEqual(len(one),len(three))
        self.assertLessEqual(len(three),16)
        print('PR2_BOUND_QUERY_RECEIPT='+json.dumps({'one_event':len(one),'three_events':len(three)}))


    def test_periodic_recoverable_error_does_not_stop_legacy_or_multisource(self):
        from stable.tasks import discover_future_race_data_sync_task
        for recovery in (False,True):
            with self.subTest(recovery=recovery), override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=recovery), patch(
                    'stable.services.result_coverage.run_periodic_result_coverage',side_effect=ValueError('invalid_coverage_data')), patch(
                    'stable.services.race_data_sync_enrollment.discover_multisource_events',return_value={'attempted':0}) as discover, patch(
                    'stable.tasks._discover_future_race_data_sync_legacy_task',return_value={'status':'legacy_ok'}) as legacy:
                result=discover_future_race_data_sync_task()
                self.assertEqual(result['result_coverage']['status'],'degraded')
                self.assertEqual(result['result_coverage']['error']['reason'],'invalid_coverage_data')
                self.assertTrue(result['result_coverage']['retry_at'])
                self.assertEqual(result['status'],'legacy_ok')
                self.assertEqual((discover.call_count,legacy.call_count),(1,1))

    def test_periodic_system_error_is_not_reported_as_healthy(self):
        from django.db import OperationalError
        from stable.tasks import discover_future_race_data_sync_task
        for error in (OperationalError('database unavailable'),MemoryError('memory unavailable')):
            with self.subTest(error=type(error).__name__), patch(
                    'stable.services.result_coverage.run_periodic_result_coverage',side_effect=error), self.assertRaises(type(error)):
                discover_future_race_data_sync_task()


    def test_single_bad_discovery_state_preserves_other_event_and_shared_budget(self):
        from stable.services import race_data_sync_enrollment as enrollment
        self.unenroll()
        fetch=patch('stable.services.race_data_source_adapters.fetch_source_page',side_effect=self.fetch)
        fetch.start();self.addCleanup(fetch.stop)
        bad=self.add_event(60001)
        bad.source_refs={'source_discovery_v2':{'route_cursor':'invalid'}};bad.save()
        real=enrollment.discover_multisource_events
        with patch.object(enrollment,'discover_multisource_events',wraps=real) as discover, patch(
                'stable.tasks._discover_future_race_data_sync_legacy_task',return_value={'status':'legacy_ok'}) as legacy:
            result=self.cycle()
        coverage=result['result_coverage']
        self.assertEqual(coverage['status'],'degraded')
        self.assertTrue(models.RaceDataSyncEnrollment.objects.filter(event_id=599).exists())
        self.assertFalse(models.RaceDataSyncEnrollment.objects.filter(event=bad).exists())
        self.assertEqual(coverage['budget_used'],2)
        self.assertEqual(discover.call_args.kwargs['max_events'],18)
        self.assertTrue(discover.call_args.kwargs['exclude_result_recovery_window'])
        self.assertEqual(legacy.call_count,1)
        self.assertEqual(models.RaceEventResult.objects.count(),0)
        bad.refresh_from_db()
        self.assertEqual(bad.source_refs['result_coverage_v1']['failures'][0]['error_type'],'TypeError')
        retry=self.cycle(NOW+timedelta(minutes=10))['result_coverage']
        self.assertEqual(retry['status'],'degraded')
        self.assertEqual(models.RaceDataSyncEnrollment.objects.filter(event_id=599).count(),1)
        print('PR2_PARTIAL_DISCOVERY_RECEIPT='+json.dumps({'first':coverage,'retry':retry},sort_keys=True))

    def test_error_after_periodic_partial_success_preserves_consumed_budget(self):
        from stable.services import result_coverage as coverage, race_data_sync_enrollment as enrollment
        self.unenroll()
        fetch=patch('stable.services.race_data_source_adapters.fetch_source_page',side_effect=self.fetch)
        fetch.start();self.addCleanup(fetch.stop)
        real=coverage.run_periodic_result_coverage
        def partial_then_error(**kwargs):
            result=real(**kwargs)
            self.assertEqual(result['budget_used'],1)
            raise ValueError('after_partial_success')
        with patch.object(coverage,'run_periodic_result_coverage',side_effect=partial_then_error), patch.object(
                enrollment,'discover_multisource_events',wraps=enrollment.discover_multisource_events) as discover, patch(
                'stable.tasks._discover_future_race_data_sync_legacy_task',return_value={'status':'legacy_ok'}) as legacy:
            result=self.cycle()
        self.assertEqual(result['result_coverage']['status'],'degraded')
        self.assertEqual(result['result_coverage']['budget_used'],1)
        self.assertEqual(discover.call_args.kwargs['max_events'],19)
        self.assertEqual(legacy.call_count,1)
        self.assertEqual(models.RaceDataSyncEnrollment.objects.filter(event_id=599).count(),1)
        self.assertEqual(models.RaceEventResult.objects.count(),0)

    def test_partial_checkpoint_repair_error_keeps_success_and_continues(self):
        from stable.services import result_coverage as coverage, race_data_sync_enrollment as enrollment
        for event_id in (599,603,605):self.prepare(event_id)
        models.RaceEventLiveProviderCheckpoint.objects.filter(data_kind='result').delete()
        real=coverage.restore_missing_result_checkpoint
        def one_bad(**kwargs):
            if kwargs['event_id']==603:raise ValueError('invalid_checkpoint_data')
            return real(**kwargs)
        with patch.object(coverage,'restore_missing_result_checkpoint',side_effect=one_bad), patch.object(
                enrollment,'discover_multisource_events',wraps=enrollment.discover_multisource_events) as discover:
            result=self.cycle()['result_coverage']
        self.assertEqual(result['status'],'degraded')
        self.assertEqual(result['budget_used'],3)
        self.assertEqual(discover.call_args.kwargs['max_events'],17)
        self.assertEqual(set(models.RaceEventLiveProviderCheckpoint.objects.filter(data_kind='result').values_list('tracking__event_id',flat=True)),{599,605})
        self.assertEqual(models.RaceEventResult.objects.count(),0)

    @override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False,
                       RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED=False)
    def test_shadow_bad_json_row_is_reported_without_writes_or_unsafe_actions(self):
        from django.db import connection
        self.unenroll()
        bad=self.add_event(60001)
        bad.source_refs={'source_discovery_v2':{'failure_diagnostics':{'broken':None}}};bad.save()
        def readonly(execute,sql,params,many,context):
            self.assertNotRegex(sql.lower(),r'^\s*(insert|update|delete|alter|create)\b')
            return execute(sql,params,many,context)
        with connection.execute_wrapper(readonly):
            report=self.cycle()['result_coverage']
        self.assertEqual(report['status'],'degraded')
        self.assertEqual(report['total'],2)
        row=next(r for r in report['entries'] if r['event_id']==bad.pk)
        self.assertEqual((row['gap'],row['action']),('coverage_error','review_data'))
        self.assertEqual(row['error']['error_type'],'AttributeError')
        self.assertEqual(models.RaceEventResult.objects.count(),0)
