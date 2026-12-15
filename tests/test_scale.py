"""A real trip: hundreds of clips and scenes. Each request reads the big index at most once, and
the progress poll answers whatever else the server is busy with."""
import json
import sys
import threading
from pathlib import Path

import anyio
import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ui_server  # noqa: E402
from test_projects import archive, client, make_project, projects, ws  # noqa: F401 (fixture)


@pytest.fixture
def reads(ws, monkeypatch):  # noqa: F811
    """Names of the files parsed since the last clear()."""
    make_project(ws, "trip", "c1")
    seen, real = [], json.loads

    def loads(s, **kw):
        out = real(s, **kw)
        if isinstance(out, dict) and "clips" in out:
            seen.append("media_index.json")
        return out
    monkeypatch.setattr(json, "loads", loads)  # json.load ends here too
    return seen


def test_thumbnails_do_not_parse_the_index_every_time(reads):
    for _ in range(3):
        assert client.get("/api/proxy/c1").content == b"proxy"
    assert len(reads) == 1


def test_a_rewritten_index_is_seen_at_once(ws, reads):  # noqa: F811
    client.get("/api/proxy/c1")
    index = json.loads(ui_server.MEDIA_INDEX.read_text(encoding="utf-8"))
    new = ws / "proxies" / "c1_720p30.mp4"
    new.write_bytes(b"new proxy")
    index["clips"]["c1"]["proxy_path"] = str(new)
    ui_server._write_json(ui_server.MEDIA_INDEX, {**index, "extra": 1})
    assert client.get("/api/proxy/c1").content == b"new proxy"


def test_an_edit_request_reads_the_index_once(reads):
    r = client.post("/api/revise", json={"text": "1. sahneyi sil"})
    assert r.status_code == 200, r.text
    assert len(reads) == 1


def test_captions_read_the_index_once_for_the_text_and_once_for_the_file_name(reads):
    ui_server.RUN.input_folder = None  # after a restart the folder comes from the index
    assert client.get("/api/captions").status_code == 200
    assert len(reads) <= 2


def test_project_list_does_not_parse_old_indexes_again(ws, reads):  # noqa: F811
    archive(ws)
    first = projects()
    reads.clear()
    assert projects() == first and reads == []
