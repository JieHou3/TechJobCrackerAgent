"""One local, model-free pass over configured public ATS boards."""

import json
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import Row, connect

import httpx

from . import avature, workday_board
from . import discovery_store as ledger
from .boards import BoardSpec, load_boards
from .config import Discovery, Settings
from .discovery import DiscoveryError, fetch_board
from .discovery_lock import collection_lock
from .domain import InvariantError
from .importing import inside
from .network_experience import ACTIVE, PENDING, Guard, Paused, scope
from .source_catalog import Catalog, load_catalog, merge_boards, plan_queries
from .store import Store


class BudgetExpired(Exception):
    """A scheduled request has no time remaining in the tick."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _root_url(spec: BoardSpec) -> str:
    if spec.provider == "workday":
        return workday_board.Board.parse(spec.board).list_url
    return {
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{spec.board}/jobs",
        "lever": f"https://api.lever.co/v0/postings/{spec.board}",
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{spec.board}",
        "avature": spec.board,
    }[spec.provider]


def _cooldown(guard: Guard, spec: BoardSpec) -> str | None:
    site = scope(_root_url(spec))[0]
    with guard.db() as db:
        row = db.execute("SELECT until FROM sites WHERE site=?", (site,)).fetchone()
    if row and row["until"] > guard.clock():
        return ledger.stamp(datetime.fromtimestamp(row["until"], UTC))
    return None


def _fetch(
    spec: BoardSpec,
    settings: Discovery,
    client: httpx.Client,
    guard: Guard,
    detail_checked: dict[str, int],
) -> ledger.FetchResult:
    pages = 0

    def count_page() -> None:
        nonlocal pages
        pages += 1

    token = ACTIVE.set(guard)
    pending = PENDING.set(None)
    try:
        result = _read_board(spec, settings, client, guard, detail_checked, count_page)
        return replace(result, pages=pages)
    except BudgetExpired:
        if attempt := PENDING.get():
            guard.finish(attempt, "success")
        return ledger.FetchResult(status="incomplete" if pages else "deferred", error="tick_budget", pages=pages)
    except Paused:
        return ledger.FetchResult(
            status="incomplete" if pages else "paused", error="paused", retry_at=_cooldown(guard, spec), pages=pages
        )
    except DiscoveryError as error:
        reason = error.__cause__
        state = "incomplete" if pages else "failed"
        if isinstance(reason, httpx.HTTPStatusError):
            code = reason.response.status_code
            if code == 429:
                return ledger.FetchResult(
                    status=state, error="rate_limit", retry_at=_cooldown(guard, spec), pages=pages
                )
            return ledger.FetchResult(status=state, error=f"http_{code}", pages=pages)
        if isinstance(reason, httpx.TransportError):
            code = "timeout" if isinstance(reason, httpx.TimeoutException) else "transport_error"
            return ledger.FetchResult(status=state, error=code, pages=pages)
        return ledger.FetchResult(status="incomplete", error="invalid_or_partial_listing", pages=pages)
    finally:
        PENDING.reset(pending)
        ACTIVE.reset(token)


def _read_board(
    spec: BoardSpec,
    settings: Discovery,
    client: httpx.Client,
    guard: Guard,
    detail_checked: dict[str, int],
    on_page: Callable[[], None],
) -> ledger.FetchResult:
    timeout = settings.timeout_seconds
    if spec.provider not in {"avature", "workday"}:
        jobs = fetch_board(
            spec.provider,
            spec.board,
            company=spec.company,
            timeout_seconds=timeout,
            client=client,
            on_page=on_page,
            max_pages=settings.incremental_lever_max_pages,
        )
        kept = [job for job in jobs if spec.keeps(job)]
        return ledger.FetchResult(
            jobs=kept,
            received=len(jobs),
            detail_errors={job.id: "missing_description" for job in kept if not job.description.strip()},
        )

    if spec.provider == "workday":
        jobs = workday_board.list_board(
            workday_board.Board.parse(spec.board),
            company=spec.company,
            client=client,
            timeout=timeout,
            max_pages=settings.incremental_workday_max_pages,
            delay=settings.incremental_workday_delay_seconds,
            on_page=on_page,
        )
        read_detail = workday_board.read_detail
    else:
        jobs = avature.list_site(
            spec.board,
            company=spec.company,
            timeout_seconds=timeout,
            request_delay_seconds=settings.avature.request_delay_seconds,
            max_pages=settings.avature.max_pages,
            client=client,
            on_page=on_page,
        )
        read_detail = avature.read_detail
    kept = [job for job in jobs if spec.keeps(job)]
    # Check the least recently attempted detail pages first, within the configured budget.
    to_check = sorted(kept, key=lambda job: (detail_checked.get(job.id, -1), job.id))
    details, errors = {}, {}
    for job in to_check[: settings.incremental_detail_limit]:
        try:
            enriched = read_detail(job, timeout_seconds=timeout, client=client)
        except (DiscoveryError, Paused):
            errors[job.id] = "detail_unavailable"
            if _cooldown(guard, spec):
                break
        else:
            details[job.id] = enriched
            if not enriched.description.strip():
                errors[job.id] = "missing_description"
    attempted = set(details) | set(errors)
    deferred = {job.id for job in kept if job.id not in attempted}
    return ledger.FetchResult(
        jobs=[details.get(job.id, job) for job in kept],
        detail_errors=errors,
        detail_deferred=deferred,
        retry_at=_cooldown(guard, spec),
        received=len(jobs),
    )


def collect_once(
    store: Store,
    source_specs: Iterable[BoardSpec],
    *,
    clock: Callable[[], datetime] = _utc_now,
    http_client: httpx.Client,
) -> dict:
    store.settings.require_external("public job discovery")
    with collection_lock(store.path) as acquired:
        if not acquired:
            raise InvariantError("Public job discovery is already running for this database")
        return _collect_locked(store, source_specs, clock=clock, http_client=http_client)


def _collect_locked(
    store: Store,
    source_specs: Iterable[BoardSpec],
    *,
    clock: Callable[[], datetime],
    http_client: httpx.Client,
    scheduled_slot: str | None = None,
) -> dict:
    settings = store.settings
    data_dir = Path(settings.storage.data_dir)
    settings.require_external("public job discovery", data_dir)
    sources = list(source_specs)
    if len({ledger.scope_key(spec) for spec in sources}) != len(sources):
        raise InvariantError("Duplicate board scope in the discovery configuration")
    ledger.migrate(store)
    run = ledger.begin_run(store, sources, clock(), scheduled_slot=scheduled_slot)
    if sources:
        guard = Guard.local(data_dir, clock=lambda: clock().timestamp())
        identity_cache = ledger.IdentityCache(store)
        for spec in sources:
            started = clock()
            result = _fetch(spec, settings.discovery, http_client, guard, ledger.detail_schedule(store.db, spec))
            source = ledger.ingest_result(store, run, spec, result, clock(), identity_cache=identity_cache)
            source.update(fetch_started_at=ledger.stamp(started), committed_at=ledger.stamp(clock()))
            with store.exclusive():
                store.db.execute(
                    "UPDATE discovery_source_runs SET report=? WHERE run_id=? AND scope=?",
                    (json.dumps(source), run, ledger.scope_key(spec)),
                )
    ledger.finish_run(store, run, clock())
    return ledger.discovery_status(store.db, run)


def _source_file(data_dir: Path, filename: str) -> Path:
    path = inside(data_dir, str(data_dir / filename))
    if path.name.casefold() in {"profile.json", ".env"}:
        raise InvariantError("Expected a public source configuration")
    return path


def _configured_sources(
    settings: Settings, catalog_file: str | None, *, allow_missing_boards: bool
) -> tuple[list[BoardSpec], Catalog, list[str]]:
    data_dir = Path(settings.storage.data_dir)
    settings.validate_storage_boundary()
    filename = settings.discovery.boards_file
    configured = data_dir / filename
    legacy = (
        load_boards(_source_file(data_dir, filename))
        if configured.exists() or configured.is_symlink() or not allow_missing_boards
        else []
    )
    catalog = load_catalog(_source_file(data_dir, catalog_file)) if catalog_file else Catalog()
    boards, overrides = merge_boards(legacy, catalog)
    return boards, catalog, overrides


def preview_plan(settings: Settings, catalog_file: str | None) -> dict:
    from .discovery_schedule import capacity_preview

    boards, catalog, overrides = _configured_sources(settings, catalog_file, allow_missing_boards=True)
    periods = {
        ledger.scope_key(b): (s.interval_minutes, s.priority == "high")
        for s in catalog.sources
        if (b := s.to_board()) is not None
    }
    sources = [
        (b, *periods.get(ledger.scope_key(b), (settings.discovery.schedule.default_interval_minutes, False)))
        for b in boards
    ]
    return {
        "catalog": catalog.preview(),
        "capacity": capacity_preview(settings, sources),
        "queries": plan_queries(),
        "board_count": len(boards),
        "legacy_overrides": overrides,
    }


def run_configured(settings: Settings, catalog_file: str | None = None) -> dict:
    settings.require_external("public job discovery")
    sources, _, _ = _configured_sources(settings, catalog_file, allow_missing_boards=bool(catalog_file))
    store = Store(settings.storage.db_path, settings)
    with closing(store.db), httpx.Client() as client:
        return collect_once(store, sources, http_client=client)


def read_status(settings: Settings, run_id: int | None) -> dict:
    settings.validate_storage_boundary()
    path = Path(settings.storage.db_path).resolve()
    if not path.exists():
        return {"status": "not_run", "sources": [], "events": []}
    with closing(connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = Row
        db.execute("BEGIN")
        return ledger.discovery_status(db, run_id)
