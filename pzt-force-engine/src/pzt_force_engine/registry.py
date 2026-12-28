"""Explicit identities and versions; unknown boards never become PCB1.7."""

from dataclasses import dataclass
from importlib.resources import files

from .boards.base import BackendError


@dataclass(frozen=True)
class BackendSpec:
    board_id: str
    version: str
    adc_denominator: int
    absolute_voltage: bool
    stage_factory: object = None

    def create_stage(self, config, calibration=None):
        if self.stage_factory is None:
            raise BackendError(
                f"no electrical implementation for {self.board_id}/{self.version}"
            )
        return self.stage_factory(config, calibration)


def _pcb_stage(config, calibration):
    from .boards.pcb17.v1.delta_force import ElectricalStage

    return ElectricalStage(config)


def _testboard_stage(config, calibration):
    from .boards.testboard_7953.v1.backend import ElectricalStage

    return ElectricalStage(config, calibration)


_BACKENDS = {
    ("pcb17", "v1"): BackendSpec("pcb17", "v1", 4095, False, _pcb_stage),
    ("testboard_7953", "v1"): BackendSpec(
        "testboard_7953", "v1", 4096, True, _testboard_stage
    ),
}
_ALIASES = {
    "pcb17": "pcb17",
    "PCB1.7_SPI": "pcb17",
    "Array_PZT_PZR1.7": "pcb17",
    "testboard_7953": "testboard_7953",
    "TestBoard_7953": "testboard_7953",
    "PCB_TestBoard_7953": "testboard_7953",
}


def register_backend(backend):
    key = (backend.board_id, backend.version)
    if key in _BACKENDS:
        raise BackendError(f"backend already registered: {key}")
    _BACKENDS[key] = backend
    _ALIASES.setdefault(backend.board_id, backend.board_id)


def resolve_backend(board_id, version):
    identity = _ALIASES.get(board_id)
    try:
        return _BACKENDS[identity, version]
    except KeyError:
        raise BackendError(
            f"unsupported PZT board/backend: {board_id}/{version}"
        ) from None


def board_settings_directory(board_id, version):
    """Return the packaged settings directory for a registered backend."""
    backend = resolve_backend(board_id, version)
    return (
        files("pzt_force_engine.boards")
        .joinpath(backend.board_id)
        .joinpath(backend.version)
        .joinpath("settings")
    )
