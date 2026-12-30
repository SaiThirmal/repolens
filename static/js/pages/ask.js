import { api, post } from "../core/api.js";
import { announce } from "../core/announce.js";
import { fill, h, memory } from "../core/dom.js";
import { markdown } from "../core/markdown.js";
import { fileHref, state } from "../core/state.js";
import { errorBox, loading } from "../core/ui.js";

const sourceItem = (s) => h("li", null,
  h("a", { href: fileHref(s.path) }, s.path),
  h("span", { class: "muted small" }, [s.title && !/\s/.test(s.title) ? ` ${s.title}` : "", ` lines ${s.start}-${s.end}`].join("")),
  s.why ? h("span", { class: "muted small why" }, s.why) : null);

function statusLine(r) {
  const text = r.llm_used
    ? (r.grounded ? "Written by a model from the code below. Every reference was checked." : "Written by a model. Some references could not be verified and were removed.")
    : "Built from the code and its git history, without a model.";
  return h("p", { class: "muted small qa-status" }, text);
}

export default {
  id: "ask",
  nav: { label: "Ask", order: 60 },
  async render({ view }) {
    const draftKey = "ask:" + state.repo;
    const input = h("input", { type: "text", id: "ask", style: "flex:1;min-width:260px", "aria-label": "Question about the code", placeholder: "What does this project do?", value: memory.get(draftKey) });
    const thread = h("div", { class: "qa-thread", "aria-live": "polite" });
    const go = h("button", { class: "btn", type: "button" }, "Ask");

    const run = async (q) => {
      q = (q ?? input.value).trim();
      if (q.length < 3) { fill(thread, h("p", { class: "err", role: "alert" }, "Ask a question of at least three characters.")); return; }
      input.value = ""; memory.set(draftKey, ""); go.disabled = true;
      const body = h("div", null, loading("Reading the code…"));
      const entry = h("article", { class: "qa" }, h("h2", { class: "qa-q" }, q), body);
      if (thread.firstChild?.tagName === "P") thread.replaceChildren();
      thread.append(entry);
      entry.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
      try {
        const r = await post("/ask", { question: q });
        fill(body,
          markdown(r.answer),
          r.sources.length ? h("details", { class: "qa-sources", open: r.sources.length <= 5 }, h("summary", null, `Where this came from (${r.sources.length})`), h("ul", { class: "list" }, r.sources.map(sourceItem))) : null,
          statusLine(r),
          r.followups.length ? h("div", { class: "chips" }, h("span", { class: "muted small" }, "Ask next:"), r.followups.map((f) => h("button", { type: "button", on: { click: () => run(f) } }, f))) : null);
        announce("Answer ready");
      } catch (e) { fill(body, errorBox(e)); } finally { go.disabled = false; input.focus(); }
    };
    go.addEventListener("click", () => run());
    input.addEventListener("input", () => memory.set(draftKey, input.value));
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") run(); });

    const starters = await api("/ask/starters").then((d) => d.questions).catch(() => []);
    fill(view, h("section", null,
      h("h1", null, "Ask about this code"),
      h("p", { class: "muted", style: "margin-top:12px" }, "Ask about what the project does, how a part of it works, who knows it, or where the risk is. Answers point to the files and lines they come from."),
      h("div", { class: "form-row" }, input, go),
      starters.length ? h("div", { class: "chips" }, starters.map((q) => h("button", { type: "button", on: { click: () => run(q) } }, q))) : null,
      thread));
    input.focus();
  },
};
