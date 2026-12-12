"""Synthetic registry fixtures and nationwide search-plan assertions."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from intent_job_agent.boards import BoardSpec
from intent_job_agent.domain import InvariantError
from intent_job_agent.source_catalog import Catalog, load_catalog, merge_boards, plan_queries


def source(**updates):
    return {
        "company_id": "synthetic",
        "company": "Synthetic",
        "board": "synthetic",
        "provider": "greenhouse",
        "official_careers_url": "https://job-boards.greenhouse.io/synthetic",
        "verification_url": "https://boards-api.greenhouse.io/v1/boards/synthetic/jobs",
        "verified_at": "2026-12-11",
        "verification_status": "verified",
        "role_families": ["industrial"],
        "enabled": True,
    } | updates


def test_national_matrix_has_all_twelve_units_and_offers_territories():
    plan = plan_queries()
    cells = plan["cells"]
    assert len({(cell["role_family"], cell["stream"]) for cell in cells}) == 12
    assert plan["country"] == "US"
    assert len(set(plan["states_and_dc"])) == 51
    assert {"DC", "AK", "HI", "CA", "GA", "WA"} <= set(plan["states_and_dc"])
    assert plan["location_fallbacks"] == ["remote", "multiple", "unknown"]
    assert all(cell["status"] == "not_run" for cell in cells)
    assert all(cell["keywords"] for cell in cells)
    for cell in cells:
        url = urlsplit(cell["linkedin"]["url"])
        assert url.hostname == "www.linkedin.com"
        params = parse_qs(url.query)
        assert params["location"] == ["United States"]
        assert params["f_TPR"] == ["r86400"]
        assert "f_WT" not in params and "f_E" not in params
    assert "internship" in next(cell["linkedin"]["keywords"] for cell in cells if cell["stream"] == "intern")
    assert "new grad" in next(cell["linkedin"]["keywords"] for cell in cells if cell["stream"] == "new_grad")


def test_registry_plans_only_enabled_verified_supported_sources(tmp_path):
    file = tmp_path / "sources.yaml"
    file.write_text(
        yaml.safe_dump(
            {
                "sources": [
                    source(),
                    source(
                        company_id="second",
                        company="Second",
                        board="https://synthetic.wd1.myworkdayjobs.com/External",
                        provider="workday",
                        verification_status="unsupported",
                        verified_at=None,
                        verification_url=None,
                        official_careers_url="https://second.example/careers",
                    ),
                    source(
                        company_id="third",
                        board="third",
                        verification_status="candidate",
                        verified_at=None,
                        verification_url=None,
                        official_careers_url="https://third.example/careers",
                    ),
                ]
            }
        ),
        encoding="utf-8",
    )
    catalog = load_catalog(file)
    assert [board.board for board in catalog.boards()] == ["synthetic"]
    assert catalog.preview()["status_counts"] == {"verified": 1, "unsupported": 1, "candidate": 1}
    assert catalog.preview()["listed_companies"] == 3
    assert catalog.preview()["runnable_companies"] == 1
    assert {row["enabled_for_run"] for row in catalog.preview()["sources"]} == {False, True}


def test_catalog_preserves_legacy_board_settings_and_leaves_file_unchanged(tmp_path):
    file = tmp_path / "sources.yaml"
    file.write_text(yaml.safe_dump({"sources": [source()]}), encoding="utf-8")
    original = file.read_bytes()
    legacy = BoardSpec(provider="greenhouse", board="synthetic", company="Configured", title_include=("ML",))
    boards, overrides = merge_boards([legacy], load_catalog(file))
    assert boards == [legacy]
    assert overrides == ["greenhouse:global:synthetic"]
    assert file.read_bytes() == original


@pytest.mark.parametrize("url", ["https://127.0.0.1/jobs", "https://root:secret@example.org/jobs", "file:///jobs"])
def test_invalid_official_urls_cannot_enter_registry(url):
    with pytest.raises(ValueError):
        Catalog.model_validate({"sources": [source(official_careers_url=url)]})


def test_verified_source_requires_tenant_consistent_evidence():
    row = source(verification_url="https://boards-api.greenhouse.io/v1/boards/wrong/jobs")
    with pytest.raises(ValueError, match="tenant"):
        Catalog.model_validate({"sources": [row]})


def test_duplicate_board_is_rejected_before_collection(tmp_path):
    file = tmp_path / "sources.yaml"
    file.write_text(yaml.safe_dump({"sources": [source(), source(company_id="duplicate")]}), encoding="utf-8")
    with pytest.raises(InvariantError, match="duplicate"):
        load_catalog(file)


def test_preview_and_catalog_selection_from_the_normal_cli(tmp_path, capsys, monkeypatch):
    import json

    import yaml

    from intent_job_agent import discovery_service
    from intent_job_agent.config import Settings
    from intent_job_agent.workspace import main

    cfg = Settings.load("configs/default.yaml").model_dump(mode="json")
    cfg["storage"] = {"db_path": str(tmp_path / "agent.sqlite"), "data_dir": str(tmp_path)}
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    catalog = tmp_path / "sources.yaml"
    catalog.write_text(yaml.safe_dump({"sources": [source()]}), encoding="utf-8")
    opts = ["--config", str(config), "--catalog", "sources.yaml"]
    assert main(["discovery", "plan", *opts]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["catalog"]["runnable_companies"] == 1
    assert len(plan["queries"]["cells"]) == 12
    assert not (tmp_path / "agent.sqlite").exists()

    def collect(store, boards, **kwargs):
        assert [board.board for board in boards] == ["synthetic"]
        return {"status": "success"}

    monkeypatch.setattr(discovery_service, "collect_once", collect)
    assert main(["discovery", "run", *opts]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "success"


def test_example_inventory_has_verified_representatives_across_all_four_roles():
    catalog = load_catalog(Path("docs/examples/discovery-catalog.example.yaml"))
    report = catalog.preview()
    assert report["runnable_companies"] >= 200
    assert len({source.provider for source in catalog.sources if source.to_board()}) >= 3
    assert all(amount >= 40 for amount in report["runnable_companies_by_family"].values())


def test_priority_requires_explicit_half_hour():
    for bad in (source(priority="high"), source(priority="high", interval_minutes=120), source(interval_minutes=35)):
        with pytest.raises(ValueError):
            Catalog.model_validate({"sources": [bad]})
    item = Catalog.model_validate({"sources": [source(priority="high", interval_minutes=30)]})
    assert item.preview()["sources"][0]["interval_minutes"] == 30
