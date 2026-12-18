-- The repository of a row's issue, as `<owner>/<name>`, written with the title of the row's filing
-- and again with the issue's number. `[health] issue_repos` of the machine config can file a project's
-- issues in another repository, and a number alone cannot say its repository after the key changes.
-- A row from before this column holds NULL, and its issue lies in the project's own repository.
ALTER TABLE health_signatures ADD COLUMN issue_repo TEXT;
