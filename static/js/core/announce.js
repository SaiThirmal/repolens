/* A polite live region for things a screen reader should hear: page changes, errors, results. */
const region = document.getElementById("status");

export function announce(text) {
  if (!region) return;
  region.textContent = "";
  setTimeout(() => { region.textContent = text; }, 40);   // a changed node is announced; an identical one is not
}
