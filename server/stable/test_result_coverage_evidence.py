"""四场当前原件回放；历史故障以明确的合成注入模拟，不声称重现当时公网。"""
from copy import deepcopy
from datetime import datetime, date, timedelta, timezone
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from django.test import TestCase, override_settings
from stable import models
from stable import test_result_identity_replay as replay
from stable.services.race_source_identity import identity_key
from stable.services.race_data_source_adapters import parse_multisource_policy, parse_jra_observation
from stable.services.race_data_sync_enrollment import attach_multisource_observation
from stable.services.us_flat_results import horse_key
from stable.services.us_racing_sources import parse_toba_calendar

ROOT = Path(__file__).parent/'fixtures/result_coverage_20261130'
CASES = json.loads((ROOT/'cases.json').read_text())
DOCUMENTS = json.loads((ROOT/'documents.json').read_text())
NOW = datetime(2026,11,29,19,10,tzinfo=timezone.utc)


@override_settings(**{**replay.ResultIdentityReplayTests._overridden_settings,
    'RACE_DATA_RESULT_COVERAGE_SHADOW_ENABLED':True, 'RACE_DATA_RESULT_RECOVERY_ENABLED':True,
    'RACE_DATA_RAW_MAX_UNCOMPRESSED_BYTES':1024*1024,
    'RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED':True, 'RACE_DATA_SYNC_FUTURE_DISCOVERY_ENABLED':False})
class ResultCoverageEvidenceTests(TestCase):
    def setUp(self):
        clock=patch('django.utils.timezone.now',return_value=NOW)
        self.clock=clock.start();self.addCleanup(clock.stop)
        network=patch('requests.sessions.Session.request',side_effect=AssertionError('real network forbidden'))
        network.start();self.addCleanup(network.stop)
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        flags=override_settings(RACE_DATA_RAW_ARTIFACT_ROOTS=(self.temp.name,))
        flags.enable();self.addCleanup(flags.disable)
        self.calls=[];self.network_failure=False;self.directory_lag=False;self.cas=False;self.cas_receipt=None

    def fetch(self,url,**kwargs):
        self.calls.append(url)
        if self.network_failure:
            raise OSError('snapshot_fetch_failed')
        self.assertIn(url,DOCUMENTS,'replay cannot request undeclared document: '+url)
        doc=DOCUMENTS[url];raw=(ROOT/doc['file']).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),doc['fixture_sha256'])
        if self.directory_lag and '/StakesResults/' in url:
            soup=BeautifulSoup(raw,'html.parser')
            for tr in soup.find_all('tr'):
                if self.case['name'].split()[0].lower() in tr.get_text().lower():tr.decompose()
            raw=str(soup).encode()
        if self.cas and '/datafile/seiseki/' in url:
            raw=self.cas_snapshot(url,raw)
        from stable.services.race_collection_failures import observe_response
        value=raw.decode('shift_jis') if self.case['id']==130 else raw
        return observe_response(value,url=url,provider=self.route.provider,region=self.route.region)

    def cas_snapshot(self,url,raw):
        from stable.services import race_data_sync_providers as providers
        self.cas=False
        at=NOW
        kw=dict(provider='jra',region='japan_jra',scope_key=url,data_kind='result',
                registry_digest=self.route.digest,proposed_requests=1,sleeper=lambda _:None,waiter_max_polls=0)
        expected=raw.decode('shift_jis')
        winner=[]
        def old_fetch():
            nonlocal at
            at=NOW+timedelta(seconds=providers._SNAPSHOT_LEASE_TTL_SECONDS+1)
            winner.append(providers._get_or_fetch_shared_snapshot(**kw,run_id='new-worker',now=at,
                clock=lambda:at,fetcher=lambda:({'html':expected},1,11)))
            return {'html':'synthetic obsolete response'},1,1
        with patch.object(providers,'reserve_race_data_transport_capacity',return_value=SimpleNamespace(allowed=True)) as capacity:
            result=providers._get_or_fetch_shared_snapshot(**kw,run_id='old-worker',now=NOW,clock=lambda:at,fetcher=old_fetch)
        self.assertEqual(result,winner[0]);self.assertEqual(capacity.call_count,2)
        self.cas_receipt=dict(synthetic_stale_worker=True,winner_reused=True,reservations=2,sha256=result[1])
        return result[0]['html'].encode('shift_jis')

    def prepare(self,event_id):
        self.case=deepcopy(next(c for c in CASES if c['id']==event_id));c=self.case
        japanese=event_id==130
        provider,region=('jra','japan_jra') if japanese else ('us_racing','united_states')
        target=None
        if not japanese:
            raw=(ROOT/'toba-cached-calendar.html').read_bytes()
            target=next(t for t in parse_toba_calendar(raw,url='https://toba.org/graded-stakes/2026-races/')['items'] if t['race_name']==c['name'])
        self.event=models.RaceEvent.objects.create(id=event_id,year=2026,slug='coverage-evidence-'+str(event_id),
            original_name=c['name'],country_region=c['country_region'],racecourse=c['racecourse'],
            local_date=date.fromisoformat(c['date']),timezone_name=c['timezone_name'],
            race_datetime=datetime.fromisoformat(c['race_datetime']),status='running',visibility_status='published',
            source_refs={'us_target_v1':target} if target else {})
        p=replay.policy_payload(provider,region)
        p.update(valid_from=(NOW-timedelta(days=10)).isoformat(),valid_until=(NOW+timedelta(days=30)).isoformat())
        r=p['routes'][0];r.update(valid_from=p['valid_from'],valid_until=p['valid_until'],
            country_region=c['country_region'],identity_namespace='coverage-jra-v1' if japanese else 'coverage-us-v1',
            timezone=c['timezone_name'],venue_aliases={c['venue']:[c['racecourse']]},operator=provider,
            allowed_hosts=['www.jra.go.jp'] if japanese else ['toba.org','www1.drf.com','www.sportinglife.com'],
            allowed_path_prefixes=['/datafile/seiseki/'] if japanese else ['/graded-stakes/','/StakesResults/','/displayChart.do','/racing/'])
        self.policy=parse_multisource_policy(p,now=NOW);self.route=self.policy.routes[0]
        loader=patch('stable.services.race_data_source_adapters.load_multisource_policy',return_value=self.policy)
        loader.start();self.addCleanup(loader.stop)
        page=patch('stable.services.race_data_source_adapters.fetch_source_page',side_effect=self.fetch)
        page.start();self.addCleanup(page.stop)
        if japanese:
            # 仅本地脚手架：从此次官方全表录入参赛集合，不能冒充历史出马表。
            for n,row in enumerate(c['expected'],1):
                models.RaceEventRunner.objects.create(event=self.event,sort_order=n,
                    horse_number=row['horse_number'],horse_name=row['horse_name'])
            value=parse_jra_observation(self.fetch(c['url']),url=c['url'],route=self.route,now=NOW)
        else:
            from stable.services.us_race_source import fetch_us_observation
            value=fetch_us_observation(event=self.event,route=self.route,now=NOW,fetcher=self.fetch,kind='result')
        models.RaceEventIdentityKey.objects.create(event=self.event,**identity_key(value),
            evidence={'raw_sha256':value['raw_sha256']},matcher_version='v2')
        decision=attach_multisource_observation(value,policy=self.policy,now=NOW)
        self.assertEqual(decision.action,'acquired',decision)
        self.external_race_id=value['external_race_id']
        return value

    def remove_registration(self):
        models.RaceDataSyncSourceBinding.objects.filter(enrollment__event=self.event).delete()
        models.RaceDataSyncEnrollment.objects.filter(event=self.event).delete()
        models.RaceEventLifecycleControl.objects.filter(event=self.event).delete()
        models.RaceEventLiveTracking.objects.filter(event=self.event).delete()
        models.RaceEventProjectionControl.objects.filter(event=self.event).delete()

    def periodic(self):
        from stable.tasks import discover_future_race_data_sync_task
        return discover_future_race_data_sync_task()['result_coverage']

    def normal_task_claim(self):
        from stable.tasks import select_due_race_data_sync_task,sync_race_event_provider_task
        with patch('stable.tasks.sync_race_event_provider_task.apply_async') as send, self.captureOnCommitCallbacks(execute=True):
            selected=select_due_race_data_sync_task()
        self.assertEqual(selected['claimed'],1,selected)
        return sync_race_event_provider_task(**send.call_args.kwargs['kwargs'])

    def assert_official_database_public(self):
        from django.urls import reverse
        expected={r['horse_number']:(r['horse_name'],r['status'],r['position']) for r in self.case['expected']}
        actual={r.horse_number:(r.horse_name,r.running_status,r.reported_finish_position) for r in self.event.results.all()}
        self.assertEqual(set(actual),set(expected))
        for number,want in expected.items():
            got=actual[number]
            self.assertEqual(got[1:],want[1:])
            self.assertEqual(got[0],want[0])
        self.event.refresh_from_db();self.assertIsNotNone(self.event.result_confirmed_at)
        response=self.client.get(reverse('public-race-detail',kwargs={'year':2026,'slug':self.event.slug}))
        self.assertEqual(response.status_code,200)
        soup=BeautifulSoup(response.content,'html.parser')
        table=soup.select_one('table[data-race-result-table]')
        # 使用与既有 PR 1 页面回放一致的真实 tbody，不把页面 HTTP 200 当赛果可见。
        if table is None:
            table=next((t for t in soup.find_all('table') if '名次' in t.get_text() and '马号' in t.get_text()),None)
        self.assertIsNotNone(table)
        html_rows=table.select('tbody tr')
        self.assertEqual(len(html_rows),len(expected))
        for row in html_rows:
            cells=row.select('td');number=cells[1].get_text(strip=True)
            self.assertIn(number,expected)
            name,status,position=expected[number]
            self.assertIn(name,cells[2].get_text(' ',strip=True))
            if status=='scratched':self.assertIn('退赛',cells[0].get_text())
            else:self.assertEqual(cells[0].get_text(strip=True),str(position))
        riders={}
        for number,want in self.case['verified_actual_jockeys'].items():
            formal=self.event.results.get(horse_number=number)
            html=next(r for r in html_rows if r.select('td')[1].get_text(strip=True)==number)
            self.assertEqual(''.join(formal.jockey_name.split()),''.join(want.split()))
            self.assertIn(''.join(want.split()),''.join(html.get_text().split()))
            if self.event.pk != 130:
                evidence=formal.raw_payload['field_provenance']['jockey_evidence']
                self.assertEqual(evidence['source']['url'],DOCUMENTS[evidence['source']['url']]['url'])
                self.assertEqual(evidence['source']['sha256'],DOCUMENTS[evidence['source']['url']]['fixture_sha256'])
                self.assertTrue(evidence['chart_raw'])
            riders[number]=formal.jockey_name
        print('PR2_ACTUAL_JOCKEY_RECEIPT='+json.dumps(dict(event_id=self.event.pk,riders=riders),ensure_ascii=False,sort_keys=True))
        self.assertEqual(models.RaceEventRevisionPublication.objects.filter(revision__event=self.event).count(),1)
        report=self.periodic()
        self.assertEqual(report['entries'][0]['gap'],'complete')
        print('PR2_REAL_EVENT_RECEIPT='+json.dumps(dict(event_id=self.event.pk,external_race_id=self.external_race_id,
            formal_rows=len(actual),public_html_rows=len(html_rows),scratched=sum(x[1]=='scratched' for x in actual.values()),
            source_expected=expected,cas=self.cas_receipt,synthetic_failure=True,historical_failure_raw_available=False),ensure_ascii=False,sort_keys=True))

    def test_kyoto_current_official_with_synthetic_cas_stale(self):
        self.prepare(130)
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').delete()
        self.assertEqual(self.periodic()['repairs'][0]['action'],'checkpoint_restored')
        self.cas=True
        self.assertTrue(self.normal_task_claim()['processed'])
        self.assert_official_database_public()

    def test_actual_jockey_conflict_provenance_and_replay_are_stable(self):
        self.prepare(587)
        self.assertTrue(self.normal_task_claim()['processed'])
        rider=self.event.results.get(horse_number='6')
        self.assertEqual(rider.jockey_name,'Flavien Prat')
        evidence=rider.raw_payload['field_provenance']['jockey_evidence']
        self.assertEqual(evidence['chart_raw'],'PratF')
        self.assertEqual(evidence['supplement_reported'],'Tyler Gaffalione')
        self.assertTrue(evidence['supplement_conflict'])
        self.assertEqual(evidence['name_source']['sha256'],DOCUMENTS[evidence['name_source']['url']]['fixture_sha256'])
        models.RaceEventLiveProviderCheckpoint.objects.filter(tracking__event=self.event,data_kind='result').update(next_poll_at=NOW)
        models.RaceEventLiveTracking.objects.filter(event=self.event).update(next_poll_at=NOW)
        self.assertTrue(self.normal_task_claim()['processed'])
        self.assertEqual(models.RaceEventRevision.objects.filter(event=self.event).count(),1)
        self.assert_official_database_public()

    def test_jockey_flag_off_and_missing_or_ambiguous_chart_evidence(self):
        from stable.services.us_race_source import fetch_us_observation
        from stable.services import us_flat_collection as collection
        from stable.services import us_flat_results as flat
        self.prepare(604)
        real=flat.parse_sporting_life
        def wrong_supplement(raw,identity):
            parsed=real(raw,identity)
            parsed['runners'][0]['jockey']='Tyler Gaffalione'
            return parsed
        def fetch():
            return fetch_us_observation(event=self.event,route=self.route,now=NOW,fetcher=self.fetch,kind='result')['roster'][0]
        with patch.object(collection,'parse_sporting_life',side_effect=wrong_supplement):
            with override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False):
                old=fetch()
                self.assertEqual(old['jockey_name'],'Tyler Gaffalione')
                self.assertNotIn('jockey_evidence',old['field_provenance'])
            repaired=fetch()
            self.assertEqual(repaired['jockey_name'],'VelazquezJR')
            self.assertTrue(repaired['field_provenance']['jockey_evidence']['supplement_conflict'])
        real_chart=flat.parse_chart
        for raw in ('', '?', 'Unknown'):
            def missing(body,identity):
                parsed=real_chart(body,identity);parsed['runners'][0]['jockey_raw']=raw;return parsed
            with self.subTest(raw=raw),patch.object(collection,'parse_chart',side_effect=missing):
                row=fetch()
                self.assertEqual(row['jockey_name'],'')
                self.assertEqual(row['field_provenance']['jockey_evidence']['basis'],'actual_jockey_unavailable')
        def ambiguous(raw,identity):
            parsed=real(raw,identity)
            parsed['scratches'][0]['jockey']='James Velazquez'
            return parsed
        with patch.object(collection,'parse_sporting_life',side_effect=ambiguous):
            row=fetch()
            self.assertEqual(row['jockey_name'],'VelazquezJR')
            self.assertEqual(row['field_provenance']['jockey_evidence']['name_candidates'],2)
        self.assertEqual(self.event.results.count(),0)

    def directory_recovery(self,event_id):
        self.prepare(event_id);self.remove_registration();self.directory_lag=True
        report=self.periodic()
        self.assertEqual(report['recovery']['outcomes'][0]['sources'][0]['reason'],'acquired',report)
        self.assertEqual(self.event.results.count(),0)
        self.assertTrue(self.normal_task_claim()['processed'])
        self.assert_official_database_public()

    def test_golden_rod_current_official_with_explicit_directory_omission(self):
        self.directory_recovery(587)

    def test_clark_current_chart_with_explicit_directory_omission(self):
        self.directory_recovery(593)

    def test_seabiscuit_current_official_with_discovery_network_failure(self):
        self.prepare(604);self.remove_registration();self.network_failure=True
        first=self.periodic()
        self.assertTrue(first['recovery']['outcomes'] and first['recovery']['outcomes'][0].get('sources'),first)
        self.assertEqual(first['recovery']['outcomes'][0]['sources'][0]['reason'],'snapshot_fetch_failed')
        self.assertEqual(self.event.results.count(),0)
        self.network_failure=False;self.clock.return_value=NOW+timedelta(minutes=10)
        self.assertEqual(self.periodic()['recovery']['outcomes'][0]['sources'][0]['reason'],'acquired')
        self.assertTrue(self.normal_task_claim()['processed'])
        self.assert_official_database_public()

    def test_flag_off_preserves_old_sponsored_title_failure(self):
        from stable.services.us_race_source import fetch_us_observation
        self.prepare(587)
        with override_settings(RACE_DATA_RESULT_RECOVERY_ENABLED=False):
            with self.assertRaisesRegex(ValueError,'^not_published$'):
                fetch_us_observation(event=self.event,route=self.route,now=NOW,fetcher=self.fetch,kind='result')
        self.assertEqual(self.event.results.count(),0)

    def test_sponsored_title_evidence_rejects_other_date_venue_grade_name_and_duplicates(self):
        from stable.services.us_flat_collection import drf_directory,select_chart
        targets=parse_toba_calendar((ROOT/'toba-cached-calendar.html').read_bytes(),url='https://toba.org/graded-stakes/2026-races/')['items']
        directory=drf_directory((ROOT/'b16c8c258c4c5ce3.html').read_bytes())
        target=next(t for t in targets if t['race_name']=='GOLDEN ROD S.')
        self.assertEqual(select_chart(target,directory,recover_missing=True)['race_number'],10)
        for change in ({'local_date':'2025-11-28'},{'venue':'DMR'},{'grade':'G1'},{'race_name':'OTHER GOLDEN ROD S.'}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError,'^not_published$'):
                select_chart({**target,**change},directory,recover_missing=True)
        matching=next(r for r in directory if r['track']=='CD' and r['date']=='2026-11-28')
        with self.assertRaisesRegex(ValueError,'us_chart_identity_missing_or_ambiguous'):
            select_chart(target,directory+[matching],recover_missing=True)
