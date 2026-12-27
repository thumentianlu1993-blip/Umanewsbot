from pathlib import Path
from unittest import TestCase
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from stable.services.us_racing_sources import parse_toba_calendar


class USVenueTests(TestCase):
    def test_entire_annual_catalogue_has_venue_timezone(self):
        from stable.services.us_flat_results import VENUES
        raw = (Path(__file__).parent/'fixtures/us_automation/toba.html').read_bytes()
        annual = parse_toba_calendar(raw, url='https://toba.org/graded-stakes/2026-races/')
        for row in annual['items'] + annual['unresolved']:
            self.assertIn(row['venue'], VENUES)
            ZoneInfo(VENUES[row['venue']][2])

    def test_tracks_across_four_zones_and_dst(self):
        from stable.services.us_flat_results import VENUES
        for code, winter, summer in [('SA', -8, -7), ('KD', -6, -5), ('SUN', -7, -6), ('SAR', -5, -4)]:
            zone = ZoneInfo(VENUES[code][2])
            self.assertEqual(datetime(2026,1,1,tzinfo=zone).utcoffset().total_seconds(), winter*3600)
            self.assertEqual(datetime(2026,7,1,tzinfo=zone).utcoffset().total_seconds(), summer*3600)
        self.assertEqual(datetime(2026,9,6,0,30,tzinfo=timezone.utc).astimezone(ZoneInfo(VENUES['DMR'][2])).date().isoformat(), '2026-09-05')


class USDirectoryResourceTests(TestCase):
    def test_official_calendar_hashes_the_annual_document_once(self):
        from unittest.mock import patch
        from stable.services import us_racing_sources as sources
        raw = (Path(__file__).parent / 'fixtures/us_automation/toba.html').read_bytes()
        url = 'https://toba.org/graded-stakes/2026-races/'
        proof = sources.evidence(raw, url)
        with patch.object(sources, 'evidence', wraps=sources.evidence) as evidence:
            result = sources.parse_toba_calendar(raw, url=url)
        self.assertEqual(evidence.call_count, 1)
        self.assertGreater(len(result['items']), 1)
        for item in result['items'] + result['unresolved']:
            self.assertEqual(item['raw_sha256'], proof['raw_sha256'])
            self.assertEqual(item['source_url'], url)

    def test_chart_directory_keeps_nested_title_and_rejects_cross_track(self):
        from stable.services.us_flat_collection import drf_directory
        link = '/displayChart.do?filepath=/download/simulcastweekly/charts/2612/SA2026122610.pdf'
        row = f'<tr><td>SA</td><td>Malibu <b>S.</b> (G1)</td><td><a href="{link}">Chart</a></td></tr>'
        html = '<table>' + row + '</table>'
        self.assertEqual(drf_directory(html.encode())[0]['name'], 'Malibu S. (G1)')
        with self.assertRaisesRegex(ValueError, 'us_chart_directory_duplicate'):
            drf_directory(html.replace(row, row + row))
        with self.assertRaisesRegex(ValueError, 'us_chart_directory_row'):
            drf_directory(html.replace('>SA<', '>GP<'))

    def test_partial_directories_cannot_make_ambiguous_identifiers_unique(self):
        from stable.services.us_flat_collection import drf_directory
        base = Path(__file__).parent / 'fixtures'
        for parser, file in (
            (drf_directory, 'us_flat_results/drf-index.html'),
            (lambda raw: parse_toba_calendar(raw, url='https://toba.org/graded-stakes/2026-races/'),
             'us_automation/toba.html'),
        ):
            raw = (base / file).read_bytes()
            for invalid in (b'\x00', b'<div>' * 300):
                with self.subTest(file=file, invalid=invalid[:5]):
                    with self.assertRaisesRegex(ValueError, 'us_directory_incomplete'):
                        parser(raw.replace(b'</tr>', b'</tr>' + invalid, 1))

    def test_non_display_elements_do_not_change_stakes_name(self):
        from stable.services.us_flat_collection import drf_directory
        link = '/displayChart.do?filepath=/download/simulcastweekly/charts/2612/SA2026122610.pdf'
        row = ('<tr><td>SA</td><td>Malibu<script>meta</script><b>S.</b><style>css</style>'
               f'<template>text</template> (G1)</td><td><a href="{link}">Chart</a></td></tr>')
        self.assertEqual(drf_directory('<table>' + row + '</table>')[0]['name'], 'Malibu S. (G1)')
