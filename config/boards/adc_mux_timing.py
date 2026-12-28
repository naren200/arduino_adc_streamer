"""Select board timing profiles for the shared MG24 MUX timing calculator."""
from .registry import get_board_registry
from .models import thaw
from pzt_force_engine.boards.pcb17.v1.timing import Mg24DualMuxTimingCalculator
from pzt_force_engine.boards.pcb17.v1 import timing as _timing

def get_adc_mux_timing_calculator(mcu_id):
    mode = get_board_registry().resolve(mcu_id).mode()
    if mode.definition['adapters']['timing'] != 'mg24_mux':
        return None
    profile = thaw(mode.definition['timing'])
    profile['adc_clk_hz_by_gain'] = {int(k): v for k, v in profile['adc_clk_hz_by_gain'].items()}
    return Mg24DualMuxTimingCalculator(profile=profile)


def calculate_adc_mux_timing_for_acquisition(mcu_id, config):
    return _timing.calculate_adc_mux_timing_for_acquisition(mcu_id, config,
                     calculator=get_adc_mux_timing_calculator(mcu_id))
