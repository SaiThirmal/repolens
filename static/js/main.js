import { repoPages, workspace } from "./pages/index.js";
import { createRouter } from "./router.js";
import { initSearch } from "./search.js";
import { initTheme } from "./theme.js";

const $ = (id) => document.getElementById(id);

const router = createRouter({ view: $("view"), nav: $("nav"), switcher: $("switch"), pages: repoPages, workspace });
const search = initSearch($("q"), $("suggest"));
initTheme($("theme"), router.relayout);

// Keyboard shortcuts. They never fire while typing in a field.
const dialog = $("shortcuts");
const typing = (el) => el && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName));
document.addEventListener("keydown", (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey || typing(document.activeElement)) return;
  if (e.key === "/" && document.body.classList.contains("in-repo")) { e.preventDefault(); search.focus(); }
  else if (e.key === "?") { e.preventDefault(); if (typeof dialog.showModal === "function" && !dialog.open) dialog.showModal(); }
});
$("shortcuts-close").addEventListener("click", () => dialog.close());
$("shortcuts-open").addEventListener("click", () => dialog.showModal());

router.start();
