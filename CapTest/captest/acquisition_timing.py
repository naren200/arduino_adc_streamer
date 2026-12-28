"""Independent acquisition timing snapshots; legacy Settings timing belongs to capacitance."""
import copy

DEFAULTS = dict(spi_clock_hz=20_000_000, gap_ns=200, first_clock_delay_ns=25, park_us=200)
CAPACITANCE = ('capacitance_auto', 'capacitance_manual')


def values(settings, name, *, park=False):
    fields = tuple(DEFAULTS) if park else tuple(k for k in DEFAULTS if k != 'park_us')
    saved = settings.acquisition_timing.get(name, {})
    return {k: int(saved.get(k, getattr(settings, k) if name in CAPACITANCE else DEFAULTS[k])) for k in fields}


def snapshot(settings, name):
    result = copy.deepcopy(settings)
    if settings.board_id == 'TestBoard_7953':
        for key, value in values(settings, name, park=name in (*CAPACITANCE, 'offstate_auto', 'offstate_manual')).items():
            setattr(result, key, value)
    return result
