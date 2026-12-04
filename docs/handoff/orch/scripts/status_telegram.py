"""Post the Notebook Necromancer build status to Telegram. No model is involved.

Reads the orchestrator DAG (_orch/dag.json), git, gh and Kiro Crew's sub-agent tombstones,
builds the Turkish status in the agreed layout and posts it through the Telegram Bot API.

  python status_telegram.py            build and send
  python status_telegram.py --dry-run  build and print, send nothing, keep the state file

The bot token comes from TELEGRAM_BOT_TOKEN (process env, then the Windows user env); it is
never printed or logged. State between runs lives in _orch/status_state.json. Open asks for
Bilal are lines in _orch/asks.txt (one per line, "Yok" when the file is empty or missing).
Windows Task Scheduler runs this every 15 minutes (task "NecroStatusTelegram").
"""

from __future__ import annotations

import html
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import telegram as tg  # noqa: E402  shared sender: HTML, links, buttons, photos

ORCH = Path(__file__).resolve().parent.parent
DAG = ORCH / "dag.json"
STATE = ORCH / "status_state.json"
ASKS = ORCH / "asks.txt"
LOG = ORCH / "status_telegram.log"
REPO = Path("C:/Users/bilal/projects/KiroWeen/notebook-necromancer")
GH_REPO = "bilalabic/notebook-necromancer"
SUBAGENTS = Path.home() / ".kiro" / "crew" / "subagents"
PARENT_SESSION = "dashboard:chat-21-1796252918"
CHAT_ID = "7585904126"
BUDGET = 1300.0
BUDGET_START = 1796320200.0  # 2026-12-03 evening: when the 1,300-credit night budget was set
WINDOW_S = 15 * 60

DESC = {
    "worker-foundation": "temel altyapı",
    "resolver": "kaynak bulucu",
    "link-pulse": "link kontrolü",
    "code-pulse": "notebook çalıştırma",
    "repair-loop": "onarım döngüsü",
    "verifier": "doğrulayıcı",
    "reports": "raporlar",
    "scheduler-events": "zamanlayıcı ve bildirimler",
    "necromancer-mcp": "MCP sunucusu",
    "web-panel": "panel",
}
ALREADY_ON_MAIN = ("worker-foundation", "resolver")  # landed before the DAG existed


def log(message: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(f"{stamp} {message}\n")


def run(*args: str, cwd: Path = REPO) -> str:
    try:
        done = subprocess.run(
            list(args), cwd=cwd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", check=False, timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout if done.returncode == 0 else ""


def spec_of(plan: str) -> str:
    head, _, tail = plan.rpartition("-")
    return head if tail.isdigit() and head else plan


class Names:
    """Plan names with their Turkish meaning in parentheses on first mention only."""

    def __init__(self) -> None:
        self.seen: set[str] = set()

    def __call__(self, spec: str) -> str:
        if spec in self.seen or spec not in DESC:
            return spec
        self.seen.add(spec)
        return f"{spec} ({DESC[spec]})"


def bar(fraction: float, width: int = 10) -> str:
    filled = max(0, min(width, round(fraction * width)))
    return "▓" * filled + "░" * (width - filled)


def when(moment: datetime, now: datetime) -> str:
    days = (moment.date() - now.date()).days
    clock = moment.strftime("%H:%M")
    if days == 0:
        return f"bugün ~{clock}"
    if days == 1:
        return f"yarın ~{clock}"
    return f"{moment.strftime('%d.%m')} ~{clock}"


def commit_times(dag: dict[str, Any]) -> list[float]:
    """Committer times of the done steps' commits: when each step landed on its plan branch."""
    shas = [str(s["commit"]) for s in dag["steps"].values()
            if s["state"] == "done" and s.get("commit")]
    if not shas:
        return []
    out = run("git", "log", "--no-walk=unsorted", "--ignore-missing", "--format=%ct", *shas)
    return [float(x) for x in out.split() if x.isdigit()]


def rate(times: list[float], start: float, end: float) -> float:
    return sum(start <= t < end for t in times) / ((end - start) / 3600)


def pace_from_samples(samples: list[list[float]], now: float) -> tuple[float | None, float | None]:
    """Steps per hour in the last hour and the hour before, from the (time, done) samples this
    script stores on every run. Most steps are marked done by hand, so commit times miss them."""

    def at(moment: float) -> list[float] | None:
        near = [s for s in samples if abs(s[0] - moment) <= 600]
        return min(near, key=lambda s: abs(s[0] - moment)) if near else None

    current = samples[-1] if samples else None
    hour_ago, two_ago = at(now - 3600), at(now - 7200)
    last = (current[1] - hour_ago[1]) * 3600 / (current[0] - hour_ago[0]) \
        if current and hour_ago and current[0] > hour_ago[0] else None
    prev = (hour_ago[1] - two_ago[1]) * 3600 / (hour_ago[0] - two_ago[0]) \
        if hour_ago and two_ago and hour_ago[0] > two_ago[0] else None
    return last, prev


def credits_used() -> float:
    total = 0.0
    if not SUBAGENTS.is_dir():
        return total
    for tomb in SUBAGENTS.glob("*/tombstone.json"):
        try:
            data = json.loads(tomb.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("parent_session") != PARENT_SESSION:
            continue
        if float(data.get("started") or 0) < BUDGET_START:
            continue
        total += float(data.get("credits") or 0)
    return total


def prs(since_iso: str) -> tuple[list[str], list[str]]:
    opened = run("gh", "pr", "list", "--repo", GH_REPO, "--state", "open", "--json",
                 "number,title")
    merged = run("gh", "pr", "list", "--repo", GH_REPO, "--state", "merged", "--search",
                 f"merged:>={since_iso}", "--json", "number,title")
    def fmt(raw: str) -> list[str]:
        try:
            return [f"{tg.pr(p['number'])} {html.escape(p['title'])}"
                    for p in json.loads(raw or "[]")]
        except ValueError:
            return []
    return fmt(opened), fmt(merged)


def main_ci() -> str:
    raw = run("gh", "run", "list", "--repo", GH_REPO, "--branch", "main", "--limit", "6",
              "--json", "databaseId,name,status,conclusion")
    try:
        runs = json.loads(raw or "[]")
    except ValueError:
        return ""
    seen: dict[str, str] = {}
    for r in runs:
        if r["name"] in seen:
            continue
        state = r["conclusion"] or r["status"]
        mark = {"success": "✅", "failure": "🔴"}.get(state, "⏳")
        seen[r["name"]] = f"{mark} {tg.run(r['databaseId'], r['name'])}"
    return " · ".join(seen.values())


def build(state: dict[str, Any], now_ts: float) -> tuple[str, dict[str, Any]]:
    dag = json.loads(DAG.read_text(encoding="utf-8"))
    now = datetime.fromtimestamp(now_ts)
    steps = list(dag["steps"].values())
    total = len(steps)
    done = sum(s["state"] == "done" for s in steps)
    running = [s for s in steps if s["state"] == "running"]
    held = [s for s in steps if s["state"] in ("review", "blocked")]

    samples: list[list[float]] = [x for x in state.get("samples", []) if x[0] > now_ts - 86400]
    samples.append([now_ts, float(done)])
    last_done = int(state.get("last_done", done))
    last_ts = float(state.get("last_ts", now_ts - WINDOW_S))

    per_spec: dict[str, list[int]] = {}
    landed_specs: list[str] = list(ALREADY_ON_MAIN)
    for name, plan in dag["plans"].items():
        spec = spec_of(name)
        own = [s for s in steps if s["plan"] == name]
        counts = per_spec.setdefault(spec, [0, 0, 0])
        counts[0] += sum(s["state"] == "done" for s in own)
        counts[1] += len(own)
        counts[2] += sum(s["state"] == "running" for s in own)
    for spec in per_spec:
        plans = [p for n, p in dag["plans"].items() if spec_of(n) == spec]
        if plans and all(p["state"] == "landed" for p in plans):
            landed_specs.append(spec)

    name = Names()
    lines = [f"🧟 <b>Necromancer · Durum raporu</b>  <i>{now:%H:%M}</i>", ""]
    lines.append("📊 <b>Genel ilerleme</b>")
    lines.append(f"{bar(done / total if total else 0)} %{round(100 * done / total) if total else 0}"
                 f" · {done}/{total} adım (+{done - last_done}, son 15 dk)")
    times = commit_times(dag)
    sample_rate = pace_from_samples(samples, now_ts)
    now_pace = sample_rate[0] if sample_rate[0] is not None else rate(times, now_ts - 3600, now_ts)
    before = sample_rate[1] if sample_rate[1] is not None else rate(
        times, now_ts - 2 * 3600, now_ts - 3600)
    if now_pace == 0:
        now_pace = rate(times, now_ts - 3 * 3600, now_ts)  # quiet hour: use the 3-hour average
    lines.append(f"Hız: {now_pace:.0f} adım/saat (son 1 saat) · önceki saat {before:.0f}")

    lines += ["", "✅ <b>Tamamlananlar</b>"]
    lines.append("- " + ", ".join(name(s) for s in landed_specs) + " main'de")
    last_sha = state.get("main_sha", "")
    main_sha = run("git", "rev-parse", "main").strip()
    if last_sha and main_sha and last_sha != main_sha:
        log_out = run("git", "log", "--first-parent", "--format=%H%x09%s", f"{last_sha}..{main_sha}")
        new = []
        for line in log_out.splitlines()[:3]:
            sha, _, subject = line.partition("\t")
            if sha:
                new.append(f"{tg.commit(sha)} {html.escape(subject)}")
        if new:
            lines.append("- Main'e yeni girenler: " + "; ".join(new))
    ci = main_ci()
    if ci:
        lines.append(f"- Main CI: {ci}")

    lines += ["", f"⚙️ <b>Şu an çalışanlar</b> ({len(running)} builder)"]
    active = [(spec, c) for spec, c in per_spec.items() if spec not in landed_specs]
    for spec, (d, t, r) in sorted(active, key=lambda x: -x[1][2]):
        tail = f" · {r} builder" if r else ""
        lines.append(f"- {name(spec)}: {d}/{t} adım{tail}")

    since_iso = datetime.fromtimestamp(last_ts).strftime("%Y-%m-%dT%H:%M:%S")
    opened, merged = prs(since_iso)
    lines += ["", "🔀 <b>PR'lar</b>"]
    lines.append("- Açık: " + (", ".join(opened) if opened else "yok"))
    if merged:
        lines.append("- Birleşen (son 15 dk): " + ", ".join(merged))

    asks = []
    if ASKS.is_file():
        asks = [x.strip() for x in ASKS.read_text(encoding="utf-8").splitlines() if x.strip()]
    lines += ["", "🙋 <b>Senden beklenenler</b>"]
    lines += [f"- {html.escape(a)}" for a in asks] or ["- Yok"]

    used = credits_used()
    hours_left: float | None = None
    if now_pace > 0:
        hours_left = (total - done) / now_pace
    warn = []
    groups: dict[tuple[str, str], list[str]] = {}
    for s in held:
        text = str(s.get("note_tr") or {"review": "düzeltme bekliyor"}.get(s["state"], "bloklandı"))
        groups.setdefault((spec_of(s["plan"]), text), []).append(s["id"].split("-")[0])
    for (spec, text), ids in groups.items():
        warn.append(f"- {name(spec)} {', '.join(ids)}: {html.escape(text)}")
    spent_h = max(0.25, (now_ts - BUDGET_START) / 3600)
    if hours_left is not None:
        projected = used + used / spent_h * hours_left
        if projected > BUDGET:
            warn.append(f"- Kredi tahmini bütçeyi aşıyor: ~{projected:.0f} / {BUDGET:.0f}")
    lines += ["", "⚠️ <b>Dikkat</b>"]
    lines += warn[:4] or ["- Sorun yok"]

    lines.append("")
    if hours_left is not None:
        eta = now + timedelta(hours=hours_left)
        lines.append(f"🎯 <b>Tahmini bitiş</b>: {when(eta, now)} (gerçek hıza göre)")
    else:
        lines.append("🎯 <b>Tahmini bitiş</b>: hız ölçülüyor")
    lines.append(f"💳 Kredi: ~{used:.0f} kullanıldı / ~{max(0.0, BUDGET - used):.0f} kalan"
                 " (alt ajanlar; ana oturum hariç)")

    new_state = {"last_done": done, "last_ts": now_ts, "main_sha": main_sha or last_sha,
                 "samples": samples}
    return "\n".join(lines), new_state


def main(argv: list[str]) -> int:
    dry = "--dry-run" in argv
    state: dict[str, Any] = {}
    if STATE.is_file():
        try:
            state = json.loads(STATE.read_text(encoding="utf-8"))
        except ValueError:
            state = {}
    text, new_state = build(state, time.time())
    if dry:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        print(text)
        return 0
    try:
        message_id = tg.send_text(text)  # HTML, link previews off, text only
    except RuntimeError as error:
        log(f"send failed: {error}")
        return 1
    STATE.write_text(json.dumps(new_state) + "\n", encoding="utf-8")
    log(f"sent message {message_id} ({new_state['last_done']} steps done)")
    print(f"sent message {message_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
