"""CLI entry point for the verifier stage, claim-mapping job and confidential cleanup.

Covers verifier R14, R16 (design.md, Stages; DC8).

Usage:
    python -m necromancer_worker.verifier claim_mapping [--fixtures <dir>] [run_cli options]
    python -m necromancer_worker.verifier verifying [--fixtures <dir>] [run_cli options]
    python -m necromancer_worker.verifier confidential_cleanup [--fixtures <dir>]
        --run <run_id> --paper <paper_id>

The leading selector picks the stage or job function. ``claim_mapping`` and ``verifying`` run
through ``core.stage.run_cli("verifying", fn, rest)`` and print one JSON line; ``--fixtures <dir>``
is parsed before ``run_cli`` and replaces external ports with synthetic JSON fixtures.
``confidential_cleanup`` prints the ``CleanupCounts`` as one JSON line.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import tarfile
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, cast

import psycopg

from necromancer_worker.core.blobstore import (
    MemoryBlobStore,
    UnknownBlobStore,
    blobstore_named,
    make_blobstores,
)
from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.db import DbConfigError
from necromancer_worker.core.settings import SettingsError, WorkerSettings
from necromancer_worker.core.stage import ErrorClass, StageContext, StageResult, run_cli
from necromancer_worker.verifier import wiring
from necromancer_worker.verifier.adapters import SinkUnavailable
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.pg_store import PgVerifierStore
from necromancer_worker.verifier.ports import (
    CellOutput,
    CellRecord,
    CellView,
    ChangedFile,
    CleanupCounts,
    ExecutionView,
    FixFileKind,
    FixView,
    ModelRefused,
    ModelReply,
    NotConfidential,
    PaperTextKind,
    RefusalReason,
    StoredPaperText,
    VerifierDeps,
    VerifierPurpose,
)
from necromancer_worker.verifier.stage import (
    CleanupFailed,
    run_claim_mapping,
    run_confidential_cleanup,
    run_verifying,
)
from necromancer_worker.verifier.testing import (
    FakeCells,
    FakeFindings,
    FakeFixes,
    FakeModel,
    FakePaperTexts,
    FakeRunFacts,
    FakeRunOutputs,
    InMemoryVerifierStore,
)
from necromancer_worker.verifier.types import (
    Claim,
    ClaimKind,
    ClaimMapping,
    ClaimResult,
    Confidence,
    CriticalCellsRecord,
    Locator,
    MappingMethod,
    Reason,
    Verdict,
)

_SELECTORS = ("claim_mapping", "verifying", "confidential_cleanup")
_STAGE_FNS: Mapping[str, Callable[[StageContext, VerifierDeps], StageResult]] = {
    "claim_mapping": run_claim_mapping,
    "verifying": run_verifying,
}


class _CliRegistry:
    """Minimal stand-in for standalone CLI runs where no scheduler registry is present."""

    def get_finding_sink(self, _role: object) -> Any:
        raise SinkUnavailable("no finding sink is registered in standalone CLI mode")


def _extract_fixtures_arg(argv: Sequence[str]) -> tuple[Path | None, list[str]]:
    """Strip ``--fixtures <dir>`` or ``--fixtures=<dir>`` before ``run_cli`` parses ``argv``."""
    fixtures_dir: Path | None = None
    rest: list[str] = []
    index = 0
    total = len(argv)
    while index < total:
        token = argv[index]
        if token == "--fixtures":
            if index + 1 >= total:
                raise ValueError("--fixtures requires a directory path")
            fixtures_dir = Path(argv[index + 1])
            index += 2
            continue
        if token.startswith("--fixtures="):
            value = token.split("=", 1)[1]
            if not value:
                raise ValueError("--fixtures requires a directory path")
            fixtures_dir = Path(value)
            index += 1
            continue
        rest.append(token)
        index += 1
    return fixtures_dir, rest


def _read_optional_json(directory: Path, name: str) -> Any:
    path = directory / name
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _dec(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _tar_gz_tex(files: Mapping[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        for rel_name, text in files.items():
            raw = text.encode("utf-8")
            info = tarfile.TarInfo(name=rel_name)
            info.size = len(raw)
            archive.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def _parse_locator(raw: Any) -> Locator | None:
    if not isinstance(raw, Mapping):
        return None
    kind = cast(Literal["labeled_value", "ordinal_value", "figure_file"], raw["kind"])
    return Locator(
        kind=kind,
        label=raw.get("label"),
        ordinal=raw.get("ordinal"),
        file_name=raw.get("file_name"),
    )


def _load_paper_texts(directory: Path) -> FakePaperTexts:
    raw = _read_optional_json(directory, "paper_texts.json") or {}
    items: dict[str, StoredPaperText] = {}
    for paper_id, spec in raw.items():
        kind = cast(PaperTextKind, spec["kind"])
        sha256 = str(spec["sha256"])
        if "tex" in spec and isinstance(spec["tex"], Mapping):
            data = _tar_gz_tex({str(k): str(v) for k, v in spec["tex"].items()})
        elif "base64" in spec:
            data = base64.b64decode(str(spec["base64"]))
        else:
            data = str(spec.get("text", "")).encode("utf-8")
        items[str(paper_id)] = StoredPaperText(kind=kind, sha256=sha256, data=data)
    return FakePaperTexts(items)


def _load_cells(directory: Path) -> FakeCells:
    raw = _read_optional_json(directory, "cells.json") or {}
    by_run: dict[str, list[CellView]] = {}
    for run_id, rows in raw.items():
        by_run[str(run_id)] = [
            CellView(
                cell_id=str(item["cell_id"]),
                notebook_path=str(item["notebook_path"]),
                index=int(item["index"]),
                source=str(item["source"]),
                snapshot_id=str(item.get("snapshot_id", "")),
            )
            for item in rows
        ]
    return FakeCells(by_run)


def _load_outputs(directory: Path) -> FakeRunOutputs:
    raw_execs = _read_optional_json(directory, "executions.json") or {}
    executions: dict[str, list[ExecutionView]] = {}
    for run_id, items in raw_execs.items():
        executions[str(run_id)] = [
            ExecutionView(
                execution_id=str(item["execution_id"]),
                role=str(item.get("role", "primary")),
                level=int(item["level"]),
                kind=str(item.get("kind", "level")),
                stopped_by=item.get("stopped_by"),
                sample_applied=bool(item.get("sample_applied", False)),
                records=tuple(
                    CellRecord(
                        cell_id=str(rec["cell_id"]),
                        status=str(rec["status"]),
                        output_key=rec.get("output_key"),
                    )
                    for rec in item.get("records", ())
                ),
            )
            for item in items
        ]
    raw_outs = _read_optional_json(directory, "outputs.json") or {}
    outputs = {
        str(key): CellOutput(
            texts=tuple(str(t) for t in spec.get("texts", ())),
            figure_files=tuple(str(f) for f in spec.get("figure_files", ())),
        )
        for key, spec in raw_outs.items()
    }
    raw_figs = _read_optional_json(directory, "produced_figures.json") or {}
    figures: dict[tuple[str, str], bytes] = {}
    for composite_key, encoded in raw_figs.items():
        exec_id, _, file_name = str(composite_key).partition("/")
        if exec_id and file_name:
            figures[(exec_id, file_name)] = base64.b64decode(str(encoded))
    return FakeRunOutputs(executions=executions, outputs=outputs, figures=figures)


def _load_run_facts(directory: Path) -> FakeRunFacts:
    facts = FakeRunFacts()
    raw = _read_optional_json(directory, "run_facts.json") or {}
    for run_id, item in raw.items():
        facts.set_run(
            str(run_id),
            achieved_level=item.get("achieved_level"),
            requested_level=int(item.get("requested_level", 1)),
            data_missing=bool(item.get("data_missing", False)),
            level2_budget_exceeded=bool(item.get("level2_budget_exceeded", False)),
        )
    return facts


def _load_fixes(directory: Path) -> FakeFixes:
    raw = _read_optional_json(directory, "fixes.json") or {}
    by_run: dict[str, list[FixView]] = {}
    for run_id, items in raw.items():
        by_run[str(run_id)] = [
            FixView(
                fix_id=str(item["fix_id"]),
                changed=tuple(
                    ChangedFile(
                        path=str(ch["path"]),
                        kind=cast(FixFileKind, ch["kind"]),
                        added_lines=tuple(str(line) for line in ch.get("added_lines", ())),
                        changed_lines=tuple(str(line) for line in ch.get("changed_lines", ())),
                    )
                    for ch in item.get("changed", ())
                ),
            )
            for item in items
        ]
    return FakeFixes(by_run)


def _load_model(directory: Path) -> FakeModel:
    model = FakeModel()
    raw = _read_optional_json(directory, "model_replies.json") or {}
    for purpose, replies in raw.items():
        typed_purpose = cast(VerifierPurpose, purpose)
        for item in replies:
            if "refused" in item:
                model.script(typed_purpose, ModelRefused(cast(RefusalReason, item["refused"])))
            else:
                model.script(
                    typed_purpose,
                    ModelReply(
                        data=item["data"],
                        model_id=str(item.get("model_id", "fixture-model")),
                        input_tokens=int(item.get("input_tokens", 0)),
                        output_tokens=int(item.get("output_tokens", 0)),
                    ),
                )
    return model


def _load_store(directory: Path) -> InMemoryVerifierStore:
    raw_conf = _read_optional_json(directory, "confidential_runs.json")
    conf_runs = None if raw_conf is None else {str(r) for r in raw_conf}
    store = InMemoryVerifierStore(confidential_runs=conf_runs)

    raw_claims = _read_optional_json(directory, "claims.json") or []
    grouped: dict[tuple[str, str], list[Claim]] = {}
    for item in raw_claims:
        claim = Claim(
            claim_id=str(item["claim_id"]),
            paper_id=str(item["paper_id"]),
            text_hash=str(item["text_hash"]),
            kind=ClaimKind(item["kind"]),
            claim=str(item["claim"]),
            value=_dec(item.get("value")),
            value_text=item.get("value_text"),
            unit=item.get("unit"),
            table_figure=item.get("table_figure"),
            source_location=str(item.get("source_location", "")),
            rel_tol=_dec(item.get("rel_tol")),
            abs_tol=_dec(item.get("abs_tol")),
            partial_rel_tol=_dec(item.get("partial_rel_tol")),
            partial_abs_tol=_dec(item.get("partial_abs_tol")),
            partial_factor=_dec(item.get("partial_factor")),
        )
        grouped.setdefault((claim.paper_id, claim.text_hash), []).append(claim)
    for (paper_id, text_hash), claims in grouped.items():
        store.save_claims(paper_id, text_hash, claims, [], "extracted")

    raw_mappings = _read_optional_json(directory, "mappings.json") or []
    if raw_mappings:
        store.save_mappings(
            [
                ClaimMapping(
                    run_id=str(item["run_id"]),
                    claim_id=str(item["claim_id"]),
                    cell_id=item.get("cell_id"),
                    snapshot_id=str(item.get("snapshot_id", "")),
                    method=(
                        MappingMethod(item["method"]) if item.get("method") is not None else None
                    ),
                    locator=_parse_locator(item.get("locator")),
                )
                for item in raw_mappings
            ]
        )

    raw_critical = _read_optional_json(directory, "critical_cells.json") or []
    for item in raw_critical:
        reason = cast(Literal["no_mapped_claims"] | None, item.get("reason"))
        store.write_critical_cells(
            CriticalCellsRecord(
                run_id=str(item["run_id"]),
                cell_ids=tuple(str(cid) for cid in item.get("cell_ids", ())),
                reason=reason,
            )
        )

    raw_results = _read_optional_json(directory, "results.json") or []
    if raw_results:
        store.insert_results(
            [
                ClaimResult(
                    run_id=str(item["run_id"]),
                    claim_id=str(item["claim_id"]),
                    claim=str(item["claim"]),
                    table_figure=item.get("table_figure"),
                    kind=ClaimKind(item["kind"]),
                    unit=item.get("unit"),
                    verdict=Verdict(item["verdict"]),
                    reason=Reason(item["reason"]),
                    confidence=Confidence(item["confidence"]),
                    level_label=item.get("level_label"),
                    final_call=cast(Literal["measurement", "human"], item["final_call"]),
                    model_label=item.get("model_label"),
                    achieved_level=item.get("achieved_level"),
                    run_data_missing=bool(item["run_data_missing"]),
                    paper_value=_dec(item.get("paper_value")),
                    produced_value=_dec(item.get("produced_value")),
                    tolerance=_dec(item.get("tolerance")),
                    partial_factor=_dec(item.get("partial_factor")),
                    abs_diff=_dec(item.get("abs_diff")),
                    rel_diff=_dec(item.get("rel_diff")),
                )
                for item in raw_results
            ]
        )
    return store


def _load_paper_figures(directory: Path) -> MemoryBlobStore:
    blobs = MemoryBlobStore()
    raw = _read_optional_json(directory, "figures.json") or {}
    for key, encoded in raw.items():
        blobs.put(str(key), base64.b64decode(str(encoded)), content_type="image/png")
    return blobs


def load_fixtures(
    directory: Path,
    *,
    clock: Clock | None = None,
    env: Mapping[str, str] | None = None,
) -> VerifierDeps:
    """Build ``VerifierDeps`` with in-memory fakes loaded from synthetic JSON in ``directory``."""
    return VerifierDeps(
        model=_load_model(directory),
        texts=_load_paper_texts(directory),
        cells=_load_cells(directory),
        outputs=_load_outputs(directory),
        facts=_load_run_facts(directory),
        fixes=_load_fixes(directory),
        findings=FakeFindings(),
        store=_load_store(directory),
        settings=VerifierSettings.from_env(os.environ if env is None else env),
        paper_texts=_load_paper_figures(directory),
        clock=SystemClock() if clock is None else clock,
    )


def _counts_json(counts: CleanupCounts) -> str:
    return json.dumps(
        {
            "claims": counts.claims,
            "extractions": counts.extractions,
            "claim_results": counts.claim_results,
            "claim_mappings": counts.claim_mappings,
            "critical_cells": counts.critical_cells,
        },
        sort_keys=True,
    )


def _run_cleanup_cli(args: Sequence[str], fixtures_dir: Path | None) -> int:
    parser = argparse.ArgumentParser(prog="necromancer-verifier confidential_cleanup")
    parser.add_argument("--run", required=True)
    parser.add_argument("--paper", required=True)
    parsed = parser.parse_args(list(args))
    store: PgVerifierStore | None = None
    try:
        if fixtures_dir is not None:
            deps = load_fixtures(fixtures_dir)
        else:
            worker_settings = WorkerSettings.from_env(os.environ)
            paper_texts = blobstore_named(make_blobstores(worker_settings), "paper_texts")
            store = PgVerifierStore.from_env(os.environ)
            deps = VerifierDeps(
                model=FakeModel(),
                texts=FakePaperTexts(),
                cells=FakeCells(),
                outputs=FakeRunOutputs(),
                facts=FakeRunFacts(),
                fixes=FakeFixes(),
                findings=FakeFindings(),
                store=store,
                settings=VerifierSettings.from_env(os.environ),
                paper_texts=paper_texts,
                clock=SystemClock(),
            )
        counts = run_confidential_cleanup(parsed.run, parsed.paper, deps)
    except (
        NotConfidential,
        CleanupFailed,
        DbConfigError,
        SettingsError,
        UnknownBlobStore,
        psycopg.Error,
        ValueError,
    ) as exc:
        sys.stderr.write(f"confidential_cleanup failed: {type(exc).__name__}\n")
        return 1
    finally:
        if store is not None:
            store.close()
    sys.stdout.write(_counts_json(counts) + "\n")
    sys.stdout.flush()
    return 0


def _make_stage_fn(
    selector: str, fixtures_dir: Path | None
) -> Callable[[StageContext], StageResult]:
    stage_fn = _STAGE_FNS[selector]

    def run(ctx: StageContext) -> StageResult:
        if fixtures_dir is not None:
            deps = load_fixtures(fixtures_dir, clock=ctx.clock, env=os.environ)
            return stage_fn(ctx, deps)
        try:
            deps = wiring.build_deps(ctx, os.environ, cast(Any, _CliRegistry()))
        except (DbConfigError, SettingsError, UnknownBlobStore, psycopg.Error) as exc:
            ctx.logger.error("verifier cli setup failed: error=%s", type(exc).__name__)
            return StageResult(
                "failed",
                error_class=ErrorClass.INFRASTRUCTURE,
                details={"reason": type(exc).__name__},
            )
        try:
            return stage_fn(ctx, deps)
        finally:
            wiring.close_deps(deps)

    return run


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch ``claim_mapping``, ``verifying`` or ``confidential_cleanup``."""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    try:
        fixtures_dir, remaining = _extract_fixtures_arg(raw_args)
    except ValueError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    if not remaining or remaining[0] not in _SELECTORS:
        names = " | ".join(_SELECTORS)
        sys.stderr.write(
            f"usage: python -m necromancer_worker.verifier <{names}> [--fixtures <dir>] [options]\n"
        )
        return 2
    selector = remaining[0]
    rest = remaining[1:]
    if selector == "confidential_cleanup":
        return _run_cleanup_cli(rest, fixtures_dir)
    return int(run_cli("verifying", _make_stage_fn(selector, fixtures_dir), rest))


if __name__ == "__main__":
    sys.exit(main())
