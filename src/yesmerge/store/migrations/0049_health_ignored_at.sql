-- When the health step read that a row's issue closed as not planned, or that the issue is gone. An
-- urgent line that comes `DROP_TERM` of `store/health.py` after this time closes the row and starts a
-- new one. The closed row keeps the time, which tells it from a row whose issue closed as completed.
-- A row that the step ignored before this column has no stored time, so it takes the time of its first
-- line, which came before the close of its issue.
ALTER TABLE health_signatures ADD COLUMN ignored_at TEXT CHECK (ignored_at IS NULL OR state IN ('ignored', 'closed'));
UPDATE health_signatures SET ignored_at = first_at WHERE state = 'ignored';
