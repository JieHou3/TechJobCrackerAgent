"""Public source inventory and manual nationwide search plans."""

import re
from collections import Counter
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode, urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from . import avature, workday_board
from .boards import BoardSpec
from .discovery import _url
from .domain import InvariantError

Role = Literal["ai", "applied", "industrial", "data_platform"]
Provider = Literal["greenhouse", "lever", "ashby", "avature", "workday", "smartrecruiters", "custom"]
State = Literal["candidate", "verified", "unsupported", "blocked"]

ATS_LIST_URL = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
    "lever": "https://{host}/v0/postings/{board}",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{board}",
}
ROLE_TITLES = {
    "ai": (
        "AI Engineer",
        "Forward Deployed Engineer",
        "Machine Learning Engineer",
        "Applied AI",
        "AI Solutions",
        "ML Engineer",
        "MLE",
        "Forward Deployed",
        "ML Systems",
        "ML Frameworks",
        "Machine Learning",
        "AI Engineering",
        "ML Infrastructure",
        "ML Platform",
        "AI Infrastructure",
    ),
    "applied": (
        "Data Scientist",
        "Data Science",
        "Applied Science",
        "Applied Scientist",
        "Research Engineer",
        "Decision Scientist",
        "Statistical Scientist",
    ),
    "industrial": (
        "Yield Engineer",
        "Process Integration Engineer",
        "Semiconductor Process",
        "Yield Analysis",
        "Industrial Data Science",
        "Process Control",
        "Manufacturing Data",
        "Scientific ML",
        "Computational Materials",
        "Predictive Maintenance",
        "Metrology",
    ),
    "data_platform": (
        "Data Engineer",
        "Data Platform",
        "Analytics Engineer",
        "Data Infrastructure",
        "ETL Engineer",
        "Data Engineering",
        "Data Warehousing",
    ),
}
STREAM_TERMS = {
    "new_grad": ("new grad", "entry level", "early career", "university graduate", "Engineer I", "associate"),
    "intern": ("intern", "internship", "co-op", "student", "summer"),
    "broad": (),
}
US_STATES_AND_DC = (
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV "
    "NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY"
).split()


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    company_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,79}$")
    company: str = Field(min_length=1, max_length=160)
    provider: Provider
    board: str = Field(min_length=1, max_length=240)
    region: Literal["global", "eu", "us"] = "global"
    official_careers_url: str
    verification_url: str | None = None
    verified_at: date | None = None
    verification_status: State = "candidate"
    coverage_kind: Literal["official_board"] = "official_board"
    role_families: tuple[Role, ...] = ()
    priority: Literal["high", "normal"] = "normal"
    interval_minutes: int = Field(default=120, ge=30, le=1440, multiple_of=30)
    enabled: bool = False
    access_notes: str = Field(default="", max_length=400)

    @property
    def source_key(self) -> str:
        return f"{self.provider}:{self.region}:{self.board}"

    @field_validator("board")
    @classmethod
    def canonical_board(cls, value: str, info) -> str:
        return workday_board.Board.parse(value).site_url if info.data.get("provider") == "workday" else value

    @field_validator("official_careers_url", "verification_url")
    @classmethod
    def public_url(cls, value: str | None) -> str | None:
        return _url(value, "registry URL") if value is not None else None

    @model_validator(mode="after")
    def verification_evidence(self) -> "Source":
        if self.priority == "high" and self.interval_minutes != 30:
            raise ValueError("High priority boards require an explicit 30 minute interval")
        if self.provider in ATS_LIST_URL and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", self.board):
            raise ValueError("ATS board must be a tenant token")
        if self.provider == "avature" and self.board != avature.site_url(self.board):
            raise ValueError("Avature board must use its canonical careers site address")
        if self.verification_status != "verified":
            return self
        if self.verified_at is None or self.verification_url is None:
            raise ValueError("Verified board needs a date and verification URL")
        if self.provider in ATS_LIST_URL:
            host = "api.eu.lever.co" if self.region == "eu" else "api.lever.co"
            want = urlsplit(ATS_LIST_URL[self.provider].format(board=self.board, host=host))
            evidence = urlsplit(self.verification_url)
            if (evidence.netloc, evidence.path) != (want.netloc, want.path):
                raise ValueError("Verification URL does not match the configured ATS tenant")
        elif self.provider == "avature" and urlsplit(self.verification_url).netloc != urlsplit(self.board).netloc:
            raise ValueError("Verification URL does not match the configured Avature tenant")
        elif self.provider == "workday" and self.verification_url != workday_board.Board.parse(self.board).list_url:
            raise ValueError("Verification URL does not match the configured Workday tenant and site")
        return self

    def to_board(self) -> BoardSpec | None:
        if not self.enabled or self.verification_status != "verified":
            return None
        if self.provider not in {"greenhouse", "lever", "ashby", "avature", "workday"}:
            return None
        if self.provider == "lever" and self.region == "eu":
            return None
        return BoardSpec(provider=self.provider, board=self.board, company=self.company)


class Catalog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1] = 1
    sources: tuple[Source, ...] = ()

    @model_validator(mode="after")
    def unique_sources(self) -> "Catalog":
        seen = set()
        for source in self.sources:
            key = (source.provider, source.region == "eu", source.board.casefold())
            if key in seen:
                raise ValueError("duplicate registry board")
            seen.add(key)
        return self

    def boards(self) -> list[BoardSpec]:
        return [board for source in self.sources if (board := source.to_board()) is not None]

    def preview(self) -> dict:
        runnable = [source for source in self.sources if source.to_board() is not None]
        return {
            "listed_companies": len({source.company_id for source in self.sources}),
            "runnable_companies": len({source.company_id for source in runnable}),
            "runnable_companies_by_family": {
                role: len({source.company_id for source in runnable if role in source.role_families})
                for role in ROLE_TITLES
            },
            "status_counts": dict(Counter(source.verification_status for source in self.sources)),
            "sources": [
                source.model_dump(mode="json")
                | {"source_key": source.source_key, "enabled_for_run": source in runnable}
                for source in self.sources
            ],
        }


def load_catalog(path: Path) -> Catalog:
    try:
        if path.stat().st_size > 1_000_000:
            raise ValueError("catalog exceeds 1 MB")
        return Catalog.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        # Validation reports can contain submitted field values. Keep error details limited to validation metadata.
        if isinstance(exc, ValidationError):
            messages = [item["msg"] for item in exc.errors(include_input=False)]
            detail = "; ".join(messages)
        elif isinstance(exc, yaml.YAMLError):
            detail = "invalid YAML"
        else:
            detail = str(exc)
        raise InvariantError(f"Invalid public source catalog: {detail}") from exc


def merge_boards(legacy: Iterable[BoardSpec], catalog: Catalog) -> tuple[list[BoardSpec], list[str]]:
    boards = list(legacy)
    owned = {(board.provider, board.board.casefold()) for board in boards}
    overrides = []
    for source in catalog.sources:
        board = source.to_board()
        if board is None:
            continue
        if (board.provider, board.board.casefold()) in owned:
            overrides.append(source.source_key)
        else:
            boards.append(board)
    return boards, overrides


def plan_queries() -> dict:
    cells = []
    for role, titles in ROLE_TITLES.items():
        for stream, markers in STREAM_TERMS.items():
            role_query = "(" + " OR ".join(f'"{term}"' for term in titles) + ")"
            level_query = "(" + " OR ".join(f'"{term}"' for term in markers) + ")" if markers else ""
            keywords = f"{role_query} AND {level_query}" if markers else role_query
            query = urlencode({"keywords": keywords, "location": "United States", "f_TPR": "r86400"})
            cells.append(
                {
                    "id": f"{role}.{stream}",
                    "role_family": role,
                    "stream": stream,
                    "status": "not_run",
                    "keywords": list(titles),
                    "stream_terms": list(markers),
                    "linkedin": {
                        "keywords": keywords,
                        "url": f"https://www.linkedin.com/jobs/search/?{query}",
                        "date_posted": "Past 24 hours",
                        "work_arrangement": "all",
                    },
                }
            )
    return {
        "country": "US",
        "states_and_dc": US_STATES_AND_DC,
        "location_fallbacks": ["remote", "multiple", "unknown"],
        "aggregate_lookback_hours": 72,
        "cells": cells,
    }
