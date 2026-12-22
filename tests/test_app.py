"""``app.main`` in its own process: a crash on exit would take pytest down with it."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from rebar_optimizer.io.template import write_template

pytestmark = pytest.mark.gui

SCRIPT = """
import sys, time
from pathlib import Path
from PySide6.QtCore import QCoreApplication, QTimer
from rebar_optimizer.domain.errors import OutputWriteError
from rebar_optimizer.ui import app, main_window, worker

job, action, source, out = sys.argv[1:]

class Window(main_window.MainWindow):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        QTimer.singleShot(0, self.begin)

    def begin(self):
        if job == "read":
            worker.read_pieces = self.read
            self.choose_input(Path(source))
            self.start_computation()
        else:
            self._start_save(worker.SaveWorker(self.write), "", wait=False)
        QTimer.singleShot(200, self.stop)

    def read(self, path):
        time.sleep(1.5)
        print("job done")
        return real_read(path)

    def write(self):
        time.sleep(1.5)
        if job == "save_fails":
            raise OutputWriteError([])
        Path(out).write_text("x")
        print("job done")
        return Path(out)

    def stop(self):
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.close_box)
        self.poll.start(100)
        if action == "quit":
            QCoreApplication.quit()
        else:
            self.close()
            self.close()

    def close_box(self):
        if self.issues_dialog is not None and self.issues_dialog.isVisible() and not self.is_busy():
            print("job done")
            self.issues_dialog.reject()

real_read = worker.read_pieces
app.MainWindow = Window
sys.exit(app.main(["test"]))
"""


@pytest.mark.parametrize("action", ["quit", "close_twice"])
@pytest.mark.parametrize("job", ["read", "save", "save_fails"])
def test_program_ends_only_after_the_running_job(tmp_path: Path, job: str, action: str) -> None:
    source = write_template(tmp_path / "t.xlsx")
    out = tmp_path / "out.txt"
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT, job, action, str(source), str(out)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split("\n")[0] == "job done"
    assert out.exists() == (job == "save")
