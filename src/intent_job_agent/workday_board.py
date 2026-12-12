"""Incremental public Workday careers boards using the same CXS listing and detail endpoints as ApplyPilot."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from re import compile, fullmatch
from urllib.parse import SplitResult, unquote, urlsplit

import httpx

from .discovery import DiscoveryError, _html_to_text, _object, _objects, _optional_text, _text, _url, stable_job_id
from .domain import Job
from .network_experience import Paused, parsed_response, request

PAGE_SIZE = 20
TENANT = compile(r"([a-z0-9-]+)\.wd[0-9]{1,4}\.myworkdayjobs\.com")
LOCALE = compile(r"[a-z]{2,3}-[a-zA-Z]{2,4}")
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class Board:
    host: str
    tenant: str
    site: str

    @classmethod
    def parse(cls, value: str) -> "Board":
        url = urlsplit(_url(value, "Workday careers site"))
        host = url.hostname
        tenant = TENANT.fullmatch(host)
        path = url.path.strip("/").split("/")
        if len(path) == 2 and LOCALE.fullmatch(path[0]):
            path = path[1:]
        if not tenant or url.query or len(path) != 1 or not fullmatch(r"[A-Za-z0-9_-]{1,128}", path[0]):
            raise DiscoveryError("Expected an HTTPS Workday careers site on its Workday tenant host")
        return cls(host, tenant[1], path[0])

    @property
    def site_url(self) -> str:
        return f"https://{self.host}/{self.site}"

    @property
    def api_base(self) -> str:
        return f"https://{self.host}/wday/cxs/{self.tenant}/{self.site}"

    @property
    def list_url(self) -> str:
        return self.api_base + "/jobs"


def canonical_posting_path(url: SplitResult) -> str:
    parts = url.path.split("/")
    if (
        url.hostname
        and TENANT.fullmatch(url.hostname)
        and len(parts) > 4
        and LOCALE.fullmatch(parts[1])
        and parts[3] == "job"
    ):
        return "/" + "/".join(parts[2:])
    return url.path


def _posting_path(value: str) -> str:
    parts = value.split("/")
    if len(parts) < 3 or parts[:2] != ["", "job"]:
        raise DiscoveryError("Workday posting path must be a JobDetail path on the same site")
    for part in parts[2:]:
        decoded = unquote(part)
        if decoded in {"", ".", ".."} or any(c in decoded for c in "/\\?#%") or any(ord(c) < 32 for c in decoded):
            raise DiscoveryError("Invalid Workday posting path segment")
        if not fullmatch(r"[A-Za-z0-9_.~'%+-]+", part):
            raise DiscoveryError("Invalid Workday posting path encoding")
    return value


def _json(client: httpx.Client, url: str, timeout: float, payload: dict | None = None) -> dict:
    try:
        response = request(
            client,
            url,
            method="POST" if payload is not None else "GET",
            max_bytes=MAX_RESPONSE_BYTES,
            follow_redirects=False,
            timeout=timeout,
            headers={"Accept": "application/json"},
            **({"json": payload} if payload is not None else {}),
        )
        response.raise_for_status()
        return _object(response.json(), "Workday JSON")
    except Paused:
        raise
    except (ValueError, httpx.HTTPError) as exc:
        raise DiscoveryError(f"Could not read Workday public endpoint: {type(exc).__name__}") from exc


def _card(board: Board, company: str, item: dict) -> Job:
    path = _posting_path(_text(item.get("externalPath"), "externalPath"))
    raw_time = _optional_text(item, "postedOn")
    return Job(
        id=stable_job_id("workday", board.site_url + path),
        source="workday",
        board=board.site_url,
        url=board.site_url + path,
        company=company or board.tenant,
        title=_text(item.get("title"), "title"),
        location=_optional_text(item, "locationsText"),
        tags=[],
        attributes={"source_posted_label": raw_time} if raw_time else {},
    )


def accept_page(board, company, jobs, expected, response):
    total = response.get("total")
    if type(total) is not int or total < 0 or (expected is not None and total != expected):
        raise DiscoveryError("Workday total is invalid or changed during pagination")
    expected = total
    rows = _objects(response.get("jobPostings", [] if total == 0 else None), "jobPostings")
    if len(rows) > PAGE_SIZE or len(jobs) + len(rows) > total or (not rows and len(jobs) < total):
        raise DiscoveryError("Workday page length conflicts with the reported board total")
    for item in rows:
        job = _card(board, company, item)
        if job.id in jobs:
            raise DiscoveryError("Workday pagination repeated postings")
        jobs[job.id] = job
    return total


@parsed_response
def list_board(
    board: Board,
    *,
    company: str,
    client: httpx.Client,
    timeout: float,
    max_pages: int,
    on_page: Callable[[], None],
    delay: float = 0,
) -> list[Job]:
    jobs: dict[str, Job] = {}
    expected = None
    for page in range(max_pages):
        if page and delay:
            time.sleep(delay)
        response = _json(
            client,
            board.list_url,
            timeout,
            {"appliedFacets": {}, "limit": PAGE_SIZE, "offset": len(jobs), "searchText": ""},
        )
        total = expected = accept_page(board, company, jobs, expected, response)
        on_page()
        if len(jobs) == total:
            return list(jobs.values())
    raise DiscoveryError("Workday listing exceeded the configured page cap")


@parsed_response
def read_detail(job: Job, *, timeout_seconds: float, client: httpx.Client) -> Job:
    from .applypilot_bridge import workday_location

    board = Board.parse(job.board)
    if not job.url.startswith(board.site_url + "/"):
        raise DiscoveryError("Workday detail destination differs from the posting board")
    path = _posting_path(job.url[len(board.site_url) :])
    response = _json(client, board.api_base + path, timeout_seconds)
    detail = _object(response.get("jobPostingInfo"), "jobPostingInfo")
    description = _html_to_text(_text(detail.get("jobDescription", ""), "jobDescription", allow_empty=True))
    extra_locations = detail.get("additionalLocations")
    if extra_locations is not None and not isinstance(extra_locations, list):
        raise DiscoveryError("Workday additional locations must be a list")
    attributes = dict(job.attributes)
    for source, field in (("jobReqId", "requisition_id"), ("timeType", "employment_type")):
        if value := _optional_text(detail, source):
            attributes[field] = value
    return job.model_copy(
        update={
            "description": description,
            "location": workday_location(detail) or job.location,
            "attributes": attributes,
        }
    )
