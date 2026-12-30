"""英国固定来源身份到公开页的完整路径；离线原件和独立本地数据库。"""
import json
from datetime import date,datetime,timezone
from unittest.mock import patch
from django.test import TestCase,override_settings
from stable import models
from stable import test_race_multisource_jra as workflow
from stable.test_race_multisource_identity import policy_payload
from stable.test_uk_sources import card,result
from stable.services.race_data_source_adapters import parse_multisource_policy,fetch_bound_observation,run_multisource_claim
from stable.services.race_data_sync_enrollment import attach_multisource_observation
from stable.services.race_data_sync_control import claim_multisource_events
NOW=datetime(2026,10,30,16,tzinfo=timezone.utc)


@override_settings(**{**workflow.JraColdStartTests._overridden_settings,
    'RACE_DATA_SYNC_ENABLED_PROVIDERS':('the_racing_api',),
    'RACE_DATA_SYNC_ENABLED_REGIONS':('united_kingdom',),
    'RACE_INFORMATION_NORMALIZED_DISPLAY_ENABLED':True,
    'RACE_DATA_SYNC_ENABLED_FIELDS':('uk_basic.metadata',)})
class UKWorkflowTests(TestCase):
    def setUp(self):
        data=policy_payload('the_racing_api','united_kingdom')
        data.update(valid_from='2026-01-01T00:00:00Z',valid_until='2028-01-01T00:00:00Z')
        data['routes'][0].update(country_region='united_kingdom',operator='TRA',timezone='Europe/London',
            source_class='licensed_api',venue_aliases={'newmarket':['Newmarket']},parser_version='uk-tra-paid-v1',
            allowed_hosts=['api.theracingapi.com','www.sportinglife.com'],allowed_path_prefixes=['/v1/','/racing/'],
            valid_from=data['valid_from'],valid_until=data['valid_until'])
        self.policy=parse_multisource_policy(data,now=NOW);self.route=self.policy.routes[0]
        self.event=models.RaceEvent.objects.create(year=2026,edition_year=2026,slug='uk-example-2026',
            original_name='Example Stakes',country_region='united_kingdom',racecourse='Newmarket',
            local_date=date(2026,10,30),timezone_name='Europe/London',visibility_status='published',
            source_refs={'uk_target_v1':{'external_race_id':'rac_123','name_keys':['examplestakes']}})
        self.card=card();self.card['runners'].pop();self.result=result();self.result['non_runners']=''
        for name,value in [('stable.services.race_data_source_adapters.load_multisource_policy',self.policy),('django.utils.timezone.now',NOW)]:
            p=patch(name,return_value=value);p.start();self.addCleanup(p.stop)
        self.source=models.RaceResultSourceIdentity.objects.create(event=self.event,source_key='the_racing_api',
            region_code='united_kingdom',identity_namespace=self.route.identity_namespace,external_race_id='rac_123',
            canonical_url='https://api.theracingapi.com/v1/racecards/rac_123/standard',review_status='approved',
            terms_status='approved',automation_allowed=True,proof_network_allowed=True,
            valid_until=datetime(2028,1,1,tzinfo=timezone.utc),registry_digest=self.route.digest)

    def fetch(self,url,**kwargs):
        return json.dumps(self.result if '/results/' in url else self.card)

    def publish(self):
        value=fetch_bound_observation(event=self.event,route=self.route,now=NOW,fetcher=self.fetch)
        self.assertTrue(value['roster_complete'])
        decision=attach_multisource_observation(value,policy=self.policy,now=NOW)
        self.assertIn(decision.action,{'acquired','attached','replay'},decision)
        claims=claim_multisource_events(event_ids=[self.event.pk],now=NOW,historical=True)
        self.assertEqual(len(claims),1)
        outcome=run_multisource_claim(claim=claims[0],now=NOW,fetcher=self.fetch)
        self.assertTrue(outcome['processed'],outcome)

    def _check_result(self, minutes, *, force=False):
        from datetime import timedelta
        at = NOW + timedelta(minutes=minutes)
        with patch('django.utils.timezone.now', return_value=at):
            claims = claim_multisource_events(event_ids=[self.event.pk], now=at, historical=force)
            self.assertEqual(len(claims), 1)
            return run_multisource_claim(claim=claims[0], now=at, fetcher=self.fetch)

    def _clock_change(self):
        self.result['winning_time_detail'] = '2m 15.89s'
        for runner, value in zip(self.result['runners'], ['2:15.89', '2:16.10'], strict=True):
            runner['time'] = value

    @override_settings(RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED=True)
    def test_uk_two_fresh_official_clocks_correct_the_whole_result(self):
        from datetime import timedelta
        self.publish()
        old = self.event.revisions.get(kind='result')
        self._clock_change()
        first = self._check_result(10)
        self.assertTrue(first['processed'], first)
        self.assertNotIn('result', first['applied_kinds'])
        self.assertEqual(self.event.results.get(horse_number='1').finish_time, '2:35.89')
        self.assertTrue(self._check_result(20)['processed'])
        self.event.refresh_from_db()
        revised = self.event.revisions.get(kind='result', decision_reason='uk_clock_confirmed_twice')
        self.assertEqual(revised.supersedes_id, old.pk)
        self.assertEqual(revised.evidence_links.count(), 2)
        self.assertEqual(self.event.source_refs['uk_race_metadata']['winning_time_detail'], '2m 15.89s')
        self.assertEqual(list(self.event.results.order_by('finish_position').values_list('finish_time', flat=True)),
                         ['2:15.89', '2:16.10'])
        with patch('django.utils.timezone.now', return_value=NOW + timedelta(minutes=20)):
            self.assertContains(self.client.get(self.event.public_path), '2分15.89秒')
        self.assertTrue(self._check_result(40, force=True)['processed'])
        self.assertEqual(self.event.revisions.filter(kind='result').count(), 2)
        self.event.live_tracking.refresh_from_db()
        self.assertEqual(self.event.live_tracking.next_poll_at, NOW + timedelta(minutes=400))

    @override_settings(RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED=True)
    def test_uk_one_clock_or_one_cached_document_cannot_replace_results(self):
        self.publish()
        self._clock_change()
        self.result['runners'][1]['time'] = '2:36.10'
        self._check_result(10, force=True)
        self._check_result(20, force=True)
        self.assertEqual(self.event.results.get(horse_number='1').finish_time, '2:35.89')
        self._clock_change()
        self._check_result(30, force=True)
        self._check_result(30, force=True)
        self.assertEqual(self.event.results.get(horse_number='1').finish_time, '2:35.89')

    @override_settings(RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED=True)
    def test_uk_clock_does_not_replace_drifted_public_result(self):
        self.publish()
        self._clock_change()
        self._check_result(10)
        self.event.results.filter(horse_number='2').update(odds_value='7.00')
        self._check_result(20)
        self.assertEqual(self.event.results.get(horse_number='2').odds_value, '7.00')
        self.assertEqual(self.event.results.get(horse_number='1').finish_time, '2:35.89')

    @override_settings(RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED=False)
    def test_uk_clock_cannot_bypass_correction_switch(self):
        self.publish()
        self._clock_change()
        for minute in (10, 20):
            self._check_result(minute, force=True)
        self.assertEqual(self.event.results.get(horse_number='1').finish_time, '2:35.89')

    @override_settings(RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED=True)
    def test_uk_clock_cannot_oscillate_back(self):
        from copy import deepcopy
        self.publish()
        old = deepcopy(self.result)
        self._clock_change()
        self._check_result(10)
        self._check_result(20)
        self.result = old
        for minute in (30, 40):
            self._check_result(minute, force=True)
        self.assertEqual(self.event.results.get(horse_number='1').finish_time, '2:15.89')

    @override_settings(RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED=True)
    def test_uk_detail_only_is_not_support_and_late_change_gets_confirmation(self):
        from datetime import timedelta
        self.publish()
        old = self.event.revisions.get(kind='result')
        self.result['winning_time_detail'] = '2m 15.89s'
        self.assertTrue(self._check_result(10)['processed'])
        self.event.refresh_from_db()
        self.assertEqual(self.event.source_refs['uk_race_metadata']['winning_time_detail'], '2m 35.89s')
        self.assertEqual(old.evidence_links.count(), 1)
        self._clock_change()
        self.assertTrue(self._check_result(20)['processed'])
        self.assertTrue(self._check_result(30)['processed'])
        self.assertEqual(self.event.results.get(horse_number='1').finish_time, '2:15.89')
        self.assertEqual(self.event.live_tracking.next_poll_at, NOW + timedelta(minutes=390))

    def test_full_result_public_fields_and_idempotence(self):
        from stable.services.race_information_display import row_fields
        self.publish();self.event.refresh_from_db()
        self.assertEqual(self.event.status,'finished')
        self.assertEqual(self.event.distance_text,'1m4f')
        self.assertEqual(self.event.source_refs['uk_race_metadata']['winner_prize_amount'],'42532')
        from stable.services.race_information_display import event_fields
        self.assertIn('冠军奖金',event_fields(self.event)['prize'].text)
        self.assertEqual(self.event.results.count(),2)
        winner=self.event.results.get(reported_finish_position=1)
        self.assertEqual(winner.odds_value,'3.00')
        self.assertIn('磅',row_fields(winner)['weight'].text)
        self.assertEqual(winner.source_refs['field_units']['odds_value'],'decimal')
        self.assertEqual(winner.finish_time,'2:35.89')
        count=self.event.revisions.count()
        self.publish();self.assertEqual(self.event.revisions.count(),count)

    def test_request_completion_time_is_validated_after_fetch(self):
        from datetime import timedelta
        later=NOW+timedelta(seconds=1)
        original=self.fetch
        class Response(str):
            observed_at=later
        self.fetch=lambda *a,**kw:Response(original(*a,**kw))
        with patch('django.utils.timezone.now',return_value=later):
            self.publish()
        self.assertEqual(self.event.results.count(),2)

    @override_settings(RACE_DATA_SYNC_ENABLED_FIELDS=())
    def test_empty_field_permission_blocks_metadata(self):
        from stable.services.uk_basic_fields import apply_metadata_locked
        value=fetch_bound_observation(event=self.event,route=self.route,now=NOW,fetcher=self.fetch)
        before=dict(self.event.source_refs)
        apply_metadata_locked(event=self.event,metadata=value['uk_race_metadata'],route=self.route,now=NOW)
        self.event.refresh_from_db()
        self.assertEqual(self.event.distance_text,'')
        self.assertEqual(self.event.source_refs,before)

    def test_manual_going_lock_is_not_bypassed_by_raw_metadata(self):
        from stable.services.uk_basic_fields import apply_metadata_locked
        from stable.services.race_information_display import event_fields
        self.event.going_text='Good';self.event.save()
        models.RaceEventFieldAuthority.objects.create(event=self.event,subject_type='event',subject_key=str(self.event.pk),
            field_name='going_text',manual_lock=True,source_key='the_racing_api',source_class='licensed_api')
        value=fetch_bound_observation(event=self.event,route=self.route,now=NOW,fetcher=self.fetch)
        value['uk_race_metadata']['going_text']='Heavy'
        apply_metadata_locked(event=self.event,metadata=value['uk_race_metadata'],route=self.route,now=NOW)
        self.event.refresh_from_db()
        self.assertEqual(self.event.going_text,'Good')
        self.assertIn('Good',event_fields(self.event)['going'].text)
        self.assertNotIn('Heavy',event_fields(self.event)['going'].text)

    def test_uk_hurdle_type_remains_public_on_turf(self):
        from stable.services.race_information_display import event_fields
        self.event.surface='Turf';self.event.normalized_race_type='hurdle'
        field=event_fields(self.event)['race_type']
        self.assertEqual(field.state,'normalized')
        self.assertTrue(field.text)

    def test_blank_tra_position_retries_until_explicit_terminal_status(self):
        from datetime import timedelta
        self.event.race_datetime = NOW - timedelta(minutes=24)
        self.event.status = 'running'
        self.event.save()
        initial = fetch_bound_observation(event=self.event, route=self.route, now=NOW, fetcher=self.fetch)
        attach_multisource_observation(initial, policy=self.policy, now=NOW)
        runner = self.result['runners'][-1]
        runner.update(position='', time='-', btn='-')
        for minute in (0, 3, 6):
            now = NOW + timedelta(minutes=minute)
            if minute == 6:
                runner['position'] = 'PU'
            with patch('django.utils.timezone.now', return_value=now):
                claims = claim_multisource_events(event_ids=[self.event.pk], now=now, historical=False)
                self.assertEqual(len(claims), 1)
                outcome = run_multisource_claim(claim=claims[0], now=now, fetcher=self.fetch)
            if minute < 6:
                self.assertEqual(outcome['reason'], 'uk_roster_incomplete')
                cp = models.RaceEventLiveProviderCheckpoint.objects.get(tracking__event=self.event, data_kind='result')
                self.assertEqual(cp.next_poll_at, now + timedelta(minutes=2))
                self.assertEqual(cp.consecutive_failures, 0)
                self.assertFalse(self.event.results.exists())
                self.event.refresh_from_db()
                self.assertIsNone(self.event.result_confirmed_at)
        self.assertTrue(outcome['processed'], outcome)
        self.assertEqual(self.event.results.get(horse_number='2').running_status, 'pulled_up')

    def test_incomplete_result_does_not_create_public_rows(self):
        complete = fetch_bound_observation(event=self.event, route=self.route, now=NOW, fetcher=self.fetch)
        attached = attach_multisource_observation(complete, policy=self.policy, now=NOW)
        self.assertEqual(attached.action, 'acquired')
        self.result['runners'].pop()
        claims = claim_multisource_events(event_ids=[self.event.pk], now=NOW, historical=True)
        self.assertEqual(len(claims), 1)
        outcome = run_multisource_claim(claim=claims[0], now=NOW, fetcher=self.fetch)
        self.assertFalse(outcome['processed'])
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, 'finished')
        self.assertIsNone(self.event.result_confirmed_at)
        self.assertFalse(self.event.results.exists())


    @override_settings(RACE_DATA_SYNC_SCHEDULE_APPLY_ENABLED=True,
        RACE_DATA_SYNC_ENABLED_DATA_KINDS=('race_time','racecard','result'),
        RACE_DATA_SYNC_ENABLED_FIELDS=('uk_basic.metadata','off_time','local_start_time','timezone_name'))
    def test_result_only_recovery_fills_missing_schedule_and_replay_is_idempotent(self):
        from copy import deepcopy
        data=deepcopy(self.policy.payload)
        data['routes'][0]['capabilities']=['race_time','racecard','result']
        self.policy=parse_multisource_policy(data,now=NOW);self.route=self.policy.routes[0]
        self.source.registry_digest=self.route.digest;self.source.save()
        with patch('stable.services.race_data_source_adapters.load_multisource_policy',return_value=self.policy):
            with override_settings(RACE_DATA_SYNC_SCHEDULE_APPLY_ENABLED=False):
                self.publish();self.event.refresh_from_db()
            self.assertIsNone(self.event.race_datetime)
            prior_revisions=self.event.revisions.count()
            self.publish();self.event.refresh_from_db()
            self.assertEqual(self.event.revisions.count(),prior_revisions)
            expected=datetime.fromisoformat(self.result['off_dt'])
            self.assertEqual(self.event.race_datetime,expected)
            self.assertEqual(self.event.local_start_time,expected.time())
            self.assertEqual(self.event.status,'finished')
            audits=self.event.field_changes.filter(operation_mode='uk_result_time')
            self.assertEqual(audits.count(),2)
            self.assertTrue(all(x.observation_id for x in audits))
            self.assertTrue(all('/v1/results/' in x.source_url for x in audits))
            count=self.event.revisions.count()
            self.publish();self.event.refresh_from_db()
            self.assertEqual(self.event.revisions.count(),count)
            self.assertEqual(audits.count(),2)

    @override_settings(RACE_DATA_SYNC_SCHEDULE_APPLY_ENABLED=True,
        RACE_DATA_SYNC_ENABLED_DATA_KINDS=('race_time','racecard','result'),
        RACE_DATA_SYNC_ENABLED_FIELDS=('uk_basic.metadata','off_time','local_start_time','timezone_name'))
    def test_result_only_source_without_time_capability_cannot_fill_schedule(self):
        self.publish();self.event.refresh_from_db()
        self.assertIsNone(self.event.race_datetime)
        self.assertIsNone(self.event.local_start_time)


    @override_settings(RACE_DATA_SYNC_SCHEDULE_APPLY_ENABLED=True,
        RACE_DATA_SYNC_ENABLED_DATA_KINDS=('race_time','racecard','result'),
        RACE_DATA_SYNC_ENABLED_FIELDS=('uk_basic.metadata','off_time','local_start_time','timezone_name'))
    def test_result_time_preserves_existing_value_and_all_manual_locks(self):
        from copy import deepcopy
        from django.db import transaction
        from stable.services.uk_basic_fields import fill_result_time_locked
        data=deepcopy(self.policy.payload);data['routes'][0]['capabilities']=['race_time','racecard','result']
        self.policy=parse_multisource_policy(data,now=NOW);self.route=self.policy.routes[0]
        self.source.registry_digest=self.route.digest;self.source.save()
        with patch('stable.services.race_data_source_adapters.load_multisource_policy',return_value=self.policy):
            with override_settings(RACE_DATA_SYNC_SCHEDULE_APPLY_ENABLED=False):self.publish()
            observation=self.event.revisions.get(kind='result').primary_observation
            self.event.refresh_from_db()
            for field in ('basic','race_time','off_time','local_date','timezone_name','race_datetime','local_start_time'):
                with self.subTest(lock=field),transaction.atomic():
                    self.event.manual_lock_flags={field:True};self.event.save()
                    self.assertFalse(fill_result_time_locked(event=self.event,source=self.source,
                        observation=observation,now=NOW,source_class='licensed_api'))
                    self.event.refresh_from_db();self.assertIsNone(self.event.race_datetime)
            self.event.manual_lock_flags={}
            self.event.local_start_time=datetime.fromisoformat('2026-10-30T12:00:00').time();self.event.save()
            with transaction.atomic():
                self.assertFalse(fill_result_time_locked(event=self.event,source=self.source,
                    observation=observation,now=NOW,source_class='licensed_api'))
            self.event.refresh_from_db();self.assertIsNone(self.event.race_datetime)
            self.assertEqual(str(self.event.local_start_time),'12:00:00')
            self.assertFalse(self.event.field_changes.filter(operation_mode='uk_result_time').exists())

    def test_cheltenham_result_reaches_public_page_and_replays(self):
        from copy import deepcopy
        from bs4 import BeautifulSoup
        from stable.services.uk_collection import api_url
        from stable.services.uk_sources import name_key
        from stable.test_uk_collection import cheltenham_case

        observed = datetime(2026, 12, 11, 15, tzinfo=timezone.utc)
        policy_data = deepcopy(self.policy.payload)
        policy_data['routes'][0]['venue_aliases'] = {'cheltenham': ['Cheltenham']}
        self.policy = parse_multisource_policy(policy_data, now=observed)
        self.route = self.policy.routes[0]
        self.card, self.result, old = cheltenham_case(self.route, observed)
        race_id = self.card['race_id']
        self.event.slug = 'uk-60948-2026'
        self.event.racecourse = 'Cheltenham'
        self.event.local_date = observed.date()
        self.event.race_datetime = datetime.fromisoformat(self.card['off_dt'])
        self.event.original_name = 'Turners George Stevens H’Cap Chase'
        self.event.status = 'running'
        self.event.source_refs = {'uk_target_v1': {'external_race_id': race_id}}
        self.event.save()
        self.source.external_race_id = race_id
        self.source.identity_fields = {'multisource_v2': old}
        self.source.registry_digest = self.route.digest
        self.source.canonical_url = old['canonical_url']
        self.source.save()
        for row in old['roster']:
            runner_id = row['external_runner_id']
            models.RaceEventRunner.objects.create(
                event=self.event, external_runner_id=runner_id, sort_order=int(row['number']),
                horse_number=row['number'], horse_name=row['horse_name'],
                running_status='scratched' if row['number'] == '3' else 'declared',
                source_refs={'the_racing_api': runner_id},
            )
        urls = {api_url('card', race_id=race_id): self.card, api_url('result', race_id=race_id): self.result}
        self.fetch = lambda url, **kw: json.dumps(urls[url])
        with patch(__name__ + '.NOW', observed), patch('django.utils.timezone.now', return_value=observed), \
                patch('stable.services.race_data_source_adapters.load_multisource_policy', return_value=self.policy):
            self.publish()
            self.event.refresh_from_db()
            self.assertEqual(self.event.status, 'finished')
            self.assertIsNotNone(self.event.result_confirmed_at)
            rows = self.event.results.all()
            self.assertEqual(rows.exclude(running_status='non_runner').count(), 6)
            self.assertEqual(rows.get(horse_number='3').running_status, 'non_runner')
            self.assertEqual(rows.get(horse_number='4').running_status, 'pulled_up')
            response = self.client.get('/races/2026/uk-60948-2026/')
            self.assertEqual(response.status_code, 200)
            html = BeautifulSoup(response.content, 'html.parser')
            positions = {}
            names = {}
            for row in html.select('#results tbody tr'):
                cells = [cell.get_text(strip=True) for cell in row.select('td')]
                position, number, name = cells[:3]
                if number == '5':
                    self.assertEqual(cells[6:8], ['6分43.00秒', '0.75马身'])
                if number in ('3', '4'):
                    self.assertEqual(cells[6:8], ['—', '—'])
                positions[number] = position
                names[number] = name_key(name)
            self.assertEqual(positions, {'7':'1','5':'2','1':'3','2':'4','6':'5','4':'拉停','3':'未出赛'})
            self.assertEqual(names, {r['number']: name_key(r['horse_name']) for r in old['roster']})
            self.assertNotContains(response, '赛期已过，资料待补')
            revision_ids = list(self.event.revisions.order_by('pk').values_list('pk', flat=True))
            self.publish()
            self.assertEqual(self.event.results.count(), 7)
            self.assertEqual(list(self.event.revisions.order_by('pk').values_list('pk', flat=True)), revision_ids)

    def test_old_tra_result_replays_without_a_correction(self):
        from stable.services.uk_sources import parse_result

        # 旧版观测逐字存储 TRA 的 time / btn，包括占位符与省略前导零的小数。
        self.result['runners'][0]['btn'] = '.75'
        self.result['runners'][1].update(position='PU', time='-', btn='-')

        def prior_parser(raw, **options):
            value = parse_result(raw, **options)
            rows = {r['horse_id']: r for r in raw['runners']}
            for row in value['roster']:
                original = rows[row['external_runner_id']]
                row.update(finish_time=original['time'], margin=original['btn'])
            return value

        with patch('stable.services.uk_collection.parse_result', side_effect=prior_parser):
            self.publish()
        revisions = list(self.event.revisions.values_list('pk', flat=True))
        self.publish()
        self.assertEqual(list(self.event.revisions.values_list('pk', flat=True)), revisions)
        self.assertEqual(self.event.results.get(horse_number='1').margin, '.75')
        self.assertEqual(self.event.results.get(horse_number='2').finish_time, '-')

    @override_settings(RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED=True)
    def test_standard_cross_day_clock_uses_only_fresh_results(self):
        self.publish()
        self._clock_change()
        requests = []
        original = self.fetch
        def next_day(url, **kwargs):
            requests.append(url)
            return original(url, **kwargs)
        self.fetch = next_day
        for minute in (1440, 1450):
            report = self._check_result(minute, force=True)
            self.assertTrue(report['processed'], report)
        self.assertEqual(requests, ['https://api.theracingapi.com/v1/results/rac_123'] * 2)
        self.assertEqual(self.event.results.get(horse_number='1').finish_time, '2:15.89')
        self.assertEqual(self.event.revisions.get(decision_reason='uk_clock_confirmed_twice').evidence_links.count(), 2)

    def test_standard_corrupt_stored_card_stops_before_result_request(self):
        from datetime import timedelta
        self.publish()
        obs = self.event.revisions.get(kind='result').primary_observation
        data = obs.field_provenance
        data['uk_standard_card']['card']['race_status']='declared'
        models.RaceResultObservation.objects.filter(pk=obs.pk).update(field_provenance=data)
        with self.assertRaisesRegex(ValueError, 'uk_result_card_invalid'):
            fetch_bound_observation(event=self.event, route=self.route, now=NOW+timedelta(days=1),
                                    fetcher=lambda *a,**kw:self.fail('no network'))

    def test_standard_cold_start_next_day_fails_closed_without_card(self):
        from datetime import timedelta
        with self.assertRaisesRegex(ValueError, 'uk_result_card_missing'):
            fetch_bound_observation(event=self.event, route=self.route, now=NOW+timedelta(days=1),
                                    fetcher=lambda *a,**kw:self.fail('no network'))

    def test_bad_card_receipt_releases_claim(self):
        self.publish()
        obs=self.event.revisions.get(kind='result').primary_observation
        data=obs.field_provenance
        for n,broken in enumerate([None,{},dict(card=None,document=None)]):
            data['uk_standard_card']=broken
            models.RaceResultObservation.objects.filter(pk=obs.pk).update(field_provenance=data)
            report=self._check_result(1440+n*60,force=True)
            self.assertFalse(report['processed'],report)
            self.assertFalse(models.RaceEventLiveTracking.objects.get(event=self.event).active_attempt_token)

    def test_verified_nr_survives_without_supplement_on_next_day(self):
        from datetime import timedelta
        from stable.services.uk_sources import supplement_numbers
        self.card=card()
        self.result=result()
        def prior(value, **kw):
            proof=dict(url='https://www.sportinglife.com/racing/results/2026-10-30/newmarket/123/example',
                       sha256='c'*64, fetched_at=NOW.isoformat())
            data=dict(race_summary=dict(date='2026-10-30',course_name='Newmarket',time='14:20',
                        race_stage='WEIGHEDIN',ride_count=2),rides=[
                        dict(horse=dict(name=r['horse_name']),ride_status='NONRUNNER' if i==3 else 'RUNNER',
                             cloth_number=i,finish_position=r['reported_finish_position']) for i,r in enumerate(value['roster'],1)])
            return supplement_numbers(value,data,source=proof),[proof]
        with patch('stable.services.uk_collection._sl_numbers', side_effect=prior):
            self.publish()
        with patch('stable.services.uk_collection._sl_numbers', side_effect=AssertionError('unexpected network')):
            for n in (10, 1440):
                v=fetch_bound_observation(event=self.event,route=self.route,now=NOW+timedelta(minutes=n),fetcher=self.fetch)
                self.assertTrue(v['roster_complete'])
                self.assertEqual(v['roster'][-1]['number'],'3')
                self.assertEqual(v['roster'][-1]['field_provenance']['number_source']['sha256'],'c'*64)
