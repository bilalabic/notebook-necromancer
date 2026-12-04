"""Create and configure the Vercel project for apps/web, then set its environment variables.

Three steps, each a dry run unless `--apply` is given:
  project  create the project (or update its settings): root directory apps/web, framework
           Next.js, Node 24 (the version CI uses), repository linked to GitHub.
  env      set the environment variables from the local environment through the Vercel CLI.
           Values go to the CLI on stdin, never on a command line.
  verify   read the project back and compare it with the settings above (read only).

Only NEXT_PUBLIC_SUPABASE_URL, NEXT_PUBLIC_SUPABASE_ANON_KEY and NEXT_PUBLIC_SITE_URL may
reach the browser (tech.md). Every other variable is stored as sensitive and has no
NEXT_PUBLIC_ prefix.

Environment: VERCEL_TOKEN (required), VERCEL_SCOPE (team slug, optional), and the variable
values listed in ENV_VARS (the `source` names; missing optional ones are skipped).

Usage:
  python scripts/deploy/vercel_setup.py project [--apply]
  python scripts/deploy/vercel_setup.py env [--apply]
  python scripts/deploy/vercel_setup.py verify
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

VERCEL_CLI = "vercel@68.5.0"
API = "https://api.vercel.com"
DEFAULT_PROJECT = "notebook-necromancer"
GITHUB_REPO = "bilalabic/notebook-necromancer"
ROOT_DIRECTORY = "apps/web"
FRAMEWORK = "nextjs"
NODE_VERSION = "24.x"
PRODUCTION_BRANCH = "main"
HTTP_TIMEOUT_S = 30
BROWSER_SAFE = frozenset(
    {"NEXT_PUBLIC_SUPABASE_URL", "NEXT_PUBLIC_SUPABASE_ANON_KEY", "NEXT_PUBLIC_SITE_URL"}
)


@dataclass(frozen=True)
class EnvVar:
    """One Vercel variable: its name there, the local variables it may come from, its kind."""

    name: str
    sources: tuple[str, ...]
    public: bool = False
    required: bool = True


ENV_VARS: tuple[EnvVar, ...] = (
    EnvVar("NEXT_PUBLIC_SUPABASE_URL", ("NEXT_PUBLIC_SUPABASE_URL", "SUPABASE_URL"), public=True),
    EnvVar(
        "NEXT_PUBLIC_SUPABASE_ANON_KEY",
        ("NEXT_PUBLIC_SUPABASE_ANON_KEY", "SUPABASE_ANON_KEY"),
        public=True,
    ),
    EnvVar("NEXT_PUBLIC_SITE_URL", ("NEXT_PUBLIC_SITE_URL",), public=True),
    EnvVar("SUPABASE_SERVICE_ROLE_KEY", ("SUPABASE_SERVICE_ROLE_KEY",)),
    EnvVar("ORCID_CLIENT_ID", ("ORCID_CLIENT_ID",)),
    EnvVar("ORCID_CLIENT_SECRET", ("ORCID_CLIENT_SECRET",)),
    EnvVar("REMOVAL_IP_SALT", ("REMOVAL_IP_SALT",)),
    EnvVar("ORCID_BASE_URL", ("ORCID_BASE_URL",), required=False),
)


class DeployError(Exception):
    """A precondition failed. The message never contains a secret value."""


Http = Callable[[str, str, dict[str, Any] | None, str], tuple[int, dict[str, Any]]]


def resolve_values(env: Mapping[str, str]) -> tuple[dict[str, str], list[str]]:
    """Pick each variable's value from the environment; return (values, missing required names).

    Refuses a configuration that would put a server-only secret in the browser bundle.
    """
    values: dict[str, str] = {}
    missing: list[str] = []
    for var in ENV_VARS:
        if var.name.startswith("NEXT_PUBLIC_") and var.name not in BROWSER_SAFE:
            raise DeployError(f"{var.name} is not allowed in the browser bundle")
        if not var.public and var.name.startswith("NEXT_PUBLIC_"):
            raise DeployError(f"{var.name} is server-only but has the NEXT_PUBLIC_ prefix")
        value = next((env[s] for s in var.sources if env.get(s)), "")
        if value:
            values[var.name] = value
        elif var.required:
            missing.append(var.name)
    secret = values.get("SUPABASE_SERVICE_ROLE_KEY")
    if secret is not None:
        for name in BROWSER_SAFE:
            if values.get(name) == secret:
                raise DeployError(f"{name} holds the service role key; it must stay server-only")
    return values, missing


def env_add_command(npx: str, var: EnvVar, project: str, scope: str | None) -> list[str]:
    """CLI call that adds one production variable; the value is passed on stdin."""
    command = [
        npx,
        "--yes",
        VERCEL_CLI,
        "env",
        "add",
        var.name,
        "--environment",
        "production",
        "--force",
        "--yes",
        "--no-sensitive" if var.public else "--sensitive",
        "--project",
        project,
    ]
    if scope:
        command += ["--scope", scope]
    return command


def project_body(project: str) -> dict[str, Any]:
    """Settings for a new project (POST /v11/projects; nodeVersion is rejected on POST)."""
    return {
        "name": project,
        "framework": FRAMEWORK,
        "rootDirectory": ROOT_DIRECTORY,
        "gitRepository": {"type": "github", "repo": GITHUB_REPO},
    }


def project_patch(project: str) -> dict[str, Any]:
    """Settings for an existing project (PATCH /v9/projects/<name>)."""
    body = project_body(project)
    del body["name"], body["gitRepository"]
    body["nodeVersion"] = NODE_VERSION
    return body


def drift(project: Mapping[str, Any]) -> list[str]:
    """Differences between a project read back from Vercel and the intended settings."""
    link = project.get("link") or {}
    checks = {
        "rootDirectory": (project.get("rootDirectory"), ROOT_DIRECTORY),
        "framework": (project.get("framework"), FRAMEWORK),
        "nodeVersion": (project.get("nodeVersion"), NODE_VERSION),
        # Vercel may return "owner/name" or only "name"; compare the name.
        "link.repo": (str(link.get("repo") or "").split("/")[-1], GITHUB_REPO.split("/")[1]),
        "link.productionBranch": (link.get("productionBranch"), PRODUCTION_BRANCH),
    }
    return [f"{k}: is {got!r}, want {want!r}" for k, (got, want) in checks.items() if got != want]


def api_call(
    method: str, path: str, body: dict[str, Any] | None, token: str
) -> tuple[int, dict[str, Any]]:
    """One Vercel REST call. Returns (status, parsed JSON); never raises on an HTTP status."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    parsed = json.loads(raw) if raw else {}
    return status, parsed if isinstance(parsed, dict) else {}


def team_query(scope: str | None) -> str:
    return f"?slug={urllib.parse.quote(scope)}" if scope else ""


def ensure_project(project: str, scope: str | None, http: Http, token: str, *, apply: bool) -> int:
    """Create the project, or patch it when it exists. Dry run prints the intended settings."""
    query = team_query(scope)
    print(f"project: {project} on team {scope or '(personal account)'}")
    print(f"project: settings {json.dumps(project_patch(project), sort_keys=True)}")
    print(f"project: repository {GITHUB_REPO}, production branch {PRODUCTION_BRANCH}")
    if not apply:
        print("project: dry run, nothing sent (use --apply)")
        return 0
    project_path = f"/v9/projects/{urllib.parse.quote(project)}{query}"
    status, found = http("GET", project_path, None, token)
    if status == 404:
        status, found = http("POST", f"/v11/projects{query}", project_body(project), token)
        if status in (200, 201):
            status, found = http("PATCH", project_path, project_patch(project), token)
        action = "created"
    elif status == 200:
        status, found = http("PATCH", project_path, project_patch(project), token)
        action = "updated"
    else:
        action = "read"
    if status not in (200, 201):
        message = (found.get("error") or {}).get("message", "no message")
        print(f"project: Vercel answered {status} ({message})", file=sys.stderr)
        return 1
    print(f"project: {action}")
    return 0


def set_env(
    values: Mapping[str, str],
    project: str,
    scope: str | None,
    run: Callable[[Sequence[str], str], int],
    npx: str,
    *,
    apply: bool,
) -> int:
    """Set every available variable for production. Prints names only."""
    failed = 0
    for var in ENV_VARS:
        if var.name not in values:
            print(f"env: {var.name}: skipped (no local value)")
            continue
        kind = "public" if var.public else "sensitive"
        if not apply:
            print(f"env: {var.name}: would set ({kind})")
            continue
        code = run(env_add_command(npx, var, project, scope), values[var.name])
        print(f"env: {var.name}: {'set' if code == 0 else 'FAILED'} ({kind})")
        failed += code != 0
    if not apply:
        print("env: dry run, nothing sent (use --apply)")
    return 1 if failed else 0


def run_with_stdin(command: Sequence[str], value: str) -> int:
    """Run the CLI with `value` on stdin; its output is not echoed."""
    result = subprocess.run(
        list(command),
        input=value,
        text=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0:
        print(
            result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "", file=sys.stderr
        )
    return result.returncode


def verify(project: str, scope: str | None, http: Http, token: str) -> int:
    status, found = http(
        "GET", f"/v9/projects/{urllib.parse.quote(project)}{team_query(scope)}", None, token
    )
    if status != 200:
        print(f"verify: Vercel answered {status}", file=sys.stderr)
        return 1
    problems = drift(found)
    for line in problems:
        print(f"verify: DIFFERS {line}")
    if not problems:
        print("verify: project settings match")
    return 1 if problems else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("step", choices=("project", "env", "verify"))
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--project", default=DEFAULT_PROJECT)
    args = parser.parse_args(argv)
    scope = os.environ.get("VERCEL_SCOPE") or None
    token = os.environ.get("VERCEL_TOKEN", "")
    try:
        if not token and (args.apply or args.step == "verify"):
            raise DeployError("set VERCEL_TOKEN first")
        if args.step == "project":
            return ensure_project(args.project, scope, api_call, token, apply=args.apply)
        if args.step == "verify":
            return verify(args.project, scope, api_call, token)
        values, missing = resolve_values(os.environ)
        if missing and args.apply:
            raise DeployError("set these environment variables first: " + ", ".join(missing))
        for name in missing:
            print(f"env: {name}: MISSING (required before --apply)")
        npx = shutil.which("npx")
        if npx is None:
            raise DeployError("npx not found on PATH (install Node.js 24)")
        return set_env(values, args.project, scope, run_with_stdin, npx, apply=args.apply)
    except DeployError as error:
        print(f"vercel_setup: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
