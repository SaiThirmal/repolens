/* Search box in the header, built as an ARIA combobox: arrow keys move through results,
   Enter opens the highlighted one (or the first), Escape closes. "/" focuses it from anywhere. */
import { api } from "./core/api.js";
import { enc, fill, h } from "./core/dom.js";
import { R, state } from "./core/state.js";

export function initSearch(input, list) {
  let timer = 0, ticket = 0, items = [], active = -1;

  const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); active = -1; };
  const highlight = (i) => {
    active = !items.length || i < 0 ? -1 : i % items.length;
    items.forEach((el, n) => el.setAttribute("aria-selected", String(n === active)));
    if (active >= 0) { input.setAttribute("aria-activedescendant", items[active].id); items[active].scrollIntoView({ block: "nearest" }); }
    else input.removeAttribute("aria-activedescendant");
  };
  const choose = (el) => { if (!el) return; input.value = ""; close(); location.hash = el.getAttribute("href"); };

  const option = (href, text, n) => h("a", { href, role: "option", id: "opt-" + n, "aria-selected": "false", tabindex: "-1", on: { click: (e) => { e.preventDefault(); choose(e.currentTarget); } } }, text);

  async function lookup(value, mine) {
    try {
      const r = await api("/search?q=" + enc(value));
      if (mine !== ticket) return;                                // a newer keystroke replaced this one
      let n = 0;
      const files = r.files.slice(0, 7).map((f) => option(R("/file/" + enc(f.path)), f.path, n++));
      const people = r.authors.slice(0, 5).map((a) => option(R("/person/" + enc(a.email)), a.name, n++));
      items = [...files, ...people];
      fill(list,
        files.length ? h("div", { class: "group", role: "presentation" }, "Files") : null, files,
        people.length ? h("div", { class: "group", role: "presentation" }, "People") : null, people,
        items.length ? null : h("div", { class: "none", role: "presentation" }, `No files or people match “${value}”.`));
      list.hidden = false; input.setAttribute("aria-expanded", "true"); highlight(-1);
    } catch { close(); }
  }

  input.addEventListener("input", () => {
    clearTimeout(timer);
    const value = input.value.trim(), mine = ++ticket;
    if (!value || !state.repo) { items = []; close(); return; }
    timer = setTimeout(() => lookup(value, mine), 160);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { if (!list.hidden) { close(); e.preventDefault(); } else input.blur(); }
    else if (e.key === "ArrowDown" && items.length) { e.preventDefault(); highlight(active + 1); }
    else if (e.key === "ArrowUp" && items.length) { e.preventDefault(); highlight(active <= 0 ? items.length - 1 : active - 1); }
    else if (e.key === "Enter" && !list.hidden && items.length) { e.preventDefault(); choose(items[Math.max(active, 0)]); }
  });
  document.addEventListener("click", (e) => { if (e.target !== input && !list.contains(e.target)) close(); });
  window.addEventListener("hashchange", close);

  return { focus: () => { input.focus(); input.select(); }, close };
}
