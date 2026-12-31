"""英国 TRA Standard 取数编排；只有批准的多源 route 能触发运行时请求。"""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from .uk_sources import PARSER_VERSION, name_key, parse_card, parse_result, parse_preview, supplement_numbers

BASE='https://api.theracingapi.com'


def api_url(kind,*,race_id=None,day=None,start=None,end=None,skip=0):
    if kind in {'card','result'}:
        if not isinstance(race_id,str) or not re.fullmatch(r'rac_\d+',race_id):raise ValueError('uk_race_id')
        return BASE+('/v1/racecards/'+race_id+'/standard' if kind=='card' else '/v1/results/'+race_id)
    if type(skip) is not int or not 0<=skip<=180:raise ValueError('uk_pagination_limit')
    query={'region_codes':'gb','limit':20,'skip':skip}
    if kind=='cards':
        if day not in ('today','tomorrow'):raise ValueError('uk_date_window')
        query['day']=day
        path='/v1/racecards/standard'
    elif kind=='big':
        first=date.fromisoformat(str(start));last=date.fromisoformat(str(end))
        if not 0<=(last-first).days<=60:raise ValueError('uk_date_window')
        query.update(start_date=first.isoformat(),end_date=last.isoformat());path='/v1/racecards/big-races'
    else:raise ValueError('uk_endpoint')
    return BASE+path+'?'+urlencode(query)


def _runtime_json(url,*,route,now):
    import os, time
    from django.conf import settings
    from django.utils import timezone as django_timezone
    from .race_data_source_adapters import canonical_sha
    from .race_data_sync_providers import _fetch_json,_get_or_fetch_shared_snapshot,_ProviderSyncError
    from .race_live_source_proof import _read_secret,the_racing_api_transport
    from .race_events import ensure_race_live_host_budget_floor
    # 独立批准实际路线摘要后才允许 Standard 网络流量，旧 Pro 环境默认停用。
    if not route.digest or os.environ.get('UMAFANS_UK_STANDARD_ROUTE_SHA256') != route.digest:
        raise ValueError('uk_standard_permission_missing')
    def enabled():
        return (route.valid(django_timezone.now()) and settings.RACE_DATA_SYNC_ENABLED
            and settings.RACE_DATA_SYNC_ALLOW_NETWORK
            and (settings.RACE_DATA_MULTISOURCE_APPLY_ENABLED or settings.RACE_DATA_MULTISOURCE_DISCOVERY_ENABLED)
            and route.provider in settings.RACE_DATA_SYNC_ENABLED_PROVIDERS
            and route.region in settings.RACE_DATA_SYNC_ENABLED_REGIONS)
    if not enabled():raise ValueError('network_disabled')
    def fetch():
        if not enabled():raise ValueError('network_disabled')
        username,password=_read_secret(settings.RACE_LIVE_TRA_SECRET_ENV_FILE)
        ensure_race_live_host_budget_floor(host='api.theracingapi.com',minimum_interval_ms=2000)
        body,sha=_fetch_json(transport=the_racing_api_transport,endpoint_name='uk_paid',url=url,
            username=username,password=password,now=django_timezone.now(),clock=django_timezone.now,
            sleeper=time.sleep,allow_not_found=True)
        return {'response':body,'raw_sha256':sha,'fetched_at':django_timezone.now().isoformat()},1,1
    try:
        cached,_=_get_or_fetch_shared_snapshot(provider=route.provider,region=route.region,
            scope_key='uk-standard:'+canonical_sha([url,now.astimezone(ZoneInfo('Europe/London')).date().isoformat()]),data_kind='result' if '/results/' in url else 'racecard',
            registry_digest=route.digest,run_id=canonical_sha({'url':url,'now':now.isoformat()}),
            now=now,proposed_requests=1,clock=django_timezone.now,sleeper=time.sleep,fetcher=fetch,waiter_max_polls=0)
    except _ProviderSyncError as exc:raise ValueError(exc.reason_code) from None
    return cached


def _request(url,*,route,now,fetcher):
    if (route.provider!='the_racing_api' or route.region!='united_kingdom'
            or route.parser_version!=PARSER_VERSION or route.source_class!='licensed_api'
            or not route.valid(now) or not route.permits_url(url)):
        raise ValueError('uk_route_rejected')
    if fetcher is None:
        value=_runtime_json(url,route=route,now=now)
        return value['response'],dict(url=url,sha256=value['raw_sha256'],fetched_at=value['fetched_at'])
    raw=fetcher(url,route=route,now=now)
    encoded=raw if isinstance(raw,bytes) else raw.encode() if isinstance(raw,str) else json.dumps(raw,sort_keys=True).encode()
    payload=json.loads(encoded)
    if not isinstance(payload,dict):raise ValueError('uk_response_schema')
    return payload,dict(url=url,sha256=getattr(raw,'raw_sha256',hashlib.sha256(encoded).hexdigest()),
        fetched_at=(getattr(raw,'observed_at',None) or now).isoformat())


def _collection(kind,*,route,now,fetcher,**kwargs):
    rows=[];documents=[];total=None
    for skip in range(0,200,20):
        url=api_url(kind,skip=skip,**kwargs);data,doc=_request(url,route=route,now=now,fetcher=fetcher);documents.append(doc)
        page=data.get('racecards');count=data.get('total')
        if (not isinstance(page,list) or type(count) is not int or not 0<=count<=200 or len(page)>20
                or total is not None and total!=count):raise ValueError('uk_pagination_contract')
        total=count;rows.extend(dict(row,_uk_source_document_url=url) for row in page)
        if len(rows)==total:
            ids=[x.get('race_id') for x in rows if isinstance(x,dict)]
            if len(ids)!=len(rows) or len(set(ids))!=len(ids):raise ValueError('uk_pagination_duplicate')
            return rows,documents
        if len(rows)>total or len(page)<20:raise ValueError('uk_pagination_incomplete')
    raise ValueError('uk_pagination_limit')


def _venue(course,route):
    keys=[k for k,aliases in route.venue_aliases.items() if course in aliases]
    if len(keys)!=1:raise ValueError('uk_venue_unreviewed')
    return keys[0]


def _snapshot_card(rid, day, route, now):
    from stable import models
    from .race_data_source_adapters import canonical_sha, aware, require_sha
    from .race_data_sync_control import build_snapshot_cache_key, _snapshot_manifest_valid
    from .race_data_sync_providers import _read_snapshot_artifact, _ProviderSyncError
    url = api_url('card', race_id=rid)
    key = build_snapshot_cache_key(provider=route.provider, region=route.region,
        scope_key='uk-standard:'+canonical_sha([url,day.isoformat()]),
        data_kind='racecard', registry_digest=route.digest)
    lease = models.RaceDataSnapshotLease.objects.filter(
        cache_key=key, state=models.RaceDataSnapshotLeaseState.COMPLETE).first()
    if not lease or not route.permits_url(url) or not _snapshot_manifest_valid(
            manifest=lease.manifest_data, cache_key=key, artifact_sha256=lease.artifact_sha256,
            registry_digest=route.digest):
        raise ValueError('uk_result_card_missing')
    try:
        value, _ = _read_snapshot_artifact(manifest=lease.manifest_data)
    except _ProviderSyncError as exc:
        raise ValueError(exc.reason_code) from exc
    raw = value['response']
    fetched = aware(value['fetched_at'])
    require_sha(value['raw_sha256'])
    if (raw.get('race_id') != rid or raw.get('race_status') != 'result'
            or fetched.astimezone(ZoneInfo('Europe/London')).date() != day
            or not fetched <= aware(lease.manifest_data['fetched_at']) < now):
        raise ValueError('uk_result_card_invalid')
    return raw, [dict(url=url, sha256=value['raw_sha256'], fetched_at=value['fetched_at'])]


def _retained_card(event, source, route, now):
    """赛后仅复用本场既有结果阶段卡，不把历史卡当作新的赛果观测。"""
    from .race_data_source_adapters import canonical_sha, aware, require_sha
    if (not source or source.registry_digest != route.digest or not route.valid(now)
            or not source.automation_allowed or source.terms_status != 'approved'
            or source.review_status != 'approved' or not source.valid_until or now >= source.valid_until):
        raise ValueError('uk_result_card_missing')
    prior = source.observations.filter(
        parser_version=PARSER_VERSION, field_provenance__has_key='uk_standard_card',
    ).order_by('-pk').first()
    if prior is None:
        # 当天结果尚无末匹终态时可能没有 observation。仅允许已绑定 ID 的当日单场原件。
        return _snapshot_card(source.external_race_id, event.local_date, route, now)
    provenance = prior.field_provenance
    receipt = provenance['uk_standard_card']
    card, doc = receipt['card'], receipt['document']
    rid = source.external_race_id
    require_sha(doc['sha256'])
    fetched = aware(doc['fetched_at'])
    if (provenance.get('registry_digest') != route.digest
            or provenance.get('source_class') != 'licensed_api'
            or provenance.get('archive_replay')
            or doc['url'] != api_url('card', race_id=rid) or not route.permits_url(doc['url'])
            or card.get('race_id') != rid or card.get('race_status') != 'result'
            or fetched.astimezone(ZoneInfo('Europe/London')).date() != event.local_date
            or not fetched <= prior.observed_at < now
            or receipt['sha256'] != canonical_sha([card, doc])
            or receipt['hashes'].get(doc['url']) != doc['sha256']
            or receipt['hashes'].get(api_url('result', race_id=rid)) != provenance['uk_race_metadata']['source_sha256']
            or canonical_sha(receipt['hashes']) != prior.raw_sha256):
        raise ValueError('uk_result_card_invalid')
    return card, [doc]


def _card_fields(raw):
    # 仅保存核查报名、退赛和基础属性所需字段，排除赔率历史、评论和图片。
    fields = ('race_id','date','region','course','race_name','off_dt','race_status','is_abandoned',
              'field_size','distance','distance_f','type','pattern','going','surface','age_band',
              'sex_restriction','prize','prize_currency')
    card = {k:raw[k] for k in fields if k in raw}
    runner_fields = ('horse_id','horse','number','draw','lbs','jockey','trainer')
    card['runners'] = [{k:r[k] for k in runner_fields if k in r} for r in raw['runners']]
    return card


def _card_receipt(raw, documents):
    from .race_data_source_adapters import canonical_sha
    doc = next(d for d in documents if d['url'] == api_url('card', race_id=raw['race_id']))
    card = _card_fields(raw)
    return dict(card=card, document=doc, sha256=canonical_sha([card,doc]),
                hashes={d['url']:d['sha256'] for d in documents})


def _select_card(event,*,route,now,fetcher):
    target=(event.source_refs or {}).get('uk_target_v1',{})
    source=event.source_identities.filter(source_key=route.provider,region_code=route.region,
        identity_namespace=route.identity_namespace).first()
    race_id=source.external_race_id if source else target.get('external_race_id')
    today=now.astimezone(ZoneInfo('Europe/London')).date()
    offset=(event.local_date-today).days
    if getattr(fetcher, 'uk_archive_urls', None) and race_id:
        choices = {api_url('card',race_id=race_id), BASE+'/v1/racecards/'+race_id+'/pro'}
        matches = choices.intersection(fetcher.uk_archive_urls)
        if len(matches) != 1:raise ValueError('uk_archive_card_ambiguous')
        raw, doc = _request(matches.pop(),route=route,now=now,fetcher=fetcher)
        if raw.get('race_id') != race_id or raw.get('race_status') != 'result':
            raise ValueError('uk_archive_card_identity')
        return raw, [doc]
    if offset < 0:
        if offset < -7:raise ValueError('awaiting_source_window')
        try:
            return _retained_card(event, source, route, now)
        except (KeyError, TypeError, AttributeError, IndexError, OverflowError) as exc:
            raise ValueError('uk_result_card_invalid') from exc
    if offset > 60:raise ValueError('awaiting_source_window')
    if race_id and offset <= 1:
        value,document=_request(api_url('card',race_id=race_id),route=route,now=now,fetcher=fetcher)
        if value.get('_not_found'):raise ValueError('uk_bound_card_not_found')
        if value.get('race_id')!=race_id:raise ValueError('uk_bound_id_changed')
        return value,[document]
    if offset <= 1:
        choices,documents=_collection('cards',day=('today','tomorrow')[offset],route=route,now=now,fetcher=fetcher)
    else:
        choices,documents=_collection('big',start=today,end=today+timedelta(days=60),route=route,now=now,fetcher=fetcher)
    terms=target.get('name_keys') or [name_key(event.original_name)]
    if not terms or any(not isinstance(t,str) or len(t)<4 or t!=name_key(t) for t in terms):raise ValueError('uk_name_key')
    venue=_venue(event.racecourse,route)
    def matches(row):
        if race_id and row.get('race_id') != race_id:return False
        if row.get('region')!='GB' or row.get('date')!=event.local_date.isoformat():return False
        if row.get('course') not in route.venue_aliases[venue]:return False
        # 仅赛事名称的明确赛种同义词；不改动马名或放宽日期/赛场/唯一性。
        race_key = name_key(row.get('race_name','')).replace('steeplechase', 'chase')
        return any(term.replace('steeplechase', 'chase') in race_key for term in terms)
    found=[row for row in choices if matches(row)]
    if not found and offset <= 1:
        choices,extra=_collection('big',start=today,end=today+timedelta(days=60),route=route,now=now,fetcher=fetcher)
        documents.extend(extra);found=[row for row in choices if matches(row)]
    if len(found)>1:raise ValueError('uk_discovery_ambiguous')
    return (found[0] if found else None),documents


def _sl_numbers(value,*,route,now,fetcher):
    from html import unescape
    if fetcher is None:
        from .race_data_source_adapters import fetch_source_page
        fetch=fetch_source_page
    else:fetch=fetcher
    def load(url):
        if not route.permits_url(url):raise ValueError('uk_supplement_url')
        raw=fetch(url,route=route,now=now)
        text=raw.decode() if isinstance(raw,bytes) else str(raw)
        match=re.search(r'<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>',text,re.S)
        if not match:raise ValueError('uk_sl_document')
        data=json.loads(match[1])['props']['pageProps']
        sha=getattr(raw,'raw_sha256',hashlib.sha256(text.encode()).hexdigest())
        return text,data,dict(url=url,sha256=sha,fetched_at=(getattr(raw,'observed_at',None) or now).isoformat())
    url='https://www.sportinglife.com/racing/results/'+value['local_date']
    text,index,index_doc=load(url)
    utc=datetime.fromisoformat(value['off_time']).astimezone(timezone.utc)
    candidates=[race for meeting in index['meetings'] for race in meeting['races']
        if race['date']==value['local_date'] and race['course_name']==value['course'].removesuffix(' (AW)')
        and race['time']==utc.strftime('%H:%M')]
    if len(candidates)!=1:raise ValueError('uk_sl_race_ambiguous')
    race_id=str(candidates[0]['race_summary_reference']['id'])
    links={unescape(x).split('#',1)[0] for x in re.findall(r'href="(/racing/results/[^"?]+)"',text)
        if '/'+race_id+'/' in x and x.startswith('/racing/results/'+value['local_date']+'/')}
    if len(links)!=1:raise ValueError('uk_sl_link_ambiguous')
    _,page,doc=load('https://www.sportinglife.com'+links.pop())
    return supplement_numbers(value,page['race'],source=doc),[index_doc,doc]


def _prior_official_numbers(value, event, route, raw, documents):
    # 首发可能用独立同场正式榜确认退赛号，后续复核不重复请求该来源。
    from .race_data_source_adapters import canonical_sha, aware
    source = event.source_identities.filter(source_key=route.provider,region_code=route.region,
        identity_namespace=route.identity_namespace,external_race_id=value['external_race_id']).first()
    if not source or getattr(source,'registry_digest',None) != route.digest:return
    prior = source.observations.filter(result_phase='official',parser_version=PARSER_VERSION,
        field_provenance__has_key='uk_standard_card').order_by('-pk').first()
    if not prior:return
    try:
        proof = prior.field_provenance['uk_standard_card']
        old = prior.normalized_payload['participants']
        if (prior.field_provenance['registry_digest'] != route.digest
                or prior.field_provenance['roster_complete'] is not True
                or canonical_sha(proof['hashes']) != prior.raw_sha256
                or proof['card'] != _card_fields(raw)
                or proof['sha256'] != canonical_sha([proof['card'],proof['document']])):
            return
        def identity(rows):
            return sorted((r['external_runner_id'],r['horse_name'],r['status'],r['reported_finish_position'],
                           '' if r['status']=='non_runner' else r['number']) for r in rows)
        if identity(old) != identity(value['roster']):return
        numbers = [int(r['number']) for r in old]
        if len(set(numbers)) != len(old) or min(numbers) <= 0:return
        for prior_row in old:
            if prior_row['status'] != 'non_runner':continue
            evidence = prior_row['field_provenance'].get('number_source',{})
            if (not evidence.get('url') or not route.permits_url(evidence['url'])
                    or not evidence.get('sha256') or evidence['sha256'] != proof['hashes'].get(evidence['url'])
                    or aware(evidence['fetched_at']) > prior.observed_at):continue
            key = prior_row['external_runner_id']
            row = next(r for r in value['roster'] if r['external_runner_id']==key)
            if row['number']:continue
            row['number'] = prior_row['number']
            if evidence not in documents:documents.append(evidence)
            row['field_provenance']['number_source'] = evidence
            value['gaps'].remove('non_runner_number_missing:'+key)
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError) as exc:
        raise ValueError('uk_result_card_invalid') from exc


def _retained_numbers(value, *, event, route, current_card):
    if not value.get('gaps'):return value
    source=event.source_identities.filter(source_key=route.provider,region_code=route.region,
        identity_namespace=route.identity_namespace).first()
    old=(source.identity_fields or {}).get('multisource_v2',{}) if source else {}
    if any(old.get(k)!=value.get(k) for k in ('external_race_id','local_date')):return value
    result = bool(value.get('result_phase'))
    if result:
        try:
            prior_off = datetime.fromisoformat(old['off_time'])
        except (KeyError, TypeError, ValueError):
            return value
        if (not old.get('roster_complete') or old.get('result_phase')
                or old.get('venue_key') != _venue(value['course'], route)
                or not (prior_off == datetime.fromisoformat(current_card['off_time'])
                        == datetime.fromisoformat(value['off_time']))):
            return value
    previous = {r['external_runner_id']: r for r in old.get('roster', [])}
    documents = old.get('roster_evidence', {}).get('sources', {})
    used = {int(r['number']) for r in current_card['roster'] if r['number']}
    resolved = set()
    for row in value['roster']:
        runner_id = row['external_runner_id']
        prior = previous.get(runner_id, {})
        number = prior.get('number', '')
        if (row['number'] or row['status'] != 'non_runner' or not number.isdigit() or int(number) <= 0
                or int(number) in used or name_key(prior.get('horse_name', '')) != name_key(row['horse_name'])):
            continue
        if result:
            # 正式赛果须能追到原卡中直接报告马号的那一页，不能引用多页合并摘要。
            provenance = prior.get('field_provenance', {})
            url = provenance.get('source_url')
            document = documents.get(url, {})
            if (prior.get('status') != 'declared' or url != old.get('canonical_url')
                    or provenance.get('source_fields', {}).get('number') != number
                    or provenance.get('source_fields', {}).get('horse_id') != runner_id
                    or not document or document.get('url') != url or not route.permits_url(url)
                    or not re.fullmatch(r'[a-f0-9]{64}', document.get('sha256', ''))
                    or not document.get('fetched_at')):
                continue
            evidence = dict(canonical_url=url, raw_sha256=document['sha256'], fetched_at=document['fetched_at'])
        else:
            evidence = {k: old[k] for k in ('canonical_url', 'raw_sha256', 'fetched_at')}
        row['number'] = number
        used.add(int(number))
        row['field_provenance']['number_source'] = evidence
        resolved.add('non_runner_number_missing:' + runner_id)
    value['gaps'] = [gap for gap in value['gaps'] if gap not in resolved]
    return value


def fetch_payload(*,event,route,now,fetcher=None):
    if (event.country_region!='united_kingdom' or route.timezone!='Europe/London'
            or event.local_date is None):raise ValueError('uk_event_scope')
    raw,documents=_select_card(event,route=route,now=now,fetcher=fetcher)
    if raw is None:return dict(stage='not_published',roster=[],source_documents=documents)
    if raw.get('race_status') == 'result' and event.local_date > now.astimezone(ZoneInfo('Europe/London')).date():
        raise ValueError('uk_result_before_day')
    archive = bool(getattr(fetcher, 'uk_archive_urls', None))
    if not archive and raw.get('race_status') == 'result' and not any(
            doc['url'] == api_url('card', race_id=raw['race_id']) for doc in documents):
        # 冷启动必须补取同一已发现ID的独立卡原件，结果列表不能替代完整参赛集合证据。
        race_id = raw['race_id']
        raw, document = _request(api_url('card', race_id=race_id), route=route, now=now, fetcher=fetcher)
        if raw.get('race_id') != race_id:
            raise ValueError('uk_bound_id_changed')
        documents.append(document)
    if raw.get('date')!=event.local_date.isoformat() or _venue(raw.get('course'),route)!=_venue(event.racecourse,route):
        raise ValueError('uk_event_identity')
    current_card = parse_preview(raw)
    value = current_card
    if raw.get('race_status')=='result':
        body,doc=_request(api_url('result',race_id=raw['race_id']),route=route,now=now,fetcher=fetcher)
        if body.get('_not_found'):raise ValueError('uk_result_not_published')
        value=parse_result(body,card=raw,allow_partial=True);documents.append(doc)
        value = _retained_numbers(value, event=event, route=route, current_card=current_card)
        if value['gaps'] and not archive:
            _prior_official_numbers(value,event,route,raw,documents)
        if value['gaps'] and (archive or now < datetime(2027,1,1,tzinfo=timezone.utc)):
            value,supplement=_sl_numbers(value,route=route,now=now,fetcher=fetcher);documents.extend(supplement)
        if not archive and event.local_date == now.astimezone(ZoneInfo('Europe/London')).date():
            value['uk_standard_card'] = _card_receipt(raw, documents)
    if raw.get('race_status')=='declared':value=_retained_numbers(value, event=event, route=route, current_card=current_card)
    if archive:value['uk_archive_card_url'] = documents[0]['url']
    return dict(value,source_documents=documents,primary_source_url=(api_url('result',race_id=raw['race_id']) if raw.get('race_status')=='result' else raw.get('_uk_source_document_url',documents[0]['url'])))
