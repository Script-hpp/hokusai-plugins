"""Write index.json, the list that Hokusai reads: every plugin with its version, tag and checksums.

Run it after each change, commit, and set the tag that it prints. Hokusai loads the files from that tag.
"""

import hashlib
import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ("plugin.toml", "plugin.py")


def index() -> str:
    out = []
    for f in sorted(ROOT.glob("*/plugin.toml")):
        m = tomllib.loads(f.read_text(encoding="utf-8"))
        assert m["name"] == f.parent.name, f"{f}: the name must be the name of the folder"
        out.append({**{k: m[k] for k in ("name", "title", "about", "rights", "version", "api")}, "tag": f"{m['name']}-{m['version']}",
                    "sha256": {n: hashlib.sha256((f.parent / n).read_bytes()).hexdigest() for n in FILES}})
    return json.dumps({"plugins": out}, indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    file, new = ROOT / "index.json", index()
    if "--check" in sys.argv:
        sys.exit(0 if file.read_text(encoding="utf-8") == new else "index.json is old. Run: python tools/index.py")
    file.write_text(new, encoding="utf-8", newline="\n")
    print("tags:", *(p["tag"] for p in json.loads(new)["plugins"]))
