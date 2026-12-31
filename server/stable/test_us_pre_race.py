from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from django.test import SimpleTestCase, TestCase, override_settings
from stable import models
from stable.services import race_pre_race as pre
from stable.services.us_pre_race import US, complete, public_us_preview

NOW=datetime(2026,11,7,14,tzinfo=timezone.utc)


@override_settings(RACE_DATA_SYNC_US_PRE_RACE_ENABLED=True,RACE_DATA_SYNC_ENABLED=True,
    RACE_DATA_SYNC_ALLOW_NETWORK=True,RACE_DATA_SYNC_RACECARD_APPLY_ENABLED=True,
    RACE_DATA_SYNC_ENABLED_PROVIDERS=('us_racing',),RACE_DATA_SYNC_ENABLED_REGIONS=('united_states',),
    RACE_DATA_SYNC_ENABLED_FIELDS=('participants.horse_name','participants.jockey_name','participants.trainer_name','participants.carried_weight'))
class USPreRaceTests(TestCase):
    def setUp(self):
        self.event=models.RaceEvent.objects.create(year=2026,slug='us-preview',original_name='Test Stakes',
            chinese_name='测试赛',country_region='united_states',racecourse='Churchill Downs',
            visibility_status='published',local_date=date(2026,11,7),timezone_name='America/New_York',priority='P1')
        from types import SimpleNamespace
        self.route=SimpleNamespace(valid=lambda t:True,permits_url=lambda u:True,digest='a'*64)
        self.payload=dict(stage='nominations',items=[dict(horse_name='A Horse',horse_number='',barrier='',jockey_name='',
            trainer_name='A Trainer',carried_weight='',running_status='nominated')],
            source=dict(url='https://www.dmtc.com/racing/entries/2026-11-07',sha256='b'*64,fetched_at=NOW.isoformat()))

    @override_settings(RACE_DATA_SYNC_ENABLED_FIELDS=('participants.horse_name','us_basic.prize'))
    def test_verified_future_purse_applies_without_promoting_missing_card(self):
        from decimal import Decimal
        target=dict(venue='CD',local_date='2026-11-07',race_name='Test Stakes',candidate_key='test')
        self.event.source_refs={'us_target_v1':target};self.event.save()
        claim=pre.claim_pre_race(event_id=self.event.pk,source=US,now=NOW)
        schedule={**target,'prize_amount':'300000','prize_currency':'USD','prize_stage':'announced',
            'source_class':'official','source':dict(url='https://www.churchilldowns.com/overnights/',sha256='a'*64,fetched_at=NOW.isoformat())}
        payload=dict(stage='coverage_unverified',items=[],source={},schedule=schedule)
        self.assertTrue(complete(claim,payload=payload,route=self.route,now=NOW))
        self.event.refresh_from_db()
        self.assertEqual(self.event.prize_amount,Decimal('300000'))
        self.assertEqual(self.event.prize_currency,'USD')
        self.assertEqual(self.event.source_refs['us_pre_race_schedule']['prize_stage'],'announced')
        self.assertFalse(self.event.data_candidates.exists())
        self.assertEqual(pre._state(self.event,US)['reason'],'coverage_unverified')

    def test_nsa_unpublished_directory_is_evidence_not_a_transport_failure(self):
        from stable.services.us_pre_race import fetch_preview
        from stable.test_us_prerelease import FIX
        target=dict(venue='CAM',local_date='2026-11-22',race_name='COLONIAL CUP',candidate_key='colonial',provider='nsa')
        self.event.local_date=date(2026,11,22);self.event.source_refs={'us_target_v1':target};self.event.save()
        raw=(FIX/'nsa-directory-colonial-pending.html').read_bytes()
        payload=fetch_preview(self.event,route=self.route,now=NOW,fetcher=lambda url,**kw:raw)
        self.assertEqual(payload['stage'],'not_published')
        self.assertEqual(payload['items'],[])
        self.assertEqual(payload['source']['url'],'https://nationalsteeplechase.com/racing/')
        claim=pre.claim_pre_race(event_id=self.event.pk,source=US,now=NOW)
        self.assertTrue(complete(claim,payload=payload,route=self.route,now=NOW))
        self.event.refresh_from_db()
        self.assertEqual(self.event.source_refs['us_pre_race_checks']['source']['sha256'],payload['source']['sha256'])
        self.assertFalse(self.event.data_candidates.exists())

    def test_prospective_candidate_has_public_status(self):
        from stable.services.race_information_display import row_fields
        self.payload['stage'] = 'preliminary_field'
        self.payload['items'][0]['running_status'] = 'prospective'
        claim = pre.claim_pre_race(event_id=self.event.pk, source=US, now=NOW)
        self.assertTrue(complete(claim, payload=self.payload, route=self.route, now=NOW))
        self.event.refresh_from_db()
        with override_settings(RACE_DATA_SYNC_ENABLED_FIELDS=('participants.horse_name', 'participants.status')):
            preview = public_us_preview(self.event, now=NOW)
        row = preview['rows'][0]
        self.assertEqual(row.get_running_status_display(), '预想参赛')
        self.assertEqual(row_fields(row)['status'].text, '预想参赛')

    def test_colonial_directory_to_preview_preserves_provisional_stage(self):
        from stable.services.us_pre_race import fetch_preview
        from stable.test_us_prerelease import FIX
        target=dict(venue='CAM',local_date='2026-11-22',race_name='COLONIAL CUP',
                    candidate_key='colonial',provider='nsa',source_race_id='138')
        self.event.local_date=date(2026,11,22)
        self.event.source_refs={'us_target_v1':target};self.event.save()
        def fetch(url,**kw):
            filename='nsa-colonial-directory-20261122.html' if url.endswith('/racing/') else 'nsa-colonial-overnight-20261122.pdf'
            return (FIX/filename).read_bytes()
        payload=fetch_preview(self.event,route=self.route,now=NOW,fetcher=fetch)
        self.assertEqual((payload['stage'],len(payload['items'])),('declared_overnight',9))
        self.assertFalse(payload['final_card'])
        self.assertTrue(all(not r['horse_number'] for r in payload['items']))
        claim=pre.claim_pre_race(event_id=self.event.pk,source=US,now=NOW)
        self.assertTrue(complete(claim,payload=payload,route=self.route,now=NOW))
        self.event.refresh_from_db()
        self.assertEqual(self.event.data_candidates.count(),1)
        self.assertFalse(self.event.runners.exists())
        self.assertFalse(self.event.source_identities.exists())
        self.assertEqual(public_us_preview(self.event,now=NOW)['label'],'临时出马资料')

    def test_unverified_coverage_records_reason_without_publishing_candidate(self):
        claim = pre.claim_pre_race(event_id=self.event.pk, source=US, now=NOW)
        self.assertTrue(complete(claim, payload=dict(stage='coverage_unverified', items=[], source={}), route=self.route, now=NOW))
        self.event.refresh_from_db()
        self.assertEqual(pre._state(self.event, US)['reason'], 'coverage_unverified')
        self.assertFalse(self.event.data_candidates.exists())
        self.assertIsNone(public_us_preview(self.event, now=NOW))

    def test_lease_candidate_preview_and_next_five_minute_claim(self):
        claim=pre.claim_pre_race(event_id=self.event.pk,source=US,now=NOW)
        self.assertIsNotNone(claim)
        self.assertTrue(complete(claim,payload=self.payload,route=self.route,now=NOW))
        self.event.refresh_from_db()
        preview=public_us_preview(self.event,now=NOW)
        self.assertEqual(preview['label'],'报名名单')
        self.assertEqual(preview['rows'][0].horse_name,'A Horse')
        self.assertFalse(self.event.runners.exists())
        self.assertIsNone(pre.claim_pre_race(event_id=self.event.pk,source=US,now=NOW+timedelta(minutes=4)))
        self.assertIsNotNone(pre.claim_pre_race(event_id=self.event.pk,source=US,now=NOW+timedelta(minutes=5)))

    def test_manual_lock_blocks_candidate_and_disabled_switch_blocks_claim(self):
        claim=pre.claim_pre_race(event_id=self.event.pk,source=US,now=NOW)
        self.event.manual_lock_flags={'runners':True};self.event.save()
        self.assertFalse(complete(claim,payload=self.payload,route=self.route,now=NOW))
        self.assertFalse(self.event.data_candidates.exists())
        with override_settings(RACE_DATA_SYNC_US_PRE_RACE_ENABLED=False):
            self.assertIsNone(pre.claim_pre_race(event_id=self.event.pk,source=US,now=NOW))

    def test_public_preview_respects_shared_display_gates(self):
        claim=pre.claim_pre_race(event_id=self.event.pk,source=US,now=NOW)
        self.assertTrue(complete(claim,payload=self.payload,route=self.route,now=NOW))
        self.event.refresh_from_db()
        for config in [dict(RACE_DATA_SYNC_ENABLED=False),dict(RACE_DATA_SYNC_ENABLED_FIELDS=()),
                       dict(RACE_DATA_SYNC_ENABLED_PROVIDERS=()),dict(RACE_DATA_SYNC_ENABLED_REGIONS=())]:
            with self.subTest(config=config),override_settings(**config):
                self.assertIsNone(public_us_preview(self.event,now=NOW))

    def test_existing_final_card_enrollment_replay_is_successful(self):
        from types import SimpleNamespace
        from stable.services.us_pre_race import discover_us_pre_race
        payload={**self.payload,'final_card':True}
        with patch('stable.services.us_pre_race.route_for',return_value=self.route),patch('stable.services.us_pre_race.fetch_preview',return_value=payload),patch('stable.services.us_pre_race.complete',return_value=True),patch('stable.services.us_pre_race.card_observation',return_value={}),patch('stable.services.race_data_sync_enrollment.attach_multisource_observation',return_value=SimpleNamespace(action='replay',reason_code='')):
            result=discover_us_pre_race(now=NOW,policy=SimpleNamespace(valid=lambda now:True),clock=lambda:NOW)
        self.assertEqual(result,{'checked':1,'errors':[]})


class USBoundPreviewGapTests(SimpleTestCase):
    def test_retained_card_refreshes_after_rolling_index_moves_to_tomorrow(self):
        from types import SimpleNamespace
        from stable.services.us_pre_race import fetch_preview
        from stable.test_us_prerelease import FIX
        url='https://www.sportinglife.com/racing/racecards/2026-11-21/belmont-park/racecard/950364/race-9-pebbles-stakes-grade-3'
        target=dict(provider='toba',local_date='2026-11-21',venue='BEL',race_name='PEBBLES S.',candidate_key='pebbles')
        event=SimpleNamespace(local_date=date(2026,11,21),source_refs={'us_target_v1':target,
            'us_pre_race_checks':{'stage':'declared_card','source':{'url':url}}})
        route=SimpleNamespace(permits_url=lambda u:True)
        raw=(FIX/'pebbles-card-20261121.html').read_bytes();calls=[]
        def fetch(u,**kw):calls.append(u);return raw
        with patch('stable.services.us_prerelease_collection.collect_prerace') as collect:
            value=fetch_preview(event,route=route,now=NOW,fetcher=fetch)
        collect.assert_not_called()
        self.assertEqual(calls,[url])
        self.assertEqual((value['stage'],len(value['items'])),('declared_card',10))
        self.assertTrue(value['final_card'])
        for bad in [raw.replace(b'950364',b'950365'),raw.replace(b'Pebbles Stakes',b'Other Stakes'),
                    raw.replace(b'Belmont Park',b'Churchill Downs'),raw.replace(b'2026-11-21',b'2026-11-20'),
                    raw.replace(b'race_summary_reference',b'missing_summary_reference')]:
            with self.subTest(bad=bad[:50]),self.assertRaises(ValueError):
                fetch_preview(event,route=route,now=NOW,fetcher=lambda u,**kw:bad)

    def test_retained_card_uses_local_date_for_us_evening_race(self):
        from types import SimpleNamespace
        from stable.services.us_pre_race import retained_card_preview
        from stable.test_us_prerelease import FIX
        raw=(FIX/'sl-remington-livecard.html').read_bytes()
        url='https://www.sportinglife.com/racing/racecards/2026-11-11/remington-park/racecard/948649/race-1-claiming'
        event=SimpleNamespace(source_refs={'us_pre_race_checks':{'stage':'declared_card','source':{'url':url}}})
        store=SimpleNamespace(get=lambda u:dict(body=raw,url=u,sha256='a'*64,fetched_at=NOW.isoformat()))
        target=dict(venue='RP',local_date='2026-11-11',race_name='Claiming',source_race_id='1')
        value=retained_card_preview(event,target=target,store=store)
        self.assertEqual((value['local_date'],value['off_time']),('2026-11-11','2026-11-11T18:30:00-06:00'))
        self.assertTrue(value['final_card'])
        with self.assertRaises(ValueError):
            retained_card_preview(event,target={**target,'local_date':'2026-11-12'},store=store)

    def test_retained_card_rejects_target_race_number_conflict(self):
        from types import SimpleNamespace
        from stable.services.us_pre_race import retained_card_preview
        from stable.test_us_prerelease import FIX
        raw=(FIX/'pebbles-card-20261121.html').read_bytes()
        url='https://www.sportinglife.com/racing/racecards/2026-11-21/belmont-park/racecard/950364/race-9-pebbles-stakes-grade-3'
        event=SimpleNamespace(source_refs={'us_pre_race_checks':{'stage':'declared_card','source':{'url':url}}})
        store=SimpleNamespace(get=lambda u:dict(body=raw,url=u,sha256='a'*64,fetched_at=NOW.isoformat()))
        target=dict(venue='BEL',local_date='2026-11-21',race_name='PEBBLES S.',source_race_id='8')
        with self.assertRaisesMessage(ValueError,'us_retained_card_identity'):
            retained_card_preview(event,target=target,store=store)


@override_settings(**{**USPreRaceTests._overridden_settings,
    'RACE_DATA_SYNC_ENABLED_FIELDS':('participants.horse_name','us_basic.prize')})
class GulfstreamCalendarTests(TestCase):
    def setUp(self):
        from types import SimpleNamespace
        from .services.us_race_source import GP_RELEASE, GP_SHA, GP_URL
        from .services.us_racing_sources import candidate
        self.now=datetime(2027,1,1,14,tzinfo=timezone.utc)
        self.target=candidate('gulfstream_2027',venue='GP',local_date='2027-01-02',race_name='Mr. Prospector',
            grade='G3',race_kind='flat',source_url=GP_URL,raw_sha256=GP_SHA)
        self.event=models.RaceEvent.objects.create(year=2027,slug='gp-2027',country_region='united_states',
            racecourse='Gulfstream Park',original_name='Mr. Prospector',timezone_name='America/New_York',
            local_date=date(2027,1,2),grade_text='G3',visibility_status='published',
            source_refs=dict(us_target_v1=self.target,source_url=GP_URL,source_cache_sha256=GP_SHA,calendar_2027_release_package=GP_RELEASE))
        self.route=SimpleNamespace(valid=lambda now:True,permits_url=lambda url:True,timezone='America/New_York',
            venue_aliases={'GP':['Gulfstream Park']},operator='US',provider='us_racing',region='united_states',
            digest='a'*64,identity_namespace='test',parser_version='test')

    def test_final_card_and_schedule_attach_to_reviewed_calendar(self):
        from .services.us_pre_race import fetch_preview
        claim=pre.claim_pre_race(event_id=self.event.pk,source=US,now=self.now)
        source=dict(url='https://www.sportinglife.com/racing/racecards/2027-01-02/gulfstream/1/race-9',
            sha256='a'*64,fetched_at=self.now.isoformat())
        data=dict(source_stage='declared_card',roster_complete=True,race_number='9',local_date='2027-01-02',
            off_time='2027-01-02T14:00:00-05:00',runners=[dict(horse_name='Example One',program_number='1')])
        schedule={**self.target,'prize_amount':'150000','prize_currency':'USD','prize_stage':'announced',
            'source_class':'official','source':dict(source,url='https://www.gulfstreampark.com/racing-information/stakes/2025-04-29/')}
        answer=dict(targets=[dict(candidate_key=self.target['candidate_key'],documents=[0],schedule=schedule)],
            documents=[dict(data=data,source=source)])
        with patch('stable.services.us_prerelease_collection.collect_prerace',return_value=answer):
            payload=fetch_preview(self.event,route=self.route,now=self.now,fetcher=self.fail)
        self.assertTrue(complete(claim,payload=payload,route=self.route,now=self.now))
        self.event.refresh_from_db()
        self.assertEqual(self.event.prize_amount,150000)
        self.assertEqual(self.event.identity_keys.get().key_payload['race_number'],'9')
        self.assertFalse(self.event.results.exists())

    def test_directory_start_uses_pinned_gp_and_no_toba_or_equibase(self):
        from .services.us_race_source import fetch_us_observation
        from .services.us_flat_collection import DRF_INDEX
        calls=[]
        def get(url,**kwargs):
            calls.append(url)
            self.assertNotIn('toba.org',url)
            self.assertNotIn('equibase',url)
            raise ValueError('fixture_stop')
        with self.assertRaisesRegex(ValueError,'fixture_stop'):
            fetch_us_observation(event=self.event,route=self.route,now=self.now+timedelta(days=1),fetcher=get,kind='result')
        self.assertEqual(calls,[DRF_INDEX])

    def test_wrong_evidence_date_grade_or_number_stops_before_network(self):
        from .services.us_pre_race import fetch_preview
        for field,value in [('local_date','2027-01-03'),('grade','G1'),('source_race_id','8'),
                            ('race_name','Other'),('raw_sha256','a'*64),('venue','SA'),('field_size_raw','2')]:
            self.event.source_refs['us_target_v1']=dict(self.target,**{field:value})
            with self.subTest(field=field),self.assertRaisesRegex(ValueError,'us_calendar_source_conflict|us_event_target_missing'):
                fetch_preview(self.event,route=self.route,now=self.now,fetcher=self.fail)

    def test_gp_registration_does_not_grant_chart_fallback(self):
        from .services.equibase_lookup import chart_target
        self.assertIsNone(chart_target(self.event,self.now+timedelta(days=2),'GP:2027-01-02:9'))

    def run_directories(self, usracing, sporting, *, now=None, old_failures=0, transport=None, calendar=b"<html></html>"):
        from types import SimpleNamespace
        from .services.us_pre_race import discover_us_pre_race
        from .services.us_stakes_schedule import GP, USR
        sl = 'https://www.sportinglife.com/racing/racecards'
        now = now or datetime(2027, 1, 2, 17, tzinfo=timezone.utc)
        if old_failures:
            self.event.source_refs['pre_race_checks'] = {US: {
                'failures': old_failures, 'reason': 'us_preview_source_check_failed',
                'failure_diagnostic': {'category': 'parser', 'category_attempts': 45},
            }}
            self.event.save()
        pages = {USR: usracing, sl: sporting, GP: calendar}
        calls = []

        def fetch(url, **kwargs):
            calls.append(url)
            self.assertIn(url, pages)
            if transport:
                return transport(url, **kwargs)
            if isinstance(pages[url], Exception):
                raise pages[url]
            return pages[url]

        policy = SimpleNamespace(valid=lambda t: True, routes=[self.route])
        result = discover_us_pre_race(now=now, policy=policy, clock=lambda: now, fetcher=fetch)
        self.assertEqual((result['checked'], calls), (1, [USR, sl, GP]))
        self.event.refresh_from_db()
        state = pre._state(self.event, US)
        self.assertFalse(state.get('lease_token'))
        self.assertFalse(self.event.runners.exists() or self.event.results.exists())
        self.assertFalse(self.event.data_candidates.exists() or self.event.source_identities.exists())
        self.assertIsNone(self.event.race_datetime)
        return state

    def test_gp_transport_and_open_circuit_are_not_parser_errors(self):
        now = datetime(2026, 12, 31, 4, 47, tzinfo=timezone.utc)
        # 线上未留存首个请求的 HTTP 码，模拟传输错误，不能假定 403。
        state = self.run_directories(pre.JraFetchError('jra_transport_failed'),
                                     pre.JraFetchError('jra_host_circuit_open', now + timedelta(minutes=4)),
                                     now=now, old_failures=8)
        diag = state['failure_diagnostic']
        self.assertEqual((diag['category'], diag['category_attempts']), ('network', 1))
        self.assertEqual([(s['host'], s['reason']) for s in diag['sources']], [
            ('usracing.com', 'jra_transport_failed'),
            ('www.sportinglife.com', 'jra_host_circuit_open')])
        self.assertEqual(datetime.fromisoformat(state['next_poll_at']), now + timedelta(hours=3))

    def test_gp_waiting_does_not_carry_three_hour_fault_penalty(self):
        now = datetime(2027, 1, 2, 17, tzinfo=timezone.utc)
        state = self.run_directories(pre.JraFetchError('snapshot_lease_busy'),
                                     pre.JraFetchError('jra_host_circuit_open', now + timedelta(minutes=22)),
                                     now=now, old_failures=8)
        self.assertEqual(state['failure_diagnostic']['category'], 'waiting')
        self.assertEqual(state['failures'], 0)
        self.assertEqual([s['stage'] for s in state['failure_diagnostic']['sources']], ['wait', 'wait'])
        self.assertEqual(datetime.fromisoformat(state['next_poll_at']), now + timedelta(minutes=22))
        self.assertIsNone(pre.claim_pre_race(event_id=self.event.pk, source=US, now=now+timedelta(minutes=21)))
        self.assertIsNotNone(pre.claim_pre_race(event_id=self.event.pk, source=US, now=now+timedelta(minutes=22)))

    def test_gp_source_access_and_latest_retry_after_survive_aggregation(self):
        now = datetime(2027, 1, 2, 17, tzinfo=timezone.utc)
        after = now + timedelta(hours=4)
        state = self.run_directories(pre.JraFetchError('jra_http_403', now + timedelta(minutes=20)),
                                     pre.JraFetchError('jra_http_429', after), now=now)
        diag = state['failure_diagnostic']
        self.assertEqual(diag['category'], 'access')
        self.assertTrue(diag['needs_attention'])
        self.assertEqual(datetime.fromisoformat(state['next_poll_at']), after)

    def test_gp_corrupt_directory_stays_parser_fault(self):
        state = self.run_directories(b'<html></html>', b'<html>unrecognized</html>')
        diag = state['failure_diagnostic']
        self.assertEqual(diag['category'], 'parser')
        self.assertEqual(diag['sources'], [
            {'host': 'www.sportinglife.com', 'reason': 'us_sl_payload_missing', 'stage': 'parse'}])

    def test_gp_empty_published_directory_is_unverified(self):
        state = self.run_directories(b'<html></html>',
            b'<script id="__NEXT_DATA__">{"props":{"pageProps":{"meetings":[]}}}</script>')
        self.assertEqual(state['reason'], 'coverage_unverified')
        self.assertEqual(state['failures'], 0)

    def offline_transport(self, now):
        from tempfile import TemporaryDirectory
        from .test_race_data_sync_providers import RaceDataTransportCapacityTests

        settings = dict(RaceDataTransportCapacityTests._overridden_settings)
        settings.update(RACE_DATA_RAW_ARTIFACT_ROOTS=(self.enterContext(TemporaryDirectory()),),
                        RACE_DATA_RAW_DAILY_PROVIDER_REGION_REQUESTS=4,
                        RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED=True, US_BROWSER_URL='')
        self.enterContext(override_settings(**settings))
        self.enterContext(patch('django.utils.timezone.now', return_value=now))

    def test_gp_shared_snapshot_circuit_stops_before_http_and_calendar_is_reused(self):
        import requests
        from .services.race_data_source_adapters import fetch_source_page
        from .services.us_stakes_schedule import GP, USR
        now = datetime(2026, 12, 31, 4, 47, tzinfo=timezone.utc)
        from unittest.mock import MagicMock
        self.offline_transport(now)
        budget = models.RaceLiveHostBudget.objects.create(host='www.sportinglife.com',
            min_interval_ms=2000, circuit_open_until=now + timedelta(minutes=4), consecutive_failures=1935)
        response = MagicMock(status_code=200, headers={'Content-Type': 'text/html'})
        response.__enter__.return_value = response
        response.iter_content.return_value = [b'<html></html>']
        get = self.enterContext(patch('requests.get', side_effect=[requests.ConnectionError(), response]))
        state = self.run_directories(None, None, now=now, transport=fetch_source_page)
        self.assertEqual([s['reason'] for s in state['failure_diagnostic']['sources']],
                         ['jra_transport_failed', 'jra_host_circuit_open'])
        budget.refresh_from_db()
        self.assertEqual(budget.consecutive_failures, 1935)
        self.assertEqual(fetch_source_page(GP, route=self.route, now=now), b'<html></html>')
        self.assertEqual([call.args[0] for call in get.call_args_list], [USR, GP])

    def test_gp_fetch_validation_is_not_a_parse_attempt_and_does_not_leak_details(self):
        state = self.run_directories(pre.JraFetchError('jra_http_302'), OSError('sensitive /details'))
        diag = state['failure_diagnostic']
        self.assertEqual(diag['category'], 'network')
        self.assertEqual([s['reason'] for s in diag['sources']], ['jra_http_302', 'transport_failed'])
        self.assertNotIn('sensitive', str(state))

    def test_gp_verified_card_wins_despite_secondary_failure_and_keeps_original_numbers(self):
        import json
        from .services.us_pre_race import fetch_preview
        from .services.us_stakes_schedule import GP, USR

        def page(**fields):
            return ('<script id="__NEXT_DATA__">' + json.dumps({'props': {'pageProps': fields}}) + '</script>').encode()

        race = dict(date='2027-01-02', time='21:48', name='Race 10 - Mr Prospector Stakes - Grade 3',
                    race_summary_reference={'id': 123456}, course_name='Gulfstream', race_stage='DECLARED', ride_count=3)
        course = dict(name='Gulfstream', country={'long_name': 'United States'})
        directory = page(meetings=[dict(meeting_summary=dict(course=course, date=race['date']), races=[race])])
        rides = [dict(horse={'name': 'Example ' + name, 'age': 4}, jockey={'name': 'J'}, trainer={'name': 'T'},
                      cloth_number=n, draw_number=n, handicap='8-6', ride_status='RUNNER' if n != 4 else 'WITHDRAWN')
                 for n, name in [(1, 'One'), (2, 'Two'), (4, 'Four'), (10, 'Ten')]]
        sl = 'https://www.sportinglife.com/racing/racecards'
        pages = {sl: directory, GP: b'<html></html>',
                 sl + '/2027-01-02/gulfstream/racecard/123456/race-10-mr-prospector-stakes-grade-3':
                     page(race=dict(race_summary=race, rides=rides))}

        def fetch(url, **kwargs):
            if url == USR:
                raise pre.JraFetchError('jra_transport_failed')
            self.assertIn(url, pages)
            return pages[url]

        result = fetch_preview(self.event, route=self.route, now=self.now, fetcher=fetch)
        self.assertTrue(result['final_card'])
        self.assertEqual((result['race_number'], result['off_time']), ('10', '2027-01-02T16:48:00-05:00'))
        self.assertEqual([(r['horse_number'], r['running_status']) for r in result['items']],
                         [('1', 'declared'), ('2', 'declared'), ('4', 'scratched'), ('10', 'declared')])

    def test_gp_retained_card_fetch_failure_sanitized_and_keeps_retry_after(self):
        from types import SimpleNamespace
        from .services.us_pre_race import discover_us_pre_race
        card = 'https://www.sportinglife.com/racing/racecards/2027-01-02/gulfstream/racecard/123456/race-10-example'
        previous = dict(stage='declared_card', source={'url': card})
        self.event.source_refs['us_pre_race_checks'] = previous
        self.event.save()
        policy = SimpleNamespace(valid=lambda t: True, routes=[self.route])
        after = self.now + timedelta(hours=5)

        def fetch(url, **kwargs):
            self.assertEqual(url, card)
            raise pre.JraFetchError('sensitive /details', after)

        result = discover_us_pre_race(now=self.now, policy=policy, clock=lambda: self.now, fetcher=fetch)
        self.event.refresh_from_db()
        state = pre._state(self.event, US)
        self.assertNotIn('sensitive', str([result, state]))
        self.assertEqual(state['failure_diagnostic']['category'], 'network')
        self.assertEqual(datetime.fromisoformat(state['next_poll_at']), after)
        self.assertEqual(self.event.source_refs['us_pre_race_checks'], previous)

    def test_gp_supplementary_purse_failure_is_redacted_not_a_card_failure(self):
        state = self.run_directories(b'<html></html>',
            b'<script id="__NEXT_DATA__">{"props":{"pageProps":{"meetings":[]}}}</script>',
            calendar=OSError('sensitive /details'))
        self.assertEqual(state['reason'], 'coverage_unverified')
        checks = self.event.source_refs['us_pre_race_checks']['schedule_checks']
        self.assertNotIn('sensitive', str(checks))
        self.assertEqual([c['reason'] for c in checks if c['status'] == 'check_failed'],
                         ['us_schedule_table', 'transport_failed'])

    def test_gp_purse_host_retry_after_cannot_be_bypassed_or_block_other_hosts(self):
        import requests
        from unittest.mock import MagicMock
        from .services.race_data_source_adapters import fetch_source_page
        from .services.us_stakes_schedule import GP
        now = datetime(2027, 1, 2, 17, tzinfo=timezone.utc)
        self.offline_transport(now)
        response = MagicMock(status_code=429, headers={'Retry-After': '14400'})
        response.__enter__.return_value = response
        get = self.enterContext(patch('requests.get', side_effect=[requests.ConnectionError(),
            requests.ConnectionError(), response]))
        state = self.run_directories(None, None, now=now, transport=fetch_source_page)
        due = datetime.fromisoformat(state['next_poll_at'])
        self.assertLess(due, now + timedelta(hours=4))
        with patch('django.utils.timezone.now', return_value=due), self.assertRaises(pre.JraFetchError) as error:
            fetch_source_page(GP, route=self.route, now=due)
        self.assertEqual(str(error.exception), 'jra_host_rate_limited')
        self.assertEqual(error.exception.retry_after, now + timedelta(hours=4))
        self.assertEqual(get.call_count, 3)

    def test_gp_retained_card_invalid_timestamp_does_not_expose_raw_value(self):
        import json
        from types import SimpleNamespace
        from .services.us_pre_race import discover_us_pre_race

        card = 'https://www.sportinglife.com/racing/racecards/2027-01-02/gulfstream/racecard/123456/race-10-example'
        self.event.source_refs['us_pre_race_checks'] = dict(stage='declared_card', source={'url': card})
        self.event.save()
        summary = dict(name='Race 10 - Mr Prospector Stakes', race_summary_reference={'id': 123456},
                       date='2027-01-02', time='sensitive /details')
        value = {'props': {'pageProps': {'race': {'race_summary': summary}}}}
        body = '<script id="__NEXT_DATA__">' + json.dumps(value) + '</script>'
        policy = SimpleNamespace(valid=lambda t: True, routes=[self.route])
        result = discover_us_pre_race(now=self.now, policy=policy, clock=lambda: self.now,
                                      fetcher=lambda url, **kw: body)
        self.event.refresh_from_db()
        state = pre._state(self.event, US)
        self.assertNotIn('sensitive', str([result, state]))
        self.assertEqual(state['reason'], 'source_parse_failed')
        self.assertEqual(state['failure_diagnostic']['sources'][0]['stage'], 'parse')
