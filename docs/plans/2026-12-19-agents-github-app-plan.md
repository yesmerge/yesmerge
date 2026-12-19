# Give the agents a GitHub App in place of a second GitHub account: plan

## Design spec

`docs/specs/2026-12-19-agents-github-app-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S3; section 3.1, *The App and its permissions*, and section 3.2, *The key and the token* | `yesmerge github-app add`; in `config/github_apps.py`, a function that gives the registered Apps, and one that gives the `gh` folder of an owner after a renewal when the token needs one | `take_lock` |
| T2 | S7, S8; section 3.4, *Trust*, and section 3.5, *Secrets* | one function that answers whether an author is trusted | the registered Apps of T1 |
| T3 | S4 to S6, S9, S10; section 3.3, *The environment of the agents* | the agents' environment per owner; the step of the runner pass; the doctor's lines | the `gh` folder of T1, the trust of T2, and the registered App of `msoikis` from the issue that step 8 of task 1 files |

## Tasks

```yaml
name: agents-github-app
tasks:
  - id: T1
    title: Register a GitHub App for the agents, and renew its one-hour token
    start_after: []
    forecast: 160
    where: [src/yesmerge/cli/github_app.py, src/yesmerge/cli/__init__.py, src/yesmerge/origins/github_app.py, src/yesmerge/config/github_apps.py, src/yesmerge/domain/guard/state.py, src/yesmerge/platform.py, tests/test_github_app.py, docs/manual.md, docs/architecture.md]
  - id: T2
    title: Trust the bot of a registered GitHub App, and refuse a text with an App token in the new format
    start_after: [T1]
    forecast: 40
    where: [src/yesmerge/origins/github.py, src/yesmerge/config/private_text.py, tests/test_github.py, tests/test_private_text.py, docs/manual.md]
  - id: T3
    title: Let the agents write and push as the GitHub App, in place of the second account
    start_after: [T1, T2]
    forecast: 65
    where: [src/yesmerge/config/agents_account.py, src/yesmerge/config/github_apps.py, src/yesmerge/config/private_text.py, src/yesmerge/origins/github.py, src/yesmerge/origins/git.py, src/yesmerge/cli/worker_start.py, src/yesmerge/cli/runner_pass.py, src/yesmerge/cli/review.py, src/yesmerge/cli/doctor.py, src/yesmerge/hooks/session_start.py, src/yesmerge/hooks/guard.py, tests/test_agents_account.py, tests/test_session_start_hook.py, tests/test_github.py, tests/test_git.py, tests/test_reviews.py, tests/test_doctor.py, tests/test_runner_launch.py, tests/test_runner_pass.py, docs/manual.md, docs/architecture.md]
```

## Task 1

1. Find the program `openssl` on each platform, on Windows the one of Git for Windows, as
   `src/yesmerge/platform.py` finds its bash. Check on a Windows and on a Linux machine that it signs.
2. Write in `config/github_apps.py` the model of `app.json`, the function that lists the registered
   Apps, and the function that gives an owner's `gh` folder after a renewal, as section 3.2 says.
3. Write in `origins/github_app.py` the signed request, the read of the App and its installation, the
   request for a token and the read of the installation's repositories.
4. Write in `cli/github_app.py` the command `add`. Let `add` store the App only after
   GitHub gave a token for exactly the permissions of section 3.1, for an installation on the account
   `<owner>`.
5. Let `_is_tool_state_path` of the guard cover the folder `github-apps`.
6. Test against a fake of GitHub's answers: a token that needs no renewal, a renewal, two renewals at
   once, a GitHub that does not answer with a live and with an expired token, a refused key and a
   machine without `openssl`. Test `add` with the App of another owner, an App without `workflows`, an App
   with one permission too many, and an owner in another spelling than GitHub's. Test also that no
   output, no error and no log line holds the key or the token.
7. Write the registration of S1 and the command `add` into `docs/manual.md`, beside install step 8, which
   T3 replaces. Describe the folder in `docs/architecture.md`.
8. File the registration of the Apps of `msoikis` and `yesmerge` as one backlog issue, with
   `--after <the PR of task 1>` and `--label human-action`. Give in `--why` the four steps of the manual
   with each owner filled in. Then let the issue of T3 wait for it, with
   `yesmerge backlog after <the issue of T3> --add <the new issue>`. The check of `add` is the first call
   with a real App, and T3 tests its writes with that App.
