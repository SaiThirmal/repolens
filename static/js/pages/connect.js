import { api } from "../core/api.js";
import { base, enc, fill, h, plural } from "../core/dom.js";
import { errorBox, fileLink, loading, personLink, skeleton } from "../core/ui.js";

export default {
  id: "connect",
  nav: { label: "Connections", order: 40 },
  async render({ view }) {
    fill(view, skeleton(2));
    const p = await api("/people");
    const options = () => p.authors.map((a) => h("option", { value: a.email }, `${a.name} (${a.commits})`));
    const a = h("select", { id: "ca", "aria-label": "First person" }, options());
    const b = h("select", { id: "cb", "aria-label": "Second person" }, options());
    if (p.authors.length > 1) b.selectedIndex = Math.min(p.authors.length - 1, 4);
    const out = h("div", { "aria-live": "polite" });
    const go = async () => {
      fill(out, loading("Tracing…"));
      try {
        const r = await api(`/collab?a=${enc(a.value)}&b=${enc(b.value)}`);
        if (!r.found) { fill(out, h("p", null, "These two people are not linked through any file in the mined history.")); return; }
        const chain = h("div", { class: "chain" });
        r.path.forEach((person, i) => {
          chain.append(h("div", { class: "person" }, personLink(person.email, person.name)));
          const link = r.links[i];
          if (link) chain.append(h("div", { class: "link" }, `Both changed ${plural(link.shared_count, "file")}, for example `, link.files.slice(0, 2).map((f, j) => [j ? ", " : "", fileLink(f, base(f))])));
        });
        fill(out, r.path.length === 1 ? h("p", null, "That is the same person.") : h("p", { class: "muted" }, `${plural(r.path.length - 1, "step")} apart.`), chain);
      } catch (e) { fill(out, errorBox(e)); }
    };
    fill(view, h("section", null,
      h("h1", null, "How two people connect"),
      h("p", { class: "muted", style: "margin-top:12px" }, "The shortest chain of colleagues linked by files they have both changed. Useful for finding who to ask, or who can introduce you."),
      h("div", { class: "form-row" }, a, h("span", { class: "muted" }, "to"), b, h("button", { class: "btn", type: "button", on: { click: go } }, "Find the connection")),
      out));
    if (p.authors.length > 1) go();
  },
};
