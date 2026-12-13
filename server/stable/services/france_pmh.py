"""France Galop PMH。只接受已核赛前名单与同届正式到达表的配对。"""

from collections import Counter
from datetime import datetime, timedelta
import hashlib
import re
import unicodedata

from .france_sources import (
    document_from_html,
    parse_france_galop_document,
    text,
    validate_event_identity,
    weight,
)

VERSION = 'france-pmh-v1'


def enabled(route):
    return (
        route.provider == 'france_galop'
        and route.region == 'france'
        and route.parser_version == VERSION
        and route.source_class == 'official_operator'
        and route.identity_namespace == 'france-galop-pmh-v1'
        and route.capabilities == ['result']
    )


def _count(doc):
    header = text(doc['text'].split('Legal notice', 1)[0])
    counts = re.findall(r'\b(\d+) Partants Définitifs\.', header)
    if not re.search(r'-\s*PMH\s*-', header) or len(counts) != 1:
        return 0
    return int(counts[0])


def _table(doc, prefix):
    tables = [t['rows'] for t in doc['tables'] if t['rows'] and t['rows'][0][:3] == prefix]
    if len(tables) != 1 or not 1 <= _count(doc) == len(tables[0]) - 1 <= 60:
        raise ValueError('roster_incomplete')
    columns, *rows = tables[0]
    if len(set(columns)) != len(columns):
        raise ValueError('fg_pmh_columns')
    for cells in rows:
        if len(cells) != len(columns):
            raise ValueError('fg_pmh_columns')
        yield dict(zip(columns, cells))


def _runner(row):
    horse = re.split(r'\s+[FMH]\.\s*(?:AQ|AQPS|PS)\.\s*\d+\s*a\.', text(row['Cheval']), maxsplit=1)
    number = text(row['N°'])
    if len(horse) != 2 or not horse[0] or not re.fullmatch(r'0*[1-9]\d?', number):
        raise ValueError('fg_pmh_runner')
    return str(int(number)), horse[0]


def _horse_key(name):
    # France Galop 使用大写无重音拼写。保留标点、词界和括号，不采用赛事名的宽松别名规则。
    return ''.join(
        c for c in unicodedata.normalize('NFD', text(name).lower()) if not unicodedata.combining(c)
    )


def card_evidence(doc, payload):
    # 卡表缺损不能阻断独立的赛时更新，也不能用赛果反构名单。
    if payload.get('source_stage') != 'arrival_pending' or not _count(doc):
        return None
    try:
        pairs = [_runner(row) for row in _table(doc, ['N°', 'Cheval', 'Père/Mère'])]
    except (KeyError, ValueError):
        return None
    if len(dict(pairs)) != len(pairs) or len({_horse_key(name) for _, name in pairs}) != len(pairs):
        return None
    return dict(pairs)


def eligible(event, now):
    return (
        event.country_region == 'france'
        and event.race_datetime
        and event.race_datetime <= now < event.race_datetime + timedelta(days=2)
        and event.status in ('scheduled', 'running')
        and not event.result_confirmed_at
        and not event.results.exists()
    )


def check_card(event, card):
    if event.race_datetime and datetime.fromisoformat(card['off_time']) != event.race_datetime:
        raise ValueError('geny_pmh_time')
    if (
        event.source_identities.filter(
            source_key='geny', identity_fields__multisource_v2__meeting_session='PMH'
        )
        .exclude(
            external_race_id=card['external_race_id'],
            identity_fields__multisource_v2__race_number=card['race_number'],
            identity_fields__multisource_v2__off_time=card['off_time'],
        )
        .exists()
    ):
        raise ValueError('geny_pmh_identity')
    for payload in (
        event.data_candidates.filter(source_name='france_pre_race_v1', status='pending')
        .filter(_card_filter())
        .values_list('candidate_payload', flat=True)
    ):
        if (
            payload.get('pmh_race_number', payload.get('race_number')) != card['race_number']
            or payload.get('off_time') != card['off_time']
            or (
                payload.get('pmh_race_number') and payload.get('external_race_id') != card['external_race_id']
            )
        ):
            raise ValueError('geny_pmh_identity')


def _card_filter():
    from django.db.models import Q

    return Q(module='basic', candidate_payload__pmh_roster__isnull=False) | Q(
        module='runners', candidate_payload__pmh_race_number__isnull=False
    )


def _formal_cards(event):
    from stable.models import RaceResultObservation

    return (
        RaceResultObservation.objects.filter(
            source_identity__event=event,
            source_identity__source_key='geny',
            source_identity__review_status='approved',
            source_identity__terms_status='approved',
            source_identity__automation_allowed=True,
            source_identity__identity_fields__multisource_v2__meeting_session='PMH',
            parser_version=VERSION,
            permission_classification='multisource_approved',
            result_phase='racecard',
            observed_at__lt=event.race_datetime,
            field_provenance__source_url__endswith='/partants-pronostics?orga=PMH',
        )
        .select_related('source_identity')
        .order_by('-observed_at', '-pk')
    )


def has_card(event):
    return (
        event.data_candidates.filter(
            _card_filter(),
            source_name='france_pre_race_v1',
            status='pending',
            fetched_at__lt=event.race_datetime,
        ).exists()
        or _formal_cards(event).exists()
    )


def _geny_proof(event, now, candidate, formal):
    from .race_data_source_adapters import load_multisource_policy
    from .race_source_identity import seed_evidence
    from .france_sources import geny_key

    policy = load_multisource_policy(now=now)
    if formal:
        payload = formal.normalized_payload
        bound = formal.source_identity.identity_fields['multisource_v2']
        source_url = formal.field_provenance['source_url']
        digest = formal.field_provenance['registry_digest']
        sha = formal.raw_sha256
        key = geny_key(source_url)
        if (
            key[1] != formal.source_identity.external_race_id
            or key[1] != payload['external_race_id']
            or key[2] != str(event.local_date)
            or payload['off_time'] != bound['off_time']
            or any(row.get('status') != 'declared' for row in payload['participants'])
        ):
            raise ValueError('fg_pmh_card_identity')
        entries = {row['number']: row['horse_name'] for row in payload['participants']}
        early = dict(
            race_number=bound['race_number'], off_time=payload['off_time'], venue_key=payload['course']
        )
    elif candidate:
        data = candidate.candidate_payload
        evidence = candidate.raw_payload['france_pre_race_v1']
        digest, sha, source_url = evidence['route_digest'], evidence['raw_sha256'], candidate.source_url
        if any(item.get('running_status') != 'declared' for item in data['items']):
            raise ValueError('fg_pmh_unverified_status')
        entries = {str(item['horse_number']): item['horse_name'] for item in data['items']}
        early = dict(race_number=data['pmh_race_number'], off_time=data['off_time'])
    else:
        raise ValueError('coverage_unverified')
    geny = next(
        (
            r
            for r in policy.routes
            if r.provider == 'geny'
            and r.parser_version == VERSION
            and r.valid(now)
            and r.digest == digest
            and r.permits_url(source_url)
        ),
        None,
    )
    if not geny or not source_url.endswith('?orga=PMH'):
        raise ValueError('fg_pmh_card_identity')
    if not formal:
        if not seed_evidence(event, candidate_id=candidate.pk, route=geny):
            raise ValueError('fg_pmh_card_identity')
        early['venue_key'] = validate_event_identity(data, event, geny)
    return early, entries, source_url, sha


def official_result(event, route, now, fetcher):
    if not enabled(route) or not route.valid(now) or not eligible(event, now):
        raise ValueError('awaiting_source_window')
    url = (event.source_refs or {}).get('primary')
    if (
        not url
        or not route.permits_url(url)
        or not re.fullmatch(r'https://www\.france-galop\.com/fr/course/detail/\d{4}/[PO]/[A-Za-z0-9=]+', url)
    ):
        raise ValueError('fg_pmh_url')
    from .race_pre_race import baseline
    from .race_data_source_adapters import require_sha

    candidates = event.data_candidates.filter(
        source_name='france_pre_race_v1',
        status='pending',
        fetched_at__lt=event.race_datetime,
    ).order_by('-fetched_at', '-id')
    candidate = candidates.filter(_card_filter()).first()
    formal = _formal_cards(event).first()
    if candidate and candidate.module == 'basic' and not formal:
        early = candidate.candidate_payload
        evidence = candidate.raw_payload.get('france_pre_race_v1', {})
        if (
            evidence.get('baseline') != baseline(event)
            or evidence.get('route_digest') != route.digest
            or candidate.source_url != url
            or not early.get('pmh_roster')
            or early.get('source_stage') != 'arrival_pending'
            or early.get('local_date') != str(event.local_date)
        ):
            raise ValueError('fg_pmh_card_identity')
        entries, card_url, card_sha = early['pmh_roster'], url, evidence.get('raw_sha256')
    else:
        early, entries, card_url, card_sha = _geny_proof(event, now, candidate, formal)
    for prior in candidates.filter(_card_filter()).values_list('candidate_payload', flat=True):
        if (
            prior.get('pmh_race_number', prior.get('race_number')) != early['race_number']
            or prior.get('off_time') != early['off_time']
            or any(item.get('running_status') != 'declared' for item in prior.get('items', []))
        ):
            raise ValueError('fg_pmh_card_identity')
    require_sha(card_sha)
    page = fetcher(url, route=route, now=now)
    doc = document_from_html(page, url)
    data = parse_france_galop_document(doc)
    if (
        data.get('source_stage') != 'official_arrival'
        or len(re.findall(r'\bARRIVEE (?:NON ENREGISTREE|OFFICIELLE)\s*:', text(doc['text']))) != 1
    ):
        raise ValueError('result_not_final')
    venue = validate_event_identity(data, event, route)
    if card_url == url:
        if any(
            early.get(k) != data.get(k) for k in ('race_number', 'external_race_id', 'venue', 'race_name')
        ):
            raise ValueError('fg_pmh_card_identity')
    elif early['race_number'] != data['race_number'] or early['venue_key'] != venue:
        raise ValueError('fg_pmh_card_identity')
    if (
        not data['off_time']
        or early.get('off_time') != data['off_time']
        or datetime.fromisoformat(data['off_time']) != event.race_datetime
    ):
        raise ValueError('fg_pmh_card_identity')
    raw = getattr(page, 'raw_sha256', hashlib.sha256(str(page).encode()).hexdigest())
    identity = f'{data["local_date"]}:{data["external_race_id"]}'
    roster = []
    times = re.findall(r'Temps du 1er\s*:\s*(\d+)\.([0-5]\d)\.(\d\d)\b', text(doc['text']))
    if len(times) != 1 or not any(map(int, times[0])):
        raise ValueError('fg_pmh_time')
    if len({_horse_key(n) for n in entries.values()}) != len(entries):
        raise ValueError('fg_pmh_runner_identity')
    current = {r.horse_number: r for r in event.runners.all()}
    seen = set()
    try:
        for row in _table(doc, ['Place', 'Cheval', 'N°']):
            number, horse = _runner(row)
            if (
                number in seen
                or _horse_key(entries.get(number, '')) != _horse_key(horse)
                or not _horse_key(horse)
            ):
                raise ValueError('fg_pmh_runner_identity')
            seen.add(number)
            existing = current.get(number)
            if existing and (
                _horse_key(existing.horse_name) != _horse_key(horse)
                or (existing.manual_lock_flags and any(existing.manual_lock_flags.values()))
                or (existing.raw_payload or {}).get('substitution')
                or existing.running_status in ('scratched', 'withdrawn', 'non_runner')
            ):
                raise ValueError('fg_pmh_runner_identity')
            place = text(row['Place'])
            if not re.fullmatch(r'[1-9]\d*', place):
                raise ValueError('fg_pmh_unverified_status')
            rank = int(place)
            if rank != len(roster) + 1 and (not roster or rank != roster[-1]['reported_finish_position']):
                raise ValueError('fg_pmh_rank')
            gap = text(row['Écart au précédent'])
            draw = re.search(r'\(Corde:\s*(\d+)\)$', gap)
            margin = gap[: draw.start()].strip() if draw else gap
            if draw and existing and existing.barrier and existing.barrier != str(int(draw[1])):
                raise ValueError('fg_pmh_runner_identity')
            if not text(row['Jockey']) or not text(row['Entraîneur']):
                raise ValueError('fg_pmh_runner')
            roster.append(
                dict(
                    external_runner_id=f'{identity}:{number}',
                    number=number,
                    horse_name=existing.horse_name if existing else horse,
                    jockey_name=text(row['Jockey']),
                    trainer_name=text(row['Entraîneur']),
                    barrier=str(int(draw[1])) if draw else '',
                    carried_weight=weight(row['Poids']),
                    reported_finish_position=rank,
                    raw_status=place,
                    margin=margin,
                    finish_time='%s:%s.%s' % times[0] if rank == 1 else '',
                    field_provenance=dict(
                        source_url=url,
                        margin_relation='previous_finisher',
                        source_margin=margin,
                        official_horse_name=horse,
                    ),
                )
            )
    except KeyError as exc:
        raise ValueError('fg_pmh_columns') from exc
    if seen != set(entries):
        raise ValueError('roster_incomplete')
    counts = Counter(r['reported_finish_position'] for r in roster)
    for r in roster:
        r['status'] = 'dead_heat' if counts[r['reported_finish_position']] > 1 else 'finished'
    return dict(
        provider=route.provider,
        region=route.region,
        parser_version=route.parser_version,
        operator=route.operator,
        identity_namespace=route.identity_namespace,
        timezone='Europe/Paris',
        venue_key=venue,
        canonical_url=url,
        local_date=data['local_date'],
        race_number=data['race_number'],
        meeting_session='',
        external_race_id=identity,
        raw_names=[data['race_name']],
        off_time=data['off_time'],
        raw_sha256=raw,
        fetched_at=(getattr(page, 'observed_at', None) or now).isoformat(),
        result_phase='official',
        roster_complete=True,
        roster=roster,
        roster_evidence=dict(
            kind='independent_card',
            url=card_url,
            sha256=card_sha,
            row_count=len(entries),
        ),
    )
