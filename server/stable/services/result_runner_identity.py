"""赛果专用、同场同号的证据关联；不改原名，不用于全局马匹归一。"""
import re
import unicodedata
from urllib.parse import urlsplit
from django.conf import settings

# 更新解析/关联规则时改变此版本，使既有确定性失败重新经过 writer 校验。
RESULT_PROCESSING_VERSION = 'result-identity-20261130-v1'
# JRA 同一届、同号的动态短写和静态正式全名；证据见本轮 fixtures/provenance。
JRA_REVIEWED_NAMES = {
    ('05202605081220261129', '18'): {
        'date': '2026-11-29',
        'names': ('エシカルダイヤモン', 'エシカルダイヤモンド'),
        'evidence_url': 'https://jra.jp/datafile/seiseki/g1/jc/result/jc2026.html',
        'evidence_sha256': 'c32b3f61393a31abbceb77b97f1857f3d0934cc7bf05ec851c57c913507acc7a',
    },
}
# 当前已核验 Del Mar 名册的括号产地语义；不移除任意括号、连字符或其他词。
ORIGIN_CODES = frozenset({'IRE','GB','FR','CHI','ARG','AUS','NZ','CAN','USA','JPN','GER','BRZ','PER','SAF'})


def text(value):
    return ' '.join(unicodedata.normalize('NFKC', str(value or '')).split()).casefold()


def origin_name(value):
    name = ' '.join(unicodedata.normalize('NFKC', str(value or '')).split())
    match = re.fullmatch(r'(.+) \(([A-Z]{2,3})\)', name)
    if match and match[2] in ORIGIN_CODES:
        return text(match[1]), match[2]
    return text(name), ''


def reviewed_name_match(*, event, source, runner, row, runners, rows):
    """仅处理名称不相等；任何歧义/槽位冲突都保持拒绝。"""
    if not settings.RACE_DATA_RESULT_IDENTITY_REPAIR_ENABLED:
        return False
    number = str(runner.horse_number or '')
    if (not number or number != row['number'] or row['external_runner_id'] != 'number:'+number
            or any((runner.manual_lock_flags or {}).values())
            or runner.raw_payload.get('substitution') or row['field_provenance'].get('substitution')):
        return False
    if runner.running_status in {'scratched','withdrawn','non_runner'} and row['status'] not in {'scratched','withdrawn','non_runner'}:
        return False
    if source.source_key == 'jra' and source.region_code == 'japan_jra':
        proof = JRA_REVIEWED_NAMES.get((source.external_race_id, number))
        if not proof or str(event.local_date) != proof['date'] or event.country_region != 'japan':
            return False
        names = {text(n) for n in proof['names']}
        return (text(runner.horse_name) in names and text(row['horse_name']) in names
                and sum(text(r.horse_name) in names for r in runners) == 1
                and sum(text(r['horse_name']) in names for r in rows) == 1)
    if (source.source_key != 'us_racing' or source.region_code != 'united_states'
            or event.country_region != 'united_states'
            or not re.fullmatch(r'DMR:\d{4}-\d{2}-\d{2}:\d{1,2}', source.external_race_id)
            or source.external_race_id.split(':')[1] != str(event.local_date)
            or urlsplit(source.canonical_url).hostname not in {'www.dmtc.com','www1.drf.com'}):
        return False
    left, lc = origin_name(runner.horse_name); right, rc = origin_name(row['horse_name'])
    if left != right or not (lc or rc) or (lc and rc and lc != rc):
        return False
    return (sum(origin_name(r.horse_name)[0] == left for r in runners) == 1
            and sum(origin_name(r['horse_name'])[0] == left for r in rows) == 1)


def match_evidence(*, source, runner, row):
    evidence = {'version': RESULT_PROCESSING_VERSION, 'external_race_id': source.external_race_id,
        'number': row['number'], 'roster_name': runner.horse_name, 'result_name': row['horse_name']}
    if source.source_key == 'jra':
        proof = JRA_REVIEWED_NAMES[(source.external_race_id, row['number'])]
        return {**evidence, 'method': 'reviewed_event_name_pair',
            'evidence_url': proof['evidence_url'], 'evidence_sha256': proof['evidence_sha256']}
    return {**evidence, 'method': 'del_mar_origin_suffix',
        'roster_origin': origin_name(runner.horse_name)[1], 'result_origin': origin_name(row['horse_name'])[1]}
