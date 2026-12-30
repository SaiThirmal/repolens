import { api, post } from "../core/api.js";
import { base, fill, h, memory, pct, plural } from "../core/dom.js";
import { inline } from "../core/markdown.js";
import { errorBox, fileLink, loading, meter, personLink, riskCell, skeleton, table } from "../core/ui.js";

const LABEL = { proceed: "Go ahead", caution: "Take care", review_first: "Get a review first" };

function fileRow(f) {
  if (!f.known) return [h("code", null, f.path), h("span", { class: "muted" }, "No history: a new file, or outside the commits that were read."), "", ""];
  const fix = f.fix_probability_90d === undefined ? h("span", { class: "muted" }, "not forecast")
    : h("span", { title: f.why?.join("; ") || "", style: "display:inline-block;min-width:150px" }, `${pct(f.fix_probability_90d)}`, h("span", { class: "muted small" }, ` riskier than ${f.riskier_than_pct_of_files}% of files`));
  const fixes = f.recent_fixes?.length
    ? h("span", { class: "small", style: "display:inline-block;min-width:240px" }, `${f.recent_fixes[0].subject} `, h("span", { class: "muted" }, `(${f.recent_fixes[0].commit}, ${f.recent_fixes[0].days_ago <= 1 ? "latest commits" : f.recent_fixes[0].days_ago + " days ago"})`))
    : h("span", { class: "muted" }, "none found");
  return [fileLink(f.path), riskCell(f.risk), fix, fixes];
}

function report(r) {
  const parts = [
    h("section", null,
      h("p", { class: "verdict " + r.verdict.replace("_", "-") }, LABEL[r.verdict]),
      h("p", { style: "margin-top:10px;max-width:62ch" }, inline(r.summary)),
      r.reasons.length > 1 ? h("ul", { class: "notes" }, r.reasons.slice(1).map((x) => h("li", null, inline(x)))) : null),
    h("section", null, h("h2", { style: "margin-bottom:8px" }, "The files you named"),
      table(["File", "Risk", "Chance of a bug fix in 90 days", "Latest bug fix"], r.files.map(fileRow), { label: "Files checked" }),
      r.model.note ? h("p", { class: "muted small", style: "margin-top:8px" }, r.model.note) : null),
  ];
  if (r.also_check.length) parts.push(h("section", null,
    h("h2", { style: "margin-bottom:6px" }, "Also look at"),
    h("p", { class: "muted small", style: "margin-bottom:8px" }, "These are not in your list, but changed in the same commits before."),
    h("ul", { class: "list" }, r.also_check.map((c) => h("li", null, fileLink(c.path),
      h("span", { class: "muted small" }, `with ${base(c.because_of)} in ${plural(c.commits_together, "commit")}, ${pct(c.share_of_its_commits)} of its own`), meter(c.share_of_its_commits))))));
  if (r.ask.length) parts.push(h("section", null, h("h2", { style: "margin-bottom:6px" }, "Who to ask"),
    h("ul", { class: "list" }, r.ask.map((a) => h("li", null, a.name, h("span", { class: "muted small" }, "history on " + a.files.map(base).join(", ")))))));
  if (r.next_steps.length) parts.push(h("section", null, h("h2", { style: "margin-bottom:6px" }, "Before you start"),
    h("ul", { class: "plain" }, r.next_steps.map((x) => h("li", null, inline(x))))));
  return h("div", { class: "stack" }, parts);
}

export default {
  id: "preflight",
  nav: { label: "Before you edit", order: 15 },
  async render({ view }) {
    const input = h("textarea", { id: "pf-paths", rows: "5", spellcheck: "false", "aria-label": "File paths, one per line", placeholder: "src/app.py\nsrc/helpers.py" });
    const out = h("div", { "aria-live": "polite" });
    input.value = memory.get("preflight");
    const run = async () => {
      const paths = input.value.split(/[\n,]+/).map((x) => x.trim()).filter(Boolean);
      if (!paths.length) { fill(out, h("p", { class: "err", role: "alert" }, "Name at least one file, one per line.")); return; }
      memory.set("preflight", input.value);
      fill(out, loading("Checking the history…"));
      try { fill(out, report(await post("/preflight", { paths }))); } catch (e) { fill(out, errorBox(e)); }
    };
    const example = async () => {
      try {
        const top = await api("/hotspots?limit=2&scope=code");
        if (!top.length) { fill(out, h("p", { class: "err", role: "alert" }, "This repository has no code files to try this on.")); return; }
        input.value = top.map((t) => t.path).join("\n");
        run();
      } catch (e) { fill(out, errorBox(e)); }
    };
    fill(view,
      h("section", null,
        h("h1", null, "Before you edit"),
        h("p", { class: "muted", style: "margin-top:12px;max-width:62ch" }, "List the files you or an AI coding agent plan to change. You get a verdict and the reasons: what changed with them before, where bug fixes have landed, and who knows them. All of it comes from this repository's git history."),
        h("div", { class: "stack", style: "margin-top:16px" }, input,
          h("div", { class: "form-row", style: "margin:0" },
            h("button", { class: "btn", type: "button", on: { click: run } }, "Check these files"),
            h("button", { class: "btn quiet", type: "button", on: { click: example } }, "Use the two riskiest files")))),
      h("div", { style: "margin-top:28px" }, out),
      h("section", { style: "margin-top:40px" },
        h("details", { class: "agent" },
          h("summary", null, "Make your AI coding agent do this automatically"),
          h("p", { class: "muted small", style: "margin:10px 0 6px" }, "RepoLens speaks the Model Context Protocol. Once connected, the agent calls the preflight tool before it edits a file. For Claude Code:"),
          h("pre", null, h("code", null, "claude mcp add repolens -- repolens mcp --db .repolens/history.db --repo .")),
          h("p", { class: "muted small" }, "Commit subjects and names in the answer are quoted from git, so they are shortened and stripped of control characters before an agent reads them."))));
    if (input.value.trim()) run();
  },
};
