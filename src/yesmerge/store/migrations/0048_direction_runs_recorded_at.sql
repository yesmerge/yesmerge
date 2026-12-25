-- The time at which YesMerge writes the row of each run of the direction check, as `recorded_at` of
-- `review_runs` holds it for a review run. YesMerge writes such a row after the run's `ended_at`,
-- such as the row of each inventor after the slowest inventor of its case ends. The benchmark counts
-- the tokens of a run in the step whose window holds this time, so that a row written after the end
-- of a step counts in the next step. A row written before this migration takes its `ended_at`.
ALTER TABLE challenges ADD COLUMN recorded_at TEXT;
UPDATE challenges SET recorded_at = ended_at;
ALTER TABLE failed_challenge_runs ADD COLUMN recorded_at TEXT;
UPDATE failed_challenge_runs SET recorded_at = ended_at;
ALTER TABLE shadow_rankings ADD COLUMN recorded_at TEXT;
UPDATE shadow_rankings SET recorded_at = ended_at;
