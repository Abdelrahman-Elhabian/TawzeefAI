-- Least-privilege PostgreSQL roles for TawzeefAI v1.0
-- Run once as a PostgreSQL superuser during provisioning, replacing passwords from a secret manager.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'migrator_role') THEN
        CREATE ROLE migrator_role NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'app_role') THEN
        CREATE ROLE app_role NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'worker_role') THEN
        CREATE ROLE worker_role NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'auditor_role') THEN
        CREATE ROLE auditor_role NOLOGIN;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO app_role, worker_role, auditor_role;
GRANT ALL PRIVILEGES ON SCHEMA public TO migrator_role;

-- Default privileges for tables created by migrator_role
ALTER DEFAULT PRIVILEGES FOR ROLE migrator_role IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_role;
ALTER DEFAULT PRIVILEGES FOR ROLE migrator_role IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO app_role, worker_role;

-- Tight table-specific restrictions (apply after Alembic upgrade head):
-- 1. Audit log is strictly append-only for app_role & worker_role; read-only for auditor_role
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE audit_log FROM app_role, worker_role, auditor_role;
GRANT SELECT, INSERT ON TABLE audit_log TO app_role, worker_role;
GRANT SELECT ON TABLE audit_log TO auditor_role;
GRANT SELECT ON TABLE audit_checkpoints TO auditor_role;
GRANT SELECT, INSERT ON TABLE audit_checkpoints TO worker_role, app_role;

-- 2. Worker cannot read raw identity vault links or HR decision endpoints/overrides directly
REVOKE ALL ON TABLE identity_links FROM worker_role;
REVOKE ALL ON TABLE sessions FROM worker_role;
REVOKE ALL ON TABLE totp_recovery_codes FROM worker_role;
REVOKE INSERT, UPDATE, DELETE ON TABLE interview_report_overrides FROM worker_role;
GRANT SELECT, INSERT, UPDATE ON TABLE job_queue, candidate_profiles, cv_scores, agent_runs,
    interview_evidence, interview_reports, tts_cache_entries, knowledge_chunks, knowledge_documents,
    notifications, outbox, status_history TO worker_role;
GRANT SELECT ON TABLE jobs, job_skills, question_bank, applications, interviews, interview_turns,
    consent_records TO worker_role;
-- Worker may update screening statuses & latest_cv_score on applications, never HR decision columns
GRANT UPDATE (status, version, latest_cv_score, updated_at) ON TABLE applications TO worker_role;

-- 3. Auditor sees ONLY audit_log & audit_checkpoints (no CVs, no transcripts, no decisions)
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM auditor_role;
GRANT SELECT ON TABLE audit_log, audit_checkpoints TO auditor_role;

-- 4. Keep deletion_ledger append-only for app_role & worker_role
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE deletion_ledger FROM app_role, worker_role;
