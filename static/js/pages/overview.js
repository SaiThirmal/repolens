import { api } from "../core/api.js";
import { drawBars } from "../charts/bars.js";
import { drawTreemap } from "../charts/treemap.js";
import { fill, h, num, pct, plural } from "../core/dom.js";
import { inline } from "../core/markdown.js";
import { R, fileHref, state } from "../core/state.js";
import { errorBox, fanoutText, figures, loading, meter, pathCell, riskFor, section, skeleton, table } from "../core/ui.js";

function notes(st) {
  const out = [];
  if (st.truncated) out.push(`Only the ${num.format(st.limit)} most recent commits were read. Older history is not reflected in any number here.`);
  if (st.shallow && !st.truncated) out.push("This copy of the repository is shallow, so older commits are missing. Run git fetch --unshallow and read it again to include them.");
  const left = [];
  if (st.bot_commits) left.push(plural(st.bot_commits, "bot commit"));
  if (st.skipped_commits) left.push(plural(st.skipped_commits, "commit") + ` that changed more than ${st.max_files_per_commit ?? 20} files`);
  if (left.length) out.push(`Left out of ownership, churn and coupling: ${left.join(" and ")}.`);
  if (st.days_since_last_commit > 180) out.push(`The latest commit is from ${st.last_commit}, ${num.format(st.days_since_last_commit)} days ago. "Active" is measured from that date, not from today.`);
  return out.length ? h("ul", { class: "notes" }, out.map((x) => h("li", null, x))) : null;
}

/** Files likely to need a bug fix soon, with an honest account of how well that has worked here. */
function forecastBody(f) {
  const a = f.assessment || {};
  if (!f.usable) {
    const why = a.model && a.baseline_recent_commits
      ? "On this repository's own past the forecast did not clearly beat simply counting recent commits, so it is not shown."
      : `There is too little bug-fix history to test a forecast here${a.test_fixes !== undefined ? ` (${plural(a.test_fixes, "bug-fix commit")} in the test period)` : ""}.`;
    return h("p", { class: "muted" }, why);
  }
  return h("div", null,
    table(["File", "Chance", "Why"], f.files.map((x) => [pathCell(x.path), h("span", { class: "risk", "data-sort": x.probability }, pct(x.probability)), x.why.join("; ")]), { numeric: [1], label: "Files likely to need a bug fix", wrap: true }),
    h("p", { class: "muted small", style: "margin-top:10px;max-width:70ch" },
      `Tested on this repository's own past: the model ranked a file that later needed a bug fix above one that did not ${pct(a.model.auc)} of the time. Counting recent commits manages ${pct(a.baseline_recent_commits.auc)}. `,
      `The top tenth of files held ${a.model.lift.toFixed(1)} times their share of later bug fixes. `,
      h("a", { href: R("/method") }, "How this is made")));
}

const SCOPES = [["code", "Source and tests"], ["all", "Everything"]];

export default {
  id: "",
  nav: { label: "Overview", order: 10 },
  async render({ view, onResize }) {
    fill(view, skeleton(4));
    const [ov, top] = await Promise.all([api("/overview"), api("/hotspots?limit=1&scope=code")]);
    const st = ov.stats;
    const mapBox = h("div", { class: "map-wrap" });
    const tableBox = h("div");
    const mapNote = h("p", { class: "muted small", style: "margin-top:8px" });
    const tableSection = h("section", { id: "highest-risk", tabindex: "-1" });
    const forecastBox = h("div", null, loading("Testing the forecast against this repository's past…"));
    const forecastSection = section("Likely to need a bug fix soon", forecastBox,
      "The chance that a bug-fix commit touches the file in the next 90 days. A model trained on other open-source repositories, adjusted to this one.");
    const seg = h("div", { class: "seg", role: "group", "aria-label": "Which files to show" },
      SCOPES.map(([val, label]) => h("button", { type: "button", id: "scope-" + val, "aria-pressed": String(state.scope === val), on: { click: () => setScope(val) } }, label)));

    fill(view,
      h("section", null,
        top[0] ? h("h1", null, `${top[0].path} has the highest risk score${ov.repo ? " in " + ov.repo : ""}.`) : h("h1", null, ov.repo || "This repository"),
        h("div", { class: "lede" }, ov.findings.filter((f) => !f.startsWith("Riskiest file")).map((f) => h("p", null, inline(f)))),
        figures([[num.format(st.commits), st.truncated ? "most recent commits read" : "commits read"], [num.format(st.files), "files with history"],
          [num.format(st.authors), "people"], [String(st.truck_factor), "truck factor"],
          [`${st.first_commit.slice(0, 4)} to ${st.last_commit.slice(0, 4)}`, "years covered"]]),
        notes(st)),
      h("section", null,
        h("div", { class: "sec-head" },
          h("div", null, h("h2", null, "Risk map"),
            h("p", { class: "muted small" }, "Tile size is how many commits touched the file. Colour is its risk score: recent churn, how many files often change with it, and how few people made its commits. 100 is the riskiest file in this repository. Arrow keys move between tiles.")),
          h("div", { style: "display:grid;gap:10px;justify-items:end" }, seg, h("div", { class: "legend" }, "Lower", h("i"), "Higher"))),
        h("button", { type: "button", class: "skip", on: { click: () => tableSection.focus() } }, "Skip the map"),
        mapBox, mapNote),
      fill(tableSection, section("Highest-risk files", tableBox, "Risk is relative: 100 is the riskiest file in this repository. Knowledge is how many people made half of the file's commits.")),
      forecastSection,
      section("Commits per month", h("div", { id: "act", class: "graph", style: "padding:10px 12px" }), "Every commit that was read, including bot commits."));

    const act = view.querySelector("#act");
    const drawAct = () => drawBars(act, ov.activity, "Commits per month");
    drawAct();

    let tree = null;
    const drawMap = () => tree && drawTreemap(mapBox, tree, { repo: ov.repo, open: (p) => { location.hash = fileHref(p); } });
    onResize(() => { drawMap(); drawAct(); });

    async function setScope(val) {
      state.scope = val;
      for (const [v] of SCOPES) document.getElementById("scope-" + v)?.setAttribute("aria-pressed", String(v === val));
      await loadScope();
    }
    async function loadScope() {
      fill(tableBox, loading("Loading…"));
      const [spots, map] = await Promise.allSettled([api(`/hotspots?limit=15&scope=${state.scope}`), api(`/treemap?scope=${state.scope}`)]);
      if (spots.status === "fulfilled") {
        fill(tableBox, spots.value.length
          ? table(["#", "File", "Risk", "Commits", "Often changes with", "Knowledge"],
              spots.value.map((r, i) => [String(i + 1), pathCell(r.path), riskFor(r.kind, r.score), num.format(r.commits), fanoutText(r.fanout), r.bus_factor === 1 ? "one person" : `${r.bus_factor} people`]),
              { numeric: [3, 4], label: "Highest-risk files" })
          : h("p", { class: "muted" }, "No files to rank here."));
      } else fill(tableBox, errorBox(spots.reason));
      if (map.status === "fulfilled") {
        tree = map.value.files;
        if (!tree.length) {
          fill(mapBox, h("p", { class: "muted", style: "padding:16px" }, state.scope === "code" ? "This history has no source or test files. Choose Everything to see all files." : "This history has no files."));
          fill(mapNote);
        } else {
          drawMap();
          fill(mapNote, `Showing the ${plural(tree.length, "file")} that change most.`);
        }
      } else { tree = null; fill(mapBox, errorBox(map.reason)); }
    }
    api("/forecast?limit=8").then((f) => fill(forecastBox, forecastBody(f)), (e) => {
      if (e.status === 402) forecastSection.remove(); else fill(forecastBox, errorBox(e));
    });
    await loadScope();
  },
};

