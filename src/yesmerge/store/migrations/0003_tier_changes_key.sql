-- One row per work item, tier and time, so that a rerun of `yesmerge import tiers` cannot
-- duplicate a row, section 4.6 of the phase 3 spec.
CREATE UNIQUE INDEX tier_changes_one_per_moment ON tier_changes (work_item_id, tier, at);
