-- Add the column `other_line_growth` of `complexity_checkpoints`, the net lines that the
-- files other than Python gained from the merge base to the measured tree, so that
-- `yesmerge complexity fix` prints the growth of a fix of prose. A row of an older yesmerge holds NULL.
ALTER TABLE complexity_checkpoints ADD COLUMN other_line_growth INTEGER;
