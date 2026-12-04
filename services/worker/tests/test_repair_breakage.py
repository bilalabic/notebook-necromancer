"""Tests for the breakage classification. Covers repair-loop R6.1-R6.8.

All errors, paths, URLs, names and cells are synthetic.
"""

from __future__ import annotations

from datetime import date

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.repair.breakage import BreakageKind, classify
from necromancer_worker.repair.signature import build_signature
from necromancer_worker.repair.types import EnvironmentInfo, FailingStep, FixKind, RepairCell

FUZZ = settings(max_examples=200, deadline=None)

ENV = EnvironmentInfo(
    python_versions=("3.12",),
    platform="linux",
    install_path="uv",
    packages={},
    install_log_excerpt="",
    cutoff=date(2020, 1, 1),
)
NOTEBOOK = "paper/analysis.ipynb"
SITE = "/opt/venv/lib/python3.12/site-packages"
STDLIB = "/usr/lib/python3.12"


def make_step(
    error_type: str,
    message: str,
    traceback: str = "",
    kind: str = "cell",
    cell_id: str | None = "c2",
) -> FailingStep:
    return FailingStep(
        kind="install" if kind == "install" else "cell",
        cell_id=cell_id,
        error_type=error_type,
        message=message,
        traceback=traceback,
        level=1,
    )


def make_cells(*sources: str, notebook: str = NOTEBOOK) -> list[RepairCell]:
    return [
        RepairCell(cell_id=f"c{i + 1}", notebook_path=notebook, index=i, source=source)
        for i, source in enumerate(sources)
    ]


def kind_of(
    error_type: str,
    message: str,
    traceback: str = "",
    cells: list[RepairCell] | None = None,
    cell_id: str | None = "c2",
    step_kind: str = "cell",
) -> BreakageKind:
    step = make_step(error_type, message, traceback, step_kind, cell_id)
    signature, _ = build_signature(step, ENV)
    return classify(step, signature, cells if cells is not None else make_cells("a = 1", "b = 2"))


def frame(directory: str, module: str) -> str:
    return f'  File "{directory}/{module}", line 10, in run\n    raise_it()\n'


# ---------------------------------------------------------------- install (R6.2)


@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        ("CalledProcessError", "pip install exited with status 1"),
        ("ModuleNotFoundError", "No module named 'fancylib'"),
        ("ValueError", "anything at all"),
    ],
)
def test_failed_install_step_is_install(error_type: str, message: str) -> None:
    """Covers repair-loop R6.2. An install step is install whatever the error says."""
    assert kind_of(error_type, message, step_kind="install", cell_id=None) is BreakageKind.INSTALL


# ---------------------------------------------------------------- missing dependency (R6.2)


@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        ("ModuleNotFoundError", "No module named 'fancylib'"),
        ("ModuleNotFoundError", "No module named 'fancylib.sub.deep'"),
        ("ImportError", "No module named fancylib"),
        ("builtins.ModuleNotFoundError", 'No module named "fancylib"'),
    ],
)
def test_module_not_found_is_missing_dependency(error_type: str, message: str) -> None:
    """Covers repair-loop R6.2. A missing module is a missing dependency."""
    assert kind_of(error_type, message) is BreakageKind.MISSING_DEPENDENCY


# ---------------------------------------------------------------- platform lock-in (R6.5)


@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        ("ModuleNotFoundError", "No module named 'google.colab'"),
        ("ModuleNotFoundError", "No module named 'google.colab.output'"),
        ("ImportError", "cannot import name 'drive' from 'google.colab' (unknown location)"),
        ("FileNotFoundError", "[Errno 2] No such file or directory: '/kaggle/input/sets/x.csv'"),
        ("FileNotFoundError", "[Errno 2] No such file or directory: '/content/drive/My/x.csv'"),
    ],
)
def test_platform_bound_errors(error_type: str, message: str) -> None:
    """Covers repair-loop R6.5. Colab and Kaggle bound calls are platform lock-in."""
    assert kind_of(error_type, message) is BreakageKind.PLATFORM_LOCK_IN


def test_other_google_module_is_a_missing_dependency() -> None:
    """Covers repair-loop R6.2, R6.5. Only google.colab is platform bound."""
    kind = kind_of("ModuleNotFoundError", "No module named 'google.cloud'")
    assert kind is BreakageKind.MISSING_DEPENDENCY


# ---------------------------------------------------------------- author path (R6.4)


@pytest.mark.parametrize(
    "message",
    [
        "[Errno 2] No such file or directory: '/Users/someone/Desktop/data.csv'",
        "[Errno 2] No such file or directory: '/home/someone/work/data.csv'",
        "[Errno 2] No such file or directory: 'C:\\\\Users\\\\someone\\\\data.csv'",
        "[Errno 2] No such file or directory: 'C:/Users/someone/data.csv'",
        "[Errno 2] No such file or directory: '~/data/data.csv'",
        "[Errno 2] No such file or directory: '/data/My Folder/data.csv'",
        "File /Users/someone/Desktop/data.csv does not exist: '/Users/someone/Desktop/data.csv'",
        "[WinError 3] The system cannot find the path specified: '\\\\\\\\share\\\\data.csv'",
    ],
)
def test_missing_absolute_path_is_author_path(message: str) -> None:
    """Covers repair-loop R6.4. A missing absolute or home path is an author path."""
    assert kind_of("FileNotFoundError", message) is BreakageKind.AUTHOR_PATH


@pytest.mark.parametrize(
    "message",
    [
        "[Errno 2] No such file or directory: 'data.csv'",
        "[Errno 2] No such file or directory: 'data/raw/data.csv'",
        "[Errno 2] No such file or directory: './data.csv'",
    ],
)
def test_missing_relative_path_is_not_an_author_path(message: str) -> None:
    """Covers repair-loop R6.4. A relative path is not author specific."""
    assert kind_of("FileNotFoundError", message) is BreakageKind.UNKNOWN


def test_absolute_path_in_another_error_type_is_not_an_author_path() -> None:
    """Covers repair-loop R6.4. Only a failed file lookup counts."""
    assert kind_of("ValueError", "bad value in /home/someone/x.csv") is BreakageKind.UNKNOWN


# ---------------------------------------------------------------- dead data link (R6.3)


@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        ("urllib.error.HTTPError", "HTTP Error 404: Not Found for https://data.example.org/a.csv"),
        (
            "HTTPError",
            "404 Client Error: Not Found for url: https://data.example.org/a/b.csv?raw=1",
        ),
        (
            "requests.exceptions.HTTPError",
            "410 Client Error: Gone for url: https://x.example.org/t.csv.gz",
        ),
        (
            "ConnectionError",
            "HTTPSConnectionPool(host='data.example.org', port=443): Max retries exceeded "
            "with url: /files/table.parquet (Caused by NameResolutionError)",
        ),
        (
            "URLError",
            "<urlopen error [Errno -2] Name or service not known> https://d.example.org/z.zip",
        ),
    ],
)
def test_url_read_error_on_a_data_url_is_dead_data_link(error_type: str, message: str) -> None:
    """Covers repair-loop R6.3. An HTTP or URL read error on a data URL is a dead link."""
    assert kind_of(error_type, message) is BreakageKind.DEAD_DATA_LINK


def test_url_read_error_through_a_data_reader_is_dead_data_link() -> None:
    """Covers repair-loop R6.3. A reader in the traceback shows the URL is data."""
    traceback = "----> 1 df = pd.read_csv(url)\n"
    assert (
        kind_of("HTTPError", "HTTP Error 404: Not Found", traceback) is BreakageKind.DEAD_DATA_LINK
    )


def test_url_read_error_with_the_url_in_a_reading_cell_is_dead_data_link() -> None:
    """Covers repair-loop R6.3. The failing cell reads a URL through a data reader."""
    cells = make_cells(
        "import pandas as pd", 'df = pd.read_csv("https://data.example.org/get?id=7")'
    )
    kind = kind_of("HTTPError", "HTTP Error 500: Server Error", cells=cells)
    assert kind is BreakageKind.DEAD_DATA_LINK


def test_http_status_error_on_a_non_data_url_is_unknown() -> None:
    """Covers repair-loop R6.8. Only connection errors point at an external service."""
    kind = kind_of("HTTPError", "500 Server Error for url: https://api.example.org/v1/items")
    assert kind is BreakageKind.UNKNOWN


# ---------------------------------------------------------------- external service (R6.8)


@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        (
            "requests.exceptions.ConnectionError",
            "HTTPSConnectionPool(host='api.example.org', port=443): Max retries exceeded "
            "with url: /v1/items (Caused by NewConnectionError)",
        ),
        ("ConnectionRefusedError", "[Errno 111] Connection refused"),
        ("URLError", "<urlopen error [Errno -2] Name or service not known>"),
        ("ConnectTimeout", "timed out connecting to https://api.example.org/v1/items"),
        ("socket.gaierror", "[Errno -3] Temporary failure in name resolution"),
    ],
)
def test_connection_error_to_a_non_data_host_is_external_service(
    error_type: str, message: str
) -> None:
    """Covers repair-loop R6.8. A connection error to a non-data host is an external service."""
    assert kind_of(error_type, message) is BreakageKind.EXTERNAL_SERVICE


# ---------------------------------------------------------------- cell order (R6.6)


@pytest.mark.parametrize(
    "later",
    [
        "total = 3",
        "total: int = 3",
        "total += 1\ntotal = 0",
        "def total():\n    return 1",
        "async def total():\n    return 1",
        "class total:\n    pass",
        "import numpy as total",
        "from helpers import total",
        "import total.sub",
        "for total in range(3):\n    pass",
        "with open('f') as total:\n    pass",
        "(total := 5)",
        "try:\n    pass\nexcept Exception as total:\n    pass",
        "%matplotlib inline\ntotal = 3",
        "!echo hi\ntotal = 3",
        "total = 3 +",  # does not parse: text fallback
        "def total(:\n    pass",  # does not parse: text fallback
    ],
)
def test_name_defined_in_a_later_cell_is_cell_order(later: str) -> None:
    """Covers repair-loop R6.6. A name a later cell defines is a cell order error."""
    cells = make_cells("a = 1", "print(total)", later)
    kind = kind_of("NameError", "name 'total' is not defined", cells=cells)
    assert kind is BreakageKind.CELL_ORDER


@pytest.mark.parametrize(
    "later",
    [
        "other = 3",
        "def f():\n    total = 3\n    return total",
        "values = [total for total in range(3)]",
        "f = lambda total: total",
        "print(total)",
        "total == 3",
        "# total = 3",
    ],
)
def test_name_not_defined_by_a_later_cell_is_unknown(later: str) -> None:
    """Covers repair-loop R6.6. Without a later definition the error is not a cell order one."""
    cells = make_cells("a = 1", "print(total)", later)
    kind = kind_of("NameError", "name 'total' is not defined", cells=cells)
    assert kind is BreakageKind.UNKNOWN


def test_name_defined_only_in_an_earlier_cell_is_unknown() -> None:
    """Covers repair-loop R6.6. Only a later cell makes it a cell order error."""
    cells = make_cells("total = 3", "print(total)")
    assert kind_of("NameError", "name 'total' is not defined", cells=cells) is BreakageKind.UNKNOWN


def test_name_defined_in_a_later_cell_of_another_notebook_is_unknown() -> None:
    """Covers repair-loop R6.6. Cell order is compared inside one notebook."""
    cells = [
        *make_cells("a = 1", "print(total)"),
        *[
            RepairCell("o1", "paper/other.ipynb", 5, "total = 3"),
        ],
    ]
    assert kind_of("NameError", "name 'total' is not defined", cells=cells) is BreakageKind.UNKNOWN


@pytest.mark.parametrize("cell_id", [None, "no-such-cell"])
def test_name_error_without_a_known_failing_cell_is_unknown(cell_id: str | None) -> None:
    """Covers repair-loop R6.6. Without the failing cell there is no order to compare."""
    cells = make_cells("a = 1", "print(total)", "total = 3")
    kind = kind_of("NameError", "name 'total' is not defined", cells=cells, cell_id=cell_id)
    assert kind is BreakageKind.UNKNOWN


def test_name_in_the_failing_cell_itself_is_not_a_later_definition() -> None:
    """Covers repair-loop R6.6. The failing cell's own assignment does not count."""
    cells = make_cells("a = 1", "print(total)\ntotal = 3")
    assert kind_of("NameError", "name 'total' is not defined", cells=cells) is BreakageKind.UNKNOWN


def test_name_error_message_without_a_name_is_unknown() -> None:
    """Covers repair-loop R6.6. A NameError of another shape is not matched."""
    cells = make_cells("a = 1", "print(total)", "total = 3")
    kind = kind_of("NameError", "free variable 'total' referenced before assignment", cells=cells)
    assert kind is BreakageKind.UNKNOWN


# ---------------------------------------------------------------- hardware (R6.7)


@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        ("AssertionError", "Torch not compiled with CUDA enabled"),
        ("RuntimeError", "No CUDA GPUs are available"),
        ("RuntimeError", "Found no NVIDIA driver on your system"),
        ("RuntimeError", "CUDA error: no kernel image is available"),
        ("RuntimeError", "cuDNN error: CUDNN_STATUS_NOT_INITIALIZED"),
        ("InternalError", "Could not find a GPU device"),
        ("RuntimeError", "cudaErrorNoDevice"),
    ],
)
def test_cuda_and_gpu_errors_are_hardware(error_type: str, message: str) -> None:
    """Covers repair-loop R6.7. A CUDA or GPU requirement is hardware."""
    assert kind_of(error_type, message) is BreakageKind.HARDWARE


# ---------------------------------------------------------------- package version (R6.1)


@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        ("AttributeError", "module 'fancylib' has no attribute 'oldcall'"),
        ("AttributeError", "module 'fancylib.sub' has no attribute 'oldcall'"),
        ("ImportError", "cannot import name 'OldThing' from 'fancylib.sub' (/x/y.py)"),
    ],
)
def test_error_naming_a_package_api_in_the_message_is_package_version(
    error_type: str, message: str
) -> None:
    """Covers repair-loop R6.1. The message itself names the package."""
    assert kind_of(error_type, message) is BreakageKind.PACKAGE_VERSION


@pytest.mark.parametrize("error_type", ["AttributeError", "TypeError", "ImportError"])
def test_error_raised_inside_an_installed_package_is_package_version(error_type: str) -> None:
    """Covers repair-loop R6.1. The innermost frame outside the author's code is a package."""
    traceback = frame("/work/repo", "run.py") + frame(f"{SITE}/fancylib", "core.py")
    kind = kind_of(error_type, "'Table' object has no attribute 'append'", traceback)
    assert kind is BreakageKind.PACKAGE_VERSION


def test_removed_standard_library_api_is_unknown() -> None:
    """Covers repair-loop R6.1. The standard library is not a package with a version to pin."""
    message = "cannot import name 'Mapping' from 'collections' (/usr/lib/python3.12/collections)"
    assert kind_of("ImportError", message) is BreakageKind.UNKNOWN


def test_module_attribute_of_the_standard_library_is_unknown() -> None:
    """Covers repair-loop R6.1. A missing attribute of a standard library module is not a pin."""
    kind = kind_of("AttributeError", "module 'collections' has no attribute 'Mapping'")
    assert kind is BreakageKind.UNKNOWN


def test_error_raised_inside_the_standard_library_is_unknown() -> None:
    """Covers repair-loop R6.1. A standard library frame is not a package."""
    traceback = frame(f"{STDLIB}/json", "decoder.py")
    assert kind_of("TypeError", "expected str, got int", traceback) is BreakageKind.UNKNOWN


@pytest.mark.parametrize("error_type", ["AttributeError", "TypeError"])
def test_error_in_the_authors_own_code_is_unknown(error_type: str) -> None:
    """Covers repair-loop R6.1. Without a package in the error there is no version breakage."""
    traceback = frame("/work/repo", "run.py")
    kind = kind_of(error_type, "'NoneType' object has no attribute 'shape'", traceback)
    assert kind is BreakageKind.UNKNOWN


def test_package_frame_with_another_error_type_is_unknown() -> None:
    """Covers repair-loop R6.1. Only AttributeError, ImportError and TypeError name an API."""
    traceback = frame(f"{SITE}/fancylib", "core.py")
    assert kind_of("ValueError", "bad shape", traceback) is BreakageKind.UNKNOWN


# ---------------------------------------------------------------- order and fallthrough


def test_unknown_error_is_unknown() -> None:
    """Covers repair-loop R6. Nothing matches, so the repair agent decides."""
    assert kind_of("ZeroDivisionError", "division by zero") is BreakageKind.UNKNOWN


def test_missing_module_beats_hardware_words() -> None:
    """Covers repair-loop R6.2, R6.7. The missing module rule runs before the hardware rule."""
    kind = kind_of("ModuleNotFoundError", "No module named 'cuda_helpers'")
    assert kind is BreakageKind.MISSING_DEPENDENCY


def test_platform_path_beats_author_path() -> None:
    """Covers repair-loop R6.4, R6.5. A kaggle input path is platform lock-in."""
    message = "[Errno 2] No such file or directory: '/kaggle/input/sets/data.csv'"
    assert kind_of("FileNotFoundError", message) is BreakageKind.PLATFORM_LOCK_IN


def test_data_url_beats_connection_error() -> None:
    """Covers repair-loop R6.3, R6.8. A connection error on a data URL is a dead data link."""
    message = "Max retries exceeded with url: /files/table.csv (Caused by NewConnectionError)"
    assert kind_of("ConnectionError", message) is BreakageKind.DEAD_DATA_LINK


# ---------------------------------------------------------------- contract


def test_kind_values_match_the_fix_kinds_and_the_rest() -> None:
    """Covers repair-loop R6. Every fix kind is a breakage kind with the same value."""
    breakage = {kind.value for kind in BreakageKind}
    assert {kind.value for kind in FixKind} <= breakage
    assert breakage - {kind.value for kind in FixKind} == {"external-service", "install", "unknown"}


def test_every_kind_is_reachable() -> None:
    """Covers repair-loop R6.1-R6.8. Each breakage kind has a test input that yields it."""
    cases = {
        BreakageKind.PACKAGE_VERSION: ("AttributeError", "module 'fancylib' has no attribute 'x'"),
        BreakageKind.MISSING_DEPENDENCY: ("ModuleNotFoundError", "No module named 'fancylib'"),
        BreakageKind.DEAD_DATA_LINK: (
            "HTTPError",
            "HTTP Error 404 for https://d.example.org/a.csv",
        ),
        BreakageKind.AUTHOR_PATH: ("FileNotFoundError", "No such file: '/home/someone/a.csv'"),
        BreakageKind.PLATFORM_LOCK_IN: ("ModuleNotFoundError", "No module named 'google.colab'"),
        BreakageKind.HARDWARE: ("RuntimeError", "No CUDA GPUs are available"),
        BreakageKind.EXTERNAL_SERVICE: ("ConnectionRefusedError", "Connection refused"),
        BreakageKind.UNKNOWN: ("ValueError", "bad value"),
    }
    for expected, (error_type, message) in cases.items():
        assert kind_of(error_type, message) is expected
    cells = make_cells("a = 1", "print(total)", "total = 3")
    assert (
        kind_of("NameError", "name 'total' is not defined", cells=cells) is BreakageKind.CELL_ORDER
    )
    assert kind_of("X", "y", step_kind="install", cell_id=None) is BreakageKind.INSTALL


@given(
    error_type=st.text(max_size=30),
    message=st.text(max_size=200),
    traceback=st.text(max_size=200),
    source=st.text(max_size=200),
)
@FUZZ
def test_classify_never_raises_on_arbitrary_text(
    error_type: str, message: str, traceback: str, source: str
) -> None:
    """Covers repair-loop R6. Error text and cell sources are data; they never break it."""
    cells = [
        RepairCell("c1", NOTEBOOK, 0, source),
        RepairCell("c2", NOTEBOOK, 1, source),
        RepairCell("c3", NOTEBOOK, 2, source),
    ]
    step = make_step(error_type, message, traceback)
    signature, _ = build_signature(step, ENV)
    assert isinstance(classify(step, signature, cells), BreakageKind)
