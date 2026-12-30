import { enc } from "./dom.js";
import { state } from "./state.js";

export class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

/** Paths starting with /repos talk to the workspace; everything else belongs to the current repository. */
export async function api(path, opts) {
  const url = path.startsWith("/repos") ? "/api" + path : "/api/r/" + enc(state.repo) + path;
  let res;
  try { res = await fetch(url, opts); } catch { throw new ApiError("Could not reach the server.", 0); }
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const d = (await res.json()).detail;
      msg = typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg).join("; ") : msg;
    } catch { /* keep the status text */ }
    throw new ApiError(msg, res.status);
  }
  return res.status === 204 ? null : res.json();
}

export const post = (path, body) => api(path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body ?? {}) });
