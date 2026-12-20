"""
SolverSettingDialog - configure the solver executable and its Qt runtime.

Non-modal dialog opened by the "Solver Setting" toolbar button. Both paths are
persisted through QSettings (see core/solver_config.py); when left empty they
fall back to the automatically detected repository / Qt6 paths.
"""

import os

from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QFileDialog,
)
from PyQt6.QtCore import Qt, pyqtSignal

from core.remote_backend import ssh_exec
from core.solver_config import (
    default_remote_key, default_results_root, get_qt_bin_dir, get_remote_config,
    get_results_root, get_solver_path, set_qt_bin_dir, set_remote_config,
    set_results_root, set_solver_path)


class SolverSettingDialog(QDialog):

    settings_saved = pyqtSignal()   # emitted after a successful Save

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Solver Setting")
        self.setMinimumWidth(620)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setWindowFlags(
            self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)
        self._build_ui()
        self._apply_style()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.setContentsMargins(12, 12, 12, 12)

        title = QLabel("Solver executable path")
        title.setStyleSheet("font-size: 13px; font-weight: bold;")
        layout.addWidget(title)

        row = QHBoxLayout()
        self._path_edit = QLineEdit()
        self._path_edit.setText(get_solver_path())
        self._path_edit.setPlaceholderText("rad4space.exe (or the equivalent name)")
        row.addWidget(self._path_edit, 1)

        self._browse_btn = QPushButton("Browse…")
        self._browse_btn.clicked.connect(self._on_browse)
        row.addWidget(self._browse_btn)
        layout.addLayout(row)

        self._info = QLabel("")
        self._info.setWordWrap(True)
        self._info.setStyleSheet("color: #888888; font-size: 11px;")
        layout.addWidget(self._info)

        qt_title = QLabel("Qt runtime bin (optional)")
        qt_title.setStyleSheet("font-size: 13px; font-weight: bold;")
        qt_title.setToolTip(
            "The solver is a Geant4 app linking the Qt6 DLLs of the Qt it was "
            "built against. When the GUI runs from a conda python, its older "
            "Qt DLLs hijack the solver and it exits with 0xC0000135/0xC0000139. "
            "Point here to the machine-wide Qt bin that matches the solver.")
        layout.addWidget(qt_title)

        qt_row = QHBoxLayout()
        self._qt_edit = QLineEdit()
        self._qt_edit.setText(get_qt_bin_dir())
        self._qt_edit.setPlaceholderText("…\\msvc2022_64\\bin (Qt6 DLLs)")
        qt_row.addWidget(self._qt_edit, 1)

        self._qt_browse_btn = QPushButton("Browse…")
        self._qt_browse_btn.clicked.connect(self._on_browse_qt)
        qt_row.addWidget(self._qt_browse_btn)
        layout.addLayout(qt_row)

        self._qt_info = QLabel("")
        self._qt_info.setWordWrap(True)
        self._qt_info.setStyleSheet("color: #888888; font-size: 11px;")
        layout.addWidget(self._qt_info)

        res_title = QLabel("Results output folder")
        res_title.setStyleSheet("font-size: 13px; font-weight: bold;")
        res_title.setToolTip(
            "Parent folder that receives one subfolder per task run "
            "(<root>/<task>/run.mac + result csvs).")
        layout.addWidget(res_title)

        res_row = QHBoxLayout()
        self._res_edit = QLineEdit()
        self._res_edit.setText(get_results_root())
        self._res_edit.setPlaceholderText(get_results_root())
        res_row.addWidget(self._res_edit, 1)

        res_browse_btn = QPushButton("Browse…")
        res_browse_btn.clicked.connect(self._on_browse_results)
        res_row.addWidget(res_browse_btn)
        layout.addLayout(res_row)

        self._res_info = QLabel("")
        self._res_info.setWordWrap(True)
        self._res_info.setStyleSheet("color: #888888; font-size: 11px;")
        layout.addWidget(self._res_info)

        remote_title = QLabel("Remote (SSH + SLURM)")
        remote_title.setStyleSheet("font-size: 13px; font-weight: bold;")
        remote_title.setToolTip(
            "Run the solver on a remote cluster: upload GDML + run.mac, submit "
            "an sbatch job, poll its state, then pull the results back.")
        layout.addWidget(remote_title)

        cfg = get_remote_config()

        self._remote_check = QCheckBox("Run solver remotely via SSH + SLURM")
        self._remote_check.setChecked(cfg["enabled"])
        layout.addWidget(self._remote_check)

        host_row = QHBoxLayout()
        host_row.addWidget(QLabel("Host"))
        self._host_edit = QLineEdit(cfg["host"])
        self._host_edit.setPlaceholderText("210.73.31.240")
        host_row.addWidget(self._host_edit, 1)
        host_row.addWidget(QLabel("Port"))
        self._port_edit = QLineEdit(str(cfg["port"]))
        self._port_edit.setFixedWidth(56)
        host_row.addWidget(self._port_edit)
        layout.addLayout(host_row)

        user_row = QHBoxLayout()
        user_row.addWidget(QLabel("User"))
        self._user_edit = QLineEdit(cfg["user"])
        user_row.addWidget(self._user_edit, 1)
        layout.addLayout(user_row)

        key_row = QHBoxLayout()
        key_row.addWidget(QLabel("Key"))
        self._key_edit = QLineEdit(cfg["key"] or default_remote_key())
        self._key_edit.setPlaceholderText("~/.ssh/id_ed25519 (empty = ssh default)")
        key_row.addWidget(self._key_edit, 1)
        layout.addLayout(key_row)

        wd_row = QHBoxLayout()
        wd_row.addWidget(QLabel("Workdir"))
        self._workdir_edit = QLineEdit(cfg["workdir"])
        self._workdir_edit.setPlaceholderText("/share/home/<user>/easy2rad/runs")
        wd_row.addWidget(self._workdir_edit, 1)
        layout.addLayout(wd_row)

        sv_row = QHBoxLayout()
        sv_row.addWidget(QLabel("Solver"))
        self._remote_solver_edit = QLineEdit(cfg["solver"])
        self._remote_solver_edit.setPlaceholderText("/path/to/rad4space/build/rad4space")
        sv_row.addWidget(self._remote_solver_edit, 1)
        layout.addLayout(sv_row)

        mod_row = QHBoxLayout()
        mod_row.addWidget(QLabel("Modules"))
        self._modules_edit = QLineEdit(cfg["modules"])
        self._modules_edit.setPlaceholderText("geant4/11.4.3")
        mod_row.addWidget(self._modules_edit, 1)
        layout.addLayout(mod_row)

        test_row = QHBoxLayout()
        self._test_btn = QPushButton("Test connection")
        self._test_btn.clicked.connect(self._on_test_connection)
        test_row.addWidget(self._test_btn)
        self._test_info = QLabel("")
        self._test_info.setWordWrap(True)
        self._test_info.setStyleSheet("color: #888888; font-size: 11px;")
        test_row.addWidget(self._test_info, 1)
        layout.addLayout(test_row)

        self._remote_check.toggled.connect(self._apply_remote_state)

        note = QLabel(
            "Empty fields fall back to the auto-detected paths (results: the "
            "repository's solver/runs folder). Publishing tip: copy the "
            "solver's Qt/Geant4 DLLs next to rad4space.exe and this Qt "
            "setting becomes unnecessary.")
        note.setStyleSheet("color: #6c7086; font-size: 11px;")
        note.setWordWrap(True)
        layout.addWidget(note)

        btns = QHBoxLayout()
        btns.addStretch()
        close_btn = QPushButton("✕ Close")
        close_btn.clicked.connect(self.close)
        btns.addWidget(close_btn)
        save_btn = QPushButton("✅ Save")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._save)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

        self._path_edit.textChanged.connect(self._update_info)
        self._qt_edit.textChanged.connect(self._update_info)
        self._res_edit.textChanged.connect(self._update_info)
        self._update_info()
        self._apply_remote_state()

    def _on_browse(self):
        if os.name == "nt":
            filt = "Executable (*.exe);;All files (*.*)"
        else:
            filt = "Executable (*);;All files (*)"
        path, _ = QFileDialog.getOpenFileName(
            self, "Select the solver executable", self._path_edit.text(), filt)
        if path:
            self._path_edit.setText(path)

    def _on_browse_qt(self):
        path = QFileDialog.getExistingDirectory(
            self, "Select the Qt runtime (bin) directory",
            self._qt_edit.text() or os.path.expanduser("~"))
        if path:
            self._qt_edit.setText(path)

    def _on_browse_results(self):
        path = QFileDialog.getExistingDirectory(
            self, "Select the results output folder",
            self._res_edit.text() or os.path.expanduser("~"))
        if path:
            self._res_edit.setText(path)

    def _update_info(self):
        path = self._path_edit.text().strip()
        if path and os.path.isfile(path):
            self._info.setText("✓ File exists")
        elif path:
            self._info.setText("File not found at this path yet.")
        else:
            self._info.setText(
                "Empty: falls back to the automatically detected path under "
                "solver/rad4space/build.")

        qt = self._qt_edit.text().strip()
        if qt:
            if os.path.isdir(qt) and os.path.isfile(
                    os.path.join(qt, "Qt6Core.dll")):
                self._qt_info.setText("✓ Qt6Core.dll found here")
            elif os.path.isdir(qt):
                self._qt_info.setText("Directory exists (Qt6Core.dll not in it).")
            else:
                self._qt_info.setText("Directory not found yet.")
        else:
            self._qt_info.setText(
                "Empty: falls back to the auto-detected Qt6 bin. Set it when "
                "the solver links another Qt than this GUI's python.")

        res = self._res_edit.text().strip()
        if res:
            if os.path.isdir(res):
                self._res_info.setText("✓ Folder exists")
            else:
                self._res_info.setText(
                    "Folder does not exist yet (created on first run).")
        else:
            self._res_info.setText(
                f"Empty: falls back to {default_results_root()}")

    def _apply_remote_state(self):
        on = self._remote_check.isChecked()
        for w in (self._path_edit, self._browse_btn,
                  self._qt_edit, self._qt_browse_btn):
            w.setEnabled(not on)
        for w in (self._host_edit, self._port_edit, self._user_edit,
                  self._key_edit, self._workdir_edit, self._remote_solver_edit,
                  self._modules_edit, self._test_btn):
            w.setEnabled(on)

    def _on_test_connection(self):
        host = self._host_edit.text().strip()
        user = self._user_edit.text().strip()
        if not (host and user):
            self._test_info.setText("❌ Host and User are required")
            return
        cfg = {
            "host": host,
            "port": self._port_edit.text().strip() or "22",
            "user": user,
            "key": self._key_edit.text().strip(),
        }
        self._test_info.setText("Testing…")
        QApplication.processEvents()
        try:
            mods = self._modules_edit.text().strip()
            remote = "hostname"
            if mods:
                remote = (f"module load {mods} 2>/dev/null; echo -n 'module ok'; "
                          f"which geant4-config 2>/dev/null || echo -n ' (no geant4-config)'")
            rc, out, err = ssh_exec(cfg, remote, timeout=30)
            if rc == 0:
                self._test_info.setText("✓ " + out.strip().replace("\n", " "))
            else:
                self._test_info.setText("❌ " + (err.strip() or f"exit {rc}"))
        except Exception as e:  # noqa: BLE001
            self._test_info.setText("❌ " + str(e))

    def _save(self):
        set_solver_path(self._path_edit.text().strip())
        set_qt_bin_dir(self._qt_edit.text())
        set_results_root(self._res_edit.text())
        set_remote_config({
            "enabled": self._remote_check.isChecked(),
            "host": self._host_edit.text().strip(),
            "port": self._port_edit.text().strip(),
            "user": self._user_edit.text().strip(),
            "key": self._key_edit.text().strip(),
            "workdir": self._workdir_edit.text().strip(),
            "solver": self._remote_solver_edit.text().strip(),
            "modules": self._modules_edit.text().strip(),
        })
        self.settings_saved.emit()
        self.close()

    def set_dark_theme(self, dark: bool):
        self._apply_style(dark)

    def _apply_style(self, dark: bool = False):
        if dark:
            bg, fg, field, border, btn = (
                "#1e1e2e", "#cdd6f4", "#11111b", "#45475a", "#313244")
        else:
            bg, fg, field, border, btn = (
                "#f5f5f5", "#2c2c2c", "#ffffff", "#d0d0d0", "#f0f0f0")
        self.setStyleSheet(f"""
            QDialog {{ background-color: {bg}; }}
            QLabel {{ color: {fg}; font-size: 12px; }}
            QLineEdit {{
                background-color: {field}; color: {fg};
                border: 1px solid {border}; border-radius: 4px;
                padding: 5px 8px; font-size: 12px;
            }}
            QPushButton {{
                background-color: {btn}; color: {fg};
                border: 1px solid {border}; border-radius: 6px;
                padding: 6px 18px; font-size: 12px;
            }}
            QPushButton:hover {{ border: 1px solid #0078d4; }}
        """)
