-- Deploy the shared-database submission code to every role before running this migration.
-- Keep task_submission_freezes and the per-project unique key on tasks.
DROP TABLE task_external_keys;
