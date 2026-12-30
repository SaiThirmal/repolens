/* One colour ramp, reserved for risk. The same values work on light and dark backgrounds. */
export const HEAT = ["#f1e7b8", "#ebbe5b", "#de7f34", "#bc3a2e", "#6f1626"];
export const heat = d3.scaleLinear().domain([0, 25, 50, 75, 100]).range(HEAT).interpolate(d3.interpolateLab).clamp(true);

const lum = (c) => {
  const { r, g, b } = d3.rgb(c);
  const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
};
const contrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };

/** Text colour for a tile: whichever of the two inks reads better on that background. */
export const inkOn = (bg) => (contrast(bg, "#13242c") >= contrast(bg, "#f7f9f8") ? "#13242c" : "#f7f9f8");
