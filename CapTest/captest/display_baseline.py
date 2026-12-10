"""Settled display baselines, keyed by acquisition physics rather than force parameters."""
import copy
import math
import time
import uuid
from collections import deque
from dataclasses import dataclass, asdict
from pathlib import Path
import numpy as np
from pzt_force_engine.integration.baseline_stats import clipped_mean
from . import force_evidence as evidence, protocol
from .array_labels import connector_for_adc

FORMAT = 'captest-display-vinf-1'

@dataclass(frozen=True)
class SettlingSettings:
    window_s: float = 5.
    minimum_change_lsb: float = .1
    maximum_slope_lsb_per_s: float = .02
    averaging_s: float = 10.
    timeout_s: float = 180.
    margin: float = .2
    consistency_lsb: float = .3

    def __post_init__(self):
        values=asdict(self)
        if not all(math.isfinite(v) and v>0 for v in values.values()):raise ValueError('Settling limits must be finite and positive')
        if self.timeout_s < 2*self.window_s+self.averaging_s:raise ValueError('Timeout must cover settling windows and averaging')


def key_fields(parameters, ref):
    connector=connector_for_adc(ref[0]);p=parameters.provenance;s=parameters.scan
    return dict(board_instance=p.get('board_instance',p.get('board',{}).get('board_instance')),
        origin=p.get('origin',p.get('board',{}).get('origin')),connector=connector,
        array_label=p['array_labels'][str(connector)],route=list(ref),
        spi_clock_hz=protocol.actual_spi_hz(s.spi_clock_hz),gap_ns=s.gap_ns,
        first_clock_delay_ns=s.first_clock_delay_ns,lag_us=s.lag_us,span_volts=p['span_volts'])


def key(parameters, ref):return evidence.digest(key_fields(parameters,ref))


class BaselineStore:
    def __init__(self, path):self.path=Path(path);self.last_notice=''
    def _read(self):
        if not self.path.exists():return dict(format=FORMAT,records={})
        body=evidence.read_json(self.path)
        if body.get('format')!=FORMAT:raise ValueError('Obsolete V_inf file; calculate V_inf again')
        if not isinstance(body.get('records'),dict):raise ValueError('Invalid V_inf catalogue')
        for ident,holder in body['records'].items():
            if not isinstance(holder,dict) or not isinstance(holder.get('latest'),dict) or not isinstance(holder.get('history'),list):
                raise ValueError('Invalid V_inf history')
            for row in [holder['latest'],*holder['history']]:
                if not isinstance(row,dict) or not isinstance(row.get('key_fields'),dict) or evidence.digest(row['key_fields'])!=ident:
                    raise ValueError('V_inf identity mismatch')
                if row.get('status')=='settled' and not all(isinstance(row.get(n),(int,float)) and math.isfinite(row[n]) for n in ('value_v','se_v','settle_s','reference_v')):
                    raise ValueError('Invalid V_inf statistics')
        return body
    def get(self, parameters):
        try:records=self._read()['records'];self.last_notice=''
        except (OSError,ValueError,KeyError,TypeError) as exc:
            self.last_notice=str(self.path)+': '+str(exc);return {}
        result={}
        for ref in parameters.models:
            holder=records.get(key(parameters,ref))
            if holder:
                row=copy.deepcopy(holder['latest'])
                if row.get('status')!='settled':continue
                if row.get('key_fields')!=key_fields(parameters,ref):raise ValueError('V_inf key mismatch')
                if not all(math.isfinite(row[n]) for n in ('value_v','se_v','settle_s','reference_v')):raise ValueError('Invalid V_inf record')
                result['%d:%d'%ref]=row
        return result
    def put(self, parameters, rows):
        try:body=self._read();self.last_notice=''
        except (OSError,ValueError,KeyError,TypeError) as exc:
            backup=self.path.with_name(self.path.stem+'_invalid_'+uuid.uuid4().hex[:8]+self.path.suffix)
            self.path.rename(backup)
            self.last_notice='Preserved invalid/obsolete V_inf catalogue as '+str(backup)+': '+str(exc)
            body=dict(format=FORMAT,records={})
        comparisons={}
        from . import force_display_timing
        sampling=parameters.sampling or force_display_timing.prediction(parameters.scan,parameters.method,
            1/(force_display_timing.base_sweep_s(parameters.scan)+parameters.scan.lag_us*1e-6))
        for ref in parameters.positions:
            name='%d:%d'%ref;row=rows.get(name)
            if not row:continue
            row=copy.deepcopy(row);row['key_fields']=key_fields(parameters,ref)
            row.setdefault('measured_wall_time_s',time.time());ident=key(parameters,ref)
            holder=body['records'].setdefault(ident,dict(history=[]))
            if 'latest' in holder and row.get('status')=='settled' and holder['latest'].get('status')=='settled':
                old=holder['latest'];difference=row['value_v']-old['value_v'];lsb=parameters.provenance['span_volts']/4096
                comparisons[name]=dict(previous_v=old['value_v'],new_v=row['value_v'],delta_lsb=difference/lsb,
                    delta_mv=difference*1000,age_s=max(0.,time.time()-old['measured_wall_time_s']))
                if parameters.method=='V2':
                    from pzt_force_engine.boards.testboard_7953.v2.force import charge_factor,retained_fraction
                    predicted=sampling['predicted'][name];model=parameters.models[ref].params
                    tl,tm=predicted['t_l_s'],predicted['t_m_s']
                    c=float(charge_factor(model,tl,tm,old['value_v']));a=float(retained_fraction(model,tl,tm,old['value_v']))
                    comparisons[name]['apparent_drift_mn_per_s']=difference*c*(1-a)/(tl+tm)/abs(parameters.d33)*1000
                else:
                    model=parameters.models[ref];predicted=sampling['predicted'][name]
                    # V1 report uses the same backend increments as the display.
                    backend=parameters.backend();backend.baselines[ref]=old['value_v']
                    dt=predicted['t_l_s']+predicted['t_m_s']
                    data=dict(t=np.array([0.,dt]),volts=np.array([old['value_v']+difference]*2),
                        tc=np.array([predicted['t_m_s']]*2),toff=np.array([predicted['t_l_s']]*2),valid=np.ones(2,bool))
                    comparisons[name]['apparent_drift_mn_per_s']=float(backend.increments(ref,data)[-1]/parameters.d33/dt*1000)
            if 'latest' in holder:holder['history'].append(holder['latest'])
            holder['latest']=row
        evidence.write_json(self.path,body)
        return comparisons


def window_check(t, volts, end, span, settings):
    w=settings.window_s;lsb=span/4096
    rows=[]
    for start,stop in ((end-2*w,end-w),(end-w,end)):
        mask=(t>start)&(t<=stop)
        if np.count_nonzero(mask)<3 or np.count_nonzero(np.isfinite(volts[mask]))<3:return dict(settled=False,reason='insufficient valid visits',slope_lsb_per_s=None)
        estimate=clipped_mean(volts[mask],lsb=lsb);se=estimate.sd/math.sqrt(estimate.count)
        rows.append(dict(**estimate.as_dict(),se_v=se,start_s=start,end_s=stop))
    mask=(t>end-w)&(t<=end)&np.isfinite(volts);tt=t[mask];vv=volts[mask]
    # Use clipped values for slope as well as the window mean; spike flags still refuse settling.
    center=np.median(vv);mad=max(.5*lsb,1.4826*np.median(abs(vv-center)))
    keep=np.isfinite(vv)&(abs(vv-center)<=5*mad);tt=tt[keep];vv=vv[keep]
    slope=float(np.polyfit(tt-tt.mean(),vv,1)[0]/lsb) if len(tt)>2 and np.ptp(tt)>0 else float('inf')
    difference=abs(rows[1]['value']-rows[0]['value'])
    limit=max(settings.minimum_change_lsb*lsb,3*math.hypot(rows[0]['se_v'],rows[1]['se_v']))
    valid=not any(r['spiky'] for r in rows) and difference<=limit and abs(slope)<=settings.maximum_slope_lsb_per_s
    return dict(settled=bool(valid),reason='' if valid else 'not settled or spiky',windows=rows,
        slope_lsb_per_s=slope,reference_v=rows[1]['value'],difference_v=difference,limit_v=limit)


class BaselineAcquisition:
    """Bounded rolling windows. Decisions occur on a seconds grid, independent of packet sizes."""
    def __init__(self, parameters, settings=None, saved=None):
        self.parameters=parameters;self.settings=settings or SettlingSettings();self.saved=saved
        self.parts={r:deque() for r in parameters.models};self.counts={r:0 for r in parameters.models}
        self.rows={};self.next_check=2*self.settings.window_s;self.done=False;self.checked_end=None
        if saved:
            self.next_check=max(self.next_check,max(v['settle_s']*(1+self.settings.margin)+self.settings.window_s for v in saved.values()))
    def feed(self, samples):
        for ref in self.parts:
            d=samples.get(ref)
            if d is None or not len(d['t']):continue
            valid=np.asarray(d.get('valid',np.ones(len(d['t']))),bool)
            t=np.asarray(d['t']);v=np.where(valid,np.asarray(d['volts']),np.nan)
            self.parts[ref].append((t,v,self.counts[ref]));self.counts[ref]+=len(t)
        if any(not p for p in self.parts.values()):return self.done
        latest=min(p[-1][0][-1] for p in self.parts.values());self.last_time_s=float(latest)
        while self.next_check<=min(latest,self.settings.timeout_s)+1e-9 and not self.done:
            end=self.next_check;self.next_check+=self.settings.window_s
            for ref,parts in self.parts.items():
                name='%d:%d'%ref;row=self.rows.get(name,{})
                if row.get('status') in ('settled','mismatch'):continue
                t=np.concatenate([p[0] for p in parts]);v=np.concatenate([p[1] for p in parts])
                check=window_check(t,v,end,self.parameters.provenance['span_volts'],self.settings)
                if self.saved is not None:
                    old=self.saved[name];delta=check.get('reference_v',float('inf'))-old['reference_v']
                    matches=check['settled'] and abs(delta)<=self.settings.consistency_lsb*self.parameters.provenance['span_volts']/4096
                    self.rows[name]=dict(old,status='settled' if matches else 'mismatch',check=check,delta_reference_v=delta)
                elif 'settle_s' not in row:
                    self.rows[name]=dict(status='settling',check=check)
                    if check['settled']:
                        self.rows[name].update(settle_s=end,settle_visits=max((base+int(np.searchsorted(tt,end,side='right')) for tt,vv,base in parts if tt[0]<=end),default=0),
                            averaging_end_s=end+self.settings.averaging_s)
                elif end>=row['averaging_end_s']:
                    mask=(t>row['settle_s'])&(t<=row['averaging_end_s'])
                    if not check['settled'] or np.count_nonzero(np.isfinite(v[mask]))<3:
                        self.rows[name]=dict(status='settling',check=check);continue
                    estimate=clipped_mean(v[mask],lsb=self.parameters.provenance['span_volts']/4096)
                    if estimate.spiky or not check['settled']:
                        self.rows[name]=dict(status='settling',check=check);continue
                    self.rows[name]=dict(row,status='settled',value_v=estimate.value,se_v=estimate.sd/math.sqrt(estimate.count),
                        averaging_s=self.settings.averaging_s,averaging_visits=estimate.count,reference_v=check['reference_v'],
                        slope_lsb_per_s=check['slope_lsb_per_s'],windows=check['windows'],settings=asdict(self.settings))
            self.checked_end=end
            self.done=all(r.get('status') in ('settled','mismatch') for r in self.rows.values()) and len(self.rows)==len(self.parts)
        if latest>=self.settings.timeout_s:
            for ref in self.parts:
                name='%d:%d'%ref
                if self.rows.get(name,{}).get('status')!='settled':
                    self.rows[name]={**self.rows.get(name,{}),'status':'not settled'}
            self.done=True;self.checked_end=self.settings.timeout_s
        keep=max(2*self.settings.window_s,self.settings.averaging_s+2*self.settings.window_s)
        for parts in self.parts.values():
            while len(parts)>1 and parts[0][0][-1]<latest-keep:parts.popleft()
        return self.done
