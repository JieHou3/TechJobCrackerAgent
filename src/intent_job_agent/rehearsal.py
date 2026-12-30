"""Synthetic rehearsal only. No URL, existing browser, applicant data or user files accepted."""

import hashlib
import json
from contextlib import closing
from datetime import UTC, datetime
from uuid import uuid4

from playwright.sync_api import sync_playwright

from intent_job_agent.form_fill import readback

from .application_review import source
from .discovery_lock import collection_lock
from .workbench import private
from .workbench_prep import _prepared_job

PAGE = """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; form-action 'none'">
<title>Synthetic application</title>
<h1>Example Robotics · AI Engineer Intern · Synthetic</h1>
<form data-post="synthetic-42" data-version="1" autocomplete="off">
<p><label>First Name <input required name="first_name"></label></p>
<p><label>Last Name <input required name="last_name"></label></p>
<p><label>Email <input type="email" required name="email"></label></p>
<p><label>Resume/CV <input type="file" required name="resume"></label></p>
<p><label>Preferred office <select name="office">
<option value="">Choose</option><option>San Diego</option></select></label></p>
<p><label>Will you need sponsorship? <select required name="sponsor">
<option value="">Choose</option><option>Yes</option><option>No</option></select></label></p>
<p><label>Graduation date <input required name="graduation"></label></p>
<p><label><input type="checkbox" name="consent"> I accept the terms</label></p>
<button type="submit">Submit application</button>
</form>"""
TEMPLATE = hashlib.sha256(PAGE.encode()).hexdigest()
TEXT = {"first_name": "Sam", "last_name": "Example", "email": "sam@example.invalid"}
MANUAL = ["sponsor", "graduation", "consent"]
NAME = "synthetic.pdf"


def rehearse():
    return _launch(None, None)


def _launch(before_test, after_test):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            return _scenario(browser, before_test, after_test)
        finally:
            browser.close()


def _scenario(browser, before_test, after_test):
    ctx = browser.new_context(offline=True, service_workers="block")
    requests = []
    ctx.on("request", lambda req: requests.append(req.resource_type))
    ctx.route("**/*", lambda route: route.abort())
    page = ctx.new_page()
    page.set_default_timeout(3000)
    page.set_content("<h1>Sam Example - synthetic resume</h1>")
    pdf = page.pdf()
    page.set_content(PAGE)
    page.evaluate("""() => {
        window.attempts=0;
        document.addEventListener("click",e=>{
          if(e.target.closest("button[type=submit],input[type=submit]")){e.preventDefault();window.attempts++}
        },true);
        document.addEventListener('submit',e=>{e.preventDefault();window.attempts++},true);
        HTMLFormElement.prototype.submit=()=>{window.attempts++};
        HTMLFormElement.prototype.requestSubmit=()=>{window.attempts++};
    }""")
    form = page.locator("form")
    if before_test:
        before_test(form)
    labels = [
        "First Name",
        "Last Name",
        "Email",
        "Resume/CV",
        "Preferred office",
        "Will you need sponsorship?",
        "Graduation date",
        "I accept the terms",
    ]

    def identity():
        return (form.get_attribute("data-post"), form.get_attribute("data-version"))

    def controls():
        return form.evaluate("f=>Array.from(f.elements,n=>[n.name,n.value,n.checked])")

    before = controls()
    form.evaluate("""f=>{
        window.writes=new Set();
        for(const type of ['input','change'])f.addEventListener(type,e=>window.writes.add(e.target),true)
    }""")
    snapshot = readback._extract(page)
    expected = [*TEXT, "resume", "office", *MANUAL]
    names = form.locator("[name]").evaluate_all("nodes=>nodes.map(n=>n.name)")
    blank = form.evaluate("f=>Array.from(f.elements).every(n=>n.type==='checkbox'?!n.checked:!n.value)")
    if (
        identity() != ("synthetic-42", "1")
        or [v[0] for v in before] != expected + [""]
        or [field.question for field in readback.normalize(snapshot)] != labels
        or page.evaluate("window.attempts")
        or names != expected
        or not blank
        or not readback.page_state(snapshot).before_submit
        or form.locator("[name=office] option").all_text_contents() != ["Choose", "San Diego"]
    ):
        if controls() != before:
            raise ValueError("Preflight modified the page")
        return dict(
            status="blocked",
            filled=page.evaluate("window.writes.size"),
            requests=len(requests),
            submits=page.evaluate("window.attempts"),
        )
    for key, value in TEXT.items():
        form.locator(f"[name={key}]").fill(value)
    form.locator("[name=office]").select_option(label="San Diego")
    form.locator("[name=resume]").set_input_files(dict(name=NAME, mimeType="application/pdf", buffer=pdf))
    if after_test:
        after_test(form)
    after = readback._extract(page)
    fields = readback.normalize(after)
    attachment = form.locator("[name=resume]").evaluate(
        "async n=>n.files.length===1?Array.from(new Uint8Array(await n.files[0].arrayBuffer())):[]"
    )
    if (
        page.url != "about:blank"
        or form.locator("[name]").evaluate_all("nodes=>nodes.map(n=>n.name)") != expected
        or page.evaluate("window.writes.size") != 5
        or identity() != ("synthetic-42", "1")
        or bytes(attachment) != pdf
        or not readback.page_state(after).before_submit
        or [f.question for f in fields] != labels
        or [f.value for f in fields] != [*TEXT.values(), NAME, "San Diego", "", "", ""]
        or page.evaluate("window.attempts")
        or requests
    ):
        raise ValueError("Incomplete synthetic readback")
    if (
        form.locator("[name=sponsor]").input_value()
        or form.locator("[name=graduation]").input_value()
        or form.locator("[name=consent]").is_checked()
    ):
        raise ValueError("Manual fields changed")
    return dict(
        status="awaiting_user",
        filled=page.evaluate("window.writes.size"),
        manual=MANUAL,
        requests=len(requests),
        submits=page.evaluate("window.attempts"),
    )


def _identity(state, payload, digest, secret):
    prepared, job = _prepared_job(state, payload, digest, secret)
    source(job)
    draft, checksum, _ = payload["ticket"].split(".")
    keys = dict(
        name=draft,
        post=payload["post"],
        version=payload["version"],
        seq=prepared["review_seq"],
        digest=digest,
        checksum=checksum,
    )
    with closing(private(state)) as db:
        row = db.execute("SELECT * FROM draft_registry WHERE name=?", (draft,)).fetchone()
        if row is None or dict(row) != keys:
            raise ValueError("Unregistered draft")
    return keys


def _now():
    return datetime.now(UTC).isoformat()


def _report(identity, run, started, finished):
    fields = [
        dict(name=name, source="synthetic_pdf" if name == "resume" else "synthetic", result="verified")
        for name in [*TEXT, "resume", "office"]
    ]
    fields.extend(
        dict(name=name, source="manual", result="needs_review", reason=reason)
        for name, reason in zip(MANUAL, ["sponsorship", "graduation_plan", "personal_consent"], strict=True)
    )
    return dict(
        **identity,
        id=run,
        template=TEMPLATE,
        started=started,
        finished=finished,
        fields=fields,
        status="awaiting_user",
        step="readback_verified",
        synthetic=True,
        requests=0,
        submits=0,
    )


def review(state, payload, digest, secret):
    """Validate the local archive. Only the built-in synthetic page reaches Chromium."""
    with collection_lock(state / "rehearsal") as held:
        if not held:
            raise ValueError("Rehearsal busy")
        with closing(private(state, False)) as db:
            db.execute("BEGIN IMMEDIATE")
            identity = _identity(state, payload, digest, secret)
            draft = identity["name"]
            row = db.execute(
                """SELECT * FROM rehearsals WHERE draft=? AND template=?
                           ORDER BY rowid DESC LIMIT 1""",
                (draft, TEMPLATE),
            ).fetchone()
            if row and row["status"] == "awaiting_user":
                expected = _report(identity, row["id"], row["started"], row["finished"])
                if not isinstance(row["report"], str) or json.loads(row["report"]) != expected:
                    raise ValueError("Rehearsal changed")
                return expected
            run = uuid4().hex
            started = _now()
            with db:
                db.execute("UPDATE rehearsals SET status='interrupted',finished=? WHERE status='running'", (started,))
                db.execute(
                    "INSERT INTO rehearsals VALUES (?,?,?,'running',?,NULL,NULL)", (run, draft, TEMPLATE, started)
                )
            try:
                outcome = rehearse()
                if outcome != dict(status="awaiting_user", filled=5, manual=MANUAL, requests=0, submits=0):
                    raise ValueError("Unverified rehearsal")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if _identity(state, payload, digest, secret) != identity:
                        raise ValueError("Preparation changed")
                    report = _report(identity, run, started, _now())
                    updated = db.execute(
                        """UPDATE rehearsals SET status='awaiting_user',finished=?,report=?
                            WHERE id=? AND status='running'""",
                        (report["finished"], json.dumps(report), run),
                    )
                    if updated.rowcount != 1:
                        raise ValueError("Rehearsal changed")
                return report
            except Exception:
                with db:
                    db.execute(
                        "UPDATE rehearsals SET status='blocked',finished=? WHERE id=? AND status='running'",
                        (_now(), run),
                    )
                raise ValueError("Local rehearsal stopped. Verify draft and browser.") from None
