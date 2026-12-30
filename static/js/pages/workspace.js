/* The front page: every repository you have added, and the form to add another. */
import { api, post } from "../core/api.js";
import { s, ago, enc, fill, h, num } from "../core/dom.js";
import { HEAT } from "../charts/heat.js";
import { announce } from "../core/announce.js";

const EXAMPLES = ["pallets/flask", "psf/requests", "expressjs/express"];
const ACTIVE = ["queued", "cloning", "mining"];
const busy = (repos) => repos.some((r) => ACTIVE.includes(r.status));

function addForm(data, onAdded, hero) {
  const input = h("input", { id: "repo-input", type: "text", class: "big-input", autocomplete: "off", spellcheck: "false",
    placeholder: data.allow_local ? "owner/repo, a GitHub link, or a folder path" : "owner/repo or a GitHub link", "aria-describedby": "add-help add-err" });
  const msg = h("p", { id: "add-err", class: "err", role: "alert" });
  const go = h("button", { class: "btn", type: "submit" }, "Analyze");
  const submit = async (value) => {
    msg.textContent = "";
    if (!value.trim()) { msg.textContent = "Enter a repository first."; input.focus(); return; }
    go.disabled = true; go.textContent = "Adding…";
    try { await post("/repos", { source: value.trim() }); input.value = ""; announce("Repository added. Analysis started."); await onAdded(); }
    catch (e) { msg.textContent = e.message; input.focus(); }
    go.disabled = false; go.textContent = "Analyze";
  };
  const form = h("form", { class: "add", on: { submit: (e) => { e.preventDefault(); submit(input.value); } } },
    h("label", { class: "sr", for: "repo-input" }, "GitHub repository"),
    h("div", { class: "form-row" }, input, go), msg,
    h("p", { id: "add-help", class: hero ? "muted small" : "sr" },
      hero ? "Public repositories only. Nothing in your repository is changed." : data.allow_local ? "Paste a GitHub link or a folder on this computer." : "Paste a GitHub link."));
  if (hero) form.append(h("div", { class: "chips" }, h("span", { class: "muted small" }, "Try one:"), EXAMPLES.map((x) => h("button", { type: "button", on: { click: () => submit(x) } }, x))));
  return form;
}

/** A small risk map drawn with the real heat ramp. Decoration only. */
function specimen() {
  const tiles = [[0, 0, 5, 4, 4], [5, 0, 3, 2, 2], [5, 2, 3, 2, 1], [8, 0, 4, 3, 3], [8, 3, 2, 1, 0], [10, 3, 2, 1, 1], [0, 4, 3, 2, 0], [3, 4, 2, 2, 1], [5, 4, 4, 2, 2], [9, 4, 3, 2, 0]];
  const svg = s("svg", { viewBox: "0 0 12 6", class: "specimen", "aria-hidden": "true", focusable: "false" });
  for (const [x, y, w, hh, k] of tiles) svg.append(s("rect", { x: x + 0.05, y: y + 0.05, width: w - 0.1, height: hh - 0.1, fill: HEAT[k], rx: 0.08 }));
  return svg;
}

function repoCard(r, refresh, hardLimit) {
  const active = ACTIVE.includes(r.status);
  const st = r.stats || {};
  const note = h("p", { class: "err", role: "alert" });
  const actions = h("div", { class: "card-actions" });
  let confirming = false;
  const call = async (fn) => { note.textContent = ""; try { await fn(); } catch (e) { note.textContent = e.message; } refresh(); };
  const paint = () => {
    fill(actions,
      r.status === "ready" ? h("a", { class: "btn", href: "#/r/" + enc(r.slug) }, "Open") : null,
      r.slug === "default" ? null : h("button", { class: "btn quiet", type: "button", disabled: active,
        on: { click: () => call(() => api(`/repos/${enc(r.slug)}/refresh`, { method: "POST" })) } }, r.status === "failed" ? "Try again" : "Refresh"),
      r.status === "ready" && st.truncated && st.limit < hardLimit ? h("button", { class: "btn quiet", type: "button",
        title: `Read up to ${num.format(Math.min(hardLimit, st.limit * 4))} commits instead of ${num.format(st.limit)}`,
        on: { click: () => call(() => api(`/repos/${enc(r.slug)}/refresh?deeper=true`, { method: "POST" })) } }, "Older history") : null,
      r.slug === "default" ? null : confirming
        ? h("button", { class: "btn danger", type: "button", on: { click: () => call(() => api(`/repos/${enc(r.slug)}`, { method: "DELETE" })) } }, "Confirm remove")
        : h("button", { class: "btn quiet", type: "button", disabled: active, "aria-label": `Remove ${r.name}`, on: { click: () => { confirming = true; paint(); actions.querySelector(".danger")?.focus(); } } }, "Remove"),
      confirming ? h("button", { class: "btn quiet", type: "button", on: { click: () => { confirming = false; paint(); } } }, "Cancel") : null);
  };
  paint();
  const tag = r.status === "ready" ? ["state", "ready"] : r.status === "failed" ? ["state bad", "failed"] : ["state busy", "working"];
  return h("li", { class: "repo-card", "data-status": r.status },
    h("div", { class: "card-head" },
      r.status === "ready" ? h("h2", null, h("a", { href: "#/r/" + enc(r.slug) }, r.name)) : h("h2", null, r.name),
      h("span", { class: tag[0] }, tag[1])),
    r.status === "ready"
      ? h("p", { class: "muted small" }, st.riskiest ? ["Highest risk score: ", h("span", { class: "path" }, st.riskiest), h("br")] : null, `Analyzed ${ago(r.updated_at)}`)
      : r.status === "failed" ? h("p", { class: "err" }, r.message)
      : h("div", null, h("p", { class: "muted" }, r.message + "…"), h("div", { class: "progress", role: "progressbar", "aria-label": `Analyzing ${r.name}` }, h("i"))),
    r.status === "ready"
      ? h("dl", { class: "mini" }, [[num.format(st.commits || 0), st.truncated ? "latest commits" : "commits"], [num.format(st.files || 0), "files"], [num.format(st.authors || 0), "people"], [String(st.truck_factor ?? "–"), "truck factor"]]
          .map(([n, l]) => h("div", null, h("dd", null, n), h("dt", null, l))))
      : null,
    note, actions);
}

function onboarding(data, refresh) {
  return h("div", null,
    h("section", { class: "hero" },
      h("div", { class: "hero-copy" },
        h("h1", null, "Find the files that will hurt you before they do."),
        h("p", { class: "lede-1" }, "Give RepoLens a repository. It reads the git history and shows which files change the most, what changes with them, and who really knows them."),
        addForm(data, refresh, true)),
      specimen()),
    h("section", { class: "three" },
      h("div", null, h("h2", null, "A risk map"), h("p", { class: "muted" }, "Every file on one page. Size is how often it changes, colour is how risky that is.")),
      h("div", null, h("h2", null, "Who knows what"), h("p", { class: "muted" }, "Ownership, truck factor, and files whose only expert has gone quiet.")),
      h("div", null, h("h2", null, "Reviews that use the history"), h("p", { class: "muted" }, "Paste a diff and get warnings from the past: the test that always changes with this file, and who should review it."))));
}

export default {
  id: "workspace",
  async render({ view, onLeave }) {
    let timer = 0, mode = "", stopped = false;
    onLeave(() => { stopped = true; clearTimeout(timer); });
    const list = h("ul", { class: "cards" });
    const count = h("p", { class: "muted" });
    let data = await api("/repos");

    const draw = (fresh) => {
      data = fresh;
      const next = data.repos.length ? "list" : "empty";
      if (next !== mode) {                                     // onboarding and list are different pages; swap only when that changes
        mode = next;
        fill(view, next === "empty"
          ? onboarding(data, refresh)
          : h("div", null,
              h("section", null,
                h("div", { class: "sec-head" }, h("div", null, h("h1", { style: "font-size:var(--step-3)" }, "Your repositories"), count)),
                addForm(data, refresh, false)),
              h("section", { "aria-label": "Repositories" }, list)));
      }
      if (next === "list") {
        count.textContent = `${data.repos.length} of ${data.max_repos}. Open one to see its risk map, people and history-aware reviews.`;
        fill(list, data.repos.map((r) => repoCard(r, refresh, data.history_limit_max)));
      }
      clearTimeout(timer);
      if (!stopped && busy(data.repos)) timer = setTimeout(() => refresh().catch(() => {}), 1800);
    };
    async function refresh() { if (!stopped) draw(await api("/repos")); }
    draw(data);
  },
};
