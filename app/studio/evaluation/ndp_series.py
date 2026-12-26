"""Recheck both NDP evaluation protocols on the same five training runs.

Run with the integrated distribution's Python and an existing, trusted NDP trial.
Only the container imports the authors' modules. No API or model calls are needed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import subprocess
from pathlib import Path
from types import SimpleNamespace

from app.reproduction import RunRequest
from app.studio import ndp, ndp_trial
from app.studio.jobs import now, save_json
from app.studio.provision.windows import docker_bin
from scripts import run_paper as cli

SEEDS = (0, 1, 2, 3, 4)
EPOCHS = 30

# Executed inside the existing offline, resource-limited sandbox. Retain the
# original histories. After each default evaluation, measure a second context
# on the same weights and put all RNG states back before training resumes.
MEASURE = r"""
import json, os, random, runpy, sys
from pathlib import Path
import numpy as np
import torch

seed=int(sys.argv[1])
random.seed(seed)
np.random.seed(seed)
torch.manual_seed(seed)
from models import training as train
original=train.TimeNeuralProcessTrainer.eval_epoch
split=train.cts
rows=[]
def capture(self,loader):
    points=[]
    def probe(x,y,count,extra,**opts):
        result=split(x,y,count,extra,**opts)
        cx=result[0][0,:,0]
        indices=[int(torch.argmin(torch.abs(x[0,:,0]-v)).item()) for v in cx]
        points.append(indices)
        return result
    before=(random.getstate(),np.random.get_state(),torch.get_rng_state())
    saved=self.use_y0
    train.cts=probe
    try:
        default=original(self,loader)
        after=(random.getstate(),np.random.get_state(),torch.get_rng_state())
        random.setstate(before[0])
        np.random.set_state(before[1])
        torch.set_rng_state(before[2])
        self.use_y0=False
        ten=original(self,loader,context_size=10)
        self.epoch_mse_history.pop()
        self.epoch_logp_history.pop()
        random.setstate(after[0])
        np.random.set_state(after[1])
        torch.set_rng_state(after[2])
    finally:
        self.use_y0=saved
        train.cts=split
    assert len(points)==2 and len(points[1])==10
    rows.append(dict(epoch=len(rows)+1,default=default[0],ten=ten[0],
                     default_indices=points[0],ten_indices=points[1]))
    print("paired",len(rows),default[0],ten[0],flush=True)
    return default
train.TimeNeuralProcessTrainer.eval_epoch=capture
sys.argv=["main.1d_regression","--model","ndp","--data","sine",
          "--exp_name","paper2run_seed_"+str(seed),"--epochs","30"]
runpy.run_module("main.1d_regression",run_name="__main__")
assert len(rows)==30
Path("results/paired.json").write_text(json.dumps(dict(seed=seed,epochs=rows),
    allow_nan=False),encoding="utf-8")
"""


def summary(numbers):
    if len(numbers) != len(SEEDS) or not all(
        math.isfinite(x) and x >= 0 for x in numbers
    ):
        raise ValueError("Incomplete or invalid series")
    mean = statistics.mean(numbers)
    return {
        "mean": mean,
        "sem": statistics.stdev(numbers) / math.sqrt(len(numbers)),
        "difference": mean - ndp.CASE.target,
        "relative": (mean - ndp.CASE.target) / ndp.CASE.target,
    }


def validate(root, run, seed):
    out = Path(run.output_dir).resolve()
    if (
        run.status != "success"
        or run.exit_code != 0
        or not out.is_relative_to(root.resolve())
    ):
        raise RuntimeError(run.error_summary or "Run failed")
    (paired,) = out.glob("*-paired.json")
    (mse,) = out.glob("*-test_mse_history.npy")
    values = ndp.values(mse, EPOCHS)
    result = json.loads(paired.read_text(encoding="utf-8"))
    rows = result["epochs"]
    if result["seed"] != seed or len(rows) != EPOCHS:
        raise ValueError("Unexpected seed or epoch count")
    for index, (v, row) in enumerate(zip(values, rows), 1):
        a, b = row["default_indices"], row["ten_indices"]
        if not (
            row["epoch"] == index
            and row["default"] == v
            and math.isfinite(row["ten"])
            and row["ten"] >= 0
            and 1 <= len(a) <= 10
            and a[0] == 0
            and len(b) == len(set(b)) == 10
            and all(isinstance(k, int) and 0 <= k < 100 for k in a + b)
        ):
            raise ValueError(f"Inconsistent data for seed {seed}, epoch {index}")
    return {
        "seed": seed,
        "seconds": run.duration_seconds,
        "paired": str(paired.relative_to(root)),
        "default_array": str(mse.relative_to(root)),
        **rows[-1],
    }


def execute(job_dir: Path, output: Path):
    job_dir = job_dir.resolve()
    state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    job = SimpleNamespace(state=state, directory=job_dir)
    repo = job_dir / "repositories" / state["folder"]
    if repo.resolve().parent != (job_dir / "repositories").resolve() or not state.get(
        "trial"
    ):
        raise ValueError("Expected an existing local NDP trial")
    if not state.get("ndp_check", {}).get("mse"):
        raise ValueError("Complete the single-epoch trial first")
    root = job_dir.parents[1] / "evaluation"
    ndp_trial.verify_inputs(job, root, repo)
    tag = cli._build_image_tag(job_dir.name)
    engine = docker_bin()
    if not engine or not hasattr(cli, "DockerSandboxRunner"):
        raise RuntimeError("Requires the integrated Docker runner")
    image = subprocess.check_output(
        [engine, "image", "inspect", tag, "--format", "{{.Id}}"], text=True, timeout=20
    ).strip()
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    meta = {
        "started": now(),
        "image": image,
        "tag": tag,
        "seeds": SEEDS,
        "epochs": EPOCHS,
        "paper": ndp.CASE.paper_url,
        "commit": ndp.CASE.commit,
        "job": job_dir.name,
        "protocol": "Original author training, extra paired evaluation with 10 uniform points",
        "instrumentation_sha256": hashlib.sha256(MEASURE.encode()).hexdigest(),
        "rows": [],
    }
    save_json(output / "manifest.json", meta)
    for seed in SEEDS:
        ndp_trial.verify_inputs(job, root, repo)
        directory = output / f"seed-{seed}"
        directory.mkdir()
        runner = cli.DockerSandboxRunner(
            workspace=directory,
            repository_path=repo,
            docker_bin=engine,
            allow_gpu=False,
        )
        print(f"{now()} seed={seed} started", flush=True)
        request = RunRequest(
            image_tag=tag,
            workdir="/work",
            writable_copy=True,
            command=["python", "-c", MEASURE, str(seed)],
            network_enabled=False,
            mounts=[
                {"host_path": str(repo), "container_path": "/work", "read_only": True}
            ],
            environment={"PYTHONHASHSEED": str(seed)},
            timeout_seconds=1800,
        )
        run = runner.run(request=request)
        save_json(directory / "result.json", run.model_dump(mode="json"))
        row = validate(output, run, seed)
        meta["rows"].append(row)
        save_json(output / "manifest.json", meta)
        print(
            f"{now()} seed={seed} default={row['default']} ten={row['ten']}", flush=True
        )
    meta["completed"] = now()
    for key in ("default", "ten"):
        meta[key] = summary([r[key] for r in meta["rows"]])
    save_json(output / "summary.json", meta)
    print(json.dumps({k: meta[k] for k in ("default", "ten")}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    execute(args.job_dir, args.output)
