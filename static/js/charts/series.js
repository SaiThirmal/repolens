import { s } from "../core/dom.js";

/* Quarter-by-quarter charts. Colours come from CSS classes so both themes work without redrawing. */

function frame(box, label, H) {
  box.replaceChildren();
  const W = Math.max(300, box.clientWidth - 24 || 640);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": label });
  box.append(svg);
  return { svg, W };
}

/** One tick label per year, thinned so labels never touch. */
function yearTicks(svg, data, xAt, W, H, pad) {
  let lastX = -Infinity, lastYear = "";
  for (const [i, d] of data.entries()) {
    const year = d.date.slice(0, 4);
    if (year === lastYear && i) continue;
    const cx = xAt(i);
    if (cx - lastX < 52) continue;
    lastX = cx; lastYear = year;
    svg.append(s("line", { class: "tick", x1: cx, x2: cx, y1: H - pad, y2: H - pad + 4 }),
      s("text", { class: "axis", x: Math.max(14, Math.min(cx, W - 16)), y: H - 6 }, year));
  }
}

/** Stacked bars: `a` is the lower part (the highlighted one), `b` sits on top. */
export function drawStacked(box, data, { label, aName, bName, aClass = "bar-hot", bClass = "bar-rect" }) {
  if (!data.length) { box.replaceChildren(); return; }
  const H = 130, pad = 26;
  const { svg, W } = frame(box, label, H);
  const x = d3.scaleBand().domain(data.map((_, i) => i)).range([0, W]).padding(0.16);
  const y = d3.scaleLinear().domain([0, d3.max(data, (d) => d.a + d.b) || 1]).range([H - pad, 4]);
  for (const [i, d] of data.entries()) {
    svg.append(
      s("rect", { class: aClass, x: x(i), y: y(d.a), width: x.bandwidth(), height: H - pad - y(d.a) }, s("title", null, `${d.date}: ${d.a} ${aName}, ${d.b} ${bName}`)),
      s("rect", { class: bClass, x: x(i), y: y(d.a + d.b), width: x.bandwidth(), height: y(d.a) - y(d.a + d.b) }, s("title", null, `${d.date}: ${d.a} ${aName}, ${d.b} ${bName}`)));
  }
  yearTicks(svg, data, (i) => x(i), W, H, pad);
}

/** A line with a dot per point. `format` turns a value into text for the end label and tooltips. */
export function drawLine(box, data, { label, format = String, max, stepped = false }) {
  if (!data.length) { box.replaceChildren(); return; }
  const H = 120, pad = 26;
  const { svg, W } = frame(box, label, H);
  const x = d3.scalePoint().domain(data.map((_, i) => i)).range([8, W - 44]);
  const y = d3.scaleLinear().domain([0, max ?? (d3.max(data, (d) => d.y) || 1)]).nice().range([H - pad, 8]);
  const line = d3.line().x((_, i) => x(i)).y((d) => y(d.y));
  if (stepped) line.curve(d3.curveStepAfter);
  svg.append(s("line", { class: "grid", x1: 0, x2: W, y1: y(0), y2: y(0) }), s("path", { class: "series", d: line(data) }));
  // Dense series keep invisible hover targets so every point still has its value as a tooltip; only the last point is drawn.
  const dense = data.length > 28;
  for (const [i, d] of data.entries()) {
    const last = i === data.length - 1;
    svg.append(s("circle", { class: dense && !last ? "dot hit" : "dot", cx: x(i), cy: y(d.y), r: last ? 3.6 : dense ? 5 : 2.6 }, s("title", null, `${d.date}: ${format(d.y)}`)));
  }
  const end = data[data.length - 1];
  svg.append(s("text", { class: "axis end", x: x(data.length - 1) + 8, y: y(end.y) + 4 }, format(end.y)));
  yearTicks(svg, data, (i) => x(i), W, H, pad);
}
