import { api } from "../core/api.js";
import { enc, fill, h, num, plural } from "../core/dom.js";
import { R } from "../core/state.js";
import { crumb, figures, fileLink, riskFor, skeleton, table } from "../core/ui.js";

export default {
  id: "person",
  navAs: "people",
  async render({ view, arg: email }) {
    fill(view, skeleton(4));
    const d = await api("/person?email=" + enc(email));
    fill(view,
      crumb(R("/people"), "People"),
      h("section", null,
        h("h1", null, d.name),
        h("p", { class: "muted", style: "margin-top:8px" }, d.email),
        figures([[num.format(d.commits), "commits"], [num.format(d.files), "files touched"], [num.format(d.owned_files), "files they lead"], [d.last, "last commit"]])),
      h("p", { class: "muted small" }, "Files they lead: they made at least half of the commits to the file."),
      h("section", { class: "split" },
        h("div", null, h("h2", { style: "margin-bottom:6px" }, "Most-edited files"),
          table(["File", "Commits", "Risk"], d.top_files.map((f) => [fileLink(f.path), num.format(f.commits), riskFor(f.kind, f.score)]), { numeric: [1], label: "Most-edited files" })),
        h("div", null, h("h2", { style: "margin-bottom:6px" }, "Where they work"),
          h("ul", { class: "list" }, d.modules.map((m) => h("li", null, m.module, h("span", { class: "muted small" }, plural(m.commits, "commit"))))))));
  },
};
