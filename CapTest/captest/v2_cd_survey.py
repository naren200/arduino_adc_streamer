"""Phase A evidence: independent route fits and one shared C_d comparison per ADC."""
from __future__ import annotations
import copy
import math
import uuid
from pathlib import Path
from . import array_labels as arrays, force_evidence, force_export, v2_metadata, v2_test as vt, v2_fit
from .settings import routed_channels

FORMAT='captest-7953-v2-cd-survey-1'


def default_path(board_instance='',board='TestBoard_7953'):
    return vt.output_root(board)/('v2_cd_survey_%s.json'%(vt.safe_name(board_instance) or 'board'))


def build_survey(session,adc,*,should_stop=lambda:False,progress=lambda text:None):
    if adc not in (1,2,3,4):raise ValueError('ADC must be 1–4')
    connector=arrays.connector_for_adc(adc)
    if session.array_labels[str(connector)] is None:raise ValueError('The selected ADC connector is not connected')
    expected=[(adc,ch) for ch in routed_channels(adc)]
    groups={};individual={};rows={};reasons=[]
    for route in expected:
        if should_stop():raise vt.V2TestError('Survey cancelled; completed raw measurements are retained')
        key='%d:%d'%route
        progress('Individual fit '+key)
        usable=[t for t in session.route_transients(route) if t.usable_for_fit()]
        inputs=[i for i in (v2_fit.inputs_from_transient(t) for t in usable) if i is not None]
        if not inputs:
            rows[key]=dict(status=['NO_DATA'],reason='No usable records',c_d_f=None,k_cd_per_v=None,c_d_se_f=None,k_se_per_v=None,rms_lsb=None)
            reasons.append(key+': no usable records')
            continue
        try:
            cfg=vt.fit_config_for(session,route,c_pz_mode=v2_fit.FIT,c_d_mode=v2_fit.FIT,k_cd_per_v=None)
            result=v2_fit.fit_channel(inputs,cfg)
        except (ValueError,vt.V2TestError) as exc:
            rows[key]=dict(status=['FIT_FAILED'],reason=str(exc),c_d_f=None,k_cd_per_v=None,c_d_se_f=None,k_se_per_v=None,rms_lsb=None)
            reasons.append(key+': '+str(exc))
            continue
        p=result.params
        periods=[v2_metadata.acquisition_range(t) for t in usable]
        rows[key]=dict(status=result.status,c_d_f=p.c_d_f if p else None,k_cd_per_v=p.k_cd_per_v if p else None,
            c_d_se_f=p.c_d_f*result.log_se.get('c_d',float('nan')) if p else None,
            c_d_log_se=result.log_se.get('c_d'),k_se_per_v=result.log_se.get('k'),rms_lsb=result.rms_lsb,
            acquired_at_range=[min(p[0] for p in periods),max(p[1] for p in periods)],
            records=[t.fingerprint for t in usable],fit_config=vars(cfg))
        if p is None:
            reasons.append(key+': individual fit failed')
            continue
        groups[route]=(inputs,cfg);individual[route]=result
    shared=None
    if len(groups)>=2:
        if should_stop():raise vt.V2TestError('Survey cancelled before the shared fit')
        progress('Shared C_d fit for ADC %d'%adc)
        try:
            result=v2_fit.fit_shared_cd(groups,individual=individual)
            shared=result.as_dict()
            shared['c_d_se_f']=result.c_d_f*result.se.get('c_d',float('nan'))
            shared['k_se_per_v']=result.se.get('k')
        except ValueError as exc:reasons.append('Shared fit: '+str(exc))
    else:reasons.append('Shared fit needs at least two usable routes')
    complete=len(groups)==len(expected)
    verdict=(shared['status'] if shared else 'SHARED_FIT_FAILED') if complete else 'INCOMPLETE_COVERAGE'
    if complete and shared and any(row['status']!=['ACCEPTED'] for row in rows.values()):
        verdict='INDIVIDUAL_FIT_REJECTED'
    if verdict=='SHARED_CONSISTENT' and any(not isinstance(v,(float,int)) or not math.isfinite(v)
            for row in [*rows.values(),shared] for v in (row.get('c_d_se_f'),row.get('k_se_per_v'))):
        verdict='INSUFFICIENT_EVIDENCE'
        reasons.append('Standard errors are unavailable; consistency is not established')
    used=[t for t in session.transients if t.route in expected and t.purpose=='fit']
    timing={t.fingerprint:dict(route=list(t.route),condition=t.condition.to_dict() if hasattr(t.condition,'to_dict') else vars(t.condition),
        t_l_range_s=[float(t.analysis.t_l.min()),float(t.analysis.t_l.max())] if len(t.analysis.t_l) else None,
        t_m_range_s=[float(t.analysis.t_m.min()),float(t.analysis.t_m.max())] if len(t.analysis.t_m) else None,
        switch=t.analysis.switch.as_dict() if t.analysis.switch else None,
        timing=t.analysis.timing.as_dict() if hasattr(t.analysis,'timing') and hasattr(t.analysis.timing,'as_dict') else None)
        for t in used}
    periods=[v2_metadata.acquisition_range(t) for t in used]
    acquired=[min(p[0] for p in periods),max(p[1] for p in periods)] if periods else None
    record=dict(id=uuid.uuid4().hex,created=v2_metadata.utc(),date=acquired[1][:10] if acquired else None,acquired_at_range=acquired,adc=adc,
        **arrays.entry_identity(session.array_labels,connector),array_labels=dict(session.array_labels),
        board_type=session.board_id,board_instance=session.board_instance,origin=session.origin,
        layout_hash=session.layout_hash,analysis_revision=vt.ANALYSIS_REVISION,session=session.session_id,
        firmware=copy.deepcopy(session.firmware),settings=session.setup.to_dict(),timing=timing,
        spi_hz=sorted({t.condition.actual_spi_hz for t in used}),
        expected_routes=['%d:%d'%r for r in expected],coverage_complete=complete,
        per_route=rows,shared=shared,verdict=verdict,reasons=reasons,
        c_d_source='route',phase='A',note='Survey evidence only; no pooled ADC parameters are applied')
    return force_export.sanitize(record)


def _validate_record(record):
    required=('id','created','date','acquired_at_range','adc','connector','array_label','array_labels',
              'board_type','board_instance','origin','layout_hash','analysis_revision','session','firmware',
              'settings','timing','spi_hz','expected_routes','coverage_complete','per_route','shared','verdict',
              'reasons','phase','c_d_source')
    missing=[key for key in required if key not in record]
    if missing:raise ValueError('Survey missing metadata: '+', '.join(missing))
    arrays.check_entry(record,record['array_labels'],arrays.connector_for_adc(record['adc']))
    if record['phase']!='A' or record['c_d_source']!='route':
        raise ValueError('Only Phase A route-based surveys are supported; no pooled ADC parameters')
    if record['analysis_revision']!=vt.ANALYSIS_REVISION:
        raise ValueError('Obsolete survey baseline analysis; repeat the measurement')
    expected={'%d:%d'%(record['adc'],ch) for ch in routed_channels(record['adc'])}
    if set(record['expected_routes'])!=expected or set(record['per_route'])!=expected:
        raise ValueError('Survey must report every valid route of its ADC, including failures')


def load_surveys(path,adc=None):
    path=Path(path)
    if not path.exists():return []
    document=force_evidence.read_json(path)
    arrays.check_format(document,FORMAT,path.name)
    for record in document['surveys']:
        _validate_record(record)
    return [copy.deepcopy(row) for row in document['surveys'] if adc is None or row['adc']==adc]


def append_survey(record,path=None):
    _validate_record(record)
    path=Path(path) if path else default_path(record['board_instance'])
    records=load_surveys(path)
    if records and any(r['board_instance']!=record['board_instance'] for r in records):
        raise ValueError('Survey file belongs to a different board instance')
    if not any(r['id']==record['id'] for r in records):records.append(copy.deepcopy(record))
    force_evidence.write_json(path,dict(format=FORMAT,board_type=record['board_type'],board_instance=record['board_instance'],
        updated=v2_metadata.utc(),array_labels=record['array_labels'],surveys=records))
    return path
