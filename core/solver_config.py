"""
solver_config - path of the rad4space solver executable.

The solver is a Geant4 batch executable invoked per task as
    <solver> <task.mac> [threads]
A user override is persisted with QSettings; when absent a well-known path
under the repository's solver/ folder is used as the default candidate.
"""

import os
from typing import cast

from PyQt6.QtCore import QSettings

APP_ORG = "RadSim"
APP_NAME = "RadSim"
KEY_EXECUTABLE = "solver/executable"
KEY_QT_BIN = "solver/qt_bin_dir"
KEY_RESULTS_ROOT = "solver/results_root"
KEY_REMOTE_ENABLED = "solver/remote_enabled"
KEY_REMOTE_HOST = "solver/remote_host"
KEY_REMOTE_PORT = "solver/remote_port"
KEY_REMOTE_USER = "solver/remote_user"
KEY_REMOTE_KEY = "solver/remote_key"
KEY_REMOTE_WORKDIR = "solver/remote_workdir"
KEY_REMOTE_SOLVER = "solver/remote_solver"
KEY_REMOTE_MODULES = "solver/remote_modules"

# Well-known Qt bin directories on this dev machine, used only as a fallback
# probe. A real deployment points the setting at the Qt that the solver was
# built against (or copies the solver's DLLs next to its executable instead).
DEFAULT_QT_BIN_DIRS = [
    r"D:\Application\Qt6.11\6.11.1\msvc2022_64\bin",
]


def _repo_root() -> str:
    # core/ -> RadSim project root
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def default_solver_path() -> str:
    """Return the first existing candidate for the rad4space executable
    (platform aware), or an empty string if none is found."""
    root = _repo_root()
    exe = "rad4space.exe" if os.name == "nt" else "rad4space"
    candidates = [
        os.path.join(root, "solver", "rad4space", "build", "Release", exe),
        os.path.join(root, "solver", "rad4space", "build", exe),
        os.path.join(root, "solver", "rad4space", exe),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    return candidates[0]


def get_solver_path() -> str:
    """Return the configured solver path (user override if set, otherwise the
    default candidate)."""
    settings = QSettings(APP_ORG, APP_NAME)
    saved = cast(str, settings.value(KEY_EXECUTABLE, ""))
    if saved:
        return saved
    return default_solver_path()


def default_results_root() -> str:
    """Conventional output root for every task run: solver/runs (a sibling of
    the solver sources). Each task's output lands in <root>/<task>/."""
    return os.path.join(_repo_root(), "solver", "runs")


def set_solver_path(path: str) -> None:
    settings = QSettings(APP_ORG, APP_NAME)
    if path:
        settings.setValue(KEY_EXECUTABLE, path)
    else:
        settings.remove(KEY_EXECUTABLE)


def get_qt_bin_dir() -> str:
    """Return the user-configured Qt runtime (bin) directory for the solver,
    or an empty string when unset."""
    settings = QSettings(APP_ORG, APP_NAME)
    saved = cast(str, settings.value(KEY_QT_BIN, ""))
    return saved.strip()


def set_qt_bin_dir(path: str) -> None:
    settings = QSettings(APP_ORG, APP_NAME)
    if path.strip():
        settings.setValue(KEY_QT_BIN, path.strip())
    else:
        settings.remove(KEY_QT_BIN)


def get_results_root() -> str:
    """Return the directory under which each task's run output folder is
    created (<root>/<task>/run.mac + csvs). A user override wins; otherwise the
    conventional repository folder solver/runs is used."""
    settings = QSettings(APP_ORG, APP_NAME)
    saved = cast(str, settings.value(KEY_RESULTS_ROOT, ""))
    return saved.strip() or default_results_root()


def set_results_root(path: str) -> None:
    """Persist the results output root ('' resets it to the default)."""
    settings = QSettings(APP_ORG, APP_NAME)
    p = (path or "").strip()
    if p:
        settings.setValue(KEY_RESULTS_ROOT, p)
    else:
        settings.remove(KEY_RESULTS_ROOT)


def runtime_dll_dirs() -> "list[str]":
    """Directories that must come first on PATH before launching rad4space.exe.

    The solver is a Geant4 app linking the Qt6 DLLs it was built against. When
    the GUI runs from a conda python, its own (older) Qt DLLs are loaded
    instead and the solver dies at startup with 0xC0000135 (DLL not found) or
    0xC0000139 (entry point not found). Prepending the right Qt bin fixes it:
    the user's setting wins, with the dev-machine candidates as a fallback.
    """
    if os.name != "nt":
        return []
    dirs: "list[str]" = []
    saved = get_qt_bin_dir()
    if saved:
        dirs.append(saved)
    for d in DEFAULT_QT_BIN_DIRS:
        if os.path.isdir(d) and d not in dirs:
            dirs.append(d)
    return dirs


def default_remote_key() -> str:
    """Conventional local identity file for the remote host (display default)."""
    return os.path.join(os.path.expanduser("~"), ".ssh", "id_ed25519")


def get_remote_config() -> "dict":
    """Remote (SSH + SLURM) run settings, or the empty defaults. `enabled` is
    the master switch: when False, RunManager falls back to the local solver."""
    settings = QSettings(APP_ORG, APP_NAME)
    return {
        "enabled": bool(settings.value(KEY_REMOTE_ENABLED, False, type=bool)),
        "host": str(settings.value(KEY_REMOTE_HOST, "") or ""),
        "port": int(settings.value(KEY_REMOTE_PORT, 22) or 22),
        "user": str(settings.value(KEY_REMOTE_USER, "") or ""),
        "key": str(settings.value(KEY_REMOTE_KEY, "") or ""),
        "workdir": str(settings.value(KEY_REMOTE_WORKDIR, "") or ""),
        "solver": str(settings.value(KEY_REMOTE_SOLVER, "") or ""),
        "modules": str(settings.value(KEY_REMOTE_MODULES, "") or ""),
    }


def set_remote_config(cfg: dict) -> None:
    """Persist the remote run settings (each key writes/clears its own entry)."""
    settings = QSettings(APP_ORG, APP_NAME)
    settings.setValue(KEY_REMOTE_ENABLED, bool(cfg.get("enabled", False)))
    settings.setValue(KEY_REMOTE_HOST, str(cfg.get("host", "") or ""))
    settings.setValue(KEY_REMOTE_PORT, int(cfg.get("port", 22) or 22))
    settings.setValue(KEY_REMOTE_USER, str(cfg.get("user", "") or ""))
    settings.setValue(KEY_REMOTE_KEY, str(cfg.get("key", "") or ""))
    settings.setValue(KEY_REMOTE_WORKDIR, str(cfg.get("workdir", "") or ""))
    settings.setValue(KEY_REMOTE_SOLVER, str(cfg.get("solver", "") or ""))
    settings.setValue(KEY_REMOTE_MODULES, str(cfg.get("modules", "") or ""))


def remote_enabled() -> bool:
    """True when the user opted into remote (SSH + SLURM) solver execution."""
    return get_remote_config()["enabled"]
