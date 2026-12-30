/* DOM helpers. Everything that comes from git (paths, names, subjects) is untrusted, so the UI
   builds nodes and sets textContent. Nothing in this code base uses innerHTML. */

const SVG_NS = "http://www.w3.org/2000/svg";

export function kids(el, list) {
  for (const k of list.flat(Infinity)) {
    if (k == null || k === false) continue;
    el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
  return el;
}

function assign(el, props) {
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.setAttribute("class", v);
    else if (k === "on") for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
}

export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  assign(el, props);
  return kids(el, children);
}

export function s(tag, props, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  assign(el, props);
  return kids(el, children);
}

/** Replace an element's children, ignoring null/false (DOM replaceChildren would print "null"). */
export function fill(el, ...children) {
  el.replaceChildren(...children.flat(Infinity).filter((c) => c != null && c !== false));
  return el;
}

export const enc = encodeURIComponent;
export const num = new Intl.NumberFormat();
export const pct = (x) => Math.round(x * 100) + "%";
export const base = (p) => p.split("/").pop();
export const dir = (p) => p.split("/").slice(0, -1).join("/");
export const plural = (n, one, many = one + "s") => `${num.format(n)} ${n === 1 ? one : many}`;

export function ago(epochSeconds) {
  const d = Math.max(0, Date.now() / 1000 - epochSeconds);
  if (d < 90) return "just now";
  if (d < 5400) return `${Math.round(d / 60)} minutes ago`;
  if (d < 129600) return `${Math.round(d / 3600)} hours ago`;
  return `${Math.round(d / 86400)} days ago`;
}

/** A value that is safe to keep for the browser session, or the fallback when storage is blocked. */
export const memory = {
  get(key, fallback = "") { try { return sessionStorage.getItem("repolens:" + key) ?? fallback; } catch { return fallback; } },
  set(key, value) { try { sessionStorage.setItem("repolens:" + key, value); } catch { /* storage blocked */ } },
};
