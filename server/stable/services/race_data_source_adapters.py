"""多来源协议与独立于 legacy roster 的版本化准入策略。

策略只能由固定 SHA 文件加载；站点存在或解析器存在均不授予网络权限。
"""

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from django.conf import settings

from .race_collection_failures import attempt_scope

KINDS = ("race_time", "racecard", "result")
REGIONS = (
    "japan_jra",
    "japan_nar",
    "hong_kong",
    "united_kingdom",
    "ireland",
    "france",
    "united_states",
)


def canonical_sha(value):
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def aware(value):
    value = (
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        if isinstance(value, str)
        else value
    )
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError("aware_timestamp_required")
    return value


def require_sha(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("invalid_sha256")
    return value


@dataclass(frozen=True)
class SourceRoute:
    payload: dict
    digest: str

    def __getattr__(self, key):
        try:
            return self.payload[key]
        except KeyError:
            raise AttributeError(key) from None

    def permits_url(self, url):
        try:
            p = urlsplit(url)
            return (
                p.scheme == "https"
                and not p.username
                and not p.password
                and not p.fragment
                and p.port in (None, 443)
                and p.hostname in self.allowed_hosts
                and not re.search(r"%2f|%5c|%2e|\\|/\.\.", p.path, re.I)
                and any(
                    p.path.startswith(prefix) for prefix in self.allowed_path_prefixes
                )
            )
        except (ValueError, TypeError):
            return False

    def valid(self, now):
        return aware(self.valid_from) <= now < aware(self.valid_until)


@dataclass(frozen=True)
class MultisourcePolicy:
    payload: dict
    digest: str
    routes: tuple

    def route_for(self, observation):
        return next(
            (
                r
                for r in self.routes
                if all(
                    observation.get(k) == getattr(r, k)
                    for k in ("provider", "region", "identity_namespace")
                )
            ),
            None,
        )

    def valid(self, now):
        return (
            aware(self.payload["valid_from"])
            <= now
            < aware(self.payload["valid_until"])
        )


def parse_multisource_policy(value, *, now):
    aware(now)
    if (
        not isinstance(value, dict)
        or set(value)
        != {"schema_version", "policy_id", "valid_from", "valid_until", "routes"}
        or value["schema_version"] != 3
    ):
        raise ValueError("multisource_policy_schema")
    if not value["policy_id"] or not aware(value["valid_from"]) <= now < aware(
        value["valid_until"]
    ):
        raise ValueError("multisource_policy_expired")
    routes = []
    seen = set()
    required = {
        "provider",
        "region",
        "country_region",
        "identity_namespace",
        "operator",
        "source_class",
        "capabilities",
        "allowed_hosts",
        "allowed_path_prefixes",
        "parser_version",
        "contract_digest",
        "proof_digest",
        "terms_sha256",
        "automation_allowed",
        "proof_network_allowed",
        "valid_from",
        "valid_until",
        "tiebreak_order",
        "venue_aliases",
        "timezone",
    }
    if not isinstance(value["routes"], list) or not 1 <= len(value["routes"]) <= 64:
        raise ValueError("multisource_policy_routes")
    for raw in value["routes"]:
        if (
            not isinstance(raw, dict)
            or not required <= set(raw)
            or set(raw) - required - {"discovery_urls"}
        ):
            raise ValueError("multisource_route_schema")
        row = json.loads(json.dumps(raw))
        ZoneInfo(row["timezone"])
        key = tuple(row[k] for k in ("provider", "region", "identity_namespace"))
        if key in seen or row["region"] not in REGIONS:
            raise ValueError("multisource_route_duplicate_or_region")
        seen.add(key)
        for k in ("provider", "identity_namespace", "operator", "parser_version"):
            if not isinstance(row[k], str) or not re.fullmatch(
                r"[a-zA-Z0-9_.:-]{1,64}", row[k]
            ):
                raise ValueError("multisource_route_identifier")
        if (
            row["provider"] == "the_racing_api"
            and row["source_class"] != "licensed_api"
        ):
            raise ValueError("multisource_tra_source_class")
        if row["source_class"] not in (
            "official_operator",
            "licensed_api",
            "trusted_publisher",
        ):
            raise ValueError("multisource_source_class")
        if (
            row["automation_allowed"] is not True
            or row["proof_network_allowed"] is not True
        ):
            raise ValueError("multisource_route_not_approved")
        for k in ("contract_digest", "proof_digest", "terms_sha256"):
            require_sha(row[k])
        if not aware(row["valid_from"]) < aware(row["valid_until"]):
            raise ValueError("multisource_route_validity")
        if not isinstance(row["tiebreak_order"], int) or isinstance(
            row["tiebreak_order"], bool
        ):
            raise ValueError("multisource_route_order")
        if (
            not isinstance(row["capabilities"], list)
            or len(set(row["capabilities"])) != len(row["capabilities"])
            or any(k not in KINDS for k in row["capabilities"])
        ):
            raise ValueError("multisource_capabilities")
        if not row["allowed_hosts"] or any(
            not re.fullmatch(r"[a-z0-9.-]+", x) or "." not in x
            for x in row["allowed_hosts"]
        ):
            raise ValueError("multisource_hosts")
        if not row["allowed_path_prefixes"] or any(
            not x.startswith("/") or x == "/" for x in row["allowed_path_prefixes"]
        ):
            raise ValueError("multisource_paths")
        if (
            not isinstance(row["venue_aliases"], dict)
            or not row["venue_aliases"]
            or any(
                not isinstance(v, list) or not v for v in row["venue_aliases"].values()
            )
        ):
            raise ValueError("multisource_venues")
        row["capabilities"] = sorted(row["capabilities"])
        route = SourceRoute(row, canonical_sha(row))
        urls = row.get("discovery_urls", [])
        if (
            not isinstance(urls, list)
            or len(urls) > 4
            or any(not route.permits_url(u) for u in urls)
        ):
            raise ValueError("multisource_discovery_urls")
        routes.append(route)
    return MultisourcePolicy(
        json.loads(json.dumps(value)), canonical_sha(value), tuple(routes)
    )


def load_multisource_policy(*, now):
    from stable.services.race_data_sync_control import _read_reviewed_json
    from pathlib import Path

    if not Path(
        getattr(settings, "RACE_DATA_MULTISOURCE_POLICY_FILE", "")
    ).is_absolute():
        raise ValueError("multisource_policy_absolute_path_required")
    expected = require_sha(getattr(settings, "RACE_DATA_MULTISOURCE_POLICY_SHA256", ""))
    value, digest = _read_reviewed_json(
        getattr(settings, "RACE_DATA_MULTISOURCE_POLICY_FILE", ""),
        label="multisource_policy",
    )
    if digest != expected:
        raise ValueError("multisource_policy_sha_mismatch")
    return parse_multisource_policy(value, now=now)


_JRA_VENUE_CODES = {
    "01": "札幌",
    "02": "函館",
    "03": "福島",
    "04": "新潟",
    "05": "東京",
    "06": "中山",
    "07": "中京",
    "08": "京都",
    "09": "阪神",
    "10": "小倉",
}


def jra_cname_identity(url):
    """CNAME首组01/10是展示模式；强身份保留其余全部定长赛事字段。"""
    from urllib.parse import parse_qs

    parsed = urlsplit(url)
    values = parse_qs(parsed.query, keep_blank_values=True).get("CNAME", [])
    kind = {"/JRADB/accessD.html": "dde", "/JRADB/accessS.html": "sde"}.get(parsed.path)
    match = (
        re.fullmatch(
            rf"pw01{kind}(\d{{2}})(\d{{2}})(\d{{4}})(\d{{2}})(\d{{2}})(\d{{2}})(\d{{8}})/[A-Fa-f0-9]{{2}}",
            values[0],
        )
        if kind and len(values) == 1
        else None
    )
    if not match or match[1] not in {"01", "10"}:
        raise ValueError("jra_identity_invalid")
    return match


def jra_race_key(url):
    return "".join(jra_cname_identity(url).groups()[1:])


def parse_jra_observation(page, *, url, route, now, allow_scratched_card=False):
    """从真实 JRADB 页头和 CNAME 一起证明身份，绝不拼造结果 URL 后缀。"""
    from bs4 import BeautifulSoup
    from stable.race_reference_parsers.jra import _parse_barrier, jra_card_table, jra_result_table
    from datetime import date

    if not route.permits_url(url):
        raise ValueError("source_url_rejected")
    static = re.fullmatch(r'/datafile/seiseki/(?:replay/(\d{4})/\d{3}|g1/[a-z0-9_]+/result/[a-z0-9_]+(\d{4}))\.html', urlsplit(url).path)
    match = None if static else jra_cname_identity(url)
    html = str(page)
    if not html.rstrip().lower().endswith("</html>") or "</body>" not in html.lower():
        raise ValueError("document_truncated")
    soup = BeautifulSoup(html, "html.parser")
    headers = soup.select(".race_header")
    if len(headers) != 1:
        raise ValueError("jra_header_invalid")
    header = headers[0]
    text = header.get_text(" ", strip=True)
    day = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", text)
    meeting = re.search(r"(\d+)回(.+?)(\d+)日", text)
    number = header.select_one(".race_number img[alt]")
    race_no = re.fullmatch(r"(\d+)レース", number.get("alt", "")) if number else None
    if not day or not meeting or not race_no:
        raise ValueError("jra_header_identity_missing")
    local_date = date(*map(int, day.groups()))
    if static:
        if int(static[1] or static[2]) != local_date.year:
            raise ValueError('jra_header_url_disagreement')
        codes = [k for k, v in _JRA_VENUE_CODES.items() if v == meeting[2].strip()]
        if len(codes) != 1:
            raise ValueError('jra_header_identity_missing')
        match = {2: codes[0], 3: str(local_date.year), 4: meeting[1].zfill(2),
                 5: meeting[3].zfill(2), 6: race_no[1].zfill(2), 7: local_date.strftime('%Y%m%d')}
    if (
        local_date.strftime("%Y%m%d") != match[7]
        or local_date.year != int(match[3])
        or _JRA_VENUE_CODES.get(match[2]) != meeting[2].strip()
        or int(race_no[1]) != int(match[6])
        or int(meeting[1]) != int(match[4])
        or int(meeting[3]) != int(match[5])
    ):
        raise ValueError("jra_header_url_disagreement")
    venue = [
        key for key, names in route.venue_aliases.items() if meeting[2].strip() in names
    ]
    if len(venue) != 1:
        raise ValueError("venue_unreviewed")
    title = header.select_one(".race_name")
    if title is None:
        raise ValueError("jra_name_missing")
    raw_sha = getattr(page, "raw_sha256", hashlib.sha256(html.encode()).hexdigest())
    value = dict(
        provider=route.provider,
        region=route.region,
        identity_namespace=route.identity_namespace,
        external_race_id=''.join(match[n] for n in range(2, 8)),
        canonical_url=url,
        fetched_at=now.isoformat(),
        raw_sha256=raw_sha,
        parser_version=route.parser_version,
        operator=route.operator,
        venue_key=venue[0],
        local_date=local_date.isoformat(),
        timezone=route.timezone,
        meeting_session=f"{match[4]}-{match[5]}",
        race_number=str(int(race_no[1])),
        raw_names=[title.get_text(" ", strip=True)],
    )
    start = re.search(r"(\d{1,2})時(\d{1,2})分", text)
    if start:
        value["off_time"] = datetime(
            local_date.year,
            local_date.month,
            local_date.day,
            int(start[1]),
            int(start[2]),
            tzinfo=ZoneInfo(route.timezone),
        ).isoformat()
    rows = []
    complete_rows = True
    is_result = bool(static) or urlsplit(url).path.endswith("accessS.html")
    table = jra_result_table(header, race_no[1]) if is_result else jra_card_table(header)
    runner_rows = table.select(":scope > tbody > tr") if table is not None else []
    if not runner_rows:
        raise ValueError("jra_roster_missing")
    # 马匹行中的内嵌表属于其他资料，不参与该行的字段提取。
    for nested in table.find_all("table"):
        nested.extract()
    for tr in runner_rows:

        def field(selector):
            node = tr.select_one(selector)
            return node.get_text(" ", strip=True) if node else ""

        name = field("td.horse .name") or field("td.horse")
        number = field("td.num")
        if not name or not number.isdigit():
            if not is_result and not (
                allow_scratched_card and name and number in {"取消", "除外"}
            ):
                raise ValueError("jra_roster_partial")
            complete_rows = False
            continue
        place = field("td.place")
        status = "declared"
        position = None
        if is_result:
            if place.isdigit():
                position = int(place)
                status = "finished"
            else:
                status = {
                    "取消": "scratched",
                    "除外": "scratched",
                    "中止": "did_not_finish",
                    "失格": "disqualified",
                }.get(place, "unknown")

        rows.append(
            dict(
                external_runner_id="number:" + number,
                horse_name=name,
                number=number,
                barrier=_parse_barrier(tr.select_one("td.waku")),
                jockey_name=field("td.jockey .jockey") or field("td.jockey"),
                trainer_name=field("td.trainer") or field("td.horse .trainer"),
                carried_weight=field("td.weight") or field("td.jockey .weight"),
                reported_finish_position=position,
                status=status,
                raw_status=place,
                finish_time=field("td.time"),
                margin=field("td.margin"),
                field_provenance={"source_url": url, "raw_sha256": raw_sha,
                                  "source_fields": {"sex_age": field('td.age'),
                                      "corner_positions": field('td.corner'),
                                      "last_section_time": field('td.f_time'),
                                      "body_weight": field('td.h_weight'),
                                      "popularity": field('td.pop')}},
            )
        )
    if len(rows) > 30 or len({r["number"] for r in rows}) != len(rows):
        raise ValueError("jra_roster_invalid")
    if is_result:
        counts = {
            p: sum(r["reported_finish_position"] == p for r in rows)
            for p in {r["reported_finish_position"] for r in rows}
            if p
        }
        for row in rows:
            if counts.get(row["reported_finish_position"], 0) > 1:
                row["status"] = "dead_heat"
        # Complete server-rendered result table with every terminal row, not a winner summary.
        if not soup.select("th") or not any(
            r["reported_finish_position"] == 1 for r in rows
        ):
            raise ValueError("jra_result_incomplete")
    value.update(
        roster=rows,
        result_phase=("official" if complete_rows and all(r["status"] != "unknown" for r in rows) else "provisional") if is_result else "",
        roster_complete=complete_rows and all(r["status"] != "unknown" for r in rows),
    )
    from .race_pre_race import normalize_jra_race_name
    normalized_name = normalize_jra_race_name(value['raw_names'][0])
    if normalized_name not in value['raw_names']:
        value['raw_names'].append(normalized_name)
    return value


def jra_result_links(page, *, url, route):
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin

    soup = BeautifulSoup(str(page), "html.parser")
    links = []
    for a in soup.select("a"):
        link = urljoin(url, a.get("href", ""))
        action = re.search(
            r"doAction\('([^']+)'\s*,\s*'([^']+)'\)", a.get("onclick", "")
        )
        if action:
            link = urljoin(url, action[1]) + "?CNAME=" + action[2]
        if (
            urlsplit(link).path.endswith("accessS.html")
            and route.permits_url(link)
            and link not in links
        ):
            links.append(link)
    return links


def fetch_source_page(url, *, route, now):
    from stable.services.race_pre_race import _fetch_bounded_html

    def enabled():
        return (
            (
                getattr(settings, "RACE_DATA_MULTISOURCE_APPLY_ENABLED", False)
                or getattr(settings, "RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED", False)
            )
            and settings.RACE_DATA_SYNC_ENABLED
            and settings.RACE_DATA_SYNC_ALLOW_NETWORK
            and route.provider in settings.RACE_DATA_SYNC_ENABLED_PROVIDERS
            and route.region in settings.RACE_DATA_SYNC_ENABLED_REGIONS
            and route.valid(__import__("django.utils.timezone", fromlist=["now"]).now())
        )

    def validate(value):
        if not route.permits_url(value):
            raise ValueError("source_url_rejected")
        if route.provider == "us_racing":
            from .us_prerelease_collection import prerelease_url_allowed
            if not prerelease_url_allowed(value):
                raise ValueError("us_source_url_rejected")

    if route.provider == "us_racing":
        from .us_calendar_snapshot import calendar_year, load_snapshot
        snapshot_file = getattr(settings, "RACE_DATA_SYNC_US_CALENDAR_SNAPSHOT_FILE", "")
        snapshot_sha = getattr(settings, "RACE_DATA_SYNC_US_CALENDAR_SNAPSHOT_SHA256", "")
        if calendar_year(url) is not None and (snapshot_file or snapshot_sha):
            validate(url)
            if not enabled():
                from .race_pre_race import JraFetchError
                raise JraFetchError("jra_pre_race_disabled")
            return load_snapshot(url, manifest_file=snapshot_file, manifest_sha256=snapshot_sha, now=now)

    return _fetch_bounded_html(
        url,
        now=now,
        provider=route.provider,
        region=route.region,
        validator=validate,
        enabled=enabled,
        binary=route.provider == "us_racing",
    )


def binding_roster(*, binding, route):
    """给既有字段/结果 writer 提供同形只读合同，不修改 legacy roster。"""
    from types import SimpleNamespace

    entry = SimpleNamespace(
        provider=route.provider,
        regions=(route.region,),
        identity_namespaces=(route.identity_namespace,),
        data_kinds=tuple(route.capabilities),
        source_class=route.source_class,
        contract_version=route.parser_version,
        contract_digest=route.contract_digest,
        terminal_markers=("complete",),
        adapter_status="implemented",
        transport_enabled=True,
        apply_enabled=True,
    )
    return SimpleNamespace(registry_digest=route.digest, entries=(entry,)), entry


def claim_binding(claim, *, now):
    from stable import models

    authority = claim.checkpoint_plan[0]["authority"]
    binding = models.RaceDataSyncSourceBinding.objects.select_related(
        "source_identity"
    ).get(pk=authority["binding_id"])
    policy = load_multisource_policy(now=now)
    source = binding.source_identity
    route = policy.route_for(
        dict(
            provider=source.source_key,
            region=source.region_code,
            identity_namespace=source.identity_namespace,
        )
    )
    if route is None or route.digest != binding.route_digest:
        raise ValueError("binding_route_missing")
    return binding, route


def publication_authority(*, binding, enrollment):
    return dict(
        binding_manifest=binding.binding_manifest,
        binding_manifest_sha256=binding.binding_manifest_sha256,
        source_set_manifest=enrollment.source_set_manifest,
        source_set_digest=enrollment.source_set_digest,
    )


def fetch_bound_observation(*, event, route, now, fetcher=None, kind="result", url_hint=None, equibase_claim=None):
    """从受审旧卡或来源身份开始；seed和结果都重新核验当前页，事务外取数。"""
    from stable.services.race_source_identity import seed_evidence, seed_receipt

    source = event.source_identities.filter(
        source_key=route.provider,
        region_code=route.region,
        identity_namespace=route.identity_namespace,
    ).first()
    previous = seed_evidence(event, route=route)
    independent_card = None
    if route.provider == 'france_galop':
        from .france_pmh import official_result
        if kind != 'result':
            raise ValueError('source_url_rejected')
        value = official_result(event, route, now, fetcher or fetch_source_page)
        chain = [value['canonical_url']]
    elif route.provider == 'us_racing':
        from .us_race_source import fetch_us_observation
        try:
            value = fetch_us_observation(event=event, route=route, now=now,
                fetcher=fetcher or fetch_source_page, kind=kind, source_identity=source)
        except (ValueError, OSError) as exc:
            from .equibase_lookup import fallback_observation
            # 单场缺报或主来源不可用；冲突、权限与容量错误继续由原任务处理。
            from .race_collection_failures import category, safe_code
            missing = category(str(exc)) in {"not_published", "incomplete", "network", "access"} or str(exc) in {
                "jra_http_404", "us_independent_runner_count_missing", "us_nsa_entries_missing",
                "us_nsa_expected_result_missing", "us_result_path_unresolved",
            }
            if not (equibase_claim and kind == "result" and missing):
                raise
            try:
                value = fallback_observation(event, route, source, equibase_claim, getattr(exc, "us_catalogue_target", None))
            except ValueError as fallback_error:
                # 等待备用来源的冷却期间，主来源继续使用原有轮询周期。
                exc.equibase_reason = safe_code(str(fallback_error))
                raise exc from fallback_error
            if value is None:
                raise
        chain = [value['canonical_url']]
    elif route.provider == "the_racing_api":
        value = fetch_tra_observation(
            event=event, route=route, now=now, kind=kind, fetcher=fetcher
        )
        chain = [value["canonical_url"]]
    else:
        url = url_hint or (
            source.canonical_url
            if source
            else previous["canonical_url"] if previous else ""
        )
        fetcher = fetcher or fetch_source_page
        if not url:
            url = discover_source_url(
                event=event, route=route, now=now, fetcher=fetcher
            )
        if not route.permits_url(url):
            raise ValueError("source_url_rejected")
        if route.provider == 'geny':
            from .france_sources import geny_page_url
            if urlsplit(url).query and route.parser_version != 'france-pmh-v1':
                raise ValueError('source_url_rejected')
            url = geny_page_url(url, 'partants-pronostics')
            if not route.permits_url(url):raise ValueError('source_url_rejected')
        page = fetcher(url, route=route, now=now)
        chain = [url]
        if route.provider == "jra":
            value = parse_jra_observation(
                page, url=url, route=route, now=now, allow_scratched_card=kind == "result"
            )
            if kind == "result" and not value.get("result_phase"):
                # 退赛时卡表可能隐藏马号。仅用完整卡证明参赛集合；否则保留原已核名单，
                # 跟随真实同场结果链接重新验证，不能把缺行卡提升为完整性证据。
                independent_card = value if value["roster_complete"] else None
                links = jra_result_links(page, url=url, route=route)
                # 对每个真实链接解析完整赛事键，忽略展示模式但不忽略任一赛事字段。
                card_id = jra_race_key(url)
                matched = []
                for link in links:
                    try:
                        if jra_race_key(link) == card_id:
                            matched.append(link)
                    except ValueError:
                        continue
                links = matched
                if len(links) == 1:
                    url = links[0]
                    chain.append(url)
                    page = fetcher(url, route=route, now=now)
                    result = parse_jra_observation(page, url=url, route=route, now=now)
                    if result["external_race_id"] != value["external_race_id"]:
                        raise ValueError("linked_result_identity_mismatch")
                    value = result
        elif route.provider == "nar":
            if kind == "result":
                card_url = url if urlsplit(url).path.endswith("DebaTable") else nar_card_link(page, url=url, route=route)
                if card_url:
                    card_page = page if card_url == url else fetcher(card_url, route=route, now=now)
                    independent_card = parse_nar_observation(card_page, url=card_url, route=route, now=now)
            linked = (
                linked_result_url(page, url=url, route=route)
                if kind == "result"
                else ""
            )
            if linked:
                url = linked
                chain.append(url)
                page = fetcher(url, route=route, now=now)
            value = parse_nar_observation(page, url=url, route=route, now=now)
        elif route.provider == "hkjc":
            value = None
            if kind == 'result' and urlsplit(url).path.endswith('/racecard'):
                from urllib.parse import urlunsplit
                from bs4 import BeautifulSoup
                # 正式卡在赛果公布前仍可用于身份发现；过期历史卡才由同场结果接替。
                try:
                    independent_card = parse_hkjc_observation(page,url=url,route=route,now=now)
                except ValueError:
                    if 'No information.' not in BeautifulSoup(str(page),'html.parser').get_text(' ',strip=True):
                        raise
                if independent_card and now < aware(independent_card['off_time']):
                    value = independent_card
                else:
                    parts=urlsplit(url)
                    result_url=urlunsplit((parts.scheme,parts.netloc,parts.path[:-len('racecard')]+'localresults',parts.query,''))
                    if not route.permits_url(result_url):raise ValueError('source_url_rejected')
                    result_page=fetcher(result_url,route=route,now=now)
                    if independent_card and 'No information.' in BeautifulSoup(str(result_page),'html.parser').get_text(' ',strip=True):
                        value=independent_card
                    else:
                        url=result_url;page=result_page;chain.append(url)
            if value is None:
                value = parse_hkjc_observation(page, url=url, route=route, now=now)

        elif route.provider == 'geny':
            from .france_sources import parse_geny_observation
            card_url = url
            if not route.permits_url(card_url):raise ValueError('source_url_rejected')
            card_page = page if url == card_url else fetcher(card_url, route=route, now=now)
            independent_card = parse_geny_observation(card_page, url=card_url, route=route, now=now)
            if independent_card.get('meeting_session') == 'PMH':
                from .france_pmh import check_card
                check_card(event, independent_card)
            if (kind == 'result' and event.local_date <= now.astimezone(ZoneInfo('Europe/Paris')).date()
                and not (independent_card.get('off_time') and now < aware(independent_card['off_time']))):
                result_url = geny_page_url(url, 'arrivee-rapports')
                if not route.permits_url(result_url):raise ValueError('source_url_rejected')
                if url != result_url:
                    page = fetcher(result_url, route=route, now=now)
                    chain.append(result_url)
                try:
                    value = parse_geny_observation(page, url=result_url, route=route, now=now, card_page=card_page)
                except ValueError as exc:
                    # 身份与页面标题已校验；仅明确尚无正式赛果时保留完整卡。
                    # result claim 仍由后面的 result_phase 准入拒绝，不伪造赛果。
                    if str(exc) != 'geny_result_not_final':raise
                    value = independent_card
            else:
                value = independent_card
        else:
            linked = (
                linked_result_url(page, url=url, route=route)
                if kind == "result"
                else ""
            )
            if linked:
                url = linked
                chain.append(url)
                page = fetcher(url, route=route, now=now)
            value = parse_reference_observation(
                page, url=url, route=route, now=now, event=event
            )
    if value.get("result_phase"):
        # 无正式名单时，完整性必须有独立的已核验参赛集合；结果表自身不能证明没有漏掉最后一行。
        from stable.services.race_source_identity import normalize_name

        from stable.services.japan_source_discovery import historical_roster
        reviewed = historical_roster(event, value)
        expected = previous.get("roster", []) if previous else []
        if reviewed:
            expected = [(number, normalize_name(name)) for number, name in reviewed["roster"]]
            value["roster_evidence"] = dict(url=reviewed["source_url"],
                sha256=reviewed["source_sha256"], row_count=len(expected))
        if independent_card:
            if independent_card["external_race_id"] != value["external_race_id"]:
                raise ValueError("linked_card_identity_mismatch")
            if not value.get('off_time') and independent_card.get('off_time'):
                value['off_time'] = independent_card['off_time']
                value['time_evidence'] = dict(url=independent_card['canonical_url'],
                    sha256=independent_card['raw_sha256'])
            expected = [(r["number"], normalize_name(r["horse_name"])) for r in independent_card["roster"]]
            value["roster_evidence"] = dict(url=independent_card["canonical_url"],
                sha256=independent_card["raw_sha256"], row_count=len(expected))
        if not expected and event.runners.exists():
            expected = [
                (r.horse_number, normalize_name(r.horse_name))
                for r in event.runners.all()
            ]
        actual = [
            (r["number"], normalize_name(r["horse_name"]))
            for r in value.get("roster", [])
        ]
        verified_incidents = (route.provider == "hkjc" and value.get("roster_evidence", {}).get("kind") == "official_racing_incident_roster")
        verified_us = False
        if route.provider == 'us_racing':
            from .us_race_source import validate_final_roster
            verified_us = validate_final_roster(value)
        verified_uk = False
        if route.provider == 'the_racing_api' and route.region == 'united_kingdom' and route.parser_version == 'uk-tra-paid-v1':
            from .uk_race_source import validate_final_roster
            verified_uk = validate_final_roster(value)
        value["roster_complete"] = bool(
            value.get("roster_complete") and
            (((verified_incidents or verified_us or verified_uk or route.provider == 'france_galop') and not expected) or expected
            and (
                sorted(expected) == sorted(actual)
                or (
                    independent_card is None
                    and reviewed is None
                    and source is not None
                    and route.provider != 'france_galop'
                    and event.runners.exists()
                    and sorted(n for n, _ in expected) == sorted(n for n, _ in actual)
                )
            ))
        )
    if previous and not source:
        value["identity_seed_receipt"] = seed_receipt(
            event,
            value,
            route=route,
            link_chain=chain,
            candidate_id=previous["candidate_id"],
        )
    return value


def parse_reference_observation(page, *, url, route, now, event=None):
    """已存在参考解析器的统一身份入口；partial 永远不提升为正式结果。"""
    if route.provider == 'del_mar':
        from .us_racing_sources import del_mar_observation
        return del_mar_observation(page, url=url, route=route, now=now, event=event)
    from stable.race_reference_parsers import sporting_life, zeturf, horse_racing_nation
    from stable.services.race_source_identity import normalize_name

    parsers = {
        "sporting_life": sporting_life,
        "zeturf": zeturf,
        "horse_racing_nation": horse_racing_nation,
    }
    parser = parsers.get(route.provider)
    if parser is None:
        raise ValueError("source_parser_proof_required")
    if route.provider == "sporting_life" and "/racecard/" in urlsplit(url).path:
        return parse_sporting_card_observation(
            page, url=url, route=route, now=now, event=event
        )
    match = parser._URL_RE.fullmatch(urlsplit(url).path)
    if not route.permits_url(url) or match is None:
        raise ValueError("source_url_rejected")
    if route.provider == "sporting_life":
        context = {"race_id": int(match["race_id"])}
    elif route.provider == "zeturf":
        if re.search(
            r"\b(trot|attelé|attel[eé]|mont[eé])\b",
            (
                __import__("bs4")
                .BeautifulSoup(str(page), "html.parser")
                .title.get_text()
                if __import__("bs4").BeautifulSoup(str(page), "html.parser").title
                else ""
            ),
            re.I,
        ):
            raise ValueError("unsupported_race_type")
        context = dict(
            local_date=match["date"],
            meeting=int(match["meeting"]),
            race=int(match["race"]),
        )
    else:
        if event is None:
            raise ValueError("hrn_race_context_required")
        races = parser._parse_track_day(str(page), source_url=url)
        names = {
            normalize_name(event.original_name),
            normalize_name(event.chinese_name),
        }
        candidates = [
            r for r in races if normalize_name(r.get("race_title", "")) in names
        ]
        existing = event.source_identities.filter(
            source_key=route.provider, region_code=route.region
        ).first()
        if existing:
            old = existing.identity_fields.get("multisource_v2", {})
            candidates = [
                r for r in races if str(r.get("race_no")) == old.get("race_number")
            ]
        if len(candidates) != 1:
            raise ValueError("hrn_race_context_ambiguous")
        context = dict(
            track_slug=match["track"],
            local_date=match["date"],
            race=int(candidates[0]["race_no"]),
        )
    semantic = parser.parse_reference_page(str(page).encode(), url, context)
    race = semantic["race"]
    venues = [
        key
        for key, names in route.venue_aliases.items()
        if normalize_name(race["source_racecourse"])
        in {normalize_name(n) for n in names}
    ]
    if len(venues) != 1:
        raise ValueError("venue_unreviewed")
    phase = "official" if semantic["completeness"]["results"] == "complete" else ""
    rows = []
    positions = {}
    for row in semantic["runners"]:
        raw = row["source_reported_finish_position"]
        pos = int(raw) if raw.isdigit() else None
        if pos:
            positions[pos] = positions.get(pos, 0) + 1
        status = (
            "finished"
            if pos
            else {"withdrawn": "withdrawn", "declared": "unknown"}.get(
                row["running_status"], row["running_status"]
            )
        )
        rows.append(
            dict(
                external_runner_id=row["source_runner_key"],
                horse_name=row["horse_name"],
                number=row["horse_number"],
                barrier=row["draw"],
                jockey_name=row["jockey_name"],
                trainer_name=row["trainer_name"],
                carried_weight=row["carried_weight"],
                reported_finish_position=pos,
                status=status,
                raw_status=row["running_status"],
                margin=row["margin"],
                finish_time="",
                field_provenance={},
            )
        )
    for row in rows:
        if positions.get(row["reported_finish_position"], 0) > 1:
            row["status"] = "dead_heat"
    # Complete ordering alone is not an official source phase: require explicit source marker.
    if route.provider == "sporting_life":
        summary = (
            parser._next_data(str(page))
            .get("props", {})
            .get("pageProps", {})
            .get("race", {})
            .get("race_summary", {})
        )
        if str(summary.get("race_stage", "")).lower() not in (
            "result",
            "results",
            "weighedin",
            "weighed_in",
        ):
            phase = ""
    elif route.provider == "horse_racing_nation":
        phase = ""  # 现有 payout+also-rans 合同明确 partial，不冒充完整名次。
    elif not re.search(r"arriv[eé]e\s+(?:officielle|d[eé]finitive)", str(page), re.I):
        phase = ""
    return dict(
        provider=route.provider,
        region=route.region,
        identity_namespace=route.identity_namespace,
        external_race_id=semantic["provider_event_key"],
        canonical_url=url,
        fetched_at=now.isoformat(),
        raw_sha256=getattr(
            page, "raw_sha256", hashlib.sha256(str(page).encode()).hexdigest()
        ),
        parser_version=route.parser_version,
        operator=route.operator,
        venue_key=venues[0],
        local_date=race["local_date"],
        timezone=route.timezone,
        meeting_session=str(context.get("meeting", "")),
        race_number=str(context.get("race", "")),
        raw_names=[race["source_race_name"]],
        roster=rows,
        result_phase=phase,
        roster_complete=semantic["completeness"]["runners"] == "complete",
    )


@attempt_scope
def run_multisource_claim(*, claim, now, fetcher=None, archive_receipt=None):
    """共享 Celery 入口；网络外采，末端 writer 锁内重新核验同一 claim。"""
    from django.db import transaction
    from django.utils import timezone
    from stable.services.race_data_sync_control import (
        lock_and_validate_race_data_sync_claim_for_apply,
        finish_multisource_claim,
    )
    from stable.services.race_events import record_race_result_observation
    from stable.services.race_data_sync_results import (
        apply_data_sync_result_observation,
    )

    with transaction.atomic():
        decision, locked = lock_and_validate_race_data_sync_claim_for_apply(
            claim=claim, now=now
        )
    if locked is None:
        return {"processed": False, "reason": decision.reason_code}
    if not settings.RACE_DATA_SYNC_ALLOW_NETWORK:
        return {"processed": False, "reason": "network_disabled"}
    binding, route = claim_binding(claim, now=now)
    identity_reason = ""
    try:
        from .race_priority import result_transport_scope
        with result_transport_scope(claim):
            value = fetch_bound_observation(
                event=locked.event,
                route=route,
                now=now,
                fetcher=fetcher,
                equibase_claim=(claim if fetcher is None and archive_receipt is None
                                and set(claim.data_kinds) == {"result"} else None),
                kind="result" if "result" in claim.data_kinds else "racecard",
            )
        from stable.services.race_source_identity import resolve_observation

        if route.provider=='us_racing' or route.parser_version=='uk-tra-paid-v1':now=timezone.now()
        match = resolve_observation(value, route=route, now=now, archive_receipt=archive_receipt)
        if match.status != "exact" or match.event_id != claim.event_id:
            identity_reason = match.reason or match.status
            raise ValueError("identity_conflict")
        if value["external_race_id"] != binding.source_identity.external_race_id:
            raise ValueError("source_identity_changed")
        applied = []
        review_reason = ""
        hashes = {}
        provenance = dict(
            provider=route.provider,
            region=route.region,
            source_class=route.source_class,
            source_url=value["canonical_url"],
            registry_digest=route.digest,
            contract_version=route.parser_version,
            contract_digest=route.contract_digest,
            automation_allowed=True,
            roster_complete=value.get("roster_complete") is True,
            time_evidence=value.get("time_evidence", {}),
            # corrected 只由受审 parser 的明确 amended/corrected/revised 标记产生。
            correction_marker=value.get("result_phase") == "corrected",
            multisource_authority=publication_authority(
                binding=binding, enrollment=locked.enrollment
            ),
        )
        if route.provider == 'france_galop':
            provenance['roster_evidence'] = value['roster_evidence']
        if route.provider == 'us_racing' and value.get('us_race_metadata'):
            provenance['us_race_metadata'] = value['us_race_metadata']
            if (value.get("roster_evidence") or {}).get("basis") == "drf_operator":
                provenance["roster_evidence"] = value["roster_evidence"]
            if value.get('result_source') == 'nyra_archive':
                provenance['result_source'] = 'nyra_archive'
                provenance['roster_evidence'] = value['roster_evidence']
            if value.get('result_source') == 'equibase':
                provenance['result_source'] = 'equibase'
                if value.get('roster_evidence'):
                    provenance['roster_evidence'] = value['roster_evidence']
                provenance['source_url'] = value['acquisition_url']
        if route.provider=='the_racing_api' and route.region=='united_kingdom' and value.get('uk_race_metadata'):
            provenance['uk_race_metadata']=value['uk_race_metadata']
            if value.get('uk_standard_card') and archive_receipt is None:
                provenance['uk_standard_card'] = value['uk_standard_card']
        if archive_receipt is not None:
            provenance['archive_replay'] = match.evidence['archive_replay']
        france_basic = value.get('france_basic_v1') if route.provider=='geny' and route.region=='france' else None
        if france_basic:
            from .france_basic_fields import basic_sha, validate_basic
            validate_basic(france_basic, sha=basic_sha(france_basic), provider=route.provider,
                region=route.region, external_id=value['external_race_id'], event=locked.event)
            provenance['france_basic_v1'] = france_basic
        if "result" in claim.data_kinds:
            for row in value["roster"]:
                row["field_provenance"] = {
                    **row.get("field_provenance", {}),
                    "multisource_source_set_digest": locked.enrollment.source_set_digest,
                }
            complete_result = (value.get("result_phase") in ("official", "corrected")
                               and value.get("roster_complete") is True)
            if route.provider == 'geny' and value.get('meeting_session') == 'PMH' and not complete_result:
                # 领取时可能已发生退赛。身份冲突不触发 result_incomplete 的备用切换。
                if any(row.get('status') == 'non_runner' for row in value['roster']):
                    raise ValueError('geny_pmh_status_conflict')
                # 临时榜不能先投影，否则会阻断备用来源的正式榜。
                raise ValueError('result_incomplete')
            phase = value["result_phase"] if complete_result else "provisional"
            payload = dict(
                external_race_id=value["external_race_id"],
                off_time=value.get("off_time", ""),
                region=route.region,
                course=value["venue_key"],
                race_name=value["raw_names"][0],
                race_status="complete" if complete_result else "provisional",
                participants=value["roster"],
            )
            if france_basic:
                payload['france_basic_sha256'] = basic_sha(france_basic)
            recorded = record_race_result_observation(
                source_identity_id=binding.source_identity_id,
                observed_at=aware(value["fetched_at"]) if value.get("result_source") == "equibase" else now,
                source_updated_at=None,
                parser_version=route.parser_version,
                raw_sha256=value["raw_sha256"],
                result_phase=phase,
                normalized_payload=payload,
                field_provenance=provenance,
                parse_warnings=[],
                permission_classification="multisource_approved",
            )
            if recorded.observation is None:
                raise ValueError("observation_rejected")
            projected = apply_data_sync_result_observation(
                observation_id=recorded.observation.pk,
                expected_event_id=claim.event_id,
                now=timezone.now(),
                project_current=bool(
                    settings.RACE_DATA_SYNC_RESULT_APPLY_ENABLED
                    and settings.RACE_DATA_SYNC_RESULT_PUBLIC_ENABLED
                ),
                correction_apply_enabled=settings.RACE_DATA_SYNC_CORRECTION_APPLY_ENABLED,
                claim_guard=claim,
            )
            if not complete_result:
                raise ValueError("result_incomplete")
            # 首次计时变化仅保存 observation 和 checkpoint，不计为已发布。
            if projected.action in ("applied", "replayed"):
                applied.append("result")
            elif projected.action == "awaiting_confirmation":
                review_reason = projected.reason_code
            else:
                raise ValueError(projected.reason_code or "result_not_applied")
            hashes["result"] = value["raw_sha256"]
        # Schedule/card uses the existing audited writer, with exact capabilities from the claim.
        remaining = set(claim.data_kinds) - {"result"}
        if remaining:
            from stable.services.race_data_sync_pipeline import (
                normalize_racecard_observation,
                reconcile_racecard_observation,
                _ROSTER_ALLOWED_FIELDS,
            )

            card = dict(
                multisource_source_set_digest=locked.enrollment.source_set_digest,
                schema_version=1,
                external_race_id=value["external_race_id"],
                off_time=value.get("off_time", ""),
                region=route.region,
                course=value["venue_key"],
                race_name=value["raw_names"][0],
                race_status=locked.event.status,
                participants=[
                    dict(
                        external_runner_id=r["external_runner_id"],
                        horse_name=r["horse_name"],
                        number=r["number"],
                        draw=r["barrier"],
                        jockey_name=r["jockey_name"],
                        trainer_name=r["trainer_name"],
                        carried_weight=r["carried_weight"],
                        **({'odds':r['odds_value']} if (route.provider in {'geny','us_racing'} or route.parser_version=='uk-tra-paid-v1') and r.get('odds_value') else {}),
                        **(
                            {
                                "status": (
                                    "scratched"
                                    if r["status"]
                                    in ("scratched", "withdrawn", "non_runner")
                                    else "declared"
                                )
                            }
                            if r.get("status_reported", True)
                            else {}
                        ),
                    )
                    for r in value["roster"]
                ],
            )
            if provenance.get('uk_race_metadata'):
                from .uk_basic_fields import metadata_sha
                card['uk_race_metadata_sha256']=metadata_sha(provenance['uk_race_metadata'])
            uk_fields=({r['external_runner_id']:r.get('field_provenance',{}) for r in value['roster']}
                if route.parser_version=='uk-tra-paid-v1' else {})
            if uk_fields:card['uk_public_fields_sha256']=canonical_sha(uk_fields)
            us_fields = ({r['external_runner_id']:r.get('field_provenance',{}) for r in value['roster']}
                if route.provider=='us_racing' and route.region=='united_states' else {})
            if us_fields:
                card['us_public_fields_sha256']=canonical_sha(us_fields)
            france_fields = ({r['external_runner_id']:r.get('field_provenance',{}) for r in value['roster']}
                if route.provider == 'geny' and route.region == 'france' else {})
            if france_basic:
                card['france_basic_sha256'] = basic_sha(france_basic)
                card['timezone_name'] = 'Europe/Paris'
            card_observed_at = aware(value['fetched_at']) if france_fields or us_fields else now
            if france_fields:
                # 报价观测与调整后负重也是快照内容；不能被主字段同值去重丢弃。
                card['france_public_fields_sha256'] = canonical_sha(france_fields)
            normalized = normalize_racecard_observation(
                payload=card,
                contract={
                    "schema_version": 1,
                    "data_kind": "racecard",
                    "provider": route.provider,
                    "region": route.region,
                    "source_class": route.source_class,
                    "registry_digest": route.digest,
                    "contract_version": route.parser_version,
                    "contract_digest": route.contract_digest,
                    "automation_allowed": True,
                    "allowed_fields": list(_ROSTER_ALLOWED_FIELDS),
                },
                observed_at=card_observed_at,
                source_updated_at=None,
                parser_version=route.parser_version,
                raw_sha256=value["raw_sha256"],
                source_url=value["canonical_url"],
                task_id=claim.attempt_token,
                run_id=claim.attempt_token,
            )
            recorded = record_race_result_observation(
                source_identity_id=binding.source_identity_id,
                observed_at=card_observed_at,
                source_updated_at=None,
                parser_version=route.parser_version,
                raw_sha256=value["raw_sha256"],
                result_phase="racecard",
                normalized_payload=normalized.normalized_payload,
                field_provenance={
                    **{
                        k: v.isoformat() if isinstance(v, datetime) else v
                        for k, v in normalized.provenance.items()
                    },
                    **provenance,
                    **({'france_public_fields':france_fields} if france_fields else {}),
                    **({'us_public_fields':us_fields} if us_fields else {}),
                    **({'uk_public_fields':uk_fields} if uk_fields else {}),
                },
                parse_warnings=[],
                permission_classification="multisource_approved",
            )
            result = reconcile_racecard_observation(
                observation_id=recorded.observation.pk,
                expected_event_id=claim.event_id,
                allow_schedule_apply="race_time" in remaining
                and settings.RACE_DATA_SYNC_SCHEDULE_APPLY_ENABLED,
                allow_racecard_apply="racecard" in remaining
                and settings.RACE_DATA_SYNC_RACECARD_APPLY_ENABLED,
                task_id=claim.attempt_token,
                run_id=claim.attempt_token,
                claim_guard=claim,
            )
            if result.status not in ("applied", "replayed"):
                raise ValueError(result.reason or "racecard_not_applied")
            for kind in remaining:
                applied.append(kind)
                hashes[kind] = value["raw_sha256"]
            if result.claim_invalidated:
                return {
                    "processed": True,
                    "reason": "schedule_claim_invalidated",
                    "applied_kinds": applied,
                }
        decision = finish_multisource_claim(
            claim=claim, now=timezone.now(), success=True, observation_hashes=hashes, reason_code=review_reason
        )
        return {
            "processed": decision.action == "complete",
            "reason": decision.reason_code,
            "applied_kinds": applied,
        }
    except (ValueError, RuntimeError, OSError) as exc:
        from .race_collection_failures import capture_exception
        capture_exception(exc)
        reason = str(exc)
        if not re.fullmatch("[a-z0-9_-]{1,64}", reason):
            reason = "source_parse_failed"
        decision = finish_multisource_claim(
            claim=claim,
            now=timezone.now(),
            success=False,
            reason_code=reason,
            retry_at=getattr(exc, "retry_after", None),
            parser_version=route.parser_version,
            equibase_reason=getattr(exc, "equibase_reason", ""),
        )
        return {"processed": False, "reason": reason, "claim_action": decision.action,
                **({"identity_reason": identity_reason} if identity_reason else {})}


def parse_nar_observation(page, *, url, route, now):
    from urllib.parse import parse_qs
    from datetime import date
    from bs4 import BeautifulSoup
    from types import SimpleNamespace
    from stable.services.race_pre_race_sources import _nar
    from stable.services.race_source_identity import normalize_name

    if (
        not route.permits_url(url)
        or route.operator != "nar"
        or route.region != "japan_nar"
    ):
        raise ValueError("nar_route_mismatch")
    params = parse_qs(urlsplit(url).query)
    try:
        day = datetime.strptime(params["k_raceDate"][0], "%Y/%m/%d").date()
        race_no = str(int(params["k_raceNo"][0]))
        baba = str(int(params["k_babaCode"][0]))
    except (KeyError, ValueError, IndexError):
        raise ValueError("nar_identity_missing") from None
    soup = BeautifulSoup(str(page), "html.parser")
    text = soup.get_text(" ", strip=True)
    header = re.search(
        r"(\d{4})年(\d{1,2})月(\d{1,2})日（.）\s*(.+?)\s*第(\d+)競走", text
    )
    if (
        not header
        or date(*map(int, header.groups()[:3])) != day
        or str(int(header[5])) != race_no
    ):
        raise ValueError("nar_identity_mismatch")
    venues = [
        key
        for key, names in route.venue_aliases.items()
        if normalize_name(header[4]).replace(" ", "")
        in {normalize_name(n).replace(" ", "") for n in names}
    ]
    if len(venues) != 1:
        raise ValueError("venue_unreviewed")
    # Course-code crosswalk is explicit in policy key; do not infer JRA/NAR from names.
    if venues[0] != f"nar:{baba}":
        raise ValueError("nar_course_code_mismatch")
    title = soup.select_one("section.raceTitle h3") or soup.select_one(".raceName, .race_name, h2")
    if title is None:
        raise ValueError("nar_name_missing")
    is_result = urlsplit(url).path.endswith("RaceMarkTable")
    rows = []
    complete_rows = True
    if is_result:
        table = soup.select_one("section.gradeTable table")
        if not table:
            raise ValueError("not_published")
        headers = [re.sub(r"\s", "", th.get_text()) for th in table.select("tr")[0].find_all(["td", "th"], recursive=False)]
        banei_layout = baba == '3' and len(headers) == 15 and headers[6] == '積載重量'
        fields = ['placing', 'draw', 'number', 'horse', 'affiliation', 'sex_age', 'weight',
                  'jockey', 'trainer', 'body_weight', 'time', 'margin', 'last_3f']
        if not banei_layout:
            fields.append('corner_positions')
        fields.extend(['popularity', 'win_odds', 'rating'])
        for tr in table.select("tr.tBorder"):
            cells = [
                c.get_text(" ", strip=True)
                for c in tr.find_all(["td", "th"], recursive=False)
            ]
            if len(cells) < (15 if banei_layout else 16):
                complete_rows = False
                continue
            place = cells[0]
            pos = int(place) if place.isdigit() else None
            status = (
                "finished"
                if pos
                else {
                    "取消": "withdrawn",
                    "出走取消": "withdrawn",
                    "除外": "scratched",
                    "競走除外": "scratched",
                    "中止": "did_not_finish",
                    "失格": "disqualified",
                }.get(place, "unknown")
            )
            rows.append(
                dict(
                    external_runner_id="number:" + cells[2],
                    number=cells[2],
                    horse_name=cells[3],
                    barrier=cells[1],
                    jockey_name=cells[7],
                    trainer_name=cells[8],
                    carried_weight=cells[6],
                    reported_finish_position=pos,
                    status=status,
                    raw_status=place,
                    finish_time=cells[10],
                    margin=cells[11],
                    field_provenance={"source_url": url,
                                      "source_fields": dict(zip(fields, cells))},
                )
            )
    else:
        items = _nar(
            soup,
            SimpleNamespace(
                local_date=day,
                timezone_name=route.timezone,
                racecourse=re.sub(r"\s", "", header[4]),
            ),
            url,
        )
        rows = [
            dict(
                external_runner_id="number:" + r["horse_number"],
                number=r["horse_number"],
                horse_name=r["horse_name"],
                barrier=r["barrier"],
                jockey_name=r["jockey_name"],
                trainer_name=r["trainer_name"],
                carried_weight=r["carried_weight"],
                reported_finish_position=None,
                status=r["running_status"],
                raw_status="",
                finish_time="",
                margin="",
                field_provenance={},
            )
            for r in items
        ]
    if (
        not rows
        or len(rows) > 30
        or any(
            not r["number"].isdigit() or not r["horse_name"] or r["status"] == "unknown"
            for r in rows
        )
        or len({r["number"] for r in rows}) != len(rows)
    ):
        raise ValueError("nar_roster_invalid")
    for row in rows:
        if (
            row["reported_finish_position"]
            and sum(
                r["reported_finish_position"] == row["reported_finish_position"]
                for r in rows
            )
            > 1
        ):
            row["status"] = "dead_heat"
    value = dict(
        provider=route.provider,
        region=route.region,
        identity_namespace=route.identity_namespace,
        external_race_id=f"nar:{day.isoformat()}:{baba}:{race_no}",
        canonical_url=url,
        fetched_at=now.isoformat(),
        raw_sha256=getattr(
            page, "raw_sha256", hashlib.sha256(str(page).encode()).hexdigest()
        ),
        parser_version=route.parser_version,
        operator="nar",
        venue_key=venues[0],
        local_date=day.isoformat(),
        timezone=route.timezone,
        meeting_session="single",
        race_number=race_no,
        raw_names=[title.get_text(" ", strip=True)],
        roster=rows,
        result_phase=("official" if complete_rows and all(r["status"] != "unknown" for r in rows) else "provisional") if is_result else "",
        roster_complete=complete_rows and all(r["status"] != "unknown" for r in rows),
    )
    import unicodedata
    clean_name = unicodedata.normalize('NFKC', value['raw_names'][0])
    clean_name = re.sub(r'^第\d+回\s*', '', clean_name)
    clean_name = re.split(r'Jpn[I123]+|G[I123]+', clean_name, maxsplit=1)[0].strip()
    if clean_name and clean_name not in value['raw_names']:
        value['raw_names'].append(clean_name)
    start = re.search(r"(\d{1,2}):(\d{2})\s*発走", text)
    if start:
        value["off_time"] = datetime(
            day.year,
            day.month,
            day.day,
            int(start[1]),
            int(start[2]),
            tzinfo=ZoneInfo(route.timezone),
        ).isoformat()
    return value


def _hkjc_unofficial_results(soup, number):
    """香港赛马会派彩初报只有名次、马号、马名和骑手，等待正式表再发布。"""
    sections = soup.select('.localResults')
    if len(sections) != 1:
        return False
    section = sections[0]
    headings = section.select(':scope > .race_tab thead')
    if len(headings) != 1 or not re.fullmatch(
        rf'RACE\s+{number}\s*\(\d+\)', headings[0].get_text(' ', strip=True), re.I
    ):
        return False
    tables = section.select(':scope > .performance > table')
    if len(tables) != 1:
        return False
    notice = tables[0].parent.find_previous_sibling()
    if not notice or notice.get_text(' ', strip=True) != 'Unofficial Dividends':
        return False
    columns = tables[0].select(':scope > thead > tr > :is(td, th)')
    return [cell.get_text(' ', strip=True) for cell in columns] == ['Pla.', 'Horse No.', 'Horse', 'Jockey']


def parse_hkjc_observation(page, *, url, route, now):
    if urlsplit(url).path.lower().endswith(('/racecard', '/racecard.aspx')):
        from .hkjc_sources import parse_card
        return parse_card(page, url=url, route=route, now=now)
    from urllib.parse import parse_qs
    from bs4 import BeautifulSoup
    from stable.services.external_hkjc_data import HKJCHTMLParser
    from .hkjc_public_fields import UNITS, margin_value
    from stable.services.race_source_identity import normalize_name

    if not route.permits_url(url) or route.region != "hong_kong":
        raise ValueError("hkjc_route_mismatch")
    params = {k.lower(): v for k, v in parse_qs(urlsplit(url).query).items()}
    try:
        day = datetime.strptime(
            params["racedate"][0].replace("/", "-"), "%Y-%m-%d"
        ).date()
        course = params["racecourse"][0].upper()
        number = str(int(params["raceno"][0]))
    except (KeyError, IndexError, ValueError):
        raise ValueError("hkjc_identity_missing") from None
    soup = BeautifulSoup(str(page), "html.parser")
    text = soup.get_text(" ", strip=True)
    if not re.search(r"\bRACE\s+" + re.escape(number) + r"\b", text, re.I) or not any(
        v in text
        for v in (day.strftime("%d/%m/%Y"), day.strftime("%Y/%m/%d"), day.isoformat())
    ):
        # HKJC 会先发布当日赛会页，赛事标题与名次表在稍后才出现。
        section = soup.select_one('.localResults')
        if (urlsplit(url).path == '/en-us/local/information/localresults' and section
                and not section.select_one('table:not(.js_racecard)')
                and not re.search(r'\bRACE\s+\d+\b', section.get_text(' ', strip=True), re.I)):
            meeting = section.select_one(':scope > .raceMeeting_select span')
            venue = {'ST': 'Sha Tin', 'HV': 'Happy Valley'}.get(course)
            expected = f"Race Meeting: {day:%d/%m/%Y} {venue}"
            if (venue and meeting and meeting.get_text(' ', strip=True).split() == expected.split()
                    and any(node.string and node.string.strip() == 'Information will be released shortly.'
                            for node in section.find_all('div', recursive=False))):
                raise ValueError('not_published')
        raise ValueError("hkjc_page_identity_missing")
    if urlsplit(url).path.startswith('/en-us/'):
        meeting = re.search(r'Race Meeting:\s*(\d{2}/\d{2}/\d{4})\s+(Sha Tin|Happy Valley)', text)
        if (not meeting or datetime.strptime(meeting[1], '%d/%m/%Y').date() != day
            or {'Sha Tin':'ST', 'Happy Valley':'HV'}[meeting[2]] != course):
            raise ValueError('hkjc_meeting_header_mismatch')
    parsed = HKJCHTMLParser().parse_race_result(
        str(page),
        race_date=day.isoformat(),
        racecourse=course,
        race_no=number,
        source_url=url,
    )
    venues = [
        key
        for key, names in route.venue_aliases.items()
        if normalize_name(parsed["venue"]) in {normalize_name(n) for n in names}
    ]
    if len(venues) != 1 or venues[0] != f"hkjc:{course}":
        raise ValueError("hkjc_course_mismatch")
    # 缺行仍可提供冠军证据，但不能冒充完整正式赛果。
    tables = [
        t
        for t in soup.select("table")
        if all(label in t.get_text(' ', strip=True) for label in ('Pla.', 'Horse No.', 'Finish Time', 'Jockey', 'Trainer'))
    ]
    if (not tables and urlsplit(url).path == '/en-us/local/information/localresults'
            and _hkjc_unofficial_results(soup, number)):
        raise ValueError('result_not_final')
    if len(tables) != 1:
        raise ValueError("hkjc_result_partial")
    complete_rows = len(tables[0].select("tr")) - 1 == len(parsed["results"])
    raw_sha256 = getattr(page, "raw_sha256", hashlib.sha256(str(page).encode()).hexdigest())
    rows = []
    for r in parsed["results"]:
        raw = r["finish_position"]
        pos = int(raw) if str(raw).isdigit() else None
        status = (
            "finished"
            if pos
            else {
                "WV": "withdrawn",
                "WV-A": "withdrawn",
                "WR": "withdrawn",
                "WX": "withdrawn",
                "WX-A": "withdrawn",
                "TNP": "non_runner",
                "FE": "fell",
                "PU": "pulled_up",
                "UR": "unseated_rider",
                "DISQ": "disqualified",
                "DNF": "did_not_finish",
            }.get(raw, "unknown")
        )
        status_evidence = None
        if raw == "":
            from .hkjc_sources import blank_placing_withdrawal_evidence
            status_evidence = blank_placing_withdrawal_evidence(
                soup, r, day=day, url=url, raw_sha256=raw_sha256)
            status = "withdrawn"
        if status == "unknown":
            raise ValueError("hkjc_status_unknown")
        rows.append(
            dict(
                external_runner_id=r["horse_id"] or "number:" + r["horse_number"],
                number=r["horse_number"],
                horse_name=r["horse_name_en"],
                barrier=r["barrier"] if r["barrier"] != "---" else "",
                jockey_name=r["jockey"],
                trainer_name=r["trainer"],
                carried_weight=r["weight"] + 'lb' if r["weight"] and r["weight"] != '---' else '',
                reported_finish_position=pos,
                status=status,
                raw_status=raw,
                finish_time=r["finish_time"] if r["finish_time"] != "---" else "",
                margin=margin_value(r["margin"]),
                odds_value=r['odds'] if r['odds'] != '---' else '',
                field_provenance={'source_url':url, 'field_units':dict(UNITS), 'win_odds':r['odds'], 'raw_margin':r['margin'],
                                  **({'status': status_evidence} if status_evidence else {})},
            )
        )
    if not rows or len({r["number"] for r in rows}) != len(rows):
        raise ValueError("hkjc_roster_invalid")
    for row in rows:
        if (
            row["reported_finish_position"]
            and sum(
                r["reported_finish_position"] == row["reported_finish_position"]
                for r in rows
            )
            > 1
        ):
            row["status"] = "dead_heat"
    value = dict(
        provider=route.provider,
        region=route.region,
        identity_namespace=route.identity_namespace,
        external_race_id=parsed["race_id"],
        canonical_url=url,
        fetched_at=now.isoformat(),
        raw_sha256=getattr(
            page, "raw_sha256", hashlib.sha256(str(page).encode()).hexdigest()
        ),
        parser_version=route.parser_version,
        operator=route.operator,
        venue_key=venues[0],
        local_date=day.isoformat(),
        timezone=route.timezone,
        meeting_session="single",
        race_number=number,
        raw_names=[parsed["race_name"]],
        roster=rows,
        result_phase="official" if complete_rows else "provisional",
        roster_complete=complete_rows,
    )
    from .hkjc_sources import result_roster_evidence
    evidence = result_roster_evidence(soup, rows, url=url, raw_sha256=value['raw_sha256'])
    if evidence:
        value['roster_evidence'] = evidence
    return value


def parse_sporting_card_observation(page, *, url, route, now, event):
    from stable.services.race_pre_race_sources import parse_bound_card
    from stable.race_reference_parsers.sporting_life import _next_data
    from stable.services.race_source_identity import normalize_name

    if event is None or not route.permits_url(url):
        raise ValueError("source_url_rejected")
    summary = _next_data(str(page))["props"]["pageProps"]["race"]["race_summary"]
    rows = parse_bound_card(str(page), event=event, url=url)["items"]
    course_value = summary.get("course") or {}
    course = summary.get("course_name") or (
        course_value.get("name") or course_value.get("display_name")
        if isinstance(course_value, dict)
        else str(course_value)
    )
    # Racecard path supplies the venue slug; page/date/race-ID remain validated by the existing parser.
    match = re.search(
        r"/racing/racecards/(\d{4}-\d{2}-\d{2})/([^/]+)/racecard/(\d+)/",
        urlsplit(url).path,
    )
    if not match:
        raise ValueError("sporting_card_identity_missing")
    venues = [
        key
        for key, names in route.venue_aliases.items()
        if normalize_name(course or match[2]).replace("-", " ")
        in {normalize_name(n).replace("-", " ") for n in names}
    ]
    if len(venues) != 1:
        raise ValueError("venue_unreviewed")
    roster = [
        dict(
            external_runner_id=str(
                r.get("source_refs", {}).get("horse_id")
                or "number:" + r["horse_number"]
            ),
            horse_name=r["horse_name"],
            number=r["horse_number"],
            barrier=r["barrier"],
            jockey_name=r["jockey_name"],
            trainer_name=r["trainer_name"],
            carried_weight=r["carried_weight"],
            reported_finish_position=None,
            status=r["running_status"],
            raw_status="",
            finish_time="",
            margin="",
            field_provenance={},
        )
        for r in rows
    ]
    value = dict(
        provider=route.provider,
        region=route.region,
        identity_namespace=route.identity_namespace,
        external_race_id=f"sl:{int(match[3])}",
        canonical_url=url,
        fetched_at=now.isoformat(),
        raw_sha256=getattr(
            page, "raw_sha256", hashlib.sha256(str(page).encode()).hexdigest()
        ),
        parser_version=route.parser_version,
        operator=route.operator,
        venue_key=venues[0],
        local_date=match[1],
        timezone=route.timezone,
        meeting_session="",
        race_number="",
        raw_names=[summary.get("name") or ""],
        roster=roster,
        result_phase="",
        roster_complete=True,
    )
    # Only explicit ISO instant with zone can populate off_time; date/clock strings alone cannot.
    raw = summary.get("start_time") or summary.get("off_time")
    try:
        instant = aware(raw)
        if instant.astimezone(ZoneInfo(route.timezone)).date().isoformat() == match[1]:
            value["off_time"] = instant.isoformat()
    except (TypeError, ValueError):
        pass
    return value


def discover_source_url(*, event, route, now, fetcher):
    """独立来源发现：旧 URL 仅作取数提示，不能据此自动授予赛事身份。

    列表只读策略审核过的精确 URL；名称仅选择至多一个详情请求，后续
    resolve_observation 仍须 A/B/C 强证据。无分页完成证明不宣称全站覆盖。
    """
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin
    from stable.services.race_source_identity import normalize_name

    if route.provider == 'del_mar':
        from .us_racing_sources import discover_del_mar_url
        return discover_del_mar_url(event=event, route=route, now=now, fetcher=fetcher)

    if route.provider == 'geny':
        from .france_sources import discover_geny_url
        return discover_geny_url(event=event,route=route,now=now,fetcher=fetcher)

    refs = event.source_refs if isinstance(event.source_refs, dict) else {}
    if route.provider == 'jra':
        from stable.services.race_pre_race import baseline as pre_race_baseline
        binding = refs.get('jra_pre_race_binding')
        if isinstance(binding, dict) and binding.get('baseline') == pre_race_baseline(event):
            bound_url = binding.get('url', '')
            if route.permits_url(bound_url):
                if urlsplit(bound_url).path.endswith('/accessD.html'):
                    references = refs.get('reference_urls', [])
                    explicit = [refs.get('primary', '')] + (references if isinstance(references, list) else [])
                    # 年度/本周目录不是另一场比赛；具体详情提示冲突仍按原合同拒绝。
                    for hint in explicit:
                        if not isinstance(hint, str) or hint == bound_url or not route.permits_url(hint):
                            continue
                        path = urlsplit(hint).path
                        if (path.endswith(('/accessD.html', '/accessS.html'))
                            or re.search(r'/replay/\d{4}/\d{3}\.html$', path)
                            or re.fullmatch(r'/datafile/seiseki/g1/[^/]+/result/[^/]+\.html', path)):
                            raise ValueError('source_discovery_ambiguous')
                    return bound_url
                if urlsplit(bound_url).path.endswith('/accessT.html') and event.local_date >= now.date():
                    raise ValueError('not_published')
    if route.provider == 'hkjc' and any(p.startswith('/en-us/local/information/') for p in route.allowed_path_prefixes):
        from .hkjc_sources import discover_result_url, discover_card
        if event.local_date < now.astimezone(ZoneInfo(route.timezone)).date():
            return discover_result_url(event=event,route=route,now=now,fetcher=fetcher)
        card=discover_card(event=event,route=route,now=now,fetcher=fetcher)
        if card:return card[0]
        return discover_result_url(event=event,route=route,now=now,fetcher=fetcher)
    from stable.services.japan_source_discovery import discover_japan_url
    japan_url = discover_japan_url(event=event, route=route, now=now, fetcher=fetcher)
    if japan_url:
        if not route.permits_url(japan_url):
            raise ValueError("source_url_rejected")
        return japan_url

    refs = event.source_refs if isinstance(event.source_refs, dict) else {}
    references = refs.get("reference_urls", [])
    hints = [refs.get("primary", "")] + (
        references if isinstance(references, list) else []
    )
    # JRA 赛前链路写下的绑定/URL 同样只是取数提示：baseline 口径与
    # race_pre_race 一致，漂移后绑定与旧 URL 一并废弃，且仍须过 route 许可。
    binding = refs.get("jra_pre_race_binding")
    if isinstance(binding, dict) or refs.get("jra_pre_race_url"):
        from stable.services.race_pre_race import baseline as pre_race_baseline

        if isinstance(binding, dict):
            if binding.get("baseline") == pre_race_baseline(event):
                hints.append(binding.get("url", ""))
        else:
            hints.append(refs.get("jra_pre_race_url", ""))
    urls = [u for u in hints if isinstance(u, str) and route.permits_url(u)]
    if len(set(urls)) == 1:
        return urls[0]
    names = {normalize_name(n) for n in (event.original_name, event.chinese_name) if n}
    indexes = route.payload.get("discovery_urls", [])
    if not indexes:
        raise ValueError("source_identity_missing")
    # Rotate a fixed bounded list with local date; no constructed source endpoints.
    url = indexes[event.local_date.toordinal() % len(indexes)]
    page = fetcher(url, route=route, now=now)
    candidates = set()
    for link in BeautifulSoup(str(page), "html.parser").select("a[href]"):
        target = urljoin(url, link.get("href", ""))
        if (
            normalize_name(link.get_text(" ", strip=True)) in names
            and route.permits_url(target)
            and target != url
        ):
            candidates.add(target)
    if len(candidates) != 1:
        raise ValueError(
            "source_discovery_ambiguous" if candidates else "source_not_found"
        )
    return candidates.pop()


def fetch_tra_observation(*, event, route, now, kind, fetcher=None):
    """TRA 与其他来源同等进入身份解析；沿用既有凭据、许可、预算和免费窗口。"""
    if route.region == 'united_kingdom' and route.parser_version == 'uk-tra-paid-v1':
        from .uk_race_source import fetch_observation
        return fetch_observation(event=event,route=route,now=now,fetcher=fetcher)

    import time
    from django.utils import timezone
    from stable.services.race_data_sync_providers import (
        _fetch_json,
        _get_or_fetch_shared_snapshot,
        _registry_region,
        _result_payload,
        _ProviderSyncError,
    )
    from stable.services.race_live_source_proof import (
        read_the_racing_api_automation_registry,
        build_the_racing_api_route_url,
        _read_secret,
        the_racing_api_transport,
    )
    from stable.services.race_live_fixtures import (
        parse_the_racing_api_live_racecards_payload,
        parse_the_racing_api_live_results_payload,
    )
    from stable.services.race_source_identity import normalize_name

    source = event.source_identities.filter(
        source_key=route.provider,
        region_code=route.region,
        identity_namespace=route.identity_namespace,
    ).first()
    registry, _ = read_the_racing_api_automation_registry(
        registry_file=settings.RACE_LIVE_TRA_REGISTRY_FILE,
        expected_registry_sha256=route.proof_digest,
        now=now,
    )
    region = _registry_region(
        event_region=event.country_region, contract_region=route.region
    )
    offset = (event.local_date - now.astimezone(ZoneInfo(route.timezone)).date()).days
    result = kind == "result" and offset <= 0
    if result and source:
        name = "result_by_id"
        params = dict(race_id=source.external_race_id, limit=0, skip=0)
    elif result and offset == 0:
        name = "results_today_free"
        params = dict(limit=50, skip=0)
    elif offset in (0, 1):
        name = "racecards_free"
        params = dict(day="today" if offset == 0 else "tomorrow", limit=500, skip=0)
        result = False
    else:
        raise ValueError("awaiting_source_window")
    url = build_the_racing_api_route_url(
        registry=registry, route_name=name, region=region, **params
    )
    if not route.permits_url(url):
        raise ValueError("source_url_rejected")
    if fetcher:
        response = fetcher(url, route=route, now=now)
        payload = json.loads(response) if isinstance(response, str) else response
        raw_sha = canonical_sha(payload)
    else:
        username, password = _read_secret(settings.RACE_LIVE_TRA_SECRET_ENV_FILE)

        def fetch():
            current = timezone.now()
            if (
                not (
                    settings.RACE_DATA_MULTISOURCE_APPLY_ENABLED
                    or settings.RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED
                )
                or not settings.RACE_DATA_SYNC_ENABLED
                or not settings.RACE_DATA_SYNC_ALLOW_NETWORK
                or not route.valid(current)
                or route.provider not in settings.RACE_DATA_SYNC_ENABLED_PROVIDERS
                or route.region not in settings.RACE_DATA_SYNC_ENABLED_REGIONS
            ):
                raise ValueError("network_disabled")
            from stable.services.race_events import ensure_race_live_host_budget_floor

            ensure_race_live_host_budget_floor(
                host="api.theracingapi.com", minimum_interval_ms=2000
            )
            body, sha = _fetch_json(
                transport=the_racing_api_transport,
                endpoint_name=name,
                url=url,
                username=username,
                password=password,
                now=current,
                clock=timezone.now,
                sleeper=time.sleep,
                allow_not_found=True,
            )
            return {"response": body, "raw_sha256": sha}, 1, 1

        try:
            cached, _ = _get_or_fetch_shared_snapshot(
                provider=route.provider,
                region=route.region,
                scope_key="multisource:" + canonical_sha(url),
                data_kind="result" if result else "racecard",
                registry_digest=route.digest,
                run_id=canonical_sha({"url": url, "now": now.isoformat()}),
                now=now,
                proposed_requests=1,
                clock=timezone.now,
                sleeper=time.sleep,
                fetcher=fetch,
                waiter_max_polls=0,
            )
        except _ProviderSyncError as exc:
            raise ValueError(exc.reason_code) from None
        payload = cached["response"]
        raw_sha = cached["raw_sha256"]
    if payload.get("_not_found"):
        raise ValueError("not_found")
    if name == "result_by_id":
        payload = {"results": [payload]}
    snapshot = (
        parse_the_racing_api_live_results_payload
        if result
        else parse_the_racing_api_live_racecards_payload
    )(payload)
    names = {normalize_name(event.original_name), normalize_name(event.chinese_name)}
    candidates = []
    for race in snapshot.races:
        if source and race["external_race_id"] != source.external_race_id:
            continue
        if not source and normalize_name(race["race_name"]) not in names:
            continue
        venues = [
            key
            for key, aliases in route.venue_aliases.items()
            if normalize_name(race["course"]) in {normalize_name(n) for n in aliases}
        ]
        if (
            len(venues) != 1
            or aware(race["off_time"]).astimezone(ZoneInfo(route.timezone)).date()
            != event.local_date
        ):
            continue
        expected_region = registry["allowed_region_codes"][region]
        if str(race["region"]).casefold() != str(expected_region).casefold():
            continue
        candidates.append((race, venues[0]))
    if len(candidates) != 1:
        raise ValueError("source_discovery_ambiguous" if candidates else "not_found")
    race, venue = candidates[0]
    phase = ""
    if result:
        marker = race["race_status"].casefold()
        if marker in ("official", "complete", "completed", "result"):
            phase = "official"
        elif marker in ("amended", "corrected", "revised"):
            phase = "corrected"
        rows = _result_payload(
            normalized_race=race,
            region=route.region,
            event=event,
            source_key=route.provider,
        )["participants"]
    else:
        rows = [
            dict(
                external_runner_id=r["external_runner_id"],
                horse_name=r["horse_name"],
                number=r["number"],
                barrier=r["draw"],
                jockey_name=r["jockey_name"],
                trainer_name=r.get("trainer_name", ""),
                carried_weight=r.get("carried_weight", ""),
                status=r.get("status", "declared"),
                status_reported="status" in r,
                raw_status="",
                reported_finish_position=None,
                finish_time="",
                margin="",
                field_provenance={},
            )
            for r in race["participants"]
        ]
    return dict(
        provider=route.provider,
        region=route.region,
        identity_namespace=route.identity_namespace,
        external_race_id=race["external_race_id"],
        canonical_url=url,
        fetched_at=now.isoformat(),
        raw_sha256=raw_sha,
        parser_version=route.parser_version,
        operator=route.operator,
        venue_key=venue,
        local_date=event.local_date.isoformat(),
        timezone=route.timezone,
        meeting_session="",
        race_number="",
        raw_names=[race["race_name"]],
        off_time=race["off_time"],
        roster=rows,
        result_phase=phase,
        roster_complete=not result,
    )


def linked_result_url(page, *, url, route):
    """只跟随原页真实链接，且其日期/场次或来源race ID必须保持一致。"""
    from urllib.parse import urljoin, parse_qs
    from bs4 import BeautifulSoup

    targets = set()
    old = parse_qs(urlsplit(url).query)
    for a in BeautifulSoup(str(page), "html.parser").select("a[href]"):
        target = urljoin(url, a["href"])
        if target == url or not route.permits_url(target):
            continue
        if route.provider == "nar" and urlsplit(target).path.endswith("RaceMarkTable"):
            new = parse_qs(urlsplit(target).query)
            if all(
                new.get(k) == old.get(k) and old.get(k)
                for k in ("k_raceDate", "k_raceNo", "k_babaCode")
            ):
                targets.add(target)
        elif route.provider == "sporting_life":
            from stable.race_reference_parsers.sporting_life import _URL_RE

            before = re.search(
                r"/racecards/(\d{4}-\d{2}-\d{2})/([^/]+)/racecard/(\d+)/",
                urlsplit(url).path,
            )
            after = _URL_RE.fullmatch(urlsplit(target).path)
            if (
                before
                and after
                and before.groups()
                == (after["date"], after["course"], after["race_id"])
            ):
                targets.add(target)
    if len(targets) > 1:
        raise ValueError("linked_result_ambiguous")
    return next(iter(targets), "")


def nar_card_link(page, *, url, route):
    """赛果页反向寻找同一赛事的正式出马表，不构造URL。"""
    from urllib.parse import urljoin, parse_qs
    from bs4 import BeautifulSoup
    from stable.services.japan_source_discovery import unique
    old = parse_qs(urlsplit(url).query)
    targets = []
    for a in BeautifulSoup(str(page), "html.parser").select("a[href]"):
        target = urljoin(url, a["href"])
        if not route.permits_url(target) or not urlsplit(target).path.endswith("DebaTable"):
            continue
        new = parse_qs(urlsplit(target).query)
        if all(new.get(k) == old.get(k) and old.get(k)
               for k in ("k_raceDate", "k_raceNo", "k_babaCode")):
            targets.append(target)
    return unique(targets) if targets else ""
