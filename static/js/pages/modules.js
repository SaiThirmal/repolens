import { api } from "../core/api.js";
import { drawGraph } from "../charts/graph.js";
import { heat } from "../charts/heat.js";
import { fill, h, num, plural } from "../core/dom.js";
import { riskCell, skeleton, table } from "../core/ui.js";

export default {
  id: "modules",
  nav: { label: "Modules", order: 30 },
  async render({ view, onResize }) {
    fill(view, skeleton(4));
    const m = await api("/modules");
    const box = h("div", { class: "graph" });
    fill(view,
      h("section", null, h("h1", null, "Modules"),
        h("p", { class: "muted", style: "margin-top:12px" }, "Directories that keep changing together are coupled, even if no import connects them.")),
      h("section", { class: "split" },
        h("div", null, h("h2", { style: "margin-bottom:8px" }, "Coupling between modules"), box),
        h("div", null, h("h2", { style: "margin-bottom:8px" }, "All modules"),
          table(["Module", "Files", "Commits", "Peak risk"], m.modules.slice(0, 40).map((x) => [x.module, num.format(x.files), num.format(x.commits), riskCell(x.max_score)]),
            { numeric: [1, 2], label: "All modules" }))));
    const maxW = Math.max(1, ...m.coupling.edges.map((e) => e.weight));
    const draw = () => drawGraph(box,
      m.coupling.nodes.map((n) => ({ id: n.module, label: n.module, r: 5 + 2.2 * Math.sqrt(n.files || 1), fill: heat(n.max_score || 0),
        title: `${plural(n.files, "file")}, ${plural(n.commits, "commit")}, peak risk ${Math.round(n.max_score || 0)}` })),
      m.coupling.edges.map((e) => ({ source: e.source, target: e.target, strength: e.weight / maxW })),
      { height: Math.max(220, Math.min(480, 140 + m.coupling.nodes.length * 36)), label: "Coupling between modules", empty: "No modules change together often enough to chart." });
    draw();
    onResize(draw);
  },
};
