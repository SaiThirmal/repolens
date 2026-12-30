import { api } from "../core/api.js";
import { fill, h, num } from "../core/dom.js";
import { personLink, pathCell, skeleton, table, when } from "../core/ui.js";

const PAGE = 50;

function contributors(p) {
  let shown = PAGE;
  const body = h("div");
  const paint = () => {
    const rows = p.authors.slice(0, shown).map((a) => [
      personLink(a.email, a.name), num.format(a.commits), num.format(a.files), a.first, a.last,
      h("span", { class: "state" }, a.active ? "active" : "inactive")]);
    const more = shown < p.authors.length
      ? h("button", { class: "btn quiet", type: "button", style: "margin-top:12px", on: { click: () => { shown += PAGE; paint(); } } },
          `Show ${Math.min(PAGE, p.authors.length - shown)} more`)
      : null;
    fill(body,
      table(["Person", "Commits", "Files touched", "First commit", "Last commit", "Status"], rows, { numeric: [1, 2], label: "Contributors" }),
      h("p", { class: "muted small", style: "margin-top:10px" }, `Showing ${num.format(Math.min(shown, p.authors.length))} of ${num.format(p.total_authors)} people, most commits first.`),
      more);
  };
  paint();
  return h("section", null,
    h("h2", { style: "margin-bottom:6px" }, "Contributors"),
    h("p", { class: "muted small", style: "margin-bottom:10px" }, "Active means a commit within 180 days of the repository's latest commit. Bots are not listed. One person who commits under several addresses is counted once when the name is the same."),
    body);
}

export default {
  id: "people",
  nav: { label: "People", order: 20 },
  async render({ view }) {
    fill(view, skeleton(5));
    const p = await api("/people");
    const names = p.truck.critical_authors.map((a) => a.name);
    const lead = names.length < 2 ? names[0] : names.slice(0, -1).join(", ") + " and " + names[names.length - 1];
    fill(view,
      h("section", null,
        h("h1", null, "People and ownership"),
        p.truck.truck_factor
          ? h("div", { class: "callout warn", style: "margin-top:18px" },
              h("p", null, `Truck factor ${p.truck.truck_factor}: if ${lead} left, most files would have no one who made a large share of their commits.`),
              h("p", { class: "muted small" }, "Truck factor is the fewest people whose departure would leave more than half of the files without an owner. A file's owners are its top author and anyone with at least 30% of its commits."))
          : null),
      h("section", null,
        h("div", { class: "sec-head" }, h("div", null, h("h2", null, "Files that depend on one person"),
          h("p", { class: "muted small" }, "One person made at least 80% of the commits to each code file here (files with four or more commits). Owner inactive means that person made no commit in the 180 days before the repository's latest commit. Those files come first."))),
        p.succession.length
          ? table(["File", "Owner", "Owner last active", "Status"], p.succession.map((r) => [
              pathCell(r.path), personLink(r.top_author, r.top_author_name), when(r.owner_last_active),
              h("span", { class: r.orphaned ? "state bad" : "state" }, r.orphaned ? "owner inactive" : "owner active")]), { label: "Files that depend on one person" })
          : h("p", { class: "muted" }, "No file depends on a single person.")),
      contributors(p));
  },
};
