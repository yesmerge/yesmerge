-- The daily start cap that the human chose on the dashboard, in place of `[tiers] auto_daily_cap` of the
-- project's `yesmerge.toml`. NULL while the project follows the file.
ALTER TABLE projects ADD COLUMN chosen_daily_cap INTEGER CHECK (chosen_daily_cap >= 0);
