"""End-to-end validation of the remote (SSH + SLURM) run backend.

Part A exercises the transport directly (RemoteRunWorker) with the real
1gcm2run.mac that is known to work on the cluster, so it must pull real
result csvs back.

Part B drives the full RunManager remote dispatch with a minimal task to
prove the wiring reaches "completed" and downloads the run log.

Run from the validation folder with the project conda env:
    python validate_remote.py
"""

import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
# validation/20261220 -> project root (so `core` imports resolve).
sys.path.insert(0, os.path.dirname(os.path.dirname(BASE)))

from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtWidgets import QApplication

from core.project_model import RunTask
from core.remote_backend import RemoteRunWorker
from core.run_manager import RunManager
from core.solver_config import get_remote_config, set_remote_config

GDML = os.path.join(BASE, "input", "1gcm2.gdml")
MAC = os.path.join(BASE, "input", "1gcm2run.mac")
OUT = os.path.join(BASE, "output")

CFG = {
    "enabled": True,
    "host": "210.73.31.240",
    "port": 22,
    "user": "zhangbin2026",
    "key": os.path.expanduser("~/.ssh/id_ed25519"),
    "workdir": "/share/home/zhangbin2026/easy2rad/radsim_validation",
    "solver": "/share/home/zhangbin2026/easy2rad/rad4space/build/rad4space",
    "modules": "geant4/11.4.3",
}


def _wait(loop, seconds=600):
    QTimer.singleShot(seconds * 1000, loop.quit)
    loop.exec()


def part_a_transport():
    with open(MAC, encoding="utf-8") as f:
        mac_text = f.read()
    local_work = os.path.join(OUT, "transport")
    os.makedirs(local_work, exist_ok=True)

    loop = QEventLoop()
    box = {}

    def on_done(name, status, msg):
        box["status"], box["msg"] = status, msg
        loop.quit()

    worker = RemoteRunWorker("transport", get_remote_config(), GDML,
                             mac_text, local_work, 4)
    worker.finished.connect(on_done)
    worker.start()
    _wait(loop)
    print("PART A (transport):", box.get("status"), box.get("msg", ""))
    csvs = sorted(f for f in os.listdir(local_work) if f.endswith(".csv"))
    print("  pulled-back csvs:", csvs)
    return box.get("status") == "completed" and bool(csvs)


def part_b_runmanager():
    rm = RunManager(max_concurrent=1)
    rm.configure_solver(None, GDML, os.path.join(OUT, "runmanager"))
    task = RunTask(name="Run_remote_test")
    task.physics = {"physics_list": "FTFP_BERT"}
    task.calculate.n_threads = 4
    task.calculate.n_events = 1000
    rm.add_task(task)

    states = []
    rm.task_state.connect(lambda n, s: states.append((n, s)))

    loop = QEventLoop()
    rm.all_finished.connect(loop.quit)
    rm.start([task.name])
    _wait(loop)
    print("PART B (RunManager dispatch):", task.status, "run_log:", task.run_log)
    print("  observed task_state transitions:", states)
    return task.status == "completed"


def main():
    set_remote_config(CFG)
    app = QApplication(sys.argv)
    ok_a = part_a_transport()
    ok_b = part_b_runmanager()
    print("RESULT A:", ok_a, " RESULT B:", ok_b)
    sys.exit(0 if (ok_a and ok_b) else 1)


if __name__ == "__main__":
    main()
