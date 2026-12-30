import { base, h, plural, s } from "../core/dom.js";
import { hideTip, moveTip, showTip, showTipFor } from "../core/tooltip.js";
import { heat, inkOn } from "./heat.js";

const short = (text, max) => (text.length > max ? text.slice(0, Math.max(1, max - 1)) + "…" : text);

const scored = (d) => d.kind === "source" || d.kind === "test";

function tipContent(d, top) {
  return [
    h("b", null, d.path),
    top ? h("div", null, "Highest risk score") : null,
    scored(d) ? `Risk ${Math.round(d.score)} (100 is the riskiest file here)` : `Not scored: ${d.kind === "doc" ? "documentation" : d.kind} file`, h("br"),
    `${plural(d.commits, "commit")}, often changes with ${d.fanout === 0 ? "no other file" : plural(d.fanout, "other file")}`, h("br"),
    d.bus_factor === 1 ? "One person made half of its commits" : `${d.bus_factor} people made half of its commits`,
  ];
}

/**
 * Risk map. Tile area is commit count, colour is risk.
 * Keyboard: Tab enters the map at the riskiest file, arrow keys move between neighbouring tiles,
 * Enter opens a file. Only one tile is a tab stop, so the map is one stop instead of hundreds.
 */
export function drawTreemap(box, files, { repo, open }) {
  box.replaceChildren();
  const W = Math.max(320, box.clientWidth);
  const H = Math.round(Math.max(360, Math.min(560, W * 0.5)));
  const groups = d3.groups(files, (f) => f.module).map(([m, fs]) => ({ name: m, children: fs.map((f) => ({ ...f, value: Math.max(1, f.commits) })) }));
  const root = d3.hierarchy({ name: repo, children: groups }).sum((d) => d.value || 0).sort((a, b) => b.value - a.value);
  d3.treemap().size([W, H]).paddingOuter(3).paddingTop((d) => (d.depth === 1 ? 17 : 3)).paddingInner(1).round(true)(root);

  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": "Risk map: tile size is the number of commits, colour is the risk score" });
  for (const g of root.children || []) {
    const w = g.x1 - g.x0;
    svg.append(s("rect", { class: "grp-box", x: g.x0, y: g.y0, width: w, height: g.y1 - g.y0 }));
    if (w > 46) svg.append(s("text", { class: "grp-label", x: g.x0 + 5, y: g.y0 + 12 }, short(g.data.name, Math.floor((w - 8) / 6.4))));
  }

  const rank = new Map([...files].filter(scored).sort((a, b) => b.score - a.score).slice(0, 3).map((f, i) => [f.path, i + 1]));
  const tiles = [];
  for (const leaf of root.children ? root.leaves() : []) {
    const d = leaf.data, w = leaf.x1 - leaf.x0, hgt = leaf.y1 - leaf.y0, ok = scored(d), bg = ok ? heat(d.score) : "#c9d3d0";
    const el = s("g", {
      class: (rank.has(d.path) ? "tile ring" : "tile") + (ok ? "" : " unscored"), tabindex: -1, role: "link",
      "aria-label": `${d.path}: ${ok ? "risk " + Math.round(d.score) : "not scored"}, ${plural(d.commits, "commit")}`,
      on: {
        click: () => open(d.path),
        mousemove: (e) => moveTip(e.clientX + 12, e.clientY + 14),
        mouseenter: (e) => showTip(tipContent(d, rank.get(d.path) === 1), e.clientX + 12, e.clientY + 14),
        mouseleave: hideTip,
        focus: () => showTipFor(el, tipContent(d, rank.get(d.path) === 1)),
        blur: hideTip,
      },
    });
    el.append(s("rect", { x: leaf.x0, y: leaf.y0, width: Math.max(0, w), height: Math.max(0, hgt), fill: bg }));
    if (w > 62 && hgt > 15) el.append(s("text", { x: leaf.x0 + 4, y: leaf.y0 + 12, fill: inkOn(bg) }, short(base(d.path), Math.floor((w - 8) / 6))));
    tiles.push({ el, path: d.path, cx: (leaf.x0 + leaf.x1) / 2, cy: (leaf.y0 + leaf.y1) / 2, score: ok ? d.score : -1 });
  }
  // Ringed (top three) tiles are drawn last so neighbours do not cover their outline.
  tiles.filter((t) => !t.el.classList.contains("ring")).forEach((t) => svg.append(t.el));
  tiles.filter((t) => t.el.classList.contains("ring")).forEach((t) => svg.append(t.el));

  let current = tiles.reduce((best, t) => (!best || t.score > best.score ? t : best), null);
  if (current) current.el.setAttribute("tabindex", "0");
  const focusTile = (t) => {
    if (!t) return;
    current?.el.setAttribute("tabindex", "-1");
    current = t;
    t.el.setAttribute("tabindex", "0");
    t.el.focus();
  };
  const nearest = (dx, dy) => {
    let best = null, bestScore = Infinity;
    for (const t of tiles) {
      if (t === current) continue;
      const mx = t.cx - current.cx, my = t.cy - current.cy;
      const along = dx ? mx * dx : my * dy, across = dx ? Math.abs(my) : Math.abs(mx);
      if (along <= 0) continue;
      const score = along + across * 2;
      if (score < bestScore) { best = t; bestScore = score; }
    }
    return best;
  };
  svg.addEventListener("keydown", (e) => {
    const t = tiles.find((x) => x.el === e.target);
    if (!t) return;
    const moves = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] };
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(t.path); }
    else if (moves[e.key]) { e.preventDefault(); focusTile(nearest(...moves[e.key])); }
    else if (e.key === "Home") { e.preventDefault(); focusTile(tiles.reduce((a, b) => (b.score > a.score ? b : a))); }
  });
  box.append(svg);
  return { count: tiles.length };
}

