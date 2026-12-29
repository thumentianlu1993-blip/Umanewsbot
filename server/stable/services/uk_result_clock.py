"""TRA 无显式更正标记。只接受两次独立正式榜证实的全场统一计时修订。"""
from datetime import timedelta
import re

from django.conf import settings

from .uk_public_fields import result_odds, public_refs


def _clock(value, *, detail=False):
    pattern = r'(\d{1,2})m ([0-5]?\d)\.(\d{2})s' if detail else r'(\d{1,2}):([0-5]?\d)\.(\d{2})'
    match = re.fullmatch(pattern, value or '')
    if not match:
        raise ValueError('uk_clock_format')
    minutes, seconds, hundredths = map(int, match.groups())
    return (minutes * 60 + seconds) * 100 + hundredths


def _signature(obs, facts):
    # 只忽略传输信息。保留马匹、赔率、名次、差距、非完赛状态及其原始字段。
    payload = facts(obs.normalized_payload)
    meta = dict(obs.field_provenance['uk_race_metadata'])
    detail = _clock(meta.pop('winning_time_detail'), detail=True)
    meta.pop('source_sha256')
    meta.pop('observed_at')
    times = []
    for row in payload['participants']:
        if row['status'] != 'finished':
            continue
        if row['reported_finish_position'] != len(times) + 1:
            raise ValueError('uk_clock_positions')
        times.append(_clock(row.pop('finish_time')))
    if len(times) < 2 or times[0] != detail or not detail or times != sorted(times):
        raise ValueError('uk_clock_incomplete')
    return (payload, meta, [t - detail for t in times]), detail


def _matches_public(event, current, prior):
    expected = {r['number']: r for r in prior.normalized_payload['participants']}
    projected = list(event.results.select_for_update().order_by('finish_position'))
    if len(projected) != len(expected):
        return False
    for index, row in enumerate(projected, 1):
        r = expected[row.horse_number]
        fields = r['field_provenance']
        if (row.finish_position != index or not row.is_confirmed or row.popularity
                or row.running_status != r['status'] or row.odds_value != result_odds(fields)
                or row.official_finish_position != r['reported_finish_position']
                or any(getattr(row, key) != r[key] for key in (
                    'horse_name', 'jockey_name', 'trainer_name', 'barrier', 'carried_weight',
                    'reported_finish_position', 'finish_time', 'margin'))
                or row.source_refs != dict(public_refs(fields), revision_id=current.pk,
                                           external_runner_id=r['external_runner_id'], source_key='the_racing_api')
                or row.raw_payload != dict(raw_status=r['raw_status'], field_provenance=fields)):
            return False
    return True


def clock_review(*, event, current, prior, candidate, checkpoints, facts, now):
    """返回 (是否为纯计时变化, 佐证 observation)。不把多次消费同一快照当作复核。"""
    from .race_data_source_adapters import aware
    skip = False, None
    if (event.country_region != 'united_kingdom' or not (event.source_refs or {}).get('uk_target_v1')
            or current.phase != 'official' or current.supersedes_id or prior.source_identity_id != candidate.source_identity_id
            or any((event.manual_lock_flags or {}).values())
            or 'uk_basic.metadata' not in settings.RACE_DATA_SYNC_ENABLED_FIELDS
            or event.field_authorities.filter(manual_lock=True).exists()):
        return skip
    checkpoint = next((c for c in checkpoints if c.data_kind == 'result'), None)
    if not checkpoint:
        return skip

    def fetched(obs):
        fields = obs.field_provenance
        if (obs.result_phase != 'official' or obs.parser_version != 'uk-tra-paid-v1'
                or fields['roster_complete'] is not True or fields['registry_digest'] != prior.field_provenance['registry_digest']
                or fields['source_class'] != 'licensed_api'):
            raise ValueError('uk_clock_source')
        return aware(fields['uk_race_metadata']['observed_at'])

    try:
        old, original = _signature(prior, facts)
        new, proposed = _signature(candidate, facts)
        at = fetched(candidate)
        public_meta = event.source_refs['uk_race_metadata']
        if (any(public_meta.get(k) != v for k, v in old[1].items())
                or old != new or original == proposed or not fetched(prior) < at <= now
                or now - at > timedelta(minutes=3) or aware(public_meta['observed_at']) >= at
                or _clock(public_meta['winning_time_detail'], detail=True) != original
                or not _matches_public(event, current, prior)):
            return skip
    except (KeyError, TypeError, ValueError):
        return skip

    # 上一次可能只有冠军明细已改，不能佐证整榜，也不能阻断这一份完整榜。
    try:
        previous = candidate.source_identity.observations.filter(
            pk__lt=candidate.pk, pk__gt=prior.pk, result_phase='official'
        ).order_by('-pk').first()
        if (previous and checkpoint.last_success_at
                and checkpoint.last_attempt_at == checkpoint.last_success_at
                and previous.raw_sha256 == checkpoint.last_observation_hash
                and fetched(prior) < fetched(previous) <= checkpoint.last_success_at < at
                and timedelta(minutes=5) <= at - fetched(previous) <= timedelta(hours=12)
                and _signature(previous, facts) == (new, proposed)):
            return True, previous
    except (KeyError, TypeError, ValueError):
        pass
    return True, None
