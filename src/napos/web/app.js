"use strict";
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
    if (!response.ok) throw new Error(value.error || "Reload and check before retrying.");
    return value;
}
function filter() {
    const term = find("#filter").value.toLowerCase();
    for (const row of rows) {
        row.el.hidden = (find("#changed").checked && !row.edited) ||
            !(row.name.value + " " + row.product.category + " " + row.product.variant + " " + row.product.key).toLowerCase().includes(term);
    }
}
function refresh() {
    const count = rows.filter(r => r.edited).length;
    const settings = initial.shop !== find("#shop").value || initial.footer !== find("#footer").value;
    review.disabled = (!count && !settings) || count > 16;
    statusLine.textContent = count + " products edited" + (settings ? " · Settings changed" : "");
}
function add(product) {
    const el = find("tbody").insertRow(), name = document.createElement("input"), price = document.createElement("input");
    const label = [product.name, product.variant, product.key].filter(Boolean).join(" · ");
    name.value = product.name;
    name.maxLength = 40;
    name.setAttribute("aria-label", "Name of " + label);
    price.type = "number";
    price.min = product.cents === 0 ? "0" : "1";
    price.value = product.cents;
    price.setAttribute("aria-label", "Price in cents per " + product.unit + " for " + label);
    el.insertCell().append(name);
    el.insertCell().textContent = [product.category, product.variant, product.key].filter(Boolean).join(" · ");
    el.insertCell().append(price, " per " + product.unit);
    if (product.packSize) {
        el.cells[2].append(document.createElement("br"), "Pack unchanged: " + product.packSize + " for " + product.packCents + "¢");
    }
    const row = {el, product, name, price, edited:false};
    rows.push(row);
    el.oninput = () => {
        row.edited = product.name !== name.value || product.cents !== price.valueAsNumber;
        el.classList.toggle("edited", row.edited);
        refresh();
    };
    el.onfocusout = event => {
        if (!el.contains(event.relatedTarget)) filter();
    };
}
function failure(error) {
    statusLine.textContent = error.message;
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
            key:r.product.key, revision:r.product.revision, name:r.name.value, cents:r.price.valueAsNumber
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
    finally { find("main").inert = false; review.disabled = false; }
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
        review.disabled = false;
        find("main").inert = false;
        return;
    }
    token = undefined;
    try {
        await load();
        statusLine.textContent = "Changes saved.";
    } catch {
        find("main").querySelectorAll("input, button").forEach(element => { element.disabled = true; });
        statusLine.textContent = "Changes saved. Reload the page to see the updated catalogue before editing again.";
    } finally {
        find("main").inert = false;
    }
};
load().catch(failure);
