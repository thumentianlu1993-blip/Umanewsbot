"""复用 checkpoint 保存确定性赛果门禁失败；只跳过同输入的重复 writer。"""
from django.conf import settings
from .race_data_source_adapters import canonical_sha
from .race_data_sync_results import _result_facts
from . import result_runner_identity

DETERMINISTIC_REASONS = frozenset({
    'result_roster_count_mismatch', 'result_runner_identity_duplicate',
    'result_runner_identity_number_conflict', 'result_runner_identity_name_conflict',
    'result_runner_identity_unresolved', 'result_runner_status_unresolved',
})


def context(*, event, source, route, payload, phase, lock_roster=False):
    # 不含网页时钟、原件散列或领取 token；含所有影响身份判断的当前输入。
    runners = event.runners.select_for_update() if lock_roster else event.runners.all()
    roster = list(runners.order_by('id').values(
        'id', 'horse_number', 'horse_name', 'barrier', 'source_refs',
        'manual_lock_flags', 'raw_payload', 'running_status'))
    return canonical_sha({
        'event': [event.pk, str(event.local_date), event.country_region],
        'source': [source.pk, source.external_race_id, source.canonical_url, route.digest, route.parser_version],
        'mapping': source.identity_fields.get('reviewed_runner_crosswalk', {}),
        'version': result_runner_identity.RESULT_PROCESSING_VERSION,
        'reviewed_names': [[list(key), value] for key, value in sorted(result_runner_identity.JRA_REVIEWED_NAMES.items())
            if source.source_key == 'jra' and key[0] == source.external_race_id],
        'roster': roster, 'phase': phase, 'payload': _result_facts(payload),
    })


def previous_failure(*, checkpoints, digest):
    if not settings.RACE_DATA_RESULT_IDENTITY_REPAIR_ENABLED:
        return {}
    for checkpoint in checkpoints:
        diagnostic = checkpoint.failure_diagnostic or {}
        if (checkpoint.data_kind == 'result' and not diagnostic.get('resolved_at')
                and diagnostic.get('result_gate_sha256') == digest
                and diagnostic.get('reason') in DETERMINISTIC_REASONS):
            return diagnostic
    return {}
