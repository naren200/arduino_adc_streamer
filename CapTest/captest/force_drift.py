"""Fit charge drift through the same frozen band gate used for deployment."""
import numpy as np
from .force_startup import StartupSettings, rate_statistics

MIN_EXPOSURE_S = 2.
MIN_EXPOSURE_FRACTION = .2
MIN_POSITIVE_BLOCKS = 5
MAX_DESIGN_CONDITION = 1e6


def evidence(tau, wall_s):
    tau = np.asarray(tau, float)
    exposure = float(tau[-1]-tau[0])
    positive = int(np.count_nonzero(np.diff(tau)>0))
    design = np.column_stack([np.ones(len(tau)),tau])
    rank = int(np.linalg.matrix_rank(design))
    condition = float(np.linalg.cond(design))
    minimum = max(MIN_EXPOSURE_S, MIN_EXPOSURE_FRACTION*wall_s)
    reasons = []
    if exposure < minimum:reasons.append('insufficient exposure')
    if positive < MIN_POSITIVE_BLOCKS:reasons.append('fewer than five positive-exposure blocks')
    if rank != 2:reasons.append('exposure design is rank deficient')
    if not np.isfinite(condition) or condition > MAX_DESIGN_CONDITION:reasons.append('exposure design condition exceeds limit')
    return dict(exposure_s=exposure,minimum_exposure_s=minimum,positive_blocks=positive,rank=rank,
                condition_number=condition if np.isfinite(condition) else None,reasons=reasons)


def _blocks(t, q, tau, start, end, settings):
    grid=np.arange(start,end+1e-8,settings.block_s)
    if len(grid)<5 or t[0]>start or t[-1]<end-.05:
        raise ValueError('insufficient samples in the gated drift window')
    return grid,np.interp(grid,t,q),np.interp(grid,t,tau)


def _slope_sd(q,tau,settings):
    increments=np.column_stack([np.diff(q),np.diff(tau)])
    n=len(increments); length=min(n,round(settings.bootstrap_block_s/settings.block_s))
    rng=np.random.default_rng(settings.bootstrap_seed)
    starts=rng.integers(0,n-length+1,(settings.bootstrap_resamples,int(np.ceil(n/length))))
    ix=(starts[...,None]+np.arange(length)).reshape(settings.bootstrap_resamples,-1)[:,:n]
    samples=np.concatenate([np.zeros((settings.bootstrap_resamples,1,2)),np.cumsum(increments[ix],axis=1)],axis=1)
    x=samples[:,:,1];y=samples[:,:,0]
    x=x-x.mean(axis=1,keepdims=True);y=y-y.mean(axis=1,keepdims=True)
    denom=np.sum(x*x,axis=1);valid=denom>0
    slopes=np.sum(x[valid]*y[valid],axis=1)/denom[valid]
    return (float(slopes.std(ddof=1)) if len(slopes)>1 else None,int(valid.sum()))


def analyse_deployed(models,samples,*,fit_start,fit_end,check_end,model_basis,signature,
                     max_rate_error_c_per_s,backend,fit_full_window=False,**kwargs):
    if backend.gate_threshold == 0:
        from . import force_zero
        return force_zero.analyse_linear(models,samples,fit_start=fit_start,fit_end=fit_end,
            check_end=check_end,model_basis=model_basis,signature=signature,
            max_rate_error_c_per_s=max_rate_error_c_per_s,backend=backend,**kwargs)
    settings=StartupSettings()
    raw=backend.accumulate_ungated(samples)
    routes={}; reasons=[]; deployed=np.zeros_like(raw.dq)
    for i,(ref,(t,_)) in enumerate(raw.per_route_q.items()):
        key='%d:%d'%ref; data=samples[ref]
        dt=np.diff(t,prepend=t[0])
        valid=backend.residual(ref,data)[1]
        gate=backend.gate_mask(ref,data)&valid
        selected=raw.route==i
        dq=np.where(gate,raw.dq[selected],0.)
        q=np.cumsum(dq);tau=np.cumsum(np.where(gate,dt,0.))
        fit=_blocks(t,q,tau,fit_start,check_end if fit_full_window else fit_end,settings)
        check=_blocks(t,q,tau,fit_end,check_end,settings)
        fit_e=evidence(fit[2],fit[0][-1]-fit[0][0]);check_e=evidence(check[2],check_end-fit_end)
        row_reasons=fit_e['reasons']+check_e['reasons']
        rate=0.;sd=None;count=0
        if not row_reasons:
            rate=float(np.polyfit(fit[2],fit[1],1)[0])
            sd,count=_slope_sd(fit[1],fit[2],settings)
            if sd is None:row_reasons.append('unidentifiable bootstrap slope')
        corrected=q-rate*tau
        stats=rate_statistics(t,corrected,fit_end,check_end,settings)
        allowance=max_rate_error_c_per_s/settings.route_budget_shares
        if not row_reasons and abs(stats['rate'])>allowance+settings.z_route*stats['sd']:
            row_reasons.append('deployed correction failed the holdout')
        routes[key]=dict(q_rate_c_per_s=rate,rate_sd_c_per_s=sd,bootstrap_valid_resamples=count,
            bias_v=0.,fit_evidence=fit_e,check_evidence=check_e,
            check_corrected_q_rate_c_per_s=stats['rate'],reasons=row_reasons)
        reasons.extend(key+': '+r for r in row_reasons)
        deployed[selected]=np.where(gate,raw.dq[selected]-rate*dt,0.)
    package=rate_statistics(raw.t,np.cumsum(deployed),fit_end,check_end,settings)
    if abs(package['rate'])>max_rate_error_c_per_s+settings.z_package*package['sd']:
        reasons.append('deployed package correction failed the holdout')
    if reasons:
        for row in routes.values():row['q_rate_c_per_s']=0.
    return dict(status='insufficient_evidence' if reasons else 'qualified',correction_enabled=not reasons,
        correction_kind='charge_rate',routes=routes,reasons=reasons,gate_threshold=backend.gate_threshold,
        model_basis=model_basis,signature=signature,fit_window_s=(fit_start,fit_end),
        check_window_s=(fit_end,check_end),check_corrected_q_rate_c_per_s=package['rate'],
        rate_error_budget_c_per_s=max_rate_error_c_per_s,
        settings=dict(minimum_exposure_s=MIN_EXPOSURE_S,minimum_exposure_fraction=MIN_EXPOSURE_FRACTION,
                      minimum_positive_blocks=MIN_POSITIVE_BLOCKS,maximum_design_condition=MAX_DESIGN_CONDITION))
