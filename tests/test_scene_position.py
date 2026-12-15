"""Positions sent by the page: a negative one is refused, never counted from the end."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ui_server  # noqa: E402
from test_projects import client, make_project, ws  # noqa: F401 (fixture)


@pytest.mark.parametrize("path,body", [
    ("/api/scene-edit", {"chapter_idx": 0, "scene_idx": -1, "clip_end": 5}),
    ("/api/scene-edit", {"chapter_idx": -1, "scene_idx": 1, "clip_end": 5}),
    ("/api/scene-split", {"chapter_idx": 0, "scene_idx": -1, "split_sec": 5}),
    ("/api/scene-reorder", {"from_chapter": 0, "from_scene": -1, "to_chapter": 0, "to_scene": 1}),
    ("/api/scene-move", {"chapter_idx": 0, "scene_idx": -1, "direction": "before"})])
def test_negative_positions_never_pick_a_scene_from_the_end(ws, path, body):  # noqa: F811
    make_project(ws, "trip", "c1")
    before = ui_server.EDIT_PLAN.read_bytes()
    r = client.post(path, json=body)
    assert r.status_code == 404, r.text
    assert ui_server.EDIT_PLAN.read_bytes() == before
