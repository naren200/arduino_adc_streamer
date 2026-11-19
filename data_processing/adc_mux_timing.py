"""Board registry edge for the shared PCB timing implementation."""
from config.boards import get_board_registry
from pzt_force_engine.boards.pcb17.v1.timing import *
from pzt_force_engine.boards.pcb17.v1 import timing as _timing

def get_adc_mux_timing_calculator(mcu_id):
    mode = get_board_registry().resolve(mcu_id).mode()
    if mode.definition['adapters']['timing'] != 'mg24_mux':
        return None
    from config.boards.models import thaw
    profile = thaw(mode.definition['timing'])
    profile['adc_clk_hz_by_gain'] = {int(k): v for k, v in profile['adc_clk_hz_by_gain'].items()}
    return Mg24DualMuxTimingCalculator(profile=profile)


def calculate_adc_mux_timing_for_acquisition(mcu_id, config):
    return _timing.calculate_adc_mux_timing_for_acquisition(mcu_id, config,
                     calculator=get_adc_mux_timing_calculator(mcu_id))
