import { fill } from "./dom.js";

const tip = document.getElementById("tip");

export function showTip(content, x, y) {
  fill(tip, content);
  tip.classList.add("on");
  moveTip(x, y);
}

export function moveTip(x, y) {
  // Keep the tip inside the viewport instead of letting it run off the right or bottom edge.
  const w = tip.offsetWidth, hgt = tip.offsetHeight;
  tip.style.left = Math.max(8, Math.min(x, window.innerWidth - w - 12)) + "px";
  tip.style.top = (y + hgt + 24 > window.innerHeight ? Math.max(8, y - hgt - 20) : y) + "px";
}

export const hideTip = () => tip.classList.remove("on");

/** Show a tip beside an element, for keyboard focus where there is no pointer. */
export function showTipFor(el, content) {
  const r = el.getBoundingClientRect();
  showTip(content, r.left + Math.min(r.width, 40), r.bottom + 6);
}
