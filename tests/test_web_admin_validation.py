"""Validation and batch-limit regression tests for the web admin catalogue editor."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from napos import demo
from napos.agent.protocol import MAX_PENDING, MAX_PRICE
from napos.domain.sale import Product
from napos.ui.controller import demo_till
from napos.web.catalogue import Catalogue, CatalogueError

WEB_DIR = Path(__file__).resolve().parent.parent / "src" / "napos" / "web"


@pytest.fixture
def editor() -> Iterator[Catalogue]:
    till = demo_till()
    try:
        yield Catalogue(till, demo.ADMIN)
    finally:
        till.close()


def _products(editor: Catalogue) -> list[dict[str, object]]:
    view = editor.snapshot()
    return cast(list[dict[str, object]], view["products"])


def _proposal(editor: Catalogue, products: list[dict[str, object]]) -> dict[str, object]:
    view = editor.snapshot()
    return {
        "shop": view["shop"],
        "footer": view["footer"],
        "previous": [view["shop"], view["footer"]],
        "products": products,
    }


def _row(editor: Catalogue, key: str) -> dict[str, object]:
    return dict(next(row for row in _products(editor) if row["key"] == key))


@pytest.mark.parametrize(
    "bad_cents",
    [
        12.5,
        "420",
        True,
        -1,
        0,
        MAX_PRICE + 1,
    ],
)
def test_review_identifies_product_on_invalid_price(editor: Catalogue, bad_cents: object) -> None:
    bread = editor.till.products["bread"]
    row = _row(editor, "bread")
    row["cents"] = bad_cents
    with pytest.raises(ValueError, match="price") as exc_info:
        editor.review(_proposal(editor, [row]))
    assert isinstance(exc_info.value, CatalogueError)
    assert exc_info.value.code == "invalid_input"
    assert exc_info.value.key == "bread"
    assert exc_info.value.field == "price"
    message = str(exc_info.value)
    assert bread.display_name in message
    assert "(bread)" in message


def test_review_preserves_unchanged_zero_and_large_imported_prices(editor: Catalogue) -> None:
    editor.till.products["bread"] = replace(editor.till.products["bread"], price=0)
    zero_row = _row(editor, "bread")
    zero_row.update(name="Free Sample Loaf", cents=0)
    assert editor.review(_proposal(editor, [zero_row]))["token"]

    editor.till.products["bread"] = replace(editor.till.products["bread"], price=MAX_PRICE + 5)
    large_row = _row(editor, "bread")
    large_row.update(name="Imported Bulk Loaf", cents=MAX_PRICE + 5)
    assert editor.review(_proposal(editor, [large_row]))["token"]

    large_row["cents"] = MAX_PRICE + 6
    with pytest.raises(ValueError, match="price") as exc_info:
        editor.review(_proposal(editor, [large_row]))
    assert "(bread)" in str(exc_info.value)


@pytest.mark.parametrize("bad_name", ["", "   ", "x" * 41])
def test_review_identifies_product_on_blank_or_too_long_name(editor: Catalogue, bad_name: str) -> None:
    bread = editor.till.products["bread"]
    row = _row(editor, "bread")
    row["name"] = bad_name
    with pytest.raises(ValueError) as exc_info:
        editor.review(_proposal(editor, [row]))
    assert isinstance(exc_info.value, CatalogueError)
    assert exc_info.value.code == "invalid_input"
    assert exc_info.value.key == "bread"
    assert exc_info.value.field == "name"
    message = str(exc_info.value)
    assert bread.display_name in message
    assert "(bread)" in message


def test_review_preserves_unchanged_long_imported_name_on_price_edit(editor: Catalogue) -> None:
    long_name = "Synthetic Imported Bakery Product Title 12345"
    assert len(long_name) > 40
    editor.till.put_product(replace(editor.till.products["bread"], name=long_name))
    row = _row(editor, "bread")
    assert isinstance(row["cents"], int)
    row["cents"] = row["cents"] + 10
    review = editor.review(_proposal(editor, [row]))
    editor.approve(review["token"])
    assert editor.till.products["bread"].name == long_name


def test_review_identifies_product_on_duplicate_display_name(editor: Catalogue) -> None:
    bread_name = editor.till.products["bread"].name
    coffee_row = _row(editor, "coffee")
    coffee_row["name"] = bread_name
    with pytest.raises(ValueError) as exc_info:
        editor.review(_proposal(editor, [coffee_row]))
    assert isinstance(exc_info.value, CatalogueError)
    assert exc_info.value.code == "invalid_input"
    assert exc_info.value.key == "coffee"
    assert exc_info.value.field == "name"
    message = str(exc_info.value)
    assert bread_name in message
    assert "(coffee)" in message
    assert "distinct" in message.lower()


def test_review_rejects_batches_exceeding_max_pending(editor: Catalogue) -> None:
    # Ensure at least MAX_PENDING + 1 visible products exist using synthetic fixtures.
    existing = len(_products(editor))
    for index in range(existing, MAX_PENDING + 2):
        key = f"synthetic-{index}"
        editor.till.put_product(Product(key=key, name=f"Synthetic Item {index}", price=100 + index, category="Bakery"))
    rows = [dict(row, cents=cast(int, row["cents"]) + 1) for row in _products(editor)[: MAX_PENDING + 1]]
    assert len(rows) == MAX_PENDING + 1
    with pytest.raises(ValueError, match="16"):
        editor.review(_proposal(editor, rows))


def test_web_assets_enforce_validation_and_error_contracts() -> None:
    app_js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    style_css = (WEB_DIR / "style.css").read_text(encoding="utf-8")

    # Client-side validation & batch-limit contracts in app.js
    assert "MAX_BATCH = 16" in app_js
    assert "MAX_PRICE = 100000000" in app_js
    assert 'price.step = "1"' in app_js
    assert 'price.inputMode = "numeric"' in app_js
    assert 'setAttribute("aria-invalid", "true")' in app_js
    assert 'setAttribute("aria-describedby"' in app_js
    assert 'setAttribute("role", "alert")' in app_js
    assert 'classList.add("error")' in app_js
    assert "syncReviewButton()" in app_js
    # Never unconditionally re-enable review after a failed request
    assert re.search(r"review\.disabled\s*=\s*false", app_js) is None
    # Never infer row keys or stale status from human-readable error substrings
    assert "isReloadRequired" not in app_js
    assert 'message.includes("(" + r.product.key + ")")' not in app_js

    # Accessible high-contrast error styles in style.css
    assert "#status.error" in style_css
    assert "tr.invalid" in style_css
    assert "tr.stale" in style_css
    assert 'input[aria-invalid="true"]' in style_css

    # Responsive narrow-viewport mobile card layout and filter rules in style.css
    assert re.search(r"@media\s*\(\s*max-width\s*:\s*640px\s*\)", style_css) is not None
    assert re.search(r"tr\[hidden\]\s*\{\s*display\s*:\s*none\s*;?\s*\}", style_css) is not None
    assert re.search(r"#filter\s*\{[^}]*flex\s*:\s*1\s+1\s+100%", style_css) is not None
    assert re.search(r"#filter\s*\{[^}]*min-width\s*:\s*0", style_css) is not None
    assert 'content: "Price in cents"' in style_css

    # Singular/plural edit-count microcopy in app.js
    assert '" product" + (count === 1 ? "" : "s") + " edited"' in app_js


def test_app_js_client_validation_and_409_recovery_with_node() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this environment")

    app_js_path = str(WEB_DIR / "app.js")
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

class ClassList {
    constructor() { this.set = new Set(); }
    add(...names) { names.forEach(n => this.set.add(n)); }
    remove(...names) { names.forEach(n => this.set.delete(n)); }
    toggle(name, force) {
        if (force === undefined) {
            if (this.set.has(name)) this.set.delete(name); else this.set.add(name);
            return this.set.has(name);
        }
        if (force) this.set.add(name); else this.set.delete(name);
        return Boolean(force);
    }
    contains(name) { return this.set.has(name); }
}

class Element {
    constructor(tag, id = "") {
        this.tagName = tag.toUpperCase();
        this.id = id;
        this.children = [];
        this.cells = [];
        this.attributes = new Map();
        this.classList = new ClassList();
        this.value = "";
        this.checked = false;
        this.disabled = false;
        this.hidden = false;
        this.inert = false;
        this.textContent = "";
        this.validity = { badInput: false };
    }
    setAttribute(k, v) { this.attributes.set(k, String(v)); }
    getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; }
    removeAttribute(k) { this.attributes.delete(k); }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = [...nodes]; }
    insertRow() {
        const tr = new Element("tr");
        this.children.push(tr);
        return tr;
    }
    insertCell() {
        const td = new Element("td");
        this.cells.push(td);
        this.children.push(td);
        return td;
    }
    contains(target) { return target === this || this.children.includes(target); }
    querySelectorAll() { return []; }
    showModal() { this.open = true; }
    close() { this.open = false; }
}

const elements = {
    "#status": new Element("p", "status"),
    "#review": new Element("button", "review"),
    "dialog": new Element("dialog"),
    "#shop": new Element("input", "shop"),
    "#footer": new Element("input", "footer"),
    "#filter": new Element("input", "filter"),
    "#changed": new Element("input", "changed"),
    "tbody": new Element("tbody"),
    "main": new Element("main"),
    "ul": new Element("ul"),
    "#cancel": new Element("button", "cancel"),
    "#approve": new Element("button", "approve"),
};
elements["#review"].disabled = true;

const products = [];
for (let i = 1; i <= 18; i++) {
    products.push({
        key: "item-" + i,
        name: i === 18 ? "X".repeat(45) : "Item " + i,
        category: "Bakery",
        variant: "",
        cents: i === 16 ? 0 : (i === 17 ? 100000005 : 250 + i),
        packSize: 0,
        packCents: 0,
        unit: "item",
        revision: "rev-" + i,
    });
}

let nextReviewResponse = { ok: true, status: 200, body: { token: "tok", summary: ["ok"] } };
let nextApproveResponse = { ok: true, status: 200, body: { saved: true } };

const document = {
    querySelector: sel => elements[sel] || null,
    createElement: tag => new Element(tag),
};

const fetch = async (path) => {
    if (path === "/catalogue") {
        return { ok: true, status: 200, json: async () => ({ shop: "Test Shop", footer: "Thanks", products }) };
    }
    if (path === "/review") {
        const resp = nextReviewResponse;
        return { ok: resp.ok, status: resp.status, json: async () => resp.body };
    }
    if (path === "/approve") {
        const resp = nextApproveResponse;
        return { ok: resp.ok, status: resp.status, json: async () => resp.body };
    }
    throw new Error("Unexpected path: " + path);
};

const context = vm.createContext({ document, fetch, console, Error, Number, String, Boolean, RegExp, Object, Array });
const source = fs.readFileSync(process.argv[1], "utf8");
vm.runInContext(source + "\nthis.__state = () => ({ rows, statusLine, review });", context);

(async () => {
    // Allow initial load() promise to settle.
    await new Promise(r => setImmediate(r));
    const { rows, statusLine, review } = context.__state();
    assert.strictEqual(rows.length, 18);
    assert.strictEqual(rows[0].price.step, "1");
    assert.strictEqual(rows[0].price.inputMode, "numeric");
    assert.strictEqual(review.disabled, true);
    assert.strictEqual(statusLine.classList.contains("error"), false);
    assert.strictEqual(statusLine.textContent, "0 products edited");

    // 1. Decimal price ("12.5") marks row invalid, sets aria-invalid, adds #status.error, disables #review.
    rows[0].price.value = "12.5";
    rows[0].el.oninput();
    assert.strictEqual(rows[0].el.classList.contains("invalid"), true);
    assert.strictEqual(rows[0].price.getAttribute("aria-invalid"), "true");
    assert.strictEqual(statusLine.classList.contains("error"), true);
    assert.strictEqual(review.disabled, true);

    // 2. Empty price ("") is also invalid.
    rows[0].price.value = "";
    rows[0].el.oninput();
    assert.strictEqual(rows[0].el.classList.contains("invalid"), true);
    assert.strictEqual(review.disabled, true);

    // 3. Valid whole cents clears invalid state and enables #review.
    rows[0].price.value = "420";
    rows[0].el.oninput();
    assert.strictEqual(rows[0].el.classList.contains("invalid"), false);
    assert.strictEqual(rows[0].price.getAttribute("aria-invalid"), null);
    assert.strictEqual(statusLine.classList.contains("error"), false);
    assert.strictEqual(statusLine.textContent, "1 product edited");
    assert.strictEqual(review.disabled, false);

    // 4. Blank name is invalid; restoring clears it.
    rows[1].name.value = "   ";
    rows[1].el.oninput();
    assert.strictEqual(rows[1].el.classList.contains("invalid"), true);
    assert.strictEqual(rows[1].name.getAttribute("aria-invalid"), "true");
    assert.strictEqual(review.disabled, true);
    rows[1].name.value = "Item 2";
    rows[1].el.oninput();
    assert.strictEqual(rows[1].el.classList.contains("invalid"), false);
    assert.strictEqual(rows[1].name.getAttribute("aria-invalid"), null);

    // 5. Unchanged zero-priced rename, unchanged large imported price rename, and unchanged long name price edit stay valid.
    rows[15].name.value = "Free Sample";
    rows[15].el.oninput();
    assert.strictEqual(rows[15].invalid, false);

    rows[16].name.value = "Large Imported";
    rows[16].el.oninput();
    assert.strictEqual(rows[16].invalid, false);

    rows[17].price.value = "500";
    rows[17].el.oninput();
    assert.strictEqual(rows[17].invalid, false);
    assert.strictEqual(review.disabled, false);

    // 6. Exceeding 16 edited products shows actionable error and disables #review.
    for (let i = 1; i <= 14; i++) {
        rows[i].price.value = String(300 + i);
        rows[i].el.oninput();
    }
    // Now 18 rows are edited (> 16).
    assert.strictEqual(review.disabled, true);
    assert.strictEqual(statusLine.classList.contains("error"), true);
    assert.ok(statusLine.textContent.includes("18 of 16"));
    assert.ok(statusLine.textContent.includes("Revert 2 products"));

    // Revert back to 2 edited rows.
    for (let i = 2; i < 18; i++) {
        rows[i].name.value = rows[i].product.name;
        rows[i].price.value = String(rows[i].product.cents);
        rows[i].el.oninput();
    }
    assert.strictEqual(review.disabled, false);
    assert.strictEqual(statusLine.classList.contains("error"), false);
    assert.strictEqual(statusLine.textContent, "2 products edited");

    // 7. Structured HTTP 409 error highlights offending row, preserves edits, keeps #review disabled.
    nextReviewResponse = {
        ok: false,
        status: 409,
        body: {
            error: "Item 1 (item-2): Choose a distinct product and size.",
            code: "invalid_input",
            key: "item-2",
            field: "name",
        },
    };
    await review.onclick();
    assert.strictEqual(statusLine.classList.contains("error"), true);
    assert.ok(statusLine.textContent.includes("(item-2)"));
    assert.strictEqual(rows[0].price.value, "420"); // valid edit preserved
    assert.strictEqual(rows[1].el.classList.contains("invalid"), true);
    assert.strictEqual(rows[1].name.getAttribute("aria-invalid"), "true");
    assert.strictEqual(review.disabled, true); // NOT unconditionally re-enabled

    // Editing the flagged row clears invalid highlight and re-enables #review.
    rows[1].name.value = "Item 2 Fresh";
    rows[1].el.oninput();
    assert.strictEqual(rows[1].el.classList.contains("invalid"), false);
    assert.strictEqual(rows[1].name.getAttribute("aria-invalid"), null);
    assert.strictEqual(review.disabled, false);

    // 8. Structured HTTP 409 price error with explicit code/key/field highlights price even if message omits "(key)".
    nextReviewResponse = {
        ok: false,
        status: 409,
        body: {
            error: "Enter a positive price in whole cents.",
            code: "invalid_input",
            key: "item-1",
            field: "price",
        },
    };
    await review.onclick();
    assert.strictEqual(rows[0].el.classList.contains("invalid"), true);
    assert.strictEqual(rows[0].price.getAttribute("aria-invalid"), "true");
    assert.strictEqual(rows[0].price.getAttribute("aria-describedby"), rows[0].priceError.id);
    assert.strictEqual(rows[0].priceError.getAttribute("role"), "alert");
    assert.strictEqual(rows[0].priceError.textContent, "Enter a positive price in whole cents.");
    assert.strictEqual(review.disabled, true);

    console.log(JSON.stringify({ ok: true }));
})().catch(err => {
    console.error(err);
    process.exit(1);
});
"""
    result = subprocess.run(
        [node, "-e", harness, app_js_path],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, f"Node harness failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload == {"ok": True}


def test_app_js_hidden_row_409_discoverability_and_stale_vs_input_errors_with_node() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this environment")

    app_js_path = str(WEB_DIR / "app.js")
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

class ClassList {
    constructor() { this.set = new Set(); }
    add(...names) { names.forEach(n => this.set.add(n)); }
    remove(...names) { names.forEach(n => this.set.delete(n)); }
    toggle(name, force) {
        if (force === undefined) {
            if (this.set.has(name)) this.set.delete(name); else this.set.add(name);
            return this.set.has(name);
        }
        if (force) this.set.add(name); else this.set.delete(name);
        return Boolean(force);
    }
    contains(name) { return this.set.has(name); }
}

class Element {
    constructor(tag, id = "") {
        this.tagName = tag.toUpperCase();
        this.id = id;
        this.children = [];
        this.cells = [];
        this.attributes = new Map();
        this.classList = new ClassList();
        this.value = "";
        this.checked = false;
        this.disabled = false;
        this.hidden = false;
        this.inert = false;
        this.textContent = "";
        this.validity = { badInput: false };
    }
    setAttribute(k, v) { this.attributes.set(k, String(v)); }
    getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; }
    removeAttribute(k) { this.attributes.delete(k); }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = [...nodes]; }
    insertRow() {
        const tr = new Element("tr");
        this.children.push(tr);
        return tr;
    }
    insertCell() {
        const td = new Element("td");
        this.cells.push(td);
        this.children.push(td);
        return td;
    }
    contains(target) { return target === this || this.children.includes(target); }
    querySelectorAll() { return []; }
    showModal() { this.open = true; }
    close() { this.open = false; }
}

const elements = {
    "#status": new Element("p", "status"),
    "#review": new Element("button", "review"),
    "dialog": new Element("dialog"),
    "#shop": new Element("input", "shop"),
    "#footer": new Element("input", "footer"),
    "#filter": new Element("input", "filter"),
    "#changed": new Element("input", "changed"),
    "tbody": new Element("tbody"),
    "main": new Element("main"),
    "ul": new Element("ul"),
    "#cancel": new Element("button", "cancel"),
    "#approve": new Element("button", "approve"),
};
elements["#review"].disabled = true;

const products = [
    { key: "alpha-1", name: "Alpha Loaf", category: "Bakery", variant: "", cents: 400, packSize: 0, packCents: 0, unit: "item", revision: "rev-a" },
    { key: "bravo-2", name: "Bravo Bun", category: "Bakery", variant: "", cents: 250, packSize: 0, packCents: 0, unit: "item", revision: "rev-b" },
];

let nextReviewResponse = { ok: true, status: 200, body: { token: "tok", summary: ["ok"] } };

const document = {
    querySelector: sel => elements[sel] || null,
    createElement: tag => new Element(tag),
};

const fetch = async (path) => {
    if (path === "/catalogue") {
        return { ok: true, status: 200, json: async () => ({ shop: "Test Shop", footer: "Thanks", products }) };
    }
    if (path === "/review") {
        const resp = nextReviewResponse;
        return { ok: resp.ok, status: resp.status, json: async () => resp.body };
    }
    throw new Error("Unexpected path: " + path);
};

const context = vm.createContext({ document, fetch, console, Error, Number, String, Boolean, RegExp, Object, Array });
const source = fs.readFileSync(process.argv[1], "utf8");
vm.runInContext(source + "\nthis.__state = () => ({ rows, statusLine, review, filterInput: find('#filter'), load });", context);

(async () => {
    await new Promise(r => setImmediate(r));
    const { rows, statusLine, review, filterInput, load } = context.__state();
    assert.strictEqual(rows.length, 2);

    // Edit both rows.
    rows[0].price.value = "410";
    rows[0].el.oninput();
    rows[1].name.value = "Alpha Loaf";
    rows[1].el.oninput();
    assert.strictEqual(review.disabled, false);

    // Apply an active search filter showing ONLY alpha-1, hiding bravo-2.
    filterInput.value = "alpha-1";
    filterInput.oninput();
    assert.strictEqual(rows[0].el.hidden, false);
    assert.strictEqual(rows[1].el.hidden, true);

    // 1. Correctable 409 input error targeting the hidden row (bravo-2).
    const inputErrMsg = "Alpha Loaf (bravo-2): Choose a distinct product and size.";
    nextReviewResponse = {
        ok: false,
        status: 409,
        body: { error: inputErrMsg, code: "invalid_input", key: "bravo-2", field: "name" },
    };
    await review.onclick();

    // Hidden row becomes visible/discoverable despite active search filter.
    assert.strictEqual(rows[1].el.hidden, false);
    assert.strictEqual(rows[1].el.classList.contains("invalid"), true);
    assert.strictEqual(rows[1].el.classList.contains("stale"), false);
    assert.strictEqual(rows[1].name.getAttribute("aria-invalid"), "true");
    assert.strictEqual(rows[1].name.getAttribute("aria-describedby"), rows[1].nameError.id);
    assert.strictEqual(rows[1].nameError.getAttribute("role"), "alert");
    assert.strictEqual(rows[1].nameError.textContent, inputErrMsg);
    assert.strictEqual(statusLine.classList.contains("error"), true);
    assert.strictEqual(statusLine.textContent, inputErrMsg);
    assert.strictEqual(review.disabled, true);

    // Fixing the correctable input clears accessible error state and re-enables Review.
    rows[1].name.value = "Bravo Roll";
    rows[1].el.oninput();
    assert.strictEqual(rows[1].el.classList.contains("invalid"), false);
    assert.strictEqual(rows[1].name.getAttribute("aria-invalid"), null);
    assert.strictEqual(rows[1].name.getAttribute("aria-describedby"), null);
    assert.strictEqual(rows[1].nameError.textContent, "");
    assert.strictEqual(statusLine.classList.contains("error"), false);
    assert.strictEqual(review.disabled, false);

    // Focus leaving the fixed row restores active search filtering (hides bravo-2 again).
    rows[1].el.onfocusout({ relatedTarget: null });
    assert.strictEqual(rows[0].el.hidden, false);
    assert.strictEqual(rows[1].el.hidden, true);

    // 2. Stale catalogue revision 409 targeting the hidden row (bravo-2).
    const staleErrMsg = "Bravo Bun (bravo-2): Product changed. Reload first.";
    nextReviewResponse = {
        ok: false,
        status: 409,
        body: { error: staleErrMsg, code: "stale_revision", key: "bravo-2" },
    };
    await review.onclick();

    // Hidden stale row becomes visible/discoverable despite active search filter.
    assert.strictEqual(rows[1].el.hidden, false);
    assert.strictEqual(rows[1].el.classList.contains("invalid"), true);
    assert.strictEqual(rows[1].el.classList.contains("stale"), true);
    // Stale revision does NOT falsely mark inputs aria-invalid; it surfaces row-level alert feedback.
    assert.strictEqual(rows[1].name.getAttribute("aria-invalid"), null);
    assert.strictEqual(rows[1].price.getAttribute("aria-invalid"), null);
    assert.strictEqual(rows[1].rowError.getAttribute("role"), "alert");
    assert.strictEqual(rows[1].rowError.textContent, staleErrMsg);
    assert.strictEqual(rows[1].name.getAttribute("aria-describedby"), rows[1].rowError.id);
    assert.strictEqual(rows[1].price.getAttribute("aria-describedby"), rows[1].rowError.id);
    assert.strictEqual(statusLine.textContent, staleErrMsg);
    assert.strictEqual(review.disabled, true);

    // Unlike a correctable input error, editing the stale row does NOT clear the reload requirement or re-enable Review.
    rows[1].name.value = "Bravo Roll Updated";
    rows[1].el.oninput();
    assert.strictEqual(rows[1].el.classList.contains("stale"), true);
    assert.strictEqual(rows[1].el.hidden, false);
    assert.strictEqual(rows[1].rowError.textContent, staleErrMsg);
    assert.strictEqual(statusLine.classList.contains("error"), true);
    assert.ok(statusLine.textContent.includes("Reload first."));
    assert.strictEqual(review.disabled, true);

    // Reverting the stale row back to unchanged removes it from the batch and re-enables Review for alpha-1.
    rows[1].name.value = "Bravo Bun";
    rows[1].el.oninput();
    assert.strictEqual(rows[1].el.classList.contains("stale"), false);
    assert.strictEqual(rows[1].rowError.textContent, "");
    assert.strictEqual(review.disabled, false);

    // 3. Catalogue-level stale revision 409 ("Settings changed. Reload first.") disables Review until reload.
    nextReviewResponse = {
        ok: false,
        status: 409,
        body: { error: "Settings changed. Reload first.", code: "stale_revision" },
    };
    await review.onclick();
    assert.strictEqual(statusLine.classList.contains("error"), true);
    assert.strictEqual(statusLine.textContent, "Settings changed. Reload first.");
    assert.strictEqual(review.disabled, true);
    rows[0].price.value = "415";
    rows[0].el.oninput();
    assert.strictEqual(review.disabled, true);
    assert.ok(statusLine.textContent.includes("Reload first."));

    // Reloading via load() clears catalogue-level stale state.
    await load();
    assert.strictEqual(statusLine.classList.contains("error"), false);

    console.log(JSON.stringify({ ok: true }));
})().catch(err => {
    console.error(err);
    process.exit(1);
});
"""
    result = subprocess.run(
        [node, "-e", harness, app_js_path],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, f"Node harness failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload == {"ok": True}


class _MinimalPortalHost:
    def __init__(self, till: object) -> None:
        self._till = till

    @property
    def till(self) -> object:
        return self._till

    def can_apply_web_changes(self) -> bool:
        return True

    def note_web_changes_applied(self) -> None:
        pass


def _post_portal_json(app: object, portal: object, path: str, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    import asyncio
    import threading
    import time

    from starlette.requests import Request
    from starlette.responses import Response

    raw = json.dumps(body).encode("utf-8")
    sent = False

    async def receive() -> dict[str, object]:
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": raw, "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "headers": [
            (b"host", b"localhost:8443"),
            (b"origin", b"https://localhost:8443"),
            (b"content-type", b"application/json"),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8443),
    }
    response_box: list[Response] = []
    done = threading.Event()

    def worker() -> None:
        response_box.append(asyncio.run(portal.handle(Request(scope, receive))))  # type: ignore[attr-defined]
        done.set()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    deadline = time.monotonic() + 3.0
    while not done.is_set() and time.monotonic() < deadline:
        app.processEvents()  # type: ignore[attr-defined]
        done.wait(0.01)
    thread.join(timeout=2.0)
    assert done.is_set()
    response = response_box[0]
    return response.status_code, cast(dict[str, object], json.loads(bytes(response.body).decode("utf-8")))


def test_structured_409_ambiguous_display_names_and_unknown_code_fallback(app: object) -> None:
    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this environment")

    from napos.web.server import Portal

    till = demo_till()
    try:
        # Case 1: bread display name contains "(coffee)" -> exact stale error mentions both "(coffee)" and "(bread)".
        till.put_product(replace(till.products["bread"], name="Baguette (coffee)", size_label=""))
        portal = Portal(_MinimalPortalHost(till), demo.ADMIN)  # type: ignore[arg-type]
        snapshot_1 = portal.catalogue.snapshot()
        products_1 = cast(list[dict[str, object]], snapshot_1["products"])
        coffee_1 = dict(next(row for row in products_1 if row["key"] == "coffee"))
        bread_1 = dict(next(row for row in products_1 if row["key"] == "bread"))

        # Mutate bread on the till so its revision becomes stale.
        till.put_product(replace(till.products["bread"], price=till.products["bread"].price + 10))
        status_stale, payload_stale = _post_portal_json(
            app,
            portal,
            "/review",
            {
                "shop": snapshot_1["shop"],
                "footer": snapshot_1["footer"],
                "previous": [snapshot_1["shop"], snapshot_1["footer"]],
                "products": [
                    dict(coffee_1, cents=cast(int, coffee_1["cents"]) + 25),
                    dict(bread_1, cents=cast(int, bread_1["cents"]) + 30),
                ],
            },
        )
        assert status_stale == 409
        assert payload_stale == {
            "error": "Baguette (coffee) (bread): Product changed. Reload first.",
            "code": "stale_revision",
            "key": "bread",
        }

        # Case 2a: bread display name contains "Reload first" on a correctable price validation error.
        till.put_product(replace(till.products["bread"], name="Reload first Loaf", size_label=""))
        snapshot_2 = portal.catalogue.snapshot()
        products_2 = cast(list[dict[str, object]], snapshot_2["products"])
        coffee_2 = dict(next(row for row in products_2 if row["key"] == "coffee"))
        bread_2 = dict(next(row for row in products_2 if row["key"] == "bread"))

        status_price, payload_price = _post_portal_json(
            app,
            portal,
            "/review",
            {
                "shop": snapshot_2["shop"],
                "footer": snapshot_2["footer"],
                "previous": [snapshot_2["shop"], snapshot_2["footer"]],
                "products": [
                    dict(coffee_2, cents=cast(int, coffee_2["cents"]) + 25),
                    dict(bread_2, cents=0),
                ],
            },
        )
        assert status_price == 409
        assert payload_price == {
            "error": "Reload first Loaf (bread): Enter a positive price in whole cents.",
            "code": "invalid_input",
            "key": "bread",
            "field": "price",
        }

        # Case 2b: duplicate display name containing "Reload first" on a correctable name validation error.
        till.put_product(replace(till.products["coffee"], name="Reload first Blend", size_label=""))
        snapshot_3 = portal.catalogue.snapshot()
        products_3 = cast(list[dict[str, object]], snapshot_3["products"])
        coffee_3 = dict(next(row for row in products_3 if row["key"] == "coffee"))
        bread_3 = dict(next(row for row in products_3 if row["key"] == "bread"))

        status_dup, payload_dup = _post_portal_json(
            app,
            portal,
            "/review",
            {
                "shop": snapshot_3["shop"],
                "footer": snapshot_3["footer"],
                "previous": [snapshot_3["shop"], snapshot_3["footer"]],
                "products": [
                    dict(coffee_3, cents=cast(int, coffee_3["cents"]) + 25),
                    dict(bread_3, name="Reload first Blend"),
                ],
            },
        )
        assert status_dup == 409
        assert payload_dup == {
            "error": "Reload first Blend (bread): Choose a distinct product and size.",
            "code": "invalid_input",
            "key": "bread",
            "field": "name",
        }
    finally:
        till.close()

    # Feed the exact server-produced 409 payloads (plus unknown/missing code fallbacks) into app.js.
    app_js_path = str(WEB_DIR / "app.js")
    fixture_json = json.dumps(
        {
            "rows": [coffee_1, bread_1],
            "stalePayload": payload_stale,
            "reloadFirstPricePayload": payload_price,
            "reloadFirstDupPayload": payload_dup,
        }
    )
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const fixture = JSON.parse(process.argv[2]);

class ClassList {
    constructor() { this.set = new Set(); }
    add(...names) { names.forEach(n => this.set.add(n)); }
    remove(...names) { names.forEach(n => this.set.delete(n)); }
    toggle(name, force) {
        if (force === undefined) {
            if (this.set.has(name)) this.set.delete(name); else this.set.add(name);
            return this.set.has(name);
        }
        if (force) this.set.add(name); else this.set.delete(name);
        return Boolean(force);
    }
    contains(name) { return this.set.has(name); }
}

class Element {
    constructor(tag, id = "") {
        this.tagName = tag.toUpperCase();
        this.id = id;
        this.children = [];
        this.cells = [];
        this.attributes = new Map();
        this.classList = new ClassList();
        this.value = "";
        this.checked = false;
        this.disabled = false;
        this.hidden = false;
        this.inert = false;
        this.textContent = "";
        this.validity = { badInput: false };
        this.scrolled = 0;
    }
    setAttribute(k, v) { this.attributes.set(k, String(v)); }
    getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; }
    removeAttribute(k) { this.attributes.delete(k); }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = [...nodes]; }
    insertRow() {
        const tr = new Element("tr");
        this.children.push(tr);
        return tr;
    }
    insertCell() {
        const td = new Element("td");
        this.cells.push(td);
        this.children.push(td);
        return td;
    }
    scrollIntoView() { this.scrolled += 1; }
    contains(target) { return target === this || this.children.includes(target); }
    querySelectorAll() { return []; }
    showModal() { this.open = true; }
    close() { this.open = false; }
}

const elements = {
    "#status": new Element("p", "status"),
    "#review": new Element("button", "review"),
    "dialog": new Element("dialog"),
    "#shop": new Element("input", "shop"),
    "#footer": new Element("input", "footer"),
    "#filter": new Element("input", "filter"),
    "#changed": new Element("input", "changed"),
    "tbody": new Element("tbody"),
    "main": new Element("main"),
    "ul": new Element("ul"),
    "#cancel": new Element("button", "cancel"),
    "#approve": new Element("button", "approve"),
};
elements["#review"].disabled = true;

let nextReviewResponse = { ok: true, status: 200, body: { token: "tok", summary: ["ok"] } };

const document = {
    querySelector: sel => elements[sel] || null,
    createElement: tag => new Element(tag),
};

const fetch = async (path) => {
    if (path === "/catalogue") {
        return {
            ok: true,
            status: 200,
            json: async () => ({ shop: "Test Shop", footer: "Thanks", products: fixture.rows }),
        };
    }
    if (path === "/review") {
        const resp = nextReviewResponse;
        return { ok: resp.ok, status: resp.status, json: async () => resp.body };
    }
    throw new Error("Unexpected path: " + path);
};

const context = vm.createContext({ document, fetch, console, Error, Number, String, Boolean, RegExp, Object, Array });
const source = fs.readFileSync(process.argv[1], "utf8");
vm.runInContext(source + "\nthis.__state = () => ({ rows, statusLine, review, filterInput: find('#filter') });", context);

(async () => {
    await new Promise(r => setImmediate(r));
    const { rows, statusLine, review, filterInput } = context.__state();
    assert.strictEqual(rows.length, 2);
    assert.strictEqual(rows[0].product.key, "coffee");
    assert.strictEqual(rows[1].product.key, "bread");
    const coffee = rows[0];
    const bread = rows[1];

    // Edit both coffee (good edit) and bread.
    const goodCoffeePrice = String(coffee.product.cents + 25);
    coffee.price.value = goodCoffeePrice;
    coffee.el.oninput();
    bread.price.value = String(bread.product.cents + 30);
    bread.el.oninput();
    assert.strictEqual(review.disabled, false);

    // Filter so only coffee (Drinks) is visible and bread (Food) is hidden.
    filterInput.value = coffee.product.category;
    filterInput.oninput();
    assert.strictEqual(coffee.el.hidden, false);
    assert.strictEqual(bread.el.hidden, true);

    // 1. Exact server 409 for "Baguette (coffee) (bread): Product changed. Reload first."
    nextReviewResponse = { ok: false, status: 409, body: fixture.stalePayload };
    await review.onclick();

    // ONLY bread is targeted/exposed; coffee is untouched and its good edit is preserved.
    assert.strictEqual(bread.el.hidden, false);
    assert.strictEqual(bread.el.classList.contains("invalid"), true);
    assert.strictEqual(bread.el.classList.contains("stale"), true);
    assert.strictEqual(bread.rowError.textContent, fixture.stalePayload.error);
    assert.strictEqual(bread.el.scrolled, 1);
    assert.strictEqual(coffee.el.classList.contains("invalid"), false);
    assert.strictEqual(coffee.el.classList.contains("stale"), false);
    assert.strictEqual(coffee.rowError.textContent, "");
    assert.strictEqual(coffee.price.value, goodCoffeePrice);
    assert.strictEqual(statusLine.classList.contains("error"), true);
    assert.strictEqual(statusLine.textContent, fixture.stalePayload.error);
    assert.strictEqual(review.disabled, true);

    // Revert bread so stale state clears and coffee's good edit remains ready to review.
    bread.price.value = String(bread.product.cents);
    bread.el.oninput();
    assert.strictEqual(bread.el.classList.contains("stale"), false);
    assert.strictEqual(coffee.price.value, goodCoffeePrice);
    assert.strictEqual(review.disabled, false);

    // 2a. Exact server 409 for valid product display name containing "Reload first" on invalid price.
    bread.price.value = String(bread.product.cents + 15);
    bread.el.oninput();
    nextReviewResponse = { ok: false, status: 409, body: fixture.reloadFirstPricePayload };
    await review.onclick();

    // Classified as correctable input error (NOT stale revision), targeting ONLY bread.price.
    assert.strictEqual(bread.el.classList.contains("invalid"), true);
    assert.strictEqual(bread.el.classList.contains("stale"), false);
    assert.strictEqual(bread.price.getAttribute("aria-invalid"), "true");
    assert.strictEqual(bread.name.getAttribute("aria-invalid"), null);
    assert.strictEqual(bread.priceError.textContent, fixture.reloadFirstPricePayload.error);
    assert.strictEqual(coffee.el.classList.contains("invalid"), false);
    assert.strictEqual(coffee.el.classList.contains("stale"), false);
    assert.strictEqual(coffee.price.value, goodCoffeePrice);
    assert.strictEqual(review.disabled, true);

    // Editing bread clears the correctable input error immediately and re-enables Review.
    bread.price.value = String(bread.product.cents + 20);
    bread.el.oninput();
    assert.strictEqual(bread.el.classList.contains("invalid"), false);
    assert.strictEqual(bread.el.classList.contains("stale"), false);
    assert.strictEqual(bread.price.getAttribute("aria-invalid"), null);
    assert.strictEqual(review.disabled, false);

    // 2b. Exact server 409 for duplicate display name containing "Reload first".
    nextReviewResponse = { ok: false, status: 409, body: fixture.reloadFirstDupPayload };
    await review.onclick();
    assert.strictEqual(bread.el.classList.contains("invalid"), true);
    assert.strictEqual(bread.el.classList.contains("stale"), false);
    assert.strictEqual(bread.name.getAttribute("aria-invalid"), "true");
    assert.strictEqual(bread.price.getAttribute("aria-invalid"), null);
    assert.strictEqual(bread.nameError.textContent, fixture.reloadFirstDupPayload.error);
    assert.strictEqual(coffee.el.classList.contains("invalid"), false);
    assert.strictEqual(coffee.price.value, goodCoffeePrice);
    assert.strictEqual(review.disabled, true);

    bread.name.value = "Distinct Loaf";
    bread.el.oninput();
    assert.strictEqual(bread.el.classList.contains("invalid"), false);
    assert.strictEqual(review.disabled, false);

    // 3a. HTTP 409 with MISSING structured code falls back conservatively without guessing a row or stale state.
    nextReviewResponse = {
        ok: false,
        status: 409,
        body: { error: "Coffee (coffee): Unstructured conflict. Reload first." },
    };
    await review.onclick();
    assert.strictEqual(statusLine.classList.contains("error"), true);
    assert.strictEqual(statusLine.textContent, "Coffee (coffee): Unstructured conflict. Reload first.");
    assert.strictEqual(coffee.el.classList.contains("invalid"), false);
    assert.strictEqual(coffee.el.classList.contains("stale"), false);
    assert.strictEqual(bread.el.classList.contains("invalid"), false);
    assert.strictEqual(bread.el.classList.contains("stale"), false);
    assert.strictEqual(coffee.price.value, goodCoffeePrice);
    assert.strictEqual(review.disabled, false);

    // 3b. HTTP 409 with UNKNOWN structured code (even with key) falls back conservatively without guessing a row or stale state.
    nextReviewResponse = {
        ok: false,
        status: 409,
        body: { error: "Coffee (coffee): Future error. Reload first.", code: "unknown_future_code", key: "coffee" },
    };
    await review.onclick();
    assert.strictEqual(statusLine.classList.contains("error"), true);
    assert.strictEqual(statusLine.textContent, "Coffee (coffee): Future error. Reload first.");
    assert.strictEqual(coffee.el.classList.contains("invalid"), false);
    assert.strictEqual(coffee.el.classList.contains("stale"), false);
    assert.strictEqual(bread.el.classList.contains("invalid"), false);
    assert.strictEqual(bread.el.classList.contains("stale"), false);
    assert.strictEqual(coffee.price.value, goodCoffeePrice);
    assert.strictEqual(review.disabled, false);

    console.log(JSON.stringify({ ok: true }));
})().catch(err => {
    console.error(err);
    process.exit(1);
});
"""
    result = subprocess.run(
        [node, "-e", harness, app_js_path, fixture_json],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, f"Node harness failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload == {"ok": True}
