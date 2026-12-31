"""英国付费采集编排：离线注入原件，不访问真实网络或数据库。"""
import json
from datetime import date,datetime,timezone
from types import SimpleNamespace
from unittest import TestCase
from stable.test_uk_sources import card,result
from stable.services.uk_collection import fetch_payload, api_url

NOW=datetime(2026,10,30,16,tzinfo=timezone.utc)
class Query:
    def filter(self,**kwargs):return self
    def first(self):return None


def event():
    return SimpleNamespace(country_region='united_kingdom',local_date=date(2026,10,30),
        racecourse='Newmarket',original_name='Example Stakes',source_identities=Query(),
        source_refs={'uk_target_v1':{'external_race_id':'rac_123','name_keys':['examplestakes']}},
        runners=Query())


def route():
    from urllib.parse import urlsplit
    return SimpleNamespace(provider='the_racing_api',region='united_kingdom',parser_version='uk-tra-paid-v1',
        identity_namespace='tra-race',operator='TRA',source_class='licensed_api',timezone='Europe/London',
        valid=lambda now:True,permits_url=lambda url:urlsplit(url).hostname in {'api.theracingapi.com','www.sportinglife.com'},
        venue_aliases={'newmarket':['Newmarket']},digest='a'*64)


class UKCollectionTests(TestCase):
    def test_reads_bound_card_and_result_without_free_paths(self):
        c=card();c['runners'].pop();r=result();r['non_runners']='';calls=[]
        def fetch(url,**kwargs):
            calls.append(url)
            return json.dumps(r if '/results/' in url else c)
        value=fetch_payload(event=event(),route=route(),now=NOW,fetcher=fetch)
        self.assertEqual(len(value['roster']),2)
        self.assertEqual(value['result_phase'],'official')
        self.assertEqual(calls,['https://api.theracingapi.com/v1/racecards/rac_123/standard','https://api.theracingapi.com/v1/results/rac_123'])
        self.assertEqual(len(value['source_documents']),2)

    def test_entry_is_preview_only(self):
        c=card();c['race_status']='entry';c['field_size']='3'
        for x in c['runners']:x['number']=''
        value=fetch_payload(event=event(),route=route(),now=NOW,fetcher=lambda *a,**k:json.dumps(c))
        self.assertEqual(value['stage'],'nominations')
        self.assertFalse(value['roster_complete'])

    def test_binding_cannot_cross_date_venue_or_region(self):
        for key,value in [('date','2026-10-29'),('course','Ascot'),('region','IRE')]:
            c=card();c[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):fetch_payload(event=event(),route=route(),now=NOW,fetcher=lambda *a,**k:json.dumps(c))

    def test_discovery_rejects_ambiguous_candidates(self):
        e=event();e.source_refs['uk_target_v1'].pop('external_race_id')
        c=card();c['race_status']='declared';other=dict(c,race_id='rac_124')
        with self.assertRaisesRegex(ValueError,'ambiguous'):
            fetch_payload(event=e,route=route(),now=NOW,fetcher=lambda *a,**k:{'racecards':[c,other],'total':2})

    def test_empty_list_is_not_published_and_count_drift_fails(self):
        e=event();e.source_refs['uk_target_v1'].pop('external_race_id')
        value=fetch_payload(event=e,route=route(),now=NOW,fetcher=lambda *a,**k:{'racecards':[],'total':0})
        self.assertEqual(value['stage'],'not_published')
        with self.assertRaisesRegex(ValueError,'pagination'):
            fetch_payload(event=e,route=route(),now=NOW,fetcher=lambda *a,**k:{'racecards':[],'total':2})

    def test_near_term_entry_falls_back_to_big_races(self):
        e=event();e.source_refs['uk_target_v1'].pop('external_race_id')
        c=card();c.update(race_status='entry',field_size='3')
        def fetch(url,**kwargs):
            return {'racecards':[c],'total':1} if '/big-races?' in url else {'racecards':[],'total':0}
        value=fetch_payload(event=e,route=route(),now=NOW,fetcher=fetch)
        self.assertEqual(value['stage'],'nominations')

    def test_late_nonrunner_retains_verified_original_card_number(self):
        from stable.services.uk_sources import parse_card
        e=event();c=card();c['runners'][2]['number']='3';c.update(race_status='declared',field_size='3')
        old=parse_card(c)
        old.update(raw_sha256='c'*64,canonical_url=api_url('card',race_id='rac_123'),fetched_at=NOW.isoformat())
        e.source_identities=SimpleNamespace(filter=lambda **kwargs:SimpleNamespace(first=lambda:SimpleNamespace(external_race_id='rac_123',identity_fields={'multisource_v2':old})))
        c['runners'][2]['number']='NR';c['field_size']='2'
        value=fetch_payload(event=e,route=route(),now=NOW,fetcher=lambda *a,**k:c)
        self.assertEqual(value['gaps'],[])
        self.assertEqual(value['roster'][2]['number'],'3')
        self.assertEqual(value['roster'][2]['status'],'non_runner')

    def test_url_builder_rejects_unbounded_identity(self):
        for race_id in ['../secret','rac_123?key=bad','https://evil.test','123']:
            with self.subTest(race_id=race_id),self.assertRaises(ValueError):api_url('card',race_id=race_id)


from unittest.mock import patch, MagicMock
from django.test import SimpleTestCase, override_settings


class UKPaidRuntimeTransportTests(SimpleTestCase):
    """真实运行时发送路径，只替换 DNS/HTTP 与共享预算存储。"""

    def _connection(self):
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"racecards": [], "total": 0}'
        response.getheader.side_effect = lambda name, default=None: (
            'application/json' if name == 'Content-Type' else default
        )
        return connection

    def test_paid_urls_reach_pinned_http_transport(self):
        from stable.services import race_live_source_proof as service
        urls = [api_url('card', race_id='rac_123'), api_url('result', race_id='rac_123'),
                api_url('cards', day='tomorrow'), api_url('cards', day='tomorrow', skip=180),
                api_url('big', start='2026-11-13', end='2027-01-12')]
        for url in urls:
            with self.subTest(url=url), patch.object(service, '_resolve_public_addresses', return_value=['8.8.8.8']), \
                    patch.object(service, '_PinnedHTTPSConnection', return_value=self._connection()) as connection:
                response = service.the_racing_api_transport(endpoint_name='uk_paid', url=url,
                    username='offline', password='offline', timeout_seconds=15,
                    max_response_bytes=1024, allow_redirects=False)
                self.assertEqual(response.status_code, 200)
                connection.return_value.request.assert_called_once()
                connection.return_value.close.assert_called_once()

    @override_settings(RACE_DATA_SYNC_ENABLED=True, RACE_DATA_SYNC_ALLOW_NETWORK=True,
                       RACE_DATA_MULTISOURCE_APPLY_ENABLED=True,
                       RACE_DATA_SYNC_ENABLED_PROVIDERS=('the_racing_api',),
                       RACE_DATA_SYNC_ENABLED_REGIONS=('united_kingdom',))
    @patch.dict('os.environ', UMAFANS_UK_STANDARD_ROUTE_SHA256='a'*64)
    def test_runtime_json_keeps_real_response_validation_and_transport(self):
        from stable.services import race_live_source_proof as service
        from stable.services import race_data_sync_providers as providers
        from stable.services.uk_collection import _runtime_json
        def snapshot(**kwargs):
            payload, pages, count = kwargs['fetcher']()
            return payload, 'snapshot'
        with patch.object(providers, '_get_or_fetch_shared_snapshot', side_effect=snapshot), \
                patch.object(providers, 'reserve_race_live_host_request', return_value=SimpleNamespace(reserved=True, reservation_version=1)), \
                patch.object(providers, 'record_race_live_host_outcome', return_value=SimpleNamespace(recorded=True)), \
                patch('stable.services.race_events.ensure_race_live_host_budget_floor'), \
                patch.object(service, '_read_secret', return_value=('offline', 'offline')), \
                patch.object(service, '_resolve_public_addresses', return_value=['8.8.8.8']), \
                patch.object(service, '_PinnedHTTPSConnection', return_value=self._connection()):
            value = _runtime_json(api_url('cards', day='tomorrow'), route=route(), now=NOW)
        self.assertEqual(value['response'], {'racecards': [], 'total': 0})
        self.assertEqual(len(value['raw_sha256']), 64)

    def test_paid_route_rejects_outside_scope_before_dns(self):
        from stable.services import race_live_source_proof as service
        url = api_url('cards', day='tomorrow')
        requests = [('uk_paid', url.replace('region_codes=gb', 'region_codes=ire')),
                    ('uk_paid', url.replace('limit=20', 'limit=500')),
                    ('uk_paid', url.replace('skip=0', 'skip=200')),
                    ('uk_paid', url.replace('skip=0', 'skip=1')),
                    ('uk_paid', url.replace('tomorrow', 'yesterday')),
                    ('uk_paid', url+'&region_codes=gb'), ('uk_paid', url+'&extra=1'),
                    ('uk_paid', url.replace('https:', 'http:')),
                    ('uk_paid', url.replace('api.theracingapi.com', 'example.com')),
                    ('uk_paid', url+'#fragment'), ('results_today', url),
                    ('uk_paid', api_url('card', race_id='rac_123')+'?x=1'),
                    ('uk_paid', api_url('result', race_id='rac_123').replace('rac_123', 'rac_123/extra')),
                    ('uk_paid', api_url('big', start='2026-11-13', end='2027-01-12').replace('2027-01-12', '2027-01-13'))]
        with patch.object(service, '_resolve_public_addresses') as resolver:
            for name, target in requests:
                with self.subTest(url=target), self.assertRaises((PermissionError, ValueError)):
                    service.the_racing_api_transport(endpoint_name=name, url=target,
                        username='offline', password='offline', timeout_seconds=15,
                        max_response_bytes=1024, allow_redirects=False)
            resolver.assert_not_called()

class UKDiscoveryRecoveryTests(TestCase):
    def test_steeple_chase_name_and_evening_recover_same_identity(self):
        from datetime import timedelta
        e=event();e.source_refs['uk_target_v1']={'name_keys':['betfairchase','lancashirechase']}
        e.original_name='Betfair Lancashire Chase'
        c=card();c['runners'].pop();c['race_name']='Betfair Steeple Chase (Registered As The Lancashire Steeple Chase)'
        r=result();r['non_runners']='';r['race_name']=c['race_name']
        calls=[]
        def fetch(url,**kwargs):
            calls.append(url)
            return r if '/results/' in url else c if '/rac_123/' in url else {'racecards':[c],'total':1}
        value=fetch_payload(event=e,route=route(),now=NOW+timedelta(hours=7),fetcher=fetch)
        self.assertEqual(value['result_phase'],'official')
        self.assertEqual(value['external_race_id'],'rac_123')
        from stable.services.uk_race_source import source_observation, validate_final_roster
        normalized=source_observation(value,route=route(),now=NOW+timedelta(hours=7))
        self.assertTrue(validate_final_roster(normalized))
        self.assertEqual(len(calls),3)

    def test_identical_steeple_name_remains_discoverable(self):
        from stable.services.uk_sources import name_key
        for name in ['BetMGM Handicap Steeple Chase', 'BetMGM Handicap Steeplechase', 'BetMGM Handicap Steeple-Chase']:
            for explicit_key in [True, False]:
                with self.subTest(name=name, explicit_key=explicit_key):
                    e=event();e.original_name=name
                    e.source_refs['uk_target_v1']={'name_keys':[name_key(name)]} if explicit_key else {}
                    c=card();c['race_name']=name;c['race_status']='entry';c['field_size']='3'
                    def fetch(url,**kwargs):
                        return c if '/rac_123/' in url else {'racecards':[c],'total':1}
                    value=fetch_payload(event=e,route=route(),now=NOW,fetcher=fetch)
                    self.assertEqual(value['external_race_id'],'rac_123')


def cheltenham_case(route, now):
    from copy import deepcopy
    from stable.services.uk_race_source import source_observation
    from stable.services.uk_sources import parse_card

    identity = {
        'race_id': 'rac_32306288794',
        'date': '2026-12-11',
        'region': 'GB',
        'course': 'Cheltenham',
        'off_dt': '2026-12-11T14:25:00+00:00',
        'race_name': 'Angry Birds Movie 3 Coming Soon Handicap Steeple Chase (Premier Handicap) (Registered As The George Stevens) (GBB Race)',
    }
    card = dict(identity, race_status='result', is_abandoned=False, field_size='6', runners=[
        dict(horse_id='hrs_18687144', horse="L'homme Presse", number='1'),
        dict(horse_id='hrs_21327712', horse='Gerri Colombe', number='2'),
        dict(horse_id='hrs_17474499', horse='Favori de Champdou', number='NR'),
        dict(horse_id='hrs_23033395', horse='The Changing Man', number='4'),
        dict(horse_id='hrs_22567573', horse='Monbeg Genius', number='5'),
        dict(horse_id='hrs_27206879', horse='King Turgeon', number='6'),
        dict(horse_id='hrs_29379490', horse="In d'Or", number='7'),
    ])
    result = dict(identity, non_runners='Favori De Champdou', runners=[
        dict(horse_id='hrs_29379490', horse="In d'Or (FR)", number='7', position='1', time='6:42.85', btn='0'),
        dict(horse_id='hrs_22567573', horse='Monbeg Genius (IRE)', number='5', position='2', time='6:43.00', btn='.75'),
        dict(horse_id='hrs_18687144', horse="L'Homme Presse (FR)", number='1', position='3'),
        dict(horse_id='hrs_21327712', horse='Gerri Colombe (FR)', number='2', position='4'),
        dict(horse_id='hrs_27206879', horse='King Turgeon (FR)', number='6', position='5'),
        dict(horse_id='hrs_23033395', horse='The Changing Man (IRE)', number='4', position='PU', time='-', btn='-'),
    ])
    prior = deepcopy(card)
    prior.update(race_status='declared', field_size='7')
    next(r for r in prior['runners'] if r['number'] == 'NR')['number'] = '3'
    url = api_url('cards', day='tomorrow')
    document = dict(url=url, sha256='a' * 64, fetched_at='2026-12-10T11:41:02+00:00')
    declared = source_observation(dict(parse_card(prior), primary_source_url=url,
        source_documents=[document]), route=route, now=now)
    return card, result, declared


class UKRetainedResultTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 11, 15, tzinfo=timezone.utc)
        self.route = route()
        self.route.venue_aliases = {'cheltenham': ['Cheltenham']}
        self.card, self.result, self.old = cheltenham_case(self.route, self.now)
        self.event = event()
        self.event.local_date = self.now.date()
        self.event.racecourse = 'Cheltenham'
        self.race_id = self.card['race_id']
        source = SimpleNamespace(external_race_id=self.race_id, identity_fields={'multisource_v2': self.old})
        self.event.source_identities = SimpleNamespace(filter=lambda **kw: SimpleNamespace(first=lambda: source))
        self.calls = []

    def fetch(self, url, **kwargs):
        self.calls.append(url)
        if url == api_url('card', race_id=self.race_id):
            return self.card
        if url == api_url('result', race_id=self.race_id):
            return self.result
        raise ValueError('jra_http_403')

    def collect(self):
        from stable.services.uk_race_source import fetch_observation
        return fetch_observation(event=self.event, route=self.route, now=self.now, fetcher=self.fetch)

    def test_official_result_with_retained_declaration(self):
        from stable.services.uk_race_source import validate_final_roster

        value = self.collect()
        self.assertTrue(validate_final_roster(value))
        self.assertTrue(value['roster_complete'])
        self.assertEqual(value['result_phase'], 'official')
        rows = [(r['number'], r['reported_finish_position'], r['status']) for r in value['roster']]
        self.assertEqual(rows, [('7', 1, 'finished'), ('5', 2, 'finished'), ('1', 3, 'finished'),
            ('2', 4, 'finished'), ('6', 5, 'finished'), ('4', None, 'pulled_up'), ('3', None, 'non_runner')])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(value['roster'][-1]['field_provenance']['number_source']['raw_sha256'], 'a' * 64)

    def test_neighbour_and_unproven_number_require_supplement(self):
        from copy import deepcopy

        baseline = deepcopy(self.old)
        for change in ('race_id', '13:50', 'wrong_horse', 'collision', 'unproven'):
            with self.subTest(change=change):
                self.old.update(deepcopy(baseline))
                nr = next(r for r in self.old['roster'] if r['number'] == '3')
                if change == 'race_id':
                    self.old['external_race_id'] = 'rac_999'
                elif change == '13:50':
                    self.old['off_time'] = '2026-12-11T13:50:00+00:00'
                elif change == 'wrong_horse':
                    nr['horse_name'] = 'Another Horse'
                elif change == 'collision':
                    nr['number'] = '4'
                else:
                    self.old['roster_evidence']['sources'].clear()
                with self.assertRaisesRegex(ValueError, 'jra_http_403'):
                    self.collect()
                self.assertTrue(self.calls[-1].startswith('https://www.sportinglife.com/'))

    def test_adjacent_result_cannot_be_published_against_bound_card(self):
        self.result.update(race_id='rac_999', off_dt='2026-12-11T13:50:00+00:00')
        with self.assertRaisesRegex(ValueError, 'uk_card_result_identity'):
            self.collect()
        self.assertEqual(len(self.calls), 2)

    def test_missing_starter_stays_provisional_with_verified_nonrunner(self):
        self.result['runners'].pop()
        value = self.collect()
        self.assertFalse(value['roster_complete'])
        self.assertEqual(value['result_phase'], 'provisional')

    def test_partial_result_reserves_numbers_for_all_current_starters(self):
        missing = self.result['runners'].pop()
        next(r for r in self.card['runners'] if r['horse_id'] == missing['horse_id'])['number'] = '3'
        with self.assertRaisesRegex(ValueError, 'jra_http_403'):
            self.collect()
        self.assertTrue(self.calls[-1].startswith('https://www.sportinglife.com/'))

    def test_retained_off_time_accepts_different_offset_for_same_instant(self):
        self.old['off_time'] = '2026-12-11T15:25:00+01:00'
        result = self.collect()
        self.assertEqual(result['result_phase'], 'official')
        self.assertEqual(len(self.calls), 2)

    def test_current_card_off_time_must_match_result_and_prior(self):
        self.card['off_dt'] = '2026-12-11T13:50:00+00:00'
        with self.assertRaisesRegex(ValueError, 'jra_http_403'):
            self.collect()

    def test_leading_zero_does_not_free_an_occupied_number(self):
        for document in (self.card, self.result):
            next(r for r in document['runners'] if r['number'] == '4')['number'] = '03'
        with self.assertRaisesRegex(ValueError, 'jra_http_403'):
            self.collect()

    def test_current_starters_cannot_share_a_numerically_equal_number(self):
        for document in (self.card, self.result):
            next(r for r in document['runners'] if r['number'] == '2')['number'] = '01'
        with self.assertRaisesRegex(ValueError, 'uk_duplicate_number'):
            self.collect()

class StandardWindowTests(TestCase):
    def test_discovery_uses_london_day_and_no_pro(self):
        from datetime import timedelta
        for offset, term in [(0,'day=today'), (1,'day=tomorrow'), (2,'/big-races?')]:
            e=event()
            e.source_refs['uk_target_v1'].pop('external_race_id')
            calls=[]
            def empty(url, **kw):
                calls.append(url)
                return {'racecards': [], 'total': 0}
            fetch_payload(event=e,route=route(),now=NOW-timedelta(days=offset),fetcher=empty)
            self.assertIn(term,calls[0])
            self.assertFalse(any('/pro' in u for u in calls))
            self.assertEqual(len(calls),len(set(calls)))

    def test_missing_archive_does_not_query_yesterday_or_use_declared(self):
        from datetime import timedelta
        calls=[]
        with self.assertRaisesRegex(ValueError, 'uk_result_card_missing'):
            fetch_payload(event=event(),route=route(),now=NOW+timedelta(days=1),
                          fetcher=lambda url, **kw:calls.append(url))
        self.assertEqual(calls, [])

    def test_legacy_plan_cannot_reach_network_or_read_secrets(self):
        from stable.services.uk_collection import _runtime_json
        from stable.services import race_live_source_proof as service
        for digest in ('', 'b'*64):
            with patch.dict('os.environ', UMAFANS_UK_STANDARD_ROUTE_SHA256=digest), patch.object(service, '_read_secret') as read:
                with self.assertRaisesRegex(ValueError, 'uk_standard_permission_missing'):
                    _runtime_json(api_url('card',race_id='rac_123'),route=route(),now=NOW)
                read.assert_not_called()
        for path in ('/v1/racecards/rac_123/pro','/v1/racecards/pro'):
            self.assertFalse(service._is_allowlisted_uk_paid_request(endpoint_name='uk_paid',path=path,query=''))

    def test_future_mislabeled_result_never_triggers_single_card(self):
        from datetime import timedelta
        e=event()
        e.source_refs['uk_target_v1'].pop('external_race_id')
        calls=[]
        def future(url, **kw):
            calls.append(url)
            return {'racecards':[card()],'total':1}
        with self.assertRaisesRegex(ValueError, 'uk_result_before_day'):
            fetch_payload(event=e,route=route(),now=NOW-timedelta(days=5),fetcher=future)
        self.assertEqual(len(calls),1)
        self.assertIn('/big-races?',calls[0])
