/* The page registry. To add a page: create a module in this folder that default-exports
   { id, nav?, navAs?, render(ctx) } and list it here. The router, nav bar and highlighting follow.

   id       the route segment: #/r/<repo>/<id>/<argument>. "" is the repository home.
   nav      { label, order } to show the page in the section nav. Leave it out for pages reached by link.
   navAs    which nav entry stays highlighted while this page is open (a file page belongs under Overview).
   render   async ({ view, arg, onResize, onLeave }) fills `view`. Throw to show the error page. */
import overview from "./overview.js";
import file from "./file.js";
import people from "./people.js";
import person from "./person.js";
import modules from "./modules.js";
import connect from "./connect.js";
import review from "./review.js";
import ask from "./ask.js";
import method from "./method.js";
import preflight from "./preflight.js";
import succession from "./succession.js";
import timeline from "./timeline.js";
import workspace from "./workspace.js";

export const repoPages = [overview, file, people, person, modules, connect, review, ask, method, preflight, succession, timeline];
export { workspace };
