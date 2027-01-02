"use strict";
const MAX_BATCH = 16;
const MAX_PRICE = 100000000;
const MAX_NAME = 40;
const find = s => document.querySelector(s);
const statusLine = find("#status"), review = find("#review"), dialog = find("dialog");
let initial, rows = [], token, staleCatalogue = "";
async function post(path, body = {}) {
    const response = await fetch(path, {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
    });
    let value;
    try { value = await response.json(); }
    catch { throw new Error("Request failed (" + response.status + "). Reload and check before retrying."); }
    if (!response.ok) {
        const error = new Error(value.error || "Reload and check before retrying.");
        error.status = response.status;
        if (typeof value.code === "string" && value.code) error.code = value.code;
        if (typeof value.key === "string" && value.key) error.key = value.key;
        if (typeof value.field === "string" && value.field) error.field = value.field;
        throw error;
    }
    return value;
}
function parseWholeCents(raw, validity) {
    if (validity && validity.badInput) return null;
    const text = String(raw ?? "").trim();
    if (!/^\d+$/.test(text)) return null;
    const value = Number(text);
    return Number.isSafeInteger(value) ? value : null;
}
function setFieldError(input, errorEl, message) {
    const ids = (input.getAttribute("aria-describedby") || "").split(/\s+/).filter(id => id && id !== errorEl.id);
    if (message) {
        input.setAttribute("aria-invalid", "true");
        if (errorEl.id) ids.push(errorEl.id);
        errorEl.textContent = message;
    } else {
        input.removeAttribute("aria-invalid");
        errorEl.textContent = "";
    }
    if (ids.length) input.setAttribute("aria-describedby", ids.join(" "));
    else input.removeAttribute("aria-describedby");
}
function setRowError(row, message, { markInputsInvalid = false } = {}) {
    row.rowError.textContent = message || "";
    for (const input of [row.name, row.price]) {
        const ids = (input.getAttribute("aria-describedby") || "").split(/\s+/).filter(id => id && id !== row.rowError.id);
        if (message) {
            if (markInputsInvalid) input.setAttribute("aria-invalid", "true");
            if (row.rowError.id) ids.push(row.rowError.id);
        }
        if (ids.length) input.setAttribute("aria-describedby", ids.join(" "));
        else input.removeAttribute("aria-describedby");
    }
}
function validateRow(row) {
    const parsedCents = parseWholeCents(row.price.value, row.price.validity);
    row.parsedCents = parsedCents;
    const nameChanged = row.name.value !== row.product.name;
    const priceChanged = parsedCents !== row.product.cents;
    row.edited = nameChanged || priceChanged;
    if (!row.edited) row.staleError = "";
    const trimmedName = row.name.value.trim();
    let nameMessage = "";
    if (row.edited && nameChanged) {
        if (!trimmedName.length) nameMessage = "Enter a product name";
        else if (row.name.value.length > MAX_NAME) nameMessage = "Use up to " + MAX_NAME + " characters";
    }
    let priceMessage = "";
    if (row.edited && priceChanged) {
        const unitDesc = initial && initial.currency && initial.currency.code
            ? (initial.currency.decimals === 0 ? "whole " + initial.currency.code : "whole " + initial.currency.code + " minor units")
            : "whole minor units";
        if (parsedCents === null) priceMessage = "Enter " + unitDesc;
        else if (parsedCents < 1 || parsedCents > MAX_PRICE) priceMessage = "Enter " + unitDesc + " (1-" + MAX_PRICE + ")";
    }
    row.nameInvalid = Boolean(nameMessage);
    row.priceInvalid = Boolean(priceMessage);
    row.invalid = Boolean(row.serverError || row.staleError || row.nameInvalid || row.priceInvalid);
    row.el.classList.toggle("edited", row.edited);
    row.el.classList.toggle("invalid", row.invalid);
    row.el.classList.toggle("stale", Boolean(row.staleError));
    if (!row.serverError) {
        setFieldError(row.name, row.nameError, nameMessage);
        setFieldError(row.price, row.priceError, priceMessage);
        setRowError(row, row.staleError, { markInputsInvalid: false });
    }
}
function filter() {
    const term = find("#filter").value.toLowerCase();
    for (const row of rows) {
        if (row.invalid) {
            row.el.hidden = false;
            continue;
        }
        row.el.hidden = (find("#changed").checked && !row.edited) ||
            !(row.name.value + " " + row.product.category + " " + row.product.variant + " " + row.product.key).toLowerCase().includes(term);
    }
}
function syncReviewButton() {
    const count = rows.filter(r => r.edited).length;
    const hasInvalid = rows.some(r => r.invalid);
    const settings = Boolean(initial) && (initial.shop !== find("#shop").value || initial.footer !== find("#footer").value);
    review.disabled = (!count && !settings) || count > MAX_BATCH || hasInvalid || Boolean(staleCatalogue);
}
function refresh() {
    const count = rows.filter(r => r.edited).length;
    const staleRows = rows.filter(r => r.staleError);
    const inputInvalidRows = rows.filter(r => r.invalid && !r.staleError);
    const settings = Boolean(initial) && (initial.shop !== find("#shop").value || initial.footer !== find("#footer").value);
    syncReviewButton();
    const parts = [];
    if (staleCatalogue) {
        parts.push(staleCatalogue);
    } else if (staleRows.length === 1) {
        parts.push(staleRows[0].staleError);
    } else if (staleRows.length > 1) {
        parts.push(staleRows.length + " products changed on the till. Reload first.");
    }
    if (count > MAX_BATCH) {
        const excess = count - MAX_BATCH;
        parts.push(
            count + " of " + MAX_BATCH + " products edited · Revert " + excess +
            " product" + (excess === 1 ? "" : "s") + " to review this batch."
        );
    }
    if (inputInvalidRows.length > 0) {
        const allPriceOnly = inputInvalidRows.every(r => r.priceInvalid && !r.nameInvalid && !r.serverError);
        const allNameOnly = inputInvalidRows.every(r => r.nameInvalid && !r.priceInvalid && !r.serverError);
        const kind = allPriceOnly ? "price" : (allNameOnly ? "name" : "row");
        parts.push("Fix " + inputInvalidRows.length + " invalid " + kind + (inputInvalidRows.length === 1 ? "" : "s") + " highlighted below.");
    }
    if (parts.length) {
        statusLine.classList.add("error");
        statusLine.textContent = parts.join(" ");
    } else {
        statusLine.classList.remove("error");
        statusLine.textContent = count + " products edited" + (settings ? " · Settings changed" : "");
    }
}
function add(product) {
    const index = rows.length;
    const el = find("tbody").insertRow(), name = document.createElement("input"), price = document.createElement("input");
    const nameError = document.createElement("div"), priceError = document.createElement("div"), rowError = document.createElement("div");
    const label = [product.name, product.variant, product.key].filter(Boolean).join(" · ");
    name.value = product.name;
    name.maxLength = MAX_NAME;
    name.setAttribute("aria-label", "Name of " + label);
    nameError.className = "field-error";
    nameError.id = "err-name-" + index;
    nameError.setAttribute("role", "alert");
    rowError.className = "field-error row-error";
    rowError.id = "err-row-" + index;
    rowError.setAttribute("role", "alert");
    const priceAria = initial && initial.currency && initial.currency.priceAria ? initial.currency.priceAria : "Price";
    price.type = "number";
    price.min = product.cents === 0 ? "0" : "1";
    price.step = "1";
    price.inputMode = "numeric";
    price.value = String(product.cents);
    price.setAttribute("aria-label", priceAria + " per " + product.unit + " for " + label);
    priceError.className = "field-error";
    priceError.id = "err-price-" + index;
    priceError.setAttribute("role", "alert");
    el.insertCell().append(name, nameError);
    el.insertCell().append([product.category, product.variant, product.key].filter(Boolean).join(" · "), rowError);
    el.insertCell().append(price, " per " + product.unit, priceError);
    if (product.packSize) {
        const packText = product.packLabel || String(product.packCents);
        el.cells[2].append(document.createElement("br"), "Pack unchanged: " + product.packSize + " for " + packText);
    }
    const row = {
        el, product, name, price, nameError, priceError, rowError,
        edited: false, invalid: false, nameInvalid: false, priceInvalid: false,
        serverError: "", staleError: "",
        parsedCents: product.cents
    };
    rows.push(row);
    el.oninput = () => {
        row.serverError = "";
        validateRow(row);
        refresh();
    };
    el.onfocusout = event => {
        if (!el.contains(event.relatedTarget)) filter();
    };
}
function findErrorRow(error) {
    if (!error || typeof error.key !== "string" || !error.key) return null;
    return rows.find(r => r.product.key === error.key) || null;
}
function failure(error) {
    const msg = error && error.message ? String(error.message) : "Reload and check before retrying.";
    statusLine.classList.add("error");
    statusLine.textContent = msg;
    if (error && error.status === 409) {
        const code = typeof error.code === "string" ? error.code : "";
        if (code === "stale_revision") {
            const row = findErrorRow(error);
            if (row) {
                row.invalid = true;
                row.staleError = msg;
                row.serverError = "";
                row.el.classList.add("invalid", "stale");
                setFieldError(row.name, row.nameError, "");
                setFieldError(row.price, row.priceError, "");
                setRowError(row, msg, { markInputsInvalid: false });
                filter();
                if (typeof row.el.scrollIntoView === "function") row.el.scrollIntoView({ block: "nearest" });
            } else {
                staleCatalogue = msg;
            }
        } else if (code === "invalid_input" || code === "invalid_row") {
            const row = findErrorRow(error);
            if (row) {
                row.invalid = true;
                row.serverError = msg;
                row.staleError = "";
                row.el.classList.add("invalid");
                row.el.classList.remove("stale");
                if (error.field === "price") {
                    setFieldError(row.price, row.priceError, msg);
                    setFieldError(row.name, row.nameError, "");
                    setRowError(row, "");
                } else if (error.field === "name") {
                    setFieldError(row.name, row.nameError, msg);
                    setFieldError(row.price, row.priceError, "");
                    setRowError(row, "");
                } else {
                    setFieldError(row.name, row.nameError, "");
                    setFieldError(row.price, row.priceError, "");
                    setRowError(row, msg, { markInputsInvalid: true });
                }
                filter();
                if (typeof row.el.scrollIntoView === "function") row.el.scrollIntoView({ block: "nearest" });
            }
        }
    }
    syncReviewButton();
}
async function load() {
    initial = await post("/catalogue");
    const priceHeader = find("#price-header");
    if (priceHeader && initial.currency && initial.currency.priceColumn) {
        priceHeader.textContent = initial.currency.priceColumn;
    }
    staleCatalogue = "";
    find("#shop").value = initial.shop;
    find("#footer").value = initial.footer;
    rows = [];
    find("tbody").replaceChildren();
    initial.products.forEach(add);
    find("#shop").disabled = find("#footer").disabled = false;
    refresh();
    filter();
}
find("#shop").oninput = find("#footer").oninput = refresh;
find("#filter").oninput = find("#changed").onchange = filter;
review.onclick = async () => {
    find("main").inert = true;
    review.disabled = true;
    try {
        const products = rows.filter(r => r.edited).map(r => ({
            key:r.product.key, revision:r.product.revision, name:r.name.value, cents:r.parsedCents
        }));
        const result = await post("/review", {
            previous:[initial.shop, initial.footer, initial.currency ? initial.currency.code : ""],
            shop:find("#shop").value, footer:find("#footer").value, products
        });
        token = result.token;
        find("ul").replaceChildren(...result.summary.map(text => {
            const item = document.createElement("li");
            item.textContent = text;
            return item;
        }));
        dialog.showModal();
    } catch (error) { failure(error); }
    finally { find("main").inert = false; syncReviewButton(); }
};
find("#cancel").onclick = () => dialog.close();
const queueButton = find("#queue");
if (queueButton) queueButton.onclick = async () => {
    dialog.close();
    find("main").inert = true;
    review.disabled = true;
    let queued;
    try {
        queued = await post("/approve", {token, mode: "queue"});
    } catch (error) {
        failure(error);
        syncReviewButton();
        find("main").inert = false;
        return;
    }
    token = undefined;
    try {
        await load();
        statusLine.classList.remove("error");
        const count = queued && typeof queued.count === "number" ? queued.count : 0;
        statusLine.textContent = "Submitted " + count + " change" + (count === 1 ? "" : "s") + " for review on the till.";
    } catch {
        find("main").querySelectorAll("input, button").forEach(element => { element.disabled = true; });
        statusLine.classList.add("error");
        statusLine.textContent = "Changes submitted for till review. Reload the page before editing again.";
    } finally {
        find("main").inert = false;
    }
};
find("#approve").onclick = async () => {
    dialog.close();
    find("main").inert = true;
    review.disabled = true;
    try {
        await post("/approve", {token});
    } catch (error) {
        failure(error);
        syncReviewButton();
        find("main").inert = false;
        return;
    }
    token = undefined;
    try {
        await load();
        statusLine.classList.remove("error");
        statusLine.textContent = "Changes saved.";
    } catch {
        find("main").querySelectorAll("input, button").forEach(element => { element.disabled = true; });
        statusLine.classList.add("error");
        statusLine.textContent = "Changes saved. Reload the page to see the updated catalogue before editing again.";
    } finally {
        find("main").inert = false;
    }
};
load().catch(failure);
