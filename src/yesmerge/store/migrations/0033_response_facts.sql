-- The facts of each response and of each transcript that the strips of the Usage tab
-- read. `answered` lists the input records that the response answers, and `called` lists its tool
-- calls, both as JSON. `agent_id` names the subagent that wrote the response. `turn_end` holds the
-- response's turn-end line. `title` and `entrypoint` hold the session's title and entry point. Each
-- column stays NULL on a row that an earlier version wrote, because no backfill runs.
ALTER TABLE usage_attributions ADD COLUMN answered TEXT CHECK (json_valid(answered));
ALTER TABLE usage_attributions ADD COLUMN called TEXT CHECK (json_valid(called));
ALTER TABLE usage_attributions ADD COLUMN agent_id TEXT;
ALTER TABLE usage_attributions ADD COLUMN turn_end TEXT;
ALTER TABLE usage_cursors ADD COLUMN title TEXT;
ALTER TABLE usage_cursors ADD COLUMN entrypoint TEXT;
