/* Small shared components. Pages assemble these; they never reach into each other. */
import { base, dir, fill, h, num } from "./dom.js";
import { fileHref, personHref } from "./state.js";
import { heat } from "../charts/heat.js";

export const fileLink = (p, text) => h("a", { href: fileHref(p) }, text ?? p);
export const personLink = (e, name) => h("a", { href: personHref(e) }, name || e);

/** Directory under the file name, the way tables show a path. */
export const pathCell = (p) => h("span", { class: "path" }, fileLink(p, base(p)), h("small", null, dir(p) || "repository root"));

export function skeleton(rows = 3) {
  return h("div", { class: "skel-group", "aria-hidden": "true" },
    h("div", { class: "skel skel-title" }),
    Array.from({ length: rows }, (_, i) => h("div", { class: "skel", style: `width:${92 - i * 14}%` })));
}

export const loading = (message) => h("p", { class: "muted", role: "status" }, message);

export function empty(title, ...body) {
  return h("div", { class: "empty" }, h("h1", { style: "font-size:var(--step-3)" }, title), ...body);
}

export const errorBox = (e) => h("p", { class: "err", role: "alert" }, e?.message || String(e));

export const meter = (x) => h("div", { class: "meter" }, h("i", { style: `width:${Math.round(Math.min(1, x) * 100)}%` }));

export const riskBar = (score) =>
  h("span", { class: "bar", style: `width:${Math.max(2, score * 0.9)}px;background:${heat(score)}`, title: `Risk ${Math.round(score)} of 100` });

/** Risk for a code file; documentation and configuration are not scored. */
export const riskFor = (kind, score) => (kind === undefined || kind === "source" || kind === "test"
  ? riskCell(score) : h("span", { class: "muted small", title: "Documentation and configuration files are not given a risk score." }, "not scored"));

export const riskCell = (score) => h("span", { class: "risk", "data-sort": score }, riskBar(score), " ", Math.round(score));

export function figures(list) {
  return h("div", { class: "figures" }, list.map(([n, label]) => h("div", null, h("b", null, n), h("span", null, label))));
}

export function crumb(href, label) {
  return h("div", { class: "crumb" }, h("a", { href }, "← " + label));
}

export function heading(title, lead) {
  return h("section", null, h("h1", null, title), lead ? h("p", { class: "muted", style: "margin-top:12px" }, lead) : null);
}

/** Section with an h2. `sub` is a short explanation shown under the heading. */
export function section(title, body, sub) {
  return h("section", null, h("div", { class: "sec-head" }, h("div", null, h("h2", null, title), sub ? h("p", { class: "muted small" }, sub) : null)), body);
}

// ---- tables ---------------------------------------------------------------------------------
const sortValue = (cell) => cell.querySelector("[data-sort]")?.getAttribute("data-sort") ?? cell.textContent.trim();
const asNumber = (v) => { const n = parseFloat(String(v).replace(/,/g, "")); return Number.isNaN(n) ? null : n; };

/** A table whose column headers sort it. `rows` is an array of arrays of cells (strings or nodes). */
export function table(head, rows, { numeric = [], label = "", wrap = false } = {}) {
  // Build the row elements once. Sorting only reorders them, so cells keep their links and state.
  const trs = rows.map((r) => h("tr", null, r.map((c, i) => h("td", { class: numeric.includes(i) ? "n" : "" }, c))));
  const keys = trs.map((tr) => [...tr.children].map(sortValue));
  const body = h("tbody", null, trs);
  let sorted = { col: -1, dir: 1 };
  const headers = head.map((text, i) => {
    const th = h("th", { class: numeric.includes(i) ? "n" : "", scope: "col" });
    if (!text || rows.length < 2) return fill(th, text);
    const btn = h("button", { type: "button", class: "sort", on: { click: () => {
      const dirn = sorted.col === i ? -sorted.dir : numeric.includes(i) ? -1 : 1;
      sorted = { col: i, dir: dirn };
      const order = trs.map((tr, n) => ({ tr, v: keys[n][i] })).sort((a, b) => {
        const x = asNumber(a.v), y = asNumber(b.v);
        return dirn * (x !== null && y !== null ? x - y : String(a.v).localeCompare(String(b.v)));
      });
      body.append(...order.map((o) => o.tr));
      headers.forEach((t, j) => (j === i ? t.setAttribute("aria-sort", dirn === 1 ? "ascending" : "descending") : t.removeAttribute("aria-sort")));
    } } }, text);
    return fill(th, btn);
  });
  return h("div", { class: "wrap-x" }, h("table", { class: wrap ? "tbl wrap" : "tbl", "aria-label": label || null }, h("thead", null, h("tr", null, headers)), body));
}

export const fanoutText = (n) => (n === 0 ? h("span", { class: "muted" }, "none") : `${n} ${n === 1 ? "file" : "files"}`);
export const when = (day) => day || "unknown";
export { num };
