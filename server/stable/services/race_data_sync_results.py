from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import re
import json
import unicodedata
from typing import Any

from django.db import transaction
from django.utils import timezone

from stable import models
from stable.services.race_data_sync_control import (
    RaceDataSyncClaim,
    lock_and_validate_race_data_sync_claim_for_apply,
)
from stable.services.race_data_sync_policy import (
    arbitrate_source_value,
    normalize_source_class,
)
from stable.services.race_event_public_cache import invalidate_public_race_cache
from stable.services.japan_public_fields import japan_source, result_popularity, fill_result_time
from stable.services.hkjc_public_fields import hkjc_source, result_odds, UNITS as HKJC_UNITS


from .france_public_fields import france_source, public_refs as france_refs, result_odds as france_odds
from .us_public_fields import us_source, public_refs as us_refs, result_odds as us_odds
from .uk_public_fields import uk_source, public_refs as uk_refs, result_odds as uk_odds

_TERMINAL_RESULT_STATUSES = frozenset(
    {
        models.RaceEventRevisionItemStatus.FINISHED,
        models.RaceEventRevisionItemStatus.DEAD_HEAT,
        models.RaceEventRevisionItemStatus.SCRATCHED,
        models.RaceEventRevisionItemStatus.WITHDRAWN,
        models.RaceEventRevisionItemStatus.NON_RUNNER,
        models.RaceEventRevisionItemStatus.DISQUALIFIED,
        models.RaceEventRevisionItemStatus.DID_NOT_FINISH,
        models.RaceEventRevisionItemStatus.PULLED_UP,
        models.RaceEventRevisionItemStatus.UNSEATED_RIDER,
        models.RaceEventRevisionItemStatus.FELL,
        models.RaceEventRevisionItemStatus.REFUSED,
    }
)
_RANKED_RESULT_STATUSES = frozenset(
    {
        models.RaceEventRevisionItemStatus.FINISHED,
        models.RaceEventRevisionItemStatus.DEAD_HEAT,
    }
)


@dataclass(frozen=True)
class DataSyncResultApplyDecision:
    action: str
    reason_code: str = ""
    revision_id: int | None = None
    projected: bool = False


def _apply_france_basic(event, source, observation, source_class, now):
    from .france_basic_fields import apply_basic_locked, ALLOWED_FIELDS
    from .race_data_sync_pipeline import RaceDataSyncFlags, _audit_defaults
    flags = RaceDataSyncFlags.from_settings()
    return apply_basic_locked(event=event, basic=observation.field_provenance['france_basic_v1'], source=source,
        source_class=source_class, admitted_fields={f for f in ALLOWED_FIELDS
            if flags.allows(provider=source.source_key,region=source.region_code,field_name=f)},
        audit=_audit_defaults(observation=observation,task_id='france_result_basic',run_id=''),now=now)


def _canonical_sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _result_facts(value):
    """传输审计元数据不属于赛果内容；旧 revision 也用同一规则比较。"""
    if isinstance(value, dict):
        return {key: _result_facts(item) for key, item in value.items() if key not in {
            "raw_sha256", "observed_at", "fetched_at", "source_updated_at", "odds_observed_at",
            "source_url", "multisource_source_set_digest", "france_basic_sha256",
        }}
    if isinstance(value, (list, tuple)):
        return [_result_facts(item) for item in value]
    return value


def _enriches_equibase_rows(previous, candidate):
    """仅允许同名单、同名次和状态下补充原先为空的公开字段。"""
    from .us_flat_results import same_horse_name

    old = {r["number"]: r for r in previous}
    if len(old) != len(previous) or set(old) != {r["number"] for r in candidate} or len(old) != len(candidate):
        return False
    added = False
    for row in candidate:
        before = old[row["number"]]
        if (not same_horse_name(row["horse_name"], before["horse_name"])
                or row["reported_finish_position"] != before["reported_finish_position"]
                or row["status"] != before["status"] and (before["status"], row["status"]) != ("did_not_finish", "pulled_up")):
            return False
        added |= row["status"] != before["status"]
        for field in ("finish_time", "margin", "barrier", "carried_weight", "jockey_name", "trainer_name"):
            if before[field] and row[field] != before[field]:
                return False
            added |= bool(row[field] and not before[field])
    return added


def _only_missing_time_added(previous, candidate):
    old, new = _result_facts(previous), _result_facts(candidate)
    old_rows, new_rows = old.get("participants", []), new.get("participants", [])
    if len(old_rows) != len(new_rows):
        return False
    filled = False
    for before, after in zip(old_rows, new_rows):
        if not before.get("finish_time") and after.get("finish_time"):
            filled = True
            if "finish_time" in before:
                after["finish_time"] = before["finish_time"]
            else:
                after.pop("finish_time")
    return filled and old == new


def _advance_from_winner(*, event, lifecycle, observation, source_class, rows, now):
    """调用方已持有 claim/赛事锁并验证来源和生命周期权限，仅推进状态。"""
    if event.status not in (models.RaceEventStatus.SCHEDULED, models.RaceEventStatus.RUNNING):
        return False
    if any((event.manual_lock_flags or {}).get(key) for key in ("status", "result", "results")):
        return False
    if not any(row["reported_finish_position"] == 1 and row["status"] in _RANKED_RESULT_STATUSES for row in rows):
        return False
    source = observation.source_identity
    before = event.status
    event.status = models.RaceEventStatus.FINISHED
    event.save(update_fields=("status", "updated_at"))
    models.RaceEventLifecycleTransition.objects.get_or_create(
        dedupe_key=f"data-sync-winner:{event.pk}:{observation.pk}",
        defaults=dict(event=event, from_status=before, to_status=event.status,
            reason_code="data_sync_winner_observed", effective_at=now,
            source_authority=source_class, source_key=source.source_key,
            source_url=source.canonical_url, trigger_task="sync_race_event_provider_task",
            schedule_generation=lifecycle.schedule_generation if lifecycle else 0,
            record_kind=models.RaceEventLifecycleTransitionKind.APPLIED,
            metadata={"observation_id": observation.pk, "complete_result_confirmed": False}),
    )
    # 保留原 claim 和取数检查点，完赛后继续补齐完整正式赛果。
    invalidate_public_race_cache()
    return True


def _normalize_result_rows(payload: object, *, complete_order=True) -> tuple[dict[str, Any], ...]:
    if not isinstance(payload, dict) or set(payload) - {'france_basic_sha256'} != {
        "external_race_id",
        "off_time",
        "region",
        "course",
        "race_name",
        "race_status",
        "participants",
    }:
        raise ValueError("result payload schema is invalid")
    if 'france_basic_sha256' in payload:
        import re
        if payload.get('region')!='france' or not re.fullmatch('[a-f0-9]{64}',str(payload['france_basic_sha256'])):
            raise ValueError('france_basic_contract')
    participants = payload.get("participants")
    if not isinstance(participants, (list, tuple)) or not 1 <= len(participants) <= 100:
        raise ValueError("result participants are invalid")
    normalized: list[dict[str, Any]] = []
    seen_runner_ids: set[str] = set()
    ranked_positions: list[int] = []
    for source_order, raw in enumerate(participants, start=1):
        if not isinstance(raw, dict):
            raise ValueError("result participant is invalid")
        external_runner_id = str(raw.get("external_runner_id") or "").strip()
        horse_name = str(raw.get("horse_name") or "").strip()
        if (
            not external_runner_id
            or len(external_runner_id) > 128
            or external_runner_id in seen_runner_ids
            or not horse_name
            or len(horse_name) > 255
        ):
            raise ValueError("result participant identity is invalid")
        seen_runner_ids.add(external_runner_id)
        reported_position = raw.get("reported_finish_position")
        if reported_position is not None:
            if (
                isinstance(reported_position, bool)
                or not isinstance(reported_position, int)
                or not 1 <= reported_position <= 100
            ):
                raise ValueError("reported finish position is invalid")
        status = str(raw.get("status") or "").strip()
        if status not in models.RaceEventRevisionItemStatus.values:
            raise ValueError("result participant status is invalid")
        if (status in _RANKED_RESULT_STATUSES) != (reported_position is not None):
            raise ValueError("result position and status are inconsistent")
        if reported_position is not None:
            ranked_positions.append(reported_position)
        normalized.append(
            {
                "source_order": source_order,
                "external_runner_id": external_runner_id,
                "horse_name": horse_name,
                "reported_finish_position": reported_position,
                "status": status,
                "raw_status": str(raw.get("raw_status") or "")[:64],
                "finish_time": str(raw.get("finish_time") or "")[:64],
                "margin": str(raw.get("margin") or "")[:64],
                "number": str(raw.get("number") or "")[:32],
                "barrier": str(raw.get("barrier") or "")[:32],
                "jockey_name": str(raw.get("jockey_name") or "")[:255],
                "trainer_name": str(raw.get("trainer_name") or "")[:255],
                "carried_weight": str(raw.get("carried_weight") or "")[:64],
                "field_provenance": (
                    raw.get("field_provenance")
                    if isinstance(raw.get("field_provenance"), dict)
                    else {}
                ),
            }
        )
    if not ranked_positions:
        raise ValueError("result has no positive finish position")
    counts: dict[int, int] = {}
    for position in ranked_positions:
        counts[position] = counts.get(position, 0) + 1
    ranked_count = 0
    for position, count in sorted(counts.items()):
        if complete_order and position != ranked_count + 1:
            raise ValueError("result finish order is not a legal competition ranking")
        ranked_count += count
    for row in normalized:
        position = row["reported_finish_position"]
        if position is None:
            continue
        expected_status = (
            models.RaceEventRevisionItemStatus.DEAD_HEAT
            if counts[position] > 1
            else models.RaceEventRevisionItemStatus.FINISHED
        )
        if row["status"] != expected_status:
            raise ValueError("result dead-heat status is inconsistent")
    return tuple(normalized)


def _source_runner_id(
    *, runner: models.RaceEventRunner, source: models.RaceResultSourceIdentity
) -> str:
    refs = runner.source_refs if isinstance(runner.source_refs, dict) else {}
    direct = str(refs.get(source.source_key) or "").strip()
    if direct:
        return direct
    if refs.get("source_key") == source.source_key:
        return str(refs.get("external_runner_id") or "").strip()
    return ""


def _identity_text(value: object) -> str:
    return " ".join(
        unicodedata.normalize("NFKC", str(value or "")).split()
    ).casefold()


def _crosswalk_names_match(crosswalk, *, runner, external_runner_id, horse_name):
    # 法国显式交接只确认当时的两种名称写法，不永久授权同号换马。
    if crosswalk.get("scope") != "france_legacy_handoff":
        return True
    verified = crosswalk.get("verified_names")
    if not isinstance(verified, dict):
        return False
    names = verified.get(external_runner_id)
    if not isinstance(names, list) or len(names) != 2 or not all(isinstance(n, str) and n.strip() for n in names):
        return False
    allowed = {_identity_text(name) for name in names}
    return _identity_text(runner.horse_name) in allowed and _identity_text(horse_name) in allowed


def runner_slot_identity_matches(*, event, source, runner, external_runner_id, horse_name):
    """马号只表示槽位；换名必须有该场已核验的 runner 映射。"""
    if not external_runner_id.startswith("number:"):
        return True
    if _identity_text(runner.horse_name) == _identity_text(horse_name):
        return True
    crosswalk = source.identity_fields.get("reviewed_runner_crosswalk", {})
    return bool(
        isinstance(crosswalk, dict)
        and crosswalk.get("event_id") == event.pk
        and isinstance(crosswalk.get("evidence_sha256"), str)
        and re.fullmatch("[0-9a-f]{64}", crosswalk["evidence_sha256"])
        and isinstance(crosswalk.get("runners"), dict)
        and crosswalk["runners"].get(external_runner_id) == runner.pk
        and _crosswalk_names_match(crosswalk, runner=runner,
                                  external_runner_id=external_runner_id, horse_name=horse_name)
    )


def _result_roster_mapping(
    *,
    event: models.RaceEvent,
    source: models.RaceResultSourceIdentity,
    rows: tuple[dict[str, Any], ...],
    allow_event_slots: bool = False,
) -> tuple[tuple[dict[str, Any], models.RaceEventRunner], ...] | None:
    runners = list(
        models.RaceEventRunner.objects.select_for_update()
        .filter(event=event)
        .order_by("id")
    )
    if not runners or len(runners) != len(rows) or any(
        row["status"] not in _TERMINAL_RESULT_STATUSES for row in rows
    ):
        return None
    # 跨语种仅使用该来源已核验的 event-local crosswalk；马号/枠号自身不证明同一匹马。
    crosswalk = source.identity_fields.get("reviewed_runner_crosswalk", {})
    crosswalk_valid = (
        isinstance(crosswalk, dict)
        and crosswalk.get("event_id") == event.pk
        and isinstance(crosswalk.get("evidence_sha256"), str)
        and re.fullmatch("[0-9a-f]{64}", crosswalk["evidence_sha256"])
        and isinstance(crosswalk.get("runners"), dict)
    )
    direct: dict[str, models.RaceEventRunner] = {}
    for runner in runners:
        external_runner_id = _source_runner_id(runner=runner, source=source)
        if not external_runner_id:
            continue
        if external_runner_id in direct:
            return None
        direct[external_runner_id] = runner
    assigned: set[int] = set()
    mapping: list[tuple[dict[str, Any], models.RaceEventRunner]] = []
    for row in rows:
        runner = direct.get(row["external_runner_id"])
        if (
            runner is not None
            and not runner_slot_identity_matches(
                event=event, source=source, runner=runner,
                external_runner_id=row["external_runner_id"], horse_name=row["horse_name"],
            )
        ):
            return None
        if runner is None:
            number = str(row.get("number") or "").strip()
            name = _identity_text(row.get("horse_name"))
            if not number or not name:
                return None
            candidates = [
                candidate
                for candidate in runners
                if candidate.pk not in assigned
                and not _source_runner_id(runner=candidate, source=source)
                and str(candidate.horse_number or "").strip() == number
                and (
                    _identity_text(candidate.horse_name) == name
                    or (
                        allow_event_slots
                        and crosswalk_valid
                        and crosswalk["runners"].get(row["external_runner_id"])
                        == candidate.pk
                        and _crosswalk_names_match(crosswalk, runner=candidate,
                                                  external_runner_id=row["external_runner_id"], horse_name=row["horse_name"])
                        and not any((candidate.manual_lock_flags or {}).values())
                        and not candidate.raw_payload.get("substitution")
                        and not row["field_provenance"].get("substitution")
                        and (
                            not candidate.barrier
                            or not row["barrier"]
                            or candidate.barrier == row["barrier"]
                        )
                        and (
                            candidate.running_status
                            not in ("scratched", "withdrawn", "non_runner")
                            or row["status"] in ("scratched", "withdrawn", "non_runner")
                        )
                    )
                )
            ]
            if len(candidates) != 1:
                return None
            runner = candidates[0]
        if runner.pk in assigned:
            return None
        assigned.add(runner.pk)
        mapping.append((row, runner))
    if len(assigned) != len(runners):
        return None
    return tuple(mapping)


def apply_data_sync_result_observation(
    *,
    observation_id: int,
    expected_event_id: int,
    now: datetime,
    project_current: bool,
    correction_apply_enabled: bool,
    claim_guard: RaceDataSyncClaim | None = None,
) -> DataSyncResultApplyDecision:
    if timezone.is_naive(now):
        raise ValueError("now must be timezone-aware")
    is_multisource = models.RaceDataSyncEnrollment.objects.filter(
        event_id=expected_event_id, authority_version=2
    ).exists()
    if is_multisource and claim_guard is None:
        return DataSyncResultApplyDecision("rejected", "multisource_claim_required")
    with transaction.atomic():
        from stable.services.race_event_lifecycle_enforce import (
            lock_current_runtime_registry_membership,
            validate_registry_membership_snapshot,
        )

        membership_validation = None
        data_sync_admission = None
        if project_current:
            # Global lock graph: registry barrier/membership -> lifecycle -> event.
            has_legacy_membership = (
                models.RaceEventLifecycleEnforceMembership.objects.filter(
                    event_id=expected_event_id,
                    state="active",
                    registry__state="active",
                    registry__is_active=True,
                    registry__runtime_valid_until__gt=now,
                ).exists()
            )
            has_data_sync_authority = models.RaceEventLifecycleControl.objects.filter(
                event_id=expected_event_id,
                manifest_data__has_key="race_data_sync",
            ).exists()
            if has_legacy_membership and has_data_sync_authority:
                current_status = (
                    models.RaceEvent.objects.filter(pk=expected_event_id)
                    .values_list("status", flat=True)
                    .first()
                )
                if current_status not in {
                    models.RaceEventStatus.FINISHED,
                    models.RaceEventStatus.CANCELLED,
                }:
                    return DataSyncResultApplyDecision(
                        "rejected", "lifecycle_authority_conflict"
                    )
            if has_legacy_membership:
                membership_validation = lock_current_runtime_registry_membership(
                    event_id=expected_event_id,
                    now=now,
                )
            else:
                from stable.services.race_data_sync_admission import (
                    validate_data_sync_lifecycle_admission,
                )

                data_sync_admission = validate_data_sync_lifecycle_admission(
                    event_id=expected_event_id,
                    now=now,
                    lock=True,
                )
        lifecycle = (
            models.RaceEventLifecycleControl.objects.select_for_update()
            .filter(event_id=expected_event_id)
            .first()
        )
        locked_claim = None
        if claim_guard is not None:
            claim_decision, locked_claim = (
                lock_and_validate_race_data_sync_claim_for_apply(
                    claim=claim_guard,
                    now=timezone.now(),
                    required_data_kinds=(models.RaceDataSyncDataKind.RESULT,),
                )
            )
            if locked_claim is None:
                return DataSyncResultApplyDecision(
                    "rejected", claim_decision.reason_code
                )
            if locked_claim.event.pk != expected_event_id:
                return DataSyncResultApplyDecision(
                    "rejected", "event_identity_mismatch"
                )
        observation = (
            models.RaceResultObservation.objects.select_for_update()
            .select_related("source_identity")
            .filter(pk=observation_id)
            .first()
        )
        if observation is None:
            return DataSyncResultApplyDecision("rejected", "observation_missing")
        source = observation.source_identity
        if source.event_id != expected_event_id:
            return DataSyncResultApplyDecision("rejected", "event_identity_mismatch")
        if observation.result_phase not in {
            models.RaceResultPhase.OFFICIAL,
            models.RaceResultPhase.CORRECTED,
            models.RaceResultPhase.PROVISIONAL,
        }:
            return DataSyncResultApplyDecision("rejected", "result_phase_invalid")
        if (
            source.review_status != models.RaceLiveReviewStatus.APPROVED
            or source.automation_allowed is not True
        ):
            return DataSyncResultApplyDecision("rejected", "source_not_admitted")
        provenance = (
            observation.field_provenance
            if isinstance(observation.field_provenance, dict)
            else {}
        )
        candidate_source_class = normalize_source_class(
            provenance.get("source_class")
        )
        from stable.services.race_data_sync_pipeline import (
            build_race_data_provider_roster,
        )

        roster = build_race_data_provider_roster(configuration_only=True)
        roster_entry = next(
            (
                entry
                for entry in roster.entries
                if entry.provider == source.source_key
                and source.region_code in entry.regions
                and source.identity_namespace in entry.identity_namespaces
                and models.RaceDataSyncDataKind.RESULT in entry.data_kinds
            ),
            None,
        )
        binding = None
        if is_multisource:
            from stable.services.race_data_source_adapters import (
                claim_binding,
                binding_roster,
                publication_authority,
            )

            try:
                binding, route = claim_binding(claim_guard, now=now)
                if binding.source_identity_id != source.pk:
                    return DataSyncResultApplyDecision(
                        "rejected", "claim_source_mismatch"
                    )
                roster, roster_entry = binding_roster(binding=binding, route=route)
            except (ValueError, TypeError):
                return DataSyncResultApplyDecision("rejected", "binding_route_missing")
            if provenance.get("multisource_authority") != publication_authority(
                binding=binding, enrollment=locked_claim.enrollment
            ):
                return DataSyncResultApplyDecision(
                    "rejected", "publication_authority_drift"
                )
        if (
            provenance.get("provider") != source.source_key
            or not candidate_source_class
            or provenance.get("automation_allowed") is not True
            or roster_entry is None
            or candidate_source_class != roster_entry.source_class
            or source.terms_status != models.RaceSourceTermsStatus.APPROVED
            or source.valid_until is None
            or source.valid_until <= now
            or (not is_multisource and source.registry_digest != roster.registry_digest)
            or provenance.get("region") != source.region_code
            or provenance.get("registry_digest") != roster.registry_digest
            or provenance.get("contract_version") != roster_entry.contract_version
            or provenance.get("contract_digest") != roster_entry.contract_digest
        ):
            return DataSyncResultApplyDecision("rejected", "source_contract_mismatch")
        try:
            rows = _normalize_result_rows(observation.normalized_payload, complete_order=False)
        except (TypeError, ValueError):
            return DataSyncResultApplyDecision("rejected", "result_payload_incomplete")
        ordered_rows = tuple(
            sorted(
                rows,
                key=lambda row: (
                    row["reported_finish_position"] is None,
                    row["reported_finish_position"] or 101,
                    row["source_order"],
                ),
            )
        )

        event = (
            locked_claim.event
            if locked_claim is not None
            else models.RaceEvent.objects.select_for_update()
            .filter(pk=expected_event_id)
            .first()
        )
        control = (
            locked_claim.control
            if locked_claim is not None
            else models.RaceEventProjectionControl.objects.select_for_update()
            .filter(event_id=expected_event_id)
            .first()
        )
        if event is None or control is None:
            return DataSyncResultApplyDecision("rejected", "projection_subject_missing")
        if provenance.get('result_source') == 'equibase' and (
            event.status in {'cancelled', 'postponed'} or event.result_confirmed_at or event.results.exists()
            or control.current_result_revision_id
        ):
            return DataSyncResultApplyDecision("rejected", "equibase_no_longer_due")
        if 'france_basic_sha256' in observation.normalized_payload or 'france_basic_v1' in provenance:
            from .france_basic_fields import validate_basic
            try:
                validate_basic(provenance.get('france_basic_v1'), sha=observation.normalized_payload.get('france_basic_sha256'),
                    provider=source.source_key, region=source.region_code, external_id=source.external_race_id, event=event)
            except (ValueError, TypeError, KeyError, AttributeError):
                return DataSyncResultApplyDecision('rejected', 'france_basic_contract')
        if control.write_owner != models.RaceEventProjectionWriteOwner.DATA_SYNC:
            return DataSyncResultApplyDecision("rejected", "writer_owner_conflict")
        lifecycle_trusted = False
        lifecycle_reason = "registry_membership_missing"
        if membership_validation is not None:
            lifecycle_reason = membership_validation.reason_code
            if membership_validation.valid:
                lifecycle_snapshot = validate_registry_membership_snapshot(
                    membership=membership_validation.membership,
                    event=event,
                    control=lifecycle,
                    now=now,
                )
                lifecycle_trusted = lifecycle_snapshot.valid
                lifecycle_reason = lifecycle_snapshot.reason_code
        elif data_sync_admission is not None:
            lifecycle_trusted = data_sync_admission.admitted
            lifecycle_reason = data_sync_admission.reason_code
        if event.status in (models.RaceEventStatus.CANCELLED, models.RaceEventStatus.POSTPONED):
            return DataSyncResultApplyDecision("rejected", "event_not_running")
        if (observation.normalized_payload["external_race_id"] != source.external_race_id
                or observation.normalized_payload["region"] != source.region_code):
            return DataSyncResultApplyDecision("rejected", "event_identity_mismatch")
        granted_identity_id = models.RaceDataSyncEnrollment.objects.filter(
            event_id=expected_event_id,
            state=models.RaceDataSyncEnrollmentState.ENROLLED,
        ).values_list("source_identity_id", flat=True).first()
        winner_source_granted = is_multisource or granted_identity_id in (None, source.pk)
        if project_current and lifecycle_trusted and winner_source_granted:
            _advance_from_winner(event=event, lifecycle=lifecycle, observation=observation,
                source_class=candidate_source_class, rows=rows, now=now)
        try:
            _normalize_result_rows(observation.normalized_payload)
        except (TypeError, ValueError):
            return DataSyncResultApplyDecision("rejected", "result_payload_incomplete")
        race_status = str(
            observation.normalized_payload.get("race_status") or ""
        ).strip().casefold()
        terminal_marker = race_status in {
            value.casefold() for value in roster_entry.terminal_markers
        } or bool(
            observation.result_phase == models.RaceResultPhase.CORRECTED
            and provenance.get("correction_marker") is True
        )
        terminal_phase = observation.result_phase in {
            models.RaceResultPhase.OFFICIAL,
            models.RaceResultPhase.CORRECTED,
        }
        if terminal_phase and not terminal_marker:
            return DataSyncResultApplyDecision("rejected", "terminal_marker_missing")
        # 已发布 Equibase 的同场主源补全仍遵守已有冠军用时和参赛身份。
        current_revision = control.current_result_revision
        prior = current_revision.primary_observation if current_revision else None
        from .us_basic_fields import winning_times_conflict
        from .us_flat_results import same_horse_name
        new_time = (provenance.get("us_race_metadata") or {}).get("winning_time")
        previous_meta = (event.source_refs or {}).get("us_race_metadata") or {}
        if (provenance.get("result_source") == "equibase" and previous_meta.get("external_race_id") == source.external_race_id
                and winning_times_conflict(previous_meta.get("winning_time"), new_time)):
            return DataSyncResultApplyDecision("rejected", "us_winning_time_conflict")
        if (us_source(source) and (provenance.get("roster_evidence") or {}).get("timing_conflict")
                and not new_time and (previous_meta.get("winning_time") or
                    (prior and (prior.field_provenance.get("us_race_metadata") or {}).get("winning_time")))):
            return DataSyncResultApplyDecision("rejected", "us_winning_time_conflict")
        changed_winning_time = False
        if prior and us_source(source) and prior.source_identity_id == source.pk and not provenance.get("result_source"):
            if prior.field_provenance.get("result_source") == "equibase":
                chart = prior
            else:
                revision = models.RaceEventRevision.objects.filter(event=event, kind="result",
                    primary_observation__source_identity=source, primary_observation__field_provenance__result_source="equibase"
                ).select_related("primary_observation").order_by("-revision_no").first()
                chart = revision.primary_observation if revision else None
            if chart:
                published_time = previous_meta.get("winning_time") if previous_meta.get("external_race_id") == source.external_race_id else None
                old_time = (prior.field_provenance.get("us_race_metadata") or {}).get("winning_time")
                changed_winning_time = any(winning_times_conflict(t, new_time) for t in (published_time, old_time))
                marked = observation.result_phase == "corrected" and provenance.get("correction_marker")
                if changed_winning_time and not marked:
                    return DataSyncResultApplyDecision("rejected", "us_winning_time_conflict")
                if changed_winning_time and not correction_apply_enabled:
                    return DataSyncResultApplyDecision("rejected", "correction_apply_disabled")
                if not marked and (prior.pk == chart.pk or observation.raw_sha256 == prior.raw_sha256):
                    previous_rows = {(r["external_runner_id"], r["number"]): r for r in chart.normalized_payload["participants"]}
                    for row in rows:
                        matched = previous_rows.get((row["external_runner_id"], row["number"]))
                        if not matched:
                            continue
                        chart_name = matched.get("field_provenance", {}).get("chart_horse_name", matched["horse_name"])
                        if (same_horse_name(matched["horse_name"], row["horse_name"])
                                and not same_horse_name(chart_name, row["horse_name"])):
                            return DataSyncResultApplyDecision("rejected", "result_roster_incomplete")
                        if same_horse_name(matched["horse_name"], row["horse_name"]):
                            row["horse_name"] = matched["horse_name"]
                            if matched["status"] == "pulled_up" and row["status"] == "did_not_finish":
                                row["status"] = "pulled_up"
        roster_mapping = None
        participants_by_external_id: dict[
            str, models.RaceEventParticipant | None
        ] = {}
        if terminal_phase:
            roster_mapping = _result_roster_mapping(
                event=event,
                source=source,
                rows=rows,
                allow_event_slots=is_multisource
                and provenance.get("roster_complete") is True,
            )
            if roster_mapping is None and is_multisource and not event.runners.exists():
                if (
                    provenance.get("roster_complete") is True
                    and len({r["number"] for r in rows if r["number"]}) == sum(bool(r["number"]) for r in rows)
                    and all(
                        r["status"] in _TERMINAL_RESULT_STATUSES and (
                            bool(r["number"]) or (
                                source.source_key == "us_racing" and source.region_code == "united_states"
                                and r["status"] == "scratched" and r["external_runner_id"].startswith("withdrawn:")
                                and r["field_provenance"].get("number_availability") == "withdrawn_before_final_overnight"
                            )
                        ) for r in rows
                    )
                ):
                    roster_mapping = tuple(
                        (
                            row,
                            models.RaceEventRunner(
                                event=event,
                                sort_order=index,
                                horse_number=row["number"],
                                horse_name=row["horse_name"],
                                barrier=row["barrier"],
                                jockey_name=row["jockey_name"],
                                trainer_name=row["trainer_name"],
                                carried_weight=row["carried_weight"],
                                source_refs={
                                    source.source_key: row["external_runner_id"],
                                    "bootstrap_kind": "result",
                                },
                                raw_payload={
                                    "bootstrap_observation_id": observation.pk
                                },
                            ),
                        )
                        for index, row in enumerate(rows, 1)
                    )
            if roster_mapping is None:
                return DataSyncResultApplyDecision(
                    "rejected", "result_roster_incomplete"
                )
            existing_identities = list(
                models.RaceEventParticipantSourceIdentity.objects.select_for_update()
                .select_related("participant", "source_identity")
                .filter(participant__event=event)
            )
            identities_by_source_runner = {
                (
                    identity.source_identity.source_key,
                    identity.external_runner_id,
                ): identity
                for identity in existing_identities
                if identity.external_runner_id
            }
            identities_by_result_runner = {
                identity.external_runner_id: identity
                for identity in existing_identities
                if identity.source_identity_id == source.pk
                and identity.external_runner_id
            }
            identities_by_participant_source = {
                (identity.participant_id, identity.source_identity_id): identity
                for identity in existing_identities
            }
            for row, runner in roster_mapping:
                refs = (
                    runner.source_refs
                    if isinstance(runner.source_refs, dict)
                    else {}
                )
                candidate_participants: dict[
                    int, models.RaceEventParticipant
                ] = {}
                for source_key, external_runner_id in refs.items():
                    identity = identities_by_source_runner.get(
                        (str(source_key), str(external_runner_id or "").strip())
                    )
                    if identity is not None:
                        candidate_participants[identity.participant_id] = (
                            identity.participant
                        )
                legacy_source_key = str(refs.get("source_key") or "").strip()
                legacy_external_id = str(
                    refs.get("external_runner_id") or ""
                ).strip()
                if legacy_source_key and legacy_external_id:
                    identity = identities_by_source_runner.get(
                        (legacy_source_key, legacy_external_id)
                    )
                    if identity is not None:
                        candidate_participants[identity.participant_id] = (
                            identity.participant
                        )
                existing_result_identity = identities_by_result_runner.get(
                    row["external_runner_id"]
                )
                if existing_result_identity is not None:
                    candidate_participants[
                        existing_result_identity.participant_id
                    ] = existing_result_identity.participant
                if len(candidate_participants) > 1:
                    return DataSyncResultApplyDecision(
                        "rejected", "participant_identity_conflict"
                    )
                participant = next(
                    iter(candidate_participants.values()), None
                )
                if participant is not None:
                    participant_source_identity = (
                        identities_by_participant_source.get(
                            (participant.pk, source.pk)
                        )
                    )
                    if (
                        participant_source_identity is not None
                        and participant_source_identity.external_runner_id
                        != row["external_runner_id"]
                    ):
                        return DataSyncResultApplyDecision(
                            "rejected", "participant_identity_conflict"
                        )
                participants_by_external_id[row["external_runner_id"]] = (
                    participant
                )
        manual_locks = (
            event.manual_lock_flags
            if isinstance(event.manual_lock_flags, dict)
            else {}
        )
        current = control.current_result_revision
        current_observation = (
            current.primary_observation
            if current is not None and current.primary_observation_id
            else None
        )
        candidate_watermark = observation.source_updated_at or observation.observed_at
        current_watermark = None
        current_source_key = ""
        current_source_class = ""
        current_hash = ""
        if current is not None:
            current_source_class = normalize_source_class(current.source_authority)
            current_hash = current.content_sha256
            if current_observation is not None:
                current_source_key = current_observation.source_identity.source_key
                current_watermark = (
                    current_observation.source_updated_at
                    or current_observation.observed_at
                )
        if is_multisource and current_observation is not None:
            # 已验证跨来源 runner 映射允许姓名使用不同语种；普通佐证不能
            # 把翻译差异当更正。同源或明确更正仍比较全部公开姓名字段。
            compare_names = current_source_key == source.source_key or (
                observation.result_phase == models.RaceResultPhase.CORRECTED
                and provenance.get("correction_marker") is True
            )

            def slot_facts(items):
                return sorted(
                    (
                        r["number"],
                        r["reported_finish_position"] or 0,
                        r["status"],
                        r["finish_time"],
                        r["margin"],
                        r["barrier"],
                        r["carried_weight"],
                        r["horse_name"] if compare_names else "",
                        r["jockey_name"] if compare_names else "",
                        r["trainer_name"] if compare_names else "",
                    )
                    for r in items
                )

            try:
                same_facts = slot_facts(rows) == slot_facts(
                    _normalize_result_rows(current_observation.normalized_payload)
                )
            except (ValueError, TypeError):
                same_facts = False
            # 冠军明细在 metadata，不能让同值佐证或空白补时绕过整榜复核。
            if uk_source(source) and terminal_phase:
                published = ((event.source_refs or {}).get("uk_race_metadata") or {}).get("winning_time_detail")
                proposed = (provenance.get("uk_race_metadata") or {}).get("winning_time_detail")
                if (published and published != proposed and (same_facts or _only_missing_time_added(
                        current_observation.normalized_payload, observation.normalized_payload))):
                    return DataSyncResultApplyDecision("awaiting_confirmation", "uk_clock_partial", current.pk)
            if same_facts and not changed_winning_time:
                if terminal_phase and project_current and lifecycle_trusted:
                    if us_source(source):
                        from .us_basic_fields import apply_metadata_locked
                        apply_metadata_locked(event=event,source=source,observation=observation,now=now,source_class=candidate_source_class)
                    if uk_source(source) and provenance.get('uk_race_metadata'):
                        from .uk_basic_fields import apply_metadata_locked
                        from .uk_pre_race import route_for
                        from .race_data_source_adapters import load_multisource_policy
                        apply_metadata_locked(event=event,metadata=provenance['uk_race_metadata'],route=route_for(event,load_multisource_policy(now=now)),now=now)
                        from .uk_basic_fields import fill_result_time_locked
                        fill_result_time_locked(event=event,source=source,observation=observation,now=now,source_class=candidate_source_class)
                    if provenance.get('france_basic_v1'):
                        _apply_france_basic(event, source, observation, candidate_source_class, now)
                    if france_source(source):
                        from .france_public_fields import fill_card_gaps_locked
                        for row, runner in roster_mapping:
                            # 本分支仅补已有卡表；不借同值赛果创建或重发名单。
                            if runner.pk is not None:
                                fill_card_gaps_locked(event=event,runner=runner,row=row,source=source,observation=observation,now=now)
                models.RaceEventRevisionEvidence.objects.get_or_create(
                    revision=current,
                    observation=observation,
                    defaults={"role": "supporting"},
                )
                return DataSyncResultApplyDecision(
                    "replayed", "same_event_result_evidence", current.pk, True
                )
        # content_sha256 继续绑定完整原始 observation，公开读合同保持兼容。
        # 仅在决定是否发生更正时排除传输元数据。
        content_sha256 = _canonical_sha256(observation.normalized_payload)
        same_source_facts = bool(current_observation is not None
            and current_observation.source_identity_id == source.pk
            and _result_facts(current_observation.normalized_payload)
                == _result_facts(observation.normalized_payload))
        arbitration = arbitrate_source_value(
            current_source_key=current_source_key,
            current_source_class=current_source_class,
            current_observed_at=current_watermark,
            candidate_source_key=source.source_key,
            candidate_source_class=candidate_source_class,
            candidate_observed_at=candidate_watermark,
            has_current_value=current is not None,
            values_equal=not changed_winning_time and (current_hash == content_sha256 or same_source_facts),
            manual_locked=bool(
                manual_locks.get("results")
                or manual_locks.get("result")
                or manual_locks.get("status")
            ),
        )
        if current is not None and not changed_winning_time and (current_hash == content_sha256 or same_source_facts):
            models.RaceEventRevisionEvidence.objects.get_or_create(
                revision=current, observation=observation, defaults={"role": "supporting"})
            return DataSyncResultApplyDecision(
                "replayed", arbitration.reason_code, current.pk, True
            )
        correction_marked = bool(
            observation.result_phase == models.RaceResultPhase.CORRECTED
            and provenance.get("correction_marker") is True
        )
        priority_replacement = bool(
            current is not None
            and arbitration.apply
            and arbitration.reason_code == "higher_priority_source"
            and not is_multisource
        )
        time_enrichment = bool(current_observation is not None
            and current_observation.source_identity_id == source.pk
            and _only_missing_time_added(current_observation.normalized_payload,
                                         observation.normalized_payload))
        primary_enrichment = bool(is_multisource and current_observation and us_source(source)
            and current_observation.source_identity_id == source.pk
            and current_observation.field_provenance.get("result_source") == "equibase"
            and provenance.get("result_source") != "equibase" and terminal_phase
            and _enriches_equibase_rows(_normalize_result_rows(current_observation.normalized_payload), rows))
        clock_evidence = None
        if (is_multisource and locked_claim and current_observation and uk_source(source)
                and arbitration.apply and lifecycle_trusted and project_current and correction_apply_enabled
                and observation.result_phase == models.RaceResultPhase.OFFICIAL):
            from .uk_result_clock import clock_review
            clock_change, clock_evidence = clock_review(
                event=event, current=current, prior=current_observation, candidate=observation,
                checkpoints=locked_claim.checkpoints, facts=_result_facts, now=now,
            )
            if clock_change and not clock_evidence:
                return DataSyncResultApplyDecision("awaiting_confirmation", "uk_clock_review", current.pk)
        authorized_replacement = (correction_marked or priority_replacement or time_enrichment
                                  or primary_enrichment or clock_evidence is not None)
        if (
            current is not None
            and authorized_replacement
            and not correction_apply_enabled and (changed_winning_time or not (time_enrichment or primary_enrichment))
            and arbitration.apply
        ):
            return DataSyncResultApplyDecision(
                "rejected", "correction_apply_disabled", current.pk, True
            )

        phase = (
            models.RaceResultPhase.PROVISIONAL
            if observation.result_phase == models.RaceResultPhase.PROVISIONAL
            else observation.result_phase
        )
        correction_conflict = bool(
            current is not None and not authorized_replacement
        )
        initial_from_ungranted_source = bool(
            project_current
            and current is None
            and granted_identity_id is not None
            and observation.source_identity_id != granted_identity_id
            and not is_multisource
        )
        may_project = bool(
            terminal_phase
            and project_current
            and arbitration.apply
            and lifecycle_trusted
            and not correction_conflict
            and not initial_from_ungranted_source
        )
        existing = models.RaceEventRevision.objects.filter(
            event=event,
            kind=models.RaceEventRevisionKind.RESULT,
            content_sha256=content_sha256,
        ).first()
        if existing is None and correction_conflict:
            pending = models.RaceEventRevision.objects.filter(
                event=event, kind=models.RaceEventRevisionKind.RESULT,
                conflict_status=models.RaceEventRevisionConflictStatus.PENDING,
                primary_observation__source_identity=source,
            ).select_related("primary_observation").order_by("-id").first()
            if (pending is not None and _result_facts(pending.primary_observation.normalized_payload)
                    == _result_facts(observation.normalized_payload)):
                existing = pending
        promote_existing = bool(
            existing is not None
            and may_project
            and existing.published_at is None
            and existing.primary_observation_id == observation.pk
            and existing.phase == phase
            and existing.source_authority == candidate_source_class
            and existing.items.count() == len(rows)
        )
        if existing is not None and not promote_existing:
            if may_project and provenance.get('france_basic_v1'):
                _apply_france_basic(event, source, observation, candidate_source_class, now)
            return DataSyncResultApplyDecision(
                "replayed",
                "revision_exists",
                existing.pk,
                control.current_result_revision_id == existing.pk,
            )
        if may_project:
            if us_source(source):
                from .us_basic_fields import apply_metadata_locked
                apply_metadata_locked(event=event,source=source,observation=observation,now=now,source_class=candidate_source_class)
            if uk_source(source) and provenance.get('uk_race_metadata'):
                from .uk_basic_fields import apply_metadata_locked
                from .uk_pre_race import route_for
                from .race_data_source_adapters import load_multisource_policy
                apply_metadata_locked(event=event,metadata=provenance['uk_race_metadata'],route=route_for(event,load_multisource_policy(now=now)),now=now)
                from .uk_basic_fields import fill_result_time_locked
                fill_result_time_locked(event=event,source=source,observation=observation,now=now,source_class=candidate_source_class)
            if provenance.get('france_basic_v1'):
                _apply_france_basic(event, source, observation, candidate_source_class, now)
            assert roster_mapping is not None
            for row, runner in roster_mapping:
                runner.source_refs = {
                    **(
                        runner.source_refs
                        if isinstance(runner.source_refs, dict)
                        else {}
                    ),
                    source.source_key: row["external_runner_id"],
                }
                enriched_fields = []
                if (primary_enrichment and runner.pk and runner.source_refs.get("bootstrap_kind") == "result"
                        and not manual_locks.get("runners")):
                    from .us_public_fields import fill_result_runner_gaps
                    enriched_fields = fill_result_runner_gaps(event, runner, row, source)
                if uk_source(source) and runner.pk is None:
                    runner.odds_value = uk_odds(row['field_provenance'])
                    runner.source_refs.update(uk_refs(row['field_provenance']))
                    runner.source_refs['bootstrap_kind'] = 'result'
                if us_source(source) and runner.pk is None:
                    runner.odds_value = us_odds(row['field_provenance'])
                    runner.source_refs.update(us_refs(row['field_provenance']))
                    runner.source_refs['bootstrap_kind'] = 'result'
                if france_source(source) and runner.pk is None:
                    runner.odds_value = france_odds(row["field_provenance"])
                    runner.source_refs.update(france_refs(row["field_provenance"]))
                if france_source(source):
                    from .france_public_fields import fill_card_gaps_locked
                    fill_card_gaps_locked(event=event,runner=runner,row=row,source=source,observation=observation,now=now)
                if hkjc_source(source):
                    if runner.pk is None:
                        runner.odds_value = result_odds(row["field_provenance"])
                        runner.source_refs["field_units"] = dict(HKJC_UNITS)
                    else:
                        # 只补与此次官方值一致的既有字段单位，不改变卡表负重或人工锁。
                        matching = {
                            'carried_weight': runner.carried_weight in (row['carried_weight'], row['carried_weight'].removesuffix('lb')),
                            'odds_value': runner.odds_value == result_odds(row['field_provenance']),
                        }
                        units = dict(runner.source_refs.get('field_units', {}))
                        for field, same in matching.items():
                            if (same and not manual_locks.get('runners')
                                and not (runner.manual_lock_flags or {}).get(field)
                                and not event.field_authorities.filter(subject_type='participant',
                                    subject_key__in=(runner.external_runner_id, row['external_runner_id'],
                                        source.source_key + ':' + row['external_runner_id']),
                                    field_name=field, manual_lock=True).exists()):
                                units[field] = HKJC_UNITS[field]
                        runner.source_refs['field_units'] = units
                if japan_source(source) or hkjc_source(source) or france_source(source) or us_source(source):
                    # 既有卡表负重未在赛果投影中替换，其单位也必须原样保留。
                    if runner.pk is None and japan_source(source):
                        runner.source_refs['field_units'] = {
                            **runner.source_refs.get('field_units', {}), 'carried_weight': 'kg'}
                    if (not manual_locks.get('runners')
                        and not (runner.manual_lock_flags or {}).get('running_status')
                        and not event.field_authorities.filter(
                            subject_type='participant',
                            subject_key__in=(runner.external_runner_id, row['external_runner_id'],
                                source.source_key + ':' + row['external_runner_id']),
                            field_name='running_status', manual_lock=True).exists()):
                        runner.running_status = row['status']
                if runner.pk is None:
                    runner.save()
                else:
                    runner.save(update_fields=("source_refs", "running_status", "updated_at", *enriched_fields))
        if promote_existing:
            assert existing is not None
            revision = existing
        else:
            revision = models.RaceEventRevision.objects.create(
                event=event,
                kind=models.RaceEventRevisionKind.RESULT,
                revision_no=control.next_result_revision_no,
                phase=phase,
                content_sha256=content_sha256,
                source_authority=candidate_source_class,
                decision_reason=(
                    "uk_clock_confirmed_twice" if clock_evidence else
                    "correction_marker_missing"
                    if correction_conflict
                    else "not_granted_source"
                    if initial_from_ungranted_source
                    else lifecycle_reason
                    if project_current and arbitration.apply and not lifecycle_trusted
                    else arbitration.reason_code
                ),
                primary_observation=observation,
                supersedes=(
                    current if arbitration.apply and authorized_replacement else None
                ),
                published_at=now if may_project else None,
                # Confirmation belongs to the immutable source revision, not
                # to the later decision to expose it publicly.
                official_confirmed_at=now if terminal_phase else None,
                conflict_status=(
                    models.RaceEventRevisionConflictStatus.PENDING
                    if correction_conflict
                    else models.RaceEventRevisionConflictStatus.NONE
                ),
            )
        if may_project:
            models.RaceEventRevisionPublication.objects.create(
                revision=revision,
                published_at=now,
                reason="data_sync_result",
                policy_versions=[
                    [
                        "race_data_sync_contract",
                        roster_entry.contract_version,
                        1,
                    ]
                ],
                allowlist_version=2 if is_multisource else 1,
                registry_digest=roster.registry_digest,
                coverage_proof_digest=observation.normalized_sha256,
                authorization_kind=(
                    models.RaceLivePublicationAuthorizationKind.OFFICIAL_ROUTE
                ),
                official_authorization_version=0,
            )
            if promote_existing:
                # PostgreSQL permits only the audited NULL -> timestamp
                # publication transition.  The audit row must exist first;
                # every other revision identity field remains immutable.
                revision.published_at = now
                revision.save(update_fields=("published_at", "updated_at"))
        if not promote_existing:
            control.next_result_revision_no += 1
            for internal_order, row in enumerate(ordered_rows, start=1):
                stable_key = (
                    f"{source.source_key}:"
                    f"{hashlib.sha256(row['external_runner_id'].encode()).hexdigest()[:48]}"
                )
                participant = participants_by_external_id.get(
                    row["external_runner_id"]
                )
                if participant is None:
                    participant, _ = (
                        models.RaceEventParticipant.objects.get_or_create(
                            event=event,
                            stable_key=stable_key,
                            defaults={
                                "canonical_name": row["horse_name"],
                                "country_region": event.country_region,
                                "review_status": models.RaceLiveReviewStatus.APPROVED,
                            },
                        )
                    )
                models.RaceEventParticipantSourceIdentity.objects.get_or_create(
                    source_identity=source,
                    external_runner_id=row["external_runner_id"],
                    defaults={"participant": participant},
                )
                reported_position = row["reported_finish_position"]
                models.RaceEventRevisionItem.objects.create(
                    revision=revision,
                    participant=participant,
                    source_order=row["source_order"],
                    internal_order=internal_order,
                    reported_finish_position=reported_position,
                    official_finish_position=reported_position,
                    status=row["status"],
                    raw_status=row["raw_status"],
                    finish_time=row["finish_time"],
                    margin=row["margin"],
                    horse_number=row["number"],
                    barrier=row["barrier"],
                    jockey_name=row["jockey_name"],
                    trainer_name=row["trainer_name"],
                    carried_weight=row["carried_weight"],
                    field_provenance=row["field_provenance"],
                )
            models.RaceEventRevisionEvidence.objects.create(
                revision=revision,
                observation=observation,
                role="primary",
            )

            if clock_evidence:
                models.RaceEventRevisionEvidence.objects.create(
                    revision=revision, observation=clock_evidence, role="supporting"
                )

        projected = may_project
        if projected:
            models.RaceEventResult.objects.filter(event=event).delete()
            legacy_results = []
            for item, row in zip(
                revision.items.order_by("internal_order"), ordered_rows, strict=True
            ):
                legacy_results.append(
                    models.RaceEventResult(
                        event=event,
                        finish_position=item.internal_order,
                        reported_finish_position=item.reported_finish_position,
                        official_finish_position=item.official_finish_position,
                        horse_number=item.horse_number,
                        horse_name=row["horse_name"],
                        jockey_name=item.jockey_name,
                        trainer_name=item.trainer_name,
                        finish_time=item.finish_time,
                        margin=item.margin,
                        barrier=item.barrier,
                        carried_weight=item.carried_weight,
                        running_status=item.status,
                        popularity=result_popularity(item.field_provenance) if japan_source(source) else "",
                        odds_value=result_odds(item.field_provenance) if hkjc_source(source) else france_odds(item.field_provenance) if france_source(source) else us_odds(item.field_provenance) if us_source(source) else uk_odds(item.field_provenance) if uk_source(source) else "",
                        is_confirmed=True,
                        source_refs={
                            "source_key": source.source_key,
                            "external_runner_id": row["external_runner_id"],
                            "revision_id": revision.pk,
                            **({"field_units": {"carried_weight": "kg", "margin": "length"}}
                               if japan_source(source) else {"field_units": dict(HKJC_UNITS), "margin_basis": "winner", "primary": source.canonical_url} if hkjc_source(source) else france_refs(item.field_provenance) if france_source(source) else us_refs(item.field_provenance) if us_source(source) else uk_refs(item.field_provenance) if uk_source(source) else {}),
                        },
                        raw_payload={
                            "raw_status": item.raw_status,
                            "field_provenance": item.field_provenance,
                        },
                    )
                )
            models.RaceEventResult.objects.bulk_create(legacy_results)
            fill_result_time(event=event, observation=observation, revision=revision, now=now)
            control.current_result_revision = revision
            control.last_known_good_result_revision = revision
            control.last_provisional_result_revision = None
            event_before_status = event.status
            event.status = models.RaceEventStatus.FINISHED
            event.result_confirmed_at = now
            event.save(
                update_fields=("status", "result_confirmed_at", "updated_at")
            )
            models.RaceEventLiveTracking.objects.filter(event=event).update(
                state=(
                    models.RaceEventLiveState.CORRECTED_RESULT
                    if phase == models.RaceResultPhase.CORRECTED
                    else models.RaceEventLiveState.OFFICIAL_RESULT
                ),
                official_published_at=now,
                corrected_at=(
                    now if phase == models.RaceResultPhase.CORRECTED else None
                ),
                updated_at=now,
            )
            if event_before_status != models.RaceEventStatus.FINISHED:
                models.RaceEventLifecycleTransition.objects.get_or_create(
                    dedupe_key=f"data-sync-result:{event.pk}:{revision.pk}:finished",
                    defaults={
                        "event": event,
                        "from_status": event_before_status,
                        "to_status": models.RaceEventStatus.FINISHED,
                        "reason_code": "data_sync_complete_result",
                        "effective_at": now,
                        "source_authority": candidate_source_class,
                        "source_key": source.source_key,
                        "source_url": source.canonical_url,
                        "trigger_task": "sync_race_event_provider_task",
                        "schedule_generation": (
                            lifecycle.schedule_generation if lifecycle else 0
                        ),
                        "record_kind": (
                            models.RaceEventLifecycleTransitionKind.APPLIED
                        ),
                        "metadata": {
                            "observation_id": observation.pk,
                            "revision_id": revision.pk,
                            **({"field_units": {"carried_weight": "kg", "margin": "length"}}
                               if japan_source(source) else {"field_units": dict(HKJC_UNITS), "margin_basis": "winner", "primary": source.canonical_url} if hkjc_source(source) else {}),
                        },
                    },
                )
            transaction.on_commit(invalidate_public_race_cache)
        if phase == models.RaceResultPhase.PROVISIONAL:
            control.last_provisional_result_revision = revision
        control.save(
            update_fields=(
                "next_result_revision_no",
                "current_result_revision",
                "last_known_good_result_revision",
                "last_provisional_result_revision",
                "updated_at",
            )
        )
        return DataSyncResultApplyDecision(
            "applied" if projected else "recorded",
            (
                "shadow_revision_promoted"
                if promote_existing
                else revision.decision_reason
            ),
            revision.pk,
            projected,
        )
