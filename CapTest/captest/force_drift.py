"""Fit charge drift through the same frozen band gate used for deployment."""
import numpy as np
from .force_startup import StartupSettings, rate_statistics

MIN_EXPOSURE_S = 2.
MIN_EXPOSURE_FRACTION = .2
MIN_POSITIVE_BLOCKS = 5
MAX_DESIGN_CONDITION = 1e6
# A correction is kept when its holdout leftover is within the error budget, or
# when the holdout shows real drift and the correction removes at least this
# fraction of it.
MIN_REMOVED_FRACTION = .75


def holdout(corrected, raw, allowance, z):
    """Judge a correction on the held-out window.

    ``corrected`` and ``raw`` are rate statistics of the gated charge with and
    without the correction. Returns (passed, removed fraction or None).
    """
    removed = 1 - abs(corrected['rate']) / abs(raw['rate']) if raw['rate'] else None
    within_budget = abs(corrected['rate']) <= allowance + z * corrected['sd']
    drift_seen = abs(raw['rate']) > z * raw['sd']
    return bool(within_budget or (drift_seen and removed >= MIN_REMOVED_FRACTION)), removed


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
    if not backend.any_gate:
        from . import force_zero
        return force_zero.analyse_linear(models,samples,fit_start=fit_start,fit_end=fit_end,
            check_end=check_end,model_basis=model_basis,signature=signature,
            max_rate_error_c_per_s=max_rate_error_c_per_s,backend=backend,**kwargs)
    # Each route is judged on its own. A route whose gate is rarely open has too
    # little gated time to fit ('gate_closed'); its drift is mostly dropped by the
    # gate anyway. A route that fails its fit or holdout is left uncorrected
    # ('failed'). Neither switches off the routes that pass ('corrected').
    settings=StartupSettings()
    raw=backend.accumulate_ungated(samples)
    routes={}; reasons=[]; deployed=np.zeros_like(raw.dq); undeployed=np.zeros_like(raw.dq)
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
        row_reasons=(['fit window: '+r for r in fit_e['reasons']]+
                     ['check window: '+r for r in check_e['reasons']])
        outcome='gate_closed' if row_reasons else 'corrected'
        rate=0.;sd=None;count=0
        if not row_reasons:
            rate=float(np.polyfit(fit[2],fit[1],1)[0])
            sd,count=_slope_sd(fit[1],fit[2],settings)
            if sd is None:row_reasons.append('unidentifiable bootstrap slope')
        corrected=q-rate*tau
        stats=rate_statistics(t,corrected,fit_end,check_end,settings)
        raw_stats=rate_statistics(t,q,fit_end,check_end,settings)
        allowance=max_rate_error_c_per_s/settings.route_budget_shares
        passed,removed=holdout(stats,raw_stats,allowance,settings.z_route)
        if not row_reasons and not passed:
            row_reasons.append('deployed correction failed the holdout')
        if row_reasons and outcome=='corrected':outcome='failed'
        if outcome!='corrected':rate=0.;sd=None
        routes[key]=dict(q_rate_c_per_s=rate,rate_sd_c_per_s=sd,bootstrap_valid_resamples=count,
            bias_v=0.,fit_evidence=fit_e,check_evidence=check_e,
            check_corrected_q_rate_c_per_s=stats['rate'],check_raw_q_rate_c_per_s=raw_stats['rate'],
            check_removed_fraction=removed,reasons=row_reasons,
            outcome=outcome,correction_enabled=outcome=='corrected')
        reasons.extend(key+': '+r for r in row_reasons)
        if outcome=='corrected':
            deployed[selected]=np.where(gate,raw.dq[selected]-rate*dt,0.)
            undeployed[selected]=np.where(gate,raw.dq[selected],0.)
    corrected_keys=[k for k,row in routes.items() if row['correction_enabled']]
    package=rate_statistics(raw.t,np.cumsum(deployed),fit_end,check_end,settings)
    package_raw=rate_statistics(raw.t,np.cumsum(undeployed),fit_end,check_end,settings)
    package_passed,package_removed=holdout(package,package_raw,max_rate_error_c_per_s,settings.z_package)
    # The package holdout covers only the corrected routes: an uncorrected route's
    # drift is not something this correction claims to remove.
    if corrected_keys and not package_passed:
        reasons.append('deployed package correction failed the holdout')
        for row in routes.values():
            if row['correction_enabled']:
                row.update(q_rate_c_per_s=0.,rate_sd_c_per_s=None,outcome='failed',correction_enabled=False)
                row['reasons'].append('package holdout failed')
        corrected_keys=[]
    if not corrected_keys:status='insufficient_evidence'
    elif len(corrected_keys)<len(routes):status='partial'
    else:status='qualified'
    return dict(status=status,correction_enabled=bool(corrected_keys),corrected_routes=corrected_keys,
        correction_kind='charge_rate',routes=routes,reasons=reasons,gate_threshold=backend.gate_threshold,
        route_gates={'%d:%d'%r:g for r,g in backend.route_gates().items()},
        model_basis=model_basis,signature=signature,fit_window_s=(fit_start,fit_end),
        check_window_s=(fit_end,check_end),check_corrected_q_rate_c_per_s=package['rate'],
        check_raw_q_rate_c_per_s=package_raw['rate'],check_removed_fraction=package_removed,
        rate_error_budget_c_per_s=max_rate_error_c_per_s,
        settings=dict(minimum_removed_fraction=MIN_REMOVED_FRACTION,minimum_exposure_s=MIN_EXPOSURE_S,minimum_exposure_fraction=MIN_EXPOSURE_FRACTION,
                      minimum_positive_blocks=MIN_POSITIVE_BLOCKS,maximum_design_condition=MAX_DESIGN_CONDITION))
