-- The runner switch, the backlog switch and the daily start cap of each project, which
-- `yesmerge project set` changes. They held `[runner] enabled`, `[runner] backlog_auto_start` and `[tiers] auto_daily_cap` of the
-- project's `yesmerge.toml` before. In a row that this migration finds, the switches stay NULL until the
-- first read carries the values of the file into the row. A cap that the human chose on the dashboard
-- stays, and a NULL cap takes the value of the file at that read.
ALTER TABLE projects ADD COLUMN runner_enabled INTEGER CHECK (runner_enabled IN (0, 1));
ALTER TABLE projects ADD COLUMN backlog_auto_start INTEGER CHECK (backlog_auto_start IN (0, 1));
ALTER TABLE projects RENAME COLUMN chosen_daily_cap TO daily_cap;
