"""单场美国来源接入：复用已核验采集器与共享预算，不读写公开表。"""
from datetime import date, datetime, timedelta
import hashlib
import re
from .us_venues import VENUES
from .us_public_fields import result_participants


def source_observation(result, *, target, sources, route, now, operator_archive=None):
    from .race_data_source_adapters import canonical_sha, aware
    track = result.get('track') or result.get('venue')
    number = str(result['race_number'])
    expected_number=target.get('race_number') if target.get('provider')=='nsa' else target.get('source_race_id')
    if target.get('provider')=='nsa' and str(result.get('book_race_id',''))!=str(target.get('book_race_id') or target.get('source_race_id','')).split(':')[0]:
        raise ValueError('us_observation_book_identity')
    if (track != target['venue'] or result['local_date'] != target['local_date']
            or (expected_number and str(expected_number) != number)
            or track not in route.venue_aliases or VENUES[track][2] != route.timezone):
        raise ValueError('us_observation_identity')
    checked = sources
    if operator_archive is not None:
        from .us_operator_results import OperatorArchive
        if (not isinstance(operator_archive, OperatorArchive) or not operator_archive.matches(sources)
                or set(sources) not in ({"chart", "schedule"}, {"chart", "schedule", "index", "recap"})):
            raise ValueError("us_operator_archive_evidence")
        # DRF 主表仍须通过生产路由。辅助文件来自单场摘要固定的本地包。
        checked = {"chart": sources["chart"]}
    if len(sources) < 2 or any(not route.permits_url(s['url']) for s in checked.values()):
        raise ValueError('us_observation_sources')
    rows = result_participants(result)
    primary = sources.get('official_result', sources['chart'])
    observed = min(aware(s['fetched_at']) for s in sources.values())
    if 'recap' in sources and 'schedule' in sources:
        observed = min(aware(sources[k]['fetched_at']) for k in ('chart', 'recap'))
    if any(aware(s['fetched_at']) > now for s in sources.values()):
        raise ValueError('us_observation_future_clock')
    for row in rows:
        row['field_provenance'].update(source_url=primary['url'],
            odds_source='DRF',odds_observed_at=sources['chart']['fetched_at'])
    for original, row in zip(result['runners'],rows):
        if 'jockey_evidence' in original and 'schedule' in sources:
            detail=dict(original['jockey_evidence'],source=sources['chart'],supplement_source=sources['schedule'])
            if detail['name_expansion']=='unique_same_race':
                detail['name_source']=sources['schedule']
            row['field_provenance']['jockey_evidence']=detail
    evidence = dict(kind='us_independent_final_roster',row_count=len(rows),runner_count=result['runner_count'],
        sources=sources,roster_sha256=canonical_sha([(r['number'],r['horse_name']) for r in rows]))
    if result.get('runner_count_evidence'):
        evidence['runner_count_evidence'] = result['runner_count_evidence']
    field_sources = {field: primary for field in ('going', 'winning_time')}
    if result.get('fractional_times'):field_sources['fractional_times'] = sources['chart']
    if result.get('surface'):field_sources['surface'] = primary
    if result.get('race_kind'):field_sources['race_kind'] = primary
    if result.get('off_time_basis') == 'sporting_life_actual_utc':
        field_sources.update(off_time=sources['supplement'], scheduled_off_time=sources['supplement'])
    elif result.get('off_time_basis') == 'drf_actual_anchored_to_official_card':
        field_sources.update(off_time=sources['chart'], scheduled_off_time=sources['overnight'])
    if result.get('off_time_basis') == 'drf_actual_anchored_to_programme':
        field_sources.update(off_time=sources['chart'],scheduled_off_time=sources['schedule'])
    if result.get('chart_winning_time'):field_sources['chart_winning_time'] = sources['chart']
    return dict(provider=route.provider, region=route.region, identity_namespace=route.identity_namespace,
        operator=route.operator, external_race_id=track+':'+result['local_date']+':'+number,
        canonical_url=primary['url'],fetched_at=observed.isoformat(),
        raw_sha256=canonical_sha({k:v['sha256'] for k,v in sources.items()}),parser_version=route.parser_version,
        venue_key=track,local_date=result['local_date'],timezone=route.timezone,meeting_session='single',
        race_number=number,raw_names=[target['race_name']],off_time=result.get('off_time',''),roster=rows,
        result_phase='corrected' if result.get('correction_marker') else 'official',
        correction_evidence=dict(text=result.get('correction_marker',''),source=sources['chart']),roster_complete=True,roster_evidence=evidence,
        us_race_metadata=dict(going=result.get('going',''),going_raw=result.get('going_raw',result.get('going','')),
            winning_time=result.get('winning_time',''),winning_time_raw=result.get('winning_time_raw',result.get('winning_time','')),
            chart_winning_time=result.get('chart_winning_time',''),winning_time_delta_seconds=result.get('winning_time_delta_seconds',''),
            fractional_times=result.get('fractional_times',[]),surface=result.get('surface',''),race_kind=result.get('race_kind',''),
            scheduled_off_time=result.get('scheduled_off_time',''),off_time=result.get('off_time',''),
            off_time_basis=result.get('off_time_basis',''),field_sources=field_sources,
            source_url=primary['url'],source_sha256=primary['sha256'],observed_at=observed.isoformat(),
            external_race_id=track+':'+result['local_date']+':'+number,local_date=result['local_date'],catalogue=result.get('catalogue',{})))


def validate_final_roster(value):
    from .race_data_source_adapters import canonical_sha, require_sha
    proof=value.get('roster_evidence',{})
    if proof.get('kind') != 'us_independent_final_roster' or proof.get('row_count') != len(value['roster']):
        return False
    if proof.get('roster_sha256') != canonical_sha([(r['number'],r['horse_name']) for r in value['roster']]):
        return False
    sources=proof.get('sources',{})
    if len(sources)<2 or 'chart' not in sources:
        return False
    for source in sources.values():
        require_sha(source['sha256'])
    return canonical_sha({k:v['sha256'] for k,v in sources.items()}) == value['raw_sha256']


class ObservationStore:
    """一次单场请求内复用字节；跨请求复用由受审fetcher的共享快照处理。"""
    def __init__(self, *, route, now, fetcher, max_requests=24):
        self.route,self.now,self.fetcher=route,now,fetcher
        self.gulfstream_calendar=None
        self.docs={}
        self.archive_program_urls=getattr(fetcher,'archive_program_urls',())
        self.max_requests=max_requests
        self.request_count=0

    def get(self,url):
        from .us_prerelease_collection import prerelease_url_allowed
        if not self.route.permits_url(url) or not prerelease_url_allowed(url):
            raise ValueError('us_source_url_rejected')
        if url not in self.docs:
            if self.request_count >= self.max_requests:
                raise ValueError('us_single_event_request_limit')
            self.request_count+=1
            raw=self.fetcher(url,route=self.route,now=self.now)
            body=raw if isinstance(raw,bytes) else str(raw).encode()
            if len(body)>8*1024*1024:
                raise ValueError('us_source_bytes_limit')
            observed=getattr(raw,'observed_at',None) or self.now
            self.docs[url]=dict(body=body,url=url,sha256=hashlib.sha256(body).hexdigest(),fetched_at=observed.isoformat())
        return self.docs[url]

    def accept(self,doc):
        pass

    def reject(self,doc):
        pass


def bind_gulfstream_calendar(event, target, store):
    """主办方已归档赛历只用于定位。绝不补造 TOBA 行、出走数或场号。"""
    from .us_racing_sources import candidate
    if target.get('provider') != 'gulfstream_2027':
        return
    refs = event.source_refs
    if (event.country_region != 'united_states' or event.racecourse != 'Gulfstream Park'
            or event.timezone_name != 'America/New_York' or store.route.timezone != event.timezone_name
            or not store.route.valid(store.now) or 'GP' not in store.route.venue_aliases
            or event.local_date.year != 2027 or event.grade_text not in ('G1','G2','G3')
            or refs.get('source_cache_sha256') != GP_SHA or refs.get('source_url') != GP_URL
            or refs.get('calendar_2027_release_package') != GP_RELEASE
            or target != candidate('gulfstream_2027',venue='GP',local_date=str(event.local_date),
                race_name=event.original_name,grade=event.grade_text,race_kind='flat',source_url=GP_URL,raw_sha256=GP_SHA)):
        raise ValueError('us_calendar_source_conflict')
    store.gulfstream_calendar = dict(target,field_size_raw='',winner='')


GP_SHA = '50401f224ae9cc145d7153316cd4721a922b0336f6aae4cc397075b831486acf'
GP_URL = 'https://www.gulfstreampark.com/assets/71tzd15sgbj0/47ZaQ9AZ9oM3p7wVWfKu68/0504385d33a16ebe7ec175d49dcf7d0e/26-27_ChampMeet_Stakes_Schedule-v3.pdf'
GP_RELEASE = '99f9e7d6a0db62442f0a5b6bf6ef23b61f569401a83407ed2c641214569ebf7f'


def single_gp_calendar(store, start, end, target_keys):
    row = store.gulfstream_calendar if isinstance(store,ObservationStore) else None
    if row is None:
        return None
    if not (start == end and row['local_date'] == start.isoformat()
            and target_keys == {row['candidate_key']} and row['provider'] == 'gulfstream_2027'):
        raise ValueError('us_calendar_source_conflict')
    return row


def fetch_us_observation(*, event, route, now, fetcher, kind, source_identity=None):
    if kind != 'result':
        from .us_pre_race import fetch_preview, card_observation
        return card_observation(fetch_preview(event,route=route,now=now,fetcher=fetcher),route=route)
    from .us_flat_collection import collect_flat_results
    from .us_prerelease_collection import collect_nsa
    binding=(event.source_refs or {}).get('us_target_v1',{})
    if (binding.get('local_date') != str(event.local_date) or binding.get('venue') not in route.venue_aliases
            or not binding.get('candidate_key')):
        raise ValueError('us_event_target_missing')
    if isinstance(getattr(fetcher, 'nyra_review', None), dict):
        from .us_nyra_archive import read_review
        return read_review(event, route, now, fetcher, binding, source_identity)
    store=ObservationStore(route=route,now=now,fetcher=fetcher)
    bind_gulfstream_calendar(event,binding,store)
    day=date.fromisoformat(binding['local_date'])
    expected_number = str(binding.get("race_number") or (binding.get("source_race_id") if binding["provider"] != "nsa" else "") or "")
    if source_identity is not None:
        prefix = f"{binding['venue']}:{day}:"
        physical_id = source_identity.external_race_id
        if not physical_id.startswith(prefix) or not re.fullmatch(r"[1-9][0-9]?", physical_id[len(prefix):]):
            raise ValueError("us_observation_identity")
        if expected_number and expected_number != physical_id[len(prefix):]:
            raise ValueError("us_observation_identity")
        expected_number = physical_id[len(prefix):]
    from django.conf import settings
    from .us_operator_results import OperatorArchive, operator_observation
    archive = isinstance(fetcher, OperatorArchive)
    operator = (
        binding.get("provider") == "toba" and binding.get("venue") in {"GP", "SA"}
        and binding.get("race_kind") == "flat"
        and (archive or (not hasattr(fetcher, "archive_program_urls")
                         and settings.RACE_DATA_SYNC_US_OPERATOR_RESULTS_ENABLED))
    )
    current_target = {}
    def recover_operator(errors, reason):
        if not operator or not current_target or len(errors) != 1:
            return None
        failure = errors[0]
        stage = failure.get("lookup_stage")
        if stage not in ("identity", "supplement"):
            return None
        availability = {"not_published", "jra_http_403", "jra_http_404"}
        if stage == "supplement":
            availability.update({"us_abr_no_results", "us_program_supplement_not_discovered"})
        if reason not in availability:
            return None
        number = failure.get("resolved_number")
        if expected_number and number and number != expected_number:
            raise ValueError("us_observation_identity")
        try:
            recovered = operator_observation(store, event, binding, expected_number, current_target,
                                              chart_number=number, registered=bool(source_identity))
            from .us_flat_results import same_horse_name
            roster = {r["number"]: r["horse_name"] for r in recovered["roster"]}
            if any(str(n) not in roster or not same_horse_name(name, roster[str(n)])
                   for n, name in failure.get("checked_programs", {}).items()):
                raise ValueError("us_operator_program_conflict")
            return recovered
        except (ValueError, OSError) as exc:
            exc.us_catalogue_target = current_target
            if str(exc) == "not_published":
                exc.retry_after = now + timedelta(minutes=5)
            raise

    if archive:
        if not operator:
            raise ValueError("us_operator_scope")
        return operator_observation(store, event, binding, expected_number, current_target)
    if binding['provider']=='nsa':
        report=collect_nsa(store,start=day,end=day)
        from .us_prerelease_collection import NSA_CODES
        if expected_number and any(str(row.get('race_number')) == expected_number
               and row.get('local_date') == binding['local_date']
               and NSA_CODES.get(row.get('venue'), row.get('venue')) == binding['venue']
               and row['candidate_key'] != binding['candidate_key'] for row in [*report.get('targets', []), *report['results']]):
            raise ValueError('us_nsa_occurrence_identity_conflict')
        results=[r for r in report['results'] if r['candidate_key']==binding['candidate_key']]
    else:
        from .equibase_chart import title_key

        def resolve_target(rows, conflicts):
            def same_venue_day(row):
                return row.get('venue') == binding['venue'] and row.get('local_date') == binding['local_date']

            def same_title(row):
                return title_key(binding['venue'], row['race_name']) == title_key(binding['venue'], binding['race_name'])

            def candidate(row):
                return (row['candidate_key'] == binding['candidate_key']
                        or expected_number and (str(row.get('source_race_id')) == expected_number
                            or not row.get('source_race_id') and same_title(row)))

            local = [r for r in rows if same_venue_day(r)]
            matches = [r for r in local if candidate(r)]
            if (len(matches) > 1 or any(candidate(r) for r in conflicts if same_venue_day(r))
                    or not matches and expected_number and any(same_title(r) for r in local)):
                raise ValueError('us_calendar_source_conflict')
            if matches:
                row = matches[0]
                if (title_key(binding['venue'], row['race_name']) != title_key(binding['venue'], binding['race_name'])
                        or row.get('source_race_id') and expected_number and str(row['source_race_id']) != expected_number):
                    raise ValueError('us_calendar_source_conflict')
                current_target.update(row)
                return row['candidate_key']
            return None

        try:
            report=collect_flat_results(store,start=day,end=day,target_keys={binding['candidate_key']},
                programme_sources={binding['candidate_key']:binding['programme_url']} if binding.get('programme_url') else None,
                bound_race_number=expected_number, resolve_single_target=resolve_target)
        except (ValueError, OSError) as exc:
            exc.us_catalogue_target = current_target
            raise
        results=report['results']
    if len(results)!=1:
        errors = report.get('errors', [])
        if binding['provider'] == 'nsa':
            errors = [e for e in errors if not e.get('candidate_key') or e['candidate_key'] == binding['candidate_key']]
        reasons={x.get('reason','') for x in errors}
        if reasons == {'us_nsa_entries_missing', 'us_nsa_expected_result_missing'}:
            reasons = {'us_nsa_entries_missing'}
        reason = next(iter(reasons)) if len(reasons) == 1 else 'us_result_unavailable'
        if not reasons:
            reason = 'not_published' if not results else 'us_result_ambiguous'
        if not re.fullmatch(r'[a-z0-9_-]{1,64}', reason):
            reason = 'us_result_unavailable'
        if not results:
            recovered = recover_operator(errors, reason)
            if recovered is not None:
                return recovered
        error = ValueError(reason)
        error.us_catalogue_target = current_target
        if reason == 'not_published':
            # Re-poll a missing directory entry at the US cadence, not every minute.
            error.retry_after = now + timedelta(minutes=5)
        raise error
    result=results[0]
    if binding['provider']=='nsa':
        sources=result['sources']
    else:
        docs={d['sha256']:d for d in report['sources']}
        sources={k:{field:docs[sha][field] for field in ['url','sha256','fetched_at']} for k,sha in result['sources'].items()}
    from django.utils import timezone
    return source_observation(result,target=binding,sources=sources,route=route,now=timezone.now())
