"""Telegram sender shared by the 15-minute status and the orchestrator's instant alerts.

HTML parse mode, link previews off, inline URL buttons, photos and albums. The bot token comes
from TELEGRAM_BOT_TOKEN (process env, then the Windows user env); it is never printed or logged.

Library: send_text, send_photo, send_album, plus link helpers (pr, commit, run, branch, compare).

CLI (run with Crew's bundled Python, cwd anywhere):
  telegram.py landing  --plan TEXT --pr N --sha SHA [--run ID] [--note TEXT]
  telegram.py pr-opened --pr N --title TEXT [--note TEXT]
  telegram.py merged   --pr N --title TEXT [--sha SHA]
  telegram.py block    --plan TEXT --pr N --count N --reasons "a;b;c"
  telegram.py ask      --action TEXT --why TEXT [--command TEXT] [--url URL]
  telegram.py ci-fail  --run ID [--note TEXT]
  telegram.py photo    --path FILE --caption TEXT [--pr N] [--sha SHA]
  telegram.py album    --paths F1,F2,... --caption TEXT [--pr N]   (up to 4 images)
  telegram.py text     --html TEXT

Screenshots: only image files under the repo's docs/assets, apps/web or a Playwright output
folder are sent, never a file whose name mentions env, secret, key or token. Text that leaves
(log lines, captions) is masked for token-like values first.
"""

from __future__ import annotations

import argparse
import html
import json
import mimetypes
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

CHAT_ID = "7585904126"
REPO = "bilalabic/notebook-necromancer"
GH = f"https://github.com/{REPO}"
API = "https://api.telegram.org/bot{token}/{method}"
LOG = Path(__file__).resolve().parent.parent / "telegram.log"
ALLOWED_IMAGE_ROOTS = ("docs/assets", "apps/web", "test-results", "playwright-report")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
SECRETISH_NAME = re.compile(r"env|secret|key|token|password|credential", re.IGNORECASE)
SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"\d{8,10}:[A-Za-z0-9_\-]{30,}"),  # Telegram bot token
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}"),
    re.compile(r"(?i)\b([A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)[A-Z0-9_]*\s*[=:]\s*)\S+"),
    re.compile(r"postgres(?:ql)?://[^\s:@]+:[^\s@]+@"),
]


# ---------------------------------------------------------------- helpers


def esc(text: str) -> str:
    return html.escape(text, quote=False)


def mask(text: str) -> str:
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.groups() else "") + "***", text)
    return text


def a(url: str, label: str) -> str:
    return f'<a href="{html.escape(url, quote=True)}">{esc(label)}</a>'


def pr_url(n: int | str) -> str:
    return f"{GH}/pull/{n}"


def commit_url(sha: str) -> str:
    return f"{GH}/commit/{sha}"


def run_url(run_id: int | str) -> str:
    return f"{GH}/actions/runs/{run_id}"


def branch_url(name: str) -> str:
    return f"{GH}/tree/{name}"


def pr(n: int | str) -> str:
    return a(pr_url(n), f"PR #{n}")


def commit(sha: str) -> str:
    return a(commit_url(sha), sha[:7])


def run(run_id: int | str, label: str) -> str:
    return a(run_url(run_id), label)


def branch(name: str) -> str:
    return a(branch_url(name), name)


def buttons(*rows: list[tuple[str, str]]) -> dict[str, Any]:
    return {"inline_keyboard": [[{"text": t, "url": u} for t, u in row] for row in rows if row]}


def log(message: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(f"{stamp} {message}\n")


def token() -> str:
    value = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not value and sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value = str(winreg.QueryValueEx(key, "TELEGRAM_BOT_TOKEN")[0])
        except OSError:
            value = ""
    return value.strip()


def gh_json(*args: str) -> Any:
    done = subprocess.run(
        ["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if done.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed")
    return json.loads(done.stdout) if done.stdout.strip().startswith(("{", "[")) else done.stdout


# ---------------------------------------------------------------- transport


def _call(method: str, data: bytes, content_type: str) -> dict[str, Any]:
    bot = token()
    if not bot:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    url = API.format(token=bot, method=method)
    last = ""
    for attempt in range(4):
        request = urllib.request.Request(url, data=data, headers={"Content-Type": content_type})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                answer = json.loads(response.read().decode("utf-8"))
            if answer.get("ok"):
                return answer
            last = str(answer.get("description", "not ok"))
            break
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")[:300]
            last = f"HTTP {error.code}: {body}"
            if error.code < 500 and error.code != 429:
                break
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last = type(error).__name__
        time.sleep(2**attempt * 3)
    raise RuntimeError(last.replace(bot, "<token>"))


def _json_call(method: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _call(method, json.dumps(payload).encode("utf-8"), "application/json")


def _multipart(fields: dict[str, str], files: dict[str, Path]) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    out: list[bytes] = []
    for name, value in fields.items():
        out.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                   .encode() + value.encode("utf-8") + b"\r\n")
    for name, path in files.items():
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        out.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                   f"filename=\"{path.name}\"\r\nContent-Type: {mime}\r\n\r\n".encode()
                   + path.read_bytes() + b"\r\n")
    out.append(f"--{boundary}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={boundary}"


def _check_image(path: Path) -> Path:
    resolved = path.resolve()
    parts = resolved.as_posix()
    if resolved.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError(f"not an image: {resolved.name}")
    if SECRETISH_NAME.search(resolved.name):
        raise ValueError(f"refused (name looks sensitive): {resolved.name}")
    if not any(f"/{root}/" in parts for root in ALLOWED_IMAGE_ROOTS):
        raise ValueError(f"refused (outside the screenshot folders): {resolved}")
    return resolved


def send_text(text: str, markup: dict[str, Any] | None = None) -> int:
    payload: dict[str, Any] = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
                               "link_preview_options": {"is_disabled": True}}
    if markup:
        payload["reply_markup"] = markup
    message_id = int(_json_call("sendMessage", payload)["result"]["message_id"])
    log(f"sendMessage {message_id}")
    return message_id


def send_photo(path: Path, caption: str, markup: dict[str, Any] | None = None) -> int:
    image = _check_image(path)
    fields = {"chat_id": CHAT_ID, "caption": mask(caption), "parse_mode": "HTML"}
    if markup:
        fields["reply_markup"] = json.dumps(markup)
    body, ctype = _multipart(fields, {"photo": image})
    message_id = int(_call("sendPhoto", body, ctype)["result"]["message_id"])
    log(f"sendPhoto {message_id} {image.name}")
    return message_id


def send_album(paths: list[Path], caption: str) -> list[int]:
    images = [_check_image(p) for p in paths[:4]]
    if len(images) < 2:
        raise ValueError("an album needs 2 to 4 images")
    media = []
    for i, image in enumerate(images):
        item: dict[str, Any] = {"type": "photo", "media": f"attach://p{i}"}
        if i == 0:
            item.update(caption=mask(caption), parse_mode="HTML")
        media.append(item)
    fields = {"chat_id": CHAT_ID, "media": json.dumps(media)}
    body, ctype = _multipart(fields, {f"p{i}": img for i, img in enumerate(images)})
    result = _call("sendMediaGroup", body, ctype)["result"]
    ids = [int(m["message_id"]) for m in result]
    log(f"sendMediaGroup {ids}")
    return ids


# ---------------------------------------------------------------- alerts


def alert_landing(plan: str, pr_n: int, sha: str, run_id: str | None, note: str) -> int:
    text = (f"✅ <b>Main'e girdi:</b> {esc(plan)} · {pr(pr_n)} · {commit(sha)}"
            + (f"\n{esc(note)}" if note else ""))
    row = [("PR'ı aç", pr_url(pr_n)), ("Diff", f"{pr_url(pr_n)}/files")]
    row.append(("CI", run_url(run_id) if run_id else f"{GH}/actions?query=branch%3Amain"))
    return send_text(text, buttons(row))


def alert_pr_opened(pr_n: int, title: str, note: str) -> int:
    text = f"🔀 <b>PR açıldı:</b> {pr(pr_n)} · {esc(title)}" + (f"\n{esc(note)}" if note else "")
    return send_text(text, buttons([("PR'ı aç", pr_url(pr_n)), ("Diff", f"{pr_url(pr_n)}/files"),
                                    ("CI", f"{pr_url(pr_n)}/checks")]))


def alert_merged(pr_n: int, title: str, sha: str | None) -> int:
    text = f"🔀 <b>PR birleşti:</b> {pr(pr_n)} · {esc(title)}" + (f" · {commit(sha)}" if sha else "")
    return send_text(text, buttons([("PR'ı aç", pr_url(pr_n))]))


def alert_block(plan: str, pr_n: int, count: int, reasons: list[str]) -> int:
    lines = [f"⛔ <b>Review BLOCK:</b> {esc(plan)} · {pr(pr_n)} · {count} kritik hata, düzeltiliyor"]
    lines += [f"• {esc(mask(r))}" for r in reasons[:5]]
    return send_text("\n".join(lines), buttons([("PR'ı aç", pr_url(pr_n)),
                                                ("Diff", f"{pr_url(pr_n)}/files"),
                                                ("CI", f"{pr_url(pr_n)}/checks")]))


def alert_ask(action: str, why: str, command: str | None, url: str | None) -> int:
    text = f"🙋 <b>Senden bekleniyor:</b> {esc(action)}"
    if command:
        text += f"\n<pre>{esc(command)}</pre>"
    text += f"\n<i>Neden:</i> {esc(why)}"
    return send_text(text, buttons([("Talimat", url)]) if url else None)


RELEVANT = re.compile(r"(?i)error|fail|exception|traceback|assert|exit code|denied|refused")
TIMESTAMP = re.compile(r"^\S+\t\S+\t\d{4}-\d{2}-\d{2}T[\d:.]+Z\s?")


def alert_ci_fail(run_id: str, note: str) -> int:
    meta = gh_json("run", "view", run_id, "--repo", REPO, "--json",
                   "name,headSha,headBranch,url,jobs")
    failed = [j for j in meta["jobs"] if j.get("conclusion") == "failure"]
    job = failed[0]["name"] if failed else "?"
    step = next((s["name"] for j in failed for s in j.get("steps", [])
                 if s.get("conclusion") == "failure"), "?")
    raw = gh_json("run", "view", run_id, "--repo", REPO, "--log-failed")
    lines = [TIMESTAMP.sub("", line) for line in str(raw).splitlines()]
    hits = [i for i, line in enumerate(lines) if RELEVANT.search(line)]
    if hits:
        end = min(len(lines), hits[-1] + 3)
        chunk = lines[max(0, end - 15):end]
    else:
        chunk = lines[-15:]
    tail = mask("\n".join(chunk))[-3000:]
    text = (f"🔴 <b>{esc(meta['name'])} kırmızı:</b> {esc(meta['headBranch'])} · "
            f"{commit(meta['headSha'])}\n<b>İş:</b> {esc(job)} · <b>Adım:</b> {esc(step)}"
            + (f"\n{esc(note)}" if note else "") + f"\n<pre>{esc(tail)}</pre>")
    return send_text(text, buttons([("Log", meta["url"]), ("Commit", commit_url(meta["headSha"]))]))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("landing")
    p.add_argument("--plan", required=True)
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--run")
    p.add_argument("--note", default="")
    p = sub.add_parser("pr-opened")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--note", default="")
    p = sub.add_parser("merged")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--sha")
    p = sub.add_parser("block")
    p.add_argument("--plan", required=True)
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--count", type=int, required=True)
    p.add_argument("--reasons", required=True)
    p = sub.add_parser("ask")
    p.add_argument("--action", required=True)
    p.add_argument("--why", required=True)
    p.add_argument("--command")
    p.add_argument("--url")
    p = sub.add_parser("ci-fail")
    p.add_argument("--run", required=True)
    p.add_argument("--note", default="")
    p = sub.add_parser("photo")
    p.add_argument("--path", required=True)
    p.add_argument("--caption", required=True)
    p.add_argument("--pr", type=int)
    p.add_argument("--sha")
    p = sub.add_parser("album")
    p.add_argument("--paths", required=True)
    p.add_argument("--caption", required=True)
    p = sub.add_parser("text")
    p.add_argument("--html", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "landing":
            out: Any = alert_landing(args.plan, args.pr, args.sha, args.run, args.note)
        elif args.cmd == "pr-opened":
            out = alert_pr_opened(args.pr, args.title, args.note)
        elif args.cmd == "merged":
            out = alert_merged(args.pr, args.title, args.sha)
        elif args.cmd == "block":
            out = alert_block(args.plan, args.pr, args.count,
                              [r.strip() for r in args.reasons.split(";") if r.strip()])
        elif args.cmd == "ask":
            out = alert_ask(args.action, args.why, args.command, args.url)
        elif args.cmd == "ci-fail":
            out = alert_ci_fail(args.run, args.note)
        elif args.cmd == "photo":
            row = []
            if args.pr:
                row.append(("PR'ı aç", pr_url(args.pr)))
            if args.sha:
                row.append(("Commit", commit_url(args.sha)))
            out = send_photo(Path(args.path), args.caption, buttons(row) if row else None)
        elif args.cmd == "album":
            out = send_album([Path(x) for x in args.paths.split(",")], args.caption)
        else:
            out = send_text(args.html)
    except (RuntimeError, ValueError, OSError) as error:
        log(f"{args.cmd} failed: {error}")
        print(f"failed: {error}")
        return 1
    print(f"sent {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
