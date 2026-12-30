"""请求内赛事展示。只消费视图已准许公开的对象，不查赛果、不写业务数据。"""
from collections import Counter
from datetime import datetime, timezone, date, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import parse_qsl, urlsplit
import re
import unicodedata
import logging

from django.conf import settings
from django.db.models import CharField, Func

from stable.services.race_field_normalization import (
    display_field, parse_display_distance, parse_display_grade, parse_display_eligibility,
    parse_display_weight, parse_display_time, parse_display_margin, parse_display_number,
    parse_display_odds, parse_display_surface, parse_display_layout, parse_display_race_type, parse_display_money, _DISPLAY_CLASSES,
)
from stable.services.race_term_display import RaceTermResolver


def enabled():
    return getattr(settings, 'RACE_INFORMATION_NORMALIZED_DISPLAY_ENABLED', False)


def value(obj, name, default=''):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def attach(obj, fields):
    if isinstance(obj, dict):
        obj['public_display'] = fields
    else:
        obj.public_display = fields


def _catalog_meter_profile(obj, refs):
    """已核验官方目录的 m 字段合同；不对裸数字或仅有地区的记录推断单位。"""
    region = value(obj, 'country_region') or value(obj, 'race_region')
    year = value(obj, 'year', None) or value(obj, 'race_year', None)
    # 2026/27 同季跨公历年，按马会已登记的赛季目录及字段合同识别。
    if (year == 2027 and region == 'hong_kong'
            and refs.get('source_provider') == 'HKJC' and refs.get('source_authority') == 'official'
            and refs.get('season_label') == '2026/27' and refs.get('source_scope') == 'PatternRace'
            and refs.get('source_url') == 'https://racing.hkjc.com/contentAsset/api/getSeasonRaces'):
        return 'hkjc_pattern_2627_meter_v1'
    if year != 2026:
        return ''

    def official_path(key, host):
        raw_url = refs.get(key)
        if not isinstance(raw_url, str):
            return ''
        try:
            url = urlsplit(raw_url)
            if (url.scheme != 'https' or url.hostname != host or url.username is not None
                    or url.password is not None or url.port not in (None, 443)):
                return ''
            return url.path
        except ValueError:
            return ''

    kind = refs.get('source_kind')
    if region == 'japan' and kind == 'jra_official_graded_race_list':
        if official_path('primary', 'www.jra.go.jp') == '/datafile/seiseki/replay/2026/jyusyo.html':
            return 'jra_graded_2026_meter_v1'
    if region == 'japan' and kind == 'keiba_go_jp_dirt_graded_race_list':
        if (official_path('primary', 'www.keiba.go.jp').startswith('/pdf/uploads/')
                and official_path('secondary', 'www.keiba.go.jp') == '/dirtgraderace/2026/racelist/index.html'):
            return 'nar_graded_2026_meter_v1'
    if region == 'france' and kind == 'france_galop_groupes_listed_2026':
        if re.fullmatch(r'/sites/default/files/2026-\d{2}/groupes_listed_(?:plat|obstacles)_2026_v\d+\.pdf',
                        official_path('primary', 'www.france-galop.com')):
            return 'france_galop_2026_meter_v1'
    # HKJC 本地赛事的官方途程字段为米。reviewed_import 是既有导入记录文字，
    # 不把它的真值当单位证据或发布批准；发布权限仍由现有视图控制。
    if (region == 'hong_kong' and refs.get('source_provider') == 'HKJC'
            and official_path('source_url', 'racing.hkjc.com')):
        return 'hkjc_local_2026_meter_v1'
    return ''


# 仅接纳已核对的官方目录合同；早期香港本地等级不按现代国际等级解释。
_GRADE_SOURCE_PROFILES = (
    ('hkjc_group', 'hong_kong', 2017, 'primary', ('g2_g3_table',),
     r'^https://racing[.]hkjc[.]com/zh-hk/international-racing/g2-g3-races/index$'),
    ('hkjc_group', 'hong_kong', 2017, 'primary', ('event_hub_g1_child', 'event_hub_g1_single'),
     r'^https://campaigns[.]hkjc[.]com/racing-event-hub/ch/$'),
    ('hkjc_4yo', 'hong_kong', 2017, 'source_url', (),
     r'^https://racing[.]hkjc[.]com/contentAsset/api/getSeasonRaces$'),
    ('bha_premier_handicap', 'united_kingdom', 2023, 'primary', (),
     r'^https://media[.]britishhorseracing[.]com/bha/Publications/Pattern_Listed_Books/British_Jump_Pattern_Listed_[0-9]{4}[.]pdf$'),
)


def _grade_source_profile(obj, refs):
    for profile, region, first_year, key, kinds, pattern in _GRADE_SOURCE_PROFILES:
        year, url = value(obj, 'year'), refs.get(key)
        if (value(obj, 'country_region') == region and isinstance(year, int) and year >= first_year
                and isinstance(url, str) and re.fullmatch(pattern, url)
                and (not kinds or refs.get('source_kind') in kinds)):
            return profile
    return ''


def source_context(obj):
    refs = value(obj, 'source_refs', {})
    refs = refs if isinstance(refs, dict) else {}
    # 单位仅接受明确结构化说明；不由国家、域名或数字大小推断。
    units = refs.get('field_units', {})
    units = units if isinstance(units, dict) else {}
    catalog_profile = _catalog_meter_profile(obj, refs)
    from .race_field_normalization import _distance_syntax_text
    raw = _distance_syntax_text(unicodedata.normalize('NFKC', str(value(obj, 'distance_text') or '')).strip())
    profile = catalog_profile if re.fullmatch(r'\d+(?:\.\d+)?\s*m', raw, re.I) else ''
    unit_unverified = refs.get('unverified_distance_value') == str(value(obj, 'distance_text'))
    if unit_unverified:
        profile = ''
    distance_unit = units.get('distance_text', '') if isinstance(units.get('distance_text'), str) else ''
    if not distance_unit and value(obj, 'country_region') == 'united_kingdom':
        uk = refs.get('uk_race_metadata')
        if isinstance(uk, dict):
            race_id = uk.get('external_race_id')
            target = refs.get('uk_target_v1')
            if (isinstance(target, dict) and isinstance(race_id, str) and re.fullmatch(r'rac_\d+', race_id)
                    and target.get('external_race_id') == race_id
                    and uk.get('source_url') == f'https://api.theracingapi.com/v1/results/{race_id}'
                    and uk.get('local_date') == str(value(obj, 'local_date'))
                    and uk.get('distance_text') == value(obj, 'distance_text')
                    and re.fullmatch(r'\d+m(?:\d+f)?\d+y', raw)
                    and re.fullmatch(r'[a-f0-9]{64}', str(uk.get('source_sha256', '')))):
                distance_unit = 'mile'
    france_basic = refs.get('france_basic_v1', {})
    if value(obj,'country_region')=='france' and isinstance(france_basic,dict) and france_basic.get('version')==1:
        basic_fields=france_basic.get('fields', {})
        proof=basic_fields.get('distance', {}) if isinstance(basic_fields,dict) else {}
        if isinstance(proof,dict) and proof and re.sub(r'\s+','',raw).lower()!=re.sub(r'\s+','',str(proof.get('value',''))).lower():
            distance_unit=''  # 法国逐值单位证据不能随其它writer的异值更新继续沿用。
    conflict = bool(profile and distance_unit and distance_unit.lower() not in {'m', 'meter', 'metre', 'meters', 'metres', '米'})
    return {
        'provider': value(obj, 'source_name') or refs.get('source_provider', ''),
        'schema': refs.get('parser_version', ''),
        'language': refs.get('source_language', ''),
        'region': value(obj, 'country_region') or value(obj, 'race_region'),
        'year': value(obj, 'year', None) or value(obj, 'race_year', None),
        'distance_unit': distance_unit or ('meter' if profile else ''),
        'distance_profile': profile,
        'catalog_profile': catalog_profile,
        'grade_profile': _grade_source_profile(obj, refs),
        'distance_unit_conflict': conflict,
        'weight_unit': units.get('carried_weight', '') if isinstance(units.get('carried_weight'), str) else '',
        'odds_format': units.get('odds_value', '') if isinstance(units.get('odds_value'), str) else '',
        'margin_unit': units.get('margin', '') if isinstance(units.get('margin'), str) else '',
    }


def _time_fields(obj):
    from dataclasses import replace
    from .race_public_time import public_time
    stamp = public_time(obj)
    raw = {key: value(obj, key, None) for key in ('local_date','local_start_time','race_datetime','timezone_name')}
    if (value(obj, 'country_region') == 'united_states' and value(obj, 'status') == 'postponed'
            and not stamp.day and (value(obj, 'source_refs') or {}).get('us_postponement_v1')):
        return display_field(raw, '补赛日期待定'), display_field(raw, '开跑时间待定')
    state = 'conflict' if stamp.reason == 'time_conflict' else 'unknown' if stamp.reason == 'invalid_datetime' else 'missing'
    unknown = replace(display_field(raw, state=state, reason=stamp.reason), text='北京时间待定')
    return (display_field(raw, stamp.day.isoformat()) if stamp.day else unknown,
            display_field(raw, f'{stamp.clock:%H:%M}（北京时间）') if stamp.clock else unknown)


def event_grade_field(obj, *, context=None):
    ctx = context if context is not None else source_context(obj)
    return parse_display_grade(value(obj, 'grade_text'), normalized_grade=value(obj, 'normalized_grade'), context=ctx,
                               verified_race_name=value(obj, 'original_name') if ctx['catalog_profile'] == 'jra_graded_2026_meter_v1' else '')



def _postgresql_grade_capable(connection):
    """每个物理连接只读探测一次；缺少Unicode能力时关闭等级筛选投影。"""
    connection.ensure_connection()
    cached = getattr(connection, '_public_grade_capability', None)
    if cached is not None and cached[0] is connection.connection:
        return cached[1]
    with connection.cursor() as cursor:
        cursor.execute("""SELECT current_setting('server_encoding') = 'UTF8'
            AND EXISTS (SELECT 1 FROM pg_catalog.pg_proc p
                        JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                        WHERE n.nspname = 'pg_catalog' AND p.proname = 'normalize')
            AND EXISTS (SELECT 1 FROM pg_catalog.pg_collation
                        WHERE collname = 'und-x-icu' AND collprovider = 'i')""")
        capable = bool(cursor.fetchone()[0])
    connection._public_grade_capability = (connection.connection, capable)
    if not capable:
        logging.getLogger(__name__).error('公开等级查询所需的 PostgreSQL UTF8/NFKC/ICU 能力缺失；等级投影已关闭')
    return capable


class PublicGradeCode(Func):
    """分页前的可信等级表达式；不创建数据库函数或写持久字段。"""
    output_field = CharField()

    def __init__(self):
        super().__init__('grade_text', 'normalized_grade', 'original_name',
                         'country_region', 'year', 'source_refs')

    def as_sqlite(self, compiler, connection, **extra_context):
        # SQLite 开发环境没有 NFKC；连接级纯函数在 WHERE 中执行同一解析器。
        import json
        connection.ensure_connection()

        def code(raw, stored, name, region, year, refs):
            obj = dict(grade_text=raw, normalized_grade=stored, original_name=name,
                       country_region=region, year=year, source_refs=json.loads(refs or '{}'))
            return event_grade_field(obj).code or ''

        connection.connection.create_function('uma_public_grade_code', 6, code, deterministic=True)
        return super().as_sql(compiler, connection, function='uma_public_grade_code', **extra_context)

    def as_postgresql(self, compiler, connection, **extra_context):
        if not _postgresql_grade_capable(connection):
            return '%s', ['']
        # 与 str.strip()/re 的 Unicode 空白集合一致；NFKC 由 PostgreSQL 原生执行。
        whitespace = ''.join(chr(i) for i in range(0x3001) if chr(i).isspace())
        # PostgreSQL text 不允许NUL；其余C0前导字符与urlsplit清理规则一致。
        controls = ''.join(chr(i) for i in range(1, 33))
        compiled = [compiler.compile(expr) for expr in self.source_expressions]
        fields = ', '.join(sql for sql, _ in compiled)
        params = [param for _, values in compiled for param in values]
        from .race_field_normalization import _DISPLAY_GRADE_LABELS, _DISPLAY_GRADE_PATTERN
        labels = tuple(_DISPLAY_GRADE_LABELS)
        # URLsplit 的 scheme/hostname 不区分大小写，目录 path 则严格匹配。
        host = ''.join('[' + c.lower() + c.upper() + ']' if c.isalpha() else ('[.]' if c == '.' else c)
                       for c in 'https://www.jra.go.jp')
        url_pattern = '^' + host + r'(?::(?:0*443)?)?/datafile/seiseki/replay/2026/jyusyo[.]html(?:[?#].*)?$'
        profile_clauses, profile_params = [], []
        for profile, region, first_year, key, kinds, pattern in _GRADE_SOURCE_PROFILES:
            clause = "WHEN region = %s AND edition >= %s AND jsonb_typeof(refs->%s) = 'string' AND refs->>%s ~ %s"
            profile_params.extend([region, first_year, key, key, pattern])
            if kinds:
                clause += " AND refs->>'source_kind' = ANY(%s)"
                profile_params.append(list(kinds))
            profile_clauses.append(clause + " THEN %s")
            profile_params.append(profile)
        profile_sql = "CASE " + " ".join(profile_clauses) + " ELSE '' END"
        sql = """(SELECT CASE
            WHEN original_text = '' THEN CASE WHEN stored = ANY(%s) THEN stored ELSE '' END
            WHEN char_length(original_text) > 512 THEN ''
            WHEN parsed_code <> '' AND (stored = '' OR stored = parsed_code) THEN parsed_code
            ELSE '' END
          FROM (SELECT CASE
              WHEN parts IS NOT NULL THEN
                (CASE WHEN parts[1] IN ('JPN','JG') THEN parts[1] ELSE 'G' END) ||
                (CASE parts[2] WHEN 'I' THEN '1' WHEN 'II' THEN '2' WHEN 'III' THEN '3' ELSE parts[2] END)
              WHEN compact IN ('L','LISTED','リステッド','リステッド競走') THEN 'L'
              WHEN compact IN ('OP','OPEN','オープン') THEN 'OP'
              WHEN grade_profile = 'hkjc_group' AND original_text IN ('一级赛','一級賽') THEN 'G1'
              WHEN grade_profile = 'hkjc_group' AND original_text IN ('二级赛','二級賽') THEN 'G2'
              WHEN grade_profile = 'hkjc_group' AND original_text IN ('三级赛','三級賽') THEN 'G3'
              WHEN grade_profile = 'bha_premier_handicap' AND original_text = 'PREMIER HANDICAP' THEN 'G3'
              ELSE '' END AS parsed_code, original_text, stored
            FROM (SELECT regexp_match(compact, %s) AS parts,
                         compact, original_text, stored, grade_profile
              FROM (SELECT regexp_replace(regexp_replace(text, %s, ''), %s, '', 'g') AS compact,
                           original_text, stored, grade_profile
                FROM (SELECT CASE WHEN verified_name <> '' AND right(original_text, char_length(verified_name)+1) = ' ' || verified_name
                          THEN rtrim(left(original_text, char_length(original_text)-char_length(verified_name)-1), %s)
                          ELSE original_text END AS text, original_text, stored, grade_profile
                  FROM (SELECT upper(btrim(normalize(coalesce(raw,''), NFKC), %s) COLLATE "und-x-icu") AS original_text,
                               upper(btrim(normalize(coalesce(norm,''), NFKC), %s) COLLATE "und-x-icu") AS stored,
                               CASE WHEN region = 'japan' AND edition = 2026
                                 AND refs->>'source_kind' = 'jra_official_graded_race_list'
                                 AND jsonb_typeof(refs->'primary') = 'string'
                                 AND regexp_replace(ltrim(refs->>'primary', %s), E'[\\t\\r\\n]', '', 'g') ~ %s
                                 THEN upper(btrim(normalize(coalesce(name,''), NFKC), %s) COLLATE "und-x-icu")
                                 ELSE '' END AS verified_name, """ + profile_sql + """ AS grade_profile
                    FROM (SELECT """ + fields + """ ) AS input(raw,norm,name,region,edition,refs)
                  ) AS normalized
                ) AS suffix_checked
              ) AS compacted
            ) AS matched
          ) AS resolved)"""
        return sql, [list(labels), '^'+_DISPLAY_GRADE_PATTERN+'$', '^重[赏賞]['+whitespace+']*', '['+whitespace+'・.\\-]',
                     whitespace, whitespace, whitespace, controls, url_pattern, whitespace, *profile_params, *params]


def filter_public_grade(queryset, codes):
    return queryset.alias(credible_public_grade=PublicGradeCode()).filter(credible_public_grade__in=codes)

def _edition_proof(obj, field):
    refs = value(obj, 'source_refs', {}) or {}
    evidence = refs.get('edition_fields_v1') if isinstance(refs, dict) else None
    proof = evidence.get(field) if isinstance(evidence, dict) else None
    if not isinstance(proof, dict) or not proof.get('value'):
        return {}
    if (proof.get('value') != value(obj, field) or proof.get('slug') != value(obj, 'slug')
            or proof.get('date') != str(value(obj, 'local_date'))
            or not re.fullmatch(r'[0-9a-f]{64}', str(proof.get('sha256', '')))):
        return {}
    source = proof.get('source')
    if not isinstance(source, str) or not value(obj, 'slug') or not value(obj, 'local_date'):
        return {}
    region = value(obj, 'country_region')
    day = str(value(obj, 'local_date'))
    hosts = {
        'japan': r'https://www\.jra\.go\.jp/datafile/seiseki/(?:replay/'+day[:4]+r'/\d+|g1/[a-z0-9]+/result/[a-z0-9]+)\.html',
        'united_kingdom': r'https://www\.sportinglife\.com/racing/results/'+day+r'/[a-z0-9-]+/\d+/[a-z0-9-]+(?:#video-player)?',
        'united_states': r'https://www\.equibase\.com/yearbook/Result\.cfm\?cy=USA&de=[A-Z]&rd='+day+r'&rn=\d+&tk=[A-Z0-9]+',
        'france': r'https://www\.france-galop\.com/fr/course/detail/'+day[:4]+r'/[A-Z]/[A-Za-z0-9%=_-]+',
    }
    if (region == 'united_kingdom' and field == 'eligibility_text'
            and source == f'https://media.britishhorseracing.com/bha/Publications/Pattern_Listed_Books/British_Flat_Pattern_Listed_{day[:4]}.pdf'):
        catalogue = refs.get('uk_catalogue_v1') or {}
        target = refs.get('uk_target_v1') or {}
        if (proof.get('physical_page') and catalogue.get('physical_page') == proof['physical_page']
                and catalogue.get('source_url') == source and catalogue.get('source_sha256') == proof['sha256']
                and catalogue.get('name') and proof.get('catalogue_name') == catalogue['name']
                and target.get('reviewed_date') == day):
            return proof
        return {}
    if region == 'hong_kong':
        def card_key(url):
            if not isinstance(url, str) or not re.fullmatch(r'https://racing\.hkjc\.com/(?:en-us|zh-hk)/local/information/(?:archive/)?localresults\?[^#]+', url):
                return None
            query = [(k.lower(), v) for k, v in parse_qsl(urlsplit(url).query)]
            values = dict(query)
            if (len(query) != 3 or set(values) != {'racedate', 'racecourse', 'raceno'}
                    or values['racedate'] != day.replace('-', '/') or values['racecourse'] not in ('ST', 'HV')
                    or not re.fullmatch(r'[1-9]\d?', values['raceno'])):
                return None
            return values
        key = card_key(source)
        if not key or key != card_key(refs.get('result_url')):
            return {}
    elif not re.fullmatch(hosts.get(region, r'(?!)'), source):
        return {}
    if region == 'united_states' and field == 'eligibility_text':
        original = proof.get('original')
        if not isinstance(original, str) or not re.search(r'\b(?:year|years)[ -]+old|\byearlings?\b', original, re.I):
            return {}
        if proof['sha256'] in {refs.get(k) for k in ('inventory_artifact_sha256', 'raw_source_cache_sha256', 'source_cache_sha256') if refs.get(k) and refs.get('source_provider') in ('toba', 'tjcis')}:
            return {}
    return proof


def event_eligibility_field(obj):
    raw = value(obj, 'eligibility_text')
    if value(obj, 'country_region') == 'united_kingdom':
        proof = _edition_proof(obj, 'eligibility_text')
        if proof.get('physical_page'):
            entry = re.fullmatch(r'for (two|three) yrs old( and upwards)? (fillies(?: and mares)?|colts(?: and (?:fillies|geldings))?) only', str(proof.get('original', '')), re.I)
            if entry:
                age = {'two': 2, 'three': 3}[entry[1].lower()]
                sex = {'fillies': '仅限雌马', 'fillies and mares': '仅限雌马', 'colts': '仅限未去势雄马',
                       'colts and fillies': '仅限雄马和雌马（不含阉马）', 'colts and geldings': '仅限雄马和阉马'}[entry[3].lower()]
                text = f'{age}岁' + ('及以上' if entry[2] else '') + ' · ' + sex
                return display_field(raw, text, min_age=age, max_age=None if entry[2] else age, age_open_ended=bool(entry[2]))
    if value(obj, 'country_region') == 'japan':
        match = re.fullmatch(r'(\d{1,2})歳(?:牡・牝|牡馬・牝馬)', str(raw or '').strip())
        if match and 1 <= int(match[1]) <= 30:
            age = int(match[1])
            return display_field(raw, f'{age}岁 · 仅限雄马和雌马（不含阉马）', min_age=age, max_age=age)
    return parse_display_eligibility(raw)


def event_fields(obj):
    ctx = source_context(obj)
    date_field, time_field = _time_fields(obj)
    grade_raw = value(obj, 'grade_text')
    surface_raw = value(obj, 'surface')
    race_type = value(obj, 'race_type_text')
    if not race_type and (value(obj, 'country_region') in {'france', 'united_states', 'united_kingdom'}
                          or _edition_proof(obj, 'normalized_race_type')):
        race_type = value(obj, 'normalized_race_type')
    if race_type in ('', None, 'unknown') and surface_raw == 'jumps':
        race_type = 'jumps'
    from .race_field_normalization import _display_text
    import re
    class_text = _display_text(grade_raw).upper()
    klass = _DISPLAY_CLASSES.get(class_text, '')
    wins = re.fullmatch(r'([123])勝(?:クラス)?', class_text)
    if wins: klass = wins[1] + '胜级'
    fields = {
        'name': display_field(value(obj, 'chinese_name') or value(obj, 'race_name') or value(obj, 'original_name'),
                              value(obj, 'chinese_name') or value(obj, 'race_name') or value(obj, 'original_name'), state='preserved'),
        'grade': event_grade_field(obj, context=ctx),
        'distance': (display_field(value(obj, 'distance_text'), state='conflict', reason='source_unit_conflict', context=ctx)
                     if ctx['distance_unit_conflict'] else
                     parse_display_distance(value(obj, 'distance_text'), unit_hint=ctx['distance_unit'], context=ctx)),
        'surface': parse_display_surface(surface_raw),
        'race_type': parse_display_race_type(race_type),
        'layout': parse_display_layout(value(obj,'course_layout_text')),
        'prize': (parse_display_money(value(obj,'prize_amount'), currency=value(obj,'prize_currency'), kind='total')
                  if value(obj,'prize_amount', None) is not None else parse_display_money(value(obj,'prize_text'))),
        'weather': display_field('',state='missing',reason='unsupported_missing_source'),
        'going': display_field(value(obj,'going_text'),state='unknown' if value(obj,'going_text') else 'missing',reason='going_profile_required' if value(obj,'going_text') else 'unsupported_missing_source'),
        'race_class': display_field(grade_raw, klass) if klass else display_field('', state='missing', reason='missing'),
        'eligibility': event_eligibility_field(obj),
        'racecourse': display_field(value(obj, 'racecourse'), value(obj, 'racecourse'), state='preserved'),
        'date': date_field, 'time': time_field,
    }
    from .france_basic_fields import display_fields
    fields = display_fields(obj, fields)
    entry_proof = _edition_proof(obj, 'eligibility_text')
    if entry_proof.get('original') and fields['eligibility'].state == 'normalized':
        fields['entry_rules_original'] = display_field(entry_proof['original'], entry_proof['original'])
        if entry_proof.get('physical_page') and entry_proof['source'].startswith('https://media.britishhorseracing.com/'):
            pdf_url = entry_proof['source'] + '#page=' + str(entry_proof['physical_page'])
            fields['entry_rules_document'] = display_field(pdf_url, pdf_url)
    refs = value(obj, 'source_refs', {}) or {}
    metadata = refs.get('us_race_metadata', {}) if isinstance(refs, dict) else {}
    fields['race_time'] = parse_display_time(metadata.get('winning_time', '') if value(obj,'country_region')=='united_states' else '')
    if value(obj,'country_region')=='united_states':
        if metadata.get('surface') in {'turf','dirt','synthetic'} and not (value(obj,'manual_lock_flags',{}) or {}).get('surface'):
            fields['surface'] = parse_display_surface(metadata['surface'])
        race_kind = metadata.get('race_kind') or refs.get('us_target_v1', {}).get('race_kind')
        if race_kind:
            fields['race_type'] = parse_display_race_type(race_kind)
        splits=[parse_display_time('0'+v if v.startswith(':') else v) for v in metadata.get('fractional_times',[])]
        fields['fractional_times']=display_field('', ' / '.join(v.text for v in splits)) if splits and all(v.state=='normalized' for v in splits) else display_field('',state='missing')
        going=str(metadata.get('going','')).strip().lower()
        labels={'firm':'快地','good':'好地','soft':'软地','yielding':'软地','heavy':'大烂地','fast':'快地','sloppy':'湿泥地','muddy':'泥泞地'}
        raw_going = str(metadata.get('going_raw') or going).strip()
        if not going and _edition_proof(obj, 'going_text'):
            raw_going = str(value(obj, 'going_text')).strip()
            going = re.sub(r'\s*\(sealed\)$', '', raw_going.lower())
        labels['wet fast'] = '湿快地'
        if going in labels and re.fullmatch(re.escape(going) + r'(?:\s*\(sealed\))?', raw_going, re.I):
            fields['going_original'] = display_field(raw_going, raw_going, state='preserved')
            raw_going = going + (' (Sealed)' if '(' in raw_going else '')
        if going:fields['going']=display_field(raw_going,labels[going]+'（'+raw_going+'）',state='normalized') if going in labels else display_field(raw_going,raw_going,state='preserved')
    if value(obj, 'country_region') == 'hong_kong':
        rail = value(obj, 'course_layout_text')
        if _edition_proof(obj, 'course_layout_text') and re.fullmatch(r'[ABC](?:\+\d)?', rail):
            fields['layout'] = display_field(rail, rail + '跑道')
        if _edition_proof(obj, 'going_text'):
            fields['going'] = display_field(value(obj, 'going_text'), value(obj, 'going_text'), state='preserved')
    if value(obj,'country_region')=='united_kingdom':
        uk=refs.get('uk_race_metadata',{})
        going=str(value(obj,'going_text','') or '').strip()
        if going:fields['going']=display_field(going,going,state='preserved')
        fields['race_time']=parse_display_time(uk.get('winning_time_detail',''))
        from dataclasses import replace
        if refs.get('uk_catalogue_v1',{}).get('prize_stage')=='announced' and fields['prize'].state=='normalized':
            fields['prize']=replace(fields['prize'],text=fields['prize'].text+'（计划总奖金）')
        winner=parse_display_money(uk.get('winner_prize_amount',''),currency=uk.get('prize_currency',''),kind='winner')
        if winner.state=='normalized':
            label='冠军奖金'+('（公布）' if uk.get('winner_prize_stage')=='announced' else '')
            fields['prize']=replace(winner,text=(fields['prize'].text+'；' if fields['prize'].state=='normalized' else '')+label+' '+winner.text)
    if value(obj,'country_region')=='united_states':
        schedule=(value(obj,'source_refs',{}) or {}).get('us_pre_race_schedule',{})
        if schedule.get('prize_stage')=='announced' and fields['prize'].state=='normalized':
            from dataclasses import replace
            fields['prize']=replace(fields['prize'],text=fields['prize'].text+'（计划）')
    return fields


_STATUS_LABELS = {'nominated': '已报名', 'expected': '预想参赛', 'prospective': '预想参赛', 'did_not_finish': '未完赛', 'dnf': '未完赛', 'pulled_up': '拉停', 'unseated_rider': '骑师落马',
                  'fell': '跌倒', 'brought_down': '被碰倒', 'disqualified': '取消资格', 'scratched': '退赛',
                  'withdrawn': '取消出走', 'non_runner': '未出赛', 'declared': '已出走登记',
                  'refused': '拒跑', 'reinstated': '恢复出走', 'running': '进行中', 'unknown': '未知', 'finished': '完赛', 'dead_heat': '同着'}
_NON_FINISH = set(_STATUS_LABELS) - {'declared', 'nominated', 'expected', 'prospective', 'running', 'reinstated', 'unknown', 'finished', 'dead_heat'}


def _position(row, *, horse_record=False):
    status = str(value(row, 'running_status') or value(row, 'normalized_result_status') or value(row, 'result_status')).lower()
    if status in _NON_FINISH:
        return display_field(status, _STATUS_LABELS[status])
    refs = value(row, 'source_refs', {}) or {}
    refs = refs if isinstance(refs, dict) else {}
    position = (value(row, 'reported_finish_position', None) or value(row, 'official_finish_position', None)
                or refs.get('official_finish_position'))
    if position is None and horse_record:
        position = value(row, 'finish_position')
        if not position and value(row, 'result_status') == 'won':
            position = 1
        abbreviations = {'DNF': '未完赛', 'PU': '拉停', 'SCR': '退赛', 'DQ': '取消资格'}
        if str(position).upper() in abbreviations:
            return display_field(position, abbreviations[str(position).upper()])
    if position is None:
        # 历史行已有视图投影可作为展示依据，不能把数据库排序字段当名次。
        position = value(row, 'public_position') or value(row, 'display_finish_position')
        if value(row, 'finish_position', None) == position and hasattr(row, 'official_finish_position'):
            return display_field(position, state='unknown', reason='ordering_position_unverified')
    if position is None or position == '':
        return display_field(position, state='missing', reason='missing')
    text = str(position)
    if not text.isdigit() or int(text) <= 0:
        return display_field(text, text, state='preserved') if text in _STATUS_LABELS.values() else display_field(text, state='unknown', reason='position_unknown')
    label = f'并列第{int(text)}' if status == 'dead_heat' else str(int(text))
    return display_field(position, label, code=str(int(text)))


def reviewed_winner_time(event, row):
    """仅将已核准的比赛总用时关联到同版本唯一冠军。保留原始成绩单。"""
    if (value(event, 'country_region') != 'united_states' or value(event, 'status') != 'finished'
            or value(row, 'reported_finish_position') != 1 or value(row, 'running_status') != 'finished'
            or value(row, 'finish_time') or value(row, 'public_finish_time')):
        return ''
    refs = value(event, 'source_refs') or {}
    proof = refs.get('us_clock_review_v1') or {}
    meta = refs.get('us_race_metadata') or {}
    if (proof.get('winning_time') and proof.get('revision_id') and proof.get('external_race_id')
            and meta.get('winning_time') in ('', None, proof['winning_time'])
            and proof.get('chart', {}).get('sha256') == meta.get('source_sha256')
            and proof.get('chart', {}).get('sha256') and proof.get('report', {}).get('sha256')
            and proof.get('external_race_id') == meta.get('external_race_id')
            and proof.get('event_id') == value(event, 'id') == value(row, 'event_id')
            and proof.get('revision_id') == (value(row, 'source_refs') or {}).get('revision_id')
            and proof.get('number') == value(row, 'horse_number')
            and proof.get('winner') == value(row, 'horse_name')):
        return proof['winning_time']
    return ''


def _result_time(row, raw):
    from .france_sources import geny_key
    refs = value(row, 'source_refs', {}) or {}
    if refs.get('uk_paid_v1') and raw == '-':
        return parse_display_time('')
    hint = ''
    if isinstance(refs, dict):
        try:
            if geny_key(refs.get('primary', ''))[4] == 'arrivee-rapports':
                hint = 'geny_minutes_seconds'
        except (ValueError, TypeError):
            pass
    return parse_display_time(raw, format_hint=hint)


def row_fields(row, *, horse_record=False):
    ctx = source_context(row)
    refs = value(row, 'source_refs', {}) or {}
    margin = value(row, 'margin')
    if (margin == 'CTT' and refs.get('margin_basis') == 'previous_finisher'
            and str(refs.get('primary', '')).startswith('https://www.france-galop.com/fr/course/detail/')):
        margin = 'short head'
    if refs.get('uk_paid_v1') and isinstance(margin, str):
        if margin == '-':
            margin = ''
        elif re.fullmatch(r'\.[0-9]+', margin):
            margin = '0' + margin
    status = value(row, 'running_status') or value(row, 'result_status')
    fields = {
        'weight': parse_display_weight(value(row, 'carried_weight'), unit_hint=ctx['weight_unit']),
        'finish_time': _result_time(row, value(row, 'public_finish_time') if hasattr(row, 'public_finish_time') or isinstance(row, dict) and 'public_finish_time' in row else value(row, 'finish_time')),
        'margin': parse_display_margin(margin, unit_hint=ctx['margin_unit']),
        'horse_number': parse_display_number(value(row, 'horse_number')),
        'barrier': parse_display_number(value(row, 'barrier')),
        'popularity': parse_display_number(value(row, 'popularity'), popularity=True),
        'odds': parse_display_odds(value(row, 'odds_value'), odds_format=ctx['odds_format']),
        'position': _position(row, horse_record=horse_record),
        'status': display_field(status, _STATUS_LABELS.get(status, '待核实')) if status else display_field(status, state='missing', reason='missing'),
    }
    # 仅已验证的 NAR 报名预览附加此临时标签，不从正式名单的持久化来源字段推断。
    selection = value(row, 'public_nar_selection_status')
    if selection in {'选定', '候补'}:
        fields['status'] = display_field(selection, selection)
    if refs.get('uk_paid_v1') and status in {'non_runner','scratched','withdrawn'}:
        fields['odds']=display_field('',state='missing',reason='withdrawn_quote')
    if refs.get('uk_paid_v1') and fields['odds'].state=='normalized' and refs.get('odds_source'):
        from dataclasses import replace
        source=refs['odds_source'];label='SP' if source=='TRA SP' else source+' 赛前报价'
        fields['odds']=replace(fields['odds'],text=fields['odds'].text+'（'+label+'）')
    return fields



def horse_record_fields(record, *, event_source=None):
    """页面及盘点共用历史记录适配；只使用已加载的关联与既有公开计时。"""
    source = event_source or record
    fields = event_fields(source)
    if event_source is None or fields['date'].state == 'missing':
        day = value(record, 'race_date', None)
        # Historical date-only horse records remain source dates, not invented Beijing instants.
        fields['date'] = display_field(day, str(day), state='preserved', reason='historical_date_only') if day else display_field('', state='missing')
        if not day and value(record, 'race_year', None):
            fields['date'] = display_field(value(record, 'race_year'), str(value(record, 'race_year')), state='preserved', reason='year_only')
    fields.update(row_fields(record, horse_record=True))
    linked = getattr(getattr(record, '_state', None), 'fields_cache', {}).get('result')
    if linked is not None and value(linked, 'is_confirmed', False):
        fields['finish_time'] = _result_time(linked, value(record, 'public_finish_time', value(linked, 'finish_time')))
    elif not hasattr(record, 'public_finish_time') and not (isinstance(record, dict) and 'public_finish_time' in record):
        fields['finish_time'] = parse_display_time('')
    return fields


def prepare_context(context, *, force=False):
    """明确遍历公开context白名单；绝不访问event.results或其他reverse manager。"""
    if not force and not enabled():
        return context
    context['race_information_enabled'] = True
    events, rows, records, winner_entries = [], [], [], []
    history_rows = set()
    candidate_previews = []
    for key in ('event', 'next_key_race', 'teaser_event', 'canonical_product_event'):
        if context.get(key) is not None:
            events.append(context[key])
    for key in ('focus_events', 'series_events'):
        events.extend(context.get(key) or [])
    for group in context.get('groups') or []:
        events.extend(group['events'])
    for entry in context.get('today_races') or []:
        events.append(entry['event'])
        if entry.get('winner'):
            row = SimpleNamespace(horse_name=entry['winner'])
            rows.append((entry['event'], row))
            winner_entries.append((entry, row))
    for link in context.get('race_links') or []:
        events.append(link.event)
    for key in ('race_records', 'major_wins'):
        for record in context.get(key) or []:
            records.append(record)
    event = context.get('event')
    for key in ('runners', 'results', 'history_winners', 'top_results'):
        rows.extend((event, row) for row in context.get(key) or [])
        if key == 'history_winners':
            history_rows.update(id(row) for row in context.get(key) or [])
    if context.get('winner') is not None and not isinstance(context['winner'], str):
        rows.append((event, context['winner']))
    # 仅后台context提供候选；临时复制，不更改候选diff、状态或人工锁。
    for candidate in context.get('candidates') or []:
        payload = value(candidate, 'candidate_payload', {})
        candidate.normalized_preview = []
        if value(candidate, 'module') == 'basic' and isinstance(payload, dict):
            preview = {key: value(event, key) for key in ('chinese_name', 'original_name', 'grade_text', 'distance_text', 'racecourse', 'country_region', 'year', 'source_refs')}
            preview.update({key: val for key, val in payload.items() if key in preview})
            if 'distance_text' in payload or 'grade_text' in payload:
                # 候选距离/等级须用自身证据，不能继承旧字段的来源合同。
                preview['source_refs'] = payload.get('source_refs', {})
            events.append(preview)
            candidate_previews.append((candidate, preview))
        elif value(candidate, 'module') in {'runners', 'results', 'history_winners'}:
            items = payload if isinstance(payload, list) else payload.get('items', []) if isinstance(payload, dict) else []
            for item in items[:20]:
                if isinstance(item, dict):
                    preview = dict(item)
                    if value(candidate, 'module') == 'results':
                        # 仅后台候选合同：apply将finish_position投影为官方名次。
                        preview['reported_finish_position'] = item.get('official_finish_position') or item.get('finish_position')
                    rows.append((event, preview))
                    if value(candidate, 'module') == 'history_winners':
                        history_rows.add(id(preview))
                    candidate_previews.append((candidate, preview))
    events = list({id(e): e for e in events}.values())
    records = list({id(r): r for r in records}.values())
    for e in events:
        rows.extend((e, row) for row in value(e, 'top_results', []) or [])
        winner = value(e, 'public_winner_result', None)
        if winner is not None:
            rows.append((e, winner))
    rows = list({id(r): (e, r) for e, r in rows}.values())
    resolver = RaceTermResolver(mode='strict_display_v1').strict
    name_requests = []

    def add_name(obj, key, raw, kind, ctx, identity=None):
        args = (str(raw or ''), kind, ctx['region'], ctx['language'], ctx['year'], identity)
        resolver.add(*args)
        name_requests.append((obj, key, args))

    for e in events + records:
        source = e
        if e in records:
            # 只复用select_related已经取出的公开关联，不触发隐式查询。
            linked = getattr(getattr(e, '_state', None), 'fields_cache', {}).get('event')
            if linked is not None and value(linked, 'visibility_status') == 'published':
                source = linked
        fields = horse_record_fields(e, event_source=source if source is not e else None) if e in records else event_fields(source)
        attach(e, fields)
        ctx = source_context(source)
        raw_name = value(source, 'original_name') or value(source, 'race_name')
        chinese = value(source, 'chinese_name')
        if not chinese or chinese == raw_name:
            add_name(e, 'name', raw_name, 'race', ctx)
        add_name(e, 'racecourse', value(source, 'racecourse'), 'racecourse', ctx)
    for e, row in rows:
        fields = row_fields(row)
        if clock := reviewed_winner_time(e, row):
            # 仅在已获准公开的冠军行与复核版本匹配时补充详情总用时。
            # 不覆盖采集器管理的原始 metadata，避免同值回放擦除复核结果。
            fields['finish_time'] = parse_display_time(clock)
            if e is event:
                value(e, 'public_display')['race_time'] = fields['finish_time']
        attach(row, fields)
        ctx = source_context(row)
        event_ctx = source_context(e) if e is not None else {}
        for key in ('region', 'year'):
            ctx[key] = ctx[key] or event_ctx.get(key)
        for key, kind in (('horse_name', 'horse'), ('jockey_name', 'jockey'), ('trainer_name', 'trainer')):
            # 历届冠军必须使用冠军年份；无身份字段时保持歧义，不猜 raw_payload。
            identity = {'race_year': value(row, 'winner_year') if id(row) in history_rows
                        else value(row, 'winner_year') or ctx['year']}
            if kind == 'horse':
                identity.update({field: value(row, field) for field in ('birth_year', 'sire', 'dam', 'age')})
            add_name(row, key, value(row, key), kind, ctx, identity)
    resolver.resolve()
    for obj, key, args in name_requests:
        value(obj, 'public_display')[key] = resolver.field(*args)
    preview_labels = {'name': '赛事', 'grade': '等级', 'distance': '距离', 'racecourse': '马场',
                      'horse_name': '马匹', 'jockey_name': '骑师', 'trainer_name': '练马师',
                      'weight': '负重', 'finish_time': '计时', 'position': '名次', 'margin': '差距'}
    for candidate, preview in candidate_previews:
        fields = value(preview, 'public_display')
        candidate.normalized_preview.append([(label, fields[key].text) for key, label in preview_labels.items() if key in fields])
    for entry, row in winner_entries:
        entry['display_winner'] = row.public_display['horse_name'].text
    for e in events:
        winner = value(e, 'public_winner_result', None)
        if winner is not None:
            e.public_display['winner'] = value(winner, 'public_display')['horse_name']
    # 同着在完整已公开结果集合内判断，不由切片排名或来源行序推断。
    results = context.get('results') or []
    places = Counter(value(r, 'public_display')['position'].code for r in results)
    for row in results:
        field = value(row, 'public_display')['position']
        if field.code and (places[field.code] > 1 or value(row, 'margin') in {'同着', 'DH', 'dead heat'}):
            value(row, 'public_display')['position'] = display_field(field.text, f'并列第{field.code}', code=field.code)
    return context
