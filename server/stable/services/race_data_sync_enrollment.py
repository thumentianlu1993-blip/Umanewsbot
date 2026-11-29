"""Reviewed census and manifest boundary for race-data enrollment.

The census is read-only and accounts for every published event in its frozen
date window.  Applying a manifest is only allowed while every race-data
runtime, network, apply and public switch is off.
"""

from __future__ import annotations
from .us_public_fields import blocking_multisource_manual_locks

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from stable import models
from stable.services import race_data_sync_control
from stable.services.race_data_sync_pipeline import resolve_race_data_provider_route


_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_RUNTIME_SWITCHES = (
    "RACE_DATA_SYNC_ENABLED",
    "RACE_DATA_SYNC_SCHEDULER_ENABLED",
    "RACE_DATA_SYNC_ALLOW_NETWORK",
    "RACE_DATA_SYNC_SCHEDULE_APPLY_ENABLED",
    "RACE_DATA_SYNC_RACECARD_APPLY_ENABLED",
    "RACE_DATA_SYNC_RESULT_APPLY_ENABLED",
    "RACE_DATA_SYNC_RESULT_PUBLIC_ENABLED",
    "RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED",
    "RACE_DATA_SYNC_LIFECYCLE_APPLY_ENABLED",
    "RACE_DATA_SYNC_FUTURE_DISCOVERY_ENABLED",
)
_MANIFEST_PAYLOAD_FIELDS = {
    "schema_version",
    "candidate_commit",
    "created_at",
    "apply_expires_at",
    "census_cutoff",
    "census_sha256",
    "standing_policy_digest",
    "entries",
}
_MANIFEST_ENTRY_FIELDS = {
    "event_id",
    "year",
    "slug",
    "classification",
    "reason_code",
    "source_identity_id",
    "provider",
    "region_code",
    "identity_namespace",
    "route_digest",
    "registry_digest",
    "contract_digest",
    "proof_digest",
    "allowed_hosts",
    "allowed_path_prefixes",
    "request_budget",
    "minimum_interval_seconds",
    "data_kinds",
    "enrollment_eligible",
    "tiebreak_order",
    "owner",
    "owner_generation",
    "owner_manifest_sha256",
    "event_snapshot_sha256",
    "entry_sha256",
}
_DISENROLL_MANIFEST_PAYLOAD_FIELDS = _MANIFEST_PAYLOAD_FIELDS | {"operation"}


def _canonical_sha(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _aware_iso(value: Any, label: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{label} is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{label} is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{label} must be aware")
    return parsed


def _require_aware(value: datetime, label: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be aware")


@dataclass(frozen=True)
class StandingPolicyRoute:
    country_region: str
    provider: str
    region_code: str
    identity_namespace: str
    route_digest: str
    data_kinds: tuple[str, ...]
    enrollment_eligible: bool
    tiebreak_order: int


@dataclass(frozen=True)
class StandingPolicy:
    policy_id: str
    digest: str
    valid_from: datetime
    valid_until: datetime
    visibility_statuses: tuple[str, ...]
    new_enrollment_statuses: tuple[str, ...]
    continuation_statuses: tuple[str, ...]
    routes: tuple[StandingPolicyRoute, ...]


@dataclass(frozen=True)
class CensusEntry:
    event_id: int
    year: int
    slug: str
    classification: str
    reason_code: str
    source_identity_id: int | None
    provider: str
    region_code: str
    identity_namespace: str
    route_digest: str
    registry_digest: str
    contract_digest: str
    proof_digest: str
    allowed_hosts: tuple[str, ...]
    allowed_path_prefixes: tuple[str, ...]
    request_budget: int
    minimum_interval_seconds: int
    data_kinds: tuple[str, ...]
    enrollment_eligible: bool
    tiebreak_order: int
    owner: str
    owner_generation: int
    owner_manifest_sha256: str
    event_snapshot_sha256: str

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["data_kinds"] = list(self.data_kinds)
        value["allowed_hosts"] = list(self.allowed_hosts)
        value["allowed_path_prefixes"] = list(self.allowed_path_prefixes)
        return value


@dataclass(frozen=True)
class EnrollmentCensus:
    cutoff: str
    horizon_days: int
    standing_policy_digest: str
    entries: tuple[CensusEntry, ...]
    census_sha256: str

    @property
    def total(self) -> int:
        return len(self.entries)

    @property
    def classification_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for entry in self.entries:
            counts[entry.classification] = counts.get(entry.classification, 0) + 1
        return counts

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "cutoff": self.cutoff,
            "horizon_days": self.horizon_days,
            "standing_policy_digest": self.standing_policy_digest,
            "total": self.total,
            "classification_counts": self.classification_counts,
            "entries": [entry.as_dict() for entry in self.entries],
            "census_sha256": self.census_sha256,
        }


@dataclass(frozen=True)
class EnrollmentManifest:
    payload: dict[str, Any]
    manifest_sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {**self.payload, "manifest_sha256": self.manifest_sha256}


@dataclass(frozen=True)
class FutureEnrollmentProposal:
    census: EnrollmentCensus
    manifest: EnrollmentManifest | None
    selected_event_ids: tuple[int, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "census": self.census.as_dict(),
            "selected_event_ids": list(self.selected_event_ids),
            "manifest": self.manifest.as_dict() if self.manifest else None,
        }


def parse_standing_policy(value: dict[str, Any]) -> StandingPolicy:
    required = {
        "schema_version",
        "policy_id",
        "approved_by",
        "approved_at",
        "valid_from",
        "valid_until",
        "routes",
        "visibility_statuses",
        "new_enrollment_statuses",
        "continuation_statuses",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError("standing policy schema is invalid")
    if value["schema_version"] != 2:
        raise ValueError("standing policy version is invalid")
    for label in ("policy_id", "approved_by"):
        if not isinstance(value[label], str) or not value[label].strip():
            raise ValueError(f"standing policy {label} is invalid")
    _aware_iso(value["approved_at"], "approved_at")
    valid_from = _aware_iso(value["valid_from"], "valid_from")
    valid_until = _aware_iso(value["valid_until"], "valid_until")
    if valid_until <= valid_from:
        raise ValueError("standing policy validity window is invalid")

    visibility = tuple(sorted(set(value["visibility_statuses"])))
    new_enrollment = tuple(sorted(set(value["new_enrollment_statuses"])))
    continuation = tuple(sorted(set(value["continuation_statuses"])))
    if (
        not visibility
        or any(item not in models.RaceEventVisibility.values for item in visibility)
        or not new_enrollment
        or any(item not in models.RaceEventStatus.values for item in new_enrollment)
        or not continuation
        or any(item not in models.RaceEventStatus.values for item in continuation)
    ):
        raise ValueError("standing policy event filters are invalid")

    routes = []
    route_keys = set()
    tiebreak_keys = set()
    if not isinstance(value["routes"], list) or not value["routes"]:
        raise ValueError("standing policy routes are invalid")
    route_fields = {
        "country_region",
        "provider",
        "region_code",
        "identity_namespace",
        "route_digest",
        "data_kinds",
        "enrollment_eligible",
        "tiebreak_order",
    }
    full_data_kinds = tuple(sorted(models.RaceDataSyncDataKind.values))
    for raw in value["routes"]:
        if not isinstance(raw, dict) or set(raw) != route_fields:
            raise ValueError("standing policy route schema is invalid")
        if raw["country_region"] not in models.RacingRegion.values:
            raise ValueError("standing policy country region is invalid")
        for label in ("provider", "region_code", "identity_namespace"):
            if not isinstance(raw[label], str) or not raw[label].strip():
                raise ValueError(f"standing policy route {label} is invalid")
        if not isinstance(raw["route_digest"], str) or _SHA_RE.fullmatch(raw["route_digest"]) is None:
            raise ValueError("standing policy route digest is invalid")
        data_kinds = tuple(sorted(set(raw["data_kinds"])))
        if not data_kinds or any(kind not in models.RaceDataSyncDataKind.values for kind in data_kinds):
            raise ValueError("standing policy data kinds are invalid")
        enrollment_eligible = raw["enrollment_eligible"]
        if not isinstance(enrollment_eligible, bool):
            raise ValueError("standing policy enrollment eligible is invalid")
        tiebreak_order = raw["tiebreak_order"]
        if (
            not isinstance(tiebreak_order, int)
            or isinstance(tiebreak_order, bool)
            or tiebreak_order < 1
        ):
            raise ValueError("standing policy tiebreak order is invalid")
        if enrollment_eligible and data_kinds != full_data_kinds:
            raise ValueError("standing policy enrollment route requires full data kinds")
        key = (
            raw["country_region"],
            raw["provider"],
            raw["region_code"],
            raw["identity_namespace"],
        )
        if key in route_keys:
            raise ValueError("standing policy route is duplicated")
        route_keys.add(key)
        tiebreak_key = (raw["country_region"], tiebreak_order)
        if tiebreak_key in tiebreak_keys:
            raise ValueError("standing policy tiebreak order is duplicated")
        tiebreak_keys.add(tiebreak_key)
        routes.append(
            StandingPolicyRoute(
                country_region=raw["country_region"],
                provider=raw["provider"],
                region_code=raw["region_code"],
                identity_namespace=raw["identity_namespace"],
                route_digest=raw["route_digest"],
                data_kinds=data_kinds,
                enrollment_eligible=enrollment_eligible,
                tiebreak_order=tiebreak_order,
            )
        )
    return StandingPolicy(
        policy_id=value["policy_id"],
        digest=_canonical_sha(value),
        valid_from=valid_from,
        valid_until=valid_until,
        visibility_statuses=visibility,
        new_enrollment_statuses=new_enrollment,
        continuation_statuses=continuation,
        routes=tuple(sorted(routes, key=lambda item: (item.country_region, item.provider))),
    )


def load_standing_policy_file(
    *, path: str | Path, expected_sha256: str
) -> dict[str, Any]:
    """Load one reviewed policy through a no-follow, size-bounded descriptor."""

    if _SHA_RE.fullmatch(expected_sha256 or "") is None:
        raise ValueError("standing policy expected SHA is invalid")
    source = Path(path)
    if not source.is_absolute():
        raise ValueError("standing policy path must be absolute")
    try:
        before = source.lstat()
    except OSError as exc:
        raise ValueError("standing policy file is unavailable") from exc
    if not stat.S_ISREG(before.st_mode) or source.is_symlink() or before.st_size > 1_000_000:
        raise ValueError("standing policy file is not an allowed regular file")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(source, flags)
        try:
            current = os.fstat(descriptor)
            if (
                not stat.S_ISREG(current.st_mode)
                or current.st_dev != before.st_dev
                or current.st_ino != before.st_ino
                or current.st_size != before.st_size
            ):
                raise ValueError("standing policy file identity changed")
            raw = b""
            while len(raw) <= 1_000_000:
                chunk = os.read(descriptor, min(65_536, 1_000_001 - len(raw)))
                if not chunk:
                    break
                raw += chunk
            if len(raw) > 1_000_000:
                raise ValueError("standing policy file is too large")
        finally:
            os.close(descriptor)
    except OSError as exc:
        raise ValueError("standing policy file could not be read safely") from exc
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("standing policy file SHA mismatch")

    def reject_duplicate_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("standing policy contains duplicate keys")
            result[key] = value
        return result

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("standing policy JSON is invalid") from exc
    parse_standing_policy(value)
    return value


def _event_snapshot(
    *,
    event: models.RaceEvent,
    control: models.RaceEventProjectionControl | None,
    enrollment: models.RaceDataSyncEnrollment | None,
    source: models.RaceResultSourceIdentity | None,
    route: StandingPolicyRoute | None,
) -> str:
    return _canonical_sha(
        {
            "event": {
                "id": event.pk,
                "year": event.year,
                "slug": event.slug,
                "country_region": event.country_region,
                "local_date": event.local_date.isoformat() if event.local_date else None,
                "race_datetime": event.race_datetime.isoformat() if event.race_datetime else None,
                "status": event.status,
                "visibility_status": event.visibility_status,
                "manual_lock_flags": event.manual_lock_flags,
            },
            "owner": {
                "write_owner": control.write_owner if control else models.RaceEventProjectionWriteOwner.UNMANAGED,
                "generation": control.owner_generation if control else 0,
                "manifest_sha256": control.owner_manifest_sha256 if control else "",
            },
            "enrollment": {
                "state": enrollment.state if enrollment else "",
                "generation": enrollment.enrollment_generation if enrollment else 0,
                "manifest_sha256": enrollment.manifest_sha256 if enrollment else "",
            },
            "source": {
                "id": source.pk if source else None,
                "source_key": source.source_key if source else "",
                "region_code": source.region_code if source else "",
                "identity_namespace": source.identity_namespace if source else "",
                "external_race_id": source.external_race_id if source else "",
                "registry_digest": source.registry_digest if source else "",
            },
            "route": asdict(route) if route else None,
        }
    )


def build_race_data_enrollment_census(
    *, standing_policy: dict[str, Any], cutoff: datetime, horizon_days: int
) -> EnrollmentCensus:
    _require_aware(cutoff, "cutoff")
    if not 1 <= horizon_days <= 366:
        raise ValueError("horizon_days is invalid")
    policy = parse_standing_policy(standing_policy)
    end_at = cutoff + timedelta(days=horizon_days)
    end_date = end_at.date()
    candidate_events = list(
        models.RaceEvent.objects.filter(
            visibility_status=models.RaceEventVisibility.PUBLISHED,
            local_date__gte=cutoff.date() - timedelta(days=1),
            local_date__lte=end_date + timedelta(days=1),
        )
        .select_related("projection_control", "race_data_sync_enrollment")
        .prefetch_related("source_identities")
        .order_by("id")
    )
    events = []
    for event in candidate_events:
        if event.race_datetime is not None:
            if timezone.is_naive(event.race_datetime):
                continue
            if cutoff <= event.race_datetime <= end_at:
                events.append(event)
            continue
        try:
            event_zone = ZoneInfo(event.timezone_name)
            local_start = cutoff.astimezone(event_zone).date()
            local_end = end_at.astimezone(event_zone).date()
        except (KeyError, ValueError):
            local_start = cutoff.date()
            local_end = end_date
        if event.local_date is not None and local_start <= event.local_date <= local_end:
            events.append(event)
    duplicate_ids = set(
        models.RaceEventProductCanonicalLink.objects.filter(
            duplicate_event_id__in=[event.pk for event in events],
            is_active=True,
        ).values_list("duplicate_event_id", flat=True)
    )

    entries = []
    for event in events:
        control = getattr(event, "projection_control", None)
        enrollment = getattr(event, "race_data_sync_enrollment", None)
        owner = control.write_owner if control else models.RaceEventProjectionWriteOwner.UNMANAGED
        generation = control.owner_generation if control else 0
        owner_manifest = control.owner_manifest_sha256 if control else ""
        region_routes = tuple(
            item for item in policy.routes if item.country_region == event.country_region
        )
        eligible_routes = tuple(
            sorted(
                (item for item in region_routes if item.enrollment_eligible),
                key=lambda item: (
                    item.tiebreak_order,
                    item.provider,
                    item.region_code,
                    item.identity_namespace,
                ),
            )
        )
        route = None
        source = None
        sticky_routes = []
        for candidate_route in eligible_routes:
            candidate_binding = resolve_race_data_provider_route(
                provider=candidate_route.provider,
                region=candidate_route.region_code,
                identity_namespace=candidate_route.identity_namespace,
                data_kinds=candidate_route.data_kinds,
            )
            candidate_sources = [
                candidate
                for candidate in event.source_identities.all()
                if candidate.source_key == candidate_route.provider
                and candidate.region_code == candidate_route.region_code
                and candidate.identity_namespace
                == candidate_route.identity_namespace
            ]
            if (
                candidate_binding is None
                or candidate_route.route_digest
                != candidate_binding.route_digest
                or len(candidate_sources) != 1
                or race_data_sync_control.source_admission_reason(
                    source=candidate_sources[0],
                    route_digest=candidate_route.route_digest,
                    data_kinds=candidate_route.data_kinds,
                    now=cutoff,
                )
            ):
                continue
            sticky_routes.append((candidate_route, candidate_sources[0]))
        if sticky_routes:
            route, source = sorted(
                sticky_routes,
                key=lambda item: (
                    item[0].tiebreak_order,
                    item[0].provider,
                    item[0].region_code,
                    item[0].identity_namespace,
                ),
            )[0]
        elif eligible_routes:
            route = eligible_routes[0]
        route_binding = (
            resolve_race_data_provider_route(
                provider=route.provider,
                region=route.region_code,
                identity_namespace=route.identity_namespace,
                data_kinds=route.data_kinds,
            )
            if route is not None
            else None
        )
        enrolled_active = (
            enrollment is not None
            and enrollment.state == models.RaceDataSyncEnrollmentState.ENROLLED
        )
        allowed_statuses = (
            policy.continuation_statuses
            if enrolled_active
            else policy.new_enrollment_statuses
        )
        reason = ""
        classification = "eligible"
        if not (policy.valid_from <= cutoff < policy.valid_until):
            reason = "standing_policy_expired"
        elif enrollment is not None and enrollment.authority_version == 2:
            reason = "multisource_claim_required"
        elif event.pk in duplicate_ids:
            reason = "canonical_duplicate"
        elif event.visibility_status not in policy.visibility_statuses:
            reason = "visibility_not_allowed"
        elif event.status not in allowed_statuses:
            reason = (
                "continuation_status_not_allowed"
                if enrolled_active
                else "event_status_not_allowed"
            )
        elif isinstance(event.manual_lock_flags, dict) and any(event.manual_lock_flags.values()):
            reason = "manual_lock_present"
        elif not eligible_routes:
            reason = "trusted_route_missing"
        elif route_binding is None:
            reason = "provider_route_unavailable"
        elif route.route_digest != route_binding.route_digest:
            reason = "standing_policy_route_drift"
        elif owner in {
            models.RaceEventProjectionWriteOwner.LIVE,
            models.RaceEventProjectionWriteOwner.HISTORICAL,
            models.RaceEventProjectionWriteOwner.MANUAL_PAUSED,
        }:
            reason = "writer_owner_conflict"
        else:
            candidates = (
                [source]
                if source is not None
                else [
                    candidate
                    for candidate in event.source_identities.all()
                    if candidate.source_key == route.provider
                    and candidate.region_code == route.region_code
                    and candidate.identity_namespace == route.identity_namespace
                ]
            )
            if len(candidates) != 1:
                reason = "source_identity_missing" if not candidates else "source_identity_ambiguous"
            else:
                source = candidates[0]
                source_reason = race_data_sync_control.source_admission_reason(
                    source=source,
                    route_digest=route.route_digest,
                    data_kinds=route.data_kinds,
                    now=cutoff,
                )
                if source_reason:
                    reason = source_reason
                elif owner == models.RaceEventProjectionWriteOwner.DATA_SYNC:
                    if (
                        enrollment is not None
                        and enrollment.state == models.RaceDataSyncEnrollmentState.ENROLLED
                        and enrollment.source_identity_id == source.pk
                        and enrollment.standing_policy_digest == policy.digest
                        and enrollment.route_digest == route.route_digest
                        and enrollment.projection_owner_generation == generation
                        and enrollment.manifest_sha256 == owner_manifest
                    ):
                        classification = "enrolled"
                    else:
                        classification = "eligible"
        if reason == "source_identity_missing" and event.local_date is not None:
            try:
                provider_date = cutoff.astimezone(ZoneInfo(event.timezone_name)).date()
            except (KeyError, ValueError):
                provider_date = cutoff.date()
            if (event.local_date - provider_date).days > 1:
                reason = ""
                classification = "awaiting_source_window"
        if reason:
            classification = "blocked"
        snapshot = _event_snapshot(
            event=event,
            control=control,
            enrollment=enrollment,
            source=source,
            route=route,
        )
        entries.append(
            CensusEntry(
                event_id=event.pk,
                year=event.year,
                slug=event.slug,
                classification=classification,
                reason_code=reason,
                source_identity_id=source.pk if source else None,
                provider=route.provider if route else "",
                region_code=route.region_code if route else "",
                identity_namespace=route.identity_namespace if route else "",
                route_digest=route.route_digest if route else "",
                registry_digest=(
                    route_binding.registry_digest if route_binding else ""
                ),
                contract_digest=(
                    route_binding.contract_digest if route_binding else ""
                ),
                proof_digest=route_binding.proof_digest if route_binding else "",
                allowed_hosts=(
                    route_binding.allowed_hosts if route_binding else ()
                ),
                allowed_path_prefixes=(
                    route_binding.allowed_path_prefixes if route_binding else ()
                ),
                request_budget=(route_binding.request_budget if route_binding else 0),
                minimum_interval_seconds=(
                    route_binding.minimum_interval_seconds if route_binding else 0
                ),
                data_kinds=route.data_kinds if route else (),
                enrollment_eligible=route.enrollment_eligible if route else False,
                tiebreak_order=route.tiebreak_order if route else 0,
                owner=owner,
                owner_generation=generation,
                owner_manifest_sha256=owner_manifest,
                event_snapshot_sha256=snapshot,
            )
        )
    payload = {
        "schema_version": 1,
        "cutoff": cutoff.isoformat(),
        "horizon_days": horizon_days,
        "standing_policy_digest": policy.digest,
        "entries": [entry.as_dict() for entry in entries],
    }
    return EnrollmentCensus(
        cutoff=cutoff.isoformat(),
        horizon_days=horizon_days,
        standing_policy_digest=policy.digest,
        entries=tuple(entries),
        census_sha256=_canonical_sha(payload),
    )


def build_race_data_enrollment_manifest(
    *,
    census: EnrollmentCensus,
    selected_event_ids: Iterable[int],
    candidate_commit: str,
    created_at: datetime,
    apply_expires_at: datetime,
) -> EnrollmentManifest:
    _require_aware(created_at, "created_at")
    _require_aware(apply_expires_at, "apply_expires_at")
    if not created_at < apply_expires_at <= created_at + timedelta(hours=24):
        raise ValueError("manifest apply window is invalid")
    if _COMMIT_RE.fullmatch(candidate_commit or "") is None:
        raise ValueError("candidate_commit is invalid")
    selected = tuple(sorted(set(selected_event_ids)))
    if not selected:
        raise ValueError("selected_event_ids is empty")
    by_id = {entry.event_id: entry for entry in census.entries}
    entries = []
    for event_id in selected:
        census_entry = by_id.get(event_id)
        if census_entry is None or census_entry.classification not in {"eligible", "enrolled"}:
            raise ValueError(f"event {event_id} is not eligible for enrollment")
        raw = census_entry.as_dict()
        raw["entry_sha256"] = _canonical_sha(raw)
        entries.append(raw)
    payload = {
        "schema_version": 1,
        "candidate_commit": candidate_commit,
        "created_at": created_at.isoformat(),
        "apply_expires_at": apply_expires_at.isoformat(),
        "census_cutoff": census.cutoff,
        "census_sha256": census.census_sha256,
        "standing_policy_digest": census.standing_policy_digest,
        "entries": entries,
    }
    return EnrollmentManifest(payload=payload, manifest_sha256=_canonical_sha(payload))


def build_race_data_disenrollment_manifest(
    *,
    census: EnrollmentCensus,
    selected_event_ids: Iterable[int],
    candidate_commit: str,
    created_at: datetime,
    apply_expires_at: datetime,
) -> EnrollmentManifest:
    """Build an exact reverse manifest for currently enrolled events."""

    _require_aware(created_at, "created_at")
    _require_aware(apply_expires_at, "apply_expires_at")
    if not created_at < apply_expires_at <= created_at + timedelta(hours=24):
        raise ValueError("manifest apply window is invalid")
    if _COMMIT_RE.fullmatch(candidate_commit or "") is None:
        raise ValueError("candidate_commit is invalid")
    selected = tuple(sorted(set(selected_event_ids)))
    if not selected:
        raise ValueError("selected_event_ids is empty")
    by_id = {entry.event_id: entry for entry in census.entries}
    entries = []
    for event_id in selected:
        census_entry = by_id.get(event_id)
        if census_entry is None or census_entry.classification != "enrolled":
            raise ValueError(f"event {event_id} is not enrolled for reverse manifest")
        if census_entry.owner != models.RaceEventProjectionWriteOwner.DATA_SYNC:
            raise ValueError(f"event {event_id} is not owned by data_sync")
        raw = census_entry.as_dict()
        raw["entry_sha256"] = _canonical_sha(raw)
        entries.append(raw)
    payload = {
        "schema_version": 1,
        "operation": "disenroll",
        "candidate_commit": candidate_commit,
        "created_at": created_at.isoformat(),
        "apply_expires_at": apply_expires_at.isoformat(),
        "census_cutoff": census.cutoff,
        "census_sha256": census.census_sha256,
        "standing_policy_digest": census.standing_policy_digest,
        "entries": entries,
    }
    return EnrollmentManifest(payload=payload, manifest_sha256=_canonical_sha(payload))


def build_future_race_data_enrollment_proposal(
    *,
    standing_policy: dict[str, Any],
    cutoff: datetime,
    horizon_days: int,
    max_events: int,
    candidate_commit: str,
    apply_expires_at: datetime,
) -> FutureEnrollmentProposal:
    """Discover newly eligible future events without mutating enrollment state."""

    if isinstance(max_events, bool) or not isinstance(max_events, int) or not 1 <= max_events <= 100:
        raise ValueError("max_events is invalid")
    census = build_race_data_enrollment_census(
        standing_policy=standing_policy,
        cutoff=cutoff,
        horizon_days=horizon_days,
    )
    selected = tuple(
        entry.event_id
        for entry in census.entries
        if entry.classification == "eligible"
    )[:max_events]
    manifest = None
    if selected:
        manifest = build_race_data_enrollment_manifest(
            census=census,
            selected_event_ids=selected,
            candidate_commit=candidate_commit,
            created_at=cutoff,
            apply_expires_at=apply_expires_at,
        )
    return FutureEnrollmentProposal(
        census=census,
        manifest=manifest,
        selected_event_ids=selected,
    )


def _assert_runtime_closed() -> None:
    if any(getattr(settings, name, False) is True for name in _RUNTIME_SWITCHES):
        raise ValueError("all race-data runtime switches must be off before enrollment apply")


def apply_race_data_enrollment_manifest(
    *,
    manifest: dict[str, Any],
    expected_manifest_sha256: str,
    current_commit: str,
    now: datetime,
    allow_runtime_open: bool = False,
) -> tuple[race_data_sync_control.ControlDecision, ...]:
    if not allow_runtime_open:
        _assert_runtime_closed()
    _require_aware(now, "now")
    if _SHA_RE.fullmatch(expected_manifest_sha256 or "") is None:
        raise ValueError("expected_manifest_sha256 is invalid")
    if not isinstance(manifest, dict):
        raise ValueError("manifest is invalid")
    if set(manifest) != _MANIFEST_PAYLOAD_FIELDS | {"manifest_sha256"}:
        raise ValueError("manifest schema is invalid")
    payload = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    if manifest.get("manifest_sha256") != expected_manifest_sha256 or _canonical_sha(payload) != expected_manifest_sha256:
        raise ValueError("manifest digest mismatch")
    if _COMMIT_RE.fullmatch(current_commit or "") is None or payload.get("candidate_commit") != current_commit:
        raise ValueError("manifest candidate commit mismatch")
    created_at = _aware_iso(payload.get("created_at"), "created_at")
    apply_expires_at = _aware_iso(payload.get("apply_expires_at"), "apply_expires_at")
    if not created_at < apply_expires_at <= created_at + timedelta(hours=24):
        raise ValueError("manifest apply window is invalid")
    if now < created_at:
        raise ValueError("manifest is not active yet")
    if now >= apply_expires_at:
        raise ValueError("manifest has expired")
    _aware_iso(payload.get("census_cutoff"), "census_cutoff")
    for label in ("census_sha256", "standing_policy_digest"):
        if _SHA_RE.fullmatch(payload.get(label) or "") is None:
            raise ValueError(f"manifest {label} is invalid")
    entries = payload.get("entries")
    if payload.get("schema_version") != 1 or not isinstance(entries, list) or not entries:
        raise ValueError("manifest schema is invalid")
    event_ids = [entry.get("event_id") for entry in entries if isinstance(entry, dict)]
    if len(event_ids) != len(entries) or event_ids != sorted(set(event_ids)):
        raise ValueError("manifest entries must have unique sorted event IDs")

    decisions = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != _MANIFEST_ENTRY_FIELDS:
            raise ValueError("manifest entry schema is invalid")
        entry_payload = {key: value for key, value in entry.items() if key != "entry_sha256"}
        if entry.get("entry_sha256") != _canonical_sha(entry_payload):
            raise ValueError("manifest entry digest mismatch")
        if (
            entry.get("classification") not in {"eligible", "enrolled"}
            or entry.get("reason_code") != ""
            or not isinstance(entry.get("source_identity_id"), int)
            or isinstance(entry.get("source_identity_id"), bool)
            or entry.get("owner") not in models.RaceEventProjectionWriteOwner.values
            or not isinstance(entry.get("owner_generation"), int)
            or isinstance(entry.get("owner_generation"), bool)
            or entry.get("owner_generation") < 0
            or _SHA_RE.fullmatch(entry.get("route_digest") or "") is None
            or _SHA_RE.fullmatch(entry.get("event_snapshot_sha256") or "") is None
        ):
            raise ValueError("manifest entry admission is invalid")
        data_kinds = tuple(sorted(set(entry.get("data_kinds", ()))))
        if (
            not data_kinds
            or list(data_kinds) != entry.get("data_kinds")
            or any(kind not in models.RaceDataSyncDataKind.values for kind in data_kinds)
        ):
            raise ValueError("manifest entry data kinds are invalid")
        for label in ("registry_digest", "contract_digest", "proof_digest"):
            if _SHA_RE.fullmatch(entry.get(label) or "") is None:
                raise ValueError(f"manifest entry {label} is invalid")
        for label in ("allowed_hosts", "allowed_path_prefixes"):
            values = entry.get(label)
            if (
                not isinstance(values, list)
                or not values
                or len(values) != len(set(values))
                or any(not isinstance(value, str) or not value for value in values)
            ):
                raise ValueError(f"manifest entry {label} is invalid")
        if (
            isinstance(entry.get("request_budget"), bool)
            or not isinstance(entry.get("request_budget"), int)
            or entry["request_budget"] <= 0
            or isinstance(entry.get("minimum_interval_seconds"), bool)
            or not isinstance(entry.get("minimum_interval_seconds"), int)
            or entry["minimum_interval_seconds"] <= 0
        ):
            raise ValueError("manifest entry route budget is invalid")
        with transaction.atomic():
            models.RaceEventLifecycleControl.objects.select_for_update().filter(
                event_id=entry["event_id"]
            ).first()
            event = models.RaceEvent.objects.select_for_update().get(pk=entry["event_id"])
            control, control_created = (
                models.RaceEventProjectionControl.objects.get_or_create(event=event)
            )
            control = models.RaceEventProjectionControl.objects.select_for_update().get(
                pk=control.pk
            )
            tracking, tracking_created = (
                models.RaceEventLiveTracking.objects.get_or_create(event=event)
            )
            tracking = models.RaceEventLiveTracking.objects.select_for_update().get(
                pk=tracking.pk
            )
            enrollment = (
                models.RaceDataSyncEnrollment.objects.select_for_update()
                .filter(event=event)
                .first()
            )
            source_hint = (
                models.RaceResultSourceIdentity.objects.filter(
                    pk=entry["source_identity_id"],
                    event=event,
                )
                .values("source_key")
                .first()
            )
            if tracking is not None:
                tuple(
                    models.RaceEventLiveProviderCheckpoint.objects.select_for_update()
                    .filter(tracking=tracking)
                    .order_by("source_key", "data_kind")
                )
            source = (
                models.RaceResultSourceIdentity.objects.select_for_update()
                .filter(pk=entry["source_identity_id"], event=event)
                .first()
            )
            if (
                source_hint is None
                or source is None
                or source.source_key != source_hint["source_key"]
            ):
                source = None
            route = StandingPolicyRoute(
                country_region=event.country_region,
                provider=entry["provider"],
                region_code=entry["region_code"],
                identity_namespace=entry["identity_namespace"],
                route_digest=entry["route_digest"],
                data_kinds=tuple(entry["data_kinds"]),
                enrollment_eligible=entry.get("enrollment_eligible", False),
                tiebreak_order=entry.get("tiebreak_order", 0),
            )
            route_binding = resolve_race_data_provider_route(
                provider=route.provider,
                region=route.region_code,
                identity_namespace=route.identity_namespace,
                data_kinds=route.data_kinds,
            )
            if route_binding is None or (
                route_binding.route_digest != entry["route_digest"]
                or route_binding.registry_digest != entry["registry_digest"]
                or route_binding.contract_digest != entry["contract_digest"]
                or route_binding.proof_digest != entry["proof_digest"]
                or list(route_binding.allowed_hosts) != entry["allowed_hosts"]
                or list(route_binding.allowed_path_prefixes)
                != entry["allowed_path_prefixes"]
                or route_binding.request_budget != entry["request_budget"]
                or route_binding.minimum_interval_seconds
                != entry["minimum_interval_seconds"]
            ):
                decisions.append(
                    race_data_sync_control.ControlDecision(
                        "rejected",
                        "provider_route_drift",
                        event.pk,
                        control.owner_generation if control else 0,
                    )
                )
                transaction.set_rollback(True)
                continue
            if tracking_created and (
                control.write_owner == models.RaceEventProjectionWriteOwner.DATA_SYNC
                or enrollment is not None
            ):
                decisions.append(
                    race_data_sync_control.ControlDecision(
                        "rejected",
                        "enrollment_missing",
                        event.pk,
                        control.owner_generation,
                    )
                )
                transaction.set_rollback(True)
                continue
            if (
                control is not None
                and enrollment is not None
                and source is not None
                and control.write_owner
                == models.RaceEventProjectionWriteOwner.DATA_SYNC
                and control.owner_manifest_sha256 == expected_manifest_sha256
                and enrollment.state
                == models.RaceDataSyncEnrollmentState.ENROLLED
                and enrollment.manifest_sha256 == expected_manifest_sha256
                and enrollment.entry_sha256 == entry["entry_sha256"]
                and enrollment.source_identity_id == source.pk
                and enrollment.route_digest == entry["route_digest"]
                and enrollment.standing_policy_digest
                == payload["standing_policy_digest"]
                and enrollment.projection_owner_generation
                == control.owner_generation
                and enrollment.enrollment_generation == control.owner_generation
            ):
                decisions.append(
                    race_data_sync_control.ControlDecision(
                        "replay", "", event.pk, control.owner_generation
                    )
                )
                continue
            snapshot = _event_snapshot(
                event=event,
                control=control,
                enrollment=enrollment,
                source=source,
                route=route,
            )
            if snapshot != entry["event_snapshot_sha256"]:
                decisions.append(
                    race_data_sync_control.ControlDecision(
                        "rejected",
                        "event_snapshot_drift",
                        event.pk,
                        control.owner_generation if control else 0,
                    )
                )
                transaction.set_rollback(True)
                continue
            if entry["owner"] == models.RaceEventProjectionWriteOwner.DATA_SYNC:
                decision = race_data_sync_control.rotate_enrollment(
                    event_id=event.pk,
                    source_identity_id=entry["source_identity_id"],
                    standing_policy_digest=payload["standing_policy_digest"],
                    route_digest=entry["route_digest"],
                    event_snapshot_sha256=entry["event_snapshot_sha256"],
                    successor_manifest_sha256=expected_manifest_sha256,
                    successor_entry_sha256=entry["entry_sha256"],
                    expected_manifest_sha256=entry["owner_manifest_sha256"],
                    expected_owner_generation=entry["owner_generation"],
                    data_kinds=entry["data_kinds"],
                    now=now,
                )
            else:
                decision = race_data_sync_control.acquire_enrollment(
                    event_id=event.pk,
                    source_identity_id=entry["source_identity_id"],
                    standing_policy_digest=payload["standing_policy_digest"],
                    route_digest=entry["route_digest"],
                    event_snapshot_sha256=entry["event_snapshot_sha256"],
                    manifest_sha256=expected_manifest_sha256,
                    entry_sha256=entry["entry_sha256"],
                    expected_owner=entry["owner"],
                    expected_owner_generation=entry["owner_generation"],
                    data_kinds=entry["data_kinds"],
                    now=now,
                )
            decisions.append(decision)
            if decision.action == "rejected" and (control_created or tracking_created):
                transaction.set_rollback(True)
    return tuple(decisions)


def apply_race_data_disenrollment_manifest(
    *,
    manifest: dict[str, Any],
    expected_manifest_sha256: str,
    current_commit: str,
    now: datetime,
) -> tuple[race_data_sync_control.ControlDecision, ...]:
    """Release only the events bound by one current-baseline reverse manifest."""

    _assert_runtime_closed()
    _require_aware(now, "now")
    if _SHA_RE.fullmatch(expected_manifest_sha256 or "") is None:
        raise ValueError("expected_manifest_sha256 is invalid")
    if not isinstance(manifest, dict):
        raise ValueError("manifest is invalid")
    if set(manifest) != _DISENROLL_MANIFEST_PAYLOAD_FIELDS | {"manifest_sha256"}:
        raise ValueError("disenrollment manifest schema is invalid")
    payload = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    if (
        manifest.get("manifest_sha256") != expected_manifest_sha256
        or _canonical_sha(payload) != expected_manifest_sha256
    ):
        raise ValueError("manifest digest mismatch")
    if payload.get("schema_version") != 1 or payload.get("operation") != "disenroll":
        raise ValueError("disenrollment manifest operation is invalid")
    if (
        _COMMIT_RE.fullmatch(current_commit or "") is None
        or payload.get("candidate_commit") != current_commit
    ):
        raise ValueError("manifest candidate commit mismatch")
    created_at = _aware_iso(payload.get("created_at"), "created_at")
    apply_expires_at = _aware_iso(payload.get("apply_expires_at"), "apply_expires_at")
    if not created_at < apply_expires_at <= created_at + timedelta(hours=24):
        raise ValueError("manifest apply window is invalid")
    if now < created_at:
        raise ValueError("manifest is not active yet")
    if now >= apply_expires_at:
        raise ValueError("manifest has expired")
    _aware_iso(payload.get("census_cutoff"), "census_cutoff")
    for label in ("census_sha256", "standing_policy_digest"):
        if _SHA_RE.fullmatch(payload.get(label) or "") is None:
            raise ValueError(f"manifest {label} is invalid")
    entries = payload.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError("disenrollment manifest entries are invalid")
    event_ids = [entry.get("event_id") for entry in entries if isinstance(entry, dict)]
    if len(event_ids) != len(entries) or event_ids != sorted(set(event_ids)):
        raise ValueError("manifest entries must have unique sorted event IDs")

    decisions = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != _MANIFEST_ENTRY_FIELDS:
            raise ValueError("manifest entry schema is invalid")
        entry_payload = {
            key: value for key, value in entry.items() if key != "entry_sha256"
        }
        if entry.get("entry_sha256") != _canonical_sha(entry_payload):
            raise ValueError("manifest entry digest mismatch")
        if (
            entry.get("classification") != "enrolled"
            or entry.get("reason_code") != ""
            or entry.get("owner") != models.RaceEventProjectionWriteOwner.DATA_SYNC
            or not isinstance(entry.get("source_identity_id"), int)
            or isinstance(entry.get("source_identity_id"), bool)
            or not isinstance(entry.get("owner_generation"), int)
            or isinstance(entry.get("owner_generation"), bool)
            or entry.get("owner_generation") < 1
            or _SHA_RE.fullmatch(entry.get("owner_manifest_sha256") or "") is None
            or _SHA_RE.fullmatch(entry.get("route_digest") or "") is None
            or _SHA_RE.fullmatch(entry.get("event_snapshot_sha256") or "") is None
        ):
            raise ValueError("disenrollment manifest entry admission is invalid")
        data_kinds = tuple(sorted(set(entry.get("data_kinds", ()))))
        if (
            not data_kinds
            or list(data_kinds) != entry.get("data_kinds")
            or any(kind not in models.RaceDataSyncDataKind.values for kind in data_kinds)
        ):
            raise ValueError("manifest entry data kinds are invalid")

        with transaction.atomic():
            models.RaceEventLifecycleControl.objects.select_for_update().filter(
                event_id=entry["event_id"]
            ).first()
            event = models.RaceEvent.objects.select_for_update().get(pk=entry["event_id"])
            control = (
                models.RaceEventProjectionControl.objects.select_for_update()
                .filter(event=event)
                .first()
            )
            tracking = (
                models.RaceEventLiveTracking.objects.select_for_update()
                .filter(event=event)
                .first()
            )
            enrollment = (
                models.RaceDataSyncEnrollment.objects.select_for_update()
                .filter(event=event)
                .first()
            )
            if tracking is not None:
                tuple(
                    models.RaceEventLiveProviderCheckpoint.objects.select_for_update()
                    .filter(tracking=tracking)
                    .order_by("source_key", "data_kind")
                )
            source = (
                models.RaceResultSourceIdentity.objects.select_for_update()
                .filter(pk=entry["source_identity_id"], event=event)
                .first()
            )
            route = StandingPolicyRoute(
                country_region=event.country_region,
                provider=entry["provider"],
                region_code=entry["region_code"],
                identity_namespace=entry["identity_namespace"],
                route_digest=entry["route_digest"],
                data_kinds=tuple(entry["data_kinds"]),
                enrollment_eligible=entry.get("enrollment_eligible", False),
                tiebreak_order=entry.get("tiebreak_order", 0),
            )
            snapshot = _event_snapshot(
                event=event,
                control=control,
                enrollment=enrollment,
                source=source,
                route=route,
            )
            if snapshot != entry["event_snapshot_sha256"]:
                decisions.append(
                    race_data_sync_control.ControlDecision(
                        "rejected",
                        "event_snapshot_drift",
                        event.pk,
                        control.owner_generation if control else 0,
                    )
                )
                continue
            decisions.append(
                race_data_sync_control.disenroll(
                    event_id=event.pk,
                    expected_manifest_sha256=entry["owner_manifest_sha256"],
                    expected_owner_generation=entry["owner_generation"],
                    now=now,
                )
            )
    return tuple(decisions)


class _MultisourceRejected(Exception):
    pass


class _LifecycleLockRetry(Exception):
    pass


def _lock_multisource_event(event_id):
    """必须在最外层事务起点调用；缺控制行竞争需重启整个事务。"""
    lifecycle = (
        models.RaceEventLifecycleControl.objects.select_for_update()
        .filter(event_id=event_id)
        .first()
    )
    event = models.RaceEvent.objects.select_for_update().get(pk=event_id)
    if (
        lifecycle is None
        and models.RaceEventLifecycleControl.objects.filter(event_id=event_id).exists()
    ):
        raise _LifecycleLockRetry()
    return event, lifecycle


def _multisource_manifest(
    enrollment,
    projection,
    policy,
    now,
    *,
    selected=None,
    alternate=None,
    check_runtime=True,
):
    from stable.services.race_data_source_adapters import canonical_sha

    bindings = list(
        enrollment.source_bindings.select_related("source_identity")
        .filter(state="active")
        .order_by("id")
    )
    old = enrollment.source_set_manifest
    selected = dict(selected if selected is not None else old.get("selected", {}))
    legal = []
    for binding in bindings:
        source = binding.source_identity
        route = policy.route_for(
            dict(
                provider=source.source_key,
                region=source.region_code,
                identity_namespace=source.identity_namespace,
            )
        )
        from stable.services.race_data_sync_admission import binding_admission_reason

        if not binding_admission_reason(
            binding=binding, route=route, now=now, check_runtime=check_runtime
        ):
            legal.append((route.tiebreak_order, binding))
    selected = {
        kind: pk
        for kind, pk in selected.items()
        if any(b.pk == pk and kind in b.capabilities for _, b in legal)
    }
    for _, binding in sorted(legal, key=lambda item: (item[0], item[1].pk)):
        for kind in binding.capabilities:
            selected.setdefault(kind, binding.pk)
    from stable.services.race_data_source_adapters import aware

    alternates = alternate if alternate is not None else old.get("alternate", {})
    alternates = {
        kind: item
        for kind, item in alternates.items()
        if isinstance(item, dict)
        and aware(item["expires_at"]) > now
        and any(
            b.pk == item.get("binding_id") and kind in b.capabilities for _, b in legal
        )
    }
    keys = list(
        models.RaceEventIdentityKey.objects.filter(event_id=enrollment.event_id)
        .order_by("namespace", "key_sha256")
        .values("namespace", "key_sha256", "key_payload")
    )
    value = dict(
        authority_version=2,
        event_id=enrollment.event_id,
        policy_digest=policy.digest,
        owner_generation=projection.owner_generation,
        enrollment_generation=enrollment.enrollment_generation,
        source_set_generation=enrollment.source_set_generation + 1,
        matcher_version="race-identity-v2",
        parent_sha256=enrollment.source_set_digest,
        identity_keys_sha256=canonical_sha(keys),
        selected=selected,
        bindings=[
            dict(
                id=b.pk,
                source_identity_id=b.source_identity_id,
                manifest_sha256=b.binding_manifest_sha256,
            )
            for b in bindings
        ],
        alternate=alternates,
    )
    enrollment.source_set_manifest = value
    enrollment.source_set_generation = value["source_set_generation"]
    enrollment.source_set_digest = canonical_sha(value)
    enrollment.save(
        update_fields=(
            "source_set_manifest",
            "source_set_generation",
            "source_set_digest",
            "updated_at",
        )
    )
    tracking = models.RaceEventLiveTracking.objects.get(event_id=enrollment.event_id)
    tracking.claim_generation += 1
    tracking.active_attempt_token = ""
    tracking.claim_expires_at = None
    tracking.lock_version += 1
    tracking.next_poll_at = race_data_sync_control._multisource_tracking_due(
        enrollment, tracking, selected, value["alternate"]
    )
    tracking.save()
    lifecycle = models.RaceEventLifecycleControl.objects.get(
        event_id=enrollment.event_id
    )
    manifest = dict(lifecycle.manifest_data or {})
    manifest["race_data_sync_v2"] = {
        "source_set_digest": enrollment.source_set_digest,
        "source_set_generation": enrollment.source_set_generation,
    }
    lifecycle.manifest_data = manifest
    lifecycle.save(update_fields=("manifest_data", "updated_at"))


def attach_multisource_observation(observation, *, policy, now, discovery_token=None, legacy_handoff=None, archive_receipt=None):
    """唯一赛事原子登记或挂接；失败全回滚，后到来源不重新授予 owner。"""
    from django.db import IntegrityError
    from urllib.parse import urlsplit
    from stable.services.race_data_source_adapters import canonical_sha, aware
    from stable.services.race_source_identity import (
        resolve_observation,
        identity_key,
        advisory_identity_locks,
        event_snapshot,
        MATCHER_VERSION,
    )

    Decision = race_data_sync_control.ControlDecision
    if (
        not getattr(settings, "RACE_DATA_MULTISOURCE_APPLY_ENABLED", False)
        or not settings.RACE_DATA_SYNC_ENABLED
    ):
        return Decision("rejected", "multisource_apply_disabled")
    route = policy.route_for(observation)
    if route is None or not policy.valid(now):
        return Decision("rejected", "multisource_policy_invalid")
    if route.provider not in getattr(
        settings, "RACE_DATA_SYNC_ENABLED_PROVIDERS", ()
    ) or route.region not in getattr(settings, "RACE_DATA_SYNC_ENABLED_REGIONS", ()):
        return Decision("rejected", "binding_runtime_disabled")
    match = resolve_observation(observation, route=route, now=now, archive_receipt=archive_receipt)
    if match.status != "exact":
        return Decision("rejected", match.reason or match.status)
    for attempt in range(3):
        try:
            with transaction.atomic():
                advisory_identity_locks(observation)
                event, lifecycle = _lock_multisource_event(match.event_id)
                now = max(now, timezone.now())
                if not policy.valid(now) or not route.valid(now):
                    raise _MultisourceRejected("multisource_policy_expired")
                if discovery_token:
                    lease = (event.source_refs or {}).get("source_discovery_v2", {})
                    if (
                        lease.get("token") != discovery_token
                        or not lease.get("lease_until")
                        or aware(lease["lease_until"]) <= now
                    ):
                        raise _MultisourceRejected("discovery_lease_stale")
                if (
                    route.provider not in settings.RACE_DATA_SYNC_ENABLED_PROVIDERS
                    or route.region not in settings.RACE_DATA_SYNC_ENABLED_REGIONS
                    or not settings.RACE_DATA_MULTISOURCE_APPLY_ENABLED
                ):
                    raise _MultisourceRejected("binding_runtime_disabled")
                if (
                    event.visibility_status != "published"
                    or event.status in ("cancelled", "postponed")
                    or blocking_multisource_manual_locks(event)
                    or (lifecycle and lifecycle.manual_pause_reason)
                ):
                    raise _MultisourceRejected("manual_or_visibility_block")
                if models.RaceEventLifecycleEnforceMembership.objects.filter(
                    event=event,
                    state="active",
                    registry__state="active",
                    registry__is_active=True,
                    registry__runtime_valid_until__gt=now,
                ).exists():
                    raise _MultisourceRejected("lifecycle_authority_conflict")
                projection, _ = models.RaceEventProjectionControl.objects.get_or_create(
                    event=event
                )
                projection = (
                    models.RaceEventProjectionControl.objects.select_for_update().get(
                        pk=projection.pk
                    )
                )
                if legacy_handoff is None and projection.write_owner not in ("unmanaged", "data_sync"):
                    raise _MultisourceRejected("writer_owner_conflict")
                tracking, _ = models.RaceEventLiveTracking.objects.get_or_create(
                    event=event
                )
                tracking = models.RaceEventLiveTracking.objects.select_for_update().get(
                    pk=tracking.pk
                )
                enrollment = (
                    models.RaceDataSyncEnrollment.objects.select_for_update()
                    .filter(event=event)
                    .first()
                )
                list(
                    models.RaceEventLiveProviderCheckpoint.objects.select_for_update()
                    .filter(tracking=tracking)
                    .order_by("pk")
                )
                if legacy_handoff is not None:
                    from .france_release_handoff import validate_handoff
                    if not ((route.provider, route.region)==("geny","france") or (route.provider,route.region,route.parser_version)==("the_racing_api","united_kingdom","uk-tra-paid-v1")):
                        raise _MultisourceRejected("handoff_route_scope")
                    try:
                        validate_handoff(event, legacy_handoff, region=route.region)
                    except ValueError as exc:
                        raise _MultisourceRejected(str(exc)) from exc
                elif enrollment:
                    if enrollment.authority_version != 2:
                        raise _MultisourceRejected("legacy_conversion_required")
                    if enrollment.state != "enrolled":
                        raise _MultisourceRejected("enrollment_not_active")
                    if enrollment.standing_policy_digest != policy.digest:
                        raise _MultisourceRejected("enrollment_policy_drift")
                    if (
                        enrollment.projection_owner_generation
                        != projection.owner_generation
                        or projection.write_owner != "data_sync"
                    ):
                        raise _MultisourceRejected("owner_cas_stale")
                elif projection.write_owner != "unmanaged":
                    raise _MultisourceRejected("owner_cas_stale")
                fresh = resolve_observation(observation, route=route, now=now, archive_receipt=archive_receipt)
                if fresh.status != "exact" or fresh.event_id != event.pk:
                    raise _MultisourceRejected("identity_drift")
                source_lookup = dict(
                    source_key=route.provider,
                    region_code=route.region,
                    identity_namespace=route.identity_namespace,
                    external_race_id=observation["external_race_id"],
                )
                source = (
                    models.RaceResultSourceIdentity.objects.select_for_update()
                    .filter(**source_lookup)
                    .first()
                )
                if source and source.event_id != event.pk:
                    raise _MultisourceRejected("identity_conflict")
                if source is None:
                    source = models.RaceResultSourceIdentity.objects.create(
                        **source_lookup,
                        event=event,
                        canonical_url=observation["canonical_url"],
                        host=urlsplit(observation["canonical_url"]).hostname,
                        identity_fields={"multisource_v2": observation},
                        review_status="approved",
                        terms_status="approved",
                        automation_allowed=True,
                        proof_network_allowed=True,
                        reviewed_at=now,
                        evidence_url=observation["canonical_url"],
                        evidence_sha256=observation["raw_sha256"],
                        valid_until=aware(route.valid_until),
                        registry_digest=route.digest,
                        result_authority=(
                            "official"
                            if route.source_class == "official_operator"
                            else "supplemental"
                        ),
                    )
                elif (
                    source.review_status != "approved"
                    or not source.automation_allowed
                    or source.terms_status != "approved"
                ):
                    raise _MultisourceRejected("source_not_admitted")
                if legacy_handoff is not None:
                    from .france_release_handoff import install_runner_crosswalk
                    try:
                        install_runner_crosswalk(event, source, observation, legacy_handoff)
                    except ValueError as exc:
                        raise _MultisourceRejected(str(exc)) from exc
                key = identity_key(observation)
                key_added = False
                if key:
                    existing = models.RaceEventIdentityKey.objects.filter(
                        namespace=key["namespace"], key_sha256=key["key_sha256"]
                    ).first()
                    if existing and (
                        existing.event_id != event.pk
                        or existing.key_payload != key["key_payload"]
                    ):
                        raise _MultisourceRejected("identity_conflict")
                    if existing is None:
                        models.RaceEventIdentityKey.objects.create(
                            event=event,
                            **key,
                            evidence=fresh.evidence,
                            matcher_version=MATCHER_VERSION,
                        )
                        key_added = True
                created = enrollment is None
                if created or legacy_handoff is not None:
                    evidence = canonical_sha(
                        {
                            "event": event_snapshot(event),
                            "match": fresh.evidence,
                            "policy": policy.digest,
                        }
                    )
                    projection.write_owner = "data_sync"
                    projection.owner_generation += 1
                    projection.owner_manifest_sha256 = evidence
                    projection.owner_changed_at = now
                    projection.save()
                    enrollment_values = dict(
                        event=event,
                        source_identity=source,
                        authority_version=2,
                        state="enrolled",
                        standing_policy_digest=policy.digest,
                        route_digest=route.digest,
                        event_snapshot_sha256=event_snapshot(event),
                        projection_owner_generation=projection.owner_generation,
                        enrollment_generation=projection.owner_generation,
                        manifest_sha256=evidence,
                        entry_sha256=evidence,
                        effective_at=now,
                        retired_at=None,
                        reason_code="",
                    )
                    if created:
                        enrollment = models.RaceDataSyncEnrollment.objects.create(**enrollment_values)
                    else:
                        for field, value in enrollment_values.items():
                            setattr(enrollment, field, value)
                        enrollment.save()
                        tracking.circuit_reason = ""
                        tracking.consecutive_failures = 0
                        tracking.stale_at = None
                binding = models.RaceDataSyncSourceBinding.objects.filter(
                    enrollment=enrollment, source_identity=source
                ).first()
                if binding:
                    if (
                        binding.state != "active"
                        or binding.route_digest != route.digest
                    ):
                        raise _MultisourceRejected("binding_drift")
                    if key_added:
                        _multisource_manifest(enrollment, projection, policy, now)
                        return Decision(
                            "attached", "", event.pk, enrollment.source_set_generation
                        )
                    return Decision(
                        "replay", "", event.pk, enrollment.source_set_generation
                    )
                # provider checkpoint namespace must remain unambiguous.
                if enrollment.source_bindings.filter(
                    source_identity__source_key=source.source_key, state="active"
                ).exists():
                    raise _MultisourceRejected("provider_namespace_conflict")
                manifest = dict(
                    event_id=event.pk,
                    source_identity_id=source.pk,
                    source_registry_digest=source.registry_digest,
                    route=route.payload,
                    route_digest=route.digest,
                    identity_evidence=fresh.evidence,
                    identity_evidence_sha256=canonical_sha(fresh.evidence),
                    policy_digest=policy.digest,
                )
                models.RaceDataSyncSourceBinding.objects.create(
                    enrollment=enrollment,
                    source_identity=source,
                    capabilities=route.capabilities,
                    route_digest=route.digest,
                    contract_digest=route.contract_digest,
                    proof_digest=route.proof_digest,
                    identity_evidence_sha256=canonical_sha(fresh.evidence),
                    binding_manifest=manifest,
                    binding_manifest_sha256=canonical_sha(manifest),
                    valid_until=aware(route.valid_until),
                )
                tracking.tracking_enabled = True
                tracking.next_poll_at = now
                tracking.save()
                for kind in route.capabilities:
                    models.RaceEventLiveProviderCheckpoint.objects.get_or_create(
                        tracking=tracking,
                        source_key=source.source_key,
                        data_kind=kind,
                        defaults={
                            "next_poll_at": race_data_sync_control.multisource_initial_poll_at(
                                event=event, kind=kind, now=now
                            ),
                            "contract_digest": route.contract_digest,
                            "registry_digest": route.digest,
                        },
                    )
                if lifecycle is None:
                    lifecycle = models.RaceEventLifecycleControl.objects.create(
                        event=event
                    )
                race_data_sync_control._establish_data_sync_lifecycle_evidence(
                    lifecycle=lifecycle,
                    event=event,
                    standing_policy_digest=policy.digest,
                    manifest_sha256=enrollment.manifest_sha256,
                    entry_sha256=enrollment.entry_sha256,
                    owner_generation=projection.owner_generation,
                    now=now,
                )
                _multisource_manifest(enrollment, projection, policy, now)
                return Decision(
                    "acquired" if created else "attached",
                    "",
                    event.pk,
                    enrollment.source_set_generation,
                )
        except _LifecycleLockRetry:
            continue
        except IntegrityError:
            # 整组回滚后重读，绝不留下半份 source/key/enrollment。
            if attempt == 2:
                return Decision("rejected", "identity_unique_conflict", match.event_id)
        except _MultisourceRejected as exc:
            return Decision("rejected", str(exc), match.event_id)
    return Decision("rejected", "identity_retry_exhausted", match.event_id)


def rebind_multisource_enrollment(*, event_id, policy, now, expected_route_digest, apply=False):
    """policy 扩版后把 enrolled v2 登记换绑到当前 policy 的新 route digest。

    逐场单事务、fail closed；identity 不变、不重建、不重抓网络。
    覆盖完整 digest 闭集：binding → enrollment → source set manifest（复用
    _multisource_manifest）→ checkpoint registry_digest → source/binding valid_until。
    """
    from stable.services.race_data_source_adapters import canonical_sha, aware, require_sha
    from stable.services.race_data_sync_admission import binding_admission_reason

    require_sha(expected_route_digest)
    with transaction.atomic():
        event, lifecycle = _lock_multisource_event(event_id)
        projection = models.RaceEventProjectionControl.objects.select_for_update().filter(event=event).first()
        tracking = models.RaceEventLiveTracking.objects.select_for_update().filter(event=event).first()
        enrollment = (
            models.RaceDataSyncEnrollment.objects.select_for_update()
            .filter(event=event)
            .first()
        )
        if enrollment is None or projection is None or tracking is None:
            raise ValueError("rebind_enrollment_missing")
        if lifecycle is None:
            raise ValueError("rebind_lifecycle_missing")
        if enrollment.authority_version != 2 or enrollment.state != "enrolled":
            raise ValueError("rebind_not_enrolled_v2")
        if not policy.valid(now):
            raise ValueError("rebind_policy_invalid")
        checkpoints = list(
            models.RaceEventLiveProviderCheckpoint.objects.select_for_update()
            .filter(tracking=tracking)
            .order_by("pk")
        )
        binding_rows = list(
            enrollment.source_bindings.filter(state="active").order_by("id")
        )
        locked_sources = {
            s.pk: s
            for s in models.RaceResultSourceIdentity.objects.select_for_update().filter(
                pk__in=[b.source_identity_id for b in binding_rows]
            ).order_by("pk")
        }
        bindings = list(
            enrollment.source_bindings.select_for_update()
            .select_related("source_identity")
            .filter(state="active")
            .order_by("id")
        )
        if not bindings:
            raise ValueError("rebind_no_active_binding")
        routes = {}
        for binding in bindings:
            source = binding.source_identity
            route = policy.route_for(
                dict(
                    provider=source.source_key,
                    region=source.region_code,
                    identity_namespace=source.identity_namespace,
                )
            )
            if route is None or not route.valid(now):
                raise ValueError("rebind_route_unavailable")
            if not route.permits_url(source.canonical_url):
                raise ValueError("rebind_identity_url_rejected")
            routes[binding.pk] = (source, route)
        changes = []
        new_route_digests = {routes[b.pk][1].digest for b in bindings}
        if len(new_route_digests) != 1:
            raise ValueError("rebind_route_ambiguous")
        new_route_digest = new_route_digests.pop()
        route_by_source = {source.source_key: route for source, route in routes.values()}
        historical_sources = set(
            models.RaceResultSourceIdentity.objects.filter(event=event)
            .exclude(source_key__in=route_by_source)
            .values_list("source_key", "registry_digest")
        )
        for checkpoint in checkpoints:
            if checkpoint.source_key not in route_by_source and (
                not checkpoint.registry_digest
                or (checkpoint.source_key, checkpoint.registry_digest) not in historical_sources
            ):
                raise ValueError("rebind_checkpoint_orphan")
        if enrollment.standing_policy_digest == policy.digest and all(
            b.route_digest == new_route_digest for b in bindings
        ):
            return {
                "event_id": event.pk,
                "action": "replay",
                "old_route_digest": expected_route_digest,
                "new_route_digest": new_route_digest,
                "bindings": [b.pk for b in bindings],
            }
        for binding in bindings:
            source, route = routes[binding.pk]
            if binding.route_digest != expected_route_digest:
                raise ValueError("rebind_baseline_drift")
            manifest = dict(
                event_id=event.pk,
                source_identity_id=source.pk,
                source_registry_digest=source.registry_digest,
                route=route.payload,
                route_digest=route.digest,
                identity_evidence=binding.binding_manifest.get("identity_evidence"),
                identity_evidence_sha256=binding.identity_evidence_sha256,
                policy_digest=policy.digest,
            )
            if canonical_sha(manifest["identity_evidence"]) != binding.identity_evidence_sha256:
                raise ValueError("rebind_evidence_drift")
            changes.append((binding, source, route, manifest))
        if not apply:
            transaction.set_rollback(True)
            return {
                "event_id": event.pk,
                "action": "dry_run",
                "old_route_digest": expected_route_digest,
                "new_route_digest": new_route_digest,
                "bindings": [b.pk for b, _, _, _ in changes],
            }
        for binding, source, route, manifest in changes:
            binding.capabilities = route.capabilities
            binding.route_digest = route.digest
            binding.contract_digest = route.contract_digest
            binding.proof_digest = route.proof_digest
            binding.binding_manifest = manifest
            binding.binding_manifest_sha256 = canonical_sha(manifest)
            binding.valid_until = aware(route.valid_until)
            binding.save(
                update_fields=(
                    "capabilities",
                    "route_digest",
                    "contract_digest",
                    "proof_digest",
                    "binding_manifest",
                    "binding_manifest_sha256",
                    "valid_until",
                    "updated_at",
                )
            )
            if source.valid_until is None or source.valid_until < aware(route.valid_until):
                source.valid_until = aware(route.valid_until)
                source.save(update_fields=("valid_until", "updated_at"))
            reason = binding_admission_reason(
                binding=binding, route=route, now=now, check_runtime=False
            )
            if reason:
                raise ValueError("rebind_contract_drift:" + reason)
        enrollment.standing_policy_digest = policy.digest
        enrollment.route_digest = new_route_digest
        enrollment.save(
            update_fields=("standing_policy_digest", "route_digest", "updated_at")
        )
        for checkpoint in checkpoints:
            route = route_by_source.get(checkpoint.source_key)
            if route is None:
                # 旧来源检查点留作历史证据；v2 调度仅领取当前有效绑定。
                continue
            checkpoint.registry_digest = route.digest
            checkpoint.contract_digest = route.contract_digest
            checkpoint.save(
                update_fields=("registry_digest", "contract_digest", "updated_at")
            )
        for source, route in routes.values():
            for kind in route.capabilities:
                models.RaceEventLiveProviderCheckpoint.objects.get_or_create(
                    tracking=tracking, source_key=source.source_key, data_kind=kind,
                    defaults={
                        "next_poll_at": race_data_sync_control.multisource_initial_poll_at(event=event, kind=kind, now=now),
                        "contract_digest": route.contract_digest,
                        "registry_digest": route.digest,
                    },
                )
        _multisource_manifest(enrollment, projection, policy, now)
        enrollment.refresh_from_db()
        selected = enrollment.source_set_manifest.get("selected", {})
        for binding, _, _, _ in changes:
            for kind in binding.capabilities:
                if selected.get(kind) != binding.pk:
                    raise ValueError("rebind_selection_lost")
        models.OperationLog.objects.create(
            admin=None,
            action_type="multisource_rebind",
            target_type="race_event",
            target_id=str(event.pk),
            detail=json.dumps(
                {
                    "event_id": event.pk,
                    "policy_digest": policy.digest,
                    "old_route_digest": expected_route_digest,
                    "new_route_digest": new_route_digest,
                    "bindings": [b.pk for b, _, _, _ in changes],
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
        )
        return {
            "event_id": event.pk,
            "action": "rebound",
            "old_route_digest": expected_route_digest,
            "new_route_digest": new_route_digest,
            "bindings": [b.pk for b, _, _, _ in changes],
        }


def build_multisource_coverage(*, now, policy, event_ids=None, exclude_result_recovery_window=False):
    """分母来自公开 canonical calendar；状态分类守恒，未知日期不补猜。"""
    from django.db.models import Q
    from stable.services.race_source_identity import normalize_name

    entries = []
    duplicates = models.RaceEventProductCanonicalLink.objects.filter(
        is_active=True
    ).values_list("duplicate_event_id", flat=True)
    queryset = (
        models.RaceEvent.objects.filter(visibility_status="published", divisions__isnull=True)
        .exclude(pk__in=duplicates)
        .filter(
            Q(local_date__isnull=True)
            | Q(
                local_date__range=(
                    now.date() - timedelta(days=9),
                    now.date() + timedelta(days=32),
                )
            )
        )
    )
    if event_ids is not None:
        queryset = queryset.filter(pk__in=event_ids)
    if exclude_result_recovery_window:
        from .result_coverage import result_recovery_window
        queryset = queryset.exclude(result_recovery_window(now, include_before_first=True))
    for event in queryset.select_related('race_data_sync_enrollment', 'lifecycle_control', 'projection_control').order_by("pk").iterator(chunk_size=200):
        routes = [
            r
            for r in policy.routes
            if r.country_region == event.country_region
            and normalize_name(event.racecourse)
            in {normalize_name(n) for names in r.venue_aliases.values() for n in names}
        ]
        reason = ""
        if not routes:
            reason = "unsupported_region"
        elif not event.local_date:
            reason = "missing_date"
        else:
            try:
                age = (
                    now.astimezone(ZoneInfo(event.timezone_name)).date()
                    - event.local_date
                ).days
            except (ValueError, KeyError):
                reason = "missing_timezone"
            else:
                if age < -30 or age > 7:
                    continue
        enrollment = getattr(event, 'race_data_sync_enrollment', None)
        lifecycle = getattr(event, 'lifecycle_control', None)
        control = getattr(event, 'projection_control', None)
        if not reason:
            if blocking_multisource_manual_locks(event) or (
                lifecycle and lifecycle.manual_pause_reason
            ):
                reason = "manual_pause"
            elif control and control.write_owner not in ("unmanaged", "data_sync"):
                reason = "owner_conflict"
            elif event.result_confirmed_at:
                reason = "confirmed"
            elif event.status in ("cancelled", "postponed"):
                reason = event.status
            elif enrollment and enrollment.state == "enrolled":
                reason = (
                    "enrolled"
                    if enrollment.authority_version == 2
                    else "legacy_enrolled"
                )
            else:
                reason = "enrollment_missing"
        entries.append(
            dict(
                event_id=event.pk,
                classification=reason,
                local_date=str(event.local_date or ""),
                routes=[r.digest for r in routes],
            )
        )
    counts = {}
    for entry in entries:
        counts[entry["classification"]] = counts.get(entry["classification"], 0) + 1
    return dict(total=len(entries), counts=counts, entries=entries)


def recover_legacy_rotated_multisource(*, event_id, policy, now):
    """恢复旧单源轮转误写的策略字段；只接受当前两份受审策略及完整v2收据。

    保留当前owner，只恢复原受审来源选择，不修任意漂移。事务内先恢复候选字段，再走完整准入；
    任一验证失败均回滚。自然发现调用，成功后由普通claim完成采集及发布。
    """
    from .race_data_source_adapters import canonical_sha, aware
    from .race_data_sync_admission import validate_multisource_admission

    Decision = race_data_sync_control.ControlDecision
    try:
        with transaction.atomic():
            event, lifecycle = _lock_multisource_event(event_id)
            projection = models.RaceEventProjectionControl.objects.select_for_update().filter(event=event).first()
            tracking = models.RaceEventLiveTracking.objects.select_for_update().filter(event=event).first()
            enrollment = models.RaceDataSyncEnrollment.objects.select_for_update().filter(event=event).first()
            if not enrollment or enrollment.authority_version != 2 or enrollment.standing_policy_digest == policy.digest:
                return Decision("unchanged", "", event_id)
            if not tracking or not tracking.tracking_enabled or not lifecycle or not projection:
                raise _MultisourceRejected("recovery_control_missing")
            if tracking.active_attempt_token and (tracking.claim_expires_at is None or tracking.claim_expires_at > now):
                raise _MultisourceRejected("active_claim_exists")
            legacy = parse_standing_policy(load_standing_policy_file(
                path=settings.RACE_DATA_SYNC_FUTURE_STANDING_POLICY_FILE,
                expected_sha256=settings.RACE_DATA_SYNC_FUTURE_STANDING_POLICY_SHA256,
            ))
            old_digest = enrollment.standing_policy_digest
            source = enrollment.source_identity
            legacy_route = next((r for r in legacy.routes if r.enrollment_eligible
                and r.country_region == event.country_region
                and (r.provider, r.region_code, r.identity_namespace, r.route_digest) ==
                    (source.source_key, source.region_code, source.identity_namespace, enrollment.route_digest)), None)
            if legacy_route is None or not legacy.valid_from <= now < legacy.valid_until:
                raise _MultisourceRejected("recovery_legacy_route_unproven")
            evidence = lifecycle.manifest_data.get("race_data_sync", {})
            manifest = enrollment.source_set_manifest
            if (old_digest != legacy.digest
                or not isinstance(manifest, dict)
                or canonical_sha(manifest) != enrollment.source_set_digest
                or manifest.get("policy_digest") != policy.digest
                or evidence != dict(standing_policy_digest=old_digest,
                    manifest_sha256=enrollment.manifest_sha256,
                    entry_sha256=enrollment.entry_sha256,
                    owner_generation=projection.owner_generation)):
                raise _MultisourceRejected("recovery_not_legacy_rotation")
            # 真实旧轮转会增加owner/enrollment代次但留下旧v2集合。
            # 仅接受同代或紧邻的一次轮转，先核对原v2收据再向当前owner重绑。
            old_source_set_digest = enrollment.source_set_digest
            generation = projection.owner_generation
            manifest_generation = manifest.get("owner_generation")
            if (manifest.get("enrollment_generation") != manifest_generation
                or manifest_generation not in (generation, generation - 1)
                or enrollment.enrollment_generation != generation
                or enrollment.projection_owner_generation != generation
                or projection.owner_manifest_sha256 != enrollment.manifest_sha256
                or manifest.get("source_set_generation") != enrollment.source_set_generation
                or lifecycle.manifest_data.get("race_data_sync_v2") != dict(
                    source_set_digest=old_source_set_digest,
                    source_set_generation=enrollment.source_set_generation)):
                raise _MultisourceRejected("recovery_generation_unproven")
            alternates = {kind: item for kind, item in manifest.get("alternate", {}).items()
                if aware(item["expires_at"]) > now}
            if manifest_generation != generation or alternates != manifest.get("alternate", {}):
                manifest = {**manifest, "alternate": alternates, "owner_generation": generation,
                    "enrollment_generation": generation,
                    "source_set_generation": enrollment.source_set_generation + 1,
                    "parent_sha256": old_source_set_digest}
                enrollment.source_set_manifest = manifest
                enrollment.source_set_generation = manifest["source_set_generation"]
                enrollment.source_set_digest = canonical_sha(manifest)
                enrollment.save(update_fields=("source_set_manifest", "source_set_generation", "source_set_digest", "updated_at"))
                lifecycle.manifest_data = {**lifecycle.manifest_data, "race_data_sync_v2": dict(
                    source_set_digest=enrollment.source_set_digest,
                    source_set_generation=enrollment.source_set_generation)}
                lifecycle.save(update_fields=("manifest_data", "updated_at"))
            checkpoints = list(models.RaceEventLiveProviderCheckpoint.objects.select_for_update()
                .filter(tracking=tracking).order_by("pk"))
            enrollment.standing_policy_digest = policy.digest
            enrollment.save(update_fields=("standing_policy_digest", "updated_at"))
            admission = validate_multisource_admission(event_id=event_id, now=now, policy=policy)
            if not admission.admitted:
                raise _MultisourceRejected(admission.reason_code)
            selected = manifest.get("selected", {})
            if not selected:
                raise _MultisourceRejected("recovery_selection_missing")
            active_bindings = set(selected.items()) | {
                (kind, item["binding_id"]) for kind, item in alternates.items()}
            for kind, binding_id in sorted(active_bindings):
                decision = validate_multisource_admission(event_id=event_id, now=now,
                    policy=policy, capability=kind, binding_id=binding_id)
                if not decision.admitted:
                    raise _MultisourceRejected(decision.reason_code)
                checkpoint = next((c for c in checkpoints
                    if c.source_key == decision.source.source_key and c.data_kind == kind), None)
                if checkpoint is None:
                    raise _MultisourceRejected("recovery_checkpoint_drift")
                if (checkpoint.contract_digest != decision.route.contract_digest
                    or checkpoint.registry_digest != decision.route.digest):
                    # 同provider旧轮转也会重写checkpoint，只接受当前旧路由可证明的精确值。
                    reason, old_route = race_data_sync_control.resolve_source_route_admission(
                        source=source, route_digest=enrollment.route_digest, data_kinds=(kind,), now=now)
                    if (reason or old_route is None or decision.source.pk != source.pk
                        or checkpoint.contract_digest != old_route.contract_digest
                        or checkpoint.registry_digest != old_route.registry_digest):
                        raise _MultisourceRejected("recovery_checkpoint_drift")
                    checkpoint.contract_digest = decision.route.contract_digest
                    checkpoint.registry_digest = decision.route.digest
                checkpoint.next_poll_at = race_data_sync_control.multisource_initial_poll_at(
                    event=event, kind=kind, now=now)
                checkpoint.lock_version += 1
                checkpoint.save(update_fields=("next_poll_at", "lock_version", "contract_digest", "registry_digest", "updated_at"))
            primary_kind = "result" if "result" in selected else sorted(selected)[0]
            primary = validate_multisource_admission(event_id=event_id, now=now, policy=policy,
                capability=primary_kind, binding_id=selected[primary_kind])
            enrollment.source_identity = primary.source
            enrollment.route_digest = primary.route.digest
            enrollment.save(update_fields=("source_identity", "route_digest", "updated_at"))
            lifecycle.manifest_data = {**lifecycle.manifest_data,
                "race_data_sync": {**evidence, "standing_policy_digest": policy.digest}}
            lifecycle.save(update_fields=("manifest_data", "updated_at"))
            tracking.claim_generation += 1
            tracking.lock_version += 1
            tracking.active_attempt_token = ""
            tracking.claim_expires_at = None
            tracking.next_poll_at = race_data_sync_control._multisource_tracking_due(
                enrollment, tracking, selected, manifest.get("alternate", {}))
            tracking.save()
            models.OperationLog.objects.create(admin=None, action_type="multisource_auto_recovery",
                target_type="race_event", target_id=str(event_id), detail=json.dumps(dict(
                    reason="legacy_rotation", old_policy_digest=old_digest,
                    policy_digest=policy.digest, old_source_set_digest=old_source_set_digest,
                    source_set_digest=enrollment.source_set_digest,
                    owner_generation=projection.owner_generation, next_poll_at=str(tracking.next_poll_at))))
            return Decision("recovered", "legacy_rotation", event_id, tracking.claim_generation)
    except (_MultisourceRejected, OSError, ValueError, TypeError) as exc:
        return Decision("rejected", str(exc), event_id)


from .race_collection_failures import attempt_scope


@attempt_scope
def discover_multisource_events(*, now, policy=None, fetcher=None, event_ids=None,
                               result_recovery=False, max_events=20,
                               exclude_result_recovery_window=False, _on_attempt=None):
    from stable.services.race_data_source_adapters import (
        load_multisource_policy,
        fetch_bound_observation,
        canonical_sha,
        aware,
    )
    from stable.services.race_data_sync_alerts import (
        resolve_multisource_policy_incident,
        stage_multisource_policy_incident,
    )
    import secrets
    from .race_collection_failures import reset_capture, failure_state, delay, safe_code

    if (
        not getattr(settings, "RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED", False)
        or not settings.RACE_DATA_SYNC_ENABLED
    ):
        return {"enabled": False, "reason": "disabled"}
    if result_recovery and not getattr(settings, 'RACE_DATA_RESULT_RECOVERY_ENABLED', False):
        return {"enabled": False, "reason": "recovery_disabled"}
    if not 0 <= max_events <= 20:
        raise ValueError('discovery_batch_invalid')
    if max_events == 0:
        return dict(enabled=True, attempted=0, outcomes=[], reason='budget_deferred')
    try:
        policy = policy or load_multisource_policy(now=now)
    except (ValueError, TypeError, OSError) as exc:
        # fail-closed 不变：仍拒绝登记，但留一条内部 incident 避免静默消失。
        stage_multisource_policy_incident(now=now, reason=str(exc))
        return {"enabled": True, "reason": "multisource_policy_unavailable"}
    resolve_multisource_policy_incident(now=now)
    coverage = build_multisource_coverage(now=now, policy=policy, event_ids=event_ids,
        exclude_result_recovery_window=exclude_result_recovery_window)
    # 抓取候选仍受 policy 窗口约束；告警由独立全公开赛事对账统一负责。
    # policy 到期或 provider 无路线时也不能缩小监控分母。
    eligible = [
        e
        for e in coverage["entries"]
        if e["classification"] in ("enrollment_missing", "enrolled")
        and (event_ids is None or e["event_id"] in event_ids)
    ]
    # 持久的最早 due 排序；identity-only、失败和预算延后仍记结果，不重复占据队首。
    events = list(
        models.RaceEvent.objects.filter(pk__in=[e["event_id"] for e in eligible])
    )
    events.sort(
        key=lambda e: (
            e.priority if event_ids is not None and getattr(settings, "RACE_DATA_RESULT_RECOVERY_ENABLED", False) else "",
            (e.source_refs or {})
            .get("source_discovery_v2", {})
            .get("next_poll_at", ""),
            e.pk,
        )
    )
    # 每桶内部保持持久due顺序，桶之间轮询，避免一个地区占满20场。
    from collections import defaultdict, deque

    entry_by_id = {row["event_id"]: row for row in eligible}
    buckets = defaultdict(deque)
    for event in events:
        regions = sorted(
            {
                r.region
                for r in policy.routes
                if r.digest in entry_by_id[event.pk]["routes"]
            }
        )
        buckets[tuple(regions)].append(event)
    bucket_keys = sorted(buckets)
    if bucket_keys:
        offset = now.minute % len(bucket_keys)
        bucket_keys = bucket_keys[offset:] + bucket_keys[:offset]
    events = []
    while any(buckets.values()):
        for key in bucket_keys:
            if buckets[key]:
                events.append(buckets[key].popleft())
    outcomes = []
    processed = 0
    for event in events:
        if processed >= max_events:
            outcomes.append(dict(event_id=event.pk, reason="budget_deferred"))
            continue
        try:
            token = secrets.token_hex(16)
            with transaction.atomic():
                models.RaceEventLifecycleControl.objects.select_for_update().filter(
                    event=event
                ).first()
                event = models.RaceEvent.objects.select_for_update().get(pk=event.pk)
                state = dict((event.source_refs or {}).get("source_discovery_v2", {}))
                stage_due = False
                if result_recovery:
                    from .result_coverage import recovery_schedule_reason
                    reason = recovery_schedule_reason(event, now)
                    if reason:
                        outcomes.append(dict(event_id=event.pk, reason=reason))
                        continue
                    if event.race_datetime:
                        boundary = event.race_datetime + timedelta(minutes=30 if now >= event.race_datetime + timedelta(minutes=30) else 15)
                        stage_due = not state.get('last_checked_at') or aware(state['last_checked_at']) < boundary
                # 补偿节点可以提前普通发现间隔，不能越过下面的逐来源 Retry-After。
                if state.get("next_poll_at") and aware(state["next_poll_at"]) > now and not stage_due:
                    outcomes.append(dict(event_id=event.pk, reason="not_due"))
                    continue
                if state.get("lease_until") and aware(state["lease_until"]) > now:
                    outcomes.append(dict(event_id=event.pk, reason="lease_active"))
                    continue
                state.update(
                    token=token, lease_until=(now + timedelta(seconds=90)).isoformat()
                )
                event.source_refs = {
                    **(event.source_refs or {}),
                    "source_discovery_v2": state,
                }
                event.save(update_fields=("source_refs", "updated_at"))
            if _on_attempt is not None:
                _on_attempt()
            processed += 1
            row = next(e for e in eligible if e["event_id"] == event.pk)
            routes = [
                r
                for r in policy.routes
                if r.digest in row["routes"]
                and r.capabilities
                and r.valid(now)
                and r.provider in settings.RACE_DATA_SYNC_ENABLED_PROVIDERS
                and r.region in settings.RACE_DATA_SYNC_ENABLED_REGIONS
            ]
            routes.sort(key=lambda r: (r.tiebreak_order, r.provider, r.region))
            all_routes = routes
            route_diagnostics = {k: v for k, v in state.get('failure_diagnostics', {}).items()
                                 if k in {r.digest for r in policy.routes}}
            def retry_not_before(route):
                diagnostic = route_diagnostics.get(route.digest, {})
                if diagnostic.get('resolved_at') or not diagnostic.get('retry_not_before'):
                    return None
                try:
                    return aware(diagnostic['retry_not_before'])
                except (TypeError, ValueError):
                    return None
            offset = state.get("route_cursor", 0) % max(1, len(routes))
            rotated = routes[offset:] + routes[:offset]
            routes = [r for r in rotated if retry_not_before(r) is None or retry_not_before(r) <= now][:2]
            recovery = recover_legacy_rotated_multisource(event_id=event.pk, policy=policy, now=now)
            results = []
            if recovery.action != "unchanged":
                results.append(dict(reason=recovery.reason_code, action=recovery.action))
                routes = []
            for route in routes:
                reset_capture()
                try:
                    if not settings.RACE_DATA_SYNC_ALLOW_NETWORK:
                        raise ValueError("network_disabled")
                    value = fetch_bound_observation(
                        event=event, route=route, now=now, fetcher=fetcher
                    )
                    if result_recovery:
                        with transaction.atomic():
                            current_event, _ = _lock_multisource_event(event.pk)
                            if recovery_schedule_reason(current_event, now):
                                raise ValueError('result_recovery_schedule_changed')
                            if current_event.race_datetime is None and not (
                                    value.get('result_phase') in ('official', 'corrected') and value.get('roster_complete') is True):
                                raise ValueError('not_published')
                            decision = attach_multisource_observation(value, policy=policy,
                                now=timezone.now(), discovery_token=token)
                    else:
                        decision = attach_multisource_observation(
                            value, policy=policy, now=timezone.now(), discovery_token=token
                        )
                    if decision.action not in {'acquired', 'attached', 'replay'}:
                        raise ValueError(decision.reason_code or 'identity_not_applied')
                    if route.digest in route_diagnostics:
                        route_diagnostics[route.digest] = {**route_diagnostics[route.digest], 'resolved_at': timezone.now().isoformat(), 'needs_attention': False}
                    results.append(
                        dict(
                            provider=route.provider,
                            reason=decision.reason_code or decision.action,
                        )
                    )
                except (ValueError, RuntimeError, OSError) as exc:
                    from .race_collection_failures import capture_exception
                    capture_exception(exc)
                    reason = safe_code(str(exc))
                    previous = route_diagnostics.get(route.digest, {})
                    failed_at = max(now, timezone.now())
                    diagnostic = failure_state(previous, reason=reason, now=failed_at, parser_version=route.parser_version)
                    supplied_retry = getattr(exc, 'retry_after', None)
                    if not isinstance(supplied_retry, datetime) or timezone.is_naive(supplied_retry):
                        supplied_retry = failed_at
                    diagnostic['retry_not_before'] = max(supplied_retry, failed_at + delay(reason,
                        attempts=diagnostic['category_attempts'] if diagnostic['category']=='network' else diagnostic['attempts'],
                        repeated=diagnostic['repeated_content'])).isoformat()
                    route_diagnostics[route.digest] = diagnostic
                    results.append(
                        dict(
                            provider=route.provider,
                            failure_diagnostic=diagnostic,
                            reason=(
                                reason
                                if re.fullmatch("[a-z0-9_-]{1,64}", reason)
                                else "source_parse_failed"
                            ),
                        )
                    )
            with transaction.atomic():
                models.RaceEventLifecycleControl.objects.select_for_update().filter(
                    event=event
                ).first()
                event = models.RaceEvent.objects.select_for_update().get(pk=event.pk)
                current = dict((event.source_refs or {}).get("source_discovery_v2", {}))
                if current.get("token") == token:
                    age = (
                        now.astimezone(ZoneInfo(event.timezone_name)).date()
                        - event.local_date
                    ).days
                    interval = (
                        timedelta(hours=6)
                        if age > 0
                        else (
                            timedelta(minutes=10)
                            if age == 0
                            else timedelta(hours=1 if age == -1 else 3)
                        )
                    )
                    next_due = now + interval
                    if result_recovery:
                        boundary = event.race_datetime + timedelta(minutes=30) if event.race_datetime else None
                        next_due = boundary if boundary and now < boundary else now + timedelta(minutes=10)
                    route_due = [retry_not_before(r) for r in all_routes]
                    if route_due and all(at is not None and at > now for at in route_due):
                        next_due = max(next_due, min(route_due))
                    current.update(
                        token="",
                        lease_until=None,
                        next_poll_at=next_due.isoformat(),
                        failure_diagnostics=route_diagnostics,
                        route_cursor=offset + len(routes),
                        last_outcomes=results,
                        last_checked_at=now.isoformat(),
                    )
                    event.source_refs = {
                        **(event.source_refs or {}),
                        "source_discovery_v2": current,
                    }
                    event.save(update_fields=("source_refs", "updated_at"))
            outcome = dict(event_id=event.pk, reason="checked", sources=results)
            if recovery.action != "unchanged":
                outcome.update(action=recovery.action, reason=recovery.reason_code)
            outcomes.append(outcome)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            if not result_recovery:
                raise
            from .result_coverage import coverage_failure
            outcomes.append(dict(event_id=event.pk, reason='recovery_data_error',
                **coverage_failure(exc, now=now, stage='discover_event', event_id=event.pk)))
    return dict(enabled=True, coverage=coverage, attempted=processed, outcomes=outcomes)
