"""PDF rendering of a stored report with reportlab Platypus. Covers reports R14.1, R9.3.

``render_pdf`` is pure: it turns the report JSON into PDF bytes and does no I/O. The caller
(``stage.py``) stores the bytes, records the location and counts failed attempts.

The document holds a title block (paper identifiers, report date, the status label with its
reason code, the achieved level label) and then the sections present in the report JSON:
Summary, Findings, Environment, Links and Result comparison. Every paper-state word comes from
the report JSON, which took it from ``labels.py``; this module adds only fixed headings and
field names, none of which is a public or level label. A confidential report carries no public
label, so its title block shows the overall status and the reason code instead (R17.2).

The built-in PDF fonts cover Latin-1 only. A character outside it is printed as "?" rather than
raising, so one unusual character in a title never costs the whole report its PDF. Output is
deterministic: reportlab's ``invariant`` mode fixes the creation date and the document id.
"""

from __future__ import annotations

import io
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, cast
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Flowable,
    KeepTogether,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.reports.findings import status_text as fix_status_text
from necromancer_worker.reports.types import CardStage, FindingCard, FixStatus, Priority

TITLE = "Notebook Necromancer report"
NONE_TEXT = "-"
SECTION_HEADINGS = (
    "Summary",
    "Findings",
    "Environment",
    "Links",
    "Result comparison",
)

_MONO = "Courier"
_SANS = "Helvetica"
_PAGE_MARGIN = 18 * mm
_CONTENT_WIDTH = A4[0] - 2 * _PAGE_MARGIN
_MONO_WRAP_CHARS = 92
_LINK_GROUPS = ("alive", "recovered", "dead", "could_not_check")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_GRID = colors.HexColor("#b8b8b8")
_HEADER_BG = colors.HexColor("#ececec")


class PdfRenderError(ValueError):
    """The report JSON cannot be drawn as a PDF (not a report object, no Summary)."""


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    body = ParagraphStyle(
        "body",
        parent=base["BodyText"],
        fontName=_SANS,
        fontSize=9.5,
        leading=12.5,
        alignment=TA_LEFT,
    )
    return {
        "title": ParagraphStyle(
            "title",
            parent=base["Title"],
            fontName="Helvetica-Bold",
            fontSize=18,
            leading=22,
            alignment=TA_LEFT,
            spaceAfter=4,
        ),
        "subtitle": ParagraphStyle(
            "subtitle",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=12,
            leading=15,
            spaceAfter=6,
        ),
        "h1": ParagraphStyle(
            "h1",
            parent=base["Heading1"],
            fontName="Helvetica-Bold",
            fontSize=14,
            leading=17,
            spaceBefore=12,
            spaceAfter=6,
        ),
        "h2": ParagraphStyle(
            "h2",
            parent=base["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=10.5,
            leading=13,
            spaceBefore=8,
            spaceAfter=3,
        ),
        "body": body,
        "cell": ParagraphStyle("cell", parent=body, fontSize=8.5, leading=10.5),
        "head": ParagraphStyle(
            "head", parent=body, fontName="Helvetica-Bold", fontSize=8.5, leading=10.5
        ),
        "pre": ParagraphStyle(
            "pre",
            parent=body,
            fontName=_MONO,
            fontSize=7.5,
            leading=9,
            leftIndent=4,
            backColor=colors.HexColor("#f6f6f6"),
        ),
    }


# --- text helpers ---------------------------------------------------------------------------


def _clean(value: object) -> str:
    """Return ``value`` as text the built-in PDF fonts can draw (Latin-1, no control chars)."""
    if value is None:
        return NONE_TEXT
    text = ("yes" if value else "no") if isinstance(value, bool) else str(value)
    text = _CONTROL.sub("", text)
    return text.encode("cp1252", errors="replace").decode("cp1252")


def _markup(value: object) -> str:
    """Return ``value`` escaped for Paragraph markup; a newline becomes a line break."""
    return escape(_clean(value)).replace("\r\n", "\n").replace("\n", "<br/>")


def _mono(value: object) -> str:
    return f'<font name="{_MONO}">{_markup(value)}</font>'


def _para(value: object, style: ParagraphStyle, *, mono: bool = False) -> Paragraph:
    return Paragraph(_mono(value) if mono else _markup(value), style)


def _pre(text: str, style: ParagraphStyle) -> Preformatted:
    """Return a monospace block; a line longer than the page is split, never clipped."""
    lines: list[str] = []
    for line in _clean(text).replace("\r\n", "\n").split("\n"):
        line = line.replace("\t", "    ")
        chunks = [line[i : i + _MONO_WRAP_CHARS] for i in range(0, len(line), _MONO_WRAP_CHARS)]
        lines.extend(chunks or [""])
    return Preformatted("\n".join(lines), style)


def _mapping(value: object) -> Mapping[str, Any]:
    return cast(Mapping[str, Any], value) if isinstance(value, Mapping) else {}


def _sequence(value: object) -> Sequence[Any]:
    return value if isinstance(value, list) else []


def _text_or_none(value: object) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    return text if text.strip() else None


def _number_text(value: object) -> str:
    if value is None:
        return NONE_TEXT
    return str(value)


def _report_date(run: Mapping[str, Any]) -> str:
    raw = _text_or_none(run.get("ended_at"))
    if raw is None:
        return NONE_TEXT
    try:
        return datetime.fromisoformat(raw).date().isoformat()
    except ValueError:
        return raw


# --- tables ---------------------------------------------------------------------------------


def _table(
    rows: Sequence[Sequence[Flowable]],
    widths: Sequence[float],
    *,
    header: bool,
) -> Table:
    table = Table(list(rows), colWidths=list(widths), repeatRows=1 if header else 0)
    commands: list[tuple[Any, ...]] = [
        ("GRID", (0, 0), (-1, -1), 0.4, _GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    if header:
        commands.append(("BACKGROUND", (0, 0), (-1, 0), _HEADER_BG))
    else:
        commands.append(("BACKGROUND", (0, 0), (0, -1), _HEADER_BG))
    table.setStyle(TableStyle(commands))
    return table


def _key_values(
    pairs: Sequence[tuple[str, object, bool]], styles: Mapping[str, ParagraphStyle]
) -> Table:
    """Two-column table of (field, value, monospace) rows."""
    rows = [
        [_para(name, styles["head"]), _para(value, styles["cell"], mono=mono)]
        for name, value, mono in pairs
    ]
    return _table(rows, (_CONTENT_WIDTH * 0.28, _CONTENT_WIDTH * 0.72), header=False)


def _grid(
    heads: Sequence[str],
    body: Sequence[Sequence[tuple[object, bool]]],
    fractions: Sequence[float],
    styles: Mapping[str, ParagraphStyle],
) -> Table:
    rows: list[list[Flowable]] = [[_para(head, styles["head"]) for head in heads]]
    for row in body:
        rows.append([_para(value, styles["cell"], mono=mono) for value, mono in row])
    return _table(rows, [_CONTENT_WIDTH * f for f in fractions], header=True)


# --- title block ----------------------------------------------------------------------------


def _status_words(summary: Mapping[str, Any]) -> tuple[str, str | None]:
    """Return (status shown, reason code). A confidential report has no public label."""
    label = _text_or_none(summary.get("public_label"))
    shown = label or _text_or_none(summary.get("overall_status")) or NONE_TEXT
    return shown, _text_or_none(summary.get("reason_code"))


def _title_block(report: Mapping[str, Any], styles: Mapping[str, ParagraphStyle]) -> list[Flowable]:
    paper = _mapping(report.get("paper"))
    run = _mapping(report.get("run"))
    summary = _mapping(report.get("summary"))
    status, reason = _status_words(summary)

    pairs: list[tuple[str, object, bool]] = [
        ("Paper id", paper.get("id"), True),
    ]
    if _text_or_none(paper.get("doi")):
        pairs.append(("DOI", paper.get("doi"), True))
    if _text_or_none(paper.get("arxiv_id")):
        pairs.append(("arXiv id", paper.get("arxiv_id"), True))
    shown = {"doi", "arxiv_id", "arxiv"}
    other = _mapping(paper.get("identifiers"))
    for name in sorted(other):
        if name not in shown and _text_or_none(other[name]):
            pairs.append((f"Identifier ({_clean(name)})", other[name], True))
    pairs.extend(
        [
            ("Report date", _report_date(run), True),
            ("Run", run.get("id"), True),
            ("Status", status, False),
            ("Reason code", reason, True),
            ("Achieved level", summary.get("level_label"), False),
        ]
    )
    return [
        _para(TITLE, styles["title"]),
        _para(paper.get("title") or NONE_TEXT, styles["subtitle"]),
        _key_values(pairs, styles),
    ]


# --- sections -------------------------------------------------------------------------------


def _summary_section(
    summary: Mapping[str, Any], styles: Mapping[str, ParagraphStyle]
) -> list[Flowable]:
    status, reason = _status_words(summary)
    pairs: list[tuple[str, object, bool]] = [
        ("Overall status", summary.get("overall_status"), True),
        ("Status", status, False),
        ("Reason code", reason, True),
        ("Requested level", _number_text(summary.get("requested_level")), True),
        ("Achieved level", _number_text(summary.get("achieved_level")), True),
        ("Level label", summary.get("level_label"), False),
        ("Changes since the previous report", summary.get("changes_since_previous"), False),
    ]
    if _text_or_none(summary.get("repairable_note")):
        pairs.append(("Note", summary.get("repairable_note"), False))
    version = _mapping(summary.get("current_version"))
    if _text_or_none(version.get("commit")):
        pairs.append(("Current version", version.get("commit"), True))
        if _text_or_none(version.get("note")):
            pairs.append(("Current version note", version.get("note"), False))
    if _text_or_none(summary.get("publication_date")):
        source = _text_or_none(summary.get("publication_date_source"))
        date_text = _clean(summary.get("publication_date"))
        pairs.append(
            ("Publication date", f"{date_text} ({_clean(source)})" if source else date_text, True)
        )
    if _text_or_none(summary.get("revision")):
        pairs.append(("Revision", summary.get("revision"), True))
    if _text_or_none(summary.get("revision_reason")):
        pairs.append(("Revision reason", summary.get("revision_reason"), False))
    code_pulse = _mapping(summary.get("code_pulse"))
    checked_at = _text_or_none(code_pulse.get("checked_at"))
    if checked_at:
        try:
            checked_display = datetime.fromisoformat(checked_at).date().isoformat()
        except ValueError:
            checked_display = checked_at
        pairs.append(("Latest code check", checked_display, True))
    return [_key_values(pairs, styles)]


def _fix_text(card: Mapping[str, Any]) -> str:
    """Return the status wording of a card through ``findings.status_text``."""
    try:
        parsed = FindingCard(
            run_id=_clean(card.get("run_id")),
            stage=CardStage(card.get("stage", CardStage.REPORTED.value)),
            what_broke=_clean(card.get("what_broke")),
            why=_clean(card.get("why")),
            card_class="scientific" if card.get("class") == "scientific" else "plumbing",
            priority=Priority(card.get("priority", Priority.LOW.value)),
            fix_status=FixStatus(card["fix_status"]) if card.get("fix_status") else None,
        )
    except ValueError as error:
        raise PdfRenderError(f"finding card with an unknown value: {error}") from error
    return fix_status_text(parsed)


def _finding_card(
    index: int, card: Mapping[str, Any], styles: Mapping[str, ParagraphStyle]
) -> list[Flowable]:
    heading = f"{index}. {_clean(card.get('what_broke'))} [{_clean(card.get('priority'))}]"
    pairs: list[tuple[str, object, bool]] = [
        ("Why", card.get("why"), False),
        ("Status", _fix_text(card), False),
        ("Class", card.get("class"), True),
        ("Found by stage", card.get("stage"), True),
    ]
    for key, name in (
        ("notebook_path", "Notebook"),
        ("cell_id", "Cell"),
        ("file", "File"),
        ("line", "Line"),
        ("url", "Address"),
        ("claim_id", "Claim id"),
    ):
        if _text_or_none(card.get(key)):
            pairs.append((name, card.get(key), True))
    flow: list[Flowable] = [_para(heading, styles["h2"]), _key_values(pairs, styles)]
    evidence = _mapping(card.get("evidence"))
    if _text_or_none(evidence.get("excerpt")):
        flow.append(
            _para(f"Evidence (log: {_clean(evidence.get('log_location'))})", styles["head"])
        )
        flow.append(_pre(str(evidence.get("excerpt")), styles["pre"]))
    for key, name in (("before_snippet", "Before"), ("after_snippet", "After")):
        if _text_or_none(card.get(key)):
            flow.append(_para(name, styles["head"]))
            flow.append(_pre(str(card.get(key)), styles["pre"]))
    return flow


def _findings_section(
    findings: Sequence[Any], styles: Mapping[str, ParagraphStyle]
) -> list[Flowable]:
    cards = [_mapping(card) for card in findings]
    if not cards:
        return [_para("No findings.", styles["body"])]
    flow: list[Flowable] = []
    for index, card in enumerate(cards, start=1):
        parts = _finding_card(index, card, styles)
        flow.append(KeepTogether(parts[:2]))
        flow.extend(parts[2:])
    return flow


def _environment_section(
    env: Mapping[str, Any], styles: Mapping[str, ParagraphStyle]
) -> list[Flowable]:
    pairs: list[tuple[str, object, bool]] = []
    if _text_or_none(env.get("python_version")):
        pairs.append(("Python", env.get("python_version"), True))
    if _text_or_none(env.get("install_path")):
        pairs.append(("Install path", env.get("install_path"), True))
    if _text_or_none(env.get("note")):
        pairs.append(("Note", env.get("note"), False))
    flow: list[Flowable] = [_key_values(pairs, styles)] if pairs else []
    packages = [_mapping(p) for p in _sequence(env.get("packages"))]
    if packages:
        flow.append(Spacer(1, 4))
        flow.append(
            _grid(
                ("Package", "Version"),
                [((p.get("name"), True), (p.get("version"), True)) for p in packages],
                (0.5, 0.5),
                styles,
            )
        )
    elif not pairs:
        flow.append(_para("No packages are listed.", styles["body"]))
    return flow


def _links_section(
    links: Mapping[str, Any], styles: Mapping[str, ParagraphStyle]
) -> list[Flowable]:
    checked = [_mapping(link) for link in _sequence(links.get("checked"))]
    flow: list[Flowable] = []
    if checked:
        order = {state: rank for rank, state in enumerate(_LINK_GROUPS)}
        ordered = sorted(checked, key=lambda link: order.get(str(link.get("state")), len(order)))
        body: list[list[tuple[object, bool]]] = []
        for link in ordered:
            detail = _text_or_none(link.get("recovered_address"))
            source = _text_or_none(link.get("recovery_source"))
            outage = _text_or_none(link.get("outage_service"))
            body.append(
                [
                    (link.get("url"), True),
                    (link.get("state"), True),
                    (link.get("kind"), False),
                    (
                        " via ".join(part for part in (detail, source) if part)
                        or (f"outage: {outage}" if outage else NONE_TEXT),
                        True,
                    ),
                ]
            )
        flow.append(
            _grid(
                ("Address", "State", "Kind", "Recovery or outage"),
                body,
                (0.4, 0.14, 0.12, 0.34),
                styles,
            )
        )
    else:
        flow.append(_para("No links were checked.", styles["body"]))
    note = _text_or_none(links.get("code_link_note"))
    if note is None and links.get("code_link_not_found") is True:
        note = "code link not found"
    if note:
        flow.append(Spacer(1, 4))
        flow.append(_para(note, styles["body"]))
    return flow


def _result_section(
    result: Mapping[str, Any], styles: Mapping[str, ParagraphStyle]
) -> list[Flowable]:
    claims = [_mapping(claim) for claim in _sequence(result.get("claims"))]
    if not claims:
        return [_para("No claims were compared.", styles["body"])]
    body: list[list[tuple[object, bool]]] = []
    for claim in claims:
        extra = " ".join(
            part
            for part in (
                _text_or_none(claim.get("confidence_label")),
                _text_or_none(claim.get("note")),
            )
            if part
        )
        body.append(
            [
                (claim.get("claim"), False),
                (claim.get("table_figure"), False),
                (_clean(claim.get("verdict")).replace("_", " "), False),
                (claim.get("paper_value"), True),
                (claim.get("produced_value"), True),
                (extra or NONE_TEXT, False),
            ]
        )
    return [
        _grid(
            ("Claim", "Table or figure", "Verdict", "Paper value", "Produced value", "Note"),
            body,
            (0.3, 0.12, 0.12, 0.12, 0.12, 0.22),
            styles,
        )
    ]


def _on_page(canvas: Any, doc: Any) -> None:
    canvas.saveState()
    canvas.setFont(_SANS, 8)
    canvas.setFillColor(colors.HexColor("#666666"))
    canvas.drawString(_PAGE_MARGIN, 10 * mm, TITLE)
    canvas.drawRightString(A4[0] - _PAGE_MARGIN, 10 * mm, f"Page {doc.page}")
    canvas.restoreState()


def render_pdf(report: JsonValue) -> bytes:
    """Render the report JSON as a PDF and return its bytes.

    Raises ``PdfRenderError`` when ``report`` is not a report object with a Summary. Sections
    absent from the report (a link-pulse report has no Environment or Result comparison) are
    left out. Any reportlab failure propagates; the caller records it and retries (R14.3).
    """
    if not isinstance(report, Mapping):
        raise PdfRenderError("a report is a JSON object")
    doc_json = cast(Mapping[str, Any], report)
    summary = doc_json.get("summary")
    if not isinstance(summary, Mapping):
        raise PdfRenderError("a report needs a Summary section")
    styles = _styles()

    story: list[Flowable] = _title_block(doc_json, styles)
    sections: list[tuple[str, list[Flowable]]] = [
        ("Summary", _summary_section(summary, styles)),
        ("Findings", _findings_section(_sequence(doc_json.get("findings")), styles)),
    ]
    environment = doc_json.get("environment")
    if isinstance(environment, Mapping):
        sections.append(("Environment", _environment_section(environment, styles)))
    links = doc_json.get("links")
    if isinstance(links, Mapping):
        sections.append(("Links", _links_section(links, styles)))
    result = doc_json.get("result_comparison")
    if isinstance(result, Mapping):
        sections.append(("Result comparison", _result_section(result, styles)))
    for heading, flowables in sections:
        story.append(_para(heading, styles["h1"]))
        story.extend(flowables)

    buffer = io.BytesIO()
    paper = _mapping(doc_json.get("paper"))
    template = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=_PAGE_MARGIN,
        rightMargin=_PAGE_MARGIN,
        topMargin=_PAGE_MARGIN,
        bottomMargin=18 * mm,
        title=_clean(paper.get("title") or TITLE),
        author="Notebook Necromancer",
        invariant=1,
    )
    template.build(story, onFirstPage=_on_page, onLaterPages=_on_page)
    return buffer.getvalue()
