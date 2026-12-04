"""Step-level DAG for the remaining Notebook Necromancer plans (orchestrator tool, not product code).

Run with Crew's bundled Python (it has PyYAML):
  & "C:/Program Files/KiroCrew/resources/backend-dist/kirocrew-backend/python.exe" orch.py <cmd>

Commands:
  build              (re)build dag.json from the plans and the integration branches' commits;
                     keeps running/merged-step bookkeeping of an existing dag.json
  refs               print cross-spec module references found in step prompts (to check XDEPS)
  ready [N]          print up to N dispatchable steps (deps done, cross-spec plans landed, plan
                     branch open, no file overlap with running steps or with each other)
  set KEY STATE [k=v ...]   set a step's state (todo, running, review, done) and fields
  plan NAME STATE    set a plan's state (waiting, building, taskrunner, review, landing, landed)
  status             per-plan done/total, running steps, and totals
  show KEY           print one step as JSON
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml
from relax import effective_deps  # ordering-only deps of chain plans (see relax.py)

REPO = Path("C:/Users/bilal/projects/KiroWeen/notebook-necromancer")
ORCH = Path(__file__).resolve().parent
DAG = ORCH / "dag.json"

PLANS: dict[str, dict[str, Any]] = {
    "code-pulse": {
        "yaml": ".kiro/specs/code-pulse/tasks.yaml",
        "branch": "kirocrew/task/plan_1796301290726206800",
        "state": "landing",
    },
    "necromancer-mcp-1": {
        "yaml": ".kiro/specs/necromancer-mcp/tasks.part1.yaml",
        "branch": "kirocrew/task/plan_1796311212369322900",
        "state": "taskrunner",
    },
    "necromancer-mcp-2": {
        "yaml": ".kiro/specs/necromancer-mcp/tasks.part2.yaml",
        "branch": "build/necromancer-mcp-2",
        "state": "building",
        "since": "47cd200",
        # Branched from the part 1 head (47cd200) so it starts before part 1 lands; rebase it
        # with `git rebase --onto origin/main 47cd200` once PR #8 is squash-merged.
    },
    "repair-loop-1": {
        "yaml": ".kiro/specs/repair-loop/tasks.part1.yaml",
        "branch": "build/repair-loop-part1",
        "state": "building",
    },
    "repair-loop-2": {
        "yaml": ".kiro/specs/repair-loop/tasks.part2.yaml",
        "branch": "build/repair-loop-2",
        "state": "waiting",
        "after": ["repair-loop-1"],
    },
    "scheduler-events": {
        "yaml": ".kiro/specs/scheduler-events/tasks.yaml",
        "branch": "build/scheduler-events",
        "state": "building",
    },
    "link-pulse": {
        "yaml": ".kiro/specs/link-pulse/tasks.yaml",
        "branch": "build/link-pulse",
        "state": "building",
    },
    "verifier": {
        "yaml": ".kiro/specs/verifier/tasks.yaml",
        "branch": "build/verifier",
        "state": "building",
    },
    "reports": {
        "yaml": ".kiro/specs/reports/tasks.yaml",
        "branch": "build/reports",
        "state": "building",
    },
    "web-panel": {
        "yaml": ".kiro/specs/web-panel/tasks.yaml",
        "branch": "build/web-panel",
        "state": "building",
    },
}

# Module or path prefix -> plan that creates it. None: already on main.
MODULE_OWNER: dict[str, str | None] = {
    "core": None,
    "resolver": None,
    "code_pulse": "code-pulse",
    "scheduler": "scheduler-events",
    "model": "repair-loop-1",
    "repair": "repair-loop-1",
    "link_pulse": "link-pulse",
    "verifier": "verifier",
    "reports": "reports",
    "mcp_sources": "necromancer-mcp-1",
}
PLAN_SPEC = {name: Path(p["yaml"]).parent.name for name, p in PLANS.items()}

# Cross-spec prerequisites per step, checked by hand against `refs` and the plans' headers:
# the named plans must be landed on main before the step is dispatched.
XDEPS: dict[str, list[str]] = json.loads((ORCH / "xdeps.json").read_text(encoding="utf-8")) if (
    ORCH / "xdeps.json"
).is_file() else {}

PATH_RE = re.compile(
    r"(?<![\w/.-])((?:[A-Za-z_][\w.-]*)(?:/[\w.*\[\]-]+)+\.[A-Za-z0-9]+"
    r"|[\w-]+\.(?:toml|lock|json)|\.env\.example)"
)
ABBREV_RE = re.compile(r"\b([A-Z])\s*=\s*((?:services|packages|apps|supabase)/[\w/.-]+?)[,.;\s]")
PKG_DIRS = tuple(f"{m}/" for m in MODULE_OWNER) + ("mcp_sources/",)
WEB_DIRS = ("app/", "components/", "lib/", "e2e/", "tests/e2e/", "public/")
DEPS_FILES = {"pyproject.toml", "uv.lock", "package.json", "package-lock.json"}
NEGATIVE = re.compile(r"\b(never|not|nothing|no|without|don't|do not)\b", re.IGNORECASE)


def git(*args: str, cwd: Path = REPO) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    return done.stdout


def header_of(path: Path) -> str:
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("#"):
            break
        lines.append(line)
    return "\n".join(lines)


def norm_path(token: str, abbrev: dict[str, str], plan: str) -> str | None:
    token = token.strip("`'\"(),;:")
    if token == ".env.example":
        return "SHARED:env-example"
    base = token.rsplit("/", 1)[-1]
    if base in DEPS_FILES:
        return "SHARED:deps"
    if token == "docs/architecture.md":
        return "SHARED:architecture-doc"
    if token in ("scripts/verify.py", "scripts/check_kiro_dir.py", "scripts/check_line_endings.py"):
        return None  # prompts name these to run them, not to edit them
    head = token.split("/", 1)[0]
    if len(head) == 1 and head in abbrev:
        return abbrev[head] + token[1:]
    if token.startswith(PKG_DIRS):
        return "services/worker/src/necromancer_worker/" + token
    if token.startswith("tests/") and plan != "web-panel":
        return "services/worker/" + token
    if plan == "web-panel" and token.startswith(WEB_DIRS):
        return "apps/web/" + token
    if "/" in token:
        return token
    return None


def owner_of(path: str) -> str | None:
    m = re.match(r"services/worker/src/necromancer_worker/(\w+)/", path)
    if m:
        return MODULE_OWNER.get(m.group(1), None)
    if path.startswith("packages/necromancer-mcp"):
        return "necromancer-mcp-1"
    return None


def parse_plan(name: str) -> list[dict[str, Any]]:
    plan = PLANS[name]
    path = REPO / plan["yaml"]
    header = header_of(path)
    abbrev = {k: v.rstrip("/.") for k, v in ABBREV_RE.findall(header + " ")}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    steps = []
    for index, (sid, body) in enumerate((data.get("agents") or {}).items(), 1):
        prompt = str(body.get("prompt", ""))
        desc = str(body.get("description", ""))
        touched: set[str] = set()
        refs: set[str] = set()
        for sentence in re.split(r"(?<=[.;])\s+", prompt + " " + desc):
            for token in PATH_RE.findall(sentence):
                p = norm_path(token, abbrev, name)
                if p is None:
                    continue
                own = owner_of(p)
                if own is not None and own != name and not own.startswith(name.split("-")[0]):
                    if not NEGATIVE.search(sentence):
                        refs.add(f"{own} <- {token}")
                    continue
                touched.add(p)
            for mod in re.findall(r"necromancer_worker\.(\w+)", sentence):
                own = MODULE_OWNER.get(mod)
                if own and own != name and not NEGATIVE.search(sentence):
                    refs.add(f"{own} <- necromancer_worker.{mod}")
            if re.search(r"\bnecromancer_mcp\b", sentence) and not name.startswith(
                "necromancer-mcp"
            ):
                if not NEGATIVE.search(sentence):
                    refs.add("necromancer-mcp-1 <- necromancer_mcp")
        m = re.search(r"tasks\.md step (\d+)", desc)
        steps.append(
            {
                "key": f"{name}:{sid}",
                "plan": name,
                "id": sid,
                "index": index,
                "md_step": int(m.group(1)) if m else None,
                "title": desc,
                "deps": [f"{name}:{d}" for d in (body.get("depends_on") or [])],
                "files": sorted(touched),
                "refs": sorted(refs),
                "deletes_data": bool(body.get("force_approval"))
                or "data deletion" in desc.lower(),
            }
        )
    ids = {s["key"] for s in steps}
    for s in steps:
        # depends_on naming a step of an earlier part (part 2 -> part 1) is a plan-level `after`.
        s["deps"] = [d for d in s["deps"] if d in ids]
    return steps


def committed_steps(name: str, steps: list[dict[str, Any]]) -> dict[str, str]:
    """Map step key -> commit sha for steps already committed on the plan's branch."""
    branch = PLANS[name]["branch"]
    if not git("rev-parse", "--verify", "--quiet", branch).strip():
        return {}
    since = PLANS[name].get("since", "origin/main")
    log = git("log", "--format=%H%x00%s%x00%b%x1e", f"{since}..{branch}")
    by_id = {s["id"]: s["key"] for s in steps}
    by_md = {s["md_step"]: s["key"] for s in steps if s["md_step"] is not None}
    by_num = {int(m.group(1)): s["key"] for s in steps if (m := re.match(r"t(\d+)", s["id"]))}
    found: dict[str, str] = {}
    for entry in log.split("\x1e"):
        if not entry.strip():
            continue
        sha, subject, body = (entry.strip().split("\x00") + ["", ""])[:3]
        key = None
        m = re.search(r"Plan step (\S+?)\.?(\s|$)", body)
        if m and m.group(1) in by_id:
            key = by_id[m.group(1)]
        if key is None:
            m = re.search(r"tasks\.md step (\d+)", subject)
            if m:
                n = int(m.group(1))
                key = by_md.get(n) or by_num.get(n)
        if key is None:
            m = re.match(r"step (\d+):", subject)
            if m:
                key = next((s["key"] for s in steps if s["index"] == int(m.group(1))), None)
        if key and key not in found:
            found[key] = sha
    return found


def load() -> dict[str, Any]:
    if DAG.is_file():
        return json.loads(DAG.read_text(encoding="utf-8"))
    return {"plans": {}, "steps": {}}


def save(dag: dict[str, Any]) -> None:
    DAG.write_text(json.dumps(dag, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def build() -> None:
    old = load()
    dag: dict[str, Any] = {"plans": {}, "steps": {}}
    for name, plan in PLANS.items():
        prev = old["plans"].get(name, {})
        dag["plans"][name] = {**plan, **{k: v for k, v in prev.items() if k in ("state",)}}
        steps = parse_plan(name)
        done = committed_steps(name, steps)
        for s in steps:
            prev_s = old["steps"].get(s["key"], {})
            s["xdeps"] = XDEPS.get(s["key"], [])
            s["state"] = prev_s.get("state", "todo")
            for field in ("builder", "slot", "commit", "note", "base"):
                if field in prev_s:
                    s[field] = prev_s[field]
            if s["key"] in done:
                s["state"] = "done"
                s["commit"] = done[s["key"]]
            dag["steps"][s["key"]] = s
    for key, s in old["steps"].items():
        if key not in dag["steps"] and s.get("title") == "review fix":
            dag["steps"][key] = s  # ad-hoc review-fix steps are not in any plan file
    save(dag)
    status(dag)


def landed(dag: dict[str, Any], plan: str) -> bool:
    return dag["plans"][plan]["state"] == "landed"


def ready(dag: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    steps = dag["steps"]
    busy: set[str] = set()
    for s in steps.values():
        if s["state"] == "running":
            busy.update(s["files"])
    # Longest chain of not-done steps below each step: dispatch the critical path first.
    children: dict[str, list[str]] = {k: [] for k in steps}
    last_of: dict[str, list[str]] = {}
    for k, s in steps.items():
        for d in s["deps"]:
            children.setdefault(d, []).append(k)
    # A step waiting for plan P to land hangs below P's leaf steps (cross-spec critical path).
    has_child = {d for s in steps.values() for d in s["deps"]}
    for k, s in steps.items():
        if k not in has_child:
            last_of.setdefault(s["plan"], []).append(k)
    for k, s in steps.items():
        for p in s["xdeps"] + dag["plans"][s["plan"]].get("after", []):
            for leaf in last_of.get(p, []):
                children.setdefault(leaf, []).append(k)
    depth: dict[str, int] = {}

    def chain(k: str) -> int:
        if k not in depth:
            depth[k] = 1 + max((chain(c) for c in children.get(k, [])), default=0)
        return depth[k]

    out = []
    order = sorted(steps.values(), key=lambda s: (-chain(s["key"]), s["plan"], s["index"]))
    for s in order:
        plan = dag["plans"][s["plan"]]
        if s["state"] != "todo" or plan["state"] != "building":
            continue
        if not all(steps[d]["state"] == "done" for d in effective_deps(steps, s)):
            continue
        if not all(landed(dag, p) for p in s["xdeps"] + plan.get("after", [])):
            continue
        if busy & set(s["files"]):
            continue
        out.append(s)
        busy.update(s["files"])
        if len(out) >= limit:
            break
    return out


def status(dag: dict[str, Any]) -> None:
    total = done = 0
    for name, plan in dag["plans"].items():
        steps = [s for s in dag["steps"].values() if s["plan"] == name]
        d = sum(s["state"] == "done" for s in steps)
        run = [s["id"] for s in steps if s["state"] == "running"]
        total += len(steps)
        done += d
        print(f"{name:18} {plan['state']:10} {d:3}/{len(steps):<3} running: {', '.join(run) or '-'}")
    running = sum(s["state"] == "running" for s in dag["steps"].values())
    print(f"TOTAL {done}/{total} steps done, {running} builders running")


WT = Path("C:/Users/bilal/workspace/necro-wt")
INTEGRATION_WT = {
    "code-pulse": WT / "code-pulse",
    "repair-loop-1": WT / "repair-loop-part1",
    "repair-loop-2": WT / "repair-loop-2",
    "necromancer-mcp-2": WT / "necromancer-mcp-2",
    "verifier": WT / "verifier",
    "scheduler-events": WT / "scheduler-events",
    "link-pulse": WT / "link-pulse",
    "reports": WT / "reports",
    "web-panel": WT / "web-panel",
}


def step_branch(key: str) -> str:
    plan, sid = key.split(":", 1)
    return f"step/{plan}/{sid}"


def dispatch(dag: dict[str, Any], key: str, slot: int) -> None:
    s = dag["steps"][key]
    plan = dag["plans"][s["plan"]]
    tree = WT / f"slot{slot}"
    if git("status", "--porcelain", cwd=tree).strip():
        raise SystemExit(f"slot{slot} is not clean")
    head = git("rev-parse", plan["branch"]).strip()
    done = subprocess.run(
        ["git", "checkout", "-q", "-B", step_branch(key), head], cwd=tree, check=False
    )
    if done.returncode != 0:
        raise SystemExit(f"checkout failed in slot{slot}")
    s.update(state="running", slot=str(slot), base=head)
    save(dag)
    print(f"{key} -> slot{slot} at {head[:9]} ({step_branch(key)})")


def merge(dag: dict[str, Any], key: str) -> None:
    """Bring a finished step's commits onto its plan's integration branch."""
    s = dag["steps"][key]
    tree = INTEGRATION_WT[s["plan"]]
    branch = step_branch(key)
    base = s["base"]
    commits = git("rev-list", "--reverse", f"{base}..{branch}").split()
    if not commits:
        raise SystemExit(f"{key}: no commits on {branch}")
    head = git("rev-parse", "HEAD", cwd=tree).strip()
    if head == base:
        ok = subprocess.run(["git", "merge", "-q", "--ff-only", branch], cwd=tree, check=False)
        how = "fast-forward (tree already verified by the builder)"
    else:
        ok = subprocess.run(["git", "cherry-pick", *commits], cwd=tree, check=False)
        how = "cherry-pick onto a newer head (verify needed)"
        if ok.returncode != 0:
            subprocess.run(["git", "cherry-pick", "--abort"], cwd=tree, check=False)
            raise SystemExit(f"{key}: cherry-pick conflicted; aborted")
    if ok.returncode != 0:
        raise SystemExit(f"{key}: merge failed")
    s.update(state="done", commit=git("rev-parse", "HEAD", cwd=tree).strip())
    save(dag)
    print(f"{key}: {how}; integration head {s['commit'][:9]}")


SHARED_NAMES = {
    "SHARED:deps": "the pyproject.toml / uv.lock (or package.json / package-lock.json) the step names",
    "SHARED:env-example": ".env.example",
    "SHARED:architecture-doc": "docs/architecture.md",
}


def brief(dag: dict[str, Any], key: str) -> str:
    s = dag["steps"][key]
    plan = dag["plans"][s["plan"]]
    files = [SHARED_NAMES.get(f, f) for f in s["files"]] or ["(only files this step creates)"]
    extra = ""
    if s["deletes_data"]:
        extra = (
            "\nThis step adds data-deletion code: delete exactly what the design names, nothing "
            "more, and put `Data-deletion step.` in the commit body."
        )
    return (
        "You are necro-builder. First read the step brief "
        "C:\\Users\\bilal\\workspace\\necro-wt\\_orch\\step-brief.md and follow it exactly.\n\n"
        f"WORKTREE: C:\\Users\\bilal\\workspace\\necro-wt\\slot{s['slot']}\n"
        f"BRANCH: {step_branch(key)} (at {s['base'][:9]}, the head of {plan['branch']})\n"
        f"PLAN: {plan['yaml']}\n"
        f"STEP: {s['id']} ({s['title']})\n"
        f"OWNED FILES: {'; '.join(files)}\n"
        f"Verify command: python C:\\Users\\bilal\\workspace\\necro-wt\\_orch\\verify_db.py auto{extra}\n"
        "Stop after this one step and report as the brief says."
    )


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "build":
        build()
        return 0
    dag = load()
    if cmd == "refs":
        for name in PLANS:
            for s in parse_plan(name):
                if s["refs"]:
                    print(f"{s['key']}: {'; '.join(s['refs'])}")
    elif cmd == "ready":
        for s in ready(dag, int(args[0]) if args else 8):
            print(f"{s['key']}\t{', '.join(s['files'])}")
    elif cmd == "running":
        print(sum(s["state"] == "running" for s in dag["steps"].values()))
    elif cmd == "set":
        s = dag["steps"][args[0]]
        s["state"] = args[1]
        for kv in args[2:]:
            k, v = kv.split("=", 1)
            s[k] = v
        save(dag)
    elif cmd == "plan":
        dag["plans"][args[0]]["state"] = args[1]
        save(dag)
    elif cmd == "status":
        status(dag)
    elif cmd == "dispatch":
        dispatch(dag, args[0], int(args[1]))
    elif cmd == "merge":
        merge(dag, args[0])
    elif cmd == "brief":
        print(brief(dag, args[0]))
    elif cmd == "adhoc":
        # adhoc KEY SLOT BASE file1 file2 ...: a fix step outside the plans (review blockers).
        plan, sid = args[0].split(":", 1)
        dag["steps"][args[0]] = {
            "key": args[0], "plan": plan, "id": sid, "index": 999, "md_step": None,
            "title": "review fix", "deps": [], "xdeps": [], "files": sorted(args[3:]),
            "refs": [], "deletes_data": False, "state": "running", "slot": args[1],
            "base": args[2],
        }
        save(dag)
    elif cmd == "slots":
        used = {s.get("slot") for s in dag["steps"].values() if s["state"] == "running"}
        print(" ".join(str(k) for k in range(1, 9) if str(k) not in used))
    elif cmd == "show":
        print(json.dumps(dag["steps"][args[0]], indent=1))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
