"""赛程独立分母、分页四层对账，以及默认关闭的有界漏登记恢复。"""
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
import logging
from math import ceil
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, Min, OuterRef, Prefetch, Q, Value
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.functions import Coalesce
from django.utils import timezone

from stable import models
from .race_public_scope import public_race_q
from .race_source_identity import normalize_name, _event_context
from .race_data_sync_admission import binding_admission_reason, validate_multisource_admission
from . import race_data_source_adapters as adapters
from .race_events import resolve_race_live_public_reads
from .us_public_fields import blocking_multisource_manual_locks

CYCLE_BATCH_SIZE = 20
REPORT_PAGE_SIZE = 100
RECOVERABLE_DATA_ERRORS = (ValueError, TypeError, KeyError, AttributeError)
logger = logging.getLogger(__name__)


@dataclass
class CoverageBudget:
    """在可能发生部分成功的调用前计数，错误返回不能重置已用事件预算。"""
    used: int = 0

    @property
    def remaining(self):
        return max(0, CYCLE_BATCH_SIZE - self.used)

    def consume(self):
        if not self.remaining:
            raise ValueError('coverage_budget_exhausted')
        self.used += 1


def coverage_failure(exc, *, now, stage, event_id=None):
    from .race_collection_failures import safe_code
    error = dict(stage=stage, reason=safe_code(str(exc)), error_type=type(exc).__name__, event_id=event_id)
    logger.warning('result_coverage_degraded stage=%s event_id=%s reason=%s error_type=%s',
                   stage, event_id, error['reason'], error['error_type'])
    return dict(status='degraded', error=error, retry_at=(now + timedelta(minutes=10)).isoformat())


def result_recovery_window(now, *, include_before_first=False):
    """只作有界查询召回；最终仍按每场当地日期/时刻验证。"""
    cutoff = now if include_before_first else now - timedelta(minutes=15)
    return (Q(local_date__range=(now.date() - timedelta(days=8), now.date() + timedelta(days=1)))
            & (Q(race_datetime__lte=cutoff) | Q(race_datetime__isnull=True)))


def _calendar():
    duplicates = models.RaceEventProductCanonicalLink.objects.filter(is_active=True).values('duplicate_event_id')
    return models.RaceEvent.objects.filter(public_race_q(), divisions__isnull=True).exclude(pk__in=duplicates)


def _complete_observations(now):
    return models.RaceResultObservation.objects.filter(
        result_phase__in=('official', 'corrected'), error_code='', observed_at__lte=now,
        normalized_payload__completeness__runners='complete',
    )


def _load_page(queryset, now):
    sources = models.RaceResultSourceIdentity.objects.annotate(
        _coverage_has_final=Exists(_complete_observations(now).filter(source_identity_id=OuterRef('pk'))))
    bindings = models.RaceDataSyncSourceBinding.objects.filter(state='active').select_related(
        'source_identity__event', 'enrollment').prefetch_related('source_identity__event__divisions').order_by('pk')
    return list(queryset.select_related(
        'projection_control__current_result_revision__primary_observation',
        'lifecycle_control', 'live_tracking', 'race_data_sync_enrollment',
    ).prefetch_related(
        'divisions',
        Prefetch('source_identities', queryset=sources, to_attr='_coverage_sources'),
        Prefetch('race_data_sync_enrollment__source_bindings', queryset=bindings, to_attr='_coverage_bindings'),
        Prefetch('identity_keys', queryset=models.RaceEventIdentityKey.objects.order_by('namespace', 'key_sha256'), to_attr='_coverage_keys'),
        Prefetch('lifecycle_enforce_memberships', queryset=models.RaceEventLifecycleEnforceMembership.objects.filter(
            state='active', registry__state='active', registry__is_active=True,
            registry__runtime_valid_until__gt=now), to_attr='_coverage_legacy'),
        Prefetch('live_tracking__provider_checkpoints', queryset=models.RaceEventLiveProviderCheckpoint.objects.filter(
            data_kind='result'), to_attr='_coverage_checkpoints'),
        Prefetch('results', queryset=models.RaceEventResult.objects.order_by('finish_position'), to_attr='_coverage_results'),
        Prefetch('projection_control__current_result_revision__items', queryset=models.RaceEventRevisionItem.objects.order_by(
            'internal_order'), to_attr='_coverage_items'),
    ))


def _formal_layers(event, decision):
    rows = event._coverage_results
    control = getattr(event, 'projection_control', None)
    revision = control.current_result_revision if control else None
    formal = {'complete': False, 'rows': len(rows), 'revision_id': revision.pk if revision else None,
              'reason': 'formal_result_missing'}
    public = {'visible': False, 'reason': 'formal_result_missing', 'rows': 0}
    if not rows:
        return formal, public
    if not all(r.is_confirmed for r in rows):
        formal['reason'] = 'unconfirmed_or_partial_rows'
        return formal, public
    if not revision:
        formal['reason'] = public['reason'] = 'legacy_rows_require_review'
        return formal, public
    items = revision._coverage_items
    fields = ('horse_number', 'reported_finish_position', 'official_finish_position',
              'finish_time', 'jockey_name', 'trainer_name')
    expected = [tuple(getattr(i, f) for f in fields) + (i.status,) for i in items]
    actual = [tuple(getattr(r, f) for f in fields) + (r.running_status,) for r in rows]
    observation = revision.primary_observation
    facts = observation.normalized_payload.get('participants', []) if observation else []
    names = {str(r.get('external_runner_id')): normalize_name(r.get('horse_name', '')) for r in facts}
    identity_matches = bool(names and len(names) == len(rows) and all(
        normalize_name(r.horse_name) == names.get(r.source_refs.get('external_runner_id')) for r in rows))
    formal['complete'] = bool(identity_matches and event.result_confirmed_at
        and revision.phase in ('official', 'corrected') and items and actual == expected
        and all(r.source_refs.get('revision_id') == revision.pk for r in rows))
    formal['reason'] = '' if formal['complete'] else 'formal_projection_mismatch'
    if decision:
        public.update(visible=bool(formal['complete'] and decision.visible and decision.revision_id == revision.pk),
                      reason=decision.reason, revision_id=decision.revision_id,
                      rows=len(items) if formal['complete'] and decision.visible else 0)
    return formal, public


def _age(event, now):
    try:
        return (now.astimezone(ZoneInfo(event.timezone_name)).date() - event.local_date).days if event.local_date else None
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        return None


def recovery_schedule_reason(event, now):
    age = _age(event, now)
    if event.status in ('cancelled', 'postponed'):
        return event.status
    if age is None or age < 0 or age > 7:
        return 'outside_recovery_window'
    if event.race_datetime and now < event.race_datetime + timedelta(minutes=15):
        return 'before_first_check'
    return ''


def _triage(checkpoint, gap, checkpoints, discovery):
    if checkpoint != 'T+30':
        return ''
    if gap == 'not_scheduled':
        diagnostics = [d for d in discovery.get('failure_diagnostics', {}).values() if not d.get('resolved_at')]
        categories = {d.get('category') for d in diagnostics}
        if 'permission' in categories:
            return 'review_source_permission'
        if 'identity' in categories or 'parser' in categories:
            return 'review_discovery_identity'
        if 'network' in categories:
            return 'discovery_network_retry'
        if diagnostics and not any(d.get('fault') for d in diagnostics):
            return 'await_official_result'
        return 'registration_missing'
    if gap == 'scheduling_incomplete':
        return 'checkpoint_or_control_missing'
    if gap == 'scheduled_failed':
        categories = {c.failure_diagnostic.get('category') for c in checkpoints}
        if 'permission' in categories:
            return 'review_source_permission'
        if 'identity' in categories or 'parser' in categories:
            return 'review_source_or_identity'
        return 'existing_retry_respect_backoff'
    if gap == 'scheduled_pending':
        return 'await_official_result'
    return gap


def build_result_coverage(*, now, policy=None, event_ids=None, after_id=0, limit=REPORT_PAGE_SIZE):
    if timezone.is_naive(now):
        raise ValueError('now must be timezone-aware')
    if not 1 <= limit <= REPORT_PAGE_SIZE or after_id < 0:
        raise ValueError('coverage_page_invalid')
    policy_error = ''
    if policy is None:
        try:
            policy = adapters.load_multisource_policy(now=now)
        except (OSError, ValueError, TypeError):
            policy_error = 'multisource_policy_unavailable'
    elif not policy.valid(now):
        policy_error = 'multisource_policy_expired'
    calendar = _calendar()
    if event_ids is not None:
        calendar = calendar.filter(pk__in=event_ids)
    total = calendar.count()
    ids = list(calendar.filter(pk__gt=after_id).order_by('pk').values_list('pk', flat=True)[:limit + 1])
    page = _load_page(calendar.filter(pk__in=ids[:limit]).order_by('priority', 'pk'), now)
    # 公共读取复用已有批量入口，避免逐场重复加载发布、策略和控制。
    public_reads = resolve_race_live_public_reads(event_ids=[e.pk for e in page if e._coverage_results], now=now)
    entries = []
    for event in page:
        try:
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
            bindings = enrollment._coverage_bindings if enrollment else []
            approved_sources = []
            for source in event._coverage_sources:
                if not (source.review_status == 'approved' and source.terms_status == 'approved'
                        and source.automation_allowed and source.proof_network_allowed
                        and source.valid_until and source.valid_until > now):
                    continue
                route = next((r for r in authorized if (r.provider, r.region, r.identity_namespace) ==
                             (source.source_key, source.region_code, source.identity_namespace)), None)
                evidence = source.identity_fields.get('multisource_v2', {})
                if (route and source.registry_digest == route.digest and route.permits_url(source.canonical_url)
                        and evidence and _event_context(event, evidence, route)
                        and not source.identity_fields.get('identity_invalidated')
                        and not source.identity_fields.get('publication_revoked')):
                    approved_sources.append(source.pk)
            valid_bindings = [b for b in bindings if not binding_admission_reason(
                binding=b, route=next((r for r in authorized if r.digest == b.route_digest), None), now=now, capability='result')]
            checkpoints = tracking._coverage_checkpoints if tracking else []
            valid_cp = [c for c in checkpoints if any(c.source_key == b.source_identity.source_key
                and c.registry_digest == b.route_digest and c.contract_digest == b.contract_digest for b in valid_bindings)]
            read_state = dict(event=event, lifecycle=lifecycle, projection=projection, enrollment=enrollment,
                legacy_active=bool(event._coverage_legacy), bindings=bindings,
                identity_keys=[dict(namespace=k.namespace, key_sha256=k.key_sha256, key_payload=k.key_payload) for k in event._coverage_keys])
            admission = validate_multisource_admission(event_id=event.pk, now=now, capability='result', policy=policy,
                _read_state=read_state) if valid_bindings and not policy_error else None
            selected_id = enrollment.source_set_manifest.get('selected', {}).get('result') if enrollment else None
            selected = next((b for b in valid_bindings if b.pk == selected_id), None)
            selected_cps = [c for c in valid_cp if selected and c.source_key == selected.source_identity.source_key]
            scheduled = bool(admission and admission.admitted and tracking and tracking.tracking_enabled
                             and tracking.next_poll_at and any(c.next_poll_at for c in selected_cps))
            can_restore = bool(admission and admission.admitted and tracking and tracking.tracking_enabled and selected
                and not tracking.active_attempt_token
                and not any(c.source_key == selected.source_identity.source_key for c in checkpoints)
                and sum(b.source_identity.source_key == selected.source_identity.source_key for b in bindings) == 1)
            if can_restore and not event.race_datetime:
                can_restore = any(s.pk == selected.source_identity_id and s._coverage_has_final for s in event._coverage_sources)
            formal, public = _formal_layers(event, public_reads.get(event.pk))
            failed = any(c.consecutive_failures or c.failure_diagnostic.get('fault') for c in valid_cp)
            layers = dict(identity={'bound': bool(approved_sources), 'sources': approved_sources,
                                   'bindings': [b.pk for b in valid_bindings]},
                scheduling={'ready': scheduled, 'lifecycle': bool(lifecycle and lifecycle.mode == 'enforce'),
                            'result_checkpoints': len(valid_cp), 'failed': failed,
                            'reason': admission.reason_code if admission else '', 'checkpoint_restorable': can_restore},
                formal=formal, public=public)
            checkpoint = 'time_unknown'
            if event.race_datetime:
                elapsed = now - event.race_datetime
                checkpoint = ('T+30' if elapsed >= timedelta(minutes=30) else 'T+15' if elapsed >= timedelta(minutes=15)
                              else 'after_start' if elapsed >= timedelta(0) else 'before_start')
            age = _age(event, now)
            gap, action = 'not_scheduled', 'discover_approved_result'
            if public['visible']:
                gap, action = 'complete', 'none'
            elif formal['complete']:
                gap, action = 'ingested_not_public', 'review_publication'
            elif event.status in ('cancelled', 'postponed'):
                gap, action = event.status, 'none'
            elif blocking_multisource_manual_locks(event) or (lifecycle and lifecycle.manual_pause_reason):
                gap, action = 'manual_pause', 'none'
            elif projection and projection.write_owner not in ('unmanaged', 'data_sync'):
                gap, action = 'owner_conflict', 'review_authority'
            elif age is None:
                gap, action = 'schedule_identity_missing', 'review_schedule'
            elif (event.race_datetime and now < event.race_datetime) or age < 0:
                gap, action = 'awaiting_start', 'none'
            elif event.race_datetime and checkpoint == 'after_start':
                gap, action = 'awaiting_first_check', 'none'
            elif route_reason:
                gap, action = 'source_not_authorized', 'review_source'
            elif age > 7:
                gap, action = 'outside_recovery_window', 'review_evidence'
            elif scheduled:
                gap, action = ('scheduled_failed', 'existing_retry') if failed else ('scheduled_pending', 'existing_poll')
            elif enrollment:
                gap, action = 'scheduling_incomplete', 'restore_missing_checkpoint' if can_restore else 'review_controls'
            elif formal['rows']:
                gap, action = 'formal_incomplete', 'review_result_integrity'
            discovery = (event.source_refs or {}).get('source_discovery_v2', {})
            entries.append(dict(event_id=event.pk, priority=event.priority, local_date=str(event.local_date or ''),
                checkpoint=checkpoint, gap=gap, action=action, reason=route_reason, layers=layers,
                triage=_triage(checkpoint, gap, valid_cp, discovery), routes=[r.digest for r in authorized],
                discovery={'next_poll_at': discovery.get('next_poll_at'),
                    'outcomes': [{'reason': o.get('reason'), 'provider': o.get('provider')} for o in discovery.get('last_outcomes', [])]},
                time_evidence='scheduled' if event.race_datetime else 'unknown_require_final_evidence'))
        except RECOVERABLE_DATA_ERRORS as exc:
            failure = coverage_failure(exc, now=now, stage='report_event', event_id=event.pk)
            entries.append(dict(event_id=event.pk, priority=event.priority, local_date=str(event.local_date or ''),
                checkpoint='time_unknown', gap='coverage_error', action='review_data', triage='review_data',
                layers={}, **failure))
    failures = [r for r in entries if r.get('status') == 'degraded']
    return dict(as_of=now.isoformat(), total=len(entries), denominator_total=total, truncated=len(ids) > limit,
                next_after_id=ids[limit - 1] if len(ids) > limit else None,
                counts=dict(Counter(r['gap'] for r in entries)), entries=entries,
                **(dict(status='degraded', failures=failures, retry_at=(now + timedelta(minutes=10)).isoformat()) if failures else {}))


def restore_missing_result_checkpoint(*, event_id, policy, now):
    """只恢复完整 v2 权限下不存在的 selected result 检查点，不改已存在的退避。"""
    from .race_data_sync_enrollment import _lock_multisource_event
    if not getattr(settings, 'RACE_DATA_RESULT_RECOVERY_ENABLED', False):
        return dict(event_id=event_id, action='unchanged', reason='recovery_disabled')
    with transaction.atomic():
        event, _ = _lock_multisource_event(event_id)
        projection = models.RaceEventProjectionControl.objects.select_for_update().filter(event=event).first()
        tracking = models.RaceEventLiveTracking.objects.select_for_update().filter(event=event).first()
        enrollment = models.RaceDataSyncEnrollment.objects.select_for_update().filter(event=event).first()
        admission = validate_multisource_admission(event_id=event_id, now=now, capability='result', policy=policy, lock=True)
        reason = recovery_schedule_reason(event, now)
        if not admission.admitted or reason or event.result_confirmed_at:
            return dict(event_id=event_id, action='unchanged', reason=admission.reason_code or reason or 'already_confirmed')
        if not projection or not tracking or not tracking.tracking_enabled or tracking.active_attempt_token:
            return dict(event_id=event_id, action='unchanged', reason='tracking_inactive_or_claimed')
        selected = enrollment.source_set_manifest['selected']['result']
        binding = enrollment.source_bindings.select_related('source_identity').get(pk=selected, state='active')
        if enrollment.source_bindings.filter(state='active', source_identity__source_key=admission.source.source_key).count() != 1:
            return dict(event_id=event_id, action='unchanged', reason='provider_namespace_conflict')
        if not event.race_datetime and not _complete_observations(now).filter(source_identity=admission.source).exists():
            return dict(event_id=event_id, action='unchanged', reason='final_evidence_required')
        checkpoint, created = models.RaceEventLiveProviderCheckpoint.objects.get_or_create(
            tracking=tracking, source_key=admission.source.source_key, data_kind='result',
            defaults=dict(next_poll_at=max(now, tracking.next_poll_at or now),
                          contract_digest=binding.contract_digest, registry_digest=binding.route_digest))
        if not created:
            return dict(event_id=event_id, action='unchanged', reason='checkpoint_already_exists')
        tracking.next_poll_at = tracking.provider_checkpoints.aggregate(at=Min('next_poll_at'))['at']
        tracking.lock_version += 1
        tracking.save(update_fields=('next_poll_at', 'lock_version', 'updated_at'))
        return dict(event_id=event_id, action='checkpoint_restored', checkpoint_id=checkpoint.pk,
                    source_set_digest=enrollment.source_set_digest, owner_generation=projection.owner_generation)


def reconcile_result_coverage(*, now, policy=None, apply=False, fetcher=None, event_ids=None,
                              after_id=0, limit=REPORT_PAGE_SIZE, budget=None):
    budget = budget if budget is not None else CoverageBudget()
    flag = 'RACE_DATA_RESULT_RECOVERY_ENABLED' if apply else 'RACE_DATA_RESULT_COVERAGE_SHADOW_ENABLED'
    if not getattr(settings, flag, False):
        return {'enabled': False, 'reason': 'recovery_disabled' if apply else 'shadow_disabled'}
    report = build_result_coverage(now=now, policy=policy, event_ids=event_ids, after_id=after_id, limit=limit)
    if apply:
        from .race_data_sync_enrollment import discover_multisource_events
        if policy is None:
            try:
                policy = adapters.load_multisource_policy(now=now)
            except (OSError, ValueError, TypeError):
                return {'enabled': True, 'mode': 'recovery', **report, 'repairs': [], 'recovery': {'attempted': 0}}
        repair_rows = [r for r in report['entries'] if r['action'] == 'restore_missing_checkpoint'][:budget.remaining]
        report['repairs'] = []
        for row in repair_rows:
            budget.consume()
            try:
                repair = restore_missing_result_checkpoint(event_id=row['event_id'], policy=policy, now=now)
            except RECOVERABLE_DATA_ERRORS as exc:
                repair = dict(event_id=row['event_id'], action='repair_failed',
                    **coverage_failure(exc, now=now, stage='restore_checkpoint', event_id=row['event_id']))
            report['repairs'].append(repair)
        ids = [r['event_id'] for r in report['entries'] if r['action'] == 'discover_approved_result']
        report['recovery'] = discover_multisource_events(now=now, policy=policy, fetcher=fetcher, event_ids=ids,
            result_recovery=True, max_events=budget.remaining, _on_attempt=budget.consume)
        failed = [r for r in report['repairs'] + report['recovery'].get('outcomes', []) if r.get('status') == 'degraded']
        if failed:
            report.update(status='degraded', failures=report.get('failures', []) + failed,
                          retry_at=(now + timedelta(minutes=10)).isoformat())
        report['budget_used'] = budget.used
    return {'enabled': True, 'mode': 'recovery' if apply else 'shadow', **report}


def run_periodic_result_coverage(*, now, policy=None, fetcher=None, budget=None):
    budget = budget if budget is not None else CoverageBudget()
    apply = getattr(settings, 'RACE_DATA_RESULT_RECOVERY_ENABLED', False)
    if not apply and not getattr(settings, 'RACE_DATA_RESULT_COVERAGE_SHADOW_ENABLED', False):
        return {'enabled': False, 'reason': 'coverage_disabled'}
    if apply and not getattr(settings, 'RACE_DATA_SYNC_ENABLED', False):
        return {'enabled': False, 'reason': 'recovery_runtime_disabled'}
    window = _calendar().filter(result_recovery_window(now))
    window_total = window.count()
    if apply:
        # 按未检查/最久未检查轮转，同组优先级排序；受阻赛事也记检查，避免队首饿死后续。
        checked = KeyTextTransform('checked_at', KeyTransform('result_coverage_v1', 'source_refs'))
        ids = list(window.annotate(_checked=Coalesce(checked, Value(''))).order_by(
            '_checked', 'priority', 'pk').values_list('pk', flat=True)[:CYCLE_BATCH_SIZE])
    else:
        # 影子不写游标。按十分钟时槽轮转分页，只读情况下也不永远只看第一页。
        pages = max(1, ceil(window_total / CYCLE_BATCH_SIZE))
        offset = (int(now.timestamp()) // 600 % pages) * CYCLE_BATCH_SIZE
        ids = list(window.order_by('priority', 'pk').values_list('pk', flat=True)[offset:offset + CYCLE_BATCH_SIZE])
    report = reconcile_result_coverage(now=now, policy=policy, apply=apply, fetcher=fetcher, event_ids=ids, budget=budget)
    report.update(window_total=window_total, batch_limit=CYCLE_BATCH_SIZE, cadence_seconds=600)
    if apply:
        for row in report.get('entries', []):
            with transaction.atomic():
                models.RaceEventLifecycleControl.objects.select_for_update().filter(event_id=row['event_id']).first()
                event = models.RaceEvent.objects.select_for_update().get(pk=row['event_id'])
                refs = dict(event.source_refs or {})
                previous = refs.get('result_coverage_v1', {})
                if previous.get('checked_at', '') >= now.isoformat():
                    continue
                refs['result_coverage_v1'] = dict(checked_at=now.isoformat(), checkpoint=row['checkpoint'],
                    first_checked_at=previous.get('first_checked_at', now.isoformat()),
                    gap=row['gap'], action=row['action'], triage=row['triage'],
                    failures=[f.get('error') for f in report.get('failures', []) if f.get('event_id') == event.pk])
                event.source_refs = refs
                event.save(update_fields=('source_refs', 'updated_at'))
    return report
