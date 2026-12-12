"""Local, non-authoritative contract evidence for employer sources."""

import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

from .discovery import DiscoveryError, _url
from .discovery_service import _source_file
from .domain import InvariantError
from .source_catalog import load_catalog
from .workday_board import Board, accept_page


def _custom(source, doc):
    nodes = doc.get("@graph", [doc]) if isinstance(doc, dict) else doc
    if not isinstance(nodes, list):
        raise ValueError
    host = urlsplit(source.official_careers_url).hostname
    records = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError
        if node.get("@type") != "JobPosting":
            continue
        url = _url(node["url"], "job URL")
        parsed = urlsplit(url)
        title = node["title"]
        if (
            parsed.hostname != host
            or parsed.query
            or parsed.fragment
            or not parsed.path.strip("/")
            or not isinstance(title, str)
            or not title.strip()
        ):
            raise ValueError
        places = node.get("jobLocation", [])
        countries = set()
        for place in places if isinstance(places, list) else [places]:
            country = place["address"].get("addressCountry")
            if isinstance(country, dict):
                country = country.get("name")
            if country is not None:
                if not isinstance(country, str) or not country.strip():
                    raise ValueError
                countries.add(country.strip())
        record = dict(url=url, title=title, countries=sorted(countries))
        if records.setdefault(url, record) != record:
            raise ValueError
    if not records:
        raise ValueError
    return list(records.values())


def check_contract(settings, catalog, company, filename):
    settings.validate_storage_boundary()
    base = Path(settings.storage.data_dir)
    sources = [s for s in load_catalog(_source_file(base, catalog)).sources if s.company_id == company]
    if len(sources) != 1 or not filename.lower().endswith(".json"):
        raise InvariantError("Expected one catalog employer and one JSON snapshot")
    source = sources[0]
    with _source_file(base, filename).open("rb") as f:
        raw = f.read(32 * 1024 * 1024 + 1)
    if len(raw) > 32 * 1024 * 1024:
        raise InvariantError("Contract file exceeds 32 MiB")
    try:
        doc = json.loads(raw)
        pages = 1
        if source.provider == "custom":
            records = _custom(source, doc)
        elif source.provider == "workday":
            board = Board.parse(source.board)
            jobs = {}
            total = None
            if not isinstance(doc, list) or not 1 <= len(doc) <= settings.discovery.incremental_workday_max_pages:
                raise ValueError
            pages = len(doc)
            for page in doc:
                if not isinstance(page, dict) or len(jobs) == total:
                    raise ValueError
                total = accept_page(board, source.company, jobs, total, page)
            if len(jobs) != total:
                raise ValueError
            records = [dict(url=j.url, title=j.title, location=j.location) for j in jobs.values()]
        else:
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError, DiscoveryError, RecursionError) as exc:
        raise InvariantError("Invalid or incomplete public employer contract") from exc
    return dict(
        company=company,
        source=source.source_key,
        enabled=source.enabled,
        coverage_verified=False,
        status=source.verification_status,
        sha256=hashlib.sha256(raw).hexdigest(),
        pages=pages,
        unique=len(records),
        records=records,
    )
