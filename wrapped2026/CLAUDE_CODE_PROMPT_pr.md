# Prompt for Claude Code: open the AF Wrapped pull request

Paste the block below into a Claude Code session in the `af-portal` checkout, on
branch `wip/wrapped2026`.

---

Open a draft pull request for AF Wrapped 2026 from `wip/wrapped2026` into `main`
on `maniaclab/af-portal`. The branch already has 11 commits from the
data-extraction work. On top of them there are uncommitted changes written in a
separate session (the page, the build changes, the hardware and location
tables). Read `wrapped2026/DESIGN.md` first; it describes everything.

Do not push to `main`, do not merge, and do not deploy. Stop and ask me if a
step below fails in a way you can't fix without changing behaviour.

## 1. Check what is there

`git status` should show, uncommitted:

- modified: `portal/views.py`, `portal/templates/base.html`,
  `wrapped2026/DESIGN.md`, `wrapped2026/scripts/build_wrapped.py`,
  `wrapped2026/scripts/fetch_es.py`, `wrapped2026/scripts/fetch_graphite.py`
- new: `portal/wrapped.py`, `portal/templates/wrapped2026.html`,
  `portal/templates/wrapped_stage.html`, `portal/static/css/wrapped.css`,
  `portal/static/js/wrapped.js`, `tests/test_wrapped.py`,
  `wrapped2026/scripts/preview_page.py`, `wrapped2026/node_hardware.json`,
  `wrapped2026/institution_geo.json`, `wrapped2026/CLAUDE_CODE_PROMPT_gpu.md`,
  `wrapped2026/CLAUDE_CODE_PROMPT_pr.md`

If anything else is modified, tell me before committing it.

**Never commit** `wrapped2026/raw/`, `wrapped2026/data/`, any
`wrapped_preview*.html` or `preview_*.html`, or the `Claude outputs/` directory.
They hold per-user usage data. Confirm with `git check-ignore -v` that `raw/`
and `data/` are ignored, add `Claude outputs/` to the top-level `.gitignore`,
and before every commit run `git diff --cached --stat` and check that no path
under those directories and no file over ~200 kB is staged. Also grep the staged
diff for real unix names from `wrapped2026/raw/users.json` appearing in tracked
files (docs and tests should only use made-up names such as `sam`); list any
hits for me instead of committing them.

## 2. Make it pass the repo's checks

- Run the tests: `pixi run pytest` (or however this repo runs them). All of
  `tests/test_wrapped.py` (18 tests) and the existing tests must pass. They have
  only been run outside this checkout so far.
- Run `ruff check` and `ruff format` with the repo's configuration on the new
  and changed Python files, and prettier/whatever the pre-commit config applies
  to the HTML, CSS and JS. `portal/wrapped.py` and
  `wrapped2026/scripts/build_wrapped.py` have many long lines; reformat, and
  where a rule still fails fix the code (don't blanket-`noqa`). Formatting must
  not change behaviour: rerun the tests afterwards.
- The pre-commit hook was never installed in this repo and one Node-based hook
  fails to install. Run the hooks that do work by hand and say which you could
  not run.
- Rebuild and compare, to prove the reformat changed nothing:
  `python wrapped2026/scripts/build_wrapped.py` before and after formatting
  should produce the same `data/wrapped2026.json` apart from `generated_at`.

## 3. Exercise the route for real

Nothing has run inside the Flask app yet. Verify, without touching production:

- `portal/views.py` imports cleanly and `url_for('wrapped2026')` resolves (the
  nav entry in `base.html` uses it).
- With the app's test client (stub `connect.get_user_profile` and the session as
  the existing decorator tests do), `/wrapped2026` returns 200 for a member
  whose unix name is in the JSON, 404 for one who is not, redirects to login
  when not authenticated, and never reads a username from the URL.
  `/admin/wrapped2026/<unix_name>` returns the 404 page for a non-admin.
- With `WRAPPED_2026_JSON` pointing at a missing file, `/wrapped2026` returns
  the 404 page and logs, instead of a 500.
- Add these as tests if the existing test setup allows importing the app; if it
  does not (the app needs `secrets/portal.conf` at import), say so and describe
  what you checked by hand instead.
- Render one page with `wrapped2026/scripts/preview_page.py --pick median` and
  open it in a browser if you can: step through the cards, open an (i), and try
  "Copy text", "Copy image" and "Save image". Report anything broken.

## 4. How the data reaches the pod

The page reads the JSON from `WRAPPED_2026_JSON` (default
`wrapped2026/data/wrapped2026.json`, relative to the working directory). The
file is about 5 MB, is gitignored, and must not go into the image or the repo.
Look at the `Dockerfile` and at how `portal.conf` is delivered today, and
**propose** (do not apply) how to ship it: a Kubernetes Secret is limited to 1
MiB, so compare gzip-in-a-Secret, a PVC, and an init step. Put the
recommendation in the PR description under "Deployment".

## 5. Commits

Keep the 11 existing commits. Add the uncommitted work as a few conventional
commits in this order, each passing the tests:

1. `feat(wrapped2026): ranks, comparisons and measured power in the build`
   (`build_wrapped.py`, `fetch_es.py`, `fetch_graphite.py`)
2. `feat(wrapped2026): node hardware and institution location tables`
   (`node_hardware.json`, `institution_geo.json`)
3. `feat(wrapped): /wrapped2026 page with per-card sources and sharing`
   (`portal/wrapped.py`, templates, CSS, JS, `views.py`, `base.html`,
   `tests/test_wrapped.py`, `preview_page.py`)
4. `docs(wrapped2026): design notes and agent prompts` (`DESIGN.md`,
   `CLAUDE_CODE_PROMPT*.md`)
5. `chore: ignore local Claude outputs` (top-level `.gitignore`)

## 6. The pull request

Push the branch and open it as a **draft** with `gh pr create --draft`. Title:
`feat: AF Wrapped 2026 (/wrapped2026)`. In the description:

- **What it is:** a logged-in member sees their own 2026 on the facility as a
  short story of cards; the data is precomputed offline into one JSON.
- **What is in the PR:** the extraction and build scripts, the two lookup
  tables, the page, the tests. What is not: any per-user data.
- **How to try it:** build command, `preview_page.py`, the admin preview route.
- **Privacy:** user from the session only; only that user's record and facility
  totals reach the template; ranks only within groups of five or more; sources
  on cards name no internal systems (tested).
- **Known limits**, copied from `DESIGN.md`: HTCondor numbers stop at 2026-11-30
  and are a lower bound (head04 undercount in the job ledger); ServiceX, REANA
  and MCP cover part of the year; notebook GPU-hours are reserved, not used;
  notebook hours have two measures that disagree in total; energy uses measured
  server power without cooling; dCache reads are not included.
- **Deployment:** your recommendation from step 4, as an open question.
- **Checks:** what you ran in steps 2 and 3 and their results, including
  anything you could not run.

Do not paste any real user's numbers, names or screenshots of a real user's page
into the PR. If you want a screenshot, make one from the synthetic user in
`tests/test_wrapped.py`.

## Report back

The PR URL, the commit list, test and lint results, anything you changed beyond
formatting, the name-leak grep result, and your deployment recommendation.
