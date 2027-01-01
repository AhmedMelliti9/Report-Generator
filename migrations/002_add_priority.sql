ALTER TABLE jobs
    ADD COLUMN IF NOT EXISTS priority TEXT NOT NULL DEFAULT 'normal';

CREATE INDEX IF NOT EXISTS idx_jobs_priority_created_at ON jobs(priority, created_at);
