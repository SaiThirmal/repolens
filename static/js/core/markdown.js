import { h } from "./dom.js";

/** `inline code` and **bold** inside a sentence. Returns an array of nodes and strings. */
export function inline(text) {
  return String(text).split(/(\*\*[^*]+\*\*|`[^`]+`)/).map((part) => {
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) return h("code", null, part.slice(1, -1));
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) return h("strong", null, part.slice(2, -2));
    return part;
  });
}

/** The small subset of Markdown the answers use: fenced code, bullets, bold and inline code. Never raw HTML. */
export function markdown(text) {
  const root = h("div", { class: "answer" });
  const lines = String(text).split("\n");
  let list = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.startsWith("```")) {
      const code = [];
      i++;
      while (i < lines.length && !lines[i].startsWith("```")) code.push(lines[i++]);
      root.append(h("pre", null, h("code", null, code.join("\n"))));
      list = null;
    } else if (/^\s*[-*] /.test(line)) {
      if (!list) { list = h("ul", { class: "plain" }); root.append(list); }
      list.append(h("li", null, inline(line.replace(/^\s*[-*] /, ""))));
    } else if (line.trim()) {
      list = null;
      root.append(h("p", null, inline(line)));
    } else list = null;
  }
  return root;
}
