"""历史候选入库与后台预览共享的名次解释。"""
from collections import Counter

from stable.models import RaceRunnerStatus
from stable.services.historical_race_detail_sources import PROVIDER_AUTHORITIES, SOURCE_NAME_TO_PROVIDER


NONFINISH = {
    RaceRunnerStatus.WITHDRAWN, RaceRunnerStatus.SCRATCHED, RaceRunnerStatus.NON_RUNNER,
    RaceRunnerStatus.DID_NOT_FINISH, RaceRunnerStatus.PULLED_UP, RaceRunnerStatus.UNSEATED_RIDER,
    RaceRunnerStatus.FELL, RaceRunnerStatus.REFUSED, RaceRunnerStatus.DISQUALIFIED, "brought_down",
}


def _rank(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not str(value).isascii() or not str(value).isdecimal() or int(value) < 1:
        raise ValueError("invalid_candidate_position")
    return int(value)


def historical_result_positions(items, source_name):
    """返回同顺序的新字典，保留逐行来源。已识别的历史适配器使用独立的排序键。"""
    provider = SOURCE_NAME_TO_PROVIDER.get(source_name)
    authority = "official" if source_name == "racing_australia_results" else PROVIDER_AUTHORITIES.get(provider)
    normalized = []
    for item in items:
        refs = item.get("source_refs") or {}
        if not isinstance(refs, dict):
            raise ValueError("invalid_candidate_source_refs")
        raw_official = item.get("official_finish_position", refs.get("official_finish_position"))
        raw_reported = item.get("reported_finish_position", refs.get("reported_finish_position"))
        has_rank_fields = any(key in obj for obj in (item, refs)
                              for key in ("reported_finish_position", "official_finish_position"))
        if not source_name and not has_rank_fields:
            raw_official = item.get("finish_position")
        status = item.get("running_status") or ""
        if status in NONFINISH:
            reported = official = None
        else:
            if source_name == "equibase_pdf_chart" and item.get("reported_finish_position") in (None, ""):
                raise ValueError("equibase_chart_requires_verified_fin_column")
            official = _rank(raw_official)
            reported = _rank(raw_reported) or official
            if source_name and authority != "official":
                official = None
            if source_name and any(p and p > len(items) for p in (official, reported)):
                raise ValueError("candidate_position_exceeds_field")
        clean_refs = dict(refs)
        if "official_finish_position" in clean_refs:
            clean_refs["official_finish_position"] = official
        normalized.append({**item, "source_refs": clean_refs, "reported_finish_position": reported, "official_finish_position": official,
                           "running_status": status})
    ranks = Counter(r["reported_finish_position"] for r in normalized if r["reported_finish_position"])
    all_positions_known = all(row["reported_finish_position"] is not None or row["running_status"] in NONFINISH
                              for row in normalized)
    if any(count > 1 for count in ranks.values()) and all_positions_known:
        next_rank = 1
        for rank, count in sorted(ranks.items()):
            if rank != next_rank:
                raise ValueError("invalid_position_after_dead_heat")
            next_rank += count
    for rank, count in ranks.items():
        if count > 1 and any(rank < other < rank + count for other in ranks):
            raise ValueError("invalid_position_after_dead_heat")
    for row in normalized:
        if ranks[row["reported_finish_position"]] > 1:
            row["running_status"] = RaceRunnerStatus.DEAD_HEAT
    return normalized
