import { h, s } from "../core/dom.js";
import { hideTip, moveTip, showTip, showTipFor } from "../core/tooltip.js";

/**
 * Force-directed graph, settled before it is shown so it does not jump on load.
 * nodes: { id, label, r, title, cls?, fill? }   links: { source, target, strength 0..1 }
 * Colours come from CSS classes (cls), so the graph follows the theme without being redrawn.
 */
export function drawGraph(box, nodes, links, { height = 440, label, onPick, empty = "Nothing is linked to this yet." } = {}) {
  box.replaceChildren();
  const W = Math.max(300, box.clientWidth || 640), H = height;
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": label });
  const edgeLayer = s("g"), nodeLayer = s("g");
  svg.append(edgeLayer, nodeLayer);
  box.append(svg);
  if (nodes.length < 2) {
    svg.append(s("text", { class: "graph-note", x: W / 2, y: H / 2, "text-anchor": "middle" }, empty));
    return;
  }
  const sim = d3.forceSimulation(nodes)
    .force("link", d3.forceLink(links).id((d) => d.id).distance((l) => 70 + 120 * (1 - Math.min(1, l.strength))).strength(0.55))
    .force("charge", d3.forceManyBody().strength(-260))
    .force("center", d3.forceCenter(W / 2, H / 2))
    .force("collide", d3.forceCollide().radius((d) => d.r + 16))
    .stop();
  for (let i = 0; i < 260; i++) sim.tick();

  const lines = links.map((l) => edgeLayer.appendChild(s("line", { class: "edge", "stroke-width": 0.8 + 3.2 * Math.min(1, l.strength) })));
  const groups = nodes.map((n) => {
    const open = () => onPick?.(n);
    const tip = () => [h("b", null, n.id), n.title];
    const g = s("g", {
      class: "node" + (n.cls ? " " + n.cls : ""), tabindex: 0, role: onPick ? "link" : "img", "aria-label": `${n.label}: ${n.title}`,
      on: {
        click: open, keydown: (e) => { if (e.key === "Enter") open(); },
        mouseenter: (e) => showTip(tip(), e.clientX + 12, e.clientY + 14), mousemove: (e) => moveTip(e.clientX + 12, e.clientY + 14), mouseleave: hideTip,
        focus: () => showTipFor(g, tip()), blur: hideTip,
      },
    });
    g.append(s("circle", { r: n.r, fill: n.fill }), s("text", { x: n.r + 4, y: 4 }, n.label));
    nodeLayer.append(g);
    return g;
  });
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const paint = () => {
    nodes.forEach((n, i) => { n.x = clamp(n.x, n.r + 4, W - 90); n.y = clamp(n.y, n.r + 8, H - 10); groups[i].setAttribute("transform", `translate(${n.x},${n.y})`); });
    links.forEach((l, i) => {
      lines[i].setAttribute("x1", l.source.x); lines[i].setAttribute("y1", l.source.y);
      lines[i].setAttribute("x2", l.target.x); lines[i].setAttribute("y2", l.target.y);
    });
  };
  paint();
  sim.on("tick", paint);
  d3.selectAll(groups).data(nodes).call(d3.drag()
    .on("start", (e, d) => { if (!e.active) sim.alphaTarget(0.25).restart(); d.fx = d.x; d.fy = d.y; })
    .on("drag", (e, d) => { d.fx = e.x; d.fy = e.y; })
    .on("end", (e, d) => { if (!e.active) sim.alphaTarget(0); d.fx = d.fy = null; }));
}
