"""以公开赛程为分母的只读四层对账；显式恢复仅调用既有发现登记入口。"""
from collections import Counter
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.utils import timezone
from stable import models
from .race_public_scope import public_race_q
from .race_source_identity import normalize_name, _event_context
from .race_data_sync_admission import binding_admission_reason, validate_multisource_admission
from .race_data_source_adapters import load_multisource_policy
from .race_events import resolve_race_live_public_read
from .us_public_fields import blocking_multisource_manual_locks


def _formal_layers(event, now):
    rows = list(event.results.order_by('finish_position'))
    control = getattr(event, 'projection_control', None)
    revision = control.current_result_revision if control else None
    formal = {'complete': False, 'rows': len(rows), 'revision_id': revision.pk if revision else None}
    public = {'visible': False, 'reason': 'formal_result_missing', 'rows': 0}
    if not rows or not all(r.is_confirmed for r in rows):
        return formal, public
    if not revision:
        formal['reason'] = 'legacy_rows_require_review'
        public['reason'] = 'legacy_rows_require_review'
        return formal, public
    items = list(revision.items.order_by('internal_order'))
    # 不以数量或 result_confirmed_at 单字段当完整性：逐马比对当前正式版本。
    fields = ('horse_number', 'reported_finish_position', 'official_finish_position',
              'finish_time', 'jockey_name', 'trainer_name')
    expected = [tuple(getattr(i, f) for f in fields)+(i.status,) for i in items]
    actual = [tuple(getattr(r, f) for f in fields)+(r.running_status,) for r in rows]
    observation = revision.primary_observation
    facts = observation.normalized_payload.get('participants', []) if observation else []
    names = {str(r.get('external_runner_id')): normalize_name(r.get('horse_name', '')) for r in facts}
    identity_matches = bool(names and len(names) == len(rows) and all(
        normalize_name(r.horse_name) == names.get(r.source_refs.get('external_runner_id')) for r in rows))
    formal['complete'] = bool(identity_matches and event.result_confirmed_at and revision.phase in ('official', 'corrected')
        and items and actual == expected
        and all(r.source_refs.get('revision_id') == revision.pk for r in rows))
    formal['reason'] = '' if formal['complete'] else 'formal_projection_mismatch'
    decision = resolve_race_live_public_read(event_id=event.pk, now=now)
    public.update(visible=bool(formal['complete'] and decision.visible and decision.revision_id == revision.pk),
                  reason=decision.reason, revision_id=decision.revision_id,
                  rows=len(items) if decision.visible else 0)
    return formal, public


def build_result_coverage(*, now, policy=None, event_ids=None):
    if timezone.is_naive(now):
        raise ValueError('now must be timezone-aware')
    policy_error = ''
    if policy is None:
        try:
            policy = load_multisource_policy(now=now)
        except (OSError, ValueError, TypeError):
            policy_error = 'multisource_policy_unavailable'
    elif not policy.valid(now):
        policy_error = 'multisource_policy_expired'
    duplicates = models.RaceEventProductCanonicalLink.objects.filter(is_active=True).values_list('duplicate_event_id', flat=True)
    events = models.RaceEvent.objects.filter(public_race_q(), divisions__isnull=True).exclude(pk__in=duplicates)
    if event_ids is not None:
        events = events.filter(pk__in=event_ids)
    entries = []
    # 全公开分母不依赖 checkpoint/results，不因过去 72 小时或旧来源到期而丢失。
    for event in events.select_related('projection_control__current_result_revision', 'lifecycle_control',
                                       'live_tracking', 'race_data_sync_enrollment').order_by('priority','pk').iterator(chunk_size=200):
        routes = [r for r in policy.routes if r.country_region == event.country_region
            and normalize_name(event.racecourse) in {normalize_name(n) for names in r.venue_aliases.values() for n in names}
            and 'result' in r.capabilities] if policy else []
        authorized = [r for r in routes if r.valid(now) and r.provider in settings.RACE_DATA_SYNC_ENABLED_PROVIDERS
                      and r.region in settings.RACE_DATA_SYNC_ENABLED_REGIONS and 'result' in settings.RACE_DATA_SYNC_ENABLED_DATA_KINDS]
        route_reason = policy_error or ('source_route_unavailable' if not routes else 'source_route_disabled' if not authorized else '')
        enrollment = getattr(event, 'race_data_sync_enrollment', None)
        lifecycle = getattr(event, 'lifecycle_control', None)
        tracking = getattr(event, 'live_tracking', None)
        projection = getattr(event, 'projection_control', None)
        bindings = list(enrollment.source_bindings.filter(state='active').select_related('source_identity__event')) if enrollment else []
        approved_sources = []
        for source in event.source_identities.filter(review_status='approved', terms_status='approved',
                automation_allowed=True, proof_network_allowed=True, valid_until__gt=now):
            route = next((r for r in authorized if (r.provider, r.region, r.identity_namespace) ==
                         (source.source_key, source.region_code, source.identity_namespace)), None)
            evidence = source.identity_fields.get('multisource_v2', {})
            if (route and source.registry_digest == route.digest and route.permits_url(source.canonical_url)
                    and evidence and _event_context(event, evidence, route)
                    and not source.identity_fields.get('identity_invalidated')
                    and not source.identity_fields.get('publication_revoked')):
                approved_sources.append(source.pk)
        valid_bindings = []
        for binding in bindings:
            route = next((r for r in authorized if r.digest == binding.route_digest), None)
            if not binding_admission_reason(binding=binding, route=route, now=now, capability='result'):
                valid_bindings.append(binding)
        checkpoints = list(tracking.provider_checkpoints.filter(data_kind='result')) if tracking else []
        valid_cp = [c for c in checkpoints if any(c.source_key == b.source_identity.source_key
                    and c.registry_digest == b.route_digest and c.contract_digest == b.contract_digest for b in valid_bindings)]
        admission = validate_multisource_admission(event_id=event.pk, now=now, capability='result', policy=policy) if valid_bindings and not policy_error else None
        scheduled = bool(admission and admission.admitted and tracking and tracking.tracking_enabled and valid_cp
                         and any(c.next_poll_at for c in valid_cp))
        formal, public = _formal_layers(event, now)
        failed = any(c.consecutive_failures or c.failure_diagnostic.get('fault') for c in valid_cp)
        layers = dict(identity={'bound':bool(approved_sources), 'sources':approved_sources,
                               'bindings':[b.pk for b in valid_bindings]},
            scheduling={'ready':scheduled, 'lifecycle':bool(lifecycle and lifecycle.mode=='enforce'),
                        'result_checkpoints':len(valid_cp), 'failed':failed,
                        'reason':admission.reason_code if admission else ''}, formal=formal, public=public)
        checkpoint='time_unknown'
        if event.race_datetime:
            elapsed=now-event.race_datetime
            checkpoint=('T+30' if elapsed>=timedelta(minutes=30) else 'T+15' if elapsed>=timedelta(minutes=15)
                        else 'after_start' if elapsed>=timedelta(0) else 'before_start')
        try:
            age=(now.astimezone(ZoneInfo(event.timezone_name)).date()-event.local_date).days if event.local_date else None
        except (ValueError, TypeError, ZoneInfoNotFoundError):
            age=None
        gap, action = 'not_scheduled','discover_approved_result'
        reason=route_reason
        if public['visible']:
            gap,action='complete','none'
        elif formal['rows']:
            gap,action='ingested_not_public','review_publication'
        elif event.status in ('cancelled','postponed'):
            gap,action=event.status,'none'
        elif blocking_multisource_manual_locks(event) or (lifecycle and lifecycle.manual_pause_reason):
            gap,action='manual_pause','none'
        elif projection and projection.write_owner not in ('unmanaged','data_sync'):
            gap,action='owner_conflict','review_authority'
        elif age is None:
            gap,action='schedule_identity_missing','review_schedule'
        elif (event.race_datetime and now < event.race_datetime) or age < 0:
            gap,action='awaiting_start','none'
        elif route_reason:
            gap,action='source_not_authorized','review_source'
        elif age>7:
            gap,action='outside_recovery_window','review_evidence'
        elif scheduled:
            gap,action=('scheduled_failed','existing_retry') if failed else ('scheduled_pending','existing_poll')
        elif enrollment:
            gap,action='scheduling_incomplete','review_controls'
        discovery=(event.source_refs or {}).get('source_discovery_v2', {})
        entries.append(dict(event_id=event.pk, priority=event.priority, local_date=str(event.local_date or ''),
            checkpoint=checkpoint, gap=gap, action=action, reason=reason, layers=layers,
            routes=[r.digest for r in authorized],
            discovery={'next_poll_at':discovery.get('next_poll_at'),
                'outcomes':[{'reason':o.get('reason'), 'provider':o.get('provider')} for o in discovery.get('last_outcomes',[])]},
            time_evidence='scheduled' if event.race_datetime else 'unknown_do_not_infer_start'))
    return dict(as_of=now.isoformat(), total=len(entries), counts=dict(Counter(r['gap'] for r in entries)), entries=entries)


def reconcile_result_coverage(*, now, policy=None, apply=False, fetcher=None, event_ids=None):
    flag='RACE_DATA_RESULT_RECOVERY_ENABLED' if apply else 'RACE_DATA_RESULT_COVERAGE_SHADOW_ENABLED'
    if not getattr(settings,flag,False):
        return {'enabled':False,'reason':'recovery_disabled' if apply else 'shadow_disabled'}
    report=build_result_coverage(now=now,policy=policy,event_ids=event_ids)
    if apply:
        from .race_data_sync_enrollment import discover_multisource_events
        ids=[r['event_id'] for r in report['entries'] if r['action']=='discover_approved_result']
        report['recovery']=discover_multisource_events(now=now,policy=policy,fetcher=fetcher,event_ids=ids)
    return {'enabled':True,'mode':'recovery' if apply else 'shadow',**report}
