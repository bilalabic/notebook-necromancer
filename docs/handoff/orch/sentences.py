"""Print the sentences of given steps that match a pattern: sentences.py PATTERN plan:step ..."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import orch  # noqa: E402

pattern = re.compile(sys.argv[1])
for key in sys.argv[2:]:
    plan, sid = key.split(":", 1)
    data = orch.yaml.safe_load((orch.REPO / orch.PLANS[plan]["yaml"]).read_text(encoding="utf-8"))
    body = data["agents"][sid]
    text = " ".join(str(body.get("prompt", "")).split())
    hits = [s for s in re.split(r"(?<=[.;])\s+", text) if pattern.search(s)]
    print(f"== {key}")
    for s in hits:
        print("   " + s[:260])
