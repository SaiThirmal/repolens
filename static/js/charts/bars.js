import { s } from "../core/dom.js";

/** Every month between the first and last one, with zero for the quiet ones, so the x axis is true time. */
function continuous(rows) {
  const have = new Map(rows.map((r) => [r.month, r.commits]));
  const [y0, m0] = rows[0].month.split("-").map(Number), [y1, m1] = rows[rows.length - 1].month.split("-").map(Number);
  const out = [];
  for (let y = y0, m = m0; y < y1 || (y === y1 && m <= m1); m === 12 ? (y++, m = 1) : m++) {
    const key = `${y}-${String(m).padStart(2, "0")}`;
    out.push({ month: key, commits: have.get(key) || 0 });
  }
  return out;
}

export function drawBars(box, rows, label) {
  box.replaceChildren();
  if (!rows.length) return;
  const data = continuous(rows);
  const W = Math.max(300, box.clientWidth - 24 || 640), H = 104, pad = 26;
  const x = d3.scaleBand().domain(data.map((r) => r.month)).range([0, W]).padding(0.18);
  const y = d3.scaleLinear().domain([0, d3.max(data, (r) => r.commits) || 1]).range([H - pad, 4]);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": label });
  for (const r of data) {
    svg.append(s("rect", { class: "bar-rect", x: x(r.month), y: y(r.commits), width: x.bandwidth(), height: H - pad - y(r.commits) },
      s("title", null, `${r.month}: ${r.commits} ${r.commits === 1 ? "commit" : "commits"}`)));
  }
  // One label per year, thinned so labels never touch.
  let lastX = -Infinity;
  data.forEach((r, i) => {
    if (!(i === 0 || r.month.endsWith("-01"))) return;
    const cx = x(r.month);
    if (cx - lastX < 52) return;
    lastX = cx;
    svg.append(s("line", { class: "tick", x1: cx, x2: cx, y1: H - pad, y2: H - pad + 4 }),
      s("text", { class: "axis", x: Math.max(14, Math.min(cx, W - 16)), y: H - 6 }, r.month.slice(0, 4)));
  });
  box.append(svg);
}
