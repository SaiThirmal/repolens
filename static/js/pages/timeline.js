import { api } from "../core/api.js";
import { drawLine, drawStacked } from "../charts/series.js";
import { fill, h, num, pct, plural } from "../core/dom.js";
import { pathCell, section, skeleton } from "../core/ui.js";

export default {
  id: "timeline",
  nav: { label: "Over time", order: 35 },
  async render({ view, onResize, onLeave }) {
    fill(view, skeleton(4));
    const t = await api("/timeline");
    const pts = t.points;
    if (pts.length < 3) {
      fill(view, h("section", null, h("h1", null, "Over time"), h("p", { class: "muted", style: "margin-top:12px" }, "This history is too short to show a trend. It needs at least three quarters of commits.")));
      return;
    }
    const last = pts[pts.length - 1], first = pts[0];
    const fixShare = (p) => (p.commits ? p.fixes / p.commits : 0);
    const boxes = { commits: h("div", { class: "graph", style: "padding:10px 12px" }), truck: h("div", { class: "graph", style: "padding:10px 12px" }),
      owner: h("div", { class: "graph", style: "padding:10px 12px" }), active: h("div", { class: "graph", style: "padding:10px 12px" }) };
    const draw = () => {
      drawStacked(boxes.commits, pts.map((p) => ({ date: p.date, a: p.fixes, b: p.commits - p.fixes })), { label: "Commits per quarter, bug fixes highlighted", aName: "bug fixes", bName: "other commits" });
      drawLine(boxes.truck, pts.map((p) => ({ date: p.date, y: p.truck_factor })), { label: "Truck factor over time", format: (v) => String(v), stepped: true });
      drawLine(boxes.owner, pts.map((p) => ({ date: p.date, y: p.ownerless_share })), { label: "Share of files with no active owner", format: pct, max: 1 });
      drawLine(boxes.active, pts.map((p) => ({ date: p.date, y: p.active_people })), { label: "People active in the last 180 days", format: (v) => String(v) });
    };

    // Replay: step through the quarters and watch which files were being changed.
    let timer = null;
    const slider = h("input", { type: "range", id: "replay", min: "0", max: String(pts.length - 1), value: String(pts.length - 1), "aria-label": "Quarter to look at" });
    const when = h("p", { class: "replay-when", role: "status" });
    const listBox = h("div");
    const show = (i) => {
      const p = pts[i];
      fill(when, h("b", null, p.date), ` ${plural(p.active_people, "person", "people")} active, truck factor ${p.truck_factor}, ${pct(p.ownerless_share)} of files without an active owner.`);
      const max = Math.max(1, ...p.top_files.map((f) => f.commits));
      fill(listBox, p.top_files.length
        ? h("ol", { class: "replay-list" }, p.top_files.map((f) => h("li", null, pathCell(f.path), h("span", { class: "muted small" }, plural(f.commits, "commit")), h("span", { class: "meter" }, h("i", { style: `width:${Math.round(100 * f.commits / max)}%` })))))
        : h("p", { class: "muted" }, "No code files changed in the 180 days before this date."));
    };
    onLeave(() => { if (timer) clearInterval(timer); });
    slider.addEventListener("input", () => show(Number(slider.value)));
    const play = h("button", { type: "button", class: "btn quiet", on: { click: () => {
      if (timer) { clearInterval(timer); timer = null; play.textContent = "Play"; return; }
      if (Number(slider.value) >= pts.length - 1) slider.value = "0";
      play.textContent = "Pause";
      timer = setInterval(() => {
        const n = Number(slider.value) + 1;
        if (n >= pts.length) { clearInterval(timer); timer = null; play.textContent = "Play"; return; }
        slider.value = String(n); show(n);
      }, 600);
    } } }, "Play");

    fill(view,
      h("section", null,
        h("h1", null, "The repository over time"),
        h("p", { class: "muted", style: "margin-top:12px;max-width:66ch" },
          `Each point is a quarter, worked out from the commits up to that date. Over ${plural(pts.length, "quarter")} the truck factor went from ${first.truck_factor} to ${last.truck_factor}, `
          + `and ${pct(last.ownerless_share)} of files now have no active owner (${pct(first.ownerless_share)} at the start).`)),
      section("Commits and bug fixes", boxes.commits,
        `A commit counts as a bug fix when its subject reads like one. Bug fixes were ${pct(fixShare(first))} of the first quarter's commits and ${pct(fixShare(last))} of the latest.`),
      h("section", { class: "split" },
        h("div", null, h("h2", { style: "margin-bottom:4px" }, "Truck factor"), h("p", { class: "muted small", style: "margin-bottom:8px" }, "The fewest people whose departure would leave most files without an owner."), boxes.truck),
        h("div", null, h("h2", { style: "margin-bottom:4px" }, "Files with no active owner"), h("p", { class: "muted small", style: "margin-bottom:8px" }, `Nobody who owns the file has committed in the last ${t.window_days} days. It swings when one person owns most files and goes quiet for a while.`), boxes.owner)),
      section("People who were active", boxes.active, `People with at least one commit in the ${t.window_days} days before each date.`),
      h("section", null,
        h("div", { class: "sec-head" }, h("div", null, h("h2", null, "Replay"), h("p", { class: "muted small" }, `Move through time to see which code files changed most in the ${t.window_days} days before each date. This counts commits; it is not the risk score.`))),
        h("div", { class: "form-row" }, slider, play), when, listBox));
    draw();
    show(pts.length - 1);
    onResize(draw);
  },
};
