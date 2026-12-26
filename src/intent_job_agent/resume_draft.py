"""Local review-only drafting. No job text enters TeX or shell arguments."""

import base64
import hashlib
import hmac
import json
import re
import shutil
import subprocess
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .resume_match import match, verified
from .workbench import private
from .workbench_prep import packet


def compile_pdf(path):
    compiler = shutil.which("pdflatex")
    if not compiler:
        raise ValueError("Missing pdflatex")
    result = subprocess.run(
        [compiler, "-no-shell-escape", "-halt-on-error", "-interaction=nonstopmode", "resume.tex"],
        cwd=path,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=35,
    )
    if result.returncode or not re.search(rb"Output written on resume\.pdf \(1 page,", result.stdout):
        raise ValueError("Check PDF layout or dependencies")


def archive_parent(state, post, job):
    label = re.sub("[^A-Za-z0-9]+", "-", job.get("company") or "").strip("-")[:36] or "job"
    key = hashlib.sha256(post.encode()).hexdigest()[:16]
    root = state / "drafts"
    parent = root / (label + "-" + key)
    if parent.resolve() != state.resolve() / "drafts" / parent.name or parent.is_symlink() or root.is_symlink():
        raise ValueError("Unexpected archive path")
    return parent


def signature(secret, post, version, job, digest, name, checksum):
    fields = [post, version, job, digest, name, checksum]
    return hmac.digest(secret, json.dumps(fields, sort_keys=True).encode(), "sha256").hex()


def render(state, job, digest):
    directory = state / "resume"
    if directory.is_symlink():
        raise ValueError("Unexpected library")
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid library digest")
    versioned = directory / digest
    if versioned.is_symlink() or versioned.resolve() != directory.resolve() / digest:
        raise ValueError("Unexpected library version")
    if versioned.is_dir():
        directory = versioned
    library = json.loads(verified(directory, dict(file="library.json", sha256=digest)))
    info = match(library, job)
    track = info["track"]
    template = verified(directory, library["templates"][track])
    if template.count("@@PROJECTS@@") != 1 or template.count("@@SUMMARY@@") != 1:
        raise ValueError("Template markers")
    blocks = [verified(directory, library["projects"][key]) for key in info["order"]]
    text = template.replace("@@SUMMARY@@", library["summaries"][track]).replace(
        "@@PROJECTS@@", "\n\\vspace{4pt}\n".join(blocks)
    )
    return library, info, text


def _handoff(library, info, digest):
    track = info["track"]
    grouped = "track_projects" in library
    return dict(
        schema=1,
        review_required=True,
        library_sha256=digest,
        source=track if grouped else library.get("origin"),
        references=list(info["sources"].values()) if grouped else library.get("additional_sources", []),
        match=info,
        job="job.json",
        draft="resume.tex",
        pdf="resume.pdf",
        constraints=["preserve_layout", "no_new_claims", "human_review", "no_submission"],
    )


def verified_attachment(state, payload, digest, secret):
    if (
        not isinstance(payload, dict)
        or set(payload) != {"post", "version", "ticket"}
        or not all(isinstance(v, str) for v in payload.values())
    ):
        raise ValueError("Invalid request")
    post, version = payload["post"], payload["version"]
    ticket = payload["ticket"]
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{10}[.][a-f0-9]{64}[.][a-f0-9]{64}", ticket):
        raise ValueError("Invalid ticket")
    name, checksum, mac = ticket.split(".")
    job = packet(state, post, version)
    if not job or not hmac.compare_digest(signature(secret, post, version, job, digest, name, checksum), mac):
        raise ValueError("Refresh review")
    library, info, text = render(state, job, digest)
    parent = archive_parent(state, post, job)
    path = parent / name / "resume.pdf"
    if path.resolve() != parent.resolve() / name / "resume.pdf" or path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Unexpected archive")
    for filename, expected in [
        ("job.json", json.dumps(job, ensure_ascii=False, indent=2)),
        ("handoff.json", json.dumps(_handoff(library, info, digest), ensure_ascii=False, indent=2)),
        ("resume.tex", text),
    ]:
        item = path.with_name(filename)
        if item.is_symlink() or item.read_bytes() != expected.encode():
            raise ValueError("Archive changed")
    pdf = path.read_bytes()
    if hashlib.sha256(pdf).hexdigest() != checksum or packet(state, post, version) != job:
        raise ValueError("Draft changed")
    return job, pdf


def download(state, payload, digest, secret):
    _, pdf = verified_attachment(state, payload, digest, secret)
    return dict(pdf=base64.b64encode(pdf).decode("ascii"))


def generate(state, post, version, digest, secret):
    job = packet(state, post, version)
    if not job:
        raise ValueError("Refresh review")
    library, info, text = render(state, job, digest)
    parent = archive_parent(state, post, job)
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:10])
    with tempfile.TemporaryDirectory(dir=parent) as temporary:
        tmp = Path(temporary)
        (tmp / "resume.tex").write_bytes(text.encode())
        compile_pdf(tmp)
        if packet(state, post, version) != job:
            raise ValueError("Review changed")
        pdf = (tmp / "resume.pdf").read_bytes()
        bundle = tmp / "bundle"
        bundle.mkdir()
        for name in ("resume.tex", "resume.pdf"):
            (tmp / name).rename(bundle / name)
        handoff = _handoff(library, info, digest)
        for filename, content in (("job.json", job), ("handoff.json", handoff)):
            (bundle / filename).write_bytes(json.dumps(content, ensure_ascii=False, indent=2).encode())
        bundle.rename(target)
    checksum = hashlib.sha256(pdf).hexdigest()
    with closing(private(state, False)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if packet(state, post, version) != job:
            raise ValueError("Preparation changed")
        db.execute(
            "INSERT INTO draft_registry VALUES(?,?,?,?,?,?)",
            (target.name, post, version, job["review_seq"], digest, checksum),
        )
    return _result(target, info, signature(secret, post, version, job, digest, target.name, checksum), checksum)


def _registered(state, post, version, digest, expected):
    job = packet(state, post, version)
    if not job or (expected is not None and expected != job["review_seq"]):
        raise ValueError("No current preparation")
    with closing(private(state)) as db:
        rows = db.execute(
            """SELECT name,checksum FROM draft_registry
          WHERE post=? AND version=? AND seq=? AND digest=? ORDER BY rowid DESC""",
            (post, version, job["review_seq"], digest),
        ).fetchall()
    if not rows:
        raise ValueError("No registered draft")
    return job, dict(rows)


def archives(state, post, version, digest, expected):
    _, records = _registered(state, post, version, digest, expected)
    return {"archives": [n for n in records if re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{10}", n)]}


def reopen(state, post, version, digest, secret, name=None, expected=None):
    job, records = _registered(state, post, version, digest, expected)
    if name is None:
        name = next(iter(records))
    if name not in records or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{10}", name):
        raise ValueError("Unknown draft")
    checksum = records[name]
    mac = signature(secret, post, version, job, digest, name, checksum)
    payload = dict(post=post, version=version, ticket=f"{name}.{checksum}.{mac}")
    verified_attachment(state, payload, digest, secret)
    _, info, _ = render(state, job, digest)
    return _result(archive_parent(state, post, job) / name, info, mac, checksum) | {"archives": list(records)}


def _result(target, info, mac, checksum):
    track = info["track"]
    return dict(
        archive=str(target),
        track=track,
        missing=info["missing"],
        matches=info["matches"],
        ticket=f"{target.name}.{checksum}.{mac}",
    )
