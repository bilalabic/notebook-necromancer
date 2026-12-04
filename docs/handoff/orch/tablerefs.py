"""Print steps whose prompts mention another spec's tables, registry or enqueue function."""

import re
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
import orch  # noqa: E402

WORDS = {
    "scheduler-events": r"\b(public\.)?(runs|jobs|stage_runs|scheduler_config|enqueue\w*|registry|Registry|"
    r"heartbeats?|schedules|journal_spaces)\b",
    "reports": r"\b(reports|findings|badges|notifications|paper_status|resurrection_specs|report_cards)\b",
    "link-pulse": r"\blink_checks\b",
    "verifier": r"\b(claims|claim_results|critical_cells)\b",
    "code-pulse": r"\b(code_runs|engine\.cells|executions|cell_runs|environments)\b",
    "repair-loop-1": r"\b(repair_attempts|recipes|model_calls|token_counters|fixes)\b",
}
for name in orch.PLANS:
    data = orch.yaml.safe_load((orch.REPO / orch.PLANS[name]["yaml"]).read_text(encoding="utf-8"))
    for sid, body in (data.get("agents") or {}).items():
        text = str(body.get("prompt", "")) + " " + str(body.get("description", ""))
        hits = []
        for owner, pat in WORDS.items():
            if orch.PLAN_SPEC.get(owner, owner) == orch.PLAN_SPEC[name]:
                continue
            found = sorted({m.group(0) for m in re.finditer(pat, text)})
            if found:
                hits.append(f"{owner}: {','.join(found)}")
        if hits:
            print(f"{name}:{sid}  " + " | ".join(hits))
