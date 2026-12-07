"""解析 Equibase 官方单场标准 PDF。以 Fin 列的基线数字为名次。"""

import re
from collections import Counter
from datetime import datetime
from io import BytesIO

import pdfplumber
from pdfplumber.utils import extract_words

from .us_venues import VENUES
from .us_flat_results import horse_key, same_horse_name


# Equibase 成绩单的赛场抬头及已由留存原件核实的冠名。
CHART_VENUES = {"GP": "Gulfstream Park", "SA": "Santa Anita Park", "LRL": "Laurel Park",
                "PRX": "Parx Racing", "IND": "Horseshoe Indianapolis"}
TITLE_ALIASES = {("KEE", "visitlex elkhorn"): "elkhorn"}


def compact(value):
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def title_key(track, value):
    value = re.split(r"\s+presented by\s+", value, flags=re.I)[0]
    value = re.sub(r"\s+(?:Stakes|S\.?)\s*(?:\(G[123]\))?$", "", value, flags=re.I)
    normalized = " ".join(re.findall(r"[a-z0-9]+", value.casefold()))
    return TITLE_ALIASES.get((track, normalized), normalized)


def _rows(page):
    lines = page.extract_text_lines(x_tolerance=0.5)
    (header,) = [
        line
        for line in lines
        if "Pgm Horse Name (Jockey)" in line["text"] and " Fin " in line["text"]
    ]
    columns = {
        w["text"]: w["x0"] for w in extract_words(header["chars"], x_tolerance=0.5)
    }
    footer = next(
        line
        for line in lines
        if line["top"] > header["top"]
        and re.match(r"(Fractional|Final) Times?:", line["text"])
    )
    positions = sorted(columns.values())

    def cell(chars, label, *, baseline=None):
        lo = columns[label] - 0.5
        hi = next(x for x in positions if x > lo + 1) - 0.5
        selected = [c for c in chars if lo <= c["x0"] < hi and c["text"].strip()]
        if baseline is not None:
            selected = [c for c in selected if abs(c["y0"] - baseline) < 1]
        return "".join(c["text"] for c in sorted(selected, key=lambda c: c["x0"]))

    rows = []
    for line in lines:
        if not header["bottom"] < line["top"] < footer["top"]:
            continue
        chars = line["chars"]
        number = cell(chars, "Pgm")
        program_digits = [c for c in chars if columns["Pgm"] - 0.5 <= c["x0"] < columns["Horse"] - 0.5 and c["text"].isdigit()]
        if not program_digits:
            raise ValueError("equibase_unsupported_runner")
        foot = cell(chars, "Fin", baseline=program_digits[0]["y0"])
        name = re.search(
            r"\s" + re.escape(number) + r"\s+(.+?)\s*\(([^()]*)\)\s+\d{2,3}\s",
            line["text"],
        )
        pulled_up = foot == "---" and re.search(r"\bpulled up\b", line["text"], re.I)
        if (
            not name
            or not re.fullmatch(r"[1-9]\d*[A-Za-z]?", number)
            or not (pulled_up or re.fullmatch(r"[1-9]\d*", foot))
        ):
            raise ValueError("equibase_unsupported_runner")
        rows.append((number, name[1].strip(), None if pulled_up else int(foot)))
    if not rows or len({r[0] for r in rows}) != len(rows) or len({horse_key(r[1]) for r in rows}) != len(rows):
        raise ValueError("equibase_incomplete_table")
    ranks = Counter(r[2] for r in rows if r[2] is not None)
    if not ranks:
        raise ValueError("equibase_incomplete_placing")
    next_rank = 1
    for rank, count in sorted(ranks.items()):
        if rank != next_rank:
            raise ValueError("equibase_incomplete_placing")
        next_rank += count
    return rows


def _scratched_horses(text):
    scratch = re.search(r"^Scratched Horse\(s\):[ \t]*(.*?)(?=^Total WPS Pool:|^Pgm Horse |^Wager Type |\Z)", text, re.M | re.S)
    if not scratch:
        return []
    names = []
    for entry in " ".join(scratch[1].split()).split(","):
        match = re.fullmatch(r"(.+?)\s+\([^()]+\)", entry.strip())
        if not match:
            raise ValueError("equibase_scratch_entry_incomplete")
        names.append(match[1])
    return names


def parse_pdf(raw, *, day, track, number, race_name, card, starter_count=None):
    if not raw.startswith(b"%PDF-") or len(raw) > 8 * 1024 * 1024:
        raise ValueError("equibase_not_pdf")
    try:
        with pdfplumber.open(BytesIO(raw)) as pdf:
            if not 1 <= len(pdf.pages) <= 4:
                raise ValueError("equibase_page_count")
            page = pdf.pages[0]
            text = "\n".join(p.extract_text(x_tolerance=0.5) or "" for p in pdf.pages)
            header = re.fullmatch(
                r"(.+?)\s*-\s*(\w+ \d{1,2}, \d{4})\s*-\s*Race\s+(\d+)",
                text.splitlines()[0].strip(),
                re.I,
            )
            aliases = {compact(v) for v in VENUES[track][:2]}
            if track in CHART_VENUES:
                aliases.add(compact(CHART_VENUES[track]))
            if (
                not header
                or compact(header[1]) not in aliases
                or datetime.strptime(header[2], "%B %d, %Y").date() != day
                or int(header[3]) != number
            ):
                raise ValueError("equibase_chart_identity")
            title = re.search(r"^STAKES (.+?)(?: Grade | - |$)", text, re.M)

            if not title or not title_key(track, race_name) or title_key(track, title[1]) != title_key(track, race_name):
                raise ValueError("equibase_chart_title")
            if re.search(
                r"\b(?:disqualified|disqualification|placed (?:first|second|third)|corrected chart|revised chart)\b",
                text,
                re.I,
            ):
                raise ValueError("equibase_adjudication_requires_review")
            rows = _rows(page)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("equibase_chart_unreadable") from exc
    # 独立赛卡逐匹对照。仅从正式退赛栏确认额外参赛马的状态。
    by_name = {horse_key(name): (str(n), name) for n, name in card}
    if (
        (not card and starter_count != len(rows))
        or len(by_name) != len(card)
        or len({n for n, _ in card}) != len(card)
    ):
        raise ValueError("equibase_card_missing")
    ranks = Counter(r[2] for r in rows if r[2] is not None)
    participants = []

    def participant(n, name, rank, status):
        return dict(
            external_runner_id="number:" + n,
            number=n,
            horse_name=name,
            reported_finish_position=rank,
            status=status,
            raw_status=status,
            finish_time="",
            margin="",
            field_provenance={},
        )

    for n, name, rank in rows:
        reported_name = name
        if card:
            matched = by_name.pop(horse_key(name), None)
            if not matched or matched[0] != n or not same_horse_name(matched[1], name):
                raise ValueError("equibase_card_mismatch")
            name = matched[1]
        status = "dead_heat" if ranks[rank] > 1 else "finished"
        row = participant(n, name, rank, status if rank is not None else "pulled_up")
        row["field_provenance"]["chart_horse_name"] = reported_name
        participants.append(row)
    scratches = _scratched_horses(text)
    if len(scratches) != len(by_name) or {horse_key(n) for n in scratches} != set(
        by_name
    ):
        raise ValueError("equibase_scratches_mismatch")
    if any(not same_horse_name(s, by_name[horse_key(s)][1]) for s in scratches):
        raise ValueError("equibase_scratches_mismatch")
    for n, name in by_name.values():
        if not n:
            raise ValueError("equibase_card_number_missing")
        participants.append(participant(n, name, None, "scratched"))
    winning = re.search(r"\bFinal Time:\s*([\d:.]+)", text)
    return participants, winning[1] if winning else ""
