-- The leases of one work item in the order of their start. `count_runner_starts` reads
-- the first lease of each work item at each render of the Tasks page, and `leases_of` reads every
-- lease of one work item. On a copy of the live database on 2026-11-20, the index cut the query of
-- `count_runner_starts` from 172 ms to 1.5 ms.
CREATE INDEX leases_of_work_item ON leases (work_item_id, started_at, id);
