"use strict";
const MAX_BATCH = 16;
const MAX_PRICE = 100000000;
const MAX_NAME = 40;
const find = s => document.querySelector(s);
const statusLine = find("#status"), review = find("#review"), dialog = find("dialog");
let initial, rows = [], token;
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
        if (typeof value.key === "string" && value.key) error.key = value.key;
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
    if (message) {
        input.setAttribute("aria-invalid", "true");
        errorEl.textContent = message;
    } else {
        input.removeAttribute("aria-invalid");
        errorEl.textContent = "";
    }
}
function validateRow(row) {
    const parsedCents = parseWholeCents(row.price.value, row.price.validity);
    row.parsedCents = parsedCents;
    const nameChanged = row.name.value !== row.product.name;
    const priceChanged = parsedCents !== row.product.cents;
    row.edited = nameChanged || priceChanged;
    const trimmedName = row.name.value.trim();
    let nameMessage = "";
    if (row.edited && nameChanged) {
        if (!trimmedName.length) nameMessage = "Enter a product name";
        else if (row.name.value.length > MAX_NAME) nameMessage = "Use up to " + MAX_NAME + " characters";
    }
    let priceMessage = "";
    if (row.edited && priceChanged) {
        if (parsedCents === null) priceMessage = "Enter whole cents";
        else if (parsedCents < 1 || parsedCents > MAX_PRICE) priceMessage = "Enter whole cents (1-" + MAX_PRICE + ")";
    }
    row.nameInvalid = Boolean(nameMessage);
    row.priceInvalid = Boolean(priceMessage);
    row.invalid = row.serverError || row.nameInvalid || row.priceInvalid;
    row.el.classList.toggle("edited", row.edited);
    row.el.classList.toggle("invalid", row.invalid);
    if (!row.serverError) {
        setFieldError(row.name, row.nameError, nameMessage);
        setFieldError(row.price, row.priceError, priceMessage);
    }
}
function filter() {
    const term = find("#filter").value.toLowerCase();
    for (const row of rows) {
        row.el.hidden = (find("#changed").checked && !row.edited && !row.invalid) ||
            !(row.name.value + " " + row.product.category + " " + row.product.variant + " " + row.product.key).toLowerCase().includes(term);
    }
}
function syncReviewButton() {
    const count = rows.filter(r => r.edited).length;
    const hasInvalid = rows.some(r => r.invalid);
    const settings = Boolean(initial) && (initial.shop !== find("#shop").value || initial.footer !== find("#footer").value);
    review.disabled = (!count && !settings) || count > MAX_BATCH || hasInvalid;
}
function refresh() {
    const count = rows.filter(r => r.edited).length;
    const invalidRows = rows.filter(r => r.invalid);
    const invalidCount = invalidRows.length;
    const settings = Boolean(initial) && (initial.shop !== find("#shop").value || initial.footer !== find("#footer").value);
    syncReviewButton();
    const parts = [];
    if (count > MAX_BATCH) {
        const excess = count - MAX_BATCH;
        parts.push(
            count + " of " + MAX_BATCH + " products edited · Revert " + excess +
            " product" + (excess === 1 ? "" : "s") + " to review this batch."
        );
    }
    if (invalidCount > 0) {
        const allPriceOnly = invalidRows.every(r => r.priceInvalid && !r.nameInvalid && !r.serverError);
        const allNameOnly = invalidRows.every(r => r.nameInvalid && !r.priceInvalid && !r.serverError);
        const kind = allPriceOnly ? "price" : (allNameOnly ? "name" : "row");
        parts.push("Fix " + invalidCount + " invalid " + kind + (invalidCount === 1 ? "" : "s") + " highlighted below.");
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
    const el = find("tbody").insertRow(), name = document.createElement("input"), price = document.createElement("input");
    const nameError = document.createElement("div"), priceError = document.createElement("div");
    const label = [product.name, product.variant, product.key].filter(Boolean).join(" · ");
    name.value = product.name;
    name.maxLength = MAX_NAME;
    name.setAttribute("aria-label", "Name of " + label);
    nameError.className = "field-error";
    price.type = "number";
    price.min = product.cents === 0 ? "0" : "1";
    price.step = "1";
    price.inputMode = "numeric";
    price.value = String(product.cents);
    price.setAttribute("aria-label", "Price in cents per " + product.unit + " for " + label);
    priceError.className = "field-error";
    el.insertCell().append(name, nameError);
    el.insertCell().textContent = [product.category, product.variant, product.key].filter(Boolean).join(" · ");
    el.insertCell().append(price, " per " + product.unit, priceError);
    if (product.packSize) {
        el.cells[2].append(document.createElement("br"), "Pack unchanged: " + product.packSize + " for " + product.packCents + "¢");
    }
    const row = {
        el, product, name, price, nameError, priceError,
        edited: false, invalid: false, nameInvalid: false, priceInvalid: false, serverError: false,
        parsedCents: product.cents
    };
    rows.push(row);
    el.oninput = () => {
        row.serverError = false;
        validateRow(row);
        refresh();
    };
    el.onfocusout = event => {
        if (!el.contains(event.relatedTarget)) filter();
    };
}
function findErrorRow(error) {
    if (error && typeof error.key === "string" && error.key) {
        const direct = rows.find(r => r.product.key === error.key);
        if (direct) return direct;
    }
    const message = error && error.message ? String(error.message) : "";
    if (!message) return null;
    return rows.find(r => message.includes("(" + r.product.key + ")")) || null;
}
function failure(error) {
    statusLine.classList.add("error");
    statusLine.textContent = error.message;
    if (error && (error.status === 409 || error.key)) {
        const row = findErrorRow(error);
        if (row) {
            row.serverError = true;
            row.invalid = true;
            row.el.classList.add("invalid");
            const msg = String(error.message || "");
            const isPrice = /price|cents/i.test(msg);
            const isName = /name|distinct|product and size/i.test(msg);
            if (isPrice && !isName) {
                row.price.setAttribute("aria-invalid", "true");
            } else if (isName && !isPrice) {
                row.name.setAttribute("aria-invalid", "true");
            } else {
                row.name.setAttribute("aria-invalid", "true");
                row.price.setAttribute("aria-invalid", "true");
            }
            filter();
        }
    }
    syncReviewButton();
}
async function load() {
    initial = await post("/catalogue");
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
            previous:[initial.shop, initial.footer], shop:find("#shop").value, footer:find("#footer").value, products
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
