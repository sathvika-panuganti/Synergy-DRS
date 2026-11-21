"""Optional real-browser smoke test: python -m tests.browser_smoke."""
import os
import tempfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import monotonic
from unittest.mock import patch

from flask import request
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from backend.app import create_app
from backend.services.database import Database
from tests.browser_comparisons import (
    check_comparison_failures_and_layout, check_comparison_persistence, check_prediction_handoff,
)


DRUG1 = "C#Cc1cccc(Nc2ncnc3cc(OCCOC)c(OCCOC)cc23)c1"
DRUG2 = "Cn1cncc1C(N)(c1ccc(Cl)cc1)c1ccc2c(c1)c(-c1cccc(Cl)c1)cc(=O)n2C"


def fill_prediction(page, first=DRUG1, second=DRUG2, cell="ACH-000987"):
    page.locator("#drug1").fill(first)
    page.locator("#drug2").fill(second)
    page.locator("#cell-line").select_option(cell)


def submit_prediction(page):
    with page.expect_response("**/api/predict") as response:
        page.locator('#predict-form button[type="submit"]').click()
    expect(page.locator('#predict-form button[type="submit"]')).to_be_enabled()
    return response.value


def check_guest_history_and_interpretation(browser, url):
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, ignore_https_errors=True)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    page.get_by_role("button", name="Continue as guest").click()
    page.locator("#cell-line option").nth(1).wait_for(state="attached")
    history = page.locator("#view-history")
    history.click()
    expect(page.locator("#history-status")).to_have_text("No prediction history available yet.")
    # Native modal traps keyboard focus, closes on Escape, and restores its trigger.
    page.keyboard.press("Shift+Tab")
    assert page.evaluate("document.querySelector('#account-dialog').contains(document.activeElement)")
    page.keyboard.press("Escape")
    expect(history).to_be_focused()

    fill_prediction(page)
    assert submit_prediction(page).ok
    expect(page.locator("#prediction-result")).to_contain_text("57.3899")
    expect(page.locator(".interaction-indicator.is-current")).to_have_attribute("data-interaction", "synergistic")
    history.click()
    expect(page.locator(".history-item")).to_have_count(1)
    expect(page.locator(".history-item")).to_contain_text(DRUG1)
    page.locator("#account-dialog").screenshot(path="tmp/history-desktop.png")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.locator("#account-dialog").bounding_box()["width"] <= 390
    assert page.locator("#history-table-wrap").evaluate("e => e.scrollWidth > e.clientWidth")
    page.locator("#account-dialog").screenshot(path="tmp/history-mobile.png")
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.keyboard.press("Escape")
    page.reload()
    page.get_by_role("button", name="Continue as guest").click()
    history.click()
    expect(page.locator(".history-item")).to_have_count(1)
    prediction_calls = []
    page.on("request", lambda request: prediction_calls.append(request) if request.url.endswith("/api/predict") else None)
    page.get_by_role("button", name="Use Again", exact=True).click()
    expect(page.locator("#drug1")).to_have_value(DRUG1)
    expect(page.locator("#drug2")).to_have_value(DRUG2)
    expect(page.locator("#cell-line")).to_have_value("ACH-000987")
    expect(page.locator("#drug1")).to_be_focused()
    expect(page.locator("#account-dialog")).not_to_be_visible()
    assert not prediction_calls, "Use Again ran a new prediction"

    other_cell = page.locator("#cell-line option").nth(2).get_attribute("value") or page.locator("#cell-line option").nth(2).inner_text()
    fill_prediction(page, DRUG2, DRUG1, other_cell)
    assert submit_prediction(page).ok
    history.click()
    expect(page.locator(".history-item")).to_have_count(2)
    newest = page.locator(".history-item").first
    expect(newest.locator("td").nth(1)).to_have_text(DRUG2)
    expect(newest.locator("td").nth(3)).to_have_text(other_cell)
    newest.get_by_role("button", name="Delete prediction", exact=False).click()
    expect(page.locator(".history-item")).to_have_count(1)
    page.locator("#history-clear").click()
    page.locator("#history-cancel").click()
    expect(page.locator(".history-item")).to_have_count(1)
    page.locator("#history-clear").click()
    page.locator("#history-confirm-clear").click()
    expect(page.locator("#history-status")).to_have_text("No prediction history available yet.")
    page.keyboard.press("Escape")
    page.reload()
    page.get_by_role("button", name="Continue as guest").click()
    history.click()
    expect(page.locator(".history-item")).to_have_count(0)
    page.keyboard.press("Escape")

    fill_prediction(page, "CC")
    assert submit_prediction(page).status == 400
    expect(page.locator("#prediction-result")).to_contain_text("Prediction Unavailable")
    expect(page.locator("#prediction-result")).to_contain_text("Our model depends on stored drug and biological features")
    expect(page.locator("#prediction-interpretation")).not_to_be_visible()
    history.click()
    expect(page.locator(".history-item")).to_have_count(0)
    page.keyboard.press("Escape")
    page.route("**/api/predict", lambda route: route.fulfill(
        status=503, json={"error": "The prediction model is unavailable. Please try again later."}), times=1)
    fill_prediction(page)
    assert submit_prediction(page).status == 503
    expect(page.locator("#prediction-result")).to_contain_text("model is unavailable")
    expect(page.locator("#prediction-result")).not_to_contain_text("Prediction Unavailable")
    assert page.evaluate("JSON.parse(localStorage.getItem('synergy-guest-history-v1')).length") == 0

    # Exercise exact returned-score boundaries, including a conflicting legacy API label.
    for score, category in [(-5.0001, "antagonistic"), (-5, "additive"), (0, "additive"), (10, "additive"), (10.0001, "synergistic")]:
        page.evaluate("""score => renderPrediction(document.querySelector('#prediction-result'), {
            score, classification: 'SYNERGISTIC REACTION', selected_model: 'XGBoost · DRS',
            drug1_input: 'Test A', drug2_input: 'Test B', cell_line: 'ACH-000987',
            family_scores: [{family: 'DRS', score, final: true}]
        })""", score)
        expect(page.locator(".interaction-indicator.is-current")).to_have_attribute("data-interaction", category)
        expect(page.locator(".classification")).to_contain_text(category.capitalize())
        expect(page.locator(".model-score small")).to_contain_text(category.capitalize())

    for theme in ["light", "dark"]:
        page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
        for width in [1440, 768, 390, 320]:
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (width, theme)
            if width == 390:
                assert page.locator(".interaction-grid").evaluate("e => getComputedStyle(e).gridTemplateColumns.split(' ').length") == 1
                page.screenshot(path=f"tmp/prediction-{theme}-mobile.png", full_page=True)
            if width == 1440:
                page.locator("#predict-form").screenshot(path=f"tmp/prediction-{theme}-desktop.png")
        history.click()
        assert page.locator("#account-dialog").bounding_box()["width"] <= 320
        page.keyboard.press("Escape")
    page.set_viewport_size({"width": 1200, "height": 800})
    for theme in ["light", "dark"]:
        page.evaluate("theme => { document.documentElement.dataset.theme = theme; window.scrollTo({top: 0, behavior: 'instant'}); }", theme)
        page.wait_for_function("document.querySelector('.research-photo').complete && document.querySelector('.research-photo').naturalWidth > 0")
        page.screenshot(path=f"tmp/reference-{theme}-desktop.png", animations="disabled")
    expect(page.locator("#drs-importance-title")).to_have_text("Why Drug Resistance Signatures (DRS) Matter")
    expect(page.locator(".paper-reference")).to_have_attribute("href", "https://doi.org/10.3389/fphar.2025.1614758")
    page.locator("#theme").click()
    expect(page.locator("#theme")).to_have_attribute("aria-pressed", "false")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    assert not errors, errors
    context.close()


def check_storage_failure(browser, url):
    context = browser.new_context(ignore_https_errors=True)
    context.add_init_script("Storage.prototype.setItem = function() { throw new DOMException('Storage blocked', 'QuotaExceededError'); };")
    page = context.new_page()
    page.goto(url)
    page.get_by_role("button", name="Continue as guest").click()
    page.locator("#cell-line option").nth(1).wait_for(state="attached")
    fill_prediction(page)
    assert submit_prediction(page).ok
    expect(page.locator("#prediction-result")).to_contain_text("57.3899")
    expect(page.locator("#prediction-result")).to_contain_text("Browser storage is unavailable")
    page.locator("#view-history").click()
    expect(page.locator(".history-item")).to_have_count(1)
    page.get_by_role("button", name="Use Again", exact=True).click()
    expect(page.locator("#drug1")).to_have_value(DRUG1)
    context.close()


def check_request_timeout(browser, url):
    """An unresponsive host must release the form and show a retry message."""
    context = browser.new_context(ignore_https_errors=True)
    page = context.new_page()
    try:
        page.goto(url)
        expect(page.locator('#sign-in')).to_be_visible()
        page.locator('#account-username').fill('timeout_tester')
        page.locator('#account-password').fill('a temporary test passphrase')
        page.route('**/api/login', lambda route: None)
        page.clock.install()
        with page.expect_request('**/api/login'):
            page.locator('#account-form button[type="submit"]').click()
        page.clock.fast_forward(120001)
        expect(page.locator('#account-error')).to_contain_text('Free hosting may be waking up')
        expect(page.locator('#account-form button[type="submit"]')).to_be_enabled()
    finally:
        context.close()


def check_static_image_and_font_paths(browser):
    """Images and the existing fonts must also load from a plain frontend preview."""
    frontend = Path(__file__).resolve().parents[1] / 'frontend'
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=str(frontend)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    context = browser.new_context(viewport={"width": 1200, "height": 800})
    try:
        page = context.new_page()
        page.goto(f'http://127.0.0.1:{server.server_port}/index.html')
        page.get_by_role("button", name="Continue as guest").click()
        page.wait_for_function("[...document.querySelectorAll('.brand-icon img, .hero-dna img, .research-photo')].every(image => image.complete && image.naturalWidth > 0)")
        page.evaluate('document.fonts.ready')
        for family in ('DM Sans', 'Manrope'):
            assert page.evaluate("family => [...document.fonts].some(font => font.family.includes(family) && font.status === 'loaded')", family)
        assert page.locator('.hero h1').evaluate('e => getComputedStyle(e).fontSize') == '48px'
        assert page.locator('#dashboard .brand-icon img').count() == 2
        assert page.locator('.hero-dna img').evaluate_all('images => images.every(image => image.naturalHeight > 300)')
        expect(page.locator('#theme')).to_have_text('◐')
        page.screenshot(path='tmp/restored-ui-static.png', animations='disabled')
    finally:
        context.close()
        server.shutdown()
        thread.join()
        server.server_close()


def check_site(browser, url):
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True,
                                  has_touch=True, ignore_https_errors=True)
    page = context.new_page()
    expected = page.get_by_role
    browser_errors = []
    page.on("pageerror", lambda error: browser_errors.append(str(error)))
    page.on("console", lambda message: browser_errors.append(message.text)
            if "Content Security Policy" in message.text else None)
    page.goto(url)
    expect(page.locator("#sign-in")).to_be_visible()
    expect(page.locator("#dashboard")).to_be_hidden()
    dna = page.locator(".sign-in-dna")
    assert dna.evaluate("e => getComputedStyle(e).animationIterationCount") == "infinite"
    page.emulate_media(reduced_motion="reduce")
    assert dna.evaluate("e => getComputedStyle(e).animationName") == "none"
    expected("button", name="Continue as guest").click()
    page.locator("#cell-line option").nth(1).wait_for(state="attached")
    page.locator("#drug1").fill("C#Cc1cccc(Nc2ncnc3cc(OCCOC)c(OCCOC)cc23)c1")
    page.locator("#drug2").fill("Cn1cncc1C(N)(c1ccc(Cl)cc1)c1ccc2c(c1)c(-c1cccc(Cl)c1)cc(=O)n2C")
    page.locator("#cell-line").select_option("ACH-000987")
    submit = page.locator('#predict-form button[type="submit"]')
    start = monotonic()
    with page.expect_response("**/api/predict") as response:
        submit.click()
    assert response.value.ok, response.value.status
    assert monotonic() - start >= 1.95, "Guest submission skipped the two-second delay"
    expect(page.locator("#prediction-result")).to_contain_text("57.3899")
    expected("button", name="Log in or create an account").click()
    expected("button", name="Create account", exact=True).click()
    page.locator("#account-username").fill("browser_tester")
    page.locator("#account-password").fill("testpass")
    expected("button", name="Create account", exact=True).click()
    expect(page.locator("#account-button")).to_have_text("Log out")
    expect(page.locator("#beginner-guide")).to_be_visible()
    with page.expect_response("**/api/account/beginner-guide") as saved:
        expected("button", name="Skip for now").click()
    assert saved.value.ok
    page.reload()
    expect(page.locator("#account-button")).to_have_text("Log out")
    expect(page.locator("#beginner-guide")).to_be_hidden()
    history = page.locator("#view-history")
    history.click()
    expect(page.locator("#history-status")).to_have_text("No prediction history available yet.")
    expected("button", name="Close", exact=True).click()

    # Simulate a proxy failure after the database write; the browser retry must reuse the key.
    fill_prediction(page)
    page.route("**/api/predict", lambda route: route.continue_(
        headers=route.request.headers | {"X-Test-Proxy-Failure": "1"}), times=1)
    with page.expect_response("**/api/predict") as failed:
        submit.click()
    assert failed.value.status == 502
    expect(page.locator("#prediction-result")).to_contain_text("Could not get a prediction")
    submit.click()
    expect(page.locator("#prediction-result")).to_contain_text("57.3899")
    history.click()
    expect(page.locator(".history-item")).to_have_count(1)
    expect(page.locator(".history-item")).to_contain_text("DRS")
    page.keyboard.press("Escape")
    # The signed-in header action logs out directly, while History remains separate.
    page.route("**/api/logout", lambda route: route.fulfill(
        status=503, json={"error": "Account features are unavailable. Please try again."}), times=1)
    page.locator("#account-button").click()
    expect(page.locator("#header-account-error")).to_contain_text("Account features are unavailable")
    expect(page.locator("#account-button")).to_have_text("Log out")
    page.locator("#account-button").click()
    expect(page.locator("#sign-in")).to_be_visible()
    expect(page.locator("#dashboard")).to_be_hidden()
    page.locator("#account-username").fill("browser_tester")
    page.locator("#account-password").fill("testpass")
    expected("button", name="Log in", exact=True).click()
    expect(page.locator("#sign-in")).to_be_hidden()
    expect(page.locator("#beginner-guide")).to_be_hidden()
    expected("button", name="Beginner’s Guide").click()
    expect(page.locator("#beginner-guide")).to_be_visible()
    expected("button", name="Start predicting").click()
    expect(page.locator("#drug1")).to_be_focused()
    history.click()
    expect(page.locator(".history-item")).to_have_count(1)
    # Signed-in history persists and restores all fields without executing a prediction.
    expected("button", name="Use Again", exact=True).click()
    expect(page.locator("#drug1")).to_have_value(DRUG1)
    expect(page.locator("#drug2")).to_have_value(DRUG2)
    expect(page.locator("#cell-line")).to_have_value("ACH-000987")
    history.click()
    page.locator(".history-item").get_by_role("button", name="Delete prediction", exact=False).click()
    expect(page.locator(".history-item")).to_have_count(0)
    page.keyboard.press("Escape")
    assert submit_prediction(page).ok
    history.click()
    page.locator("#history-clear").click()
    page.locator("#history-confirm-clear").click()
    expect(page.locator("#history-status")).to_have_text("No prediction history available yet.")
    assert not browser_errors, browser_errors
    context.close()


def main():
    variables = {"SYNERGY_SECRET_KEY": "testing-only-browser-key-" * 3, "SYNERGY_PROXY_HOPS": "0", "RENDER": "false"}
    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, variables), sync_playwright() as playwright:
        db = Database(path=Path(directory) / "browser.sqlite3")
        app = create_app(production=True, database=db)

        @app.after_request
        def simulated_proxy_failure(response):
            if (request.method == "POST" and request.path in {"/api/predict", "/api/comparisons"}
                    and request.headers.get("X-Test-Proxy-Failure") == "1"):
                assert response.status_code == (200 if request.path == "/api/predict" else 201)
                return app.response_class("Simulated proxy failure", status=502)
            return response

        server = make_server("127.0.0.1", 0, app, threaded=True, ssl_context="adhoc")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            browser = playwright.chromium.launch(
                channel=os.environ.get("SYNERGY_TEST_BROWSER_CHANNEL"),
                args=["--no-proxy-server", "--host-resolver-rules=MAP synergy.test 127.0.0.1"],
            )
            try:
                url = f"https://synergy.test:{server.server_port}"
                check_guest_history_and_interpretation(browser, url)
                check_storage_failure(browser, url)
                check_request_timeout(browser, url)
                check_site(browser, url)
                check_prediction_handoff(browser, url)
                check_comparison_persistence(browser, url)
                check_comparison_failures_and_layout(browser, url)
                check_static_image_and_font_paths(browser)
            finally:
                browser.close()
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
    print("Verified guest/account history, persistence, restore/edit/resubmit, delete/clear, storage failure, "
          "missing features, score boundaries, keyboard modal, responsive themes, and lost-response retry.")
    print("Verified prediction handoff, comparison request bounds, guest and account flows, saved snapshot replay, partial and total "
          "failures, failed-card retries, release mismatch, signed scores and ties, CSV, and responsive keyboard access.")


if __name__ == "__main__":
    main()
