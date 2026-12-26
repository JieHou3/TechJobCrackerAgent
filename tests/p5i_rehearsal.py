"""Synthetic rehearsal only. No URL, existing browser, applicant data or user files accepted."""

from pathlib import Path

from playwright.sync_api import sync_playwright

from intent_job_agent.form_fill import readback

FIXTURE = Path(__file__).parent / "fixtures/p5i/application.html"
TEXT = {"first_name": "Sam", "last_name": "Example", "email": "sam@example.invalid"}
MANUAL = ["sponsor", "graduation", "consent"]
NAME = "synthetic.pdf"


def rehearse(case="normal"):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            return _scenario(browser, case)
        finally:
            browser.close()


def _scenario(browser, case):
    ctx = browser.new_context(offline=True, service_workers="block")
    requests = []
    ctx.on("request", lambda req: requests.append(req.resource_type))
    ctx.route("**/*", lambda route: route.abort())
    page = ctx.new_page()
    page.set_default_timeout(3000)
    page.set_content("<h1>Sam Example - synthetic resume</h1>")
    pdf = page.pdf()
    page.set_content(FIXTURE.read_text(encoding="utf8"))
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
    if case in {"captcha", "payment", "ssn", "arbitration"}:
        form.evaluate("(f,name)=>f.insertAdjacentHTML('beforeend','<input name='+name+'>')", case)
    elif case == "wrong_job":
        form.evaluate("f=>f.dataset.post='other'")
    elif case == "stale":
        form.evaluate("f=>f.dataset.version='2'")
    elif case == "prefilled":
        form.evaluate("f=>f.elements.email.value='existing@example.invalid'")
    elif case == "ambiguous":
        form.evaluate("f=>f.append(f.elements.email.cloneNode())")
    elif case == "unknown_option":
        form.evaluate("f=>f.elements.office.options[1].remove()")
    elif case == "different_label":
        form.evaluate("f=>f.querySelector('label').firstChild.data='Other'")
    elif case == "unnamed":
        form.evaluate("f=>f.append(document.createElement('input'))")
    elif case == "synthetic_click_guard":
        # Instrumentation self-test on this in-memory fixture only.
        form.evaluate(
            "f=>f.querySelector('button').dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true}))"
        )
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
    if case == "swapped":
        form.evaluate(
            "f=>{const a=f.elements;[a.first_name.value,a.last_name.value]=[a.last_name.value,a.first_name.value]}"
        )
    elif case == "changed_pdf":
        form.locator("[name=resume]").set_input_files(dict(name=NAME, mimeType="application/pdf", buffer=b"other"))
    elif case == "reset":
        form.evaluate("f=>f.reset()")
    elif case == "changed_post":
        form.evaluate("f=>f.dataset.post='other'")
    elif case == "silent_consent":
        form.evaluate("f=>f.elements.consent.checked=true")
    after = readback._extract(page)
    fields = readback.normalize(after)
    attachment = form.locator("[name=resume]").evaluate(
        "async n=>n.files.length===1?Array.from(new Uint8Array(await n.files[0].arrayBuffer())):[]"
    )
    if (
        identity() != ("synthetic-42", "1")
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


if __name__ == "__main__":
    print(rehearse())
