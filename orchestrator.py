#!/usr/bin/env python3
"""Orchestrator: runs the blocks listed in a mode's pipeline. Uses zero LLM tokens.

Usage: python orchestrator.py --mode cinematic_vlog --input /path/to/videos
"""
import argparse
import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent
WORKSPACE = ROOT / "workspace"


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def init_index():
    """Create workspace/media_index.json if missing, then load it."""
    WORKSPACE.mkdir(exist_ok=True)
    path = WORKSPACE / "media_index.json"
    if not path.exists():
        path.write_text(json.dumps({"clips": {}}, indent=2))
        print(f"[orchestrator] initialized {path.relative_to(ROOT)}")
    return path, load_json(path)


def load_block(name):
    """Import blocks/<name>.py, or return None if it doesn't exist yet."""
    if not (ROOT / "blocks" / f"{name}.py").exists():
        return None
    return importlib.import_module(f"blocks.{name}")


def main():
    ap = argparse.ArgumentParser(description="AI Video Studio orchestrator")
    ap.add_argument("--mode", required=True, help="mode id, e.g. cinematic_vlog")
    ap.add_argument("--input", required=True, help="folder with raw videos")
    args = ap.parse_args()

    sys.path.insert(0, str(ROOT))
    mode_file = ROOT / "modes" / f"{args.mode}.json"
    if not mode_file.exists():
        sys.exit(f"[orchestrator] mode not found: {mode_file}")
    input_dir = Path(args.input).expanduser()
    if not input_dir.is_dir():
        sys.exit(f"[orchestrator] input folder not found: {input_dir}")

    settings, mode = load_json(ROOT / "settings.json"), load_json(mode_file)
    index_path, index = init_index()

    for name in mode["pipeline"]:
        block = load_block(name)
        if block is None:
            print(f"[orchestrator] skipping '{name}' (not implemented yet)")
            continue
        print(f"[orchestrator] running '{name}'")
        index = block.run(settings, mode, input_dir, WORKSPACE, index)
        # Save after each block so progress survives a later failure.
        index_path.write_text(json.dumps(index, indent=2, ensure_ascii=False))

    print(f"[orchestrator] done: {len(index['clips'])} clip(s) in media_index.json")


if __name__ == "__main__":
    main()
