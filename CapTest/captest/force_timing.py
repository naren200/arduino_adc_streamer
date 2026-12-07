"""V2 capture timing: measured capv2 software terms plus an explicit assumption."""
import copy
import numpy as np
from pzt_force_engine.boards.testboard_7953.v2 import switch_delay
from pzt_force_engine.boards.testboard_7953.v2.timing import TIMING_REVISION
from pzt_force_engine.boards.testboard_7953.v2.force import MAX_LEAK_RATIO, leak_approx_ratio
from . import protocol
from .capture import CaptureError

CAPTURE_PATH_SD_S = 50e-9
TIMING_POST_CALIBRATION_LIMIT = .005


class V2CaptureTiming:
    def __init__(self, scan, per_adc):
        self.scan, self.per_adc = scan, copy.deepcopy(per_adc)
        self.block = dict(timing_revision=TIMING_REVISION,
            switch_delay_revision=switch_delay.SWITCH_DELAY_REVISION,timing_equivalence='assumed',
            sigma_cap_s=CAPTURE_PATH_SD_S,per_adc=self.per_adc,
            post_calibration_error_limit=TIMING_POST_CALIBRATION_LIMIT,
            legacy_delta_s=protocol.mux_select_delay_s(scan.first_clock_delay_ns,scan.spi_clock_hz),
            interval_provenance=dict(t_m='ts_rel_s - ts_conn_s - delta_v2_s',
                                    t_l='ts_conn_s + delta_v2_s - previous_ts_rel_s'),
            maximum_leak_ratio=MAX_LEAK_RATIO,leak_ratios={})

    @classmethod
    def measure(cls, client, scan, refs):
        if not client.set_spi_clock(scan.spi_clock_hz):
            raise CaptureError('could not set the V2 force SPI clock')
        per_adc={}
        for adc in sorted({r[0] for r in refs}):
            reply=client.v2_timing(adc)
            if not reply:
                raise CaptureError('V2 force requires capv2timing: flash firmware 1.12.0 or newer')
            clock=switch_delay.clock_from_reply(reply)
            estimate=switch_delay.estimate(clock,switch_delay.launch_from_reply(reply))
            if not np.isclose(clock.spi_hz,protocol.actual_spi_hz(scan.spi_clock_hz),rtol=1e-12,atol=0):
                raise CaptureError('V2 timing CCR SPI clock differs from the force scan')
            per_adc[str(adc)]=dict(delta_v2_s=estimate.delta_mux_s,sigma_sd_s=estimate.uncertainty_s,
                sigma_delta_s=float(np.hypot(estimate.uncertainty_s,CAPTURE_PATH_SD_S)),
                sigma_cap_s=CAPTURE_PATH_SD_S,timing_equivalence='assumed',ccr=reply['ccr'],
                estimate=estimate.as_dict(),reply=reply,
                unverified=[*estimate.unverified,dict(name='capture_path_equivalence',status='assumed',
                    detail='capture timestamp-to-CS relation assumed equal to capv2; not characterised',
                    sd_s=CAPTURE_PATH_SD_S)])
        return cls(scan,per_adc)

    def apply(self, samples, *, strict=True):
        result={}
        for ref,data in samples.items():
            if not all(k in data for k in ('ts_conn_s','ts_rel_s','previous_ts_rel_s')):
                raise CaptureError('V2 force requires raw connection and release timestamps')
            delta=self.per_adc[str(ref[0])]['delta_v2_s']
            d=dict(data)
            d['t_m']=np.asarray(data['ts_rel_s'])-np.asarray(data['ts_conn_s'])-delta
            d['t_l']=np.asarray(data['ts_conn_s'])+delta-np.asarray(data['previous_ts_rel_s'])
            if strict and (np.any(~np.isfinite(d['t_m'])) or np.any(d['t_m']<=0)):
                raise CaptureError('V2 capture connected time must be positive')
            result[ref]=d
        return result

    def validate(self, models, samples):
        warnings=[]
        for ref,data in samples.items():
            model=models[ref]; tl=np.asarray(data['t_l']); tm=np.asarray(data['t_m'])
            finite=np.isfinite(tl)
            x=leak_approx_ratio(model.params,tl[finite])
            maximum=float(np.max(x)) if len(x) else 0.
            self.block['leak_ratios']['%d:%d'%ref]=max(maximum,self.block['leak_ratios'].get('%d:%d'%ref,0.))
            if maximum>MAX_LEAK_RATIO:
                overhead=float(np.max(tl[finite]))-self.scan.lag_us*1e-6
                supported=max(0.,(MAX_LEAK_RATIO*model.params.r_l_ohm*model.params.c_pz_f-overhead)*1e6)
                raise CaptureError('V2 leak approximation x %.4g exceeds %.3g on %d:%d; supported lag <= %.1f us' %
                    (maximum,MAX_LEAK_RATIO,*ref,supported))
            for label,values,bounds in (('T_l',tl[finite],model.t_l_range_s),('T_m',tm,model.t_m_range_s)):
                if bounds and np.any((values<bounds[0])|(values>bounds[1])):
                    warnings.append('%d:%d timing extrapolation: %s outside fitted range'%(*ref,label))
        return warnings
