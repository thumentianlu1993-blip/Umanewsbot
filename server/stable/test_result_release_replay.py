"""两场当前公开原件的隔离预演；生产控制态、失败根因均未假定。"""
from copy import deepcopy
from datetime import datetime, date, timedelta, timezone
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.db import connection, transaction
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from stable import models
from stable import test_result_identity_replay as replay
from stable.services.race_data_source_adapters import parse_multisource_policy
from stable.services.race_data_sync_enrollment import attach_multisource_observation
from stable.services.race_source_identity import identity_key
from stable.services.us_racing_sources import parse_toba_calendar
from stable.services.us_race_source import fetch_us_observation

ROOT=Path(__file__).parent/'fixtures/result_release_20261130'
CASES=json.loads((ROOT/'cases.json').read_text())
DOCS=json.loads((ROOT/'documents.json').read_text())
NOW=datetime(2026,11,30,8,0,tzinfo=timezone.utc)


@override_settings(**{**replay.ResultIdentityReplayTests._overridden_settings,
    'RACE_DATA_RESULT_COVERAGE_SHADOW_ENABLED':True,'RACE_DATA_RESULT_RECOVERY_ENABLED':True,
    'RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED':True,'RACE_DATA_SYNC_FUTURE_DISCOVERY_ENABLED':False,
    'RACE_DATA_RAW_MAX_UNCOMPRESSED_BYTES':1024*1024})
class ReleaseResultReplayTests(TestCase):
    def setUp(self):
        for guard in [patch('django.utils.timezone.now',return_value=NOW),
                      patch('requests.sessions.Session.request',side_effect=AssertionError('real network forbidden'))]:
            guard.start();self.addCleanup(guard.stop)
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        flag=override_settings(RACE_DATA_RAW_ARTIFACT_ROOTS=(self.temp.name,));flag.enable();self.addCleanup(flag.disable)
        self.calls=[];self.network_failed=False

    def fetch(self,url,**kwargs):
        self.calls.append(url)
        if self.network_failed:raise OSError('synthetic_discovery_network_failure')
        self.assertIn(url,DOCS,'undeclared fetch '+url)
        d=DOCS[url];raw=(ROOT/d['file']).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),d['fixture_sha256'])
        from stable.services.race_collection_failures import observe_response
        return observe_response(raw,url=url,provider='us_racing',region='united_states')

    def prepare(self,track,*,attach=True):
        self.case=deepcopy(next(c for c in CASES if c['track']==track));c=self.case
        target=next(t for t in parse_toba_calendar((ROOT/'toba-retained.html').read_bytes(),url='https://toba.org/graded-stakes/2026-races/')['items'] if t['race_name']==c['name'])
        self.event=models.RaceEvent.objects.create(id=c['local_id'],year=2026,slug=c['slug'],original_name=c['name'],
            country_region=c['country_region'],racecourse=c['racecourse'],local_date=date(2026,11,29),timezone_name=c['timezone'],
            race_datetime=datetime.fromisoformat(c['scheduled']),status='running',visibility_status='published',source_refs={'us_target_v1':target})
        for row in c['expected']:
            models.RaceEventRunner.objects.create(event=self.event,sort_order=int(row['horse_number']),horse_number=row['horse_number'],
                horse_name=row['horse_name']+(' (GB)' if track=='DMR' and row['horse_number']=='4' else ''),
                jockey_name='纪辉亮' if track=='CD' and row['horse_number']=='3' else '')
        p=replay.policy_payload('us_racing','united_states');p.update(valid_from=(NOW-timedelta(days=10)).isoformat(),valid_until=(NOW+timedelta(days=30)).isoformat())
        p['routes'][0].update(valid_from=p['valid_from'],valid_until=p['valid_until'],country_region='united_states',
            identity_namespace='release-us-v1',timezone=c['timezone'],venue_aliases={track:[c['racecourse']]},operator='us_racing',
            allowed_hosts=['toba.org','www1.drf.com','www.sportinglife.com'],allowed_path_prefixes=['/graded-stakes/','/StakesResults/','/displayChart.do','/racing/'])
        self.policy=parse_multisource_policy(p,now=NOW);self.route=self.policy.routes[0]
        for hook in [patch('stable.services.race_data_source_adapters.load_multisource_policy',return_value=self.policy),
                     patch('stable.services.race_data_source_adapters.fetch_source_page',side_effect=self.fetch)]:
            hook.start();self.addCleanup(hook.stop)
        if attach:
            value=fetch_us_observation(event=self.event,route=self.route,now=NOW,fetcher=self.fetch,kind='result')
            models.RaceEventIdentityKey.objects.create(event=self.event,**identity_key(value),evidence={'raw_sha256':value['raw_sha256']},matcher_version='v2')
            self.assertEqual(attach_multisource_observation(value,policy=self.policy,now=NOW).action,'acquired')
        return self.event

    def periodic(self):
        from stable.tasks import discover_future_race_data_sync_task
        return discover_future_race_data_sync_task()

    def worker(self):
        from stable.tasks import select_due_race_data_sync_task,sync_race_event_provider_task
        with patch('stable.tasks.sync_race_event_provider_task.apply_async') as send,self.captureOnCommitCallbacks(execute=True):
            selection=select_due_race_data_sync_task()
        self.assertEqual(selection['claimed'],1,selection)
        return sync_race_event_provider_task(**send.call_args.kwargs['kwargs'])

    def assert_public(self):
        self.event.refresh_from_db();self.assertIsNotNone(self.event.result_confirmed_at)
        rows={r.horse_number:r for r in self.event.results.all()}
        self.assertEqual(set(rows),{r['horse_number'] for r in self.case['expected']})
        response=self.client.get(reverse('public-race-detail',kwargs={'year':2026,'slug':self.event.slug}))
        soup=BeautifulSoup(response.content,'html.parser')
        table=next((t for t in soup.find_all('table') if '名次' in t.get_text() and '马号' in t.get_text()),None)
        self.assertIsNotNone(table);html_rows=table.select('tbody tr');self.assertEqual(len(html_rows),len(rows))
        receipt=[]
        for wanted in self.case['expected']:
            number=wanted['horse_number'];actual=rows[number]
            self.assertEqual((actual.horse_name,actual.running_status,actual.reported_finish_position,actual.jockey_name),
                             (wanted['horse_name'],wanted['status'],wanted['position'],wanted['actual_jockey']))
            cells=next(row.select('td') for row in html_rows if row.select('td')[1].get_text(strip=True)==number)
            self.assertIn(wanted['horse_name'],cells[2].get_text())
            self.assertEqual(cells[0].get_text(strip=True),str(wanted['position']) if wanted['position'] else '退赛')
            if wanted['actual_jockey']:
                self.assertIn(''.join(wanted['actual_jockey'].split()),''.join(' '.join(c.get_text() for c in cells).split()))
                proof=actual.raw_payload['field_provenance']['jockey_evidence']
                self.assertEqual(proof['source']['sha256'],DOCS[proof['source']['url']]['fixture_sha256'])
            receipt.append(dict(wanted,field_provenance=actual.raw_payload.get('field_provenance')))
        self.assertEqual(models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).count(),1)
        print('RELEASE_TARGET_RECEIPT='+json.dumps({'canonical':self.case['slug'],'test_event_pk':self.event.pk,'formal_rows':len(rows),'public_rows':len(html_rows),'rows':receipt,'production_baseline_simulated':True},ensure_ascii=False,sort_keys=True))

    def replay_and_restore(self,track):
        self.prepare(track)
        unrelated=models.RaceEvent.objects.create(year=2026,slug='unrelated-release-control',
            original_name='Unrelated control',country_region='united_states',local_date=date(2026,11,29))
        before=list(self.event.runners.values('horse_number','horse_name','jockey_name'))
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').delete()
        sid=transaction.savepoint()
        report=self.periodic()['result_coverage'];self.assertEqual(report['repairs'][0]['action'],'checkpoint_restored',report)
        self.assertTrue(self.worker()['processed']);self.assert_public()
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').update(next_poll_at=NOW)
        models.RaceEventLiveTracking.objects.filter(event=self.event).update(next_poll_at=NOW)
        self.assertTrue(self.worker()['processed']);self.assert_public()
        self.assertEqual(models.RaceEventRevision.objects.filter(event=self.event).count(),1)
        self.assertEqual(list(self.event.runners.values('horse_number','horse_name','jockey_name')),before)
        self.assertFalse(unrelated.results.exists())
        self.assertFalse(models.RaceEventRevision.objects.filter(event=unrelated).exists())
        transaction.savepoint_rollback(sid)
        self.event.refresh_from_db();self.assertEqual(self.event.results.count(),0);self.assertIsNone(self.event.result_confirmed_at)
        self.assertFalse(models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).exists())
        self.assertFalse(models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').exists())
        print('RELEASE_ROLLBACK_RECEIPT='+json.dumps({'canonical':self.case['slug'],'local_transaction_restored':True,'formal_rows':0,'production_restore_tested':False}))

    def test_delmar_actual_periodic_worker_public_and_idempotent_rollback(self):
        self.replay_and_restore('DMR')

    def test_chilukki_actual_collector_periodic_worker_public_and_idempotent_rollback(self):
        self.replay_and_restore('CD')

    def missing_registration(self,track):
        self.prepare(track,attach=False)
        value=fetch_us_observation(event=self.event,route=self.route,now=NOW,fetcher=self.fetch,kind='result')
        models.RaceEventIdentityKey.objects.create(event=self.event,**identity_key(value),
            evidence={'raw_sha256':value['raw_sha256']},matcher_version='v2')
        self.event.runners.all().delete()
        self.event.race_datetime=None;self.event.save(update_fields=['race_datetime'])
        report=self.periodic()['result_coverage']
        self.assertEqual(report['recovery']['attempted'],1,report)
        print('RELEASE_MISSING_REGISTRATION_RECEIPT='+json.dumps(report,default=str,sort_keys=True))
        self.assertEqual(self.event.results.count(),0)
        self.assertTrue(self.worker()['processed'])
        self.assert_public()

    def test_delmar_missing_time_roster_and_registration_recovered(self):
        self.missing_registration('DMR')

    def test_chilukki_missing_time_roster_and_registration_recovered(self):
        self.missing_registration('CD')

    def test_missing_authoritative_identity_stays_unpublished(self):
        self.prepare('CD',attach=False);self.event.runners.all().delete()
        self.event.race_datetime=None;self.event.save(update_fields=['race_datetime'])
        report=self.periodic()['result_coverage']
        self.assertEqual(report['recovery']['outcomes'][0]['sources'][0]['reason'],'strong_identity_required')
        self.assertFalse(models.RaceDataSyncEnrollment.objects.filter(event=self.event).exists())
        self.assertFalse(self.event.results.exists())
        self.assertFalse(models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).exists())

    def test_actual_task_default_off_and_shadow_no_new_writes_or_network(self):
        self.prepare('DMR',attach=False);self.calls=[]
        with override_settings(RACE_DATA_RESULT_COVERAGE_SHADOW_ENABLED=False,RACE_DATA_RESULT_RECOVERY_ENABLED=False,RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED=False):
            with CaptureQueriesContext(connection) as queries:result=self.periodic()
            self.assertEqual(result,{'enabled':False,'status':'disabled'});self.assertEqual(len(queries),0)
        with override_settings(RACE_DATA_RESULT_COVERAGE_SHADOW_ENABLED=True,RACE_DATA_RESULT_RECOVERY_ENABLED=False,RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED=False):
            with CaptureQueriesContext(connection) as queries:result=self.periodic()
            self.assertEqual(result['result_coverage']['mode'],'shadow')
            self.assertFalse(any(q['sql'].lstrip().upper().startswith(('INSERT','UPDATE','DELETE')) for q in queries))
            self.assertEqual(self.calls,[]);self.assertEqual(self.event.results.count(),0)

    def collect_chilukki(self,*,enabled=True):
        from types import SimpleNamespace
        from stable.services.us_race_source import ObservationStore
        from stable.services.us_flat_collection import collect_flat_results
        target=next(t for t in parse_toba_calendar((ROOT/'toba-retained.html').read_bytes(),url='https://toba.org/graded-stakes/2026-races/')['items'] if t['race_name']=='CHILUKKI S.')
        store=ObservationStore(route=SimpleNamespace(permits_url=lambda url:url in DOCS),now=NOW,fetcher=self.fetch)
        return collect_flat_results(store,start=date(2026,11,29),end=date(2026,11,29),
            target_keys={target['candidate_key']},recover_missing=enabled)

    def test_collector_repair_off_retains_original_rejection_on_accepts(self):
        old=self.collect_chilukki(enabled=False)
        self.assertEqual(old['results'],[])
        self.assertEqual(old['errors'][0]['reason'],'us_result_roster_mismatch:takethemoneyhoney,tkethemoneyhoney')
        fixed=self.collect_chilukki()
        self.assertEqual(fixed['errors'],[])
        self.assertEqual((fixed['runner_count'],fixed['scratch_count']),(8,2))
        self.assertEqual(models.RaceEventResult.objects.count(),0)

    def test_changed_original_bytes_do_not_receive_name_repair(self):
        original_fetch=self.fetch
        def changed(url,**kwargs):
            value=original_fetch(url,**kwargs)
            if DOCS[url]['file']=='drf-cd.pdf':
                from stable.services.race_collection_failures import observe_response
                return observe_response((ROOT/'drf-cd.pdf').read_bytes()+b'\n',url=url,provider='us_racing',region='united_states')
            return value
        self.fetch=changed
        report=self.collect_chilukki()
        self.assertEqual(report['results'],[])
        self.assertTrue(report['errors'][0]['reason'].startswith('us_result_roster_mismatch'))

    def test_same_name_wrong_program_or_placing_is_rejected_by_collector(self):
        from stable.services.us_flat_results import parse_sporting_life
        for field,value in [('program_number',99),('placing',2)]:
            with self.subTest(field=field):
                def conflicting(raw,identity):
                    result=parse_sporting_life(raw,identity)
                    next(r for r in result['runners'] if r['horse_name']=='Takethemoneyhoney')[field]=value
                    return result
                with patch('stable.services.us_flat_collection.parse_sporting_life',side_effect=conflicting):
                    report=self.collect_chilukki()
                self.assertEqual(report['results'],[])
                self.assertEqual(report['errors'][0]['reason'],'us_chart_name_identity_conflict')

    def test_wrong_race_original_is_rejected_by_collector(self):
        original_fetch=self.fetch
        def wrong_race(url,**kwargs):
            value=original_fetch(url,**kwargs)
            if DOCS[url]['file']=='drf-cd.pdf':
                from stable.services.race_collection_failures import observe_response
                return observe_response((ROOT/'drf-dmr.pdf').read_bytes(),url=url,provider='us_racing',region='united_states')
            return value
        self.fetch=wrong_race
        report=self.collect_chilukki()
        self.assertEqual(report['results'],[])
        self.assertTrue(report['errors'])
