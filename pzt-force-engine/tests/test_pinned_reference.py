from pathlib import Path
import json
import numpy as np
from pzt_force_engine.pipeline import PiezoEnginePipeline
from pzt_force_engine.serialization import migrate_reference_config
from pzt_force_engine import ObservationBatch, RouteIdentity, create_engine


def test_pcb17_force_and_jerk_match_immutable_source_outputs():
    with np.load(Path(__file__).parent / "fixtures/pcb17_v1_reference.npz") as fixture:
        columns = ["PZT1_" + p for p in "BLCRT"]
        for mode in ("continuous", "manual"):
            config = migrate_reference_config(
                json.loads(str(fixture[mode + "_config"]))
            )
            result = PiezoEnginePipeline(columns, config).process(
                dict(zip(columns, fixture["counts"].T)),
                sample_rate_hz=2048,
                timestamps_s=fixture["times"],
            )
            for field in (
                "normal_force",
                "shear_force_lr",
                "shear_force_tb",
                "normal_jerk",
                "shear_jerk_lr",
                "shear_jerk_tb",
            ):
                np.testing.assert_array_equal(
                    getattr(result, field), fixture[mode + "_" + field]
                )


def test_public_batch_api_matches_the_pinned_force_and_jerk_outputs():
    with np.load(Path(__file__).parent / "fixtures/pcb17_v1_reference.npz") as fixture:
        routes = tuple(
            RouteIdentity("", 1, "PZT1", position, 1, index)
            for index, position in enumerate("BLCRT")
        )
        for mode in ("continuous", "manual"):
            config = migrate_reference_config(
                json.loads(str(fixture[mode + "_config"]))
            )
            result = create_engine(config).process(
                ObservationBatch(fixture["counts"], fixture["times"], routes)
            )
            for actual, expected in (
                ("normal_force_n", "normal_force"),
                ("shear_lr_n", "shear_force_lr"),
                ("shear_tb_n", "shear_force_tb"),
            ):
                np.testing.assert_array_equal(
                    getattr(result, actual)[29:, 0], fixture[mode + "_" + expected]
                )
            for actual, expected in (
                ("normal", "normal_jerk"),
                ("shear_lr", "shear_jerk_lr"),
                ("shear_tb", "shear_jerk_tb"),
            ):
                np.testing.assert_array_equal(
                    result.jerk[actual][29:, 0], fixture[mode + "_" + expected]
                )
