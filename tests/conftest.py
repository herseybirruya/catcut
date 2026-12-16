"""The tests never touch the project that is open in this folder: every path of the UI server that
points into workspace/ leads to an empty temporary folder unless a test sets its own."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ui_server  # noqa: E402

REAL = ui_server.WORKSPACE
INSIDE = {k: v.relative_to(REAL) for k, v in vars(ui_server).items()
          if isinstance(v, Path) and v.is_relative_to(REAL)}


@pytest.fixture(autouse=True)
def _no_real_workspace(tmp_path_factory, monkeypatch):
    ws = tmp_path_factory.mktemp("empty") / "workspace"
    for name, rel in INSIDE.items():
        monkeypatch.setattr(ui_server, name, ws / rel)
