import { api } from "../core/api.js";
import { enc, fill, h, num, pct, plural } from "../core/dom.js";
import { errorBox, figures, fileLink, loading, meter, pathCell, riskCell, skeleton, table } from "../core/ui.js";
import { personHref } from "../core/state.js";

function report(d) {
  const names = d.people.map((p) => p.name).join(" and ");
  if (d.already_gone.length === d.people.length) {
    return h("div", { class: "callout" },
      h("p", null, `${names} ${d.people.length === 1 ? "has" : "have"} not committed within 180 days of the latest commit, so the history already treats ${d.people.length === 1 ? "them" : "them"} as gone.`),
      h("p", { class: "muted small" }, `Nothing changes if they leave. ${plural(d.already_without_owner, "code file")} already ${d.already_without_owner === 1 ? "has" : "have"} no active owner.`));
  }
  const parts = [
    h("div", { class: "callout" + (d.orphaned ? " warn" : "") },
      h("p", null, d.orphaned
        ? `If ${names} left, ${plural(d.orphaned, "code file")} (${pct(d.orphaned_share)} of ${num.format(d.files_total)}) would have no active owner. Those files carry ${pct(d.risk_share)} of this repository's risk.`
        : `If ${names} left, no code file would lose its last active owner.`),
      d.fragile ? h("p", { class: "muted small" }, `${plural(d.fragile, "more file")} would then depend on a single person.`) : null),
    figures([[num.format(d.files_owned), "files they own"], [num.format(d.orphaned), "left with no owner"], [num.format(d.fragile), "left with one owner"], [num.format(d.already_without_owner), "already without an owner"]]),
  ];
  if (d.modules.length) parts.push(h("section", null, h("h2", { style: "margin-bottom:6px" }, "Where it hurts most"),
    h("ul", { class: "list" }, d.modules.map((m) => h("li", null, h("span", null, m.module), h("span", { class: "muted small" }, `${m.orphaned} of ${plural(m.files, "file")}`), meter(m.share))))));
  if (d.top_orphaned.length) parts.push(h("section", null, h("h2", { style: "margin-bottom:6px" }, "Files that would be left without an owner"),
    table(["File", "Risk", "Their share of its commits"], d.top_orphaned.map((f) => [pathCell(f.path), riskCell(f.risk), pct(f.share)]), { numeric: [2], label: "Files left without an owner" })));
  if (d.handover.length || d.unclaimed) parts.push(h("section", null, h("h2", { style: "margin-bottom:6px" }, "Who could take over"),
    h("p", { class: "muted small", style: "margin-bottom:8px" }, "For each file, the active person with the most commits on it." + (d.unclaimed ? ` ${plural(d.unclaimed, "file")} ${d.unclaimed === 1 ? "has" : "have"} no other active person with any commits on ${d.unclaimed === 1 ? "it" : "them"}.` : "")),
    h("ul", { class: "list" }, d.handover.map((p) => h("li", null, h("a", { href: personHref(p.email) }, p.name),
      h("span", { class: "muted small" }, `${plural(p.count, "file")}, for example `, p.files.slice(0, 2).map((f, i) => [i ? ", " : "", fileLink(f, f.split("/").pop())])))))));
  return h("div", { class: "stack" }, parts);
}

export default {
  id: "leave",
  nav: { label: "If someone leaves", order: 25 },
  async render({ view }) {
    fill(view, skeleton(3));
    const p = await api("/people");
    const opts = (blank) => [blank ? h("option", { value: "" }, "nobody else") : null, ...p.authors.slice(0, 200).map((a) => h("option", { value: a.email }, `${a.name}${a.active ? "" : " (inactive)"}, ${plural(a.commits, "commit")}`))];
    const first = h("select", { id: "lv-a", "aria-label": "Person who leaves" }, opts(false));
    const second = h("select", { id: "lv-b", "aria-label": "Second person who leaves, optional" }, opts(true));
    const firstActive = p.authors.findIndex((a) => a.active);
    first.selectedIndex = Math.max(0, firstActive);
    const out = h("div", { "aria-live": "polite" });
    const go = async () => {
      fill(out, loading("Working it out…"));
      const who = [first.value, second.value].filter(Boolean);
      try { fill(out, report(await api("/leave?" + [...new Set(who)].map((w) => "who=" + enc(w)).join("&")))); } catch (e) { fill(out, errorBox(e)); }
    };
    first.addEventListener("change", go);
    second.addEventListener("change", go);
    fill(view,
      h("section", null,
        h("h1", null, "If someone leaves"),
        h("p", { class: "muted", style: "margin-top:12px;max-width:62ch" }, "Pick a person to see which code would be left with no one who knows it. A file's owners are its top author and anyone with at least 30% of its commits, and only people with a commit in the last 180 days count as being around."),
        h("div", { class: "form-row" }, first, h("span", { class: "muted" }, "and"), second)),
      out);
    go();
  },
};
