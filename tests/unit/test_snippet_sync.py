import json
import re

from openframe.schemas.ops import snippet_rules
from openframe.settings import REPO_DIR


def test_snippet_enforces_the_same_allowlists_as_the_server() -> None:
    src = (REPO_DIR / "snippet" / "of.js").read_text(encoding="utf-8")
    match = re.search(r"/\*rules:start\*/(.*?)/\*rules:end\*/", src, re.DOTALL)
    assert match, "rules markers missing from snippet/of.js"
    assert json.loads(match.group(1)) == snippet_rules(), "run: uv run python -m openframe.tools.sync_snippet_rules"
