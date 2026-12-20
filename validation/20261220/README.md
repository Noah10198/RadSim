# Validation 2026-12-20 — Remote (SSH + SLURM) solver execution

Verifies the new remote run path: instead of launching `rad4space.exe` locally
with `QProcess`, RadSim uploads the GDML + `run.mac`, submits an `sbatch` job to
the cluster, polls its state, and pulls the results back to the local task
folder.

## What was tested

Two levels, driven by `validate_remote.py` against cluster `210.73.31.240`
(user `zhangbin2026`, key `~/.ssh/id_ed25519`, `module load geant4/11.4.3`):

| Part | Scope | Result |
|---|---|---|
| A | `RemoteRunWorker` transport with the real `1gcm2run.mac` | `completed`, 6 csvs pulled back |
| B | `RunManager` remote dispatch (full wiring) | `completed`, run.log downloaded |

Part A pulled back every expected result file: `out_Box_q1.csv`,
`out_Central_Si_Detector_vol.csv`, `out_Shielding_Shell_vol.csv`,
`rad4space_h1_Central_Si_Detector_vol_q1.csv`,
`rad4space_h1_Shielding_Shell_vol_q1.csv`, `Traj.csv`, plus `run.log`,
`run.mac`, `submit.slurm`, `G4History.macro`.

`result_spectrum.png` plots the pulled-back `rad4space_h1_Central_Si_Detector_vol_q1.csv`
to prove the remote run produced real, plottable data.

## How to run

```bash
cd RadSim
python validation/20261220/validate_remote.py   # with the project conda env
python validation/20261220/make_figure.py
```

## Queued-state visibility

Remote tasks start as `queued` (submitting / waiting for SLURM resources) and
flip to `running` only once the cluster job actually runs. `RemoteRunWorker`
emits `state_changed` on each `squeue` poll; `RunManager` maps `PENDING` ->
`queued` and `RUNNING` -> `running` through the new `task_state` signal, which
the main window renders in the task monitor / project tree. Verified both the
signal wiring (`observed task_state transitions: [('Run_remote_test', 'queued')]`)
and the mapping (`PENDING`->queued, `RUNNING`->running) with a direct check.

## Bug fixed: re-run race (`Access is denied` on slurm log rename)

Re-submitting the same task left stale `slurm-<jobid>.out` files in the remote
workdir (it was only `mkdir -p`-ed, never wiped), so `scp -r` pulled several of
them back and the rename loop tried to `os.replace` every one onto `run.log`,
hitting a locked destination and failing with `[WinError 5] Access is denied`.

Fixes in `core/remote_backend.py`:
- `_upload` now does `rm -rf <workdir> && mkdir -p <workdir>` (one slurm log per run);
- `_download` renames only THIS job's `slurm-<jobid>.out`;
- `_replace_robust` clears read-only, retries, then falls back to copy+unlink.

Verified by re-running the same task name 3x: all `completed`, no errors, no
leftover `slurm-*.out`, and the remote dir holds a single `slurm-20005.out`.

## Bug fixed during validation

`submit.slurm` was written with Windows text-mode `\r\n` line endings, which
SLURM rejects (`Batch script contains DOS line breaks`). The backend now writes
`run.mac` and `submit.slurm` with `newline="\n"`. The ssh/scp helpers also pass
`-o LogLevel=ERROR` so the "post-quantum key exchange" warning no longer pollutes
error text.
