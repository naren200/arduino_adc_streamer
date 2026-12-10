"""PZT force reconstruction defaults and unit constants the piezo engine needs.

Consumers import defaults, unit constants, and supported settings choices
directly from this module.
"""

PZT_FORCE_CAPACITANCE_UNITS = ("pF", "nF", "F")
PZT_FORCE_MUX_TIMING_MODES = ("Auto", "Manual", "Infer from total sample rate", "Continuous")

PZT_FORCE_DEFAULT_SETTINGS = {
    "enabled": False,
    # The center sensor can use a different capacitance from the four outer
    # sensors in each five-channel PZT package. Both defaults preserve the
    # previous single-value behavior.
    "center_capacitance_value": 150.0,
    "outer_capacitance_value": 150.0,
    # Retained only to read settings saved by releases with one Cpzt value.
    # New settings persist the center/outer values above.
    "capacitance_value": 150.0,
    "capacitance_unit": "pF",
    "rleak_ohm": 1_000_000.0,
    "d33_pc_per_n": 600.0,
    "noise_threshold_v": 0.01,
    # Shear Force / Normal Force run their own independent RC integrators
    # (see ForceStage in force_stage.py) on the COMBINED per-channel
    # force-RATE signal (see compute_pzt_force_rate_series), not on raw
    # volts -- unlike PZT Channel Force's raw-voltage-gated integrator, these
    # thresholds gate a force-rate quantity in newtons, so they are named
    # and unit-suffixed accordingly (renamed from the old *_v names; a
    # volt-tuned value cannot be mechanically converted into this quantity,
    # since the combined signal already mixes multiple channels' differing
    # capacitances through ShearDetector's nonlinear opposite-sign-pair
    # logic -- no single scalar conversion factor applies). PLACEHOLDER
    # STARTING VALUES, not derived: chosen to sit below the zero-band-min/
    # min-event-peak defaults below (a noise floor should gate quieter than
    # those), consistent with the ~2x gap the old volt-tuned defaults had
    # relative to their own zero-band-min. Requires real-capture calibration.
    "shear_force_noise_threshold_n": 0.005,
    "normal_force_noise_threshold_n": 0.005,
    "quiet_duration_s": 2.0,
    "noise_sigma_multiplier": 5.0,
    "mux_timing_mode": "auto",
    # No board-independent physical duration. Auto resolves capture timing;
    # Manual requires an explicitly supplied positive connected interval.
    "mux_connected_time_s": None,
    "mux_connected_time_source": "",
    "off_mux_leak_enabled": False,
    "off_mux_rleak_ohm": None,
    "channel_calibration": {},
    # Visualization-only default for new settings. Persisted user values keep
    # their existing value when loaded.
    "display_max_force_n": 0.25,
    # Rate at which accumulated sweeps are dispatched to the force worker.
    "force_refresh_rate_hz": 20,
    # Force-specific shear-arrow parameters (newtons, not the Jerk display's
    # volts). With the default 0.25 N color max and a ~5 mm package radius, a
    # full-scale shear draws a full-radius arrow.
    "force_arrow_gain_mm_per_n": 20.0,
    # Matches the existing display noise floor (force_alpha_floor_n default
    # 0.0025 N) so noise-level shear draws no arrow.
    "force_arrow_min_threshold_n": 0.0025,
    # Natural-reset event-machine tunables (PztForceChannelIntegrator).
    "force_zero_band_fraction": 0.1,
    "force_zero_band_min_n": 0.02,
    "shear_force_zero_band_min_n": 0.02,
    "normal_force_zero_band_min_n": 0.02,
    "force_zero_min_event_peak_n": 0.05,
    "shear_force_zero_min_event_peak_n": 0.05,
    "normal_force_zero_min_event_peak_n": 0.05,
    # At quiet-hold expiry, the residual must have declined to within this
    # fraction of the event's own peak before it is released/zeroed; a
    # residual still near peak is presumed a held press whose voltage has
    # merely decayed quiet, not a real release, and is left for the
    # stuck-force fail-safe below to eventually resolve.
    "quiet_hold_release_fraction": 0.5,
    "quiet_hold_clear_s": 0.15,
    # Stuck-force fail-safe (replaces reset_after_quiet_samples).
    "stuck_force_failsafe_enabled": True,
    "stuck_force_quiet_hold_s": 1.0,
    "stuck_force_decay_tau_s": 1.0,
}

# Analysis tab defaults, overriding the shared baseline above with values
# matched to this project's PZT5-array calibration runs. Kept separate from
# PZT_FORCE_DEFAULT_SETTINGS so Pressure Map (gui/signal_integration_panel.py)
# keeps its own independent defaults untouched.
ANALYSIS_PZT_FORCE_DEFAULT_SETTINGS = {
    **PZT_FORCE_DEFAULT_SETTINGS,
    "d33_pc_per_n": 120.0,
    "noise_threshold_v": 0.05,
    "shear_force_noise_threshold_n": 0.01,
    "normal_force_noise_threshold_n": 0.01,
    "quiet_duration_s": 0.5,
    "noise_sigma_multiplier": 8.0,
    "off_mux_leak_enabled": False,
    "off_mux_rleak_ohm": None,
    "stuck_force_quiet_hold_s": 0.5,
    "stuck_force_decay_tau_s": 0.5,
    "force_zero_band_min_n": 0.05,
    "shear_force_zero_band_min_n": 0.05,
    "normal_force_zero_band_min_n": 0.05,
}

PZT_FORCE_PIC_COULOMB_TO_COULOMB = 1e-12
PZT_FORCE_MAD_TO_SIGMA = 1.4826
PZT_FORCE_NOISE_PERCENTILE = 95.0


def pcb17_reference_v1(timing, **overrides):
    """Resolve the pinned PCB reference defaults into a frozen configuration."""
    from dataclasses import replace
    from .config import EngineConfig

    return replace(EngineConfig(timing=timing), **overrides)


def raw_calibration_v1(board_id, timing, *, board_backend_version="v1", **overrides):
    """Use every electrical increment with manual zero and explicit gaps."""
    from dataclasses import replace
    from .config import EngineConfig

    config = EngineConfig(
        timing=timing,
        board_id=board_id,
        board_backend_version=board_backend_version,
        event_policy="raw",
    )
    return replace(config, **overrides)


def window_sum_jerk_v1(timing, **overrides):
    """Resolve expanding-baseline/window-sum voltage proxy settings."""
    from dataclasses import replace
    from .config import EngineConfig

    return replace(
        EngineConfig(timing=timing, compute_force=False, jerk_profile="window_sum_v1"),
        **overrides,
    )
