"""Tests for scheduler.logs."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest

from necromancer_worker.core.blobstore import InvalidBlobKey, MemoryBlobStore
from necromancer_worker.core.logging import clear_secrets, register_secret_values
from necromancer_worker.core.settings import Secret
from necromancer_worker.scheduler.logs import (
    LogLocation,
    capture,
    job_log_key,
    log_key,
    log_store_for,
)
from necromancer_worker.scheduler.types import Pool

RUN_ID = "0b6f3c1e-1111-4222-8333-444455556666"
JOB_ID = "9a8b7c6d-1111-4222-8333-444455556666"


@pytest.fixture(autouse=True)
def _clean_secrets() -> Iterator[None]:
    clear_secrets()
    yield
    clear_secrets()


@pytest.fixture
def logger() -> Iterator[logging.Logger]:
    log = logging.getLogger("necromancer_worker.test_scheduler_logs")
    log.setLevel(logging.DEBUG)
    log.propagate = False
    yield log
    for handler in list(log.handlers):
        log.removeHandler(handler)


def test_log_keys_live_under_the_run_prefix() -> None:
    """Covers scheduler-events R4.3, R21.5: stage logs are stored at logs/<run_id>/<stage>.log."""
    assert log_key(RUN_ID, "running") == f"logs/{RUN_ID}/running.log"
    assert log_key(RUN_ID, "claim_mapping") == f"logs/{RUN_ID}/claim_mapping.log"


def test_job_log_key_has_no_run() -> None:
    """Covers scheduler-events R4.3: a job with no run logs under logs/jobs/<job_id>/."""
    assert job_log_key(JOB_ID, "resolve_target") == f"logs/jobs/{JOB_ID}/resolve_target.log"


@pytest.mark.parametrize("name", ["", "a/b", "UPPER", "..", "x y"])
def test_log_key_rejects_bad_names(name: str) -> None:
    """Covers scheduler-events R4.3: a name cannot escape the run's prefix."""
    with pytest.raises((ValueError, InvalidBlobKey)):
        log_key(RUN_ID, name)
    with pytest.raises((ValueError, InvalidBlobKey)):
        job_log_key(JOB_ID, name)


def test_log_store_follows_the_pool() -> None:
    """Covers scheduler-events R21.5: verifier logs go to reports, all others to main."""
    assert log_store_for(Pool.VERIFIER) == "reports"
    assert log_store_for(Pool.GENERAL) == "main"
    assert log_store_for(Pool.REPAIRER) == "main"


def test_capture_writes_records_and_returns_the_location(logger: logging.Logger) -> None:
    """Covers scheduler-events R4.3: the text lands at the key and the row gets store and key."""
    store = MemoryBlobStore()
    key = log_key(RUN_ID, "running")
    before = list(logger.handlers)
    with capture(logger, store, key, store_name=log_store_for(Pool.GENERAL)) as location:
        logger.info("cell %d finished", 3)
        logger.warning("slow cell")
    assert location == LogLocation(store="main", key=key)
    text = store.get(key).decode("utf-8")
    assert "INFO necromancer_worker.test_scheduler_logs cell 3 finished\n" in text
    assert "WARNING necromancer_worker.test_scheduler_logs slow cell\n" in text
    assert text.endswith("\n")
    assert logger.handlers == before


def test_second_capture_of_the_same_stage_appends(logger: logging.Logger) -> None:
    """Covers scheduler-events R4.3: a later row of the same stage appends to the same object."""
    store = MemoryBlobStore()
    key = log_key(RUN_ID, "repairing")
    with capture(logger, store, key, store_name="main"):
        logger.info("first attempt")
    with capture(logger, store, key, store_name="main"):
        logger.info("second attempt")
    lines = store.get(key).decode("utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0].endswith("first attempt")
    assert lines[1].endswith("second attempt")
    assert store.list_prefix(f"logs/{RUN_ID}/") == [key]


def test_append_adds_a_newline_after_an_unterminated_object(logger: logging.Logger) -> None:
    """Covers scheduler-events R4.3: appended text never joins the last existing line."""
    store = MemoryBlobStore()
    key = log_key(RUN_ID, "running")
    store.put(key, b"old line without newline")
    with capture(logger, store, key, store_name="main"):
        logger.info("new line")
    lines = store.get(key).decode("utf-8").splitlines()
    assert lines[0] == "old line without newline"
    assert lines[1].endswith("new line")


def test_verifier_pool_capture_goes_to_the_reports_store(logger: logging.Logger) -> None:
    """Covers scheduler-events R21.5: verifying logs use reports, running logs use main."""
    stores = {"main": MemoryBlobStore(), "reports": MemoryBlobStore()}
    for pool, stage in ((Pool.VERIFIER, "verifying"), (Pool.GENERAL, "running")):
        name = log_store_for(pool)
        with capture(logger, stores[name], log_key(RUN_ID, stage), store_name=name) as location:
            logger.info("%s done", stage)
        assert location.store == name
    assert stores["reports"].list_prefix("") == [f"logs/{RUN_ID}/verifying.log"]
    assert stores["main"].list_prefix("") == [f"logs/{RUN_ID}/running.log"]


def test_registered_secret_is_masked(logger: logging.Logger) -> None:
    """Covers scheduler-events R4.3: a registered secret never reaches the log object."""
    secret = "sk-synthetic-secret-value"
    register_secret_values([Secret(secret)])
    store = MemoryBlobStore()
    key = log_key(RUN_ID, "running")
    with capture(logger, store, key, store_name="main"):
        logger.info("calling with %s", secret)
        logger.info("literal %s", secret)
        try:
            raise RuntimeError(f"failed with {secret}")
        except RuntimeError:
            logger.exception("boom")
    text = store.get(key).decode("utf-8")
    assert secret not in text
    assert "***" in text
    assert "boom" in text


def test_secret_registered_during_capture_is_masked_on_write(logger: logging.Logger) -> None:
    """Covers scheduler-events R4.3: text is masked again when written."""
    secret = "tok-registered-late"
    store = MemoryBlobStore()
    key = log_key(RUN_ID, "running")
    with capture(logger, store, key, store_name="main"):
        logger.info("value %s", secret)
        register_secret_values([Secret(secret)])
    assert secret not in store.get(key).decode("utf-8")


def test_text_is_written_when_the_body_raises(logger: logging.Logger) -> None:
    """Covers scheduler-events R4.3: a failing stage still leaves its log."""
    store = MemoryBlobStore()
    key = log_key(RUN_ID, "running")
    before = list(logger.handlers)
    with pytest.raises(RuntimeError), capture(logger, store, key, store_name="main"):
        logger.error("about to fail")
        raise RuntimeError("stage crashed")
    assert "about to fail" in store.get(key).decode("utf-8")
    assert logger.handlers == before


def test_empty_capture_still_creates_the_object() -> None:
    """Covers scheduler-events R4.3: the key recorded on the row always exists."""
    store = MemoryBlobStore()
    key = log_key(RUN_ID, "link_check")
    with capture(
        logging.getLogger("necromancer_worker.test_scheduler_logs_empty"),
        store,
        key,
        store_name="main",
    ):
        pass
    assert store.get(key) == b""
