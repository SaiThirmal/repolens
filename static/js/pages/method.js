/* How every number in the app is produced. Static text, kept next to the code that computes it. */
import { api } from "../core/api.js";
import { fill, h } from "../core/dom.js";

const ITEMS = [
  ["What is read",
    "The most recent commits of the repository (3,000 by default), without merge commits, following renames. The overview says when the limit cut the history short. Commits by bots, and commits that changed more than 20 files, still count in the totals and the monthly chart, but are left out of churn, ownership and coupling, so one formatter run does not link every file to every other."],
  ["Risk score",
    "Recent churn × (1 + ln(1 + the number of files that often change with it)) × (1 + 1 ÷ the number of people behind half its commits). Churn counts each commit less as it ages: a commit loses half its weight every 180 days. The result is scaled so the riskiest code file in the repository scores 100. The score compares files inside one repository. It is not comparable between repositories and it is not a probability of a bug."],
  ["Changes together",
    "Two files are linked when they appear in the same commits. Strength is shared commits divided by the average number of commits of the two files. The percentage beside a file elsewhere in the app is shared commits divided by that file's own commits. Lists and graphs show links with at least 3 shared commits and a strength of at least 10%. A file counts as often changing with another, for the risk score, when the strength is at least 30%."],
  ["Blast radius",
    "Follows those links up to two steps. The value on a file is the product of the link strengths along the way, so it shrinks at every step. Read it as how strongly two files are tied together by history, not as the chance something breaks."],
  ["Knowledge and owners",
    "Counted in commits, not lines. The number of people behind a file is how many it takes, starting with the most active, to reach more than half of its commits. A file's owners are its top author and anyone with at least 30% of its commits. People are told apart by commit email address, after applying a .mailmap file if the repository has one. The same full name under different addresses is counted as one person."],
  ["Truck factor",
    "The fewest people whose departure would leave more than half of the files with no owner, found by removing the person who owns the most files, again and again. Files are all files with history, including documentation and configuration."],
  ["Active and inactive",
    "A person is active if they made a commit within 180 days of the repository's latest commit. That is measured from the latest commit, not from today, and the overview warns when the repository has been quiet longer than that."],
  ["Reviews and answers",
    "Security findings come from fixed patterns, never from a model. Missing co-changes, hotspots and suggested reviewers come from the history above. Answers are built from code that was retrieved by keyword search, with documentation and tests weighted differently depending on the question. When a model is configured it writes the prose from the same material, and any file reference it was not given is removed."],
  ["Bug-fix forecast",
    "The question is narrow: will a commit whose message reads as a bug fix touch this file in the next 90 days? A commit counts as a fix when its subject says fix, bug, hotfix, regression, crash, revert and similar, and is not about docs, typos, chores or releases. The model is a logistic regression over seventeen facts read from git: recent and past commits, past bug fixes, how many people know the file, its size, how long since it changed, and how many other files change with it. It was trained on the history of other open-source repositories and is then nudged, lightly, by this repository's own history. Every training row is a snapshot: facts come from before a date and the label from the 90 days after it, so nothing leaks from the future."],
  ["Is the forecast any good?",
    "The overview tests it on this repository's own past: trained on the earlier 60% of the history, scored on the later part. It reports how often a file that later needed a fix was ranked above one that did not (50% is a coin flip) and compares that with counting recent commits. If it does not clearly win, the forecast is hidden. It predicts where fixes land, not where bugs are. Commit messages are a noisy label, a repository with few fixes cannot be tested, and the weights were fitted on repositories that include some you may open here, so a score on those is not an independent test."],
  ["Before you edit",
    "A deterministic check, no model involved. Get a review first: a file is among the repository's most fragile (risk of at least 80, or in the top 5% of the forecast and either owned by one person or fixed in the last 60 days), or two or more files that change with yours at least 60% of the time are missing from your list. Take care: a hotspot (risk 50 or more), a bug fix in the last 60 days, a forecast in the top 15%, one owner, or one file that usually changes with yours. Otherwise, go ahead."],
  ["If someone leaves",
    "Uses the same owners as the truck factor. A file would be left with no owner when someone who is active now owns it and no other active person does after they go. The share of risk is the risk scores of those files added up, divided by the total for all code files. The person to take over is the active person with the most commits on that file."],
  ["Over time and file stories",
    "Each point on the Over time page is a quarter, computed only from commits up to that date with the same rules as the rest of the app: owners, truck factor, and who is active (a commit in the 180 days before that date). The replay lists the code files with the most commits in those 180 days. That is a count of commits, not the risk score. A file's story picks moments from its own commits: the first, the two largest changes (40 or more lines), the clearest changes of main author by calendar year, the year with the most bug fixes, and any gap of more than a year. It is a summary, not the full log."],
  ["What this cannot see",
    "History shows what changed together, not what depends on what. It cannot see dynamic calls, work that was squashed into one commit, code that moved between repositories, or what people know from outside git. Treat every number as a place to look, not as a verdict."],
];

export default {
  id: "method",
  nav: { label: "Method", order: 70 },
  async render({ view }) {
    let evidence = null;
    try {
      const f = await api("/forecast?limit=1");
      const p = f.pretrained;
      if (p?.repos_tested) evidence = h("p", { class: "muted", style: "margin-top:16px;max-width:66ch" },
        `Measured the same way, on ${p.repos_tested} repositories the model had never seen: it beat counting recent commits on ${p.repos_beaten} of them, with an average score of ${Math.round(p.mean_auc * 100)}% against ${Math.round(p.mean_baseline_auc * 100)}%. The top tenth of its ranking held ${p.mean_top10_lift} times the average share of later bug fixes, against ${p.mean_baseline_top10_lift} for counting recent commits. Trained ${p.trained} on ${p.repos.length} repositories.`);
    } catch { /* the forecast may be switched off or unavailable; the definitions still stand */ }
    fill(view,
      h("section", null,
        h("h1", null, "How the numbers are made"),
        h("p", { class: "muted", style: "margin-top:12px;max-width:62ch" }, "Everything here is computed from the git history and the files at the latest commit. This page lists exactly how, so you can judge what each figure can and cannot tell you.")),
      h("section", { class: "method" }, ITEMS.map(([title, text]) => h("div", { class: "method-item" }, h("h2", null, title), h("p", null, text)))),
      evidence);
  },
};
