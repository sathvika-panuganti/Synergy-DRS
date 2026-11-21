"""Real-browser checks for computing, exporting and saving comparisons."""

import csv
from codecs import BOM_UTF8
from io import StringIO
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from playwright.sync_api import expect


PREDICT = "**/api/predict"
CARD_IDS = ("card-1", "card-2", "card-3")


def fields(example):
    return {key: example[key] for key in ("drug1", "drug2", "cell_line")}


def card(page, card_id):
    return page.locator(f'fieldset[data-comparison-id="{card_id}"]')


def fill_card(page, card_id, inputs):
    fieldset = card(page, card_id)
    for name in ("drug1", "drug2"):
        fieldset.locator(f'[name="{name}"]').fill(inputs[name])
    fieldset.locator('[name="cell_line"]').select_option(inputs["cell_line"])


def statuses(page, status):
    return page.locator(f"#compare-result-cards [data-result-status={status}]")


def result_ids(page):
    return page.locator("#compare-result-cards [data-result-id]").evaluate_all(
        "headers => headers.map(header => header.dataset.resultId)"
    )


def open_guest_page(context, url):
    page = context.new_page()
    page.goto(url)
    page.get_by_role("button", name="Continue as guest").click()
    link = page.get_by_role("link", name="Compare Combinations", exact=True)
    link.focus()
    page.keyboard.press("Enter")
    assert page.evaluate("location.hash") == "#compare"
    expect(page.locator("#compare-submit")).to_be_enabled()
    expect(page.locator("#compare-form fieldset")).to_have_count(2)
    return page


def sign_up(page, username):
    page.locator("#compare-login").click()
    page.get_by_role("button", name="Create account", exact=True).click()
    page.locator("#account-username").fill(username)
    page.locator("#account-password").fill("a temporary comparison test passphrase")
    page.get_by_role("button", name="Create account", exact=True).click()
    expect(page.locator("#account-button")).to_have_text("Log out")
    page.get_by_role("button", name="Skip for now").click()


def read_csv(page, *, keyboard=False):
    export = page.locator("#compare-export")
    with page.expect_download() as download:
        if keyboard:
            export.press("Enter")
        else:
            export.click()
    transfer = download.value
    assert transfer.suggested_filename == "synergy-drs-comparison.csv"
    payload = Path(transfer.path()).read_bytes()
    assert payload.startswith(BOM_UTF8)
    rows = list(csv.reader(StringIO(payload.decode("utf-8-sig"), newline=""), strict=True))
    assert all(len(row) == len(rows[0]) for row in rows)
    return rows


def api_json(page, path):
    return page.evaluate("path => fetch('/api/' + path).then(response => response.json())", path)


def check_prediction_handoff(browser, url):
    context = browser.new_context(viewport={"width": 390, "height": 844}, ignore_https_errors=True)
    try:
        page = open_guest_page(context, url)
        recommendations = api_json(page, "options")["recommendations"]
        samples = [fields(sample) for sample in recommendations["synergistic"] + recommendations["not_synergistic"]]
        distinct = list({tuple(sample.values()): sample for sample in samples}.values())
        assert len(distinct) >= 4
        calls = []
        page.on("request", lambda request: calls.append(request) if request.url.endswith("/api/predict") else None)
        add = page.get_by_role("button", name="Add to Comparison", exact=True)
        expect(add).to_have_count(0)

        def predict(inputs):
            page.locator("#drug1").fill(inputs["drug1"])
            page.locator("#drug2").fill(inputs["drug2"])
            page.locator("#cell-line").select_option(inputs["cell_line"])
            with page.expect_response(PREDICT) as response:
                page.locator('#predict-form button[type="submit"]').click()
            assert response.value.ok
            expect(add).to_be_visible()
            badge = page.locator(".result-side-actions .classification").bounding_box()
            button = add.bounding_box()
            assert button["y"] >= badge["y"] + badge["height"]
            assert abs(button["x"] + button["width"] - badge["x"] - badge["width"]) < 2
            expect(add).to_have_class("button primary")

        for index, (card_id, inputs) in enumerate(zip(CARD_IDS, distinct), 1):
            predict(inputs)
            if index == 1:
                page.locator("#drug1").fill("Unsubmitted edit")
                add.press("Enter")
                add.click()
                expect(page.locator("#compare-status")).to_contain_text("already in Combination 1")
                expect(card(page, "card-2").locator('[name="drug1"]')).to_have_value("")
            else:
                add.click()
            expect(page.locator("#compare-cards fieldset")).to_have_count(max(2, index))
            expect(card(page, card_id).locator('[name="drug1"]')).to_be_focused()
            for field, value in inputs.items():
                expect(card(page, card_id).locator(f'[name="{field}"]')).to_have_value(value)
            assert len(calls) == index, "Adding a card unexpectedly ran inference"

        card(page, "card-2").locator('[name="drug2"]').fill("")
        predict(distinct[3])
        add.click()
        expect(page.locator("#compare-status")).to_contain_text("All three comparison cards are in use")
        expect(page.locator("#compare-status")).to_be_focused()
        expect(page.locator("#compare-cards fieldset")).to_have_count(3)
        for card_id, inputs in zip(CARD_IDS, distinct):
            for field, value in inputs.items():
                expected = "" if card_id == "card-2" and field == "drug2" else value
                expect(card(page, card_id).locator(f'[name="{field}"]')).to_have_value(expected)
        assert len(calls) == 4
    finally:
        context.close()


def check_comparison_persistence(browser, url):
    context = browser.new_context(viewport={"width": 1440, "height": 980},
                                  ignore_https_errors=True, accept_downloads=True)
    try:
        page = open_guest_page(context, url)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        options = api_json(page, "options")
        recommendations = options["recommendations"]
        examples = recommendations["synergistic"] + recommendations["not_synergistic"]
        first = fields(examples[0])
        second = fields(next(example for example in examples if example["cell_line"] != first["cell_line"]))
        third = fields(recommendations["not_synergistic"][0])
        predict_requests = []
        page.on("request", lambda request: predict_requests.append(request)
                if request.url.endswith("/api/predict") else None)
        for card_id, inputs in zip(CARD_IDS, (first, second)):
            fill_card(page, card_id, inputs)

        # Native required-field checks run before any requests are dispatched.
        card(page, "card-2").locator('[name="drug2"]').fill("")
        page.locator("#compare-submit").click()
        assert not card(page, "card-2").locator('[name="drug2"]').evaluate("field => field.validity.valid")
        assert not predict_requests
        fill_card(page, "card-2", second)
        page.locator("#compare-submit").click()
        expect(statuses(page, "success")).to_have_count(2)
        expect(page.locator(".compare-guidance")).to_contain_text("Use the same cell line")
        expect(page.locator("#compare-result-cards [data-reference-id]")).to_have_count(0)
        page.locator("#compare-technical summary").click()
        table = page.locator("#compare-result-table")
        expect(table.get_by_role("rowheader", name="Classification", exact=True)).to_be_visible()
        expect(table.get_by_role("rowheader", name="Website classification", exact=True)).to_be_visible()
        for heading in ("Drug 1 structure", "Drug 2 structure", "API classification"):
            expect(table.get_by_role("rowheader", name=heading, exact=True)).to_have_count(0)
        assert len(predict_requests) == 2
        for request in predict_requests:
            assert request.post_data_json["save_history"] is False
            assert request.headers["x-synergy-account"] == "guest"
        expect(page.locator("#compare-cell-warning")).to_be_visible()
        expect(page.locator("#compare-results")).to_contain_text("greater clinical effectiveness")
        expect(page.locator("#compare-save")).to_be_disabled()
        assert len(read_csv(page)) == 3
        with page.expect_download() as excel:
            page.get_by_role("button", name="Export Excel").click()
        assert excel.value.suggested_filename == "synergy-drs-comparison.xlsx"
        with ZipFile(excel.value.path()) as archive:
            sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        assert sheet.findtext(".//m:c[@r='B4']/m:is/m:t", namespaces=ns) == "DRS score"
        assert float(sheet.findtext(".//m:c[@r='B5']/m:v", namespaces=ns)) > 10
        assert page.evaluate("JSON.parse(localStorage.getItem('synergy-guest-history-v1') || '[]').length") == 0

        sign_up(page, "comparison_browser_saver")
        expect(card(page, "card-1").locator('[name="drug1"]')).to_have_value(first["drug1"])
        expect(card(page, "card-2").locator('[name="cell_line"]')).to_have_value(second["cell_line"])
        expect(page.locator("#compare-save")).to_be_disabled()
        assert len(predict_requests) == 2, "Signing in unexpectedly ran a prediction"
        user_id = api_json(page, "account")["user"]["id"]
        page.locator("#compare-add").click()
        expect(page.locator("#compare-form fieldset")).to_have_count(3)
        expect(page.locator("#compare-add")).to_be_disabled()
        card(page, "card-3").locator("[data-card-action=remove]").click()
        expect(page.locator("#compare-form fieldset")).to_have_count(2)
        page.locator("#compare-add").click()
        third_id = page.locator("#compare-form fieldset").nth(2).get_attribute("data-comparison-id")
        second["cell_line"] = third["cell_line"] = first["cell_line"]
        fill_card(page, "card-2", second)
        fill_card(page, third_id, third)
        card(page, third_id).locator("[data-card-action=swap]").click()
        third["drug1"], third["drug2"] = third["drug2"], third["drug1"]
        expect(card(page, third_id).locator('[name="drug1"]')).to_have_value(third["drug1"])
        page.locator("#compare-submit").click()
        expect(statuses(page, "success")).to_have_count(3)
        expect(page.locator("#compare-cell-context")).to_contain_text("Same cell line")
        reference = page.locator('[data-reference-id="card-2"]')
        reference.press("Enter")
        expect(reference).to_be_focused()
        expect(reference).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#compare-reference")).to_contain_text("Combination 2")
        expect(page.locator(".compare-score-gap")).to_have_count(2)
        assert len(predict_requests) == 5
        assert all(request.headers["x-synergy-account"] == user_id for request in predict_requests[2:])
        assert all(request.post_data_json["save_history"] is False for request in predict_requests[2:])
        expect(page.locator("#compare-save")).to_be_enabled()
        page.locator("#compare-sort").select_option("ascending")

        # Lose the response after the server commits, then retry the same save.
        page.route("**/api/comparisons", lambda route: route.continue_(
            headers=route.request.headers | {"X-Test-Proxy-Failure": "1"}), times=1)
        with page.expect_response("**/api/comparisons") as failed:
            page.locator("#compare-save").click()
        assert failed.value.status == 502
        expect(page.locator("#compare-save")).to_be_enabled()
        with page.expect_response("**/api/comparisons") as replay:
            page.locator("#compare-save").click()
        assert replay.value.status == 200
        assert replay.value.request.headers["idempotency-key"] == failed.value.request.headers["idempotency-key"]
        saved = replay.value.json()["comparison"]
        original_order = ["card-1", "card-2", third_id]
        assert [item["id"] for item in saved["cards"]] == original_order
        assert [fields(item) for item in saved["cards"]] == [first, second, third]
        assert api_json(page, "history")["history"] == []
        assert len(api_json(page, "comparisons")["comparisons"]) == 1

        page.reload()
        expect(page.locator("#account-button")).to_have_text("Log out")
        page.locator("#compare-saved summary").click()
        page.locator("[data-open-comparison]").click()
        expect(statuses(page, "success")).to_have_count(3)
        assert result_ids(page) == original_order
        expect(card(page, third_id).locator('[name="drug2"]')).to_have_value(third["drug2"])
        assert len(predict_requests) == 5, "Opening a saved snapshot ran a prediction"
        expect(page.locator("#compare-save")).to_be_disabled()
        assert not errors, errors
    finally:
        context.close()


def check_comparison_failures_and_layout(browser, url):
    context = browser.new_context(viewport={"width": 1440, "height": 960},
                                  ignore_https_errors=True, accept_downloads=True)
    try:
        page = open_guest_page(context, url)
        sign_up(page, "comparison_browser_charts")
        page.locator("#compare-add").click()
        options = api_json(page, "options")
        cell = options["cell_lines"][0]
        drug1_values = ("A, with \"quotes\"", '=HYPERLINK("https://example.invalid","B")', "C")
        for card_id, drug1 in zip(CARD_IDS, drug1_values):
            fill_card(page, card_id, {"drug1": drug1, "drug2": "Second drug", "cell_line": cell})

        # A retained route acts as a server response gate without sleeping in the app.
        held = []
        requests = []
        fixtures = {
            drug1_values[0]: (-4, "release-local"),
            drug1_values[1]: (429, None),
            drug1_values[2]: (503, None),
        }

        def finish(route):
            payload = route.request.post_data_json
            score, release = fixtures[payload["drug1"]]
            if score == 429:
                route.fulfill(status=429, headers={"Retry-After": "1"},
                              json={"error": "Too many requests."})
            elif score == 503:
                route.fulfill(status=503, json={"error": 'Prediction unavailable,\n"réessayer".'})
            else:
                route.fulfill(json={
                    "score": score, "classification": "NOT A SYNERGISTIC REACTION",
                    "model": "XGBoost", "feature_family": "DRS", "release_id": release,
                    "drug1_input": payload["drug1"], "drug2_input": payload["drug2"],
                    "drug1_smiles": "CC", "drug2_smiles": "CO", "cell_line": payload["cell_line"],
                })

        def receive(route):
            payload = route.request.post_data_json
            assert payload["save_history"] is False
            requests.append(payload["drug1"])
            if len(requests) <= 2:
                held.append(route)
            else:
                finish(route)

        page.route(PREDICT, receive)
        with page.expect_request(lambda request: request.url.endswith("/api/predict")
                                 and request.post_data_json["drug1"] == drug1_values[1]):
            page.locator("#compare-submit").click()
        expect(page.locator("#compare-submit")).to_be_disabled()
        expect(statuses(page, "loading")).to_have_count(2)
        expect(statuses(page, "queued")).to_have_count(1)
        expect(page.locator("#compare-export")).to_be_disabled()
        assert page.locator("#compare-export").get_attribute("href") is None
        page.locator("#compare-form").evaluate("form => form.requestSubmit()")
        assert len(held) == 2 and len(requests) == 2
        finish(held[1])
        expect(page.locator('#compare-result-table th[data-result-id="card-2"]')).to_have_attribute(
            "data-result-status", "error")
        finish(held[0])
        expect(statuses(page, "success")).to_have_count(1)
        expect(statuses(page, "error")).to_have_count(2)
        assert requests == list(drug1_values[:2]), "A queued card was dispatched after the rate limit was known"
        expect(page.locator("#compare-result-table")).to_contain_text("paused this combination before sending it")
        expect(page.locator("#compare-partial")).to_be_visible()
        expect(page.locator("#compare-result-table")).to_contain_text("1 second")
        expect(page.locator("#compare-save")).to_be_disabled()

        page.locator('[data-retry-id="card-3"]').click()
        expect(page.locator("#compare-result-table")).to_contain_text("Prediction unavailable")
        assert requests == list(drug1_values)
        rows = read_csv(page)
        assert len(rows) == 4
        assert drug1_values[0] in rows[1]
        assert "'" + drug1_values[1] in rows[2]
        assert len(set(rows[0])) == 12
        score_index = rows[0].index("DRS score")
        assert float(rows[1][score_index]) == -4 and rows[2][score_index] == rows[3][score_index] == ""
        assert rows[1][rows[0].index("Website classification")] == "Additive Interaction"
        assert rows[1][rows[0].index("Classification")] == "NOT A SYNERGISTIC REACTION"
        assert rows[1][rows[0].index("Feature family")] == "DRS"
        assert rows[1][rows[0].index("Release ID")] == "release-local"
        assert 'Prediction unavailable,\n"réessayer".' in rows[3]

        fixtures[drug1_values[1]] = (-4, "release-local")
        page.locator('[data-retry-id="card-2"]').click()
        expect(statuses(page, "success")).to_have_count(2)
        assert requests == [*drug1_values, drug1_values[1]], "Retry reran a completed card"
        expect(page.locator("#compare-save")).to_be_enabled()
        fixtures[drug1_values[2]] = (-12, "release-different")
        page.locator('[data-retry-id="card-3"]').click()
        expect(statuses(page, "success")).to_have_count(3)
        expect(page.locator("#compare-release-warning")).to_be_visible()
        expect(page.locator("#compare-save")).to_be_disabled()
        expect(page.locator("#compare-result-cards [data-reference-id]")).to_have_count(0)
        page.locator("#compare-technical summary").click()
        expect(page.locator("#compare-result-table th[data-highest-score]")).to_have_count(2)
        result_table = page.locator("#compare-result-table")
        expect(result_table).to_contain_text("Additive Interaction")
        expect(result_table).to_contain_text("Antagonistic Interaction")
        expect(result_table).to_contain_text("NOT A SYNERGISTIC REACTION")
        expect(result_table).not_to_contain_text("Synergistic Interaction")
        chart = page.locator("#compare-chart svg")
        baseline = float(chart.locator("[data-chart-baseline]").get_attribute("x1"))
        bars = chart.locator("rect[data-chart-bar]").evaluate_all(
            "bars => bars.map(bar => [Number(bar.getAttribute('x')), Number(bar.getAttribute('width'))])"
        )
        assert len(bars) == 3 and all(x < baseline and width > 0 and abs(x + width - baseline) < .1
                                     for x, width in bars), bars
        dispatched = len(requests)
        page.locator("#compare-sort").select_option("ascending")
        assert result_ids(page) == ["card-3", "card-1", "card-2"]
        assert [row[0] for row in read_csv(page, keyboard=True)[1:]] == [
            "Combination 3", "Combination 1", "Combination 2",
        ]
        page.locator("#compare-sort").select_option("descending")
        assert result_ids(page) == list(CARD_IDS)
        assert len(requests) == dispatched, "Sorting ran new predictions"

        for theme in ("light", "dark"):
            page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
            for width in (1440, 768, 390, 320):
                page.set_viewport_size({"width": width, "height": 960})
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (theme, width)
                table = page.get_by_role("region", name="Combination results table")
                page.get_by_role("region", name="Predicted DRS score chart").focus()
                page.keyboard.press("Tab")
                expect(table).to_be_focused()
                assert table.evaluate("table => getComputedStyle(table).outlineStyle !== 'none'")
                if width <= 390:
                    assert table.evaluate("table => table.scrollWidth > table.clientWidth")
        page.set_viewport_size({"width": 1440, "height": 960})

        fixtures.update({value: (0, "release-local") for value in drug1_values})
        page.locator("#compare-submit").click()
        expect(statuses(page, "success")).to_have_count(3)
        expect(chart).to_be_visible()
        expect(chart.locator("[data-chart-baseline]")).to_have_count(1)
        expect(chart.locator("circle[data-chart-bar]")).to_have_count(3)
        expect(page.locator("#compare-result-table th[data-highest-score]")).to_have_count(3)

        fixtures.update({value: (503, None) for value in drug1_values})
        page.locator("#compare-submit").click()
        expect(statuses(page, "error")).to_have_count(3)
        expect(page.locator("#compare-partial")).to_be_visible()
        expect(page.locator("#compare-chart")).not_to_be_visible()
        expect(page.locator("#compare-save")).to_be_disabled()
        assert all(row[score_index] == "" for row in read_csv(page)[1:])

        # In-flight work is invalidated if inputs or the browser account changes.
        page.unroute(PREDICT, receive)
        page.route(PREDICT, lambda route: None)
        with page.expect_request(PREDICT):
            page.locator("#compare-submit").click()
        field = card(page, "card-1").locator('[name="drug1"]')
        field.fill("Edited while waiting")
        expect(page.locator("#compare-submit")).to_be_enabled()
        expect(statuses(page, "success")).to_have_count(0)
        field.fill(drug1_values[0])
        with page.expect_request(PREDICT):
            page.locator("#compare-submit").click()
        expect(page.locator("#compare-cancel")).to_be_visible()
        page.locator("#compare-cancel").click()
        expect(page.locator("#compare-submit")).to_be_enabled()
        expect(statuses(page, "success")).to_have_count(0)
        with page.expect_request(PREDICT):
            page.locator("#compare-submit").click()
        page.locator("#account-button").click()
        page.get_by_role("button", name="Continue as guest").click()
        expect(page.locator("#account-button")).to_have_text("Log in")
        expect(page.locator("#compare-submit")).to_be_enabled()
        expect(statuses(page, "success")).to_have_count(0)
        expect(card(page, "card-1").locator('[name="drug1"]')).to_have_value(drug1_values[0])
    finally:
        context.close()
