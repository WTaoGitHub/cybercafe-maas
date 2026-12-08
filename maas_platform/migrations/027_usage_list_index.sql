CREATE INDEX IF NOT EXISTS ocr_usage_records_project_created_id_idx
    ON ocr_usage_records (project, created_at, id);
