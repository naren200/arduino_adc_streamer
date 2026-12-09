"""Fixed-electrical R_l identification using the exact V2 voltage decay, never force inversion."""
import copy
import math
import time
from dataclasses import replace
from types import SimpleNamespace
import numpy as np
from pzt_force_engine.boards.testboard_7953.v2.forward import decay_factor
from . import force_evidence as evidence
from .display_baseline import BaselineAcquisition,SettlingSettings

LAGS_US=(0.,250.,500.,1000.,2000.,5000.,10000.,20000.)


def fixed_fields(params):
    return {k:getattr(params,k) for k in ('c_pz_f','c_d_f','r_m_ohm','k_cd_per_v','v_cd_ref_v')}


def _solve(inputs, params):
    usable=[row for row in inputs if row.n]
    if not usable or sum(row.n for row in usable)<8:return dict(status='NO_DATA',r_l_ohm=None,se_ohm=None)
    v=np.concatenate([r.v_t for r in usable]);y=np.concatenate([r.v_next for r in usable])
    tl=np.concatenate([r.t_l for r in usable]);tm=np.concatenate([r.t_m for r in usable])
    target=np.concatenate([np.full(r.n,r.v_inf) for r in usable])
    sigma=np.concatenate([np.full(r.n,max(r.noise_v if math.isfinite(r.noise_v) else 0.,r.lsb_v/math.sqrt(12),r.v_inf_se)) for r in usable])
    infinite=replace(params,r_l_ohm=1e300)
    a0=decay_factor(infinite,tl,tm,v)
    cd=params.c_d_f*(1+params.k_cd_per_v*(params.v_cd_ref_v-v));total=params.c_pz_f+cd
    sensitivity=(tl/params.c_pz_f+tm/total)/1e9
    def prediction(g):return target+(v-target)*a0*np.exp(-g*sensitivity)
    def cost(g):return float(np.sum(((y-prediction(g))/sigma)**2))
    grid=np.r_[0.,np.geomspace(1e-6,1000.,160)]
    costs=np.array([cost(g) for g in grid]);best=int(np.argmin(costs))
    lo=grid[max(0,best-1)];hi=grid[min(len(grid)-1,best+1)]
    for _ in range(90):
        left=lo+(hi-lo)*.3819660112501051;right=lo+(hi-lo)*.6180339887498949
        if cost(left)<cost(right):hi=right
        else:lo=left
    g=(lo+hi)/2
    if cost(0.)<=cost(g):g=0.
    minimum=cost(g);variance=max(1.,minimum/max(1,len(v)-1));threshold=minimum+3.841458820694124*variance
    upper=max(g,1e-9)
    while upper<1000. and cost(upper)<=threshold:upper*=2
    informative=upper<1000. or cost(1000.)>threshold
    if informative:
        lower=g;upper=min(upper,1000.)
        for _ in range(80):
            middle=(lower+upper)/2
            if cost(middle)>threshold:upper=middle
            else:lower=middle
        bound=1e9/upper
    else:bound=None
    identifiable=g>0 and cost(0.)>threshold
    residual=y-prediction(g)
    trend=float(np.corrcoef(v-target,residual)[0,1]) if np.std(v-target)>0 and np.std(residual)>1e-12 else 0.
    derivative=-(v-target)*a0*np.exp(-g*sensitivity)*sensitivity/sigma
    se_g=math.sqrt(variance/max(float(np.dot(derivative,derivative)),1e-300))
    value=1e9/g if identifiable else bound
    result=dict(status='FITTED' if identifiable else 'LOWER_BOUND' if bound else 'NOT_IDENTIFIABLE',
        r_l_ohm=value,se_ohm=1e9*se_g/(g*g) if identifiable else None,lower_bound_95_ohm=bound,
        transitions=len(v),chi_square=minimum,rms_v=float(np.sqrt(np.mean(residual**2))),
        residual_trend_r=trend,profile_threshold=threshold,infinity_in_profile=not identifiable,
        search_conductance_max_per_gohm=1000.,uncertainty_method='Gaussian weighted residual profile; 95% delta chi-square 3.841; residual variance inflated when needed',
        se_method='local weighted Jacobian; residual independence assumed')
    if g>=999.:result.update(status='AT_BOUND',reason='conductance reached the declared search limit')
    if abs(trend)>.3:result.update(status='MODEL_MISFIT',reason='residual trend against V_t - V_inf')
    if minimum/max(1,len(v)-1)>2.25:result.update(status='MODEL_MISFIT',reason='residual RMS exceeds 1.5 times expected noise')
    return result


def fit(inputs, params, *, late_inputs=None,early_exclude_s=1.,display_gain_c_per_n=600e-12,span_volts=2.5):
    full=_solve(inputs,params);short=_solve([r for r in inputs if r.lag_l_us<=2000],params)
    per_lag={str(lag):_solve([r for r in inputs if r.lag_l_us==lag],params) for lag in sorted({r.lag_l_us for r in inputs})}
    flags=[]
    if full['status']=='MODEL_MISFIT':flags.append('MODEL_MISFIT')
    a,b=full.get('r_l_ohm'),short.get('r_l_ohm');sa,sb=full.get('se_ohm'),short.get('se_ohm')
    mismatch=bool(a and b and sa and sb and abs(a-b)>1.96*math.hypot(sa,sb))
    if a and b and short['status']=='LOWER_BOUND' and sa and a+1.96*sa<b:mismatch=True
    if a and b and full['status']=='LOWER_BOUND' and sb and b+1.96*sb<a:mismatch=True
    if mismatch:flags.append('SHORT_LONG_INCONSISTENT')
    points=[r for r in per_lag.values() if r['status']=='FITTED' and r.get('se_ohm')]
    if a and len(points)>1:
        heterogeneity=sum((r['r_l_ohm']-a)**2/max(r['se_ohm']**2,(a*.001)**2) for r in points)
        if heterogeneity>3.841458820694124*(len(points)-1):flags.append('MODEL_MISFIT')
    short_points=[r for lag,r in per_lag.items() if float(lag)<=2000 and r['status']=='FITTED' and r.get('se_ohm')]
    short_bad=False
    if b and len(short_points)>1:
        short_chi=sum((r['r_l_ohm']-b)**2/max(r['se_ohm']**2,(b*.001)**2) for r in short_points)
        short_bad=short_chi>3.841458820694124*(len(short_points)-1)
        if short_bad:flags.append('SHORT_LAG_MODEL_MISFIT')
    choose_short=mismatch or ('MODEL_MISFIT' in flags and not short_bad and short['status'] in ('FITTED','LOWER_BOUND'))
    late=_solve(late_inputs or [],params)
    if late.get('se_ohm') and full.get('se_ohm') and abs(late['r_l_ohm']-full['r_l_ohm'])>1.96*math.hypot(late['se_ohm'],full['se_ohm']):
        flags.append('EARLY_WINDOW_SENSITIVE')
    selected=short if choose_short else full
    applicable=selected['status'] in ('FITTED','LOWER_BOUND') and not short_bad and 'EARLY_WINDOW_SENSITIVE' not in flags and (not flags or choose_short)
    value=selected.get('r_l_ohm') if applicable else None
    effect=None;effect_supported=False
    if selected.get('lower_bound_95_ohm'):
        from pzt_force_engine.boards.testboard_7953.v2.force import charge_factor,retained_fraction,MAX_LEAK_RATIO
        bound=replace(params,r_l_ohm=selected['lower_bound_95_ohm']);tm=1.5e-6;tl=.002-tm
        def rate(p):return float(charge_factor(p,tl,tm,p.v_cd_ref_v)*(1-retained_fraction(p,tl,tm,p.v_cd_ref_v))/(tl+tm))
        effect_supported=tl/(bound.r_l_ohm*bound.c_pz_f)<=MAX_LEAK_RATIO
        if effect_supported:effect=abs(rate(bound)-rate(replace(params,r_l_ohm=1e300)))
    result=dict(format='captest-v2-r-l-fit-1',purpose='r_l_fit',fixed_electrical=fixed_fields(params),
        input_electrical=params.as_dict(),fitted_wall_time_s=time.time(),status='MODEL_MISFIT' if flags else selected['status'],flags=sorted(set(flags)),
        all_lags=full,short_lags=short,per_lag=per_lag,exclude_first_s=early_exclude_s,excluded_early_fit=late,
        selection='short_lag' if choose_short else 'all_lags',r_l_ohm=value,
        r_l_origin='fitted lower bound' if selected['status']=='LOWER_BOUND' else 'fitted',
        se_ohm=selected.get('se_ohm'),lag_l_range_us=[min((r.lag_l_us for r in inputs),default=0),max((r.lag_l_us for r in inputs),default=0)],
        display_effect_at_500hz_supported=bool(effect_supported),display_effect_at_500hz_c_per_v_s=effect,display_effect_mn_per_s_per_lsb=effect*span_volts/4096/abs(display_gain_c_per_n)*1000 if effect is not None else None,
        display_gain_c_per_n=display_gain_c_per_n,display_effect_reference=dict(rate_hz=500.,t_m_s=1.5e-6,voltage_v=params.v_cd_ref_v),display_default_available=bool(applicable and value))
    return result


def input_from_record(transient,params,settings=None):
    from . import v2_fit
    a=transient.analysis
    if a is None:return None,dict(status='NO_DATA')
    t=a.sensor_t-a.sensor_t[0]
    observer=BaselineAcquisition(SimpleNamespace(models={transient.route:None},provenance={'span_volts':a.lsb_v*4096}),settings)
    observer.feed({transient.route:dict(t=t,volts=a.sensor_v,valid=a.sensor_ok)})
    row=observer.rows.get('%d:%d'%transient.route,dict(status='not settled'))
    count=int(np.count_nonzero(t>=row.get('settle_s',float('inf'))))
    if row.get('status')!='settled' or count<1000:
        return None,dict(status='NOT_SETTLED',settled_visits=count,baseline=row,
            reason='Record/frame cap did not cover the settling windows and 1000 settled visits')
    if any(flag in v2_fit.REJECT_RECORD_FLAGS for flag in a.flags):return None,dict(status='VMID_INVALID',flags=a.flags)
    idx=np.flatnonzero(a.fit_mask & a.link_ok)
    cond=transient.condition
    value=v2_fit.FitInput(transient.fingerprint,cond.ident,a.sensor_v[idx],a.sensor_v[idx+1],a.t_l[idx],a.t_m[idx],
        row['value_v'],row['se_v'],a.vinf.sd_v,a.lsb_v,transient.repeat,cond.actual_spi_hz,cond.lag_m_us,cond.lag_l_us)
    return value,dict(status='SETTLED',settled_visits=count,baseline=row,fit_times_s=t[idx].tolist())


def run(client,session,fixed,*,clock,settings=None,should_stop=lambda:False,log=lambda text:None,on_transient=lambda t:None,display_gain_c_per_n=600e-12):
    from . import v2_test as vt,v2_io
    settings=settings or SettlingSettings()
    caps=vt.require_capability(client);status=client.status()
    session.firmware=dict(version=status.version,git=status.git,build=status.build)
    results={}
    acq=vt.Acquirer(client,session.setup,clock=clock,vref=session.vref,log=log,should_stop=should_stop,caps=caps,firmware=session.firmware)
    try:
        for route,params in fixed.items():
            session.routes_info['%d:%d'%route]=dict(r_m_ohm=params.r_m_ohm,r_m_source='fixed current electrical fit',purpose='r_l_fit')
            inputs=[];late=[];records=[];levels=[]
            for lag in LAGS_US:
                cond=vt.Condition(20_000_000,0.,lag,'r_l_fit')
                frames=vt.frame_limit(cond,session.setup)
                for repeat in range(3 if lag<=2000 else 1):
                    if should_stop():raise vt.V2TestError('stopped')
                    transient=acq.acquire_once(route,cond,frames,purpose='r_l_fit',repeat=repeat,attempt=1,
                        rest_s=session.setup.rest_s,r_m=params.r_m_ohm,r_m_source='current fixed electrical fit')
                    transient.array_labels=dict(session.array_labels);session.add_transient(transient);on_transient(transient)
                    row,report=input_from_record(transient,params,settings);records.append(dict(condition=cond.ident,lag_l_us=lag,repeat=repeat,**report))
                    log('R_l A%d:%d Lag_l %.3g ms: %s'%(route[0],route[1],lag/1000,report['status']))
                    if row is not None:
                        inputs.append(row);times=np.array(report.pop('fit_times_s'))
                        keep=times>=1.
                        late.append(replace(row,v_t=row.v_t[keep],v_next=row.v_next[keep],t_l=row.t_l[keep],t_m=row.t_m[keep]))
                        levels.append(dict(lag_l_us=lag,t_l_s=float(np.median(row.t_l)),v_inf_v=row.v_inf,se_v=row.v_inf_se))
            gain=display_gain_c_per_n.get(route,600e-12) if isinstance(display_gain_c_per_n,dict) else display_gain_c_per_n
            result=fit(inputs,params,late_inputs=late,display_gain_c_per_n=gain,span_volts=session.vref);result.update(records=records,vinf_vs_lag=levels,settling_settings=vars(settings))
            results['%d:%d'%route]=result
            session.analyses.append(dict(kind='r_l_fit',route=list(route),created=str(time.time()),result=result))
            session.save()
    finally:
        vt._park_and_restore(client,None,log)
        if session.transients:session.save()
    return dict(purpose='r_l_fit',routes=results,folder=str(session.folder))


def publish(session,results,electrical_records,*,force_state=None):
    """Attach only to the same fixed electrical fit; preserve the latest file's other branches."""
    import json
    from . import v2_io,array_labels as arrays,v2_metadata
    path=v2_io.latest_path(session.board_instance,session.origin=='simulated')
    context=v2_io._latest_context(session.board_instance,session.layout_hash,session.origin=='simulated',session.vref,session.mapping)
    if path.exists():
        document=json.loads(path.read_text(encoding='utf-8'));arrays.check_format(document,v2_io.LATEST_FORMAT,path.name)
        if any(document.get(k)!=v for k,v in context.items()):raise ValueError('Latest electrical context changed; R_l not published')
    else:
        document=dict(format=v2_io.LATEST_FORMAT,**context,array_labels=session.array_labels,branches={},force_state=copy.deepcopy(force_state or {}))
        for name,source in electrical_records.items():
            route=tuple(map(int,name.split(':')));connector=arrays.connector_for_adc(route[0])
            arrays.check_entry(source,session.array_labels,connector)
            branch_key='%s/%s'%(connector,session.array_labels[str(connector)])
            branch=document['branches'].setdefault(branch_key,dict(**arrays.entry_identity(session.array_labels,connector),routes={}))
            branch['routes'][name]=dict(current=dict(availability='usable',record=copy.deepcopy(source),status='ACCEPTED'),history=[])

    for name,result in results.items():
        route=tuple(map(int,name.split(':')));connector=arrays.connector_for_adc(route[0])
        identity=arrays.entry_identity(session.array_labels,connector);branch_key='%s/%s'%(connector,session.array_labels[str(connector)])
        branch=document['branches'].setdefault(branch_key,dict(**identity,routes={}))
        source=electrical_records[name]
        holder=branch['routes'].setdefault(name,dict(current=dict(availability='usable',record=copy.deepcopy(source),status='ACCEPTED'),history=[]))
        current=holder['current']
        if current.get('availability')!='usable':raise ValueError('Current electrical fit is not usable for '+name)
        record=current['record']
        if any(record.get(k)!=v for k,v in result['fixed_electrical'].items()):raise ValueError('Electrical fit changed during R_l measurement: '+name)
        clean=copy.deepcopy(result);clean.pop('content_sha256',None);clean['content_sha256']=evidence.digest(clean)
        record.setdefault('r_l_assumed_ohm',record['r_l_ohm'])
        record['r_l_ohm']=clean['r_l_ohm'] if clean['display_default_available'] else record['r_l_assumed_ohm']
        record['r_l_origin']=clean['r_l_origin'] if clean['display_default_available'] else 'assumed in V2 fit'
        record['r_l_se_ohm']=clean.get('se_ohm')
        record['r_l_lag_l_range_us']=clean['lag_l_range_us']
        record['r_l_fit_status']=clean['status']
        record['r_l_fit']=clean
    v2_io.atomic_write_text(path,json.dumps(v2_io._clean(document),indent=1))
    return path


def validated_default(row,params):
    result=copy.deepcopy(row.get('r_l_fit') or {})
    expected=result.pop('content_sha256',None)
    if result.get('format')!='captest-v2-r-l-fit-1':return None
    if expected!=evidence.digest(result) or not result.get('display_default_available'):return None
    if result.get('fixed_electrical')!=fixed_fields(params):return None
    value=result.get('r_l_ohm')
    return result if isinstance(value,(int,float)) and math.isfinite(value) and value>0 else None
