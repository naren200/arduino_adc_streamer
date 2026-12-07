"""Seeded, dual-sum recording accumulator for explicit CapTest backends."""
import math
import numpy as np
from .raw import ordered_sum
from .force_gate import BaselineWatch


class BackendAccumulator:
    def __init__(self, parameters, backend):
        self.parameters,self.backend=parameters,backend
        self.previous={};self.seen={r:0 for r in parameters.models}
        self.route_sum={r:np.zeros(2) for r in parameters.models};self.group_sum=np.zeros(2)
        self.routes={r:[] for r in parameters.models};self.group=[];self.warnings=set();self.count=0
        self.zeroed={r:0 for r in parameters.models};self.visits={r:0 for r in parameters.models}
        self.watch=BaselineWatch(backend.baselines,backend.gate_threshold,backend.span_volts)

    def append(self, samples):
        start=self.parameters.startup or {}
        if not start.get('seeds') or start.get('state')!='completed' or start.get('mode')=='drift_fit':return
        times=[];increments=[]
        for ref in self.parameters.models:
            if ref not in samples:continue
            data=samples[ref];n=len(data['t'])
            if not n:continue
            carry=ref in self.previous
            if not carry:
                seed=start['seeds']['%d:%d'%ref]
                first=seed['sample_index']-self.seen[ref]
                self.seen[ref]+=n
                if first>=n:continue
                if first<0 or data['t'][first]!=seed['timestamp_s']:
                    raise ValueError('saved force seed is unavailable or its timestamp changed')
                data={k:np.asarray(v)[first:] for k,v in data.items()}
            else:
                self.seen[ref]+=n
            combined={k:np.concatenate([self.previous[ref][k],v]) if carry else np.asarray(v)
                      for k,v in data.items()}
            skip=1 if carry else 0
            param=self.backend.increments(ref,combined)
            drift=(self.backend.drift_increments(ref,combined,self.parameters.drift)
                   if self.parameters.drift else np.zeros(len(param)))
            active=np.asarray(combined['t'])>start['t0']
            param=np.where(active,param,0.);drift=np.where(active,drift,0.)
            steps=np.column_stack([param,drift])[skip:]
            t=np.asarray(combined['t'])[skip:].copy()
            if not len(t):continue
            sums=ordered_sum(steps,self.route_sum[ref])
            self.route_sum[ref]=sums[-1].copy()
            self.routes[ref].append((t,sums[:,0],sums[:,1]))
            self.previous[ref]={k:np.asarray(v)[-1:].copy() for k,v in data.items()}
            mask=self.backend.gate_mask(ref,combined)[max(1,skip):]
            self.zeroed[ref]+=int(np.count_nonzero(~mask));self.visits[ref]+=len(mask)
            self.warnings.update(self.watch.update(ref,data))
            report=self.backend.headroom(ref,data['volts']);name=self.parameters.positions[ref]
            if report['clipped']:self.warnings.add(name+': ADC clipping/headroom; force may be incomplete')
            if report.get('outside_fitted_range') or report.get('above_vd_count') or report.get('voltage_extrapolation'):
                self.warnings.add(name+': voltage extrapolation')
            times.append(t);increments.append(steps)
        if not times:return
        order=np.argsort(np.concatenate(times),kind='stable');t=np.concatenate(times)[order]
        sums=ordered_sum(np.concatenate(increments)[order],self.group_sum)
        self.group_sum=sums[-1].copy();self.group.append((t,sums[:,0],sums[:,1]));self.count+=1
        if self.count%64==0:
            self.group=self._merge(self.group)
            self.routes={r:self._merge(parts) for r,parts in self.routes.items()}

    @staticmethod
    def _merge(parts):
        if len(parts)<64:return parts
        return parts[:-64]+[tuple(np.concatenate([part[k] for part in parts[-64:]]) for k in range(3))]

    @staticmethod
    def _joined(parts,limit=None):
        if not parts:return np.zeros(0),np.zeros(0),np.zeros(0)
        total=sum(len(p[0]) for p in parts);step=max(1,math.ceil(total/limit)) if limit else 1
        out=[[],[],[]];offset=0
        for part in parts:
            first=(-offset)%step
            for k in range(3):out[k].append(part[k][first::step])
            offset+=len(part[0])
        if limit and (total-1)%step:
            for k in range(3):out[k].append(parts[-1][k][-1:])
        return tuple(np.concatenate(v) for v in out)

    def frame(self,full=False):
        from .captest_replay import DisplayFrame
        t,qp,qd=self._joined(self.group,None if full else 6000)
        p=self.parameters;param=qp/p.d33;drift=qd/p.d33
        channels={};param_channels={};drift_channels={}
        for ref,parts in self.routes.items():
            if not parts:continue
            tt,rp,rd=self._joined(parts,None if full else 3000)
            rp,rd=rp/p.d33,rd/p.d33
            channels[ref]=(tt,rp-rd);param_channels[ref]=(tt,rp);drift_channels[ref]=(tt,rd)
        counts={'%d:%d'%r:dict(zeroed=self.zeroed[r],transitions=self.visits[r],
            zeroed_fraction=self.zeroed[r]/self.visits[r] if self.visits[r] else 0.) for r in p.models}
        return DisplayFrame(t,param-drift,channels,sorted(self.warnings),param,drift,
                            param_channels,drift_channels,counts)
