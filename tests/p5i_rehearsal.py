"""Synthetic fault injection for the fixed offline workbench rehearsal."""

from intent_job_agent.rehearsal import NAME, _launch


def rehearse(case="normal"):
    return _launch(lambda form: _before(form, case), lambda form: _after(form, case))


def _before(form, case):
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


def _after(form, case):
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
