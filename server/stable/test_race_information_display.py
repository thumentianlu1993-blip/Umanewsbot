from django.test import SimpleTestCase, override_settings
from stable.models import RaceEvent


class DisplayEntryTests(SimpleTestCase):
    @override_settings(RACE_INFORMATION_NORMALIZED_DISPLAY_ENABLED=True)
    def test_grade_badge_uses_standard_case_and_preserves_jump_grade(self):
        self.assertEqual(RaceEvent(grade_text='JpnⅡ', normalized_grade='JPN2').grade_badge_label, 'Jpn2')
        self.assertEqual(RaceEvent(grade_text='J・GⅢ').grade_badge_label, 'J-G3')

    @override_settings(RACE_INFORMATION_NORMALIZED_DISPLAY_ENABLED=True)
    def test_imperial_distance_has_chinese_units_and_metric(self):
        self.assertEqual(RaceEvent(distance_text='1 mile').display_distance_text, '1英里（约1609米）')

    @override_settings(RACE_INFORMATION_NORMALIZED_DISPLAY_ENABLED=False)
    def test_disabled_flag_keeps_legacy_distance(self):
        self.assertEqual(RaceEvent(distance_text='1 mile').display_distance_text, '1 mile')


class StrictParserTests(SimpleTestCase):
    def test_public_distance_surface_labels_approximation_and_grouped_digits(self):
        from stable.services.race_field_normalization import parse_display_distance as parse
        for raw, hint, expected in [
            ('ダート2000m', 'meter', '2000米'), ('芝1,600メートル', '', '1600米'),
            ('abt 6f', '', '约0.75英里（约1207米）'),
            ('8f 37yds', '', '1英里111英尺（约1643米）'),
            ('11f abt 219yds', '', '约1英里2637英尺（约2413米）'),
            ('7f dirt', '', '0.875英里（约1408米）'), ('8f turf', '', '1英里（约1609米）'),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(parse(raw, unit_hint=hint).text, expected)
        for raw in ['1,60米', '1,600,00米', '芝1600m', '7f dirt unknown', '芝1600米 dirt']:
            self.assertIn(parse(raw).state, {'unknown', 'conflict'})

    def test_jra_grade_suffix_is_only_removed_with_matching_name_and_source(self):
        from stable.services.race_information_display import event_fields
        obj = {'country_region': 'japan', 'year': 2026, 'grade_text': 'GⅢ 京成杯オータムH',
               'original_name': '京成杯オータムH', 'distance_text': '芝1,600メートル',
               'source_refs': {'source_kind': 'jra_official_graded_race_list',
                               'primary': 'https://www.jra.go.jp/datafile/seiseki/replay/2026/jyusyo.html'}}
        self.assertEqual(event_fields(obj)['grade'].text, 'G3')
        self.assertEqual(event_fields({**obj, 'original_name': 'Other'})['grade'].text, '待核实')
        self.assertEqual(event_fields({**obj, 'source_refs': {}})['grade'].text, '待核实')
        self.assertEqual(event_fields({**obj, 'normalized_grade': 'G2'})['grade'].state, 'conflict')
        with override_settings(RACE_INFORMATION_NORMALIZED_DISPLAY_ENABLED=True):
            event = RaceEvent(**obj)
            self.assertEqual(event.grade_badge_label, 'G3')
            self.assertEqual(event.grade_badge_class, 'g3')

    def test_official_catalog_meter_profiles_preserve_existing_distances(self):
        from stable.services.race_information_display import event_fields
        profiles = [
            ('japan', {'source_kind': 'keiba_go_jp_dirt_graded_race_list', 'primary': 'https://www.keiba.go.jp/pdf/uploads/20251110_01_01.pdf', 'secondary': 'https://www.keiba.go.jp/dirtgraderace/2026/racelist/index.html'}),
            ('japan', {'source_kind': 'jra_official_graded_race_list', 'primary': 'https://www.jra.go.jp/datafile/seiseki/replay/2026/jyusyo.html'}),
            ('france', {'source_kind': 'france_galop_groupes_listed_2026', 'primary': 'https://www.france-galop.com/sites/default/files/2026-02/groupes_listed_plat_2026_v7.pdf'}),
            ('france', {'source_kind': 'france_galop_groupes_listed_2026', 'primary': 'https://www.france-galop.com/sites/default/files/2026-01/groupes_listed_obstacles_2026_v4.pdf'}),
            ('hong_kong', {'source_provider': 'HKJC', 'source_url': 'https://racing.hkjc.com/local-programme', 'reviewed_import': True}),
        ]
        for region, refs in profiles:
            with self.subTest(region=region, refs=refs):
                obj = {'country_region': region, 'year': 2026, 'distance_text': '１６００ｍ', 'source_refs': refs}
                self.assertEqual(event_fields(obj)['distance'].text, '1600米')
                self.assertEqual(refs, obj['source_refs'])

    def test_catalog_meter_profile_rejects_unverified_or_conflicting_provenance(self):
        from stable.services.race_information_display import event_fields
        refs = {'source_kind': 'france_galop_groupes_listed_2026', 'primary': 'https://www.france-galop.com/sites/default/files/2026-02/groupes_listed_plat_2026_v7.pdf'}
        base = {'country_region': 'france', 'year': 2026, 'distance_text': '1600m', 'source_refs': refs}
        invalid = [
            {**base, 'source_refs': {}}, {**base, 'country_region': 'united_kingdom'},
            {**base, 'year': 2025}, {**base, 'distance_text': '1600'},
            {**base, 'source_refs': {**refs, 'source_kind': 'unknown'}},
            {**base, 'source_refs': {**refs, 'primary': refs['primary'].replace('.com/', '.com.evil.example/')}},
            {**base, 'source_refs': {**refs, 'primary': refs['primary'].replace('https://', 'https://user:password@')}},
            {**base, 'source_refs': {**refs, 'primary': refs['primary'].replace('https://', 'http://')}},
        ]
        for obj in invalid:
            with self.subTest(obj=obj):
                self.assertEqual(event_fields(obj)['distance'].text, '待核实')
        conflict = {**base, 'source_refs': {**refs, 'field_units': {'distance_text': 'mile'}}}
        self.assertEqual(event_fields(conflict)['distance'].state, 'conflict')
        explicit = {**base, 'source_refs': {'field_units': {'distance_text': 'meter'}}}
        self.assertEqual(event_fields(explicit)['distance'].text, '1600米')

    def test_review_marker_does_not_establish_unit_provenance(self):
        from stable.services.race_information_display import event_fields
        for marker in [False, 'false', '0', {'approved': False}, True]:
            refs = {'reviewed_import': marker, 'source_provider': 'unknown', 'source_url': 'https://racing.hkjc.com/local-programme'}
            obj = {'country_region': 'hong_kong', 'year': 2026, 'distance_text': '1600m', 'source_refs': refs}
            self.assertEqual(event_fields(obj)['distance'].text, '待核实')
            refs['source_provider'] = 'HKJC'
            self.assertEqual(event_fields(obj)['distance'].text, '1600米')
            refs['source_url'] = 'https://racing.hkjc.com.evil.example/local-programme'
            self.assertEqual(event_fields(obj)['distance'].text, '待核实')

    def test_replacement_candidate_does_not_inherit_event_unit_evidence(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from stable.services.race_information_display import prepare_context
        event = RaceEvent(country_region='japan', year=2026, distance_text='1600m', source_refs={
            'source_kind': 'jra_official_graded_race_list',
            'primary': 'https://www.jra.go.jp/datafile/seiseki/replay/2026/jyusyo.html'})
        candidate = SimpleNamespace(module='basic', candidate_payload={'distance_text': '2m'})
        with patch('stable.services.race_information_display.RaceTermResolver'):
            prepare_context({'event': event, 'candidates': [candidate]}, force=True)
        self.assertIn(('距离', '待核实'), candidate.normalized_preview[0])
        self.assertEqual(event.distance_text, '1600m')
        self.assertNotIn('source_refs', candidate.candidate_payload)
        event.original_name = '京成杯オータムH'
        candidate.candidate_payload = {'grade_text': 'GⅢ 京成杯オータムH'}
        with patch('stable.services.race_information_display.RaceTermResolver'):
            prepare_context({'event': event, 'candidates': [candidate]}, force=True)
        self.assertIn(('等级', '待核实'), candidate.normalized_preview[0])

    def test_grade_variants_and_conflicts(self):
        from stable.services.race_field_normalization import parse_display_grade as parse
        for raw, expected in [('Grade1','G1'), ('Group II','G2'), ('GIII','G3'), ('JpnII','Jpn2'),
                              ('J・GⅢ','J-G3'), ('重赏 G1','G1'), ('Listed','L'), ('Open','OP')]:
            with self.subTest(raw=raw):
                self.assertEqual(parse(raw).text, expected)
        for raw in ['G1 G2','G10','JpnIIII','G1 Handicap','香港一级赛']:
            self.assertEqual(parse(raw).text, '待核实')
        self.assertEqual(parse('G2', normalized_grade='G1').state, 'conflict')

    def test_distance_exact_conversion_full_consumption_and_idempotence(self):
        from stable.services.race_field_normalization import parse_display_distance as parse
        cases = [('１６００メートル','', '1600米'), ('1.6公里','', '1600米'),
                 ('1600m','meter','1600米'), ('1m 2f','mile','1.25英里（约2012米）'),
                 ('1m 110y','mile','1英里330英尺（约1710米）'),
                 ('1 1/16 mile','','1英里330英尺（约1710米）'),
                 ('1½ miles','','1.5英里（约2414米）'), ('10ft','','10英尺（约3米）'),
                 ('6fur','','0.75英里（约1207米）'), ('约1英里','','约1英里（约1609米）')]
        for raw,hint,expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(parse(raw,unit_hint=hint).text, expected)
                self.assertEqual(parse(expected).text, expected)
        for bad in ['1600m','9','1m 2f','0米','-1米','NaN米','1/0英里','1mile garbage',
                    '1 mile 2米','1mile 1mile','1英里（约1600米）','a'*513]:
            with self.subTest(bad=bad):
                self.assertIn(parse(bad).state, {'unknown','conflict'})
        self.assertEqual(parse('1mile',official_metric_meters=1600).state,'conflict')
        self.assertNotEqual(parse('1m',unit_hint='meter').input_sha256,parse('1m',unit_hint='mile').input_sha256)

    def test_age_time_weight_and_odds(self):
        from stable.services.race_field_normalization import (parse_display_eligibility, parse_display_time,
            parse_display_weight,parse_display_odds,parse_display_margin)
        plus=parse_display_eligibility('3yo+')
        fixed=parse_display_eligibility('3yo')
        self.assertEqual((plus.min_age,plus.max_age,plus.age_open_ended,plus.text),(3,None,True,'3岁及以上'))
        self.assertEqual((fixed.min_age,fixed.max_age,fixed.age_open_ended,fixed.text),(3,3,False,'3岁'))
        self.assertEqual(parse_display_eligibility('3yo+ unknown').state,'unknown')
        self.assertEqual(parse_display_time('1:32.50').text,'1分32.50秒')
        self.assertEqual(parse_display_time('1:62').state,'unknown')
        self.assertEqual(parse_display_weight('126lb').text,'126磅（约57.2千克）')
        self.assertEqual(parse_display_weight('57').state,'unknown')
        self.assertEqual(parse_display_odds('5/2',odds_format='fractional').text,'5/2（分数）')
        self.assertEqual(parse_display_odds('2.5').state,'unknown')
        self.assertEqual(parse_display_margin('1½ lengths').text,'1.5马身')

    def test_time_zone_and_dst(self):
        from stable.services.race_information_display import event_fields
        from datetime import date,time,datetime,timezone
        field=event_fields({'local_date':date(2026,9,18),'local_start_time':time(15,40),'timezone_name':'Asia/Tokyo', 'race_datetime':'2026-09-18T06:40:00+00:00'})
        self.assertEqual(field['time'].text,'14:40（北京时间）')
        field=event_fields({'local_date':date(2026,10,25),'local_start_time':time(1,30),'timezone_name':'Europe/London'})
        self.assertEqual(field['time'].text,'北京时间待定')
        field=event_fields({'local_date':date(2026,9,18),'local_start_time':time(15,40),'timezone_name':'Asia/Tokyo',
                            'race_datetime':datetime(2026,9,18,0,tzinfo=timezone.utc)})
        self.assertEqual(field['time'].state,'conflict')

    def test_recorded_jra_fixture_weight_units(self):
        from pathlib import Path
        from bs4 import BeautifulSoup
        from stable.services.race_field_normalization import parse_display_weight
        fixture=Path(__file__).parent/'fixtures/jra_pre_race/all_comers_declared.html'
        soup=BeautifulSoup(fixture.read_bytes().decode('cp932'),'html.parser')
        weights=[node.get_text(' ',strip=True) for node in soup.select('td.jockey .weight')]
        self.assertEqual(len(weights),13)
        for weight in weights:
            self.assertEqual(parse_display_weight(weight).state,'normalized')

    def test_offline_iso_time_inputs_and_bad_types(self):
        from stable.services.race_information_display import event_fields
        from stable.services.race_field_normalization import parse_display_distance
        fields=event_fields({'local_date':'2026-09-18','local_start_time':'15:40:00','timezone_name':'Asia/Tokyo', 'race_datetime':'2026-09-18T06:40:00+00:00'})
        self.assertIn('14:40',fields['time'].text)
        self.assertEqual(event_fields({'local_date':'not-a-date'})['date'].state,'unknown')
        self.assertEqual(parse_display_distance('1600m',unit_hint=None).state,'unknown')


class OfficialGradeMappingTests(SimpleTestCase):
    def test_live_42_grade_records_display_with_official_context(self):
        import json
        from pathlib import Path
        from stable.services.race_information_display import event_grade_field
        rows = json.loads((Path(__file__).parent / 'fixtures/race_grade_42_20261116.json').read_text())
        self.assertEqual(len(rows), 42)
        for row in rows:
            with self.subTest(event=row['event_id']):
                field = event_grade_field(row)
                self.assertEqual(field.text, row['expected'])
                self.assertEqual(field.code, '' if row['grade_text'] == '4YO' else row['normalized_grade'])

    def test_contextual_grades_reject_wrong_source_year_and_conflicting_stored_grade(self):
        from stable.services.race_information_display import event_grade_field
        base = dict(country_region='hong_kong', year=2026, grade_text='一級賽', normalized_grade='G1',
                    source_refs={'source_kind':'event_hub_g1_child','primary':'https://campaigns.hkjc.com/racing-event-hub/ch/'})
        self.assertEqual(event_grade_field(base).text, 'G1')
        for changed in [dict(source_refs={}),dict(year=2010),dict(country_region='japan'),
                        dict(normalized_grade='G2'),dict(grade_text='香港一級賽'),
                        dict(source_refs={'source_kind':'event_hub_g1_child','primary':'https://campaigns.hkjc.com.evil.test/racing-event-hub/ch/'})]:
            with self.subTest(changed=changed):
                self.assertIn(event_grade_field({**base, **changed}).state, {'unknown','conflict'})
        series = dict(country_region='hong_kong',year=2027,grade_text='4YO',normalized_grade='OTHER',
                      source_refs={'source_url':'https://racing.hkjc.com/contentAsset/api/getSeasonRaces'})
        self.assertEqual(event_grade_field(series).text, '四岁马经典赛')
        self.assertEqual(event_grade_field({**series,'normalized_grade':'G1'}).state, 'conflict')


class TokyoNonListedDisplayTests(SimpleTestCase):
    def test_explicit_non_listed_black_type_is_not_group_or_listed(self):
        from stable.services.race_field_normalization import parse_display_grade
        field = parse_display_grade('Non-Listed Black-Type')
        self.assertEqual(field.text, '黑体赛（非表列）')
        self.assertEqual(field.code, '')
        for stored in ('G3', 'L'):
            self.assertEqual(parse_display_grade('Non-Listed Black-Type', normalized_grade=stored).state, 'conflict')
        self.assertEqual(parse_display_grade('Black-Type').state, 'unknown')

    def test_stone_pounds_needs_explicit_source_unit_and_valid_pounds(self):
        from stable.services.race_field_normalization import parse_display_weight
        field = parse_display_weight('8-6', unit_hint='stone_lb')
        self.assertEqual(field.text, '118磅（约53.5千克）')
        self.assertEqual(parse_display_weight('8-6').state, 'unknown')
        for raw in ('8-14', '-8-6', '8-6 unknown'):
            self.assertEqual(parse_display_weight(raw, unit_hint='stone_lb').state, 'unknown')

    def test_tokyo_source_metadata_resolves_existing_distance_weight_and_odds(self):
        from stable.services.race_information_display import event_fields, row_fields
        event = dict(country_region='united_states', year=2025, grade_text='Non-Listed Black-Type',
                     normalized_grade='', distance_text='1m', status='finished',
                     source_refs={'field_units': {'distance_text': 'mile'}})
        fields = event_fields(event)
        self.assertEqual(fields['distance'].text, '1英里（约1609米）')
        self.assertEqual(fields['grade'].text, '黑体赛（非表列）')
        row = dict(carried_weight='8-6', odds_value='4/6', running_status='finished',
                   source_refs={'field_units': {'carried_weight': 'stone_lb', 'odds_value': 'fractional'}})
        fields = row_fields(row)
        self.assertEqual(fields['weight'].text, '118磅（约53.5千克）')
        self.assertEqual(fields['odds'].text, '4/6（分数）')
        self.assertEqual(fields['status'].text, '完赛')


class EditionDisplayFormatTests(SimpleTestCase):
    def test_spelled_distances_and_japanese_jump_prefix(self):
        from stable.services.race_field_normalization import parse_display_distance as parse

        for raw, expected in [
            ('One And One Sixteenth Miles', '1英里330英尺（约1710米）'),
            ('About Six And One Half Furlongs', '约4290英尺（约1308米）'),
            ('障3,390メートル', '3390米'),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(parse(raw).text, expected)
        for raw in ('One And Sixteen Miles', 'One Mile About', '障3,390', 'Two And Three Twice Miles'):
            self.assertEqual(parse(raw).state, 'unknown')

    def test_british_compound_distance_has_explicit_imperial_components(self):
        from stable.services.race_information_display import event_fields

        def distance(raw, units=''):
            return event_fields(dict(country_region='united_kingdom', distance_text=raw,
                source_refs={'field_units': {'distance_text': units}}))['distance']
        meta = {'external_race_id': 'rac_123', 'local_date': '2026-09-01', 'source_sha256': 'a' * 64,
                'source_url': 'https://api.theracingapi.com/v1/results/rac_123', 'distance_text': '1m3f219y'}
        e = {'country_region': 'united_kingdom', 'distance_text': '1m3f219y', 'local_date': '2026-09-01',
             'source_refs': {'uk_race_metadata': meta, 'uk_target_v1': {'external_race_id': 'rac_123'}}}
        self.assertEqual(event_fields(e)['distance'].text, distance('1mi 3f 219y').text)
        self.assertEqual(event_fields({**e, 'local_date': '2026-09-02'})['distance'].state, 'unknown')
        self.assertEqual(distance('0m7f0y', 'mile').text, distance('7f').text)
        for raw in ('1m', '2m 1f', '3m 1/2f', '2m 41/2f', '2m 1f+', 'AWT', '9'):
            self.assertNotEqual(distance(raw).state, 'normalized')
        self.assertNotEqual(distance('1m 3f', 'meter').state, 'normalized')

    def test_surface_and_jump_type_have_independent_labels(self):
        from stable.services.race_information_display import event_fields

        aw = event_fields({'country_region': 'united_kingdom', 'surface': 'AW'})
        self.assertEqual(aw['surface'].text, '复合赛道')
        jumps = event_fields({'country_region': 'france', 'normalized_race_type': 'unknown', 'surface': 'jumps'})
        self.assertEqual(jumps['race_type'].text, '障碍')
        self.assertNotEqual(jumps['surface'].text, '草地')

    def test_french_fillies_share_the_general_label_and_retain_aqps(self):
        from stable.services.race_information_display import event_fields
        obj = dict(country_region='france', eligibility_text='conditions', source_refs={
            'france_basic_v1': {'version': 1, 'fields': {'eligibility': {
                'value': 'conditions', 'minimum_age': 3, 'age_open_ended': True,
                'sex_restriction': 'female', 'eligibility_constraints': {'horse_category': 'AQPS'}}}}})
        self.assertEqual(event_fields(obj)['eligibility'].text, '3岁及以上 · 仅限雌马 · AQPS（非纯血马）')

    @override_settings(RACE_INFORMATION_NORMALIZED_DISPLAY_ENABLED=True)
    def test_overview_displays_missing_distance_once_and_surface_once(self):
        from django.template.loader import render_to_string
        from bs4 import BeautifulSoup
        from stable.services.race_information_display import event_fields
        e = RaceEvent(year=2026, slug='format-sample', surface='turf')
        e.public_display = event_fields(e)
        doc = BeautifulSoup(render_to_string('stable/public/race_detail.html', {
            'event': e, 'race_information_enabled': True,
        }), 'html.parser')
        labels = [s.get_text(strip=True) for s in doc.select('#overview .race-meta-grid > div > span')]
        self.assertEqual(labels.count('场地'), 1)
        self.assertEqual(labels.count('距离'), 1)

    def test_bare_catalogue_distance_does_not_become_official_metres(self):
        from unittest.mock import patch
        from stable.management.commands.normalize_race_and_career_fields import _compute_event_normalized
        from stable.services.race_events import apply_race_event_normalization
        for region in ('united_kingdom', 'united_states'):
            event = RaceEvent(country_region=region, distance_text='9', distance_meters_normalized=9,
                              distance_precision='official_metric')
            values, _ = _compute_event_normalized(event)
            self.assertIsNone(values['distance_meters_normalized'])
            with patch.object(event, 'save'):
                apply_race_event_normalization(event)
            self.assertIsNone(event.distance_meters_normalized)
            self.assertEqual(event.distance_precision, 'unknown')
            event.source_refs = {'field_units': {'distance_text': 'furlong'}}
            values, _ = _compute_event_normalized(event)
            self.assertAlmostEqual(values['distance_meters_normalized'], 1810.512)

    def test_event_manifest_digest_changes_when_the_distance_unit_changes(self):
        from stable.management.commands.normalize_race_and_career_fields import _compute_input_sha_for_record
        e = RaceEvent(country_region='united_states', distance_text='9')
        before = _compute_input_sha_for_record(e)
        e.source_refs = {'field_units': {'distance_text': 'furlong'}}
        self.assertNotEqual(_compute_input_sha_for_record(e), before)

    def test_toba_conditions_only_use_matching_age_and_sex_columns(self):
        from stable.services.race_information_display import event_fields
        e = dict(country_region='united_states', year=2026, eligibility_text='3U f 3UP F/M R T M',
                 source_refs={'source_kind': 'toba_american_graded_stakes_2026',
                              'primary': 'https://toba.org/graded-stakes/2026-races/',
                              'age': '3U', 'sex': 'f', 'division': '3UP F/M R T M'})
        self.assertEqual(event_fields(e)['eligibility'].state, 'unknown')
        for override in ({'eligibility_text': e['eligibility_text']+' extra'}, {'year': 2025},
                         {'source_refs': {**e['source_refs'], 'sex': ''}},
                         {'source_refs': {**e['source_refs'], 'primary': ''}}):
            self.assertNotEqual(event_fields({**e, **override})['eligibility'].state, 'normalized')

    def test_reviewed_backfill_precision_and_source_bound_inputs(self):
        from decimal import Decimal
        from stable.services.race_field_normalization import normalize_event_distance
        from stable.services.race_information_display import event_fields
        def dist(raw, hint):
            return normalize_event_distance(RaceEvent(country_region='united_states', distance_text=raw,
                source_refs={'field_units': {'distance_text': hint}}))
        self.assertEqual(Decimal(str(dist(6.1, 'furlong').meters)), Decimal('1227.125'))
        self.assertEqual(dist('About 9', 'furlong').precision, 'approximate_conversion')
        self.assertEqual(dist('1 1/16', 'mile').meters, 1709.928)
        self.assertEqual(dist('0', 'furlong').reason.reason_code, 'invalid_distance')
        self.assertNotEqual(event_fields({'country_region':'united_kingdom', 'distance_text':'100m 20y'})['distance'].state, 'normalized')

    def test_distance_replacement_expires_inherited_unit(self):
        from stable.services.race_events import _set_unlocked_event_fields
        event = RaceEvent(country_region='united_states', distance_text='9',
                          source_refs={'field_units': {'distance_text': 'furlong', 'carried_weight': 'lb'}})
        fields = _set_unlocked_event_fields(event, {'distance_text': 1.25})
        self.assertIn('source_refs', fields)
        self.assertEqual(event.source_refs['field_units'], {'carried_weight': 'lb'})

    def test_toba_digest_distinguishes_original_division(self):
        from stable.services.race_information_display import event_eligibility_field
        def field(division):
            return event_eligibility_field(dict(year=2026,country_region='united_states',
                eligibility_text='3U f '+division,source_refs=dict(source_kind='toba_american_graded_stakes_2026',
                primary='https://toba.org/graded-stakes/2026-races/',age='3U',sex='f',division=division)))
        self.assertNotEqual(field('3UP F/M R T M').input_sha256, field('3UP F/M R D').input_sha256)

    def test_equivalent_event_inputs_share_storage_precision_and_cannot_borrow_catalog_units(self):
        from stable.services.race_events import _set_unlocked_event_fields
        from stable.services.race_information_display import event_fields
        from stable.services.race_field_normalization import normalize_event_distance
        e = RaceEvent(country_region='united_states', distance_text='6.1f')
        self.assertEqual(normalize_event_distance(e).meters, 1227.125)
        e.source_refs = {'field_units': {'distance_text': 'furlong'}}
        e.distance_text = '约 9'
        self.assertEqual(normalize_event_distance(e).meters, 1810.512)
        j = RaceEvent(year=2026, country_region='japan', distance_text='1800m',
                      source_refs={'source_kind':'jra_official_graded_race_list',
                                   'primary':'https://www.jra.go.jp/datafile/seiseki/replay/2026/jyusyo.html'})
        _set_unlocked_event_fields(j, {'distance_text':'2m'})
        self.assertNotEqual(event_fields(j)['distance'].state, 'normalized')
        self.assertIsNone(normalize_event_distance(j).meters)

    def test_event_writer_cannot_accept_a_partial_or_unitless_public_distance(self):
        from stable.services.race_field_normalization import normalize_event_distance
        for region, raw, reason in [('united_states','1.25m','ambiguous_unit'),
                                    ('united_kingdom','100m 20y','ambiguous_unit'),
                                    ('united_states','0f','invalid_distance')]:
            with self.subTest(raw=raw):
                d = normalize_event_distance(RaceEvent(country_region=region,distance_text=raw))
                self.assertIsNone(d.meters)
                self.assertEqual(d.reason.reason_code, reason)


class EditionFactTests(SimpleTestCase):
    def test_edition_proof_matches_local_date_slug_and_stored_value(self):
        from stable.services.race_information_display import event_fields
        proof = dict(slug='tokyo-1', date='2026-01-05', value='flat',
                     source='https://www.jra.go.jp/datafile/seiseki/replay/2026/001.html', sha256='a' * 64)
        event = dict(country_region='japan', slug='tokyo-1', local_date='2026-01-05',
                     normalized_race_type='flat', source_refs={'edition_fields_v1': {'normalized_race_type': proof}})
        self.assertEqual(event_fields(event)['race_type'].text, '平地')
        for override in ({'local_date': '2025-01-05'}, {'slug': 'other'}, {'normalized_race_type': 'jumps'}):
            self.assertNotEqual(event_fields({**event, **override})['race_type'].text, '平地')

    def test_japan_colts_and_fillies_and_us_sealed_track(self):
        from stable.services.race_information_display import event_fields
        self.assertEqual(event_fields(dict(country_region='japan', eligibility_text='3歳牡・牝'))['eligibility'].text,
                         '3岁 · 仅限雄马和雌马（不含阉马）')
        event = dict(country_region='united_states', source_refs={'us_race_metadata':
                     {'going': 'sloppy', 'going_raw': 'Sloppy (Sealed)'}})
        self.assertEqual(event_fields(event)['going'].text, '湿泥地（sloppy (Sealed)）')

    def test_yearbook_and_edition_are_not_interchangeable(self):
        from stable.services.race_information_display import event_fields
        proof = dict(slug='event', date='2026-01-08', value='4yo+', original='3UP F/M R T M',
                     source='https://toba.org/graded-stakes/2026-races/', sha256='3' * 64)
        event = dict(country_region='united_states', slug='event', local_date='2026-01-08',
                     eligibility_text='4yo+', source_refs={'edition_fields_v1': {'eligibility_text': proof}})
        self.assertNotIn('entry_rules_original', event_fields(event))
        proof['source'] = 'https://www.equibase.com/yearbook/Result.cfm?cy=USA&de=D&rd=2026-01-08&rn=7&tk=SA'
        self.assertNotIn('entry_rules_original', event_fields(event))

    def test_weight_allowance_is_not_an_entry_restriction(self):
        from stable.services.race_information_display import event_fields
        raw = 'Pour chevaux de 3 ans. Poids 59 kg. Les chevaux n’ayant pas gagné un Groupe I AQPS recevront 2 kg.'
        event = dict(country_region='france', eligibility_text=raw, source_refs={'france_basic_v1':
                     {'version': 1, 'fields': {'eligibility': {'value': raw, 'minimum_age': 3}}}})
        fields = event_fields(event)
        self.assertEqual(fields['eligibility'].text, '3岁')
        self.assertNotIn('entry_rules_original', fields)

    def test_hong_kong_rail_position_and_going_are_edition_bound(self):
        from stable.services.race_information_display import event_fields
        base = dict(country_region='hong_kong', slug='hk-one', local_date='2026-09-06',
                    course_layout_text='A', going_text='好地至快地')
        proof = dict(date=base['local_date'], slug=base['slug'], sha256='3' * 64,
                     source='https://racing.hkjc.com/en-us/local/information/archive/localresults?racedate=2026/09/06&racecourse=ST&RaceNo=3')
        base['source_refs'] = {'result_url': proof['source'].replace('/archive/', '/').replace('2026/09/06', '2026%2F09%2F06'), 'edition_fields_v1': {key: dict(proof, value=base[key]) for key in ('going_text', 'course_layout_text')}}
        self.assertEqual(event_fields(base)['layout'].text, 'A跑道')
        self.assertEqual(event_fields(base)['going'].text, '好地至快地')
        self.assertNotEqual(event_fields({**base, 'local_date':'2026-09-07'})['layout'].text, 'A跑道')
        proof_field = base['source_refs']['edition_fields_v1']['course_layout_text']
        proof_field['source'] = proof_field['source'].replace('RaceNo=3', 'RaceNo=4')
        self.assertNotEqual(event_fields(base)['layout'].text, 'A跑道')

    def test_bha_same_catalogue_code_can_mean_different_sex_restrictions(self):
        from stable.services.race_information_display import event_fields
        url = 'https://media.britishhorseracing.com/bha/Publications/Pattern_Listed_Books/British_Flat_Pattern_Listed_2026.pdf'
        proof = dict(date='2026-09-12', slug='st-leger', value='3yo C', source=url, sha256='a' * 64,
                     physical_page=137, catalogue_name='St Leger Stakes', original='for three yrs old colts and fillies only')
        refs = {'uk_target_v1': {'reviewed_date': proof['date']}, 'uk_catalogue_v1': {
            'name':'St Leger Stakes', 'source_url':url, 'physical_page':137, 'source_sha256': proof['sha256']},
            'edition_fields_v1': {'eligibility_text':proof}}
        event = dict(country_region='united_kingdom', local_date=proof['date'], slug=proof['slug'],
                     eligibility_text='3yo C', source_refs=refs)
        self.assertEqual(event_fields(event)['eligibility'].text, '3岁 · 仅限雄马和雌马（不含阉马）')
        proof['physical_page'] += 1
        self.assertNotEqual(event_fields(event)['eligibility'].state, 'normalized')
