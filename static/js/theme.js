/* Light and dark. The choice is remembered per browser; with no choice the system setting applies. */
const root = document.documentElement;
const KEY = "repolens-theme";

const current = () => root.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");

export function initTheme(button, onChange) {
  try { const saved = localStorage.getItem(KEY); if (saved === "light" || saved === "dark") root.dataset.theme = saved; } catch { /* storage blocked */ }
  const label = () => { button.textContent = current() === "dark" ? "Light" : "Dark"; };
  label();
  button.addEventListener("click", () => {
    root.dataset.theme = current() === "dark" ? "light" : "dark";
    try { localStorage.setItem(KEY, root.dataset.theme); } catch { /* ignore */ }
    label();
    onChange();                         // charts redraw from their own resize hooks; pages are not reloaded
  });
}
