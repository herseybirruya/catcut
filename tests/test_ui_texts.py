"""UI strings (ui/index.html): every key exists in both languages, raw values never reach the page."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).resolve().parent.parent / "ui" / "index.html").read_text(encoding="utf-8")
TABLE = HTML[HTML.index("const L = {"):HTML.index("let LANG =")]
node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


def run_js(code):
    out = subprocess.run(["node", "-"], input=code, capture_output=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def func(name):
    """Source of a top-level `function name(...) {...}` or `const name = ...` of the page."""
    m = re.search(rf"^(?:function {name}\(.*?^}}|const {name} = .*?;)$", HTML, re.S | re.M)
    assert m, f"{name} not found in ui/index.html"
    return m.group(0)


def test_every_used_key_is_defined():
    defined = set(re.findall(r"(?:^|[,{\s])(\w+): \[", TABLE))
    used = set(re.findall(r"""\bt\("(\w+)"\s*[,)]""", HTML))
    used |= set(re.findall(r'data-i(?:-title|-aria|-ph|html)?="(\w+)"', HTML))
    assert used - defined == set()


@node
def test_every_text_has_two_languages():
    bad = run_js(TABLE + "\nconsole.log(JSON.stringify(Object.keys(L).filter(k => "
                 "!(Array.isArray(L[k]) && L[k].length === 2 && L[k].every(x => typeof x === 'string' && x)))))")
    assert bad == []


@node
@pytest.mark.parametrize("raw,key", [
    ("GEMINI_API_KEY missing (add it to .env)", "aw_r_nokey"),
    ("AI edit plan failed: m: 400 INVALID_ARGUMENT. API key not valid.", "aw_r_badkey"),
    ("AI edit plan failed: m: 403 PERMISSION_DENIED", "aw_r_badkey"),
    ("Gemini quota/rate limit reached on all 1 API key(s) for m (429 RESOURCE_EXHAUSTED).", "aw_r_quota"),
    ("AI edit plan failed: m: 503 UNAVAILABLE", "aw_r_busy"),
    ("AI edit plan failed: m: [Errno 11001] getaddrinfo failed", "aw_r_net"),
    ("AI edit plan failed: m: JSON cut off at max_output_tokens (9,000 chars)", "aw_r_answer"),
    ("something nobody has seen before", "aw_r_other"),
])
def test_fallback_reason_is_explained(raw, key):
    assert run_js(func("awReasonKey") + f"\nconsole.log(JSON.stringify(awReasonKey({json.dumps(raw)})))") == key


@node
@pytest.mark.parametrize("title,shown", [("Chapter 1", ""), ("Bölüm 2", ""), ("Sahil: ilk gün", ": Sahil: ilk gün"), ("", "")])
def test_generic_chapter_title_is_not_repeated(title, shown):
    assert run_js(func("chapTitle") + f"\nconsole.log(JSON.stringify(chapTitle({json.dumps(title)})))") == shown
