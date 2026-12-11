"""Synthetic extraction of official source candidates from local snapshots."""

import json

import pytest

from intent_job_agent.source_catalog import Catalog
from scripts.verify_discovery_catalog import candidates, posting_identity


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://boards.greenhouse.io/example/jobs/42?utm_source=external", ("greenhouse", "example", "42")),
        (
            "https://jobs.ashbyhq.com/example/abcdef12-0000-0000-0000-000000000000/application",
            ("ashby", "example", "abcdef12-0000-0000-0000-000000000000"),
        ),
        ("https://jobs.lever.co/example", None),
        ("https://jobs.lever.co.evil.example/example/abcdef12-0000-0000-0000-000000000000", None),
        ("https://user@boards.greenhouse.io/example/jobs/42", None),
        ("https://boards.greenhouse.io/example/jobs/unexpected", None),
    ],
)
def test_only_supported_direct_job_links_are_candidates(url, expected):
    assert posting_identity(url) == expected


def test_candidates_exclude_wrong_tenant_closed_foreign_and_duplicate(tmp_path):
    path = tmp_path / "synthetic.json"
    row = {
        "url": "https://boards.greenhouse.io/sampleco/jobs/42",
        "company_name": "Sample Co",
        "title": "Entry Level Data Scientist",
        "locations": ["Seattle, WA"],
        "active": True,
    }
    path.write_text(
        json.dumps(
            [
                row,
                row | {"url": "https://job-boards.greenhouse.io/sampleco/jobs/42?utm_source=seed"},
                row | {"company_name": "Wrong Company", "url": "https://boards.greenhouse.io/example/jobs/20"},
                row | {"active": False, "url": "https://boards.greenhouse.io/sampleco/jobs/43"},
                row | {"locations": ["Toronto, Canada"], "url": "https://boards.greenhouse.io/sampleco/jobs/44"},
            ]
        ),
        encoding="utf-8",
    )
    [source] = candidates([path], Catalog())
    assert source.board.board == "sampleco"
    assert source.post_keys == {"42"}
    assert source.role_families == {"applied"}
