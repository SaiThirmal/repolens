import { api, post } from "../core/api.js";
import { base, fill, h, memory, num, pct, plural } from "../core/dom.js";
import { inline } from "../core/markdown.js";
import { errorBox, fileLink, loading, meter, personLink, riskCell, table } from "../core/ui.js";
import { state } from "../core/state.js";

const EXAMPLE = ['+    api_key = "example-not-a-real-key"', "+    result = eval(user_input)", "+    # TODO: validate before merging"];
const MAX_DIFF_BYTES = 2_000_000;

function block(title, body, note) {
  return h("section", { style: "margin-top:32px" }, h("h2", { style: "margin-bottom:8px" }, title), note ? h("p", { class: "muted small", style: "margin-bottom:8px" }, note) : null, body);
}

function result(r) {
  const sig = r.signals || {};
  const parts = [
    h("section", null,
      h("p", { class: "verdict" }, `Risk is ${r.risk_level}: ${r.risk_score} of 100`),
      h("p", { style: "margin-top:10px" }, inline(r.summary)),
      h("p", { class: "muted small" }, `${plural(r.files, "file")}, ${num.format(r.additions)} added, ${num.format(r.deletions)} removed`)),
  ];
  if (r.findings.length) parts.push(block("Security and hygiene", table(["Severity", "Where", "What is wrong and how to fix it"],
    r.findings.map((f) => [h("span", { class: "sev " + f.severity }, f.severity), h("code", null, `${f.path}:${f.line}`), `${f.message} ${f.suggestion}`]))));
  const pf = r.preflight;
  const likely = (pf?.files || []).filter((f) => (f.fix_probability_90d || 0) >= 0.15).sort((a, b) => b.fix_probability_90d - a.fix_probability_90d).slice(0, 5);
  if (pf && (pf.verdict !== "proceed" || likely.length)) parts.push(block("Before merging",
    h("div", null,
      h("p", { class: "verdict " + pf.verdict.replace("_", "-"), style: "font-size:var(--step-2)" }, { proceed: "Go ahead", caution: "Take care", review_first: "Get a review first" }[pf.verdict]),
      h("p", { style: "margin-top:8px" }, inline(pf.summary)),
      likely.length ? h("ul", { class: "list", style: "margin-top:12px" }, likely.map((f) => h("li", null, fileLink(f.path),
        h("span", { class: "muted small" }, `${pct(f.fix_probability_90d)} chance of a bug fix in 90 days, riskier than ${f.riskier_than_pct_of_files}% of files`), meter(f.fix_probability_90d)))) : null),
    "Forecast: the chance that a bug-fix commit touches the file in the next 90 days."));
  if (sig.missing_cochange?.length) parts.push(block("Usually changes together, but not in this diff", h("ul", { class: "list" },
    sig.missing_cochange.map((m) => h("li", null, fileLink(m.path), h("span", { class: "muted small" }, `${plural(m.shared, "shared commit")}, ${pct(m.of_file)} of ${base(m.because_of)}'s commits`), meter(m.of_file))))));
  if (sig.hotspots_touched?.length) parts.push(block("Hotspots touched", table(["File", "Risk", "Commits"],
    sig.hotspots_touched.map((x) => [fileLink(x.path), riskCell(x.score), num.format(x.commits)]), { numeric: [2] }), "Risk is relative: 100 is the riskiest file in this repository."));
  if (sig.suggested_reviewers?.length) parts.push(block("Who should review", h("ul", { class: "list" },
    sig.suggested_reviewers.map((x) => h("li", null, personLink(x.email, x.name), h("span", { class: "muted small" }, "knows " + x.files.map(base).join(", ")))))));
  if (sig.single_owner?.length) parts.push(block("Files with one owner", h("ul", { class: "list" },
    sig.single_owner.map((x) => h("li", null, fileLink(x.path), h("span", { class: "muted small" }, `${x.owner} made ${pct(x.share)} of its commits`))))));
  if (r.blast_radius.length) parts.push(block("Code that depends on what changed", h("ul", { class: "list" },
    r.blast_radius.map((b) => h("li", null, h("span", null, h("code", null, b.symbol), " is used in ", b.references.map((x, i) => [i ? ", " : "", h("code", null, `${x.path}:${x.line}`)])))))));
  if (r.untested.length) parts.push(block("No tests changed", h("ul", { class: "list" }, r.untested.map((p) => h("li", null, h("code", null, p))))));
  if (!r.findings.length && !sig.missing_cochange?.length && !sig.hotspots_touched?.length) parts.push(h("p", { class: "muted", style: "margin-top:24px" }, "Nothing notable found."));
  return h("div", null, parts);
}

export default {
  id: "review",
  nav: { label: "Review", order: 50 },
  async render({ view }) {
    const draftKey = "diff:" + state.repo;
    const ta = h("textarea", { id: "diff", rows: 10, "aria-label": "Unified diff", spellcheck: "false",
      placeholder: "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -10,3 +10,5 @@\n…" });
    ta.value = memory.get(draftKey);
    ta.addEventListener("input", () => memory.set(draftKey, ta.value));
    const out = h("div", { style: "margin-top:28px", "aria-live": "polite" });

    const readFile = async (file) => {
      if (!file) return;
      if (file.size > MAX_DIFF_BYTES) { fill(out, h("p", { class: "err", role: "alert" }, `${file.name} is larger than 2 MB. Paste only the part you want reviewed.`)); return; }
      ta.value = await file.text(); memory.set(draftKey, ta.value);
    };
    ta.addEventListener("dragover", (e) => { e.preventDefault(); ta.classList.add("drop"); });
    ta.addEventListener("dragleave", () => ta.classList.remove("drop"));
    ta.addEventListener("drop", (e) => { e.preventDefault(); ta.classList.remove("drop"); readFile(e.dataTransfer.files[0]); });

    const go = h("button", { class: "btn", type: "button" }, "Review diff");
    go.addEventListener("click", async () => {
      if (!ta.value.trim()) { fill(out, h("p", { class: "err", role: "alert" }, "Paste a diff first, or try the example.")); return; }
      go.disabled = true; fill(out, loading("Reviewing…"));
      try { fill(out, result(await post("/review", { diff: ta.value }))); }
      catch (e) { fill(out, errorBox(e)); }
      finally { go.disabled = false; }
    });
    const example = h("button", { class: "btn quiet", type: "button", on: { click: async () => {
      const first = async (scope) => (await api(`/hotspots?limit=1&scope=${scope}`).catch(() => []))[0];
      const top = (await first("code")) || (await first("all"));   // a repository of only docs or config still gets an example
      if (!top) { fill(out, h("p", { class: "err", role: "alert" }, "This repository has no files to build an example from.")); return; }
      fill(out);
      ta.value = `diff --git a/${top.path} b/${top.path}\n--- a/${top.path}\n+++ b/${top.path}\n@@ -1,3 +1,6 @@\n context line\n${EXAMPLE.join("\n")}\n context line\n`;
      memory.set(draftKey, ta.value);
    } } }, "Try an example");
    const pick = h("input", { type: "file", id: "diff-file", class: "sr", accept: ".diff,.patch,.txt", tabindex: "-1", "aria-label": "Diff file", on: { change: (e) => readFile(e.target.files[0]) } });

    fill(view, h("section", null,
      h("h1", null, "Review a diff"),
      h("p", { class: "muted", style: "margin-top:12px" }, "Paste git diff output, or drop a .diff file on the box. RepoLens checks it against security rules and against this repository's history: what usually changes with these files, who knows them, and where past changes went wrong."),
      h("div", { style: "margin-top:18px" }, ta),
      h("div", { class: "form-row" }, go, example, h("button", { class: "btn quiet", type: "button", on: { click: () => pick.click() } }, "Open a .diff file"), pick),
      out));
  },
};
