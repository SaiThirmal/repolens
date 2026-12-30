import { api } from "../core/api.js";
import { drawBars } from "../charts/bars.js";
import { drawGraph } from "../charts/graph.js";
import { base, dir, fill, h, num, pct, plural } from "../core/dom.js";
import { inline } from "../core/markdown.js";
import { R, fileHref } from "../core/state.js";
import { crumb, errorBox, figures, fileLink, meter, personLink, skeleton } from "../core/ui.js";

function copyButton(text) {
  const btn = h("button", { type: "button", class: "btn quiet small-btn", "aria-label": `Copy path ${text}` }, "Copy path");
  btn.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(text); btn.textContent = "Copied"; } catch { btn.textContent = "Copy failed"; }
    setTimeout(() => { btn.textContent = "Copy path"; }, 1600);
  });
  return btn;
}

/** What this file imports and what imports it, as declared in the code (the other lists show what tends to change together). */
function depsSection(deps) {
  if (!deps || !deps.supported) return null;
  if (!deps.read) return h("section", null, h("p", { class: "muted small" }, "Imports have not been read for this repository yet. Refresh it from the front page to read them."));
  if (!deps.imports_total && !deps.imported_by_total) return null;
  const column = (title, items, total) => h("div", null, h("h3", { style: "margin-bottom:6px" }, title),
    total ? h("ul", { class: "list" }, items.map((p) => h("li", null, fileLink(p)))) : h("p", { class: "muted" }, "None."),
    total > items.length ? h("p", { class: "muted small", style: "margin-top:6px" }, `and ${num.format(total - items.length)} more`) : null);
  return h("section", null,
    h("h2", { style: "margin-bottom:4px" }, "What it imports, and what imports it"),
    h("p", { class: "muted small", style: "margin-bottom:14px" }, "Read from import statements in Python, JavaScript and TypeScript files. An import that does not point to exactly one file in this repository is left out."),
    h("div", { class: "split" },
      column(`Imports ${plural(deps.imports_total, "file")}`, deps.imports, deps.imports_total),
      column(`Imported by ${plural(deps.imported_by_total, "file")}`, deps.imported_by, deps.imported_by_total)));
}

export default {
  id: "file",
  navAs: "",
  async render({ view, arg: path, onResize }) {
    fill(view, skeleton(4));
    const d = await api("/file?path=" + encodeURIComponent(path));
    const explainBox = h("p", { class: "muted", role: "status" }, "Reading the history…");
    const graphBox = h("div", { class: "graph" });
    const actBox = h("div", { class: "graph", style: "padding:10px 12px" });
    const ranked = d.kind === "source" || d.kind === "test";
    const storyBox = h("div", null, h("p", { class: "muted", role: "status" }, "Reading the history…"));
    fill(view,
      crumb(R(), "Overview"),
      h("section", { class: "file-head" },
        h("div", null,
          h("p", { class: "muted small path-line" }, dir(path) || "repository root", " ", copyButton(path)),
          h("h1", null, base(path)),
          ranked
            ? figures([[String(Math.round(d.score)), "risk score"], [num.format(d.commits), "commits"], [num.format(d.authors), d.authors === 1 ? "person" : "people"], [d.last, "last changed"]])
            : h("p", { class: "muted", style: "margin-top:12px" }, `A ${d.kind} file, so it is not ranked against code.`),
          ranked ? h("p", { class: "muted small", style: "margin-top:10px" }, `Higher than ${Math.round(d.percentile)}% of code files. 100 is the riskiest file in this repository.`) : null,
          d.forecast ? h("div", { class: "forecast" },
            h("p", null, h("b", null, `${pct(d.forecast.probability)} chance`), ` of a bug-fix commit touching this file in the next 90 days, likelier than ${Math.round(d.forecast.riskier_than * 100)}% of files.`),
            d.forecast.why.length ? h("p", { class: "muted small" }, "Because " + d.forecast.why.join("; ") + ".") : null,
            d.forecast.recent_fixes.length ? h("p", { class: "muted small" }, (d.forecast.recent_fixes.length === 1 ? "Latest bug fix: " : "Latest bug fixes: "), d.forecast.recent_fixes.map((f, i) => [i ? "; " : "", `${f.subject} (${f.hash})`])) : null) : null),
        h("div", { class: "callout" }, explainBox)),
      h("section", { class: "split" },
        h("div", { class: "sticky" },
          h("div", { class: "sec-head" }, h("div", null, h("h2", null, "What changes with it"),
            h("p", { class: "muted small" }, "Files that change in the same commits, up to two steps away. Larger dots are more strongly linked. Drag to rearrange, click to open."))),
          graphBox),
        h("div", { class: "stack" },
          h("div", null, h("h2", { style: "margin-bottom:6px" }, "Changes together"),
            d.coupled.length
              ? h("ul", { class: "list" }, d.coupled.slice(0, 8).map((c) => h("li", null, fileLink(c.path), h("span", { class: "muted small" }, `${plural(c.shared, "commit")}, ${pct(c.of_file)} of its commits`), meter(c.of_file))))
              : h("p", { class: "muted" }, "No file changes with this one often enough to count.")),
          h("div", null, h("h2", { style: "margin-bottom:6px" }, "Who made its commits"),
            h("ul", { class: "list" }, d.owners.slice(0, 6).map((o) => h("li", null, personLink(o.email, o.name), h("span", { class: "muted small" }, `${pct(o.share)}, ${plural(o.commits, "commit")}`), meter(o.share))))))),
      depsSection(d.deps),
      h("section", { class: "split" },
        h("div", null, h("h2", { style: "margin-bottom:4px" }, "How it got here"),
          h("p", { class: "muted small", style: "margin-bottom:12px" }, "A few moments from its history: where it began, the biggest changes, who looked after it and when it was fixed most."),
          storyBox),
        h("div", { class: "stack" },
          h("div", null, h("h2", { style: "margin-bottom:8px" }, "Activity"), actBox),
          h("div", null, h("h2", { style: "margin-bottom:6px" }, "Recent commits"),
            h("ul", { class: "list commits" }, d.recent_commits.map((c) => h("li", null, h("span", null, c.subject), h("span", { class: "who" }, `${c.author}, ${c.date}`))))))));
    api("/story?path=" + encodeURIComponent(path)).then((r) => fill(storyBox, r.events.length
      ? h("ol", { class: "story" }, r.events.map((e) => h("li", { class: e.kind }, h("time", null, e.date), e.text)))
      : h("p", { class: "muted" }, "Not enough history to tell a story.")), () => fill(storyBox, h("p", { class: "muted" }, "The story is not available.")));

    const drawAct = () => drawBars(actBox, d.activity, `Commits to ${base(path)} per month`);
    drawAct();
    api("/explain?path=" + encodeURIComponent(path)).then((e) => fill(explainBox, inline(e.explanation)), (e) => fill(explainBox, e.message));

    let br;
    try { br = await api("/blast?min_degree=0.1&path=" + encodeURIComponent(path)); } catch (e) { fill(graphBox, errorBox(e)); return; }
    const nodes = () => br.nodes.map((n) => ({
      id: n.path, label: base(n.path), r: n.depth === 0 ? 11 : 5 + 10 * Math.min(1, n.impact), cls: "d" + Math.min(n.depth, 2),
      title: n.depth === 0 ? "This file" : n.depth === 1 ? `Changes with this file. Link strength ${pct(n.impact)}.` : `Linked through another file. Strength ${pct(n.impact)}.`,
    }));
    const links = () => br.edges.map((e) => ({ source: e.source, target: e.target, strength: e.degree }));
    const drawG = () => drawGraph(graphBox, nodes(), links(), {
      label: `Files that change with ${base(path)}`, onPick: (n) => { location.hash = fileHref(n.id); }, empty: "No file changes with this one often enough to chart.",
    });
    drawG();
    onResize(() => { drawAct(); drawG(); });
  },
};

