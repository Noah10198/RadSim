"""
remote_backend - run the solver on a remote cluster via ssh + SLURM.

The local path in RunManager launches rad4space.exe through QProcess. For a
remote run the same per-task contract is honoured - a single run.mac carries
the whole configuration - but the work happens on the cluster:

    1. upload the GDML + run.mac + a generated sbatch script;
    2. submit with `sbatch` and capture the job id;
    3. poll `squeue`/`sacct` until the job leaves the queue;
    4. pull the result csvs + run log back to the local task directory.

Everything runs inside a QThread so the GUI stays non-blocking. The blocking
ssh/scp/sbatch calls are plain subprocess invocations of the system OpenSSH
client; the user's key is already set up for passwordless login.
"""

import os
import re
import shutil
import stat
import subprocess
import time

from PyQt6.QtCore import QThread, pyqtSignal


def _safe_name(name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.\-]", "_", name) or "task"
    return safe


def _target(cfg: dict) -> str:
    return f"{cfg['user']}@{cfg['host']}"


def _ssh_base(cfg: dict) -> list:
    cmd = ["ssh", "-o", "BatchMode=yes",
           "-o", "StrictHostKeyChecking=accept-new",
           "-o", "LogLevel=ERROR",
           "-o", "ConnectTimeout=15"]
    if cfg.get("key"):
        cmd += ["-i", cfg["key"]]
    if cfg.get("port"):
        cmd += ["-p", str(cfg["port"])]
    return cmd


def _scp_base(cfg: dict) -> list:
    cmd = ["scp", "-q", "-o", "BatchMode=yes",
           "-o", "StrictHostKeyChecking=accept-new",
           "-o", "LogLevel=ERROR",
           "-o", "ConnectTimeout=15"]
    if cfg.get("key"):
        cmd += ["-i", cfg["key"]]
    if cfg.get("port"):
        cmd += ["-P", str(cfg["port"])]
    return cmd


def _run(cmd: list, timeout: int = 120) -> "tuple[int, str, str]":
    """Run a command and return (returncode, stdout, stderr)."""
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def ssh_exec(cfg: dict, remote_cmd: str, timeout: int = 120) -> "tuple[int, str, str]":
    """Execute one shell command on the remote host."""
    return _run(_ssh_base(cfg) + [_target(cfg), remote_cmd], timeout)


def scp_up(cfg: dict, local: str, remote_dir: str) -> int:
    """Copy a local file into a remote directory (which must already exist)."""
    dst = f"{_target(cfg)}:{remote_dir}/"
    rc, _, err = _run(_scp_base(cfg) + [local, dst])
    return rc


def scp_down(cfg: dict, remote_dir: str, local_dir: str) -> int:
    """Copy the remote directory's contents into a local directory."""
    src = f"{_target(cfg)}:{remote_dir}/."
    rc, _, err = _run(_scp_base(cfg) + ["-r", src, local_dir])
    return rc


def cancel_job(cfg: dict, job_id: str) -> None:
    """Best-effort scancel of a running/queued job (caller is on the GUI thread)."""
    try:
        _run(_ssh_base(cfg) + [_target(cfg), f"scancel {job_id}"], timeout=30)
    except Exception:
        pass


class RemoteRunWorker(QThread):
    """Run one task on the cluster and pull its results back.

    Emits job_submitted(name, job_id) once sbatch accepts the job (so the
    caller can scancel it later), then finished(name, status, message) with
    status in {"completed", "failed", "stopped"}.
    """

    job_submitted = pyqtSignal(str, str)          # name, job id
    state_changed = pyqtSignal(str)               # raw SLURM state (PENDING/RUNNING/...)
    finished = pyqtSignal(str, str, str)          # name, status, message

    POLL_SECONDS = 5

    def __init__(self, name: str, cfg: dict, gdml_path: str, mac_text: str,
                 local_work: str, n_threads: int, parent=None):
        super().__init__(parent)
        self._name = name
        self._cfg = cfg
        self._gdml_path = gdml_path
        self._mac_text = mac_text
        self._local_work = local_work
        self._n_threads = max(1, n_threads or 1)
        self._job_id: str = ""
        self._cancel = False
        self._remote_work = (cfg["workdir"].rstrip("/") + "/" + _safe_name(name))

    # ---- public ----
    def cancel(self) -> None:
        self._cancel = True

    # ---- QThread body ----
    def run(self) -> None:
        try:
            self._prepare_local()
            self._upload()
            if self._cancel:
                self._emit_finished("stopped", "")
                return
            self._submit()
            self._poll()
        except Exception as e:  # noqa: BLE001 - report any failure up to the UI
            self._write_error_log(f"Remote run failed: {e}\n")
            self._emit_finished("failed", str(e))

    # ---- steps ----
    def _prepare_local(self) -> None:
        os.makedirs(self._local_work, exist_ok=True)
        # newline="" -> LF only: SLURM rejects DOS \r\n line endings and
        # Geant4's macro parser prefers them too.
        with open(os.path.join(self._local_work, "run.mac"), "w",
                  encoding="utf-8", newline="\n") as f:
            f.write(self._mac_text)
        with open(os.path.join(self._local_work, "submit.slurm"), "w",
                  encoding="utf-8", newline="\n") as f:
            f.write(self._slurm_script())

    def _slurm_script(self) -> str:
        mod_lines = ""
        for mod in str(self._cfg.get("modules", "")).split():
            mod_lines += f"module load {mod}\n"
        return (
            "#!/bin/bash -l\n"
            f"#SBATCH --job-name={_safe_name(self._name)}\n"
            f"#SBATCH --cpus-per-task={self._n_threads}\n"
            f"#SBATCH --output={self._remote_work}/slurm-%j.out\n"
            f"{mod_lines}"
            f"cd {self._remote_work}\n"
            f"{self._cfg['solver']} run.mac\n"
        )

    def _upload(self) -> None:
        # wipe the remote dir first: a re-run of the same task name must not
        # leave stale slurm-*.out / csvs that would pile up and get re-pulled.
        rc, _, err = ssh_exec(
            self._cfg, f"rm -rf {self._remote_work} && mkdir -p {self._remote_work}")
        if rc != 0:
            raise RuntimeError(f"mkdir remote workdir failed: {err.strip()}")
        if scp_up(self._cfg, self._gdml_path, self._remote_work) != 0:
            raise RuntimeError("scp GDML failed")
        if scp_up(self._cfg, os.path.join(self._local_work, "run.mac"),
                  self._remote_work) != 0:
            raise RuntimeError("scp run.mac failed")
        if scp_up(self._cfg, os.path.join(self._local_work, "submit.slurm"),
                  self._remote_work) != 0:
            raise RuntimeError("scp submit.slurm failed")

    def _submit(self) -> None:
        rc, out, err = ssh_exec(
            self._cfg, f"cd {self._remote_work} && sbatch submit.slurm")
        if rc != 0:
            raise RuntimeError(f"sbatch failed: {err.strip()}")
        m = re.search(r"Submitted batch job (\d+)", out)
        if not m:
            raise RuntimeError(f"cannot parse job id from sbatch: {out.strip()}")
        self._job_id = m.group(1)
        self.job_submitted.emit(self._name, self._job_id)

    def _poll(self) -> None:
        last_state = ""
        while True:
            if self._cancel:
                self._stop_job()
                self._emit_finished("stopped", "")
                return
            state = self._queue_state()
            if state == "":
                # left the queue: read the final accounting state
                status = self._final_status()
                if status == "completed":
                    self._download()
                    self._emit_finished("completed", "")
                else:
                    # Pull the remote workdir even on failure so the SLURM
                    # output (slurm-<jobid>.out) becomes run.log and the GUI
                    # can show why the job failed.
                    try:
                        self._download()
                    except Exception as exc:  # noqa: BLE001
                        self._write_error_log(
                            f"Remote job failed: {status}\n"
                            f"Could not retrieve remote log: {exc}\n")
                    if not os.path.isfile(os.path.join(self._local_work,
                                                       "run.log")):
                        self._write_error_log(
                            f"Remote job failed: {status}\n"
                            f"No slurm-{self._job_id}.out was returned from "
                            f"the remote work directory.\n")
                    self._emit_finished("failed", status)
                return
            if state != last_state:
                last_state = state
                self.state_changed.emit(state)
            self.msleep(self.POLL_SECONDS * 1000)

    def _queue_state(self) -> str:
        rc, out, _ = ssh_exec(self._cfg,
                              f"squeue -h -j {self._job_id} -o %T",
                              timeout=30)
        return out.strip() if rc == 0 else ""

    def _stop_job(self) -> None:
        if not self._job_id:
            return
        try:
            _run(_ssh_base(self._cfg) +
                 [_target(self._cfg), f"scancel {self._job_id}"], timeout=30)
        except Exception:
            pass

    def _final_status(self) -> str:
        rc, out, _ = ssh_exec(
            self._cfg,
            f"sacct -j {self._job_id} -n --format=State,ExitCode "
            f"--allocations", timeout=30)
        if rc != 0 or not out.strip():
            return "unknown"
        line = out.strip().splitlines()[0].split()
        state = line[0] if line else ""
        code = line[1].split(":")[0] if len(line) > 1 else ""
        if state == "COMPLETED" and code == "0":
            return "completed"
        return f"{state} (exit {code})"

    def _download(self) -> None:
        if scp_down(self._cfg, self._remote_work, self._local_work) != 0:
            raise RuntimeError("scp results back failed")
        # surface THIS job's SLURM log as run.log so the result tree's "run
        # log" node works exactly like a local run. Rename only our own file -
        # renaming every slurm-*.out in the dir raced when several runs of the
        # same task overlapped and hit a locked run.log.
        src = os.path.join(self._local_work, f"slurm-{self._job_id}.out")
        if not os.path.isfile(src):
            cands = [f for f in os.listdir(self._local_work)
                     if f.startswith("slurm-") and f.endswith(".out")]
            src = os.path.join(self._local_work, cands[0]) if cands else ""
        if src:
            self._replace_robust(src, os.path.join(self._local_work, "run.log"))

    def _write_error_log(self, text: str) -> None:
        """Ensure a local run.log exists for failures before the SLURM log."""
        try:
            os.makedirs(self._local_work, exist_ok=True)
            with open(os.path.join(self._local_work, "run.log"), "w",
                      encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        except OSError:
            pass

    @staticmethod
    def _replace_robust(src: str, dst: str) -> None:
        # Windows can transiently lock / flag the destination (antivirus, a
        # lingering handle, read-only from scp). Clear read-only, retry, then
        # fall back to a plain copy + unlink.
        for attempt in range(5):
            try:
                if os.path.exists(dst):
                    try:
                        os.chmod(dst, stat.S_IWRITE)
                    except OSError:
                        pass
                os.replace(src, dst)
                return
            except PermissionError:
                time.sleep(0.2 * (attempt + 1))
        with open(src, "rb") as fs, open(dst, "wb") as fd:
            fd.write(fs.read())
        os.remove(src)

    def _emit_finished(self, status: str, msg: str) -> None:
        self.finished.emit(self._name, status, msg)
