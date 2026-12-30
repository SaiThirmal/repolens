import { enc } from "./dom.js";

/** What the person is looking at right now. Pages read it; only the router and a few controls write it. */
export const state = { repo: "", scope: "code" };

/** Build a link inside the current repository: R("/people") -> "#/r/<slug>/people". */
export const R = (path = "") => "#/r/" + enc(state.repo) + path;
export const fileHref = (p) => R("/file/" + enc(p));
export const personHref = (e) => R("/person/" + enc(e));
