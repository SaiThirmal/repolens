/* Hash router. Routes look like #/ (workspace) or #/r/<repo>/<page>/<argument>.
   Renders run one at a time and stale ones are skipped, so a slow page can never
   finish last and overwrite the page the person is on now. */
import { api } from "./core/api.js";
import { announce } from "./core/announce.js";
import { enc, fill, h } from "./core/dom.js";
import { R, state } from "./core/state.js";
import { hideTip } from "./core/tooltip.js";

export function createRouter({ view, nav, switcher, pages, workspace }) {
  const byId = new Map(pages.map((p) => [p.id, p]));
  const home = byId.get("");
  const navPages = pages.filter((p) => p.nav).sort((a, b) => a.nav.order - b.nav.order);

  nav.replaceChildren(...navPages.map((p) => h("a", { href: "#/", "data-page": p.id }, p.nav.label)));

  let latest = 0, queue = Promise.resolve(), resizers = [], leavers = [], known = [];

  const parse = () => {
    const parts = (location.hash || "#/").split("/");            // ["#", "r", slug, page, ...argument]
    if (parts[1] !== "r" || !parts[2]) return { slug: "", name: "", arg: "" };
    try { return { slug: decodeURIComponent(parts[2]), name: parts[3] || "", arg: decodeURIComponent(parts.slice(4).join("/")) }; }
    catch { return { slug: "", name: "", arg: "" }; }             // malformed link: show the workspace
  };

  function chrome(slug, page) {
    document.body.classList.toggle("in-repo", Boolean(slug));
    const shown = page?.navAs ?? page?.id;
    for (const a of nav.children) {
      a.href = R(a.dataset.page ? "/" + a.dataset.page : "");
      if (slug && a.dataset.page === shown) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    }
    // On a narrow screen the section tabs scroll sideways; keep the current one in view.
    const here = nav.querySelector("[aria-current]");
    if (here && nav.scrollWidth > nav.clientWidth) nav.scrollLeft += here.getBoundingClientRect().left - nav.getBoundingClientRect().left - 16;
    if (slug) fillSwitcher(slug);
  }

  async function fillSwitcher(slug) {
    try { known = (await api("/repos")).repos; } catch { return; }
    const ready = known.filter((r) => r.status === "ready" || r.slug === slug);
    fill(switcher, ready.map((r) => h("option", { value: r.slug }, r.name)), h("option", { value: "__all" }, "All repositories…"));
    switcher.value = slug;
  }
  switcher.addEventListener("change", () => { location.hash = switcher.value === "__all" ? "#/" : "#/r/" + enc(switcher.value); });

  async function render() {
    for (const fn of leavers.splice(0)) { try { fn(); } catch { /* a cleanup must not block navigation */ } }
    resizers = [];
    hideTip();
    const { slug, name, arg } = parse();
    state.repo = slug;
    const page = slug ? (byId.get(name) ?? home) : workspace;
    chrome(slug, page);
    const ctx = { view, arg, onResize: (fn) => resizers.push(fn), onLeave: (fn) => leavers.push(fn) };
    try { await page.render(ctx); }
    catch (e) {
      fill(view, h("div", { class: "empty" }, h("h1", { style: "font-size:var(--step-3)" }, "That did not load"),
        h("p", { class: "err", style: "margin-top:12px", role: "alert" }, e.message || String(e)),
        h("p", null, h("a", { href: slug ? R("") : "#/" }, slug ? "Back to the overview" : "Reload this page", ""))));
    }
    const title = view.querySelector("h1")?.textContent;
    document.title = title ? `${title} · RepoLens` : "RepoLens";
    window.scrollTo(0, 0);
    if (!view.contains(document.activeElement)) {                  // move focus to the new page unless the page placed it
      const h1 = view.querySelector("h1");
      if (h1) { h1.tabIndex = -1; h1.focus({ preventScroll: true }); }
    }
    if (title) announce(title);
  }

  function go() {
    const id = ++latest;
    queue = queue.then(() => (id === latest ? render() : undefined));
    return queue;
  }

  let resizeTimer = 0;
  const relayout = () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => resizers.forEach((fn) => fn()), 120); };
  window.addEventListener("resize", relayout);
  window.addEventListener("hashchange", go);

  return { start: go, relayout };
}
