"""Local-only R1 initialization. Layout markers are not user authorization."""

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

import yaml
from pydantic import ValidationError

from .config import Settings
from .domain import InvariantError
from .resources import default_config

MARKER = "workspace.json"
VERSION = {"version": 1, "maturity": "internal-prerelease", "execution_mode": "local_only"}


def default_workspace() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return base / "intent-job-agent" / "default"


def _inside(root: Path, value: str) -> Path:
    path = (root / value).resolve()
    if not path.is_relative_to(root):
        raise InvariantError("Workspace paths must stay inside the selected workspace")
    return path


def validate_paths(root: Path, settings: Settings) -> None:
    data = Path(settings.storage.data_dir)
    db = Path(settings.storage.db_path)
    if not data.is_absolute() or not db.is_absolute():
        raise InvariantError("Workspace storage paths must be absolute")
    if data.resolve() != root or _inside(root, str(db)) != root / "agent.sqlite":
        raise InvariantError("Workspace storage does not match its root")
    for value in (
        settings.discovery.boards_file,
        settings.discovery.applypilot_dir,
        settings.apply_list.dir,
        settings.apply.applicant_dir,
        settings.apply.letters_dir,
        settings.apply.logs_dir,
        settings.form_fill.dir,
    ):
        _inside(root, value)
    for base, values in (
        (_inside(root, settings.form_fill.dir), (settings.form_fill.recordings_dir, settings.form_fill.lists_dir)),
        (
            _inside(root, settings.apply.applicant_dir),
            (settings.form_fill.answers_file, settings.form_fill.checklist_file),
        ),
    ):
        for value in values:
            _inside(base, value)


def load_workspace(path: str | Path | None = None) -> Settings:
    root = Path(path or default_workspace()).expanduser().resolve()
    try:
        if (root / MARKER).is_symlink() or (root / "settings.yaml").is_symlink():
            raise InvariantError("Workspace marker and settings.yaml must not be symlinks")
        marker = json.loads((root / MARKER).read_text(encoding="utf-8"))
        if marker != VERSION:
            raise InvariantError("Unsupported or damaged workspace marker")
        settings = Settings.model_validate(yaml.safe_load((root / "settings.yaml").read_text(encoding="utf-8")))
        if settings.execution_mode != "local_only":
            raise InvariantError("Workspace cannot enable legacy execution")
        validate_paths(root, settings)
        return settings
    except (OSError, ValueError, ValidationError, yaml.YAMLError) as error:
        raise InvariantError(
            f"Cannot load workspace {root}; run intent-job-agent init --workspace PATH or repair it"
        ) from error


def initialize(path: str | Path | None = None) -> Path:
    root = Path(path or default_workspace()).expanduser().resolve()
    if root.exists():
        if (root / MARKER).exists() or (root / MARKER).is_symlink():
            load_workspace(root)
            return root
        if not root.is_dir() or any(root.iterdir()):
            raise InvariantError("Refusing to overwrite a non-workspace directory")
    root.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=".intent-init-", dir=root.parent))
    try:
        raw = yaml.safe_load(default_config().read_text(encoding="utf-8"))
        raw["execution_mode"] = "local_only"
        raw["storage"] = {"data_dir": str(root), "db_path": str(root / "agent.sqlite")}
        settings = Settings.model_validate(raw)
        validate_paths(root, settings)
        (staged / "settings.yaml").write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
        (staged / MARKER).write_text(json.dumps(VERSION) + "\n", encoding="utf-8")
        for file in staged.iterdir():
            file.chmod(0o600)
        # rename only onto an absent/empty target, never replace existing user files.
        staged.rename(root)
        return root
    except OSError as error:
        raise InvariantError(f"Cannot initialize workspace {root}: check directory permissions") from error
    finally:
        if staged.exists():
            shutil.rmtree(staged)


def resolve_settings(*, config: str | None = None, workspace: str | None = None) -> Settings:
    if config and workspace:
        raise InvariantError("Choose --config or --workspace, not both")
    return Settings.load(config) if config else load_workspace(workspace)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="TechJobCrackerAgent workspace and job discovery")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--workspace")
    chrome = sub.add_parser("chrome", help="open the Chrome named by chrome_user_data_dir, which /apply also uses")
    paths = chrome.add_mutually_exclusive_group()
    paths.add_argument("--config")
    paths.add_argument("--workspace")
    discovery = sub.add_parser("discovery", help="collect public job boards or read persisted results")
    operations = discovery.add_subparsers(dest="operation", required=True)
    run = operations.add_parser("run", help="perform one collection pass")
    status = operations.add_parser("status", help="read the latest or specified run without network access")
    plan = operations.add_parser("plan", help="preview public source inventory and nationwide searches")
    expansion = operations.add_parser("expansion", help="inspect phased coverage growth without installing sources")
    expansion.add_argument("--catalog", required=True)
    expansion.add_argument("--pool", required=True)
    matrix = operations.add_parser("matrix", help="search recent local observations across role families")
    matrix.add_argument("--limit", type=int, default=100)
    matrix.add_argument("--offset", type=int, default=0)
    contract = operations.add_parser("contract", help="check saved public employer pages without fetching them")
    for field in ("--catalog", "--company", "--file"):
        contract.add_argument(field, required=True)
    for command in (run, plan):
        command.add_argument("--catalog", help="source catalog YAML within the configured data directory")
    imports = operations.add_parser("import-linkedin", help="import a local file of LinkedIn posting links or alerts")
    imports.add_argument("--file", required=True, help="TXT, YAML or JSON within the configured data directory")
    leads = operations.add_parser("leads", help="read supplemental leads and query observations without network access")
    leads.add_argument("--limit", type=int, default=250)
    curated_import = operations.add_parser("import-curated", help="import a local public new-grad or internship list")
    curated_import.add_argument("--file", required=True, help="listings.json within the configured data directory")
    curated_import.add_argument("--revision", required=True, help="full Git commit SHA of the snapshot")
    curated_import.add_argument("--source", required=True, choices=("new-grad", "internship"))
    review_topic = operations.add_parser("review-topic", help="acknowledge one reviewed schema pause without fetching")
    review_topic.add_argument("--source", required=True, choices=("new-grad", "internship"))
    review_topic.add_argument("--window", required=True)
    curated = operations.add_parser("curated", help="read the latest imported public new-grad and internship leads")
    curated.add_argument("--source", choices=("new-grad", "internship"))
    curated.add_argument("--limit", type=int, default=250)
    tick = operations.add_parser("tick", help="run the latest due public discovery slot")
    tick.add_argument("--catalog", help="source catalog YAML within the configured data directory")
    tick.add_argument("--expected-runtime", help=argparse.SUPPRESS)
    tick.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    schedule = operations.add_parser("schedule", help="manage local Windows discovery scheduling")
    schedule.add_argument("action", choices=("preview", "install", "status", "disable"))
    schedule.add_argument("--catalog", help="source catalog YAML within the configured data directory")
    ticks = operations.add_parser("ticks", help="view recent local discovery slots")
    eligibility = operations.add_parser("eligibility", help="review current job qualifications and quoted evidence")
    eligibility.add_argument("--facts", help="optional YAML facts within the configured data directory")
    eligibility.add_argument("--cursor", help="next_cursor from the previous eligibility page")
    eligibility.add_argument("--limit", type=int, default=100)
    coverage = operations.add_parser("coverage", help="render daily discovery coverage without network access")
    coverage.add_argument("--catalog")
    coverage.add_argument("--day", help="date in the configured timezone (YYYY-MM-DD)")
    coverage.add_argument("--format", choices=("json", "html"), default="json")
    repair = operations.add_parser("repair", help="inspect historical pilot identities")
    repair.add_argument("action", choices=("plan", "build", "verify", "rehearse"))
    repair.add_argument("--candidate", help="relative path returned by repair build")
    repair.add_argument("--backup", action="store_true", help="save a new isolated SQLite snapshot")
    acceptance = operations.add_parser("acceptance", help="report measured Phase 1 gates and missing evidence")
    for option in ("--catalog", "--sample-a", "--sample-b"):
        acceptance.add_argument(option)
    freeze = operations.add_parser("freeze", help="archive a new independent audit with current screening evidence")
    freeze.add_argument("--file", required=True)
    freeze.add_argument("--facts")
    audit = operations.add_parser("audit", help="compare independent holdout observations with official records")
    audit.add_argument("--evidence", help="local stage receipts for a frozen audit sample")
    audit.add_argument("--file", required=True, help="local JSON holdout within the configured data directory")
    for command in (
        run,
        contract,
        matrix,
        expansion,
        status,
        plan,
        imports,
        leads,
        curated_import,
        curated,
        review_topic,
        tick,
        ticks,
        schedule,
        eligibility,
        coverage,
        repair,
        audit,
        freeze,
        acceptance,
    ):
        selection = command.add_mutually_exclusive_group()
        selection.add_argument("--config")
        selection.add_argument("--workspace")
    status.add_argument("--run-id", type=int)
    args = parser.parse_args(argv)
    try:
        if args.command == "chrome":
            from . import browser_session

            binding = browser_session.open_instance(resolve_settings(config=args.config, workspace=args.workspace))
            print(f"Chrome: {binding.profile}")
            return 0
        if args.command == "discovery":
            from .discovery_service import preview_plan, read_status, run_configured

            settings = resolve_settings(config=args.config, workspace=args.workspace)
            if args.operation in {"import-linkedin", "leads"}:
                from .discovery_leads import import_configured, read_leads

                report = (
                    import_configured(settings, args.file)
                    if args.operation == "import-linkedin"
                    else read_leads(settings, args.limit)
                )
                print(json.dumps(report))
                return 0
            if args.operation in {"import-curated", "curated"}:
                from .discovery_curated import import_configured, read_curated

                report = (
                    import_configured(settings, args.source, args.revision, args.file)
                    if args.operation == "import-curated"
                    else read_curated(settings, args.source, args.limit)
                )
                print(json.dumps(report))
                return 0
            if args.operation == "expansion":
                from .discovery_expansion import expansion

                print(json.dumps(expansion(settings, args.catalog, args.pool)))
                return 0
            if args.operation == "matrix":
                from .discovery_matrix import search

                print(json.dumps(search(settings, limit=args.limit, offset=args.offset)))
                return 0
            if args.operation == "contract":
                from .discovery_contract import check_contract

                print(json.dumps(check_contract(settings, args.catalog, args.company, args.file)))
                return 0
            if args.operation == "review-topic":
                from .discovery_topics import review_pause

                print(json.dumps(review_pause(settings, args.source, args.window)))
                return 0
            if args.operation == "repair":
                from .discovery_repair import build_copy, repair_plan, verify_copy

                if args.action == "rehearse":
                    from .discovery_rehearsal import rehearse

                    report = rehearse(settings)
                elif args.action == "verify":
                    report = verify_copy(settings, args.candidate)
                else:
                    report = (
                        build_copy(settings) if args.action == "build" else repair_plan(settings, backup=args.backup)
                    )
                print(json.dumps(report))
                return 0
            if args.operation == "acceptance":
                from .discovery_acceptance import readiness

                print(json.dumps(readiness(settings, args.catalog, args.sample_a, args.sample_b)))
                return 0
            if args.operation == "freeze":
                from .discovery_archive import capture

                print(json.dumps(capture(settings, args.file, args.facts)))
                return 0
            if args.operation == "audit":
                from .discovery_audit import read_audit

                print(json.dumps(read_audit(settings, args.file, args.evidence)))
                return 0
            if args.operation == "coverage":
                from datetime import date

                from .discovery_coverage import html_report, read_coverage

                try:
                    day = date.fromisoformat(args.day) if args.day else None
                except ValueError as error:
                    raise InvariantError("Coverage day must be an ISO date") from error
                report = read_coverage(settings, args.catalog, day)
                print(html_report(report) if args.format == "html" else json.dumps(report))
                return 0
            if args.operation == "eligibility":
                from .discovery_eligibility import read_eligibility

                print(json.dumps(read_eligibility(settings, args.facts, args.limit, cursor=args.cursor)))
                return 0
            if args.operation == "schedule":
                from .discovery_windows_task import manage

                config = args.config or str(Path(args.workspace or default_workspace()) / "settings.yaml")
                print(json.dumps(manage(settings, args.action, config=config, catalog=args.catalog)))
                return 0
            if args.operation in {"tick", "ticks"}:
                from .discovery_schedule import read_ticks, run_configured_tick

                if args.operation == "ticks":
                    print(json.dumps(read_ticks(settings)))
                    return 0
                if args.scheduled:
                    from .discovery_schedule import logged_tick

                    return logged_tick(settings, args.catalog, args.expected_runtime)
                report = run_configured_tick(settings, args.catalog)
                print(json.dumps(report))
                return {"partial": 3, "failed": 4}.get(report["status"], 0)
            if args.operation == "run":
                report = run_configured(settings, args.catalog)
                print(json.dumps(report))
                return {"partial": 3, "failed": 4}.get(report["status"], 0)
            if args.operation == "plan":
                print(json.dumps(preview_plan(settings, args.catalog)))
                return 0
            print(json.dumps(read_status(settings, args.run_id)))
            return 0
        root = initialize(args.workspace)
    except (InvariantError, OSError, sqlite3.Error, ValidationError, yaml.YAMLError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(
        f"Workspace: {root}\nInternal prerelease, local-only; "
        "personal data and business permissions are not configured."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())


def validate_applicant(root: Path, applicant) -> None:
    paths = [applicant.profile, *applicant.cover_letter_context, *applicant.apply_agent_read]
    paths += [p for resume in applicant.resumes for p in (resume.text, resume.pdf)]
    paths += [p for p in (applicant.resume_selection, applicant.cover_letter_skill) if p is not None]
    for path in paths:
        _inside(root, str(path))
