"""按赛场正式资料及 DRF 核对整场。不得枚举场号。"""

from datetime import datetime, timedelta
from fractions import Fraction
from io import BytesIO
import json
import hashlib
import re
import unicodedata
from zoneinfo import ZoneInfo

from django.utils import timezone
import pdfplumber
from bs4 import BeautifulSoup
from .us_basic_fields import winning_duration, winning_times_conflict
from .us_flat_results import chart_actual_time, horse_key, key, parse_chart, same_horse_name

HOSTS = {"SA": "www.santaanita.com", "GP": "www.gulfstreampark.com"}
RECAP_INDEX = "https://www.santaanita.com/daily-recaps/"
DAY_URL = (
    r"https://www\.(?:santaanita|gulfstreampark)\.com/racing-information/results/\d{4}-\d{2}-\d{2}/"
)
RECAP_URL = r"https://www\.santaanita\.com/assets/rkhnw24d6im5/[a-zA-Z0-9]+/[0-9a-f]{32}/Nightly_Recap_+[a-zA-Z]+_+\d{1,2}_+\d{4}\.pdf"


def operator_url(url):
    return bool(url == RECAP_INDEX or re.fullmatch(DAY_URL, url) or re.fullmatch(RECAP_URL, url))


def require(ok):
    if not ok:
        raise ValueError("us_operator_conflict")


def one(items):
    values = list(items)
    if not values:
        raise ValueError("not_published")
    require(len(values) == 1)
    return values[0]


def title(text):
    text = re.split(r"\s+presented by\s+", text, flags=re.I)[0]
    text = re.sub(r"\s+(?:Stakes|S\.?)$", "", text.strip(), flags=re.I)
    return key(re.sub(r"^ft\.\s+", "fort ", text, flags=re.I))


def parse_day(raw, track, day):
    # 文本块以十六进制字节长度结束，后续帧可不另起一行。
    offset = 0
    records = []
    while offset < len(raw):
        text = re.compile(rb"[0-9a-fA-F]+:T([0-9a-fA-F]{1,8}),").match(raw, offset)
        if text:
            offset = text.end() + int(text[1], 16)
            require(offset <= len(raw))
            continue
        end = raw.find(b"\n", offset)
        if end < 0:
            end = len(raw)
        if raw.startswith(b"1:{", offset):
            records.append(json.loads(raw[offset + 2 : end]))
        offset = end + 1
    doc = one(records)
    header = doc["trackApi"]["data"]["track"]
    require(header["track_code"] == track and not doc.get("isRaceCanceled"))
    require(
        re.search(r"(?:^|-)" + day.strftime("%b-%d").lower() + r"(?:-|$)", doc["slug"])
        and re.search(r"-" + str(day.year) + r"(?:-|$)", doc["slug"])
    )
    require(len(doc["entriesApi"]["data"]) == header["number_of_races"] == doc["numberOfRaces"])
    return doc


def select_stake(doc, target):
    names = []
    for stake in doc["stakes"]["data"]:
        m = re.fullmatch(r"(.+?) \(G([123]|I{1,3})\)", stake["key"])
        if m and title(m[1]) == title(target["race_name"]):
            require(target["grade"] == "G" + str(len(m[2]) if m[2].startswith("I") else m[2]))
            names.append(stake)
    return one(names)


def gulfstream(doc, stake):
    # 同额、同程、同跑道的分场不能由顺序推断。
    dist, surface = stake["value2"].split(" / ")
    races = [
        r
        for r in doc["racesApi"]["data"]["races"]
        if r["pb_class"] == "Stakes"
        and r["distance"].replace(" ", "") == dist.replace(" ", "")
        and r.get("surface") == surface
        and Fraction(r["purse"]) == Fraction(stake["value3"])
    ]
    number = one(races)["race_number"]
    results = (doc.get("resultsApi") or {}).get("data") or {}
    result = one(a for a in results.get("results", []) if a["race_number"] == str(number))
    top = one(v["runners"] for v in result["exotic_payouts"] if v["bet_code"] == "BET_CODE_SU").split(
        "-"
    )
    podium = sorted(result["finish_order"], key=lambda v: v["position"])
    require([v["position"] for v in podium] == [1, 2, 3] and [v["runner"] for v in podium] == top[:3])
    changes = doc["changesApi"]["data"]["changes"][str(number)].get("changes", {})
    return number, top, {n: None for n, v in changes.items() if v.get("scratched")}, None


def recap_winner(words, race, winning_time, program):
    """使用夜报表头坐标，马名也可能包含首字母或产地。"""

    def line(anchor):
        return sorted((w for w in words if abs(w["top"] - anchor["top"]) < 2), key=lambda w: w["x0"])

    header = one(w for w in words if w["text"] == "R#" and "Connections" in [x["text"] for x in line(w)])
    columns = {w["text"]: w["x0"] for w in line(header)}
    left, right = columns["Horse"], columns["Connections"]
    require(columns["P#"] < left < right)
    anchor = one(
        w
        for w in words
        if w["text"] in (str(race), str(race) + "T")
        and abs(w["x0"] - columns["R#"]) < 1
        and winning_time in [v["text"] for v in line(w)]
    )
    row = line(anchor)
    require(one(w["text"] for w in row if abs(w["x0"] - columns["P#"]) < 1) == program)
    names = [w["text"] for w in row if left - 1 <= w["x0"] < right - 1]
    require(names and any(abs(w["x0"] - right) < 1 for w in row))
    return " ".join(names)


def santa_anita(store, day, target, sources):
    listing = store.get(RECAP_INDEX)
    soup = BeautifulSoup(listing["body"], "lxml")
    link = one(
        a["href"]
        for a in soup.select('a[href$=".pdf"]')
        if day.strftime("%m-%d-%y") in a.parent.parent.stripped_strings
    )
    url = "https://www.santaanita.com" + link
    require(re.fullmatch(RECAP_URL, url))
    src = store.get(url)
    sources.update(recap=src, index=listing)
    try:
        with pdfplumber.open(BytesIO(src["body"])) as pdf:
            require(1 <= len(pdf.pages) <= 5)
            pages = [(p.extract_text(), p.extract_words()) for p in pdf.pages]
            text = "\n".join(line for line, _ in pages)
    except Exception as exc:
        raise ValueError("us_operator_recap_invalid") from exc
    require(
        [v for v in text.splitlines() if v.startswith("Date: ")]
        == ["Date: " + day.strftime("%B %d, %Y").replace(" 0", " ")]
    )
    winners = text.split("Win Summary\n")[1].split("\nExotic Summary")[0]
    matches = re.finditer(
        r"^(\d+)T? .*? ((?:\d*:)?\d\d\.\d\d) (\d+) .+? \$[\d.]+ (.+?) STK ", winners, re.M
    )
    match = one(m for m in matches if title(m[4]) == title(target["race_name"]))
    n = int(match[1])
    order = text.split("Also Ran Summary")[1].split("Favorite Analysis")[0]
    others = one(s for s in order.splitlines() if s.startswith(f"{n} "))
    top = [match[3], *re.findall(r"\((\d+)\)", others)]
    scratched = text.split("Scratches\n")[1].split("\nTop Jockeys")[0]
    pairs = re.findall(rf"^{n} (\d+) (.+)$", scratched, re.M)
    require(len(pairs) == len(dict(pairs)))
    words = one(words for page, words in pages if match[0] in page)
    winner = recap_winner(words, n, match[2], match[3])
    places = re.findall(r"\((\d+)\)(.+?)(?: - \$[\d.,$]+ |$)", others)
    require([k for k, v in places] == top[1:] and len(places) == 3)
    return n, top, dict(pairs), match[2], {match[3]: winner, **dict(places)}


def _person_matches(raw, name):
    """DRF 姓在前且常省略空格。只接受同场全名能确定生成的写法。"""
    parts = [key(v) for v in name.split()]
    if len(parts) < 2 or not all(parts):
        return False
    suffix = parts.pop() if parts[-1] in {"jr", "sr", "ii", "iii"} else ""
    # 与 key() 使用相同的去重音、去标点规则，保留原始大小写以判断首字母。
    compact = re.sub(r"[^A-Za-z0-9]", "", unicodedata.normalize("NFKD", raw))
    for i in range(1, len(parts)):
        surname = "".join(parts[i:])
        given = parts[:i]
        tail = compact[len(surname) :]
        initials = "".join(v[0] for v in given)
        brief = re.fullmatch(r"([A-Z]{1,3})(Jr|Sr|II|III)?", tail)
        if (
            key(compact[: len(surname)]) == surname
            and brief
            and key(brief[1]).startswith(initials)
            and (not suffix or key(brief[2] or "") == suffix)
        ):
            return True
        # 全名、全首字母或第一名加中间名首字母；允许省略中间名。
        forms = {
            "".join(given),
            "".join(p[0] for p in given),
            given[0] + "".join(p[0] for p in given[1:]),
            given[0],
            given[0][0],
        }
        if any(key(raw) == surname + v + suffix for v in forms):
            return True
    return False


def connection_name(raw, field, entry, entries):
    choices = {v[field] for v in entries if v.get(field) and _person_matches(raw, v[field])}
    return entry[field] if len(choices) == 1 and entry.get(field) in choices else raw


def reconcile(chart, entries, top, scratches, official_names=None, *, full_order=None):
    require(len(top) == len(set(top)) == 4)
    card = {e["betting_interest_program_number"]: e for e in entries}
    require(len(card) == len(entries) and all(re.fullmatch("[1-9][0-9]?", k) for k in card))
    names = {k: v["betting_interest_name"] for k, v in card.items()}
    require(len({horse_key(v) for v in names.values()}) == len(entries))
    require(set(scratches) <= set(card) and not set(top) & set(scratches))
    require(len(chart["scratches"]) == len(scratches))
    for k, v in scratches.items():
        require(not v or same_horse_name(names[k], v))
        matched = [s for s in chart["scratches"] if same_horse_name(names[k], s)]
        require(len(matched) == 1 and (not v or same_horse_name(v, matched[0])))
    starters = set(card) - set(scratches)
    require(len(starters) == len(chart["runners"]))
    seen = []
    for rank, row in enumerate(chart["runners"], 1):
        # 仅在整份 NYRA 名次、马号和 DRF 一致时允许末位一匹未完赛。
        require(not row["dead_heat"] and not row["demotion_marker"])
        if full_order and rank == len(full_order) and rank > 4 and row["status"] == "did_not_finish":
            require(row["placing"] is None and row["finish_position"] is None)
        else:
            require(row["status"] == "finished" and row["placing"] == row["finish_position"] == rank)
        numbers = [k for k in starters if same_horse_name(row["chart_name"], names[k])]
        require(len(numbers) == 1)
        k = numbers[0]
        seen.append(k)
        if official_names and k in official_names:
            name = official_names[k]
            require(same_horse_name(name, names[k]) and same_horse_name(name, row["chart_name"]))
            row["recap_name"] = name
        raw = row["jockey_raw"]
        reliable = bool(
            re.search("[A-Za-z]", raw) and key(raw) not in {"unknown", "na", "none", "tba", "unavailable"}
        )
        reported = card[k].get("jockey", "")
        matches = {
            e["jockey"] for e in entries if reliable and e.get("jockey") and _person_matches(raw, e["jockey"])
        }
        expanded = len(matches) == 1
        jockey = next(iter(matches)) if expanded else raw if reliable else ""
        row["jockey_evidence"] = dict(
            basis="chart_actual" if reliable else "actual_jockey_unavailable",
            chart_raw=raw,
            value=jockey,
            supplement_reported=reported,
            supplement_conflict=bool(reliable and reported and reported not in matches),
            name_expansion="unique_same_race" if expanded else "unexpanded",
            name_candidates=len(matches),
        )
        row.update(
            program_number=k,
            horse_name=names[k],
            trainer=connection_name(row["trainer_raw"], "trainer", card[k], entries),
            jockey=jockey,
        )
    require(set(seen) == starters and seen[:4] == top and (full_order is None or seen == full_order))
    return dict(
        chart,
        runners=chart["runners"],
        runner_count=len(starters),
        scratches=[dict(program_number=n, horse_name=names[n]) for n in sorted(scratches, key=int)],
        gaps=[],
    )


class OperatorArchive:
    """单场离线复核。赛场补充材料仅从已验摘要的包内读取，无网络能力。"""

    archive_program_urls = ()
    operator_archive = True

    def __init__(self, pages, receipt):
        self.receipt = receipt
        self.pages = pages
        require(
            isinstance(receipt, dict)
            and set(receipt) == {"event_id", "candidate_key", "race_number", "order", "scratches"}
        )
        require(type(receipt["race_number"]) is int and 1 <= receipt["race_number"] <= 16)
        require(len(pages) in (2, 4))
        self.evidence = {
            url: dict(
                body=raw,
                url=url,
                sha256=hashlib.sha256(raw).hexdigest(),
                fetched_at=raw.observed_at.isoformat(),
            )
            for url, raw in pages.items()
            if operator_url(url)
        }
        require(len(self.evidence) == len(pages) - 1)

    def get(self, url):
        require(url in self.evidence)
        return self.evidence[url]

    def __call__(self, url, **kwargs):
        require(url not in self.evidence and url in self.pages)
        return self.pages[url]

    def matches(self, sources):
        actual = {v["url"]: v for k, v in sources.items() if k in ("index", "recap", "schedule")}
        return actual == {
            url: {k: v[k] for k in ("url", "sha256", "fetched_at")} for url, v in self.evidence.items()
        }


def check_catalogue(target, result):
    if target.get("field_size_raw") and str(target["field_size_raw"]) != str(result["runner_count"]):
        raise ValueError("us_calendar_source_conflict")
    if target.get("winner") and not all(
        same_horse_name(target["winner"], result["runners"][0][field])
        for field in ("horse_name", "chart_name", "recap_name")
        if field in result["runners"][0]
    ):
        raise ValueError("us_calendar_source_conflict")


def belmont_time_matches(off, actual):
    return datetime.fromisoformat(off).replace(second=0, microsecond=0) == actual


def belmont_documents(store, day, target, number):
    """DRF 已按赛名选出场次后，才核对 NYRA 同日赛卡和终榜。不猜测退赛和并列。"""
    from .us_prerace_documents import parse_nyra_card

    require(re.fullmatch(r"[1-9][0-9]?", number))
    identity = dict(track="BEL", date=str(day), race_number=int(number))
    docs = {}
    clocks = []
    for kind, role in (("entries", "schedule"), ("results", "nyra_result")):
        url = f"https://www.nyra.com/belmont/racing/{kind}/?day={day}&limit={kind}&race={number}"
        doc = docs[role] = store.get(url)
        soup = BeautifulSoup(doc["body"], "lxml", from_encoding="utf-8")

        def text(node):
            return " ".join(node.get_text(" ", strip=True).split())

        current = soup.select_one("button[data-dropdown-trigger]")
        body = text(soup)
        require(current and text(current) == day.strftime("%A, %B %d").replace(" 0", " "))
        require(day.strftime("%B %Y") in body)
        require(
            [text(h) for h in soup.select("header") if re.fullmatch(r"Race \d+", text(h))]
            == ["Race " + number]
        )
        require(
            not re.search(
                r"\b(?:SCR|scratched|dead[- ]heat\w*|DQ|disqualif\w*|inquiry|objection|amended|corrected|"
                r"un[- ]?official|provisional|preliminary|(?:not(?: yet)?|non)[- ](?:official|final)|"
                r"revised|cancel(?:led|ed|lation)|void(?:ed)?|no[- ]contest|abandoned)\b",
                body,
                re.I,
            )
        )
        distance, surface, going, clock, name, grade = one(
            re.findall(
                r"(\d+(?: \d+/\d+)?[MF]) (Tapeta|Dirt|Turf) (\w+) (\d+:\d\d[ap]) at Belmont Park (.+? Stakes) \((G[123])\)",
                body,
            )
        )
        require(grade == target["grade"] and title(name) == title(target["race_name"]))
        require(sum(map(Fraction, distance[:-1].split())) * (8 if distance[-1] == "M" else 1) == Fraction(target["distance_raw"]))
        clocks.append(
            (
                surface,
                datetime.combine(
                    day, datetime.strptime(clock + "m", "%I:%M%p").time(), ZoneInfo(store.route.timezone)
                ),
            )
        )
    require(clocks[0][0] == clocks[1][0])
    kind = {"Tapeta": "synthetic", "Dirt": "dirt", "Turf": "turf"}[surface]
    card = parse_nyra_card(docs["schedule"]["body"], identity)
    require(card["active_count"] == card["declared_count"] and card["off_time"] == clocks[0][1].isoformat())
    table = soup.select_one("table")
    require(table)
    top = [(text(tr.td), text(tr.a)) for tr in table.select("tbody tr") if tr.td and tr.a]
    label = one(soup.find_all(string=lambda x: x and x.strip() == "Also Rans"))
    others = [
        (text(a.find_previous_sibling("strong")), text(a)) for a in label.parent.parent.select("strong + a")
    ]
    require(len(top) == 4 and others and others[0] == top[-1])
    order = top + others[1:]
    expected = {r["program_number"]: r["horse_name"] for r in card["runners"]}
    require(len(order) == len(expected) and dict(order) == expected)
    entries = [
        dict(
            betting_interest_program_number=r["program_number"],
            betting_interest_name=r["horse_name"],
            jockey=r["jockey_name"],
            trainer=r["trainer_name"],
        )
        for r in card["runners"]
    ]
    return docs, entries, [n for n, _ in order], clocks[0][1], clocks[1][1], kind, going


def operator_result(store, event, target, expected_number, current=None):
    from .us_race_source import source_observation

    track, day = target["venue"], event.local_date
    require(
        target["provider"] == "toba"
        and target.get("race_kind") == "flat"
        and title(event.original_name) == title(target["race_name"])
        and event.timezone_name == store.route.timezone
    )
    if day > store.now.astimezone(ZoneInfo(store.route.timezone)).date():
        raise ValueError("not_published")
    full_order = None
    archive = store.fetcher if isinstance(store.fetcher, OperatorArchive) else None
    if track == "BEL":
        require(not archive and store.route.timezone == "America/New_York")
        docs, entries, full_order, scheduled, actual, kind, going = belmont_documents(
            store, day, target, expected_number
        )
        n, top, scratches, official_names = int(expected_number), full_order[:4], {}, None
        card = docs["schedule"]
    else:
        day_url = f"https://{HOSTS[track]}/racing-information/results/{day}/"
        evidence = archive or store
        card = evidence.get(day_url)
        doc = parse_day(card["body"], track, day)
        stake = select_stake(doc, target)
        docs = {"schedule": card}
        if track == "SA":
            n, top, scratches, win, official_names = santa_anita(evidence, day, target, docs)
        else:
            official_names = {}
            n, top, scratches, win = gulfstream(doc, stake)
        require(type(n) is int and 1 <= n <= 16 and (not expected_number or expected_number == str(n)))
        race = one(r for r in doc["racesApi"]["data"]["races"] if r["race_number"] == n)
        require(race["pb_class"] == "Stakes" and race["race_breed"] == "TB")
        distance = race["distance"]
        require(
            distance[-1] in "MF"
            and sum(map(Fraction, distance[:-1].split())) * (8 if distance[-1] == "M" else 1)
            == Fraction(target["distance_raw"])
        )
        entries = doc["entriesApi"]["data"][n - 1]
        scheduled = datetime.combine(
            day,
            datetime.strptime(race["published_post_time"], "%I:%M%p").time(),
            ZoneInfo(store.route.timezone),
        )
    if scheduled >= store.now:
        raise ValueError("not_published")
    identity = dict(track=track, date=str(day), race_number=n, name=target["race_name"])
    url = f"https://www1.drf.com/displayChart.do?filepath=/download/simulcastweekly/charts/{day:%y%m}/{track}{day:%Y%m%d}{n:02}.pdf"
    chart_doc = store.get(url)
    raw = chart_doc["body"]
    if not raw:
        raise ValueError("not_published")
    chart = parse_chart(raw, identity)
    require(not chart["correction_marker"])
    time_conflict = not full_order and winning_times_conflict(win, chart["winning_time"])
    with pdfplumber.open(BytesIO(raw)) as pdf:
        heading = pdf.pages[-1].extract_text(x_tolerance=1.5).split("Value of Race")[0][:450]
    grade = "i" * int(target["grade"][1])
    label = key(re.sub(r"\s+(?:Stakes|S\.?)$", "", target["race_name"].strip(), flags=re.I))
    require(
        ")" in heading
        and re.match(
            re.escape(label) + r"(?:s|stakes)?(?:presentedby[a-z0-9]+)?grade" + grade + r"purse",
            key(heading.split("Purse")[0].rsplit(")", 1)[-1] + "Purse"),
        )
    )
    result = reconcile(chart, entries, top, scratches, official_names, full_order=full_order)
    if full_order:
        require(going.casefold() == chart["going"].casefold())
        result["surface"] = kind
    off = chart_actual_time(chart["off_time_raw"], scheduled=scheduled.isoformat(), identity=identity)
    require(off and (not full_order or belmont_time_matches(off, actual)))
    check_catalogue(target, result)
    if current:
        if (
            target.get("winner")
            and current.get("winner")
            and not same_horse_name(target["winner"], current["winner"])
        ):
            raise ValueError("us_calendar_source_conflict")
        check_catalogue(current, result)
    duration = winning_duration(chart["winning_time"])
    require(duration and duration > 0)
    finish = datetime.fromisoformat(off) + timedelta(seconds=float(duration))
    require(
        all(
            datetime.fromisoformat(v["fetched_at"]) >= finish
            for v in [chart_doc, docs.get("recap", docs.get("nyra_result", card))]
        )
    )
    docs["chart"] = chart_doc
    result.update(
        off_time=off,
        scheduled_off_time=scheduled.isoformat(),
        off_time_basis="drf_actual_anchored_to_programme",
        runner_count_evidence=dict(
            basis="operator_entries_less_official_scratches",
            count=result["runner_count"],
            source_sha256=card["sha256"],
            scratch_sha256=docs.get("recap", card)["sha256"],
        ),
    )
    sources = {k: {f: v[f] for f in ("url", "sha256", "fetched_at")} for k, v in docs.items()}
    value = source_observation(
        result,
        target=target,
        sources=sources,
        route=store.route,
        now=store.now if archive else timezone.now(),
        operator_archive=archive,
    )
    if full_order:
        value["us_race_metadata"]["field_sources"]["surface"] = sources["nyra_result"]
    if time_conflict:
        if (event.source_refs.get("us_race_metadata") or {}).get("winning_time"):
            raise ValueError("us_winning_time_conflict")
        # 单场用时待核对，两个值仅留审计，不投影任一方或分段时间。
        value["roster_evidence"]["timing_conflict"] = {"recap": win, "chart": chart["winning_time"]}
        value["us_race_metadata"].update(winning_time="", winning_time_raw="", fractional_times=[])
        for field in ("winning_time", "fractional_times"):
            value["us_race_metadata"]["field_sources"].pop(field, None)
    value["roster_evidence"]["basis"] = "drf_operator"
    return value


class VerifiedOperatorResult(dict):
    """只在发现任务内部传递。JSON 序列化或内容变化后不能再用于首次绑定。"""

    def __init__(self, value, target, route):
        from .race_data_source_adapters import canonical_sha

        super().__init__(value)
        self.target_sha = canonical_sha(target)
        self.route_sha = route.digest
        self.observation_sha = canonical_sha(value)
        self.target_key = target["candidate_key"]

    def verified_event(self, route):
        from stable import models
        from .race_data_source_adapters import canonical_sha
        from .us_race_source import validate_final_roster

        require(
            self.route_sha == route.digest
            and self.observation_sha == canonical_sha(self)
            and self.get("roster_complete")
            and validate_final_roster(self)
        )
        events = list(
            models.RaceEvent.objects.filter(
                country_region="united_states",
                local_date=self["local_date"],
                source_refs__us_target_v1__candidate_key=self.target_key,
            ).select_related("race_series")[:2]
        )
        require(len(events) == 1)
        event = events[0]
        require(
            event.race_series_id
            and event.race_series.review_status == "approved"
            and not event.division_parent_id
            and event.year == event.edition_year == event.local_date.year
            and event.original_name == self["raw_names"][0]
            and canonical_sha(event.source_refs["us_target_v1"]) == self.target_sha
        )
        return event.pk


def operator_observation(
    store, event, binding, expected_number, current_target, *, chart_number="", registered=False
):
    from .us_racing_sources import candidate

    fetcher = store.fetcher
    day = event.local_date
    try:
        if isinstance(fetcher, OperatorArchive):
            receipt = fetcher.receipt
            require(
                receipt["event_id"] == event.pk
                and receipt["candidate_key"] == binding["candidate_key"]
                and (not expected_number or str(receipt["race_number"]) == expected_number)
            )
            value = operator_result(store, event, binding, str(receipt["race_number"]))
            for kind, status in [("order", "finished"), ("scratches", "scratched")]:
                require(receipt[kind] == [p["number"] for p in value["roster"] if p["status"] == status])
            return value

        def key_for(row):
            return candidate(
                "toba",
                venue=row["venue"],
                local_date=str(day),
                race_name=row["race_name"],
                source_race_id=row.get("source_race_id", ""),
            )["candidate_key"]

        from .equibase_chart import title_key

        fields = ("provider", "venue", "local_date", "grade", "distance_raw")
        if (
            not current_target
            or current_target.get("race_kind", "flat") != "flat"
            or title_key(binding["venue"], binding["race_name"])
            != title_key(binding["venue"], current_target["race_name"])
            or binding["candidate_key"] != key_for(binding)
            or current_target["candidate_key"] != key_for(current_target)
            or any(current_target.get(k) != binding.get(k) for k in fields)
        ):
            raise ValueError("us_calendar_source_conflict")
        if current_target["candidate_key"] != binding["candidate_key"] and not (
            registered
            and expected_number
            and not binding.get("source_race_id")
            and str(current_target.get("source_race_id")) == expected_number
        ):
            raise ValueError("us_calendar_source_conflict")
        result = operator_result(store, event, binding, expected_number or chart_number, current_target)
        result["roster_evidence"]["catalogue_sha256"] = current_target["raw_sha256"]
        return VerifiedOperatorResult(result, binding, store.route)
    except (IndexError, KeyError, TypeError, AttributeError, ZeroDivisionError) as exc:
        raise ValueError("us_operator_document_invalid") from exc
