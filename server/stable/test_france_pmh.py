"""PMH 赛事只在 Geny 缺场时走受审法国官方结果路线。"""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path
from html import escape
import json

from bs4 import BeautifulSoup
from django.test import TestCase, override_settings

from stable import models
from stable import test_race_multisource_jra as workflow
from stable.services import france_pre_race as preview
from stable.services.race_data_source_adapters import parse_multisource_policy, run_multisource_claim
from stable.services.race_data_sync_control import claim_due_enrollments
from stable.services.race_data_sync_enrollment import discover_multisource_events
from stable.test_race_multisource_identity import policy_payload

DAY = datetime(2026, 12, 13, 13, 17, tzinfo=timezone.utc)
URL = 'https://www.france-galop.com/fr/course/detail/2026/P/RzVIWXM4NTE1bVcxeHF6bTRhdTRpdz09'
INDEX = 'https://www.geny.com/programme/2026-12-13'
TITLE = 'PRIX DES GUILLEDINES'
HEADER = f'<title>{TITLE} | France Galop</title><p>4ème(P/ 6261), — 13/12/2026 14h30, DURTAL</p>'
DATA = json.loads((Path(__file__).parent / 'fixtures/france_pmh_1704515.json').read_text())
COURSE = 'https://www.geny.com/course/1704515-2026-12-13-durtal-prix-des-guilledines/'
GENY_CARD = COURSE + 'partants-pronostics?orga=PMH'
GENY_RESULT = COURSE + 'arrivee-rapports?orga=PMH'
PMH = INDEX + '/orga/PMH'


def table(rows):
    return (
        '<table>'
        + ''.join('<tr>' + ''.join('<td>' + escape(v) + '</td>' for v in row) + '</tr>' for row in rows)
        + '</table>'
    )


def geny_page(kind, published=True):
    title = 'Arrivée et rapports' if kind == 'result' else 'Partants et pronostics'
    page = f'<title>{title} de la course Prix des Guilledines à Durtal le 13 décembre 2026 | Geny</title>'
    page += '<meta name="source-timezone" content="Europe/Paris"><p>PMH C4 DURTAL Départ 14h30 Plat 7 partants 2 900m</p>'
    if kind == 'card':
        return page + table(DATA['card'])
    if not published:
        return page
    page += '<p>ARRIVÉE DÉFINITIVE</p>'
    for row in DATA['result']:
        cells = ''.join(f'<div dir="auto">{escape(v)}</div>' for v in row['leaves'])
        page += f'<div class="h-10 flex-row"><div>{row["rank"]}</div><div>{cells}</div></div>'
    return page


CARD = HEADER + '<p>ARRIVEE NON ENREGISTREE : 7 Partants Définitifs. - PMH -</p>' + table(DATA['fg_card'])
FINAL = (
    HEADER
    + '<p>ARRIVEE OFFICIELLE : 7 Partants Définitifs. - PMH - Temps du 1er : 3.19.37</p>'
    + table(DATA['fg_result'])
)


@override_settings(
    **{
        **workflow.JraColdStartTests._overridden_settings,
        'RACE_INFORMATION_NORMALIZED_DISPLAY_ENABLED': True,
        'RACE_DATA_SYNC_RACECARD_APPLY_ENABLED': True,
        'RACE_DATA_SYNC_ENABLED_DATA_KINDS': ('race_time', 'racecard', 'result'),
        'RACE_DATA_SYNC_ENABLED_PROVIDERS': ('geny', 'france_galop'),
        'RACE_DATA_SYNC_ENABLED_REGIONS': ('france',),
        'RACE_DATA_SYNC_ENABLED_FIELDS': (
            'off_time',
            'local_start_time',
            'timezone_name',
            'participants.horse_name',
            'participants.number',
            'participants.status',
            'participants.draw',
            'participants.jockey_name',
            'participants.trainer_name',
            'participants.carried_weight',
            'participants.odds',
            'status',
        ),
        'RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED': True,
        'RACE_DATA_SYNC_FRANCE_PRE_RACE_ENABLED': True,
        'RACE_DATA_SYNC_SCHEDULE_APPLY_ENABLED': True,
    }
)
class PmhTests(TestCase):
    clock = '3:19.37'
    card, final, numbers = CARD, FINAL, list('2417653')

    def setUp(self):
        self.now = DAY
        self.requests = []
        self.pages = {}
        data = policy_payload('geny', 'france', ('race_time', 'racecard', 'result'))
        data.update(valid_from='2026-01-01T00:00:00Z', valid_until='2027-01-01T00:00:00Z')
        geny = data['routes'][0]
        geny.update(
            parser_version='france-pmh-v1',
            operator='geny',
            country_region='france',
            timezone='Europe/Paris',
            source_class='trusted_publisher',
            venue_aliases={'fr:durtal': ['Durtal']},
            valid_from=data['valid_from'],
            valid_until=data['valid_until'],
            allowed_hosts=['www.geny.com'],
            allowed_path_prefixes=['/programme/', '/course/'],
        )
        data['routes'].append(
            dict(
                geny,
                provider='france_galop',
                capabilities=['result'],
                operator='france_galop',
                source_class='official_operator',
                parser_version='france-pmh-v1',
                identity_namespace='france-galop-pmh-v1',
                allowed_hosts=['www.france-galop.com'],
                allowed_path_prefixes=['/fr/course/detail/'],
            )
        )
        self.policy = parse_multisource_policy(data, now=DAY)
        s = models.RaceSeries.objects.create(
            key='guilledines',
            canonical_name_original=TITLE,
            country_region='france',
            review_status='approved',
            source_refs={'primary': URL},
        )
        models.RaceSeriesName.objects.create(
            series=s, text=TITLE, source_language='fr', source_refs={'primary': URL}
        )
        self.event = models.RaceEvent.objects.create(
            year=2026,
            edition_year=2026,
            original_name=TITLE,
            race_series=s,
            slug='fr-2026-aqps-guilledines',
            local_date=DAY.date(),
            country_region='france',
            racecourse='Durtal',
            timezone_name='Europe/Paris',
            visibility_status='published',
            status='scheduled',
            source_refs={'primary': URL},
        )
        for p in [
            patch('django.utils.timezone.now', side_effect=lambda: self.now),
            patch(
                'stable.services.race_data_source_adapters.load_multisource_policy', return_value=self.policy
            ),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def fetch(self, url, **kwargs):
        self.requests.append(url)
        if url in self.pages:
            return self.pages[url]
        return {PMH: '', INDEX: '<div>Réunions PMH</div>', URL: self.card if self.now == DAY else self.final}[
            url
        ]

    def prepare(self):
        outcome = preview.discover_france_pre_race(
            now=DAY, policy=self.policy, clock=lambda: DAY, fetcher=self.fetch
        )
        self.assertEqual(outcome['checked'], 1)
        self.now += timedelta(minutes=35)
        self.requests.clear()

    def discover(self):
        return discover_multisource_events(now=self.now, policy=self.policy, fetcher=self.fetch)

    def test_result(self):
        self.prepare()
        out = self.discover()
        self.assertEqual(self.requests, [INDEX, INDEX + '/orga/PMH', URL], out)
        self.check_results(out)

    def claims(self):
        return claim_due_enrollments(
            now=self.now,
            batch_size=10,
            ttl_seconds=240,
            enabled_providers=('geny', 'france_galop'),
            enabled_regions=('france',),
            enabled_data_kinds=('race_time', 'racecard', 'result'),
        )

    def check_results(self, out):
        claims = self.claims()
        self.assertEqual(len(claims), 1, out)
        claim = claims[0]
        result = run_multisource_claim(claim=claim, now=self.now, fetcher=self.fetch)
        self.assertTrue(result['processed'], result)
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, 'finished')
        self.assertEqual(self.event.race_datetime, DAY.replace(minute=30))
        rows = list(self.event.results.order_by('finish_position'))
        self.assertEqual([r.horse_number for r in rows], self.numbers)
        self.assertEqual(rows[0].finish_time, self.clock)
        self.assertEqual(rows[0].source_refs['margin_basis'], 'previous_finisher')
        self.assertTrue(self.event.projection_control.current_result_revision_id)
        page = self.client.get('/races/2026/fr-2026-aqps-guilledines/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '已完赛')
        self.assertContains(page, '差距（距前马）')
        self.assertContains(page, '短头差')
        table = BeautifulSoup(page.content, 'html.parser').select('#results tbody tr')
        self.assertEqual([tr.select('td')[1].get_text(strip=True) for tr in table], self.numbers)
        self.assertNotIn('待核实', [tr.select('td')[7].get_text(strip=True) for tr in table])
        self.assertFalse(run_multisource_claim(claim=claim, now=self.now, fetcher=self.fetch)['processed'])
        self.assertEqual(self.event.results.count(), len(rows))

    def test_pmh_directory_and_exact_result(self):
        from stable.services.france_sources import discover_geny_url
        from stable.services.france_browser_transport import browser_document_budget

        course = 'https://www.geny.com/course/1704515-2026-12-13-durtal-prix-des-guilledines/'
        route = next(r for r in self.policy.routes if r.provider == 'geny')

        def fetch(url, **kwargs):
            self.requests.append(url)
            return '' if url == INDEX else f'<a href="{course}arrivee-rapports?orga=PMH">C4</a>'

        url = discover_geny_url(event=self.event, route=route, now=DAY, fetcher=fetch)
        self.assertEqual(url, course + 'partants-pronostics?orga=PMH')
        self.assertEqual(self.requests, [INDEX, INDEX + '/orga/PMH'])
        self.assertEqual(browser_document_budget(url), 2)
        self.assertEqual(browser_document_budget(self.requests[-1]), 2)

    def geny(self, published):
        self.pages.update(
            {
                PMH: f'<a href="{GENY_RESULT}">C4</a>',
                GENY_CARD: geny_page('card'),
                GENY_RESULT: geny_page('result', published),
            }
        )

    def test_geny_primary(self):
        self.prepare()
        self.geny(True)
        self.clock = """3'19"4"""
        out = self.discover()
        self.assertEqual(self.requests, [INDEX, PMH, GENY_CARD, GENY_RESULT])
        self.check_results(out)
        self.assertNotIn(URL, self.requests)

    def test_late_geny_uses_alternate_after_incomplete_claim(self):
        self.geny(False)
        self.prepare()
        out = self.discover()
        self.assertEqual(self.requests, [GENY_CARD, GENY_RESULT, URL])
        (first,) = self.claims()
        result = run_multisource_claim(claim=first, now=self.now, fetcher=self.fetch)
        self.assertEqual(result['reason'], 'result_incomplete')
        self.assertFalse(self.event.results.exists())
        self.now += timedelta(seconds=2)
        self.check_results(out)

    def test_pmu_hit_does_not_read_pmh(self):
        from stable.services.france_sources import discover_geny_url

        self.pages[INDEX] = f'<a href="{COURSE}arrivee-rapports">C4</a>'
        route = next(r for r in self.policy.routes if r.provider == 'geny')
        url = discover_geny_url(event=self.event, route=route, now=DAY, fetcher=self.fetch)
        self.assertEqual(url, COURSE + 'partants-pronostics')
        self.assertEqual(self.requests, [INDEX])

    def test_existing_route_stays_closed(self):
        from stable.services.france_sources import discover_geny_url
        from stable.services.race_data_source_adapters import SourceRoute

        route = next(r for r in self.policy.routes if r.provider == 'geny')
        old = SourceRoute(dict(route.payload, parser_version='france-automation-v1'), route.digest)
        with self.assertRaisesRegex(ValueError, 'not_published'):
            discover_geny_url(event=self.event, route=old, now=DAY, fetcher=self.fetch)
        self.assertEqual(self.requests, [INDEX])

    def test_conflict_does_not_fall_through(self):
        self.prepare()
        self.geny(True)
        self.pages[GENY_RESULT] = self.pages[GENY_RESULT].replace('PMH C4', 'PMH C5')
        self.discover()
        self.assertNotIn(URL, self.requests)
        self.assertFalse(self.claims())

    def test_ambiguous_directory_stops(self):
        self.prepare()
        self.geny(True)
        self.pages[PMH] += self.pages[PMH].replace('1704515', '1704516')
        self.discover()
        self.assertEqual(self.requests, [INDEX, PMH])
        self.assertFalse(self.claims())

    def test_incomplete_or_wrong_official_never_binds(self):
        from stable.services.france_pmh import official_result

        self.prepare()
        self.event.refresh_from_db()
        route = next(r for r in self.policy.routes if r.provider == 'france_galop')
        for old, new in [
            ('6261', '6262'),
            ('4ème', '5ème'),
            ('14h30', '14h31'),
            ('DURTAL', 'NANTES'),
            ('13/12', '14/12'),
            ('NEFERTITI', 'UNRELATED'),
            ('NEFERTITI', 'NEFER-TITI'),
            ('02</td>', '04</td>'),
            ('7 Partants', '8 Partants'),
            ('PMH', 'PMU'),
            ('OFFICIELLE', 'NON ENREGISTREE'),
            ('<td>7</td>', '<td>NP</td>'),
            ('<td>7</td>', '<td>9</td>'),
        ]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                self.pages[URL] = FINAL.replace(old, new)
                official_result(self.event, route, self.now, self.fetch)

    def test_absent_independent_card_never_guesses(self):
        self.card = CARD.replace('7 Partants', '8 Partants')
        self.prepare()
        self.discover()
        self.assertNotIn(URL, self.requests)
        self.assertFalse(self.claims())
        self.event.refresh_from_db()
        self.assertEqual(self.event.race_datetime, DAY.replace(minute=30))

    def test_retry_after_official_pending(self):
        self.prepare()
        self.pages[URL] = CARD
        self.discover()
        self.assertFalse(self.claims())
        self.requests.clear()
        self.discover()
        self.assertFalse(self.requests)
        self.now += timedelta(minutes=20)
        self.pages[URL] = FINAL
        self.check_results(self.discover())

    def test_paired_receipt_margin_is_local_to_public_read(self):
        from stable.services.france_public_fields import paired_arrival_refs
        from stable.services.race_information_display import row_fields

        receipt = dict(
            primary=URL,
            source_key='france_galop',
            manifest_sha256='c5a8b8812e00ddd595b2d0856895fe45c2c5cd8c6d392cb1702b765a3343240b',
            raw_sha256='0fca259b2bf29b794023223f78b8c24792cacf128b14599a806fbf2613729cb5',
            card_sha256='10156859093ef84de446b80e84b9ebf42e778c0c231dab6179e4c1d088f3a7c1',
            field_units={'carried_weight': 'kg'},
        )
        public = paired_arrival_refs(receipt)
        self.assertNotIn('margin', receipt['field_units'])
        self.assertEqual(public['margin_basis'], 'previous_finisher')
        self.assertEqual(row_fields(dict(source_refs=public, margin='CTT'))['margin'].text, '短头差')
        drift = dict(receipt, card_sha256='a' * 64)
        self.assertIs(paired_arrival_refs(drift), drift)

    def test_manual_lock_closes_discovery(self):
        self.prepare()
        self.event.refresh_from_db()
        self.event.manual_lock_flags = {'status': True}
        self.event.save(update_fields=['manual_lock_flags'])
        self.discover()
        self.assertFalse(self.requests)
        self.assertFalse(self.claims())

    def test_exact_edition_agrees_with_official(self):
        from stable.services.france_pmh import official_result
        from stable.services.france_sources import parse_geny_result, document_from_html, name_key

        self.prepare()
        self.event.refresh_from_db()
        route = next(r for r in self.policy.routes if r.provider == 'france_galop')
        official = official_result(self.event, route, self.now, self.fetch)
        geny = parse_geny_result(
            document_from_html(geny_page('result'), GENY_RESULT),
            document_from_html(geny_page('card'), GENY_CARD),
        )

        def rows(value):
            return sorted(
                (
                    r['reported_finish_position'],
                    r['number'],
                    name_key(r['horse_name']),
                    r['status'],
                    r['barrier'],
                    r['carried_weight'],
                )
                for r in value['roster']
            )

        self.assertEqual(rows(geny), rows(official))
        self.assertEqual([row[1] for row in rows(official)], list('2417653'))

    def test_new_card_and_result_cannot_both_drift_from_bound_race(self):
        self.geny(False)
        self.prepare()
        self.now = DAY + timedelta(seconds=30)
        self.discover()
        self.now += timedelta(minutes=35)
        self.geny(True)
        for url in (GENY_CARD, GENY_RESULT):
            self.pages[url] = self.pages[url].replace('PMH C4', 'PMH C5')
        self.discover()
        (claim,) = self.claims()
        result = run_multisource_claim(claim=claim, now=self.now, fetcher=self.fetch)
        self.assertFalse(result['processed'])
        self.assertFalse(self.event.results.exists())

    def test_future_result_time_is_not_accepted(self):
        self.prepare()
        self.geny(True)
        self.pages[GENY_RESULT] = self.pages[GENY_RESULT].replace('14h30', '15h30')
        self.discover()
        self.assertFalse(self.claims())

    def test_unresolved_nonrunner_cannot_win(self):
        self.geny(False)
        self.pages[GENY_CARD] = self.pages[GENY_CARD].replace('M. Protti', 'NP')
        self.prepare()
        self.discover()
        self.assertNotIn(URL, self.requests)
        self.assertFalse(self.event.source_identities.filter(source_key='france_galop').exists())

    def test_provisional_geny_gets_official_alternate(self):
        self.geny(True)
        self.pages[GENY_RESULT] = self.pages[GENY_RESULT].replace('ARRIVÉE DÉFINITIVE', 'ARRIVÉE PROVISOIRE')
        self.prepare()
        out = self.discover()
        self.assertIn(URL, self.requests)
        (first,) = self.claims()
        result = run_multisource_claim(claim=first, now=self.now, fetcher=self.fetch)
        self.assertEqual(result['reason'], 'result_incomplete')
        self.assertFalse(self.event.results.exists())
        self.now += timedelta(seconds=2)
        self.check_results(out)

    def test_formal_card_first_without_preview_candidate(self):
        self.geny(False)
        self.event.race_datetime = DAY.replace(minute=30)
        self.event.save()
        self.discover()
        (first,) = self.claims()
        self.assertTrue(run_multisource_claim(claim=first, now=self.now, fetcher=self.fetch)['processed'])
        self.assertEqual(self.event.runners.count(), 7)
        self.assertFalse(self.event.data_candidates.exists())
        self.now += timedelta(minutes=35)
        out = self.discover()
        self.assertIn(URL, self.requests)
        (claim,) = self.claims()
        self.assertEqual(
            run_multisource_claim(claim=claim, now=self.now, fetcher=self.fetch)['reason'],
            'result_incomplete',
        )
        self.now += timedelta(seconds=2)
        self.check_results(out)

    def test_published_geny_card_keeps_accents_during_fallback(self):
        self.geny(False)
        self.prepare()
        self.now = DAY + timedelta(seconds=30)
        self.discover()
        (first,) = self.claims()
        result = run_multisource_claim(claim=first, now=self.now, fetcher=self.fetch)
        self.assertTrue(result['processed'], result)
        self.assertEqual(self.event.runners.count(), 7)
        self.now = DAY + timedelta(minutes=35)
        out = self.discover()
        (primary,) = self.claims()
        result = run_multisource_claim(claim=primary, now=self.now, fetcher=self.fetch)
        self.assertEqual(result['reason'], 'result_incomplete')
        self.assertFalse(self.event.results.exists())
        self.now += timedelta(seconds=2)
        self.check_results(out)
        self.assertEqual(self.event.results.get(horse_number='5').horse_name, 'Nazaréenne')

    def test_withdrawal_after_binding_blocks_alternate(self):
        self.geny(False)
        self.prepare()
        self.discover()
        self.assertIn(URL, self.requests)
        self.pages[GENY_CARD] = self.pages[GENY_CARD].replace('M. Protti', 'NP')
        (first,) = self.claims()
        result = run_multisource_claim(claim=first, now=self.now, fetcher=self.fetch)
        self.assertEqual(result['reason'], 'geny_pmh_status_conflict')
        self.now += timedelta(seconds=2)
        self.assertFalse(self.claims())
        self.assertFalse(self.event.results.exists())

    def test_pending_result_time_mismatch_blocks_alternate(self):
        self.geny(False)
        self.prepare()
        self.pages[GENY_RESULT] = self.pages[GENY_RESULT].replace('14h30', '15h30')
        self.discover()
        self.assertNotIn(URL, self.requests)
        self.assertFalse(self.claims())
