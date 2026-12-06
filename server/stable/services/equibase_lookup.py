"""美国已赛场次缺赛果时，签发一次交互式官方成绩单查询。"""

from datetime import timedelta
import hashlib
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Now
from django.utils import timezone

from stable.models import HistoricalRaceEventTarget, OperationLog, RaceEvent, RaceLiveHostBudget
from stable.services.race_events import reserve_race_live_host_request
from stable.services.us_venues import VENUES


HOST = "www.equibase.com"
INTERVAL = timedelta(hours=1)
LEGACY_WEEKLY_INTERVAL_MS = 604_800_000


def official_chart_url(day, track, number):
    return (
        f"https://{HOST}/premium/chartEmb.cfm?track={track}&raceDate={day:%m/%d/%Y}&cy=USA&rn={number}"
    )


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
        return data
    return None


def lookup_identity(record):
    """返回候选赛场与已有场次绑定。遇到冲突保留缺口。"""
    if record.country_region != "united_states" or not record.local_date:
        return None
    target, event = _records(record)
    if target:
        if (
            target.expectation_status != "held"
            or target.resolution_status not in {"ready", "pending", "source_unavailable"}
            or target.module_statuses.get("results") == "complete"
        ):
            return None
        if (
            not event
            and RaceEvent.objects.filter(
                Q(edition_year=target.year) | Q(edition_year__isnull=True, year=target.year),
                race_series_id=target.race_series_id,
            ).exists()
        ):
            return None
    if event and (
        event.status != "finished"
        or event.results.filter(is_confirmed=True).exists()
        or event.divisions.exists()
        or event.canonical_product_links.filter(is_active=True).exists()
    ):
        return None
    course = record.racecourse.strip().casefold()
    tracks = [
        code
        for code, names in VENUES.items()
        if course in (code.casefold(), names[0].casefold(), names[1].casefold())
    ]
    numbers = set()
    for item in (target, event):
        if not item:
            continue
        if (
            item.country_region != record.country_region
            or item.local_date != record.local_date
            or item.racecourse.strip().casefold() != course
            or not isinstance(item.source_refs, dict)
        ):
            return None
        refs = item.source_refs
        binding = refs.get("us_target_v1") or {}
        if not isinstance(binding, dict) or (
            binding and binding.get("local_date") != record.local_date.isoformat()
        ):
            return None
        for venue in (refs.get("track_code"), binding.get("venue")):
            if venue:
                tracks = [code for code in tracks if code == venue]
        ref = refs.get("official_result_chart")
        for n in (
            binding.get("race_number"),
            binding.get("source_race_id") if binding.get("provider") != "nsa" else None,
            ref.get("race_number") if isinstance(ref, dict) else None,
        ):
            if n not in (None, ""):
                if not re.fullmatch(r"[0-9]{1,2}", str(n)) or not 1 <= int(n) <= 99:
                    return None
                numbers.add(int(n))
    if len(numbers) > 1:
        return None
    number = next(iter(numbers), None)
    eligible = []
    for code in tracks:
        today = timezone.localdate(timezone=ZoneInfo(VENUES[code][2]))
        if record.local_date < today or (event and record.local_date == today):
            eligible.append(code)
    return (eligible, int(number) if number else None) if eligible else None


@transaction.atomic
def reserve_chart(*, record, track, race_number, user):
    # 两个后台入口共用一个持久化主机预算；拒绝、重载和重启均不归还时隙。
    floor_ms = int(INTERVAL.total_seconds() * 1000)
    budgets = RaceLiveHostBudget.objects.select_for_update()
    budget, _ = budgets.get_or_create(host=HOST, defaults={"min_interval_ms": floor_ms})
    # 旧版七天预算按上次预约时刻换算；其他更严格的主机限制继续生效。
    if budget.min_interval_ms < floor_ms or budget.min_interval_ms == LEGACY_WEEKLY_INTERVAL_MS:
        if budget.next_allowed_at:
            budget.next_allowed_at += INTERVAL - timedelta(milliseconds=budget.min_interval_ms)
        budget.min_interval_ms = floor_ms
        budget.save(update_fields=["next_allowed_at", "min_interval_ms", "updated_at"])
    now = budgets.filter(pk=budget.pk).annotate(clock=Now()).values_list("clock", flat=True).get()
    decision = reserve_race_live_host_request(host=HOST, now=now)
    if not decision.reserved:
        return None, decision.next_allowed_at
    OperationLog.objects.create(
        admin=user,
        action_type="equibase_chart_lookup",
        target_type=record._meta.model_name,
        target_id=str(record.pk),
        detail=f"{track} {record.local_date} Race {race_number}",
    )
    return official_chart_url(record.local_date, track, race_number), None
