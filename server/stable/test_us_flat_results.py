"""真实报纸 chart 的冲线、裁定和名单核对回归；禁止网络。"""
import json
from pathlib import Path
from unittest import TestCase

from stable.services.us_flat_results import parse_chart, parse_sporting_life, merge_result

FIXTURES = Path(__file__).parent / 'fixtures' / 'us_flat_results'
TARGETS = json.loads((FIXTURES / 'targets.json').read_text())


class USDirectoryLagTests(TestCase):
    """目录晚于原始PDF时，仍须以终报身份定位并逐马交叉核对。"""
    FIX = FIXTURES / 'directory_lag'

    def collect(self, *, replace=None, observe=False):
        import hashlib
        from datetime import date, datetime, timezone
        from types import SimpleNamespace
        from unittest.mock import patch
        from stable.services.us_flat_collection import collect_flat_results, DRF_INDEX, SL_INDEX
        targets = json.loads((self.FIX / 'targets.json').read_text())
        metadata = json.loads((self.FIX / 'provenance.json').read_text())
        documents = {row['url']: (self.FIX / row['file']).read_bytes() for row in metadata}
        documents['https://toba.org/graded-stakes/2026-races/'] = b'catalogue'
        # A valid older entry reproduces the live directory lag without copying the full year.
        documents[DRF_INDEX] = (b'<table><tr><td>DMR</td><td>Bob Hope S (G3)</td><td>'
            b'<a href="/displayChart.do?filepath=/download/simulcastweekly/charts/2611/DMR2026111508.pdf">Chart</a>'
            b'</td></tr></table>')
        if replace:
            replace(documents, targets)
        requested = []
        now = datetime(2026, 11, 22, 5, tzinfo=timezone.utc)
        def get(url):
            self.assertIn(url, documents, 'unexpected URL; tests never access network')
            requested.append(url)
            body = documents[url]
            return dict(body=body, url=url, sha256=hashlib.sha256(body).hexdigest(), fetched_at=now.isoformat())
        store = SimpleNamespace(now=now, request_count=0, get=get, accept=lambda d: None, reject=lambda d: None)
        with patch('stable.services.us_flat_collection.parse_toba_calendar', return_value=dict(items=targets, unresolved=[])):
            if observe:
                from stable.services.us_race_source import fetch_us_observation
                from stable.services.us_flat_results import VENUES
                target = targets[0]
                route = SimpleNamespace(provider='us_racing', region='united_states', identity_namespace='us-test',
                    operator='us', timezone=VENUES[target['venue']][2], venue_aliases={target['venue']: []},
                    parser_version='test', permits_url=lambda url: url in documents)
                event = SimpleNamespace(local_date=date(2026, 11, 21), source_refs={'us_target_v1': target})
                with patch('django.utils.timezone.now', return_value=now):
                    value = fetch_us_observation(event=event, route=route, now=now,
                        fetcher=lambda url, **kwargs: get(url)['body'], kind='result')
                return value, requested
            report = collect_flat_results(store, start=date(2026, 11, 21), end=date(2026, 11, 21))
        return report, requested

    @staticmethod
    def mutate_document(documents, url, mutate):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(documents[url], 'lxml')
        node = soup.find('script', id='__NEXT_DATA__')
        data = json.loads(node.string)
        mutate(data['props']['pageProps'])
        node.string = json.dumps(data)
        documents[url] = str(soup).encode()

    def test_real_three_results_without_directory_listing(self):
        from stable.services.us_public_fields import result_participants
        report, requested = self.collect()
        self.assertEqual(report['errors'], [])
        self.assertEqual(report['acceptance'], 'result_source_passed')
        self.assertEqual(len(report['results']), 3)
        expected = {'BEL': (10, 0, 'Ground Support'), 'CD': (7, 2, "Gramp's Legacy"),
                    'DMR': (8, 0, 'Midway Lane')}
        for result in report['results']:
            count, scratches, winner = expected[result['track']]
            self.assertEqual((result['runner_count'], len(result['scratches'])), (count, scratches))
            self.assertEqual(result['runners'][0]['horse_name'], winner)
            self.assertEqual(len(result_participants(result)), count + scratches)
            self.assertIn('/charts/2611/', result['identity']['url'])
        self.assertTrue(any('/results/2026-11-22/del-mar/' in url for url in requested))

    def test_single_event_observation_retains_identity_proof_and_complete_roster(self):
        from stable.services.us_race_source import validate_final_roster
        for venue, total in [('BEL', 10), ('CD', 9), ('DMR', 8)]:
            def choose(documents, targets):
                targets[:] = [t for t in targets if t['venue'] == venue]
            with self.subTest(venue=venue):
                value, requested = self.collect(replace=choose, observe=True)
                self.assertTrue(validate_final_roster(value))
                self.assertEqual(len(value['roster']), total)
                self.assertEqual(value['result_phase'], 'official')
                self.assertEqual(value['local_date'], '2026-11-21')
                self.assertIn('identity', value['roster_evidence']['sources'])
                self.assertEqual(len(requested), 5)

    def test_invalid_summary_never_probes_chart(self):
        from stable.services.us_flat_collection import SL_INDEX
        cases = {
            'ambiguous': lambda p, s, t: p['races'].append(dict(s)),
            'wrong_grade': lambda p, s, t: s.update(name=s['name'].replace('Grade 3', 'Grade 2')),
            'wrong_parent_date': lambda p, s, t: p['meeting_summary'].update(date='2026-11-20'),
            'wrong_local_date': lambda p, s, t: s.update(date='2026-11-20'),
            'wrong_course': lambda p, s, t: s.update(course_name='Del Mar'),
            'wrong_target_number': lambda p, s, t: t.update(source_race_id='8'),
            'nonfinal': lambda p, s, t: s.update(race_stage='RESULT'),
            'hidden': lambda p, s, t: s.update(hidden=True),
            'abandoned': lambda p, s, t: p['meeting_summary'].update(abandoned=True),
            'bad_id': lambda p, s, t: s['race_summary_reference'].update(id=True),
        }
        for label, mutate in cases.items():
            def replace(documents, targets):
                targets[:] = targets[:1]
                def change(page):
                    meeting = page['meetings'][0]
                    mutate(meeting, meeting['races'][0], targets[0])
                self.mutate_document(documents, SL_INDEX + '2026-11-21', change)
            with self.subTest(case=label):
                report, requested = self.collect(replace=replace)
                self.assertEqual(report['results'], [])
                self.assertEqual(len(report['errors']), 1)
                self.assertFalse(any('displayChart.do' in u for u in requested))

    def test_directory_conflict_does_not_fall_back(self):
        from stable.services.us_flat_collection import DRF_INDEX, SL_INDEX
        def replace(documents, targets):
            targets[:] = targets[:1]
            targets[0]['source_race_id'] = '8'
            documents[DRF_INDEX] = (b'<table><tr><td>BEL</td><td>Pebbles S (G3)</td><td>'
                b'<a href="/displayChart.do?filepath=/download/simulcastweekly/charts/2611/BEL2026112109.pdf">Chart</a>'
                b'</td></tr></table>')
        report, requested = self.collect(replace=replace)
        self.assertEqual(report['results'], [])
        self.assertEqual(report['errors'][0]['reason'], 'us_chart_identity_missing_or_ambiguous')
        self.assertFalse(any(u.startswith(SL_INDEX) for u in requested))

    def test_missing_or_wrong_chart_is_not_accepted(self):
        for raw, expected in [(b'', 'not_published'), ((self.FIX / 'CD.pdf').read_bytes(), 'us_chart_identity')]:
            def replace(documents, targets):
                targets[:] = targets[:1]
                chart_url = next(u for u in documents if u.endswith('BEL2026112109.pdf'))
                documents[chart_url] = raw
            with self.subTest(reason=expected):
                report, _ = self.collect(replace=replace)
                self.assertEqual(report['results'], [])
                self.assertIn(expected, report['errors'][0]['reason'])

    def test_detail_identity_and_partial_roster_fail_closed(self):
        cases = {
            'id': lambda p: p['race']['race_summary']['race_summary_reference'].update(id=950365),
            'name': lambda p: p['race']['race_summary'].update(name='Race 9 - Other Stakes - Grade 3'),
            'schedule': lambda p: p['race']['race_summary'].update(time='21:44:00'),
            'partial_roster': lambda p: p['race']['rides'].pop(),
            'scratch_mismatch': lambda p: p['race']['rides'].append(dict(p['race']['rides'][0], ride_status='NONRUNNER')),
        }
        for label, mutate in cases.items():
            def replace(documents, targets):
                targets[:] = targets[:1]
                url = next(u for u in documents if '/950364/' in u)
                self.mutate_document(documents, url, mutate)
            with self.subTest(case=label):
                report, _ = self.collect(replace=replace)
                self.assertEqual(report['results'], [])
                self.assertEqual(len(report['errors']), 1)


class USFlatResultTests(TestCase):
    def result(self, filename):
        target = next(t for t in TARGETS if t['drf']['url'].endswith(filename))
        chart = parse_chart((FIXTURES / filename).read_bytes(), target['drf'])
        supplement = parse_sporting_life((FIXTURES / filename.replace('.pdf', '.html')).read_bytes(), target['drf'])
        return merge_result(chart, supplement, expected_count=int(target['toba']['field_size_raw']))

    def test_actual_utc_off_time_across_dst_and_beijing_day(self):
        for filename, expected in [('DMR2026090510.pdf', '2026-09-05T18:04:36-07:00'),
                                   ('CD2026110708.pdf', '2026-11-07T16:26:45-05:00')]:
            with self.subTest(filename=filename):
                result = self.result(filename)
                self.assertEqual(result['off_time'], expected)
                self.assertNotEqual(result['scheduled_off_time'], result['off_time'])
                self.assertEqual(result['off_time_basis'], 'sporting_life_actual_utc')

    def test_sealed_and_multiline_going_retained(self):
        result = self.result('BEL2026102508.pdf')
        self.assertEqual(result['going'], 'firm')
        self.assertEqual(result['off_time_raw'], '5:15')
        chart = parse_chart((FIXTURES/'DEL2026100310.pdf').read_bytes(),
                            dict(track='DEL', date='2026-10-03', race_number=10))
        self.assertEqual(chart['going'], 'muddy')
        self.assertEqual(chart['going_raw'], 'muddy (Sealed)')
        self.assertEqual(chart['off_time_raw'], '5:48')

    def test_river_city_keeps_program_post_and_time_semantics(self):
        result = self.result('CD2026110708.pdf')
        self.assertEqual(result['runner_count'], 6)
        self.assertEqual(len(result['scratches']), 2)
        horse = next(x for x in result['runners'] if x['horse_name'] == 'Ole Crazy Bone')
        self.assertEqual((horse['program_number'], horse['post_position']), (8, 6))
        self.assertEqual(result['winning_time'], '1:47.20')
        self.assertEqual(result['going'], 'firm')
        self.assertEqual(result['runners'][0]['odds_net'], '4.06')
        self.assertEqual(result['runners'][0]['margin_to_next'], '1/2')
        self.assertNotIn('race_time', horse)

    def test_demotion_retains_physical_finish(self):
        result = self.result('SA2026100302.pdf')
        horse = next(x for x in result['runners'] if x['horse_name'] == 'Paradise City')
        self.assertEqual((horse['finish_position'], horse['placing']), (1, 2))
        self.assertTrue(horse['demoted'])

    def test_breeders_cup_demotion(self):
        result = self.result('KEE2026103006.pdf')
        horse = next(x for x in result['runners'] if x['horse_name'] == "Harper's Corner")
        self.assertEqual((horse['finish_position'], horse['placing']), (3, 8))

    def test_dead_heat_and_non_finisher(self):
        result = self.result('KEE2026103105.pdf')
        self.assertEqual(sum(x['placing'] == 4 for x in result['runners']), 2)
        result = self.result('BEL2026102508.pdf')
        horse = next(x for x in result['runners'] if x['horse_name'] == 'R Slew Of Cash')
        self.assertIsNone(horse['placing'])
        self.assertEqual(horse['status'], 'did_not_finish')

    def test_british_midnight_keeps_us_race_date(self):
        self.assertEqual(self.result('DMR2026090510.pdf')['local_date'], '2026-09-05')

    def test_incomplete_roster_and_bad_pdf_fail(self):
        t = TARGETS[0]
        with self.assertRaises(ValueError):
            parse_chart(b'not a PDF', t['drf'])
        c = parse_chart((FIXTURES / 'CD2026110708.pdf').read_bytes(),
                        next(t['drf'] for t in TARGETS if t['drf']['url'].endswith('CD2026110708.pdf')))
        with self.assertRaises(ValueError):
            merge_result(c, {'runners': [], 'scratches': []}, expected_count=6)

    def test_parx_actual_programs_and_four_scratches(self):
        from stable.services.us_flat_results import parse_abr, parse_program_entries, supplement_programs
        # 整场名单+原始马号逐项核对，不能由空缺号码推算退赛号。
        for filename, page, entries, numbers in [
            ('PRX2026091912.pdf', 'abr-gallant-bob-s.html', 'tn-gallant-entries.html', {1, 3, 4}),
            ('PRX2026091914.pdf', 'abr-pennsylvania-derby.html', 'tn-derby-entries.html', {1}),
        ]:
            identity = next(t['drf'] for t in TARGETS if t['drf']['url'].endswith(filename))
            chart = parse_chart((FIXTURES / filename).read_bytes(), identity)
            supplement = parse_abr((FIXTURES / page).read_bytes(), identity)
            result = merge_result(chart, supplement, expected_count=len(chart['runners']))
            self.assertEqual(result['gaps'], ['scratch_program_number_missing'])
            table = parse_program_entries((FIXTURES / entries).read_bytes(), identity)
            result = supplement_programs(result, table)
            self.assertEqual(result['gaps'], [])
            self.assertEqual({r['program_number'] for r in result['scratches']}, numbers)
            table[0]['program_number'] = 99
            with self.assertRaises(ValueError):
                supplement_programs(result, table)

    def test_directory_distinguishes_same_name_two_races(self):
        from stable.services.us_flat_collection import drf_directory, select_chart
        rows = drf_directory((FIXTURES / 'drf-index.html').read_bytes())
        t = next(t['toba'] for t in TARGETS if t['drf']['url'].endswith('BEL2026102508.pdf'))
        self.assertEqual(select_chart(t, rows)['race_number'], 8)
        with self.assertRaises(ValueError):
            select_chart(dict(t, source_race_id=''), rows)

    def test_supplement_identity_and_roster_corruption_rejected(self):
        t = next(t for t in TARGETS if t['drf']['url'].endswith('CD2026110708.pdf'))
        raw = (FIXTURES / 'CD2026110708.html').read_bytes()
        with self.assertRaises(ValueError):
            parse_sporting_life(raw, dict(t['drf'], date='2026-11-08'))
        chart = parse_chart((FIXTURES / 'CD2026110708.pdf').read_bytes(), t['drf'])
        supplement = parse_sporting_life(raw, t['drf'])
        supplement['scratches'].pop()
        with self.assertRaises(ValueError):
            merge_result(chart, supplement, expected_count=6)

    def test_drf_allowlist_blocks_arbitrary_chart_paths_and_redirects(self):
        from stable.services.us_flat_collection import flat_url_allowed, FlatSourceStore
        from tempfile import TemporaryDirectory
        from unittest.mock import patch, MagicMock
        url = TARGETS[0]['drf']['url']
        self.assertTrue(flat_url_allowed(url))
        for bad in [url+'&url=https://example.com', url.replace('/download/', '/private/'),
                    url.replace('https:', 'http:'), url+'#x', 'https://www1.drf.com@evil.test/']:
            self.assertFalse(flat_url_allowed(bad))
        with TemporaryDirectory() as root, patch('stable.services.us_source_collection.requests.get') as get:
            response = MagicMock(status_code=302)
            get.return_value.__enter__.return_value = response
            store = FlatSourceStore(root, allow_network=True)
            with self.assertRaisesRegex(ValueError, 'us_http_302'):
                store.get(url)
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            with self.assertRaises(ValueError):
                store.get(url)
            self.assertEqual(get.call_count, 1)

    def test_offline_cached_full_workflow(self):
        from stable.services.us_flat_collection import collect_flat_results, DRF_INDEX, SL_INDEX, FlatSourceStore
        from stable.services.us_source_collection import atomic_json
        from datetime import date, datetime, timezone
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import hashlib
        t = next(t for t in TARGETS if t['drf']['url'].endswith('CD2026110708.pdf'))
        urls = {DRF_INDEX: 'drf-index.html', SL_INDEX+'2026-11-07': 'sl-day.html',
                t['drf']['url']: 'CD2026110708.pdf', t['sporting_life'][0]['url']: 'CD2026110708.html'}
        now = datetime(2026, 11, 11, tzinfo=timezone.utc)
        with TemporaryDirectory() as root, patch('stable.services.us_source_collection.requests.get', side_effect=AssertionError('network forbidden')):
            root = Path(root); (root/'raw').mkdir(); docs = {}
            urls['https://toba.org/graded-stakes/2026-races/'] = None
            for url, f in urls.items():
                body = (FIXTURES/f).read_bytes() if f else b'toba mock'
                sha = hashlib.sha256(body).hexdigest(); (root/'raw'/(sha+'.bin')).write_bytes(body)
                docs[url] = dict(url=url, sha256=sha, bytes=len(body), fetched_at=now.isoformat())
            atomic_json(root/'receipts.json', dict(schema_version=1, documents=docs))
            with patch('stable.services.us_flat_collection.parse_toba_calendar', return_value={'items':[t['toba']], 'unresolved':[]}):
                report = collect_flat_results(FlatSourceStore(root, now=now), start=date(2026, 9, 1), end=date(2026,12,31))
            self.assertEqual(report['acceptance'], 'result_source_passed', report['errors'])
            self.assertEqual(report['network_requests'], 0)
            self.assertEqual(report['runner_count'], 6)
            # 冻结于赛前的年度目录没有赛后人数，必须使用来源明确声明，不能从名单长度推断。
            for count in ['', '0', 'wrong', '5']:
                with self.subTest(field=count), patch('stable.services.us_flat_collection.parse_toba_calendar', return_value={
                    'items':[dict(t['toba'], field_size_raw=count)], 'unresolved':[]}):
                    replay = collect_flat_results(FlatSourceStore(root, now=now), start=date(2026,9,1), end=date(2026,12,31))
                if count == '':
                    self.assertEqual(replay['acceptance'], 'result_source_passed', replay['errors'])
                    self.assertEqual(replay['results'][0]['runner_count_evidence'],
                        dict(count=6, basis='sporting_life_declared', source_sha256=docs[t['sporting_life'][0]['url']]['sha256']))
                    from stable.services.us_prerace_documents import final_result_roster
                    from copy import deepcopy
                    target = dict(t['toba'], field_size_raw='')
                    final = final_result_roster(replay['results'][0], target)
                    self.assertEqual((final['source_stage'], final['active_count'], final['declared_count']),
                        ('final_result_roster', 6, 8))
                    from stable.services.us_prerelease_collection import collect_prerace
                    with patch('stable.services.us_racing_sources.parse_toba_calendar', return_value={'items':[target], 'unresolved':[]}):
                        final_report = collect_prerace(FlatSourceStore(root, now=now), start=date(2026,9,1), end=date(2026,12,31), flat_report=replay)
                    self.assertEqual(final_report['targets'][0]['card_status'], 'final_roster_available', final_report)

                    for evidence in [None, {}, dict(count=5, basis='sporting_life_declared', source_sha256=docs[t['sporting_life'][0]['url']]['sha256']),
                                     dict(count=6, basis='row_length', source_sha256=docs[t['sporting_life'][0]['url']]['sha256']),
                                     dict(count=6, basis='sporting_life_declared', source_sha256='0'*64)]:
                        bad = deepcopy(replay['results'][0]); bad['runner_count_evidence'] = evidence
                        with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                            final_result_roster(bad, target)

                else:
                    self.assertFalse(replay['results'])
            conflict = dict(t['toba'], candidate_key='conflicting-target', race_name='Conflicted Stakes')
            with patch('stable.services.us_flat_collection.parse_toba_calendar', return_value={
                'items': [t['toba']], 'unresolved': [],
                'conflicts': [{'reason': 'source_conflict', 'candidate_key': 'conflicting-target',
                               'evidence': [conflict, dict(conflict, grade='G2')]}],
            }):
                report = collect_flat_results(FlatSourceStore(root, now=now), start=date(2026,9,1), end=date(2026,12,31))
            self.assertEqual(report['acceptance'], 'incomplete')
            self.assertEqual(report['targets'], 2)
            self.assertEqual(report['errors'][0]['reason'], 'us_calendar_source_conflict')
            self.assertEqual(len(report['catalogue_conflicts']), 1)

    def test_abr_missing_nodes_are_controlled_errors(self):
        from bs4 import BeautifulSoup
        from stable.services.us_flat_results import parse_abr
        identity = next(t['drf'] for t in TARGETS if t['drf']['url'].endswith('PRX2026091914.pdf'))
        for selector in ['.position', '.entry-header .title', '.entry-header .number']:
            soup = BeautifulSoup((FIXTURES/'abr-pennsylvania-derby.html').read_bytes(), 'lxml')
            soup.select_one(selector).decompose()
            with self.subTest(selector=selector), self.assertRaises(ValueError):
                parse_abr(str(soup), identity)

    def test_abr_scratch_list_is_cross_checked(self):
        from stable.services.us_flat_results import parse_abr
        identity = next(t['drf'] for t in TARGETS if t['drf']['url'].endswith('PRX2026091914.pdf'))
        chart = parse_chart((FIXTURES/'PRX2026091914.pdf').read_bytes(), identity)
        other = parse_abr((FIXTURES/'abr-pennsylvania-derby.html').read_bytes(), identity)
        self.assertEqual(other['scratches'], [{'horse_name':'Zihnal', 'program_number':None}])
        chart['scratches'] = []
        with self.assertRaises(ValueError):
            merge_result(chart, other, expected_count=10)

class USAutoProgramTests(TestCase):
    def test_race_link_chain_discovers_complete_program_without_manual_map(self):
        from stable.services.us_flat_collection import discover_program_entries
        from stable.services.us_flat_results import supplement_programs
        root='https://www.americasbestracing.net'
        pages={root+'/races/2026-pennsylvania-derby':'abr-pennsylvania-discovery.html',
            root+'/gambling/2026-americas-best-racings-trifecta-picks-the-2026-pennsylvania-derby':'abr-pennsylvania-trifecta.html',
            root+'/the-sport/2026-2026-pennsylvania-derby-cheat-sheet':'abr-pennsylvania-cheat.html'}
        requested=[]
        def read(url):
            requested.append(url)
            return {'url':url,'body':(FIXTURES/pages[url]).read_bytes()}
        identity=dict(track='PRX',date='2026-09-19',race_number=14,name='Pennsylvania Derby (G1)')
        from stable.services.us_flat_results import parse_abr
        chart=parse_chart((FIXTURES/'PRX2026091914.pdf').read_bytes(),identity)
        result=merge_result(chart,parse_abr((FIXTURES/'abr-pennsylvania-derby.html').read_bytes(),identity),expected_count=len(chart['runners']))
        self.assertTrue(result['gaps'])
        entries,doc=discover_program_entries(identity,read=read,initial=read(root+'/races/2026-pennsylvania-derby'))
        merged=supplement_programs(result,entries)
        self.assertFalse(merged['gaps'])
        self.assertEqual(merged['scratches'][0]['program_number'],1)
        self.assertEqual(len(entries),11)
        self.assertEqual(len(requested),3)
        self.assertTrue(doc['url'].endswith('cheat-sheet'))


class USArchiveProgramTests(TestCase):
    def test_archive_index_selects_by_full_source_identity_without_url_map(self):
        from stable.services.us_flat_collection import archived_program_entries
        identity=next(t['drf'] for t in TARGETS if t['drf']['url'].endswith('PRX2026091912.pdf'))
        pages={'https://www.truenicks.com/articles/1/derby':(FIXTURES/'tn-derby-entries.html').read_bytes(),
               'https://www.truenicks.com/articles/2/gallant':(FIXTURES/'tn-gallant-entries.html').read_bytes()}
        entries,doc=archived_program_entries(identity,urls=pages,read=lambda url:dict(url=url,body=pages[url]))
        self.assertTrue(doc['url'].endswith('/gallant'))
        self.assertEqual(len(entries),12)
        with self.assertRaisesRegex(ValueError,'not_found'):
            archived_program_entries(dict(identity,race_number=99),urls=pages,read=lambda url:dict(url=url,body=pages[url]))


class USProgrammeClockTests(TestCase):
    def test_collection_uses_bound_programme_source_for_all_three_parx_races(self):
        from datetime import date,datetime,timezone
        from types import SimpleNamespace
        from unittest.mock import patch
        from stable.services.us_flat_collection import collect_flat_results,DRF_INDEX,SL_INDEX
        from stable.services.us_race_source import ObservationStore
        meta={m['file']:m for m in json.loads((FIXTURES/'provenance.json').read_text())}
        for pdf,page,programme in [('PRX2026091913.pdf','abr-cotillion-s.html','abr-cotillion-glance.html'),
                                  ('PRX2026091914.pdf','abr-pennsylvania-derby.html','tn-derby-entries.html'),
                                  ('PRX2026091912.pdf','abr-gallant-bob-s.html','tn-gallant-entries.html')]:
            target=next(t for t in TARGETS if t['drf']['url'].endswith(pdf))
            url=meta[programme]['url'];docs={DRF_INDEX:(FIXTURES/'drf-index.html').read_bytes(),
                SL_INDEX+'2026-09-19':b'no sporting card',target['drf']['url']:(FIXTURES/pdf).read_bytes(),
                meta[page]['url']:(FIXTURES/page).read_bytes(),url:(FIXTURES/programme).read_bytes(),
                'https://toba.org/graded-stakes/2026-races/':b'calendar stub'}
            store=ObservationStore(route=SimpleNamespace(permits_url=lambda u:True),now=datetime(2026,11,12,tzinfo=timezone.utc),fetcher=lambda u,**kw:docs[u])
            with self.subTest(pdf=pdf),patch('stable.services.us_flat_collection.parse_toba_calendar',return_value={'items':[target['toba']],'unresolved':[]}),patch('stable.services.us_flat_collection.sl_result_url',return_value=None),patch('stable.services.us_flat_collection.drf_directory',return_value=[target['drf']]):
                report=collect_flat_results(store,start=date(2026,9,19),end=date(2026,9,19),
                    program_sources={target['drf']['url']:url},programme_sources={target['toba']['candidate_key']:url})
                self.assertFalse(report['errors'],report['errors'])
                self.assertEqual(len(report['results']),1)
                result=report['results'][0]
                self.assertTrue(result['off_time'])
                self.assertEqual(result['off_time_basis'],'drf_actual_anchored_to_programme')
                self.assertIn('schedule',result['sources'])

    def test_explicit_programme_anchor_resolves_three_parx_actual_clocks(self):
        from stable.services.us_flat_results import programme_schedule,chart_actual_time
        cases=[('tn-gallant-entries.html',12,'Gallant Bob S. (G2)','16:03','4:06'),
               ('tn-derby-entries.html',14,'Pennsylvania Derby (G1)','17:48','5:51'),
               ('abr-cotillion-glance.html',13,'Cotillion S. (G1)','16:58','5:02')]
        for file,num,name,scheduled,actual in cases:
            identity=dict(track='PRX',date='2026-09-19',race_number=num,name=name)
            raw=(FIXTURES/file).read_bytes()
            anchor=programme_schedule(raw,identity)
            self.assertEqual(anchor,'2026-09-19T'+scheduled+':00-04:00')
            resolved=chart_actual_time(actual,scheduled=anchor,identity=identity)
            self.assertEqual(resolved,'2026-09-19T'+('16:06' if num==12 else '17:51' if num==14 else '17:02')+':00-04:00')
            with self.assertRaises(ValueError):programme_schedule(raw,dict(identity,date='2025-09-19'))
            with self.assertRaises(ValueError):programme_schedule(raw,dict(identity,race_number=15))
        with self.assertRaises(ValueError):programme_schedule((FIXTURES/'abr-cotillion-glance.html').read_bytes().replace(b'p.m. ET',b'p.m.'),dict(track='PRX',date='2026-09-19',race_number=13,name='Cotillion S. (G1)'))


class USClockBoundaryTests(TestCase):
    def test_jsonld_conflict_and_unzoned_date_are_rejected(self):
        from stable.services.us_flat_results import sporting_schedule,next_data
        raw=(FIXTURES/'DMR2026090510.html').read_bytes()
        summary=next_data(raw)['race']['race_summary']
        entry={'@type':'SportsEvent','name':summary['name'],'location':{'name':summary['course_name']},
            'url':'https://www.sportinglife.com/racing/results/x/'+str(summary['race_summary_reference']['id'])+'/race',
            'startDate':summary['date']+'T'+summary['time']+'Z'}
        encode=lambda e:'<script type="application/ld+json">'+json.dumps(e)+'</script>'
        self.assertEqual(sporting_schedule(summary,encode(entry)).utcoffset().total_seconds(),0)
        for changes in [{'startDate':entry['startDate'][:-1]},{'name':'Other race'},
                        {'location':{'name':'Other venue'}},{'url':'https://www.sportinglife.com/racing/results/wrong/'}]:
            with self.subTest(changes=changes),self.assertRaisesRegex(ValueError,'clock_conflict'):
                sporting_schedule(summary,encode({**entry,**changes}))

    def test_actual_midnight_missing_and_outside_anchor(self):
        from datetime import datetime,timezone
        from stable.services.us_flat_results import actual_sporting_time,chart_actual_time
        identity=dict(track='DMR',date='2026-09-05')
        scheduled=datetime(2026,9,5,23,58,tzinfo=timezone.utc)
        self.assertEqual(actual_sporting_time({'off_time':'00:03:00'},scheduled,identity),'2026-09-05T17:03:00-07:00')
        self.assertEqual(actual_sporting_time({},scheduled,identity),'')
        with self.assertRaisesRegex(ValueError,'ambiguous'):actual_sporting_time({'off_time':'08:00:00'},scheduled,identity)
        self.assertEqual(chart_actual_time('5:03',scheduled='',identity=identity),'')
        with self.assertRaisesRegex(ValueError,'anchor'):chart_actual_time('5:03',scheduled='2026-09-05T17:00:00',identity=identity)
        with self.assertRaisesRegex(ValueError,'ambiguous'):chart_actual_time('1:00',scheduled='2026-09-05T17:00:00-07:00',identity=identity)


class OperatorRosterTests(TestCase):
    """赛场只给前四时，后续名次必须来自完整 DRF；马号不得来自闸位。"""

    def setUp(self):
        self.entries = [
            {"betting_interest_program_number": str(n), "betting_interest_name": name}
            for n, name in enumerate(["Out", "Bravo", "Charlie", "Delta", "Echo", "Alpha"], 1)
        ]
        self.top = ["6", "2", "3", "4"]
        self.chart = {
            "runners": [
                dict(chart_name=name, placing=i, finish_position=i, status="finished", dead_heat=False,
                     demotion_marker=False, trainer_raw="One", jockey_raw="Two", post_position=i)
                for i, name in enumerate(["Alpha", "Bravo", "Charlie", "Delta", "Echo"], 1)
            ],
            "scratches": ["Out"],
        }

    def run_check(self):
        from .services.us_operator_results import reconcile
        return reconcile(self.chart, self.entries, self.top, {"1": "Out"})

    def test_number_and_starters(self):
        result = self.run_check()
        self.assertEqual([r["program_number"] for r in result["runners"]], ["6", "2", "3", "4", "5"])
        self.assertEqual(result["runner_count"], 5)
        self.assertEqual(result["scratches"], [dict(program_number="1", horse_name="Out")])

    def test_neighbour_race_or_incomplete_table(self):
        for change in ({"chart_name": "Other"}, {"placing": 4}, {"status": "did_not_finish"},
                       {"dead_heat": True}, {"demotion_marker": True}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "us_operator"):
                self.chart["runners"][-1].update(change)
                self.run_check()
            self.setUp()
        self.chart["runners"].pop()
        with self.assertRaisesRegex(ValueError, "us_operator"):
            self.run_check()

    def test_official_order_and_scratch_must_agree(self):
        self.top.reverse()
        with self.assertRaisesRegex(ValueError, "us_operator"):
            self.run_check()
        self.top.reverse()
        self.chart["scratches"] = ["Another"]
        with self.assertRaisesRegex(ValueError, "us_operator"):
            self.run_check()

    def test_no_ambiguous_schedule_probe(self):
        from .services.us_operator_results import gulfstream
        race = dict(pb_class="Stakes", distance="1M", surface="Turf", purse="200000")
        doc = {"racesApi": {"data": {"races": [dict(race, race_number=n) for n in [7, 8]]}}}
        with self.assertRaisesRegex(ValueError, "us_operator"):
            gulfstream(doc, dict(value2="1 M / Turf", value3="200000"))

    def test_gate_does_not_change_live_transport_by_default(self):
        from django.test import override_settings
        from stable.services.us_browser_transport import browser_document_budget, uses_browser
        url = "https://www.santaanita.com/racing-information/results/2026-12-26/"
        with override_settings(US_BROWSER_URL="http://local", RACE_DATA_SYNC_US_OPERATOR_RESULTS_ENABLED=False):
            self.assertFalse(uses_browser(url))
        with override_settings(US_BROWSER_URL="http://local", RACE_DATA_SYNC_US_OPERATOR_RESULTS_ENABLED=True):
            self.assertTrue(uses_browser(url))
            self.assertEqual(browser_document_budget(url), 2)
            self.assertFalse(uses_browser(url + "?race=10"))
            self.assertFalse(uses_browser(url.replace("www.", "foreign.")))

    def test_operator_rsc_day_and_venue(self):
        from datetime import date
        from stable.services.us_operator_results import parse_day
        doc = dict(slug="live-racing-sat-dec-26-2026", numberOfRaces=1,
                   entriesApi=dict(data=[[]]), trackApi=dict(data=dict(track=dict(
                       track_code="SA", number_of_races=1))))
        # 长度前缀的 RSC 文本块不保证在结果记录前换行。
        raw = b"11:{}\n2:T4,text1:" + json.dumps(doc).encode()
        self.assertEqual(parse_day(raw, "SA", date(2026, 12, 26)), doc)
        for value, track, day in [(raw, "GP", 26), (raw, "SA", 25), (raw + b"\n" + raw, "SA", 26)]:
            with self.assertRaisesRegex(ValueError, "us_operator_conflict"):
                parse_day(value, track, date(2026, 12, day))

    def test_archive_does_not_allow_network_or_other_pages(self):
        from datetime import datetime, timezone
        from stable.services.race_pre_race import SourceBytes
        from stable.services.us_operator_results import OperatorArchive
        data = SourceBytes(b"fixture", observed_at=datetime.now(timezone.utc))
        url = "https://www.gulfstreampark.com/racing-information/results/2026-12-26/"
        receipt = dict(event_id=1, candidate_key="fixed", race_number=8, order=self.top, scratches=["1"])
        archive = OperatorArchive({url: data, "chart": data}, receipt)
        self.assertIs(archive("chart"), data)
        self.assertIs(archive.get(url)["body"], data)
        self.assertFalse(archive.matches({"schedule": {"url": url, "sha256": "a"*64}}))
        with self.assertRaises(ValueError):
            archive(url)
        with self.assertRaises(ValueError):
            archive.get(url.replace("26/", "25/"))

    def test_conflict_prevents_fallback_and_serialization_loses_binding_capability(self):
        from types import SimpleNamespace
        from datetime import date, datetime, timezone
        from unittest.mock import patch
        from django.test import override_settings
        from stable.services.us_operator_results import VerifiedOperatorResult
        from stable.services.us_race_source import fetch_us_observation
        target = dict(venue="GP", candidate_key="fixed", local_date="2026-12-26", provider="toba",
                      race_kind="flat", race_name="Test Stakes")
        route = SimpleNamespace(venue_aliases={"GP": ["Gulfstream Park"]}, digest="mock")
        event = SimpleNamespace(source_refs={"us_target_v1": target}, local_date=date(2026,12,26))
        with override_settings(RACE_DATA_SYNC_US_OPERATOR_RESULTS_ENABLED=True), patch(
            "stable.services.us_flat_collection.collect_flat_results", side_effect=ValueError("us_calendar_source_conflict")
        ), patch("stable.services.us_operator_results.operator_observation") as fallback:
            with self.assertRaisesRegex(ValueError, "us_calendar_source_conflict"):
                fetch_us_observation(event=event, route=route, now=datetime.now(timezone.utc), fetcher=None, kind="result")
            fallback.assert_not_called()
        value = VerifiedOperatorResult({"roster_complete": True}, target, route)
        self.assertNotIsInstance(json.loads(json.dumps(value)), VerifiedOperatorResult)
        value["external_race_id"] = "GP:2026-12-26:7"
        with self.assertRaisesRegex(ValueError, "us_operator_conflict"):
            value.verified_event(route)

    def test_bound_or_current_count_and_country_must_agree(self):
        from stable.services.us_operator_results import check_catalogue
        self.chart["runners"][0]["chart_name"] = "Alpha-Ire"
        result = self.run_check()
        for conflict in (dict(field_size_raw="6"), dict(winner="Other"), dict(winner="Alpha (GB)")):
            with self.assertRaisesRegex(ValueError, "us_calendar_source_conflict"):
                check_catalogue(conflict, result)
        check_catalogue(dict(field_size_raw="5", winner="Alpha (IRE)"), result)

    def test_connection_name_must_be_unique_and_actual(self):
        self.entries[-1].update(jockey="Drayden Van Dyke", trainer="Philip A. Bauer")
        self.chart["runners"][0].update(jockey_raw="VanDykeD", trainer_raw="BauerPhilipA")
        runner = self.run_check()["runners"][0]
        self.assertEqual((runner["jockey"], runner["trainer"]), ("Drayden Van Dyke", "Philip A. Bauer"))
        self.entries[0]["jockey"] = "Dale Van Dyke"
        self.assertEqual(self.run_check()["runners"][0]["jockey"], "VanDykeD")
        self.chart["runners"][0]["jockey_raw"] = "TBA"
        runner = self.run_check()["runners"][0]
        self.assertEqual(runner["jockey"], "")
        self.assertEqual(runner["jockey_evidence"]["basis"], "actual_jockey_unavailable")

    def test_missing_supplement_keeps_number_catalogue_and_retry(self):
        from types import SimpleNamespace
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from django.test import override_settings
        from stable.services.us_race_source import fetch_us_observation
        from stable.services.us_racing_sources import candidate
        now = datetime(2026, 12, 26, 23, tzinfo=timezone.utc)
        target = candidate("toba", venue="GP", local_date="2026-12-26", race_name="Test Stakes",
                           grade="G3", race_kind="flat", distance_raw="8")
        event = SimpleNamespace(local_date=now.date(), original_name="Test Stakes",
                                timezone_name="America/New_York", source_refs={"us_target_v1": target})
        route = SimpleNamespace(venue_aliases={"GP": []}, timezone=event.timezone_name)
        error = dict(lookup_stage="supplement", resolved_number="8", reason="jra_http_404")
        def collect(*args, resolve_single_target, **kwargs):
            current = {k:v for k,v in target.items() if k != "race_kind"}
            resolve_single_target([current], [])
            return dict(results=[], errors=[error])
        def fetch():
            return fetch_us_observation(event=event, route=route, now=now, fetcher=None, kind="result")
        with override_settings(RACE_DATA_SYNC_US_OPERATOR_RESULTS_ENABLED=True), patch(
            "stable.services.us_flat_collection.collect_flat_results", side_effect=collect
        ), patch("stable.services.us_operator_results.operator_result", side_effect=ValueError("not_published")) as op:
            with self.assertRaisesRegex(ValueError, "not_published") as caught:
                fetch()
            self.assertEqual(op.call_args.args[3], "8")
            self.assertEqual(caught.exception.us_catalogue_target["candidate_key"], target["candidate_key"])
            self.assertEqual(caught.exception.retry_after, now + timedelta(minutes=5))
            error["lookup_stage"] = "chart"
            with self.assertRaisesRegex(ValueError, "jra_http_404"):
                fetch()
            self.assertEqual(op.call_count, 1)

    def test_future_local_date_never_requests_operator(self):
        from datetime import datetime, date, timezone
        from unittest.mock import Mock
        from types import SimpleNamespace
        from stable.services.us_operator_results import operator_result
        store = Mock(now=datetime(2026, 12, 26, 1, tzinfo=timezone.utc))
        store.route.timezone = "America/New_York"
        event = SimpleNamespace(original_name="Test", timezone_name=store.route.timezone, local_date=date(2026,12,26))
        with self.assertRaisesRegex(ValueError, "not_published"):
            operator_result(store, event, dict(provider="toba", venue="GP", race_name="Test", race_kind="flat"), "")
        store.get.assert_not_called()

    def test_nightly_columns_keep_initials_and_reject_origin_conflicts(self):
        from stable.services.us_operator_results import recap_winner, reconcile, check_catalogue
        columns = [("R#", 40), ("P#", 125), ("Horse", 143), ("Connections", 213)]
        content = [("8",40), ("1:43.01",98), ("6",125), ("Blue",143), ("Sky",160),
                   ("A.",175), ("Star",185), ("P.",213), ("Miller",222)]
        words = [dict(text=text, x0=x, top=y) for y, line in [(12,columns),(28,content)] for text,x in line]
        self.assertEqual(recap_winner(words,8,"1:43.01","6"),"Blue Sky A. Star")
        self.chart["runners"][0]["chart_name"] = "Alpha-Ire"
        with self.assertRaisesRegex(ValueError, "us_operator_conflict"):
            reconcile(self.chart,self.entries,self.top,{"1":"Out"},{"6":"Alpha (GB)"})
        self.chart["runners"][0]["chart_name"] = "Alpha"
        result = reconcile(self.chart,self.entries,self.top,{"1":"Out"},{"6":"Alpha (GB)"})
        with self.assertRaisesRegex(ValueError,"us_calendar_source_conflict"):
            check_catalogue(dict(winner="Alpha (IRE)"),result)

    def test_actual_replacement_rider_keeps_reported_rider_evidence(self):
        self.chart["runners"][0]["jockey_raw"]="PratF"
        self.entries[-1]["jockey"]="Tyler Gaffalione"
        self.entries[2]["jockey"]="Flavien Prat"
        rider=self.run_check()["runners"][0]
        self.assertEqual(rider["jockey"],"Flavien Prat")
        self.assertTrue(rider["jockey_evidence"]["supplement_conflict"])
        self.assertEqual(rider["jockey_evidence"]["chart_raw"],"PratF")

    def test_operator_archive_binds_card_and_single_chart(self):
        from datetime import datetime,timezone
        from stable.services.race_pre_race import SourceBytes
        from stable.services.us_operator_results import OperatorArchive,RECAP_INDEX
        data=SourceBytes(b"document",observed_at=datetime.now(timezone.utc))
        meta=dict(event_id=1,candidate_key="key",race_number=9,order=self.top,scratches=["1"])
        for host in ("gulfstreampark","santaanita"):
            day=f"https://www.{host}.com/racing-information/results/2026-12-26/"
            pages={day:data,"chart":data}
            if host=="santaanita":
                pages[RECAP_INDEX]=data
                pages["https://www.santaanita.com/assets/rkhnw24d6im5/a/"+"b"*32+"/Nightly_Recap_Dec_26_2026.pdf"]=data
            archive=OperatorArchive(pages,meta)
            self.assertEqual(archive("chart"),data)
            self.assertEqual(archive.get(day)["body"],data)
            with self.assertRaises(ValueError):
                archive.get(day+"other")
            with self.assertRaises(ValueError):
                OperatorArchive({**pages,"second_chart":data},meta)

    def test_three_initials_are_not_unique_with_a_shorter_candidate(self):
        self.entries[1]["jockey"]="James Smith"
        self.entries[2]["jockey"]="John A. B. Smith"
        self.chart["runners"][0]["jockey_raw"]="SmithJAB"
        runner=self.run_check()["runners"][0]
        self.assertEqual(runner["jockey"],"SmithJAB")
        self.assertEqual(runner["jockey_evidence"]["name_candidates"],2)

    def test_existing_number_preserves_supplement_and_allows_numbered_title_alias(self):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from unittest.mock import patch
        from django.test import override_settings
        from stable.services.us_racing_sources import candidate
        from stable.services.us_race_source import fetch_us_observation
        now=datetime(2026,12,26,23,tzinfo=timezone.utc)
        def row(name, number):
            return candidate("toba", venue="GP", local_date="2026-12-26", race_name=name,
                             source_race_id=number, grade="G3", distance_raw="8", race_kind="flat",
                             raw_sha256="a"*64)
        target=row("Test S.","")
        current=row("Test Stakes","8")
        route=SimpleNamespace(venue_aliases={"GP":[]},digest="fixed")
        event=SimpleNamespace(local_date=now.date(),source_refs={"us_target_v1":target})
        error=dict(lookup_stage="supplement",resolved_number="8",reason="us_program_supplement_not_discovered",
                   checked_programs={1:"Alpha",2:"Beta"})
        def collect(*args,resolve_single_target,**kwargs):
            self.assertEqual(resolve_single_target([current],[]),current["candidate_key"])
            return dict(results=[], errors=[error])
        def fetch():
            return fetch_us_observation(event=event,route=route,now=now,fetcher=None,kind="result",
                                        source_identity=SimpleNamespace(external_race_id="GP:2026-12-26:8"))
        result=dict(roster=[dict(number="1",horse_name="Beta"),dict(number="2",horse_name="Alpha")],
                    roster_evidence={})
        with override_settings(RACE_DATA_SYNC_US_OPERATOR_RESULTS_ENABLED=True), patch(
            "stable.services.us_flat_collection.collect_flat_results",side_effect=collect
        ), patch("stable.services.us_operator_results.operator_result",return_value=result) as op:
            with self.assertRaisesRegex(ValueError,"us_operator_program_conflict"):
                fetch()
            self.assertEqual(op.call_args.args[3],"8")
            error["checked_programs"]={1:"Beta",2:"Alpha"}
            self.assertEqual(fetch()["roster_evidence"]["catalogue_sha256"],"a"*64)
            error["resolved_number"]="9"
            with self.assertRaisesRegex(ValueError,"us_observation_identity"):
                fetch()
            self.assertEqual(op.call_count,2)

    def test_punctuation_does_not_disambiguate_rider_initials(self):
        for surname in ("O'Neill", "Lopez-Perez", "O’Neill", "López-Pérez"):
            with self.subTest(surname=surname):
                self.entries[1]["jockey"]="James "+surname
                self.entries[2]["jockey"]="John A. "+surname
                raw=surname+"JA"
                self.chart["runners"][0]["jockey_raw"]=raw
                rider=self.run_check()["runners"][0]
                self.assertEqual(rider["jockey"],raw)
                self.assertEqual(rider["jockey_evidence"]["name_candidates"],2)
