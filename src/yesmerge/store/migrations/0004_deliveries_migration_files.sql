-- The migration files that the evaluated head of a delivery carries, as a JSON list of paths,
-- section 4.3 of the phase 4 spec. Empty only on a row that `yesmerge import deliveries` copied
-- from the old ledger, which never recorded the files.
ALTER TABLE deliveries ADD COLUMN migration_files TEXT CHECK (json_valid(migration_files));
