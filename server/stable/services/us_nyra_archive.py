"""纽约赛场离线单场核验，仅处理归档中经复核的无并列、无退赛及单匹拉停场景。"""

from datetime import datetime, timedelta
from fractions import Fraction
from hashlib import sha256
import re
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from .race_data_source_adapters import canonical_sha
from .us_stakes_schedule import race_name


def check(condition):
    if not condition:
        raise ValueError("nyra_archive_mismatch")


def text(node):
    return " ".join(node.get_text(" ", strip=True).split())


def read_review(event, route, now, fetch, target, source):
    review = fetch.nyra_review
    check(set(review) == {"race_number", "candidate_key", "event_id", "recap", "finish", "pulled_up"})
    check(all(isinstance(review[k], list) for k in ("finish", "pulled_up")))
    number = str(review["race_number"])
    day = event.local_date
    external = f"BEL:{day}:{number}"
    check(
        review["event_id"] == event.pk
        and review["candidate_key"] == target["candidate_key"]
        and target.get("provider") == "toba"
        and target["venue"] == "BEL"
        and target.get("race_kind") == "flat"
        and re.fullmatch("[1-9][0-9]?", number)
        and all(not target.get(k) or str(target[k]) == number for k in ("race_number", "source_race_id"))
        and (not source or source.external_race_id == external)
        and route.timezone == event.timezone_name == "America/New_York"
        and race_name(event.original_name) == race_name(target["race_name"])
    )
    base = "https://www.nyra.com/belmont/"
    sources = {}

    def document(role, url):
        check(route.permits_url(url))
        raw = fetch(url)
        check(
            raw.observed_at <= now and raw.observed_at.astimezone(ZoneInfo(route.timezone)).date() >= day
        )
        sources[role] = dict(
            url=url, sha256=sha256(raw).hexdigest(), fetched_at=raw.observed_at.isoformat()
        )
        return BeautifulSoup(raw, "lxml", from_encoding="utf-8")

    def race_page(kind, role):
        url = f"{base}racing/{kind}/?day={day}&limit={kind}&race={number}"
        page = document(role, url)
        current = page.select_one("button[data-dropdown-trigger]")
        check(
            current
            and text(current) == day.strftime("%A, %B %d").replace(" 0", " ")
            and day.strftime("%B %Y") in text(page)
            and [text(h) for h in page.select("header") if re.fullmatch(r"Race \d+", text(h))]
            == ["Race " + number]
        )
        return page

    card = race_page("entries", "card")
    result = race_page("results", "chart")
    check(re.fullmatch(re.escape(base) + r"news/[a-z0-9-]+/", review["recap"]))
    report = document("recap", review["recap"])
    recap = text(report)
    paragraphs = [text(p) for p in report.select("p")]
    # 这里只处理无更正、无退赛且明确拉停一匹的单场归档。
    check(
        not re.search(
            r"\b(?:SCR|scratched|dead[- ]heat\w*|DQ|disqualif\w*|inquiry|objection|amended|corrected)\b",
            " ".join(map(text, (card, result, report))),
            re.I,
        )
    )
    check(day.strftime("%b %d %Y").replace(" 0", " ") in recap and "Belmont Park" in recap)
    # 赛卡与结果页的实际场地、赛名及级别均须一致。计划时刻不能覆盖结果时刻。
    clocks = []
    for page in (card, result):
        identity = re.search(
            r"(\d+(?: \d+/\d+)?M) (Tapeta|Dirt|Turf) (\w+) (\d+:\d\d[ap]) at Belmont Park (.+? Stakes) \((G[123])\)",
            text(page),
        )
        check(identity)
        distance, surface, going, clock, name, grade = identity.groups()
        check(
            sum(map(Fraction, distance[:-1].split())) * 8 == Fraction(target["distance_raw"])
            and grade == target["grade"]
            and race_name(name) == race_name(target["race_name"])
            and name.removesuffix(" Stakes") in recap
        )
        clocks.append((distance, surface, going, clock))
    check(clocks[0][:2] == clocks[1][:2])
    off = datetime.combine(
        day, datetime.strptime(clock + "m", "%I:%M%p").time(), ZoneInfo(route.timezone)
    )
    check(all(datetime.fromisoformat(sources[k]["fetched_at"]) >= off for k in ("chart", "recap")))

    horses = {}
    for entry in card.find_all("div", class_="order-3"):
        # Soup Sieve 4 的 :has 不支持多级关系；保持两层都是直接子元素。
        if not any(child.find("a", recursive=False) for child in entry.find_all("div", recursive=False)):
            continue
        saddle = entry.parent.select_one('[class*="saddle-"]')
        if not saddle:
            check(entry.find_parent("footer") is not None)
            continue
        check(text(saddle) not in horses)
        connections = [text(t) for t in entry.select("div") if "•" in text(t)]
        check(len(connections) == 2 and re.match(r"^\d+lbs ", connections[1]))
        rider, trainer = connections[0].split(" • ")
        horses[text(saddle)] = (text(entry.a), rider, trainer, connections[1].split("lbs")[0])
    finish, pulled = review["finish"], review["pulled_up"]
    order = finish + pulled
    check(all(isinstance(n, str) and re.fullmatch(r"[1-9][0-9]?", n) for n in order))
    check(
        len(finish) >= 5
        and len(pulled) == 1
        and len(set(order)) == len(order) == len(horses)
        and set(order) == set(horses)
        and len({h[0] for h in horses.values()}) == len(horses)
    )
    count = re.findall(r"\bpost \d+-of-(\d+)\b", recap)
    check(count == [str(len(order))])
    table = result.select_one("table")
    check(table)
    paid = [(text(tr.td), text(tr.a)) for tr in table.select("tbody tr") if tr.td and tr.a]
    other_label = result.find(string=lambda value: value and value.strip() == "Also Rans")
    check(other_label)
    others = [
        (text(a.find_previous_sibling("strong")), text(a))
        for a in other_label.parent.parent.select("strong + a")
    ]
    # 第四名同时出现于前四表及 Also Rans，按马号与姓名核对重叠部分。
    expected = [(n, horses[n][0]) for n in order]
    check(paid == expected[:4] and others == expected[3:])
    short = [re.sub(r" \([A-Z]{2,3}\)$", "", name) for _, name in expected]
    check(len(set(short)) == len(short))
    check(len(re.findall(r"\bpulled up\b", recap, re.I)) == 1)
    # 限定主语，允许夹在马名与动作之间的非限定性从句。
    stopped = re.escape(short[-1]) + r"(?:, who [^,.]{1,100},)? was pulled up\b"
    check(any(re.search(stopped, line) for line in paragraphs))
    check(any(short[0] in line and "final time of" in line for line in paragraphs))
    tail = ", ".join(short[3:-2]) + " and " + short[-2] + " completing the order of finish"
    check(tail in recap and short[1] in recap and short[2] in recap)
    check(not target.get("field_size_raw") or str(len(order)) == str(target["field_size_raw"]))
    check(not target.get("winner") or target["winner"].casefold() == short[0].casefold())
    times = re.findall(r"final time of (\d+:[0-5]\d\.\d{2})\b", recap)
    check(len(times) == 1)
    minutes, seconds = times[0].split(":")
    earliest_finish = off + timedelta(minutes=int(minutes), seconds=float(seconds))
    check(
        all(
            datetime.fromisoformat(sources[k]["fetched_at"]) >= earliest_finish
            for k in ("chart", "recap")
        )
    )
    rows = []
    for index, n in enumerate(order, 1):
        horse, rider, trainer, weight = horses[n]
        dnf = n in pulled
        rows.append(
            dict(
                external_runner_id="number:" + n,
                number=n,
                horse_name=horse,
                reported_finish_position=None if dnf else index,
                status="did_not_finish" if dnf else "finished",
                raw_status="pulled up" if dnf else "finished",
                finish_time="",
                margin="",
                barrier="",
                jockey_name=rider,
                trainer_name=trainer,
                carried_weight=weight + " lb",
                field_provenance=dict(
                    source_url=sources["chart"]["url"],
                    card=sources["card"],
                    decision=sources["recap"],
                    field_units={"carried_weight": "lb"},
                ),
            )
        )
    proof = dict(
        kind="us_independent_final_roster",
        sources=sources,
        row_count=len(rows),
        runner_count=len(rows),
        roster_sha256=canonical_sha(expected),
        runner_count_evidence=dict(
            basis="nyra_recap", count=len(rows), source_sha256=sources["recap"]["sha256"]
        ),
    )
    chart = sources["chart"]
    return dict(
        provider=route.provider,
        region=route.region,
        identity_namespace=route.identity_namespace,
        operator=route.operator,
        external_race_id=external,
        canonical_url=chart["url"],
        fetched_at=chart["fetched_at"],
        raw_sha256=canonical_sha({k: v["sha256"] for k, v in sources.items()}),
        parser_version=route.parser_version,
        venue_key="BEL",
        local_date=str(day),
        timezone=route.timezone,
        meeting_session="single",
        race_number=number,
        raw_names=[target["race_name"]],
        off_time=off.isoformat(),
        roster=rows,
        result_source="nyra_archive",
        result_phase="official",
        roster_complete=True,
        roster_evidence=proof,
        us_race_metadata=dict(
            going=going,
            surface={"Tapeta": "synthetic", "Dirt": "dirt", "Turf": "turf"}[surface],
            surface_raw=surface,
            winning_time=times[0],
            off_time=off.isoformat(),
            off_time_basis="nyra_result_minute",
            source_url=chart["url"],
            source_sha256=chart["sha256"],
            observed_at=chart["fetched_at"],
            external_race_id=external,
            local_date=str(day),
            field_sources=dict(
                going=chart, surface=chart, winning_time=sources["recap"], off_time=chart
            ),
        ),
    )
