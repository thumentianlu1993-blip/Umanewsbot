"""美国已赛场次缺赛果时，按已绑定场次自动补查官方成绩单。"""

from datetime import datetime, timedelta
import hashlib
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models.functions import Now
from django.utils import timezone

from stable.models import (
    HistoricalRaceEventTarget,
    OperationLog,
    RaceEvent,
    RaceLiveHostBudget,
    RaceResultObservation,
)
from stable.services.race_events import reserve_race_live_host_request
from stable.services.us_venues import VENUES


HOST = "www.equibase.com"
HOST_CD = timedelta(minutes=30)
RACE_CD = timedelta(hours=1)


def official_chart_url(day, track, number):
    return f"https://{HOST}/premium/chartEmb.cfm?track={track}&raceDate={day:%m/%d/%Y}&cy=USA&rn={number}"


def _records(record):
    if isinstance(record, HistoricalRaceEventTarget):
        return record, record.event
    return getattr(record, "historical_target", None), record


def _chart_url_key(url):
    parsed = urlsplit(url)
    return (
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        parse_qs(parsed.query, keep_blank_values=True),
        parsed.fragment,
    )


def archived_chart(record, track, race_number):
    refs = [
        item.source_refs["official_result_chart"]
        for item in _records(record)
        if item and item.source_refs.get("official_result_chart")
    ]
    if not refs:
        return None
    day = record.local_date
    code = track.lower()
    accepted_urls = {
        official_chart_url(day, track, race_number),
        f"https://{HOST}/static/chart/{day.year}/usa/{code}/{day:%Y%m%d}-usa-{code}-{race_number}-d.standard.pdf",
    }
    for spelling in (day.strftime("%m/%d/%Y"), f"{day.month}/{day.day}/{day.year}"):
        accepted_urls.add(
            f"https://{HOST}/premium/eqbPDFChartPlus.cfm?RACE={race_number}&BorP=P&TID={track}&CTRY=USA&DT={spelling}&DAY=D&STYLE=EQB"
        )
    accepted_keys = [_chart_url_key(candidate) for candidate in accepted_urls]
    digests = set()
    fetched_times = []
    for ref in refs:
        if isinstance(ref, str):
            ref = {"url": ref, "provider": "equibase"}
        if (
            not isinstance(ref, dict)
            or ref.get("provider") != "equibase"
            or not isinstance(ref.get("url"), str)
            or _chart_url_key(ref["url"]) not in accepted_keys
        ):
            raise ValueError("留存成绩单的来源或场次与本次查询不符。")
        if "sha256" in ref:
            digest = ref["sha256"]
            if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("留存成绩单的文件摘要无效。")
            digests.add(digest)
            stamp = ref.get("fetched_at") or ref.get("observed_at")
            if stamp:
                if not isinstance(stamp, str):
                    raise ValueError("equibase_archive_clock")
                acquired = datetime.fromisoformat(stamp)
                if timezone.is_naive(acquired):
                    raise ValueError("equibase_archive_clock")
                fetched_times.append((acquired, ref["url"]))
    if not digests:
        return None
    if len(digests) != 1:
        raise ValueError("关联记录的成绩单摘要不一致，请核对原件。")
    digest = digests.pop()
    for root in settings.RACE_DATA_RAW_ARTIFACT_ROOTS:
        path = Path(root) / "equibase" / (digest + ".pdf")
        try:
            with path.open("rb") as file:
                data = file.read(8 * 1024 * 1024 + 1)
        except FileNotFoundError:
            continue
        if (
            len(data) > 8 * 1024 * 1024
            or not data.startswith(b"%PDF-")
            or hashlib.sha256(data).hexdigest() != digest
        ):
            raise ValueError("留存成绩单未通过文件校验，请检查原件。")
        if not fetched_times:
            return None
        stamp, url = max(fetched_times)
        return data, stamp, url
    return None


def pdf_url(day, track, number):
    code = track.lower()
    return f"https://{HOST}/static/chart/{day.year}/usa/{code}/{day:%Y%m%d}-usa-{code}-{number}-d.standard.pdf"


def chart_target(event, now, external_id=None):
    from .race_public_time import public_time

    if (
        event.country_region != "united_states"
        or event.status not in {"scheduled", "running", "finished"}
        or event.result_confirmed_at
        or not event.local_date
    ):
        return None
    refs = event.source_refs or {}
    binding = refs.get("us_target_v1") or {}
    if binding.get("provider") == "gulfstream_2027":
        return None  # 新赛历登记不授予 Equibase 权限。
    track = binding.get("venue")
    if (
        track not in VENUES
        or not binding.get("candidate_key")
        or not isinstance(binding.get("race_name"), str) or not binding["race_name"].strip()
        or binding.get("local_date") != str(event.local_date)
        or refs.get("track_code", track) != track
        or event.timezone_name != VENUES[track][2]
    ):
        return None
    numbers = [binding.get("race_number")]
    if binding.get("provider") != "nsa":
        numbers.append(binding.get("source_race_id"))
    linked = getattr(event, "historical_target", None)
    if linked:
        other = (linked.source_refs or {}).get("us_target_v1") or {}
        if (linked.local_date != event.local_date or linked.country_region != event.country_region
                or linked.racecourse.strip().casefold() != event.racecourse.strip().casefold()
                or linked.expectation_status != "held" or linked.module_statuses.get("results") == "complete"
                or other.get("local_date", str(event.local_date)) != str(event.local_date)
                or other.get("venue", track) != track or linked.source_refs.get("track_code", track) != track):
            return None
        if other.get("provider") == binding.get("provider") == "nsa":
            book_ids = {str(b.get("book_race_id") or b.get("source_race_id") or "").split(":")[0]
                        for b in (binding, other)} - {""}
            if len(book_ids) > 1:
                return None
        numbers.append(other.get("race_number"))
        if other.get("provider") != "nsa":
            numbers.append(other.get("source_race_id"))
    for record in (event, linked):
        receipt = (record.source_refs or {}).get("official_result_chart") if record else None
        if isinstance(receipt, dict):
            numbers.append(receipt.get("race_number"))
    if external_id:
        code, sep, number = external_id.rpartition(":")
        if sep != ":" or code != f"{track}:{event.local_date}":
            return None
        numbers.append(number)
    numbers = {str(n) for n in numbers if n not in (None, "")}
    if len(numbers) != 1 or not re.fullmatch("[1-9][0-9]?", next(iter(numbers))):
        return None
    number = int(numbers.pop())
    start = public_time(event).instant
    finish = start + timedelta(minutes=5) if start else None
    # 已验证的美国赛果元数据有实际开跑时刻和冠军用时，可还原完赛时刻。
    meta = refs.get("us_race_metadata") or {}
    if meta.get(
        "external_race_id"
    ) == f"{track}:{event.local_date}:{number}" and meta.get("off_time"):
        from .us_basic_fields import winning_duration
        elapsed = winning_duration(meta.get("winning_time"))
        try:
            off = datetime.fromisoformat(meta["off_time"])
        except (TypeError, ValueError):
            return None
        if timezone.is_naive(off) or off.astimezone(ZoneInfo(event.timezone_name)).date() != event.local_date:
            return None
        start = off
        duration = timedelta(seconds=float(elapsed)) if elapsed is not None else timedelta(minutes=5)
        finish = start + duration
    if (
        not finish
        or now < finish + timedelta(minutes=30)
        or now >= (start or finish) + timedelta(days=7)
        or event.results.exists()
        or RaceResultObservation.objects.filter(source_identity__event=event,
            normalized_payload__external_race_id=f"{track}:{event.local_date}:{number}",
            primary_revisions__kind="result", primary_revisions__event=event,
            result_phase__in=("official", "corrected"), field_provenance__roster_complete=True,
            normalized_payload__race_status="complete", error_code="").exists()
        or event.divisions.exists()
        or event.canonical_product_links.filter(is_active=True).exists()
    ):
        return None
    return track, number


def database_now():
    return (
        RaceLiveHostBudget.objects.filter(host=HOST)
        .annotate(clock=Now())
        .values_list("clock", flat=True)
        .get()
    )


@transaction.atomic
def reserve_chart(event, track, number, *, validate_claim=None):
    from .race_pre_race import JraFetchError

    if validate_claim:
        validate_claim()
    budgets = RaceLiveHostBudget.objects.select_for_update()
    floor = int(HOST_CD.total_seconds() * 1000)
    budget, _ = budgets.get_or_create(host=HOST, defaults={"min_interval_ms": floor})
    expected_day, expected_binding = (
        event.local_date,
        event.source_refs.get("us_target_v1"),
    )
    expected_course = event.racecourse
    event = RaceEvent.objects.select_for_update().get(pk=event.pk)
    now = database_now()
    if (
        event.local_date != expected_day
        or event.source_refs.get("us_target_v1") != expected_binding
        or event.racecourse != expected_course
    ):
        raise JraFetchError("equibase_no_longer_due")
    occurrence = f"{track}:{event.local_date}:{number}"
    if chart_target(event, now, occurrence) != (track, number):
        raise JraFetchError("equibase_no_longer_due")
    detail = f"{track} {event.local_date} Race {number}"
    logs = OperationLog.objects.filter(action_type="equibase_chart_lookup")
    previous = (
        logs.filter(detail=detail, created_at__gt=now - RACE_CD)
        .order_by("-created_at")
        .first()
    )
    if budget.min_interval_ms in (3600000, 604800000) or budget.min_interval_ms < floor:
        # 仅缩短能对应旧版预约的截止时间；保留来源 Retry-After 和熔断。
        last = logs.order_by("-created_at").first()
        if (
            last
            and budget.next_allowed_at
            and abs(
                (
                    budget.next_allowed_at
                    - last.created_at
                    - timedelta(milliseconds=budget.min_interval_ms)
                ).total_seconds()
            )
            < 1
        ):
            budget.next_allowed_at = last.created_at + HOST_CD
        budget.min_interval_ms = floor
        budget.save(update_fields=["min_interval_ms", "next_allowed_at", "updated_at"])
    if previous:
        deadline = max(
            stamp
            for stamp in (
                previous.created_at + RACE_CD,
                budget.next_allowed_at,
                budget.circuit_open_until,
            )
            if stamp
        )
        raise JraFetchError("equibase_cooldown", deadline)
    decision = reserve_race_live_host_request(host=HOST, now=now)
    if not decision.reserved:
        raise JraFetchError("equibase_cooldown", decision.next_allowed_at)
    OperationLog.objects.create(
        action_type="equibase_chart_lookup",
        target_type="raceevent",
        target_id=str(event.pk),
        detail=detail,
        created_at=now,
    )
    return decision


def _enabled(route):
    from .race_priority import priority_transport_active

    return (
        settings.RACE_DATA_SYNC_US_EQUIBASE_RESULTS_ENABLED
        and settings.RACE_DATA_SYNC_ENABLED
        and settings.RACE_DATA_SYNC_ALLOW_NETWORK
        and settings.RACE_DATA_MULTISOURCE_APPLY_ENABLED
        and route.provider == "us_racing"
        and route.region == "united_states"
        and route.provider in settings.RACE_DATA_SYNC_ENABLED_PROVIDERS
        and route.region in settings.RACE_DATA_SYNC_ENABLED_REGIONS
        and route.valid(timezone.now())
        and priority_transport_active(provider=route.provider, region=route.region)
    )


def fallback_observation(event, route, source, claim, catalogue_target=None):
    from .equibase_chart import parse_pdf, title_key
    from .race_pre_race import _fetch_bounded_html

    if not claim or not source or not _enabled(route):
        return None
    now = timezone.now()
    target = chart_target(event, now, source.external_race_id)
    if not target:
        return None
    track, number = target
    from .race_source_identity import normalize_name

    aliases = {normalize_name(name) for name in route.venue_aliases.get(track, [])}
    if normalize_name(event.racecourse) not in aliases or route.timezone != event.timezone_name:
        return None
    binding = event.source_refs["us_target_v1"]
    url = pdf_url(event.local_date, track, number)
    if not route.permits_url(url):
        return None
    card = list(event.runners.values_list("horse_number", "horse_name"))
    from .race_data_source_adapters import canonical_sha
    from .us_flat_results import horse_key

    if card and (any(not re.fullmatch(r"[1-9][0-9]*[A-Za-z]?", str(n)) or not horse_key(name) for n, name in card)
            or len({horse_key(name) for _, name in card}) != len(card)
            or len({str(n) for n, _ in card}) != len(card)):
        return None

    catalogue_sources, counts, winners = {}, set(), set()
    for key, target_info in (("bound_catalogue", binding), ("catalogue", catalogue_target)):
        if not target_info or target_info.get("provider") != "toba":
            continue
        if (any(binding.get(k) != target_info.get(k) for k in ("provider", "venue", "local_date"))
                or (target_info.get("candidate_key") != binding.get("candidate_key") and str(target_info.get("source_race_id")) != str(number))
                or target_info.get("source_race_id") and str(target_info["source_race_id"]) != str(number)
                or title_key(track, binding["race_name"]) != title_key(track, target_info["race_name"])):
            raise ValueError("equibase_catalogue_identity")
        catalogue_url = target_info.get("source_url")
        sha = target_info.get("raw_sha256", "")
        if (catalogue_url != f"https://toba.org/graded-stakes/{event.local_date.year}-races/"
                or not route.permits_url(catalogue_url) or not re.fullmatch("[0-9a-f]{64}", str(sha))):
            continue
        count_raw, winner_raw = target_info.get("field_size_raw"), target_info.get("winner")
        if count_raw:
            if not re.fullmatch(r"[1-9][0-9]?", str(count_raw)):
                raise ValueError("equibase_catalogue_count")
            counts.add(int(count_raw))
        if winner_raw:
            winners.add(winner_raw)
        if (count_raw or winner_raw) and not any(receipt["sha256"] == sha for receipt in catalogue_sources.values()):
            catalogue_sources[key] = {"url": catalogue_url, "sha256": sha, "starter_count": count_raw, "winner": winner_raw}
    from .us_flat_results import same_horse_name
    if len(counts) > 1 or any(not same_horse_name(a, b) for a in winners for b in winners):
        raise ValueError("equibase_catalogue_conflict")
    count = next(iter(counts), None)
    if not card and not count:
        return None
    archive = archived_chart(event, track, number)
    acquisition_url = url
    if archive and now - timedelta(hours=24) <= archive[1] <= now:
        raw, observed, acquisition_url = archive
    else:

        def validate(candidate):
            if candidate != url:
                raise ValueError("equibase_chart_url")

        @transaction.atomic
        def validate_claim():
            from .race_data_sync_control import lock_and_validate_race_data_sync_claim_for_apply
            from .race_data_source_adapters import claim_binding

            current = timezone.now()
            _, locked = lock_and_validate_race_data_sync_claim_for_apply(
                claim=claim, now=current, required_data_kinds=("result",))
            if not locked or locked.event.pk != event.pk:
                from .race_pre_race import JraFetchError
                raise JraFetchError("equibase_claim_changed")
            binding_now, route_now = claim_binding(claim, now=current)
            if binding_now.source_identity_id != source.pk or route_now.digest != route.digest or not _enabled(route_now):
                from .race_pre_race import JraFetchError
                raise JraFetchError("equibase_claim_changed")

        raw = _fetch_bounded_html(
            url,
            now=now,
            provider=route.provider,
            region=route.region,
            validator=validate,
            enabled=lambda: _enabled(route),
            binary=True,
            pdf_only=True,
            before_send=validate_claim,
            reserve_request=lambda host: reserve_chart(event, track, number, validate_claim=validate_claim),
        )
        observed = raw.observed_at
    rows, winning = parse_pdf(
        raw,
        day=event.local_date,
        track=track,
        number=number,
        race_name=binding["race_name"],
        card=card,
        starter_count=count,
    )
    if count and sum(r["status"] != "scratched" for r in rows) != count:
        raise ValueError("equibase_catalogue_count_mismatch")
    chart_winners = [r for r in rows if r["reported_finish_position"] == 1]
    if any(not any(same_horse_name(w, r["horse_name"]) and same_horse_name(w, r["field_provenance"]["chart_horse_name"]) for r in chart_winners) for w in winners):
        raise ValueError("equibase_catalogue_winner_mismatch")
    digest = hashlib.sha256(raw).hexdigest()
    evidence = {"url": acquisition_url, "sha256": digest, "fetched_at": observed.isoformat()}
    for row in rows:
        row["field_provenance"].update(source_url=acquisition_url, source_sha256=digest)
    proof = {}
    observation_sha = digest
    if count:
        sources = {"chart": evidence, **catalogue_sources}
        observation_sha = canonical_sha(
            {key: doc["sha256"] for key, doc in sources.items()}
        )
        proof = dict(
            kind="us_independent_final_roster",
            sources=sources,
            row_count=len(rows),
            runner_count=int(count),
            roster_sha256=canonical_sha([(r["number"], r["horse_name"]) for r in rows]),
        )
    return dict(
        provider=route.provider,
        region=route.region,
        operator=route.operator,
        identity_namespace=route.identity_namespace,
        parser_version=route.parser_version,
        external_race_id=source.external_race_id,
        canonical_url=url,
        acquisition_url=acquisition_url,
        local_date=str(event.local_date),
        venue_key=track,
        timezone=route.timezone,
        meeting_session="single",
        race_number=str(number),
        raw_names=[binding["race_name"]],
        off_time="",
        result_source="equibase",
        result_phase="official",
        roster=rows,
        roster_complete=True,
        raw_sha256=observation_sha,
        roster_evidence=proof,
        fetched_at=observed.isoformat(),
        us_race_metadata=dict(
            external_race_id=source.external_race_id,
            local_date=str(event.local_date),
            winning_time=winning,
            source_url=acquisition_url,
            source_sha256=digest,
            observed_at=observed.isoformat(),
            field_sources={"winning_time": evidence} if winning else {},
        ),
    )
