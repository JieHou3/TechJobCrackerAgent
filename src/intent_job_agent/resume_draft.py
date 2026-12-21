"""Local review-only drafting. No job text enters TeX or shell arguments."""

import base64
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .resume_match import match, verified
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


def generate(state, post, version, digest):
    job = packet(state, post, version)
    if not job:
        raise ValueError("Refresh review")
    directory = state / "resume"
    if directory.is_symlink():
        raise ValueError("Unexpected library")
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
    label = re.sub("[^A-Za-z0-9]+", "-", job.get("company") or "").strip("-")[:36] or "job"
    key = hashlib.sha256(post.encode()).hexdigest()[:16]
    root = state / "drafts"
    parent = root / (label + "-" + key)
    if not parent.resolve().is_relative_to(state.resolve()) or parent.is_symlink() or root.is_symlink():
        raise ValueError("Unexpected archive path")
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
        handoff = dict(
            schema=1,
            review_required=True,
            library_sha256=digest,
            source=library.get("origin"),
            references=library.get("additional_sources", []),
            match=info,
            job="job.json",
            draft="resume.tex",
            pdf="resume.pdf",
            constraints=["preserve_layout", "no_new_claims", "human_review", "no_submission"],
        )
        for filename, content in (("job.json", job), ("handoff.json", handoff)):
            (bundle / filename).write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf8")
        bundle.rename(target)
    return dict(
        archive=str(target),
        track=track,
        missing=info["missing"],
        matches=info["matches"],
        pdf=base64.b64encode(pdf).decode("ascii"),
    )
