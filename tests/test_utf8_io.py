"""Windows guard: text files and subprocess pipes must be UTF-8 explicitly.

Before Python 3.15 the default text encoding on Windows is the ANSI code page, so a Turkish
transcript or a clip named "Şubat.mp4" crashed or was garbled there (macOS/Linux hid it).
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [*ROOT.glob("*.py"), *ROOT.glob("blocks/*.py"), *ROOT.glob("providers/*.py")]
CALL = re.compile(r"\.(read_text|write_text)\(|(?<![.\w])open\(|\btext=True\b")


def _call_text(src, start):
    """The call's full argument text: from `start` to the matching closing parenthesis."""
    depth, i = 0, src.index("(", start)
    for j in range(i, len(src)):
        depth += {"(": 1, ")": -1}.get(src[j], 0)
        if depth == 0:
            return src[start:j + 1]
    return src[start:]


def test_text_io_names_its_encoding():
    bad = []
    for f in SOURCES:
        src = f.read_text(encoding="utf-8")
        for m in CALL.finditer(src):
            line = src.count("\n", 0, m.start()) + 1
            if m.group(0) == "text=True":
                bad.append(f"{f.name}:{line} text=True (use encoding='utf-8', errors='replace')")
                continue
            call = _call_text(src, m.start())
            binary = re.search(r"""["'][rwa]b["']""", call) or "Image.open" in src[m.start() - 6:m.end()]
            if not binary and "encoding" not in call and "urlopen" not in src[m.start() - 3:m.end()]:
                bad.append(f"{f.name}:{line} {call.splitlines()[0][:60]}")
    assert not bad, "\n".join(bad)
