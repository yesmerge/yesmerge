# File the machine reports of a public project in a private repository: plan

## Design spec

`docs/specs/2026-12-17-machine-reports-private-repository-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S5; section 3.1, *The issue repository*, section 3.2, *The check that the repository is private*, and section 3.3, *The repository of a row's issue* | the key `[health] issue_repos` of the machine config and the function `issue_repository` | nothing |
| T2 | S7, S8, S10 and S11 for the health review and the vendor check; section 3.3.1, *The close of a moved health review*, and section 3.4, *The texts of a moved issue* | the texts of a moved health review and a moved vendor check; the close of a moved health review | the function `issue_repository` and the column `issue_repo` of T1 |
| T3 | S5 for the signature table of the numbers, and S6, S7, S9 and S11 for the weekly report; section 3.4, and section 3.5, *The private project and the order of the work* | the numbers and the brief of a moved weekly report; the command that sets the key, in the section "After the merge"; a later step after #3040 | the function `issue_repository` of T1; the texts of T2, which the key needs |
| T4 | S12; section 3.6, *The list of the old versions* | the issue that lists the old versions for the human | the function `issue_repository` of T1; the command `yesmerge health public-texts --replace` of #3091 |

## Tasks

```yaml
name: machine-reports-private-repository
tasks:
  - id: T1
    title: File the issues of the health, vendor and weekly-report steps in the issue repository of the machine config
    start_after: []
    forecast: 120
    where: [src/yesmerge/config/__init__.py, src/yesmerge/cli/health_monitor.py, src/yesmerge/cli/weekly_issue.py, src/yesmerge/domain/health.py, src/yesmerge/store/health.py, src/yesmerge/models/health.py, src/yesmerge/store/migrations/]
  - id: T2
    title: Name the public project and its checkout in a moved health review and a moved vendor check
    start_after: [T1]
    forecast: 65
    where: [src/yesmerge/domain/health.py, src/yesmerge/cli/health_monitor.py, src/yesmerge/cli/vendor_check.py, src/yesmerge/prompts/vendors/weekly_check.md]
  - id: T3
    title: Read both repositories in the weekly report's numbers and fill the brief of a moved weekly report
    start_after: [T1, T2]
    forecast: 50
    where: [addons/weekly-report/src/yesmerge_weekly_report/numbers.py, addons/weekly-report/src/yesmerge_weekly_report/process.py, addons/weekly-report/src/yesmerge_weekly_report/filing.py, addons/weekly-report/src/yesmerge_weekly_report/prompts/weekly_report.md]
  - id: T4
    title: File an issue for the human that lists the old versions of the replaced public texts
    start_after: [T1]
    forecast: 40
    where: [src/yesmerge/cli/public_text_source.py, tests/test_public_text_source.py]
```

## Task 1

1. Add the table `[health]` with the key `issue_repos` to `MachineConfig` of
   `src/yesmerge/config/__init__.py`, as a map from `<owner>/<name>` to `<owner>/<name>`, with a
   pattern check on each name.
2. Add the function `issue_repository`, as section 3.1, *The issue repository*, says.
3. Before each filing of the health step and of `file_weekly_issue` in a repository other than
   `project.repo`, call `repository_is_private`, as section 3.2 says.
4. Add a migration under `src/yesmerge/store/migrations/` that adds the nullable column
   `issue_repo` to `health_signatures`. Carry the column in `SignatureRow`, and write it in
   `mark_filing` and `mark_issued`.
5. In `cli/health_monitor.py`, file each health review in the issue repository. Read, label and
   comment on the issue of each row in the row's repository, and group the rows by the repository
   and the number, as section 3.3 says. Name a row's issue as `<owner>/<name>#<n>` in each text
   whose repository differs, and name the row's repository in the urgent notice.
6. In `cli/weekly_issue.py`, file and list in the issue repository, and print the repository of
   the filing in each pass line.
7. Test each changed function: a project without the key keeps every call on its own repository,
   and a project with the key files and reads in the issue repository. Test a public issue
   repository, a row with a null `issue_repo`, a row with a set one, and two rows of two
   repositories with the same number.
