"""France Galop PMH。只接受已核赛前名单与同届正式到达表的配对。"""

from collections import Counter
from datetime import datetime, timedelta
import hashlib
import re

from .france_sources import (
    document_from_html,
    parse_france_galop_document,
    text,
    validate_event_identity,
    weight,
    name_key,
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


def card_evidence(doc, payload):
    # 卡表缺损不能阻断独立的赛时更新，也不能用赛果反构名单。
    if payload.get('source_stage') != 'arrival_pending' or not _count(doc):
        return None
    try:
        pairs = [_runner(row) for row in _table(doc, ['N°', 'Cheval', 'Père/Mère'])]
    except (KeyError, ValueError):
        return None
    if len(dict(pairs)) != len(pairs) or len({name_key(name) for _, name in pairs}) != len(pairs):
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


def has_card(event):
    from django.db.models import Q

    return event.data_candidates.filter(
        Q(module='basic', candidate_payload__pmh_roster__isnull=False)
        | Q(module='runners', candidate_payload__pmh_race_number__isnull=False),
        source_name='france_pre_race_v1',
        status='pending',
        fetched_at__lt=event.race_datetime,
    ).exists()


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
    from .race_data_source_adapters import require_sha, load_multisource_policy
    from .race_source_identity import seed_evidence

    candidates = event.data_candidates.filter(
        source_name='france_pre_race_v1',
        status='pending',
        fetched_at__lt=event.race_datetime,
    ).order_by('-fetched_at', '-id')
    candidate = candidates.filter(
        module='basic', source_url=url, candidate_payload__pmh_roster__isnull=False
    ).first()
    if not candidate:
        candidate = candidates.filter(
            module='runners', candidate_payload__pmh_race_number__isnull=False
        ).first()
    if not candidate:
        raise ValueError('coverage_unverified')
    early = candidate.candidate_payload
    evidence = candidate.raw_payload.get('france_pre_race_v1', {})
    if evidence.get('baseline') != baseline(event):
        raise ValueError('fg_pmh_card_identity')
    require_sha(evidence.get('raw_sha256'))
    if candidate.module == 'basic':
        if evidence.get('route_digest') != route.digest or not early.get('pmh_roster'):
            raise ValueError('fg_pmh_card_identity')
        if early.get('source_stage') != 'arrival_pending' or early.get('local_date') != str(event.local_date):
            raise ValueError('fg_pmh_card_identity')
        entries = early['pmh_roster']
    else:
        # Geny 已有编号卡但缺终榜。复用已核验的赛前独立证据，不用终榜自身补缺行。
        policy = load_multisource_policy(now=now)
        geny = next(
            (
                r
                for r in policy.routes
                if r.provider == 'geny'
                and r.parser_version == VERSION
                and r.valid(now)
                and r.digest == evidence.get('route_digest')
            ),
            None,
        )
        if (
            not geny
            or not candidate.source_url.endswith('?orga=PMH')
            or not seed_evidence(event, candidate_id=candidate.pk, route=geny)
        ):
            raise ValueError('fg_pmh_card_identity')
        entries = {str(item['horse_number']): item['horse_name'] for item in early['items']}
    page = fetcher(url, route=route, now=now)
    doc = document_from_html(page, url)
    data = parse_france_galop_document(doc)
    if (
        data.get('source_stage') != 'official_arrival'
        or len(re.findall(r'\bARRIVEE (?:NON ENREGISTREE|OFFICIELLE)\s*:', text(doc['text']))) != 1
    ):
        raise ValueError('result_not_final')
    venue = validate_event_identity(data, event, route)
    if candidate.module == 'basic':
        if any(
            early.get(k) != data.get(k) for k in ('race_number', 'external_race_id', 'venue', 'race_name')
        ):
            raise ValueError('fg_pmh_card_identity')
    elif (
        early['pmh_race_number'] != data['race_number']
        or validate_event_identity(early, event, geny) != venue
    ):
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
    seen = set()
    try:
        for row in _table(doc, ['Place', 'Cheval', 'N°']):
            number, horse = _runner(row)
            if number in seen or name_key(entries.get(number, '')) != name_key(horse) or not name_key(horse):
                raise ValueError('fg_pmh_runner_identity')
            seen.add(number)
            place = text(row['Place'])
            if not re.fullmatch(r'[1-9]\d*', place):
                raise ValueError('fg_pmh_unverified_status')
            rank = int(place)
            if rank != len(roster) + 1 and (not roster or rank != roster[-1]['reported_finish_position']):
                raise ValueError('fg_pmh_rank')
            gap = text(row['Écart au précédent'])
            draw = re.search(r'\(Corde:\s*(\d+)\)$', gap)
            margin = gap[: draw.start()].strip() if draw else gap
            if not text(row['Jockey']) or not text(row['Entraîneur']):
                raise ValueError('fg_pmh_runner')
            roster.append(
                dict(
                    external_runner_id=f'{identity}:{number}',
                    number=number,
                    horse_name=horse,
                    jockey_name=text(row['Jockey']),
                    trainer_name=text(row['Entraîneur']),
                    barrier=str(int(draw[1])) if draw else '',
                    carried_weight=weight(row['Poids']),
                    reported_finish_position=rank,
                    raw_status=place,
                    margin=margin,
                    finish_time='%s:%s.%s' % times[0] if rank == 1 else '',
                    field_provenance=dict(
                        source_url=url, margin_relation='previous_finisher', source_margin=margin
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
            url=candidate.source_url,
            sha256=evidence['raw_sha256'],
            row_count=len(entries),
        ),
    )
