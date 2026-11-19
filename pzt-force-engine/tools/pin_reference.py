"""Regenerate fixtures from the pinned git tree, never from the current engine.

Run from the repository root: python pzt-force-engine/tools/pin_reference.py
The isolated child interpreter imports only the extracted numerical reference.
"""

from pathlib import Path
import subprocess
import sys
import tempfile

COMMIT = "d5c45abe4d2cd10ae46940e95607efc6bcce43ee"
MODULES = (
    "config force_settings force_integrator force_stage median baseline streaming batch "
    "shear_detector normal_force_calculator shear_constants channel_names pipeline"
).split()


def main():
    repo = Path(__file__).resolve().parents[2]
    output = repo / "pzt-force-engine/tests/fixtures/pcb17_v1_reference.npz"
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pzt-reference-") as directory:
        base = Path(directory) / "core/piezo_engine"
        base.mkdir(parents=True)
        (base.parent / "__init__.py").touch()
        (base / "__init__.py").touch()
        for module in MODULES:
            source = subprocess.check_output(
                ["git", "show", f"{COMMIT}:core/piezo_engine/{module}.py"], cwd=repo
            )
            (base / (module + ".py")).write_bytes(source)
        script = """
import json, sys
import numpy as np
from core.piezo_engine.pipeline import PiezoEnginePipeline
from core.piezo_engine.config import EngineConfig, TimingPolicy
rng = np.random.default_rng(7953)
counts = 2048.+rng.integers(-3,4,(5000,5))
for start,amplitude in [(50,[90,-100,150,100,-90]),(500,[-90,100,-150,-100,90]),(1700,[0,100,75,80,0])]:
    counts[start:start+400] += np.exp(-np.arange(400)[:,None]/70)*np.array(amplitude)[None,:]
counts = np.round(counts)
columns = ["PZT1_"+p for p in "BLCRT"]
times = np.arange(len(counts))/2048
results = dict(counts=counts,times=times)
for mode in ("continuous","manual"):
    config = EngineConfig(timing=TimingPolicy(mode,None if mode=="continuous" else 20e-6))
    result = PiezoEnginePipeline(columns,config).process(dict(zip(columns,counts.T)),sample_rate_hz=2048,timestamps_s=times)
    results[mode+"_config"] = json.dumps(config.to_dict(),sort_keys=True)
    for field in ("normal_force","shear_force_lr","shear_force_tb","normal_jerk","shear_jerk_lr","shear_jerk_tb"):
        results[mode+"_"+field] = getattr(result,field)
np.savez_compressed(sys.argv[1],**results)
"""
        subprocess.run(
            [sys.executable, "-c", script, str(output)], cwd=directory, check=True
        )
    print(f"Pinned {COMMIT}: {output}")


if __name__ == "__main__":
    main()
