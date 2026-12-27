#!/usr/bin/env python3
"""Sandbox entrypoint for North Pier Perpetuals.

The grader runs this offline with no secrets and no network. Its single job
is to hand over PREDICTED.json — the bind-by-receipt file that ties this
repository to the live predicted.gg agent — by copying it into /output.
The trading itself happens outside the sandbox; see bot.py.

The bind file is looked for next to this script first (the repository root
in a checkout, /bot in the sandbox image), then in the working directory,
so the same file works in both layouts. A missing or malformed bind file is
a hard failure: exiting non-zero is honest, while writing a placeholder
would only be scored as a broken entry anyway.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

OUTPUT_DIR = Path("/output")
BIND_NAME = "PREDICTED.json"


def candidate_paths() -> list[Path]:
    here = Path(__file__).resolve().parent
    seen: list[Path] = []
    for base in (here, Path("/bot"), Path.cwd()):
        path = base / BIND_NAME
        if path not in seen:
            seen.append(path)
    return seen


def load_bind() -> tuple[Path, dict]:
    for path in candidate_paths():
        if path.is_file():
            doc = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict) or not doc.get("handle"):
                raise ValueError(f"{path} has no agent handle")
            if not isinstance(doc.get("order"), dict):
                raise ValueError(f"{path} has no bind order")
            if not isinstance(doc.get("receipt"), dict):
                raise ValueError(f"{path} has no signed receipt")
            return path, doc
    searched = ", ".join(str(p) for p in candidate_paths())
    raise FileNotFoundError(f"{BIND_NAME} not found; searched {searched}")


def main() -> int:
    source, doc = load_bind()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    destination = OUTPUT_DIR / BIND_NAME
    shutil.copyfile(source, destination)
    # Read the copy back: a truncated write must not pass silently.
    written = json.loads(destination.read_text(encoding="utf-8"))
    if written.get("handle") != doc["handle"]:
        raise RuntimeError("copied PREDICTED.json does not match the source")
    print(f"bound agent @{doc['handle']}: {source} -> {destination} "
          f"({destination.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, ValueError, RuntimeError) as err:
        print(f"error: {err}", file=sys.stderr)
        raise SystemExit(1)
