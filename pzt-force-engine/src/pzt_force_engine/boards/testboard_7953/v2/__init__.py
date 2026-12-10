"""TestBoard_7953 V2 voltage prediction and explicit charge-equivalent force APIs.

Selected directly (``from pzt_force_engine.boards.testboard_7953 import v2``); it is not
registered as a force stage and existing force profiles never route to it. ``VoltageRouteModel``
is the explicit single-route API: it predicts voltages and rejects force requests.
"""

from __future__ import annotations

from .forward import (DEFAULT_R_L_OHM, DEFAULT_V_CD_REF_V, MODEL_REVISION, SUPPORTED_MODEL_REVISIONS,
                      ElectricalParams, ModelError, decay_factor,
                      log_decay, predict_next, predict_recursive, sensitivity_report)
from .force import (FORCE_MODEL_REVISION, RouteForceModel, force_gain, charge_factor,
                    retained_fraction, residual, charge_increment, leak_approx_ratio,
                    accumulate, window_charge_sd)
from .sensor_params import (FORMAT as PARAMS_FORMAT, V2RouteParams, V2SensorParams, load_v2_params,
                            parse_v2_params, save_v2_params)
from .switch_delay import (SWITCH_DELAY_REVISION, LpspiClock, SoftwareLaunch, SwitchDelayEstimate,
                           estimate as estimate_switch_delay)
from .timing import (SWITCH_EDGE_CONVENTION, TIMING_REVISION, SclkTiming, TimingError, intervals,
                     intervals_checked)

BOARD_BACKEND_VERSION = "v2"
SUPPORTS_FORCE = False


class VoltageRouteModel:
    """Voltage prediction for one physical route (no package, no force)."""

    supports_force = SUPPORTS_FORCE

    def __init__(self, params: ElectricalParams, route: str = ""):
        if not isinstance(params, ElectricalParams):
            raise ModelError("VoltageRouteModel needs validated ElectricalParams")
        self.params = params
        self.route = route

    @classmethod
    def from_route_params(cls, route: V2RouteParams) -> "VoltageRouteModel":
        return cls(route.electrical, route.route)

    def predict_next(self, v_t, t_l, t_m, v_inf):
        return predict_next(self.params, v_t, t_l, t_m, v_inf)

    def predict_recursive(self, v0, t_l, t_m, v_inf):
        return predict_recursive(self.params, v0, t_l, t_m, v_inf)

    def decay_factor(self, t_l, t_m, v_t=None):
        return decay_factor(self.params, t_l, t_m, v_t)

    def force(self, *_args, **_kwargs):
        raise NotImplementedError("the TestBoard_7953 v2 backend predicts voltages only; "
                                  "force requests are not supported")


__all__ = [
    "FORCE_MODEL_REVISION", "RouteForceModel", "force_gain", "charge_factor", "retained_fraction",
    "residual", "charge_increment", "leak_approx_ratio", "accumulate", "window_charge_sd",
    "BOARD_BACKEND_VERSION", "DEFAULT_R_L_OHM", "DEFAULT_V_CD_REF_V", "MODEL_REVISION",
    "SUPPORTED_MODEL_REVISIONS", "PARAMS_FORMAT", "SUPPORTS_FORCE",
    "SWITCH_DELAY_REVISION", "SWITCH_EDGE_CONVENTION", "TIMING_REVISION", "LpspiClock",
    "SoftwareLaunch", "SwitchDelayEstimate", "estimate_switch_delay", "ElectricalParams", "ModelError", "SclkTiming",
    "TimingError", "V2RouteParams", "V2SensorParams", "VoltageRouteModel", "decay_factor", "intervals",
    "intervals_checked", "load_v2_params", "log_decay", "parse_v2_params", "predict_next",
    "predict_recursive", "save_v2_params", "sensitivity_report",
]
