"""Which plan-internal dependencies are ordering only (the step's prompt never uses them)?

A dependency D of step S is REAL when S's prompt names one of D's module stems (as a word or as
`pkg/stem` / `pkg.stem`), D's step number ("step N"), or D's migration file. Otherwise it is
ordering only, and S may start before D is merged, as long as their files do not overlap
(ready() already checks overlap with running steps). Imported by orch.py; run directly to print
the relaxed dependencies for the chain plans.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

RELAX_PLANS = {"verifier", "reports", "scheduler-events"}
# Integration steps assemble earlier modules: they keep every dependency.
STRICT_WORDS = ("wiring", "stage", "cli", "end-to-end", "boundaries", "worker", "builder",
                "executor", "router", "rf0", "parity", "adapters", "delivery", "outbox")
DAG = Path(__file__).resolve().parent / "dag.json"


def stems(step: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for path in step["files"]:
        name = path.rsplit("/", 1)[-1]
        if name.startswith("test_") or name.startswith("SHARED:"):
            continue
        stem = name.split(".", 1)[0]
        if stem and stem != "__init__":
            out.add(stem)
    return out


def is_real(step: dict[str, Any], dep: dict[str, Any]) -> bool:
    # Migrations apply in order and later code reads their tables: always real.
    if any(f.endswith(".sql") for f in dep["files"]):
        return True
    text = step.get("prompt", "")
    for stem in stems(dep):
        if re.search(rf"(?<![\w-]){re.escape(stem)}(?![\w-])", text):
            return True
    number = dep.get("md_step") or dep.get("index")
    if number and re.search(rf"\b(step|steps|task|tasks)\s+{number}\b", text, re.IGNORECASE):
        return True
    return False


def effective_deps(steps: dict[str, Any], step: dict[str, Any]) -> list[str]:
    """Deps that must be done before `step` starts (all of them outside RELAX_PLANS)."""
    if step["plan"] not in RELAX_PLANS or any(w in step["id"] for w in STRICT_WORDS):
        return list(step["deps"])
    keep: list[str] = []
    for d in step["deps"]:
        dep = steps[d]
        if dep["state"] == "done" or is_real(step, dep):
            keep.append(d)
        else:
            # Ordering only: still wait for whatever the dropped step really needed and S uses.
            keep += [x for x in effective_deps(steps, dep) if is_real(step, steps[x])]
    return sorted(set(keep))


if __name__ == "__main__":
    dag = json.loads(DAG.read_text(encoding="utf-8"))
    steps = dag["steps"]
    for key, s in sorted(steps.items(), key=lambda kv: (kv[1]["plan"], kv[1]["index"])):
        if s["plan"] not in RELAX_PLANS or s["state"] != "todo":
            continue
        dropped = sorted(set(s["deps"]) - set(effective_deps(steps, s)))
        if dropped:
            waiting = [d for d in effective_deps(steps, s) if steps[d]["state"] != "done"]
            tag = "READY" if not waiting else "waits " + ", ".join(w.split(":")[1] for w in waiting)
            print(f"{key}: drops {', '.join(d.split(':')[1] for d in dropped)} -> {tag}")
