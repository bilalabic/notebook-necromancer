"""Tests for the scheduler's compose services: one per pool, each with an environment allow-list."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKERS = ("worker", "worker-verifier", "worker-repairer")
SERVICES = (*WORKERS, "intake")


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    data = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def env_of(compose: dict[str, Any], name: str) -> dict[str, str]:
    environment = compose["services"][name]["environment"]
    assert isinstance(environment, dict), "environment must be a mapping (an explicit allow-list)"
    return {str(key): str(value) for key, value in environment.items()}


def names_with(env: dict[str, str], prefix: str) -> set[str]:
    return {name for name in env if name.startswith(prefix)}


def test_the_four_services_exist_and_share_the_worker_image(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9: one service per pool plus the intake, built the same way."""
    services = compose["services"]
    for name in SERVICES:
        assert name in services
        assert services[name]["image"] == "notebook-necromancer/worker:local"
        assert services[name]["build"] == services["worker"]["build"]
    build = services["worker"]["build"]
    assert build["context"] == "./services/worker"
    assert build["additional_contexts"] == {"necromancer_mcp": "./packages/necromancer-mcp"}


def test_every_pool_runs_the_scheduler_cli(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R3.1: the image entrypoint is replaced by the scheduler command."""
    services = compose["services"]
    for name in WORKERS:
        assert services[name]["entrypoint"] == []
        assert services[name]["command"] == [
            "python",
            "-m",
            "necromancer_worker.scheduler",
            "worker",
        ]
    assert services["intake"]["entrypoint"] == []
    assert services["intake"]["command"] == [
        "python",
        "-m",
        "necromancer_worker.scheduler",
        "serve-intake",
    ]


def test_pools_are_named_by_the_environment(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9: NECRO_WORKER_POOL is fixed per service."""
    assert env_of(compose, "worker")["NECRO_WORKER_POOL"] == "general"
    assert env_of(compose, "worker-verifier")["NECRO_WORKER_POOL"] == "verifier"
    assert env_of(compose, "worker-repairer")["NECRO_WORKER_POOL"] == "repairer"


def test_no_worker_or_intake_service_has_env_file(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9: a shared env_file would hand every key to every service."""
    for name in SERVICES:
        assert "env_file" not in compose["services"][name], name


def test_allow_list_entries_are_substitutions_or_known_literals(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9: every variable is NAME: ${NAME:-...} or a fixed setting."""
    literals = {
        "NECRO_WORKER_POOL",
        "NECRO_BLOB_STORES",
        "NECRO_GATE_URL",
        "NECRO_EGRESS_URL",
        "SCHEDULER_INTAKE_BIND",
    }
    for name in SERVICES:
        for key, value in env_of(compose, name).items():
            if key in literals:
                continue
            assert value.startswith("${" + key + ":-"), (name, key)


def test_model_keys_only_in_verifier_and_repairer(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9: only the two pools that call a model hold OPENAI_*."""
    for name in SERVICES:
        keys = names_with(env_of(compose, name), "OPENAI_")
        if name in ("worker-verifier", "worker-repairer"):
            assert {"OPENAI_API_KEY_PUBLIC", "OPENAI_API_KEY_PRIVATE"} <= keys, name
        else:
            assert keys == set(), name


def test_model_prices_forwarded_only_to_model_calling_pools(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9 and repair-loop R18.4: MODEL_PRICES_JSON reaches only
    worker-verifier and worker-repairer in both root and EC2 production compose files."""
    prod = yaml.safe_load(
        (ROOT / "scripts" / "deploy" / "ec2" / "docker-compose.prod.yml").read_text(
            encoding="utf-8"
        )
    )
    assert isinstance(prod, dict)
    for label, data in (("root", compose), ("prod", prod)):
        for name in SERVICES:
            env = env_of(data, name)
            if name in ("worker-verifier", "worker-repairer"):
                assert env.get("MODEL_PRICES_JSON") == "${MODEL_PRICES_JSON:-}", (label, name)
            else:
                assert "MODEL_PRICES_JSON" not in env, (label, name)


@pytest.mark.parametrize("name", ["worker", "intake"])
def test_general_worker_and_intake_have_no_reporter_side_variables(
    compose: dict[str, Any], name: str
) -> None:
    """Covers scheduler-events R16.9, R21.5: no reporter, verifier or repairer DSN, no reports
    store and no notification secret outside the verifier."""
    env = env_of(compose, name)
    for forbidden in (
        "NECRO_DB_URL_REPORTER",
        "NECRO_DB_URL_VERIFIER",
        "NECRO_DB_URL_REPAIRER",
        "TELEGRAM_BOT_TOKEN",
        "SLACK_WEBHOOK_URL",
    ):
        assert forbidden not in env, (name, forbidden)
    assert names_with(env, "NECRO_BLOB_REPORTS_") == set()
    assert "reports" not in env["NECRO_BLOB_STORES"].split(",")


def test_the_general_worker_holds_its_pool_table_row(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9: DSNs of scheduler, resolver, link-pulse, code-pulse."""
    env = env_of(compose, "worker")
    assert names_with(env, "NECRO_DB_URL_") == {
        "NECRO_DB_URL_SCHEDULER",
        "NECRO_DB_URL_RESOLVER",
        "NECRO_DB_URL_LINK_PULSE",
        "NECRO_DB_URL_CODE_PULSE",
    }
    assert env["NECRO_BLOB_STORES"] == "main,paper_texts"
    assert names_with(env, "NECRO_BLOB_PAPER_TEXTS_")
    assert env["NECRO_GATE_URL"] == "http://gate:2375"
    assert env["NECRO_EGRESS_URL"] == "http://egress:3128"


def test_only_the_verifier_has_reporter_variables(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9: reporter DSN, reports store and notification secrets."""
    env = env_of(compose, "worker-verifier")
    assert names_with(env, "NECRO_DB_URL_") == {
        "NECRO_DB_URL_VERIFIER",
        "NECRO_DB_URL_REPORTER",
    }
    assert names_with(env, "NECRO_BLOB_REPORTS_")
    assert "TELEGRAM_BOT_TOKEN" in env
    assert env["NECRO_BLOB_STORES"] == "main,paper_texts,reports"
    for name in ("worker", "worker-repairer", "intake"):
        other = env_of(compose, name)
        assert "NECRO_DB_URL_REPORTER" not in other
        assert "TELEGRAM_BOT_TOKEN" not in other


def test_the_repairer_has_no_paper_text_no_reports_and_few_dsns(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9: necro-rules 2 and 4 hold physically for the repairer."""
    env = env_of(compose, "worker-repairer")
    assert names_with(env, "NECRO_DB_URL_") == {
        "NECRO_DB_URL_REPAIRER",
        "NECRO_DB_URL_CODE_PULSE",
        "NECRO_DB_URL_LINK_PULSE",
    }
    assert names_with(env, "NECRO_BLOB_PAPER_TEXTS_") == set()
    assert names_with(env, "NECRO_BLOB_REPORTS_") == set()
    assert env["NECRO_BLOB_STORES"] == "main"
    assert "NECRO_DB_URL_SCHEDULER" not in env
    assert "TELEGRAM_BOT_TOKEN" not in env


def test_intake_publishes_loopback_and_binds_all_interfaces_inside(
    compose: dict[str, Any],
) -> None:
    """Covers scheduler-events R16.1: published on 127.0.0.1 only, bound to 0.0.0.0 inside."""
    intake = compose["services"]["intake"]
    assert intake["ports"] == ["127.0.0.1:8085:8085"]
    env = env_of(compose, "intake")
    assert env["SCHEDULER_INTAKE_BIND"] == "0.0.0.0:8085"
    assert "SUBMISSION_WEBHOOK_SECRET" in env
    assert "NECRO_DB_URL_SCHEDULER" in env
    assert env["NECRO_BLOB_STORES"] == "main,paper_texts"


def test_the_webhook_secret_belongs_to_the_intake_only(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9: no worker holds the submission webhook secret."""
    for name in WORKERS:
        assert "SUBMISSION_WEBHOOK_SECRET" not in env_of(compose, name), name


def test_no_socket_and_no_index_network_for_the_new_services(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.1, R21.5: only the gate mounts the socket; necro_index is
    the egress proxy's alone."""
    for name in SERVICES:
        service = compose["services"][name]
        assert not any("docker.sock" in str(volume) for volume in service.get("volumes", []))
        assert "necro_index" not in service["networks"]
    assert compose["services"]["intake"]["networks"] == ["default"]
    assert "volumes" not in compose["services"]["intake"]


def test_control_network_membership(compose: dict[str, Any]) -> None:
    """Covers scheduler-events R16.9: worker and worker-repairer start sandboxes through the gate;
    the verifier and the intake do not join necro_control."""
    services = compose["services"]
    assert "necro_control" in services["worker"]["networks"]
    assert "necro_control" in services["worker-repairer"]["networks"]
    assert "necro_control" not in services["worker-verifier"]["networks"]
    assert "necro_control" not in services["intake"]["networks"]


def test_the_sandbox_service_is_built_for_the_host_architecture_only(
    compose: dict[str, Any],
) -> None:
    """Covers scheduler-events R16.9: the compose edit leaves the sandbox service as it was."""
    sandbox = compose["services"]["sandbox"]
    assert "platforms" not in sandbox["build"]
    assert "platform" not in sandbox
    assert sandbox["image"] == "notebook-necromancer/sandbox:py3.12"
    assert sandbox["network_mode"] == "none"
