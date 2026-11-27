"""Copy the page-change allowlists from openframe.schemas.ops into snippet/of.js, so the server and the
browser enforce the same rules. Run after changing ops.py:

    uv run python -m openframe.tools.sync_snippet_rules
"""

from __future__ import annotations

import json
import re
import sys

from openframe.schemas.ops import snippet_rules
from openframe.settings import REPO_DIR

MARKERS = re.compile(r"/\*rules:start\*/.*?/\*rules:end\*/", re.DOTALL)


def main() -> int:
    path = REPO_DIR / "snippet" / "of.js"
    src = path.read_text(encoding="utf-8")
    if not MARKERS.search(src):
        print("rules markers not found in snippet/of.js", file=sys.stderr)
        return 1
    rules = json.dumps(snippet_rules(), separators=(",", ":"))
    path.write_text(MARKERS.sub(lambda _: f"/*rules:start*/{rules}/*rules:end*/", src), encoding="utf-8", newline="\n")
    print("snippet rules updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
