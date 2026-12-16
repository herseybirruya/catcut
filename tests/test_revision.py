"""One-line revision: common requests are solved locally (tr / en, 0 tokens), the rest goes to the
provider; every change is checked, reported and undone as one edit. The provider is a fake."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import providers  # noqa: E402
import ui_server  # noqa: E402
from blocks import revision_agent as ra  # noqa: E402
from test_ai_layer import Client, Resp, gp, provider  # noqa: F401 (fixture)
from test_scene_swap import CLIPS as SWAP_CLIPS, _clip, client, ws  # noqa: F401 (fixture)

CLIPS = {**SWAP_CLIPS, "sun": _clip("08_sun", 30, ["sunset", "sky"]),
         "market": _clip("09_market", 30, ["night_market", "seafood"])}


def _scene(sid, cid, a, b, role="b_roll", **kw):
    return {"scene_id": sid, "clip_id": cid, "start": a, "end": b, "role": role,
            "tags": CLIPS[cid]["tags"], **kw}


# scene numbers: boat=1 t1=2 sun1=3 t2=4 sun2=5 road=6 bye=7 (intro/outro files not counted)
PLAN = {"chapters": [
    {"title": "A", "scenes": [
        _scene("in", "opener", 0, 3, "intro"), _scene("boat", "boat", 2, 6),
        _scene("t1", "talk", 0, 10, "a_roll", overlays=[
            {"clip_id": "boat", "clip_start": 10, "offset_sec": 6, "duration": 3, "tags": ["boat", "sea"]}]),
        _scene("sun1", "sun", 0, 4)]},
    {"title": "B", "scenes": [
        _scene("t2", "talk", 12, 20, "a_roll"), _scene("sun2", "sun", 10, 14), _scene("road", "road", 0, 5),
        _scene("bye", "talk", 21, 30, "a_roll", final_beat=True), _scene("out", "opener", 5, 8, "outro")]}]}


class FakeAI:
    def __init__(self, answer=None):
        self.answer, self.seen = answer, []

    def suggest_revision(self, text, summary, language="tr"):
        self.seen.append((text, summary, language))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def ai(ws, monkeypatch):
    ui_server.MEDIA_INDEX.write_text(json.dumps({"clips": CLIPS}), encoding="utf-8")
    ui_server.EDIT_PLAN.write_text(json.dumps(PLAN), encoding="utf-8")
    fake = FakeAI(AssertionError("a local request reached the AI"))
    monkeypatch.setattr(providers, "get_provider", lambda settings, name=None: fake)
    return fake


def _ask(text, **kw):
    return client.post("/api/revise", json={"text": text, **kw})


def _apply(proposal):
    return client.post("/api/revise/apply", json={
        "plan_rev": proposal["plan_rev"], "patches": [c["patch"] for c in proposal["changes"]]})


def _order():
    plan = json.loads(ui_server.EDIT_PLAN.read_text(encoding="utf-8"))
    return [s["scene_id"] for c in plan["chapters"] for s in c["scenes"]]


ALL = ["in", "boat", "t1", "sun1", "t2", "sun2", "road", "bye", "out"]


def _without(*gone):
    return [s for s in ALL if s not in gone]


SUN_FIRST = ["in", "sun1", "sun2", "boat", "t1", "t2", "road", "bye", "out"]


@pytest.mark.parametrize("text, order", [
    ("3. sahneyi sil", _without("sun1")), ("3'üncü sahneyi çıkarır mısın?", _without("sun1")),
    ("ÜÇÜNCÜ SAHNEYİ SİL", _without("sun1")), ("Remove scene 3.", _without("sun1")),
    ("delete the third scene", _without("sun1")), ("sahne 3'ü sil", _without("sun1")),
    ("1. ve 3. sahneleri sil", _without("boat", "sun1")), ("remove scenes 3-5", _without("sun1", "t2", "sun2")),
    ("5-3. sahneleri sil", _without("sun1", "t2", "sun2")),
    ("lütfen ilk sahneyi sil", _without("boat")), ("son iki sahneyi sil", _without("road", "bye")),
    ("gün batımı olan sahneleri öne al", SUN_FIRST), ("GÜN BATIMI OLAN SAHNELERİ ÖNE AL", SUN_FIRST),
    ("gun batimi sahnelerini en basa al", SUN_FIRST), ("move the sunset scenes to the front", SUN_FIRST),
    ("tekne sahnelerini çıkar", _without("boat")), ("teknelerin olduğu", None),
    ("yol ve tekne sahnelerini kaldır", _without("boat", "road")),
    ("gece pazarı sahnelerini sil", ALL),
    ("3. sahneyi sona al", ["in", "boat", "t1", "t2", "sun2", "road", "bye", "sun1", "out"]),
])
def test_common_requests_need_no_ai(ai, text, order):
    if order is None:
        assert ra.parse_request(text, PLAN, ra.context({"clips": CLIPS}, {})) is None
        return
    d = _ask(text).json()
    assert d["source"] == "local" and not ai.seen
    if order == ALL:
        assert not d["changes"] and d["note"]
        return
    assert all(len(c["text"]) == 2 and all(c["text"]) for c in d["changes"])
    assert _order() == ALL                       # a proposal changes nothing
    assert _apply(d).status_code == 200 and _order() == order


@pytest.mark.parametrize("text", [
    "3. sahneyi silme", "3 sahne sil", "tekne olmayan sahneleri sil", "daha duygusal olsun",
    "don't remove scene 3", "5. sahneyi siyah beyaz yapma", "3. sahneyi yakınlaştırma", "3. sahneye kedi ekleme",
    "3. sahneyi parlak yap", "3. sahnenin yerini değiştir", "2. sahneyi 3. sahneyle değiştir", "videoyu kısalt",
    "3. sahneyi yakınlaştırmadan yap", "3. sahneyi yakınlaştırmasız yap", "3. sahneyi yakınlaştırma efektsiz yap",
    "3. sahneyi ses bozmadan yap", "3. sahneyi beğenmedim yap", "3. sahneye patika ekle", "3. sahneye ses ekle",
    "3. sahneye ses ver", "3. sahneye başlık ekle: Gece Pazarı ve 5. sahneyi sil", "3. sahneye ekle: yakınlaştırma",
    "5. sahneden sonra 3. sahneyi sil", "5. sahneden sonraki sahneyi biraz sil", "3 ile 5 arasını kısalt ve 2. sahneyi sil",
    "5. sahneyi 3 saniye sonra sil", "içinde tekne olan sahneleri sil",
    "içinde tekne görünen sahneleri sil", "içinde tekne olmayan sahneleri sil", "içinde köprü geçmeyen sahneleri sil",
    "3. sahneyi sil ve 4. sahneyi ikiye böl", "tekne sahnelerini biraz sil", "3. sahneye başlık ekle: Plaj ve başa al",
    "Deniz'in sahnelerini sil", "cut scene 5 to 3", "shorten scene 5 to 3", "3. sahneyi biraz öne al",
    "müzisyenleri sil", "tekneyi sil", "3. sahneyi sil ama müzik kalsın", "ayna sahnelerini sil", "çatı sahnelerini sil"])
def test_half_understood_requests_go_to_the_ai_never_guessed(ai, text):
    assert ra.parse_request(text, PLAN, ra.context({"clips": CLIPS}, {})) is None


@pytest.mark.parametrize("text, order", [
    ("3 ile 5 arasındaki sahneleri sil", _without("sun1", "t2", "sun2")),
    ("3'ten 5'e kadar olan sahneleri sil", _without("sun1", "t2", "sun2")),
    ("sondan ikinci sahneyi sil", _without("road")), ("sondan 2. sahneyi sil", _without("road")),
    ("sondan 2 sahneyi sil", _without("road", "bye")), ("sondan iki sahneyi sil", _without("road", "bye")), ("3.sahneyi silsene", _without("sun1")),
    ("6. sahneyi 2. sahnenin önüne al", ["in", "boat", "road", "t1", "sun1", "t2", "sun2", "bye", "out"]),
    ("move scene 6 after scene 2", ["in", "boat", "t1", "road", "sun1", "t2", "sun2", "bye", "out"]),
    ("5 ve 6. sahneleri 2. sahnenin arkasına taşı",
     ["in", "boat", "t1", "sun2", "road", "sun1", "t2", "bye", "out"]),
    ("2. ve 3. sahnelerin yerini değiştir", ["in", "boat", "sun1", "t1", "t2", "sun2", "road", "bye", "out"]),
    ("swap scenes 3 and 6", ["in", "boat", "t1", "road", "t2", "sun2", "sun1", "bye", "out"]),
])
def test_ranges_and_places_need_no_ai(ai, text, order):
    d = _ask(text).json()
    assert d["source"] == "local" and not d["skipped"], d
    assert _apply(d).status_code == 200 and _order() == order


@pytest.mark.parametrize("text, want", [
    ("5. sahneyi siyah beyaz yap", {"effects": ["bw_dramatic"]}), ("5. sahneye yakınlaştır", {"effects": ["punch_in"]}),
    ("5. sahneye yakınlaştırma efekti ekle", {"effects": ["punch_in"]}), ("5. sahneye kedi ekle", {"effects": ["cat_walk"]}),
    ("5. sahneye beğen patisi koy", {"effects": ["cat_like"]}), ("5. sahnenin sesini boz", {"effects": ["voice_distort"]}),
    ('add "zoom" to scene 5', {"effects": ["punch_in"]}), ("make scene 5 black and white", {"effects": ["bw_dramatic"]}), ("add a zoom to scene 5", {"effects": ["punch_in"]}),
    ("5. sahneye başlık ekle: Gece Pazarı", {"caption": {"text": "Gece Pazarı", "style": "title"}}),
    ('5. sahneye "Işıl\'ın evi" yaz', {"caption": {"text": "Işıl'ın evi", "style": "title"}}),
    ("5. sahneye fiyat etiketi koy: 900 baht", {"caption": {"text": "900 baht", "style": "price"}}),
    ("Add title to scene 5: Night Market", {"caption": {"text": "Night Market", "style": "title"}}),
    ('add the title "Night Market" to scene 5', {"caption": {"text": "Night Market", "style": "title"}}),
])
def test_effects_and_titles_need_no_ai(ai, text, want):
    d = _ask(text).json()
    assert d["source"] == "local" and _apply(d).status_code == 200
    plan = json.loads(ui_server.EDIT_PLAN.read_text(encoding="utf-8"))
    sc = next(s for c in plan["chapters"] for s in c["scenes"] if s["scene_id"] == "sun2")
    assert {k: sc.get(k) for k in want} == want


@pytest.mark.parametrize("text, order", [
    ("konuşmasız sahneleri sil", ["in", "t1", "t2", "bye", "out"]),
    ("remove the silent scenes", ["in", "t1", "t2", "bye", "out"]),
    ("Phuket dediğim sahneleri sil", _without("t2")), ("köprüden bahsettiğim sahneyi sil", _without("t1")),
    ("içinde köprü geçen sahneleri kaldır", _without("t1")), ("delete the scenes where I say Phuket", _without("t2")),
    ("30 saniyeden kısa sahneleri sil", ALL), ("remove scenes shorter than 4.5 seconds", _without("boat", "sun1", "sun2")),
    ("durdu dediğim sahneleri sil", ALL), ("patika dediğim sahneyi sil", _without("t1")),
    ("Phuket ve köprü dediğim sahneleri sil", _without("t1", "t2")), ("Phuket veya Bali dediğim sahneleri sil", _without("t2")),
    ("delete the scenes where I say Phuket or Bali", _without("t2")),
    ("tekrar eden sahneleri sil", ALL), ("pat dediğim sahneyi sil", ALL),
])
def test_scenes_named_by_what_they_are(ai, text, order):
    index = json.loads(ui_server.MEDIA_INDEX.read_text(encoding="utf-8"))
    scenes = {s["scene_id"]: s for c in json.loads(ui_server.EDIT_PLAN.read_text(encoding="utf-8"))["chapters"]
              for s in c["scenes"]}
    for sid, words in (("t1", "Şu köprüde durduk, patika güzeldi."), ("t2", "Phuket'e geldik.")):
        s = scenes[sid]
        index["clips"][s["clip_id"]].setdefault("transcript_segments", []).append(
            {"start": s["start"], "end": s["end"], "text": words})
    ui_server.MEDIA_INDEX.write_text(json.dumps(index), encoding="utf-8")
    p = _ask(text).json()
    assert p["source"] == "local"
    if order == ALL:                     # all of them or none: said, not done
        assert not p["changes"] and p["note"]
    else:
        _apply(p)
        assert _order() == order


def test_repeated_and_long_scenes(ai):
    plan = json.loads(ui_server.EDIT_PLAN.read_text(encoding="utf-8"))
    boat = next(s for s in plan["chapters"][0]["scenes"] if s["scene_id"] == "boat")
    plan["chapters"][-1]["scenes"].insert(-1, {**boat, "scene_id": "again"})
    ui_server.EDIT_PLAN.write_text(json.dumps(plan), encoding="utf-8")
    assert [c["patch"]["scene_id"] for c in _ask("tekrar eden sahneleri sil").json()["changes"]] == ["again"]
    longest = max(s["end"] - s["start"] for c in plan["chapters"] for s in c["scenes"])
    cut = _ask(f"{longest - 1:g} saniyeden uzun sahneleri kısalt").json()
    assert cut["source"] == "local" and cut["changes"]
    assert all(c["patch"]["duration"] == longest - 1 for c in cut["changes"])


def test_effects_and_titles_are_removed_by_a_sentence(ai):
    def scene():
        plan = json.loads(ui_server.EDIT_PLAN.read_text(encoding="utf-8"))
        return next(s for c in plan["chapters"] for s in c["scenes"] if s["scene_id"] == "sun2")
    for text in ("5. sahneye kedi ekle", "5. sahneye yakınlaştır", "5. sahneye başlık ekle: Plaj"):
        _apply(_ask(text).json())
    _apply(_ask("5. sahneden kedi efektini kaldır").json())
    assert scene()["effects"] == ["punch_in"]
    _apply(_ask("5. sahnedeki efekti kaldır").json())
    assert "effects" not in scene() and scene()["caption"]["text"] == "Plaj"
    _apply(_ask("5. sahnenin başlığını sil").json())
    assert "caption" not in scene()
    assert _order() == ALL                       # "sil" removed the title, never the scene


@pytest.mark.parametrize("text, order", [
    ("5. sahneden sonrasını sil", _without("road", "bye")), ("5. sahneden sonraki sahneleri sil", _without("road", "bye")),
    ("3. sahneden öncesini çıkar", _without("boat", "t1")), ("delete everything after scene 5", _without("road", "bye")),
    ("remove all the scenes before scene 3", _without("boat", "t1")),
    ("3. sahneden 5. sahneye kadar sil", _without("sun1", "t2", "sun2")), ("3 ile 5 arasını sil", _without("sun1", "t2", "sun2")),
    ("2-3 arası sahneleri çıkar", _without("t1", "sun1")), ("beşinci ve altıncı sahneleri sil", _without("sun2", "road")),
])
def test_everything_before_after_or_between(ai, text, order):
    d = _ask(text).json()
    assert d["source"] == "local", d
    _apply(d)
    assert _order() == order


@pytest.mark.parametrize("text, number", [("on beşinci sahneyi", 15), ("onbeşinci sahneyi", 15), ("yirmi üçüncü sahneyi", 23),
                                          ("yirminci sahneyi", 20), ("kırk birinci sahneyi", 41), ("onuncu sahneyi", 10)])
def test_big_numbers_in_words(text, number):
    assert ra._scene_numbers(ra._with_hashes(ra._plain(text)), 50) == [number]


@pytest.mark.parametrize("text", ["5. sahneyi 3 saniye yap", "5. sahne 3 saniye olsun", "make scene 5 3 seconds long",
                                  "scene 5 should be 3 seconds"])
def test_a_scene_gets_a_length(ai, text):
    d = _ask(text).json()
    assert d["source"] == "local" and [c["patch"]["duration"] for c in d["changes"]] == [3]


def test_there_is_nothing_after_the_last_scene(ai):
    d = _ask("7. sahneden sonrasını sil").json()
    assert d["source"] == "local" and not d["changes"] and "7 sahne" in d["note"][0]


def test_places_are_swapped_completely_or_not_at_all():
    for sizes in ((3, 1, 2), (1, 3), (1, 1), (2, 1, 1), (1, 2, 1), (2, 2)):
        ids, chapters = iter(range(1, 9)), []
        for n in sizes:
            chapters.append({"title": "", "scenes": [_scene(f"s{next(ids)}", "sun", 0, 4) for _ in range(n)]})
        plan, total = {"chapters": chapters}, sum(sizes)
        ctx = ra.context({"clips": CLIPS}, {})
        for a in range(1, total + 1):
            for b in range(a + 1, total + 1):
                want = [f"s{n}" for n in range(1, total + 1)]
                want[a - 1], want[b - 1] = want[b - 1], want[a - 1]
                try:
                    patches, _ = ra.parse_request(f"{a}. ve {b}. sahnelerin yerini değiştir", plan, ctx)
                except ra.EditError:
                    alone = [len(c["scenes"]) == 1 for c in chapters for _ in c["scenes"]]
                    assert alone[a - 1] and alone[b - 1]   # each is the only scene of its chapter
                    continue
                after, _, skipped = ra.apply_patches(plan, patches, ctx)
                assert not skipped and [s["scene_id"] for c in after["chapters"] for s in c["scenes"]] == want


def test_a_scene_cannot_lose_more_than_it_has(ai):
    d = _ask("5. sahneyi 100 saniye kısalt").json()
    assert d["source"] == "local" and not d["changes"] and "4" in d["note"][0]


def test_the_title_goes_in_english_too(ai):
    _apply(_ask("add title to scene 5: Night Market").json())
    d = _ask("remove the title from scene 5").json()
    assert d["source"] == "local" and [c["patch"]["op"] for c in d["changes"]] == ["set_caption"]


def test_shorter_by_an_amount(ai):
    assert [c["patch"] for c in _ask("5. sahneyi 1 saniye kısalt").json()["changes"]] == [
        {"op": "trim", "scene_id": "sun2", "duration": 3.0}]
    assert _ask("trim scene 5 by 1 second").json()["changes"][0]["patch"]["duration"] == 3.0
    assert 30 <= _ask("videoyu 15 saniye kısalt").json()["after_sec"] <= 38
    assert _ask("videoyu yarıya indir").json()["after_sec"] <= 28
    d = _ask("videoyu 1 dakika kısalt").json()   # the video is 50 seconds long
    assert not d["changes"] and "50 saniye" in d["note"][0]


def test_things_this_box_cannot_do_name_the_right_button(ai):
    assert "Önceki Plana Dön" in _ask("geri al").json()["note"][0]
    assert "Son Değişikliği Geri Al" in _ask("son değişikliği geri al").json()["note"][0]
    for text in ("müziği kapat", "müziği sil", "remove the music", "müzik sesini biraz kıs", "turn the music down"):
        assert "Kapalı" in _ask(text).json()["note"][0]
    assert "yalnız kısaltır" in _ask("videoyu 10 dakika yap").json()["note"][0]
    assert "Renk görünümü" in _ask("renkleri daha sıcak yap").json()["note"][0]
    for text, where in (("5. sahneyi ikiye böl", "Kes & Böl"), ("split scene 5", "Kes & Böl"),
                        ("3. sahneyi 2 saniye uzat", "İnce Ayar"), ("make scene 3 longer", "İnce Ayar"),
                        ("altyazı ekle", "Yayın Paketi"), ("videoyu indir", "4K Final"), ("4K çıktı al", "4K Final"),
                        ("3. sahneyi yavaşlat", "Hız"), ("videoyu hızlandır", "Hız")):
        assert where in _ask(text).json()["note"][0], text


def test_talking_scene_loses_the_cutaway_not_the_speech(ai):
    d = _ask("tekne sahnelerini çıkar").json()
    assert [c["patch"]["op"] for c in d["changes"]] == ["remove_scene", "remove_cutaway"]
    _apply(d)
    t1 = json.loads(ui_server.EDIT_PLAN.read_text(encoding="utf-8"))["chapters"][0]["scenes"][1]
    assert (t1["start"], t1["end"], t1["overlays"]) == (0, 10, [])


def test_tag_is_matched_as_a_whole_word(ai):
    d = _ask("deniz sahnelerini sil").json()     # sea, but not "seafood"
    assert {c["patch"]["scene_id"] for c in d["changes"]} == {"boat", "t1"}


def test_shorten_first_scene_and_talking_scene_ends_on_a_sentence(ai):
    d = _ask("ilk sahneyi kısalt").json()
    assert d["changes"][0]["patch"] == {"op": "trim", "scene_id": "boat", "duration": 2.4}
    assert d["after_sec"] < d["before_sec"]
    _apply(_ask("2. sahneyi 7 saniyeye indir").json())
    t1 = json.loads(ui_server.EDIT_PLAN.read_text(encoding="utf-8"))["chapters"][0]["scenes"][2]
    assert 5.0 <= t1["end"] <= 5.5               # sentences are 0-5 and 5.5-10
    assert t1.get("overlays") == []              # its cutaway started at 6


def test_seconds_are_not_the_second_scene(ai):
    for text in ("trim scene 3 to 3 second", "trim scene 3 to 3 seconds"):
        assert [c["patch"] for c in _ask(text).json()["changes"]] == [
            {"op": "trim", "scene_id": "sun1", "duration": 3.0}], text


def test_dropping_talking_scenes_by_tag_is_pointed_out(ai):
    d = _ask("yemek sahnelerini sil").json()     # tags are per clip: every sentence of it matches
    assert len(d["changes"]) == 3 and "konuşma" in d["note"][0]


def test_target_length_keeps_opening_and_closing(ai):
    total = _ask("3. sahneyi sil").json()["before_sec"]
    d = _ask("videoyu yarım dakikaya indir").json()
    assert d["before_sec"] == total == 50.0 and 20 <= d["after_sec"] <= 33
    _apply(d)
    assert _order()[:2] == ["in", "boat"] and _order()[-2:] == ["bye", "out"]
    d = _ask("make the video 5 minutes").json()
    assert not d["changes"] and d["note"]


def test_local_notes_instead_of_silence(ai):
    for text in ("40. sahneyi sil", "0. sahneyi sil", "plaj sahnelerini sil", "remove scenes 1-7"):
        d = _ask(text).json()
        assert d["source"] == "local" and not d["changes"] and len(d["note"]) == 2, text


def test_ai_gets_tags_only_and_bad_patches_are_skipped(ai):
    ai.answer = {"reply": "tamam", "patches": [
        {"op": "set_effect", "scene_id": "boat", "effect": "bw_dramatic", "enabled": True},
        {"op": "swap_clip", "scene_id": "road", "tag": "sunset"},
        {"op": "remove_scene", "scene_id": "in"}, {"op": "remove_scene", "scene_id": "ghost"},
        {"op": "trim", "scene_id": "sun1", "duration": "x"}, {"op": "format_disk"}, "junk",
        {"op": ["x"], "scene_id": "boat"}, {"op": "remove_scene", "scene_id": ["x"]}]}
    d = _ask("daha duygusal olsun").json()
    assert d["source"] == "ai" and d["note"] == ["tamam", "tamam"]
    assert len(d["changes"]) == 2 and len(d["skipped"]) == 7
    assert d["changes"][1]["patch"]["clip_id"] == "sun"     # the tag became a concrete shot
    sent = json.dumps(ai.seen[0][1], ensure_ascii=False)
    assert "bugün" not in sent and ".mp4" not in sent and "/raw" not in sent
    assert _apply(d).json()["saved"]


def test_one_undo_for_the_whole_revision_and_no_stale_apply(ai):
    d = _ask("gün batımı olan sahneleri öne al").json()
    assert _apply(d).status_code == 200
    assert json.loads(ui_server.EDIT_PLAN_BAK.read_text(encoding="utf-8")) == PLAN
    after = ui_server.EDIT_PLAN.read_bytes()
    assert _apply(d).status_code == 409 and ui_server.EDIT_PLAN.read_bytes() == after


def test_apply_checks_every_patch_again(ai):
    rev = _ask("3. sahneyi sil").json()["plan_rev"]
    send = lambda p: client.post("/api/revise/apply", json={"plan_rev": rev, "patches": p})
    assert send([{"op": "remove_scene", "scene_id": "out"}]).status_code == 400
    assert send([]).status_code == 400 and send("x").status_code == 400
    assert _order() == ALL and not ui_server.EDIT_PLAN_BAK.exists()
    r = send([{"op": "remove_scene", "scene_id": "road"}, {"op": "remove_scene", "scene_id": "ghost"}]).json()
    assert len(r["applied"]) == 1 and len(r["skipped"]) == 1


def test_missing_key_and_ai_failure_are_clear(ai, monkeypatch):
    ai.answer = RuntimeError("boom api_key=AIzaSyA1234567890123456789012345678901")
    r = _ask("daha duygusal olsun")
    assert r.status_code == 502 and "AIza" not in r.text

    def no_key(settings, name=None):
        raise RuntimeError("GEMINI_API_KEY missing (add it to .env)")
    monkeypatch.setattr(providers, "get_provider", no_key)
    r = _ask("daha duygusal olsun")
    assert r.status_code == 400 and "Gemini" in r.json()["detail"]
    assert _ask("3. sahneyi sil").status_code == 200        # still works without a key
    assert _ask("  ").status_code == 400 and _ask("x" * 501).status_code == 400


def test_provider_revision_answer(provider):  # noqa: F811
    provider._clients = {0: Client(Resp('{"patches": [], "reply": "ok"}')), 1: Client()}
    assert provider.suggest_revision('say "hi" {x}', {"total_sec": 1}) == {"patches": [], "reply": "ok"}
    provider._clients[0].answer = Resp("not json")
    with pytest.raises(RuntimeError):
        provider.suggest_revision("x", {})


@pytest.mark.parametrize("text, want", [
    ("2. bölümü sil", {"t2", "sun2", "road", "bye"}), ("son bölümün tamamını çıkar", {"t2", "sun2", "road", "bye"}),
    ("remove chapter 1", {"boat", "t1", "sun1"}), ("delete the last chapter", {"t2", "sun2", "road", "bye"}),
    ("ikinci bölümdeki gün batımı sahnelerini çıkar", {"sun2"}), ("remove the sunset scenes in chapter 1", {"sun1"}),
    ("ilk bölümdeki konuşmasız sahneleri sil", {"boat", "sun1"}), ("1. bölümü kısalt", {"boat", "t1", "sun1"})])
def test_a_chapter_is_named_by_its_number(text, want):
    patches, _ = ra.parse_request(text, PLAN, ra.context({"clips": CLIPS}, {}))
    assert {p["scene_id"] for p in patches} == want


@pytest.mark.parametrize("text", [
    "2. ve 3. bölümü sil", "2. bölümdeki 3. sahneyi sil", "2. bölümü 30 saniyeye indir", "2. bölümü başa al",
    "2. bölüm başlığını sil", "2. bölümdeki yazıları sil"])
def test_a_chapter_sentence_that_is_not_certain_is_left_to_the_ai(text):
    assert ra.parse_request(text, PLAN, ra.context({"clips": CLIPS}, {})) is None


def test_a_chapter_that_is_not_there_is_said():
    with pytest.raises(ra.EditError, match="2 bölüm"):
        ra.parse_request("4. bölümü sil", PLAN, ra.context({"clips": CLIPS}, {}))


@pytest.mark.parametrize("text, want", [
    ("en uzun sahneyi kısalt", {"t1"}), ("en kısa 2 sahneyi sil", {"boat", "sun1"}), ("remove the shortest scene", {"boat"}),
    ("2. bölümdeki en uzun sahneyi sil", {"bye"}), ("en uzun iki sahneyi sil", {"t1", "bye"})])
def test_the_longest_or_shortest_scenes(text, want):
    patches, _ = ra.parse_request(text, PLAN, ra.context({"clips": CLIPS}, {}))
    assert {p["scene_id"] for p in patches} == want


@pytest.mark.parametrize("text", [
    "move the boat scenes to the end of chapter 1", "put the sunset scenes at the start of chapter 2",
    "delete the scenes where I say Phuket and not Bali", "delete the scenes where I say Phuket and shorten scene 1",
    "3. sahneyi ve Phuket dediğim sahneleri sil", "Ayşe ve Phuket dediğim sahneleri sil",
    "3 ile 5 arasını 2 saniyeye indir", "3 ile 5 arasını 1 saniye kısalt", "5. sahneden sonrasını 3 saniye yap",
    "1,5 ile 3 arasını sil", "remove the scenes with Deniz", "Denizin sahnelerini sil"])
def test_a_half_understood_sentence_is_left_to_the_ai(text):
    ctx = ra.context({"clips": {**CLIPS, "talk": {**CLIPS["talk"], "transcript_segments": [
        {"start": 13, "end": 15, "text": "Phuket çok güzel"}]}}}, {})
    assert ra.parse_request(text, PLAN, ctx) is None


@pytest.mark.parametrize("text, want", [
    ("3 ile 5 arasındaki sahneyi sil", {"t2"}), ("3 ile 5 arasındaki sahneleri sil", {"sun1", "t2", "sun2"}),
    ('3 ile 5 arasındaki sahneye "Plaj" yaz', {"t2"}), ("3 ile 5 arasını kısalt", {"sun1", "t2", "sun2"})])
def test_the_scene_between_two_others(text, want):
    patches, _ = ra.parse_request(text, PLAN, ra.context({"clips": CLIPS}, {}))
    assert {p["scene_id"] for p in patches} == want
