-- Least-privilege PostgreSQL roles for TawzeefAI v1.0
-- Provision roles as a PostgreSQL superuser. manage.py init re-applies permissions after migrations,
-- so its database user must be able to grant/revoke these roles on the migrated tables.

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
DO $$
BEGIN
    -- Re-run after migrations so the auditor restriction includes newly created tables.
    EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM auditor_role';

    -- Audit log is strictly append-only for app_role & worker_role; read-only for auditor_role.
    IF to_regclass('public.audit_log') IS NOT NULL THEN
        EXECUTE 'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.audit_log FROM app_role, worker_role, auditor_role';
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.audit_log TO app_role, worker_role';
        EXECUTE 'GRANT SELECT ON TABLE public.audit_log TO auditor_role';
    END IF;
    IF to_regclass('public.audit_checkpoints') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT ON TABLE public.audit_checkpoints TO auditor_role';
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.audit_checkpoints TO worker_role, app_role';
    END IF;

    -- Worker cannot read raw identity vault links or HR decision endpoints/overrides directly.
    IF to_regclass('public.identity_links') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.identity_links FROM worker_role';
    END IF;
    IF to_regclass('public.sessions') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.sessions FROM worker_role';
    END IF;
    IF to_regclass('public.totp_recovery_codes') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.totp_recovery_codes FROM worker_role';
    END IF;
    IF to_regclass('public.interview_report_overrides') IS NOT NULL THEN
        EXECUTE 'REVOKE INSERT, UPDATE, DELETE ON TABLE public.interview_report_overrides FROM worker_role';
    END IF;

    IF to_regclass('public.job_queue') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.job_queue TO worker_role';
    END IF;
    IF to_regclass('public.candidate_profiles') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.candidate_profiles TO worker_role';
    END IF;
    IF to_regclass('public.cv_scores') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.cv_scores TO worker_role';
    END IF;
    IF to_regclass('public.agent_runs') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.agent_runs TO worker_role';
    END IF;
    IF to_regclass('public.interview_evidence') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.interview_evidence TO worker_role';
    END IF;
    IF to_regclass('public.interview_reports') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.interview_reports TO worker_role';
    END IF;
    IF to_regclass('public.tts_cache_entries') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.tts_cache_entries TO worker_role';
    END IF;
    IF to_regclass('public.knowledge_chunks') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.knowledge_chunks TO worker_role';
    END IF;
    IF to_regclass('public.knowledge_documents') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.knowledge_documents TO worker_role';
    END IF;
    IF to_regclass('public.notifications') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.notifications TO worker_role';
    END IF;
    IF to_regclass('public.outbox') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.outbox TO worker_role';
    END IF;
    IF to_regclass('public.status_history') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.status_history TO worker_role';
    END IF;

    IF to_regclass('public.jobs') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT ON TABLE public.jobs TO worker_role';
    END IF;
    IF to_regclass('public.job_skills') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT ON TABLE public.job_skills TO worker_role';
    END IF;
    IF to_regclass('public.question_bank') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT ON TABLE public.question_bank TO worker_role';
    END IF;
    IF to_regclass('public.applications') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT ON TABLE public.applications TO worker_role';
        -- Worker may update screening statuses & latest_cv_score, never HR decision columns.
        EXECUTE 'GRANT UPDATE (status, version, latest_cv_score, updated_at) ON TABLE public.applications TO worker_role';
    END IF;
    IF to_regclass('public.interviews') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT ON TABLE public.interviews TO worker_role';
    END IF;
    IF to_regclass('public.interview_turns') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT ON TABLE public.interview_turns TO worker_role';
    END IF;
    IF to_regclass('public.consent_records') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT ON TABLE public.consent_records TO worker_role';
    END IF;

    -- Auditor sees only audit_log & audit_checkpoints; keep deletion_ledger append-only.
    IF to_regclass('public.deletion_ledger') IS NOT NULL THEN
        EXECUTE 'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.deletion_ledger FROM app_role, worker_role';
    END IF;
END
$$;
