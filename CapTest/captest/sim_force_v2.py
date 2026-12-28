"""Independent physical ODE for opt-in V2 continuous force simulation."""
import numpy as np


def step(scan,conn,rel):
    dev,cfg=scan.dev,scan.dev.config
    delta=dev.v2.true_delta_mux_s()
    physical_conn=conn+delta
    tl=np.maximum(physical_conn-scan.t_last,0.)
    tm=rel-physical_conn
    if np.any(tm<=0):raise ValueError('simulated V2 connected interval is not positive')
    force=np.array([scan.force(float(t)) for t in rel])
    elapsed=rel-scan.t_last
    rate=np.divide(force-scan.v2_force_previous,elapsed,out=np.zeros(len(rel)),where=elapsed>0)
    injected=scan.d33_true*scan.v2_w*rate
    c_d=scan.c_d*(1+cfg.v2_capture_k_cd_per_v*(cfg.v2_capture_v_cd_ref_v-scan.v_s))
    if np.any(c_d<=0):raise ValueError('simulator C_d(V) must be positive')
    total=scan.c_s+c_d
    rl=cfg.v2_r_l_ohm
    rm=np.array([dev.r_actual['%d:%d'%r] for r in scan.cfg['routes']])
    reff=1/(1/rm+1/rl)
    el=np.exp(-tl/(rl*scan.c_s))
    floating=cfg.off_target_v+(scan.v_s-cfg.off_target_v)*el+injected*rl*(-np.expm1(-tl/(rl*scan.c_s)))
    gamma=scan.c_s/total
    node=gamma*floating+(1-gamma)*dev._v_d()+cfg.v2_injection_v
    equilibrium=(cfg.vmid*rl+cfg.off_target_v*rm)/(rl+rm)
    em=np.exp(-tm/(reff*total))
    volts=equilibrium+(node-equilibrium)*em+injected*reff*(-np.expm1(-tm/(reff*total)))
    scan.v2_force_previous=force
    return volts,delta
