"""Tests for the GitHub repository and DOI rules of link-pulse, on ``httpx.MockTransport``.

Covers link-pulse R2.6 and R2.7 (with R2.8: ``dead`` only for a GitHub API 404 and a doi.org
404). GitHub requests go through ``core.http``; DOI links go through ``LinkProbe``. No network.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

import httpx
import pytest

from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import Secret
from necromancer_worker.link_pulse.addresses import IPAddress
from necromancer_worker.link_pulse.config import LinkPulseSettings
from necromancer_worker.link_pulse.probe import LinkProbe, LookupFailed, NxDomain
from necromancer_worker.link_pulse.special import doi_url, github_state, is_github_repo
from necromancer_worker.link_pulse.types import LinkState

TOKEN_TEXT = "synthetic-token-value"
REPO_URL = "https://github.com/example-owner/example-repo"
API_URL = "https://api.github.com/repos/example-owner/example-repo"

Handler = Callable[[httpx.Request], httpx.Response]


class GithubHarness:
    """A ``core.http`` client on a recording mock transport."""

    def __init__(self, handler: Handler, attempts: int = 2) -> None:
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))

        def recording(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            clock.advance(timedelta(seconds=seconds))

        self.http = HttpClient(
            HttpPolicy(max_attempts=attempts, backoff_base_s=0.0, default_min_interval_s=0.0),
            clock=clock,
            sleep=sleep,
            transport=httpx.MockTransport(recording),
        )


def _status(status: int) -> Handler:
    return lambda request: httpx.Response(status, json={"full_name": "x"})


# is_github_repo -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/example-owner/example-repo",
        "http://github.com/example-owner/example-repo",
        "https://www.github.com/example-owner/example-repo/",
        "https://GitHub.com/example-owner/example-repo.git",
        "https://github.com/example-owner/example.repo_1#readme",
        "https://github.com/example-owner/example-repo?tab=readme-ov-file",
        "  https://github.com/example-owner/example-repo  ",
    ],
)
def test_is_github_repo_accepts_repository_urls(url: str) -> None:
    """Covers link-pulse R2.6: owner/repo URLs, with .git, slash, query or fragment, qualify."""
    assert is_github_repo(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/example-owner",
        "https://github.com/",
        "https://github.com/example-owner/example-repo/blob/main/a.py",
        "https://github.com/example-owner/example-repo/issues/3",
        "https://github.com/orgs/example-org/people",
        "https://github.com/orgs/example-org",
        "https://github.com/sponsors/example-owner",
        "https://github.com/example-owner/..",
        "https://github.com/-bad/example-repo",
        "https://github.com/example-owner/bad repo",
        "https://gist.github.com/example-owner/0123456789abcdef",
        "https://raw.githubusercontent.com/example-owner/example-repo/main/a.py",
        "https://github.com.example.invalid/example-owner/example-repo",
        "https://user@github.com/example-owner/example-repo",
        "https://github.com:8443/example-owner/example-repo",
        "ftp://github.com/example-owner/example-repo",
        "https://example.org/example-owner/example-repo",
        "https://github.com/example-owner/example-repo%2Fextra",
        "not a url",
        "",
    ],
)
def test_is_github_repo_rejects_everything_else(url: str) -> None:
    """Covers link-pulse R2.6 and R2.8: only a repository link uses the API lookup."""
    assert not is_github_repo(url)


# github_state ---------------------------------------------------------------------------------


def test_repository_found_is_alive() -> None:
    """Covers link-pulse R2.6: API 200 is alive, from one GET to api.github.com."""
    h = GithubHarness(_status(200))
    result = github_state(REPO_URL, h.http)
    assert (result.state, result.reason) == (LinkState.ALIVE, "http_2xx")
    assert [(r.method, str(r.url)) for r in h.requests] == [("GET", API_URL)]
    assert result.final_url == REPO_URL
    assert [(hop.method, hop.status, hop.url) for hop in result.hops] == [("GET", 200, API_URL)]


def test_archived_repository_is_alive() -> None:
    """Covers link-pulse R2.6: an archived repository still answers 200 and is alive."""
    h = GithubHarness(lambda r: httpx.Response(200, json={"archived": True, "disabled": False}))
    assert github_state(REPO_URL, h.http).state is LinkState.ALIVE


def test_repository_404_is_dead() -> None:
    """Covers link-pulse R2.6 and R2.8: API 404 is dead, with a single request and no retry."""
    h = GithubHarness(_status(404))
    result = github_state(REPO_URL, h.http)
    assert (result.state, result.reason) == (LinkState.DEAD, "http_404")
    assert result.final_url is None
    assert len(h.requests) == 1


def test_dot_git_and_slash_suffixes_ask_for_the_bare_repository() -> None:
    """Covers link-pulse R2.6: ``.git`` and a trailing slash are not part of the repo name."""
    h = GithubHarness(_status(200))
    github_state("https://github.com/example-owner/example-repo.git/", h.http)
    assert str(h.requests[0].url) == API_URL


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, "access_denied"),
        (403, "access_denied"),
        (301, "http_other"),
        (302, "http_other"),
        (400, "http_other"),
        (410, "http_other"),
        (451, "http_other"),
        (204, "http_other"),
    ],
)
def test_other_statuses_are_could_not_check(status: int, reason: str) -> None:
    """Covers link-pulse R2.6 and R2.8: no other answer makes a GitHub link dead or alive."""
    h = GithubHarness(_status(status))
    result = github_state(REPO_URL, h.http)
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, reason)
    assert len(h.requests) == 1


@pytest.mark.parametrize(
    ("status", "reason"), [(429, "http_429"), (500, "http_5xx"), (503, "http_5xx")]
)
def test_unavailable_statuses_are_could_not_check_after_retries(status: int, reason: str) -> None:
    """Covers link-pulse R2.6 and R3.3: 429 and 5xx exhaust the retries, then could_not_check."""
    h = GithubHarness(_status(status), attempts=3)
    result = github_state(REPO_URL, h.http)
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, reason)
    assert len(h.requests) == 3
    assert result.hops[-1].status == status


def test_transient_failure_then_success_is_alive() -> None:
    """Covers link-pulse R2.6: a 503 followed by a 200 is alive."""
    answers = iter([503, 200])
    h = GithubHarness(lambda r: httpx.Response(next(answers)))
    assert github_state(REPO_URL, h.http).state is LinkState.ALIVE
    assert len(h.requests) == 2


def test_timeout_is_could_not_check() -> None:
    """Covers link-pulse R2.6: a timeout is could_not_check / timeout, never dead."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    result = github_state(REPO_URL, GithubHarness(handler).http)
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "timeout")
    assert result.hops[-1].status is None


def test_connection_error_is_could_not_check() -> None:
    """Covers link-pulse R2.6: a connection error is could_not_check / connection_error."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    result = github_state(REPO_URL, GithubHarness(handler).http)
    assert (result.state, result.reason) == (LinkState.COULD_NOT_CHECK, "connection_error")


@pytest.mark.parametrize("url", ["https://example.org/a/b", "https://github.com/example-owner"])
def test_non_repository_url_is_refused_without_a_request(url: str) -> None:
    """Covers link-pulse R2.6: ``github_state`` serves repository links only."""
    h = GithubHarness(_status(200))
    with pytest.raises(ValueError, match="not a GitHub repository"):
        github_state(url, h.http)
    assert h.requests == []


# The token ------------------------------------------------------------------------------------


def test_token_is_sent_as_bearer_to_api_github_com_only() -> None:
    """Covers link-pulse R2.6: the token goes in the Authorization header of api.github.com."""
    h = GithubHarness(_status(200))
    github_state(REPO_URL, h.http, Secret(TOKEN_TEXT))
    (request,) = h.requests
    assert request.url.host == "api.github.com"
    assert request.headers["Authorization"] == f"Bearer {TOKEN_TEXT}"
    assert request.headers["Accept"] == "application/vnd.github+json"


def test_no_token_means_no_authorization_header() -> None:
    """Covers link-pulse R2.6: without a token (or with an empty one) nothing is sent."""
    h = GithubHarness(_status(200))
    github_state(REPO_URL, h.http)
    github_state(REPO_URL, h.http, None)
    github_state(REPO_URL, h.http, Secret(""))
    assert len(h.requests) == 3
    assert all("Authorization" not in r.headers for r in h.requests)


def test_token_is_never_forwarded_on_a_redirect() -> None:
    """Covers link-pulse R2.6: a redirect to another host is not followed, so no token leaves."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            return httpx.Response(301, headers={"Location": "https://elsewhere.example.invalid/x"})
        return httpx.Response(200)

    h = GithubHarness(handler)
    result = github_state(REPO_URL, h.http, Secret(TOKEN_TEXT))
    assert result.state is LinkState.COULD_NOT_CHECK
    assert {r.url.host for r in h.requests} == {"api.github.com"}


def test_token_does_not_leak_into_the_result() -> None:
    """Covers link-pulse R2.6: neither the result nor its text forms carry the token."""
    h = GithubHarness(_status(404))
    result = github_state(REPO_URL, h.http, Secret(TOKEN_TEXT))
    assert TOKEN_TEXT not in repr(result)
    assert TOKEN_TEXT not in str(Secret(TOKEN_TEXT))


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/example-owner/example-repo/../../../other",
        "https://github.com/example-owner/exam ple",
    ],
)
def test_crafted_paths_never_change_the_api_host_or_path(url: str) -> None:
    """Covers link-pulse R2.6: the API URL is built from validated owner and repo only."""
    h = GithubHarness(_status(200))
    if is_github_repo(url):
        github_state(url, h.http, Secret(TOKEN_TEXT))
        assert {r.url.host for r in h.requests} == {"api.github.com"}
    else:
        with pytest.raises(ValueError, match="not a GitHub repository"):
            github_state(url, h.http, Secret(TOKEN_TEXT))
        assert h.requests == []


# doi_url --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("10.0000/synthetic.paper", "https://doi.org/10.0000/synthetic.paper"),
        ("  10.0000/synthetic.paper  ", "https://doi.org/10.0000/synthetic.paper"),
        ("doi:10.0000/synthetic.paper", "https://doi.org/10.0000/synthetic.paper"),
        ("DOI: 10.0000/synthetic.paper", "https://doi.org/10.0000/synthetic.paper"),
        ("https://doi.org/10.0000/synthetic.paper", "https://doi.org/10.0000/synthetic.paper"),
        ("http://dx.doi.org/10.0000/synthetic.paper", "https://doi.org/10.0000/synthetic.paper"),
        ("https://www.doi.org/10.0000/synthetic.paper", "https://doi.org/10.0000/synthetic.paper"),
        ("https://DOI.org/10.0000/synthetic.paper", "https://doi.org/10.0000/synthetic.paper"),
        (
            "https://doi.org/10.0000/synthetic.paper?utm=1#frag",
            "https://doi.org/10.0000/synthetic.paper",
        ),
        ("10.12345.2/a(b)c;d", "https://doi.org/10.12345.2/a(b)c;d"),
        ("https://doi.org/10.0000/a%2Fb", "https://doi.org/10.0000/a/b"),
        ("10.0000/with space", None),
    ],
)
def test_doi_url_maps_a_doi_to_the_resolver(text: str, expected: str | None) -> None:
    """Covers link-pulse R2.7: every DOI form maps to https://doi.org/<doi>."""
    assert doi_url(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not a doi",
        "10.1/short-prefix",
        "10.0000/",
        "https://example.org/10.0000/synthetic.paper",
        "https://doi.org.example.invalid/10.0000/x",
        "https://doi.org/",
        "https://doi.org/not-a-doi",
        "ftp://doi.org/10.0000/x",
        "https://user@doi.org/10.0000/x",
        "11.0000/x",
        "arXiv:2101.00001",
    ],
)
def test_doi_url_rejects_non_dois(text: str) -> None:
    """Covers link-pulse R2.7: text that is not a DOI maps to nothing."""
    assert doi_url(text) is None


def test_doi_url_is_idempotent() -> None:
    """Covers link-pulse R2.7: mapping an already mapped address changes nothing."""
    once = doi_url("doi:10.0000/synthetic(paper)")
    assert once is not None
    assert doi_url(once) == once


# DOI through LinkProbe ------------------------------------------------------------------------


class _Dns:
    def __init__(self, table: dict[str, Sequence[IPAddress] | NxDomain | LookupFailed]) -> None:
        self._table = table

    def resolve(self, host: str) -> Sequence[IPAddress] | NxDomain | LookupFailed:
        return self._table.get(host, [ip_address("93.184.216.34")])


def _probe(handler: Handler, requests: list[httpx.Request]) -> LinkProbe:
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))

    def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    def sleep(seconds: float) -> None:
        clock.advance(timedelta(seconds=seconds))

    return LinkProbe(
        LinkPulseSettings(),
        transport=httpx.MockTransport(recording),
        dns=_Dns({}),
        clock=clock,
        sleep=sleep,
    )


def _doi_probe(text: str, handler: Handler) -> tuple[LinkState, str, list[httpx.Request]]:
    address = doi_url(text)
    assert address is not None
    requests: list[httpx.Request] = []
    result = _probe(handler, requests).probe(address)
    return result.state, result.reason, requests


def test_registered_doi_redirecting_to_a_live_page_is_alive() -> None:
    """Covers link-pulse R2.7: a resolving DOI (redirect, then 200) is alive."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["Host"] == "doi.org":
            return httpx.Response(302, headers={"Location": "https://publisher.example.org/p/1"})
        return httpx.Response(200)

    state, reason, requests = _doi_probe("10.0000/synthetic.paper", handler)
    assert (state, reason) == (LinkState.ALIVE, "http_2xx")
    assert requests[0].headers["Host"] == "doi.org"
    assert requests[0].url.path == "/10.0000/synthetic.paper"


def test_unregistered_doi_404_is_dead_after_the_get_confirmation() -> None:
    """Covers link-pulse R2.7 and R2.8: doi.org HEAD 404 confirmed by GET 404 is dead."""
    state, reason, requests = _doi_probe("doi:10.0000/unregistered", lambda r: httpx.Response(404))
    assert (state, reason) == (LinkState.DEAD, "http_404")
    assert [r.method for r in requests] == ["HEAD", "GET"]


def test_doi_head_404_with_get_200_is_not_dead() -> None:
    """Covers link-pulse R2.7: the GET confirmation can overturn a HEAD 404."""
    state, _, _ = _doi_probe(
        "10.0000/synthetic.paper",
        lambda r: httpx.Response(404 if r.method == "HEAD" else 200),
    )
    assert state is LinkState.ALIVE


def test_doi_resolver_outage_is_could_not_check() -> None:
    """Covers link-pulse R2.7: a doi.org 5xx is could_not_check, never dead."""
    state, reason, _ = _doi_probe("10.0000/synthetic.paper", lambda r: httpx.Response(503))
    assert (state, reason) == (LinkState.COULD_NOT_CHECK, "http_5xx")
