-- The tokens of each Codex or Gemini reviewer run, by model and by kind, which the
-- strips of the Usage tab read. The column `usage` of `review_runs` stays NULL for a Claude run,
-- whose session the usage records cover, and for a run whose session yesmerge could not read. A
-- row that an earlier version wrote keeps NULL, because no backfill runs.
ALTER TABLE review_runs ADD COLUMN usage TEXT CHECK (json_valid(usage));
