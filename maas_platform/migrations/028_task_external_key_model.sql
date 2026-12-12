-- Legacy reservations need their original manifest to identify the logical model.
ALTER TABLE task_external_keys ADD COLUMN model text;
