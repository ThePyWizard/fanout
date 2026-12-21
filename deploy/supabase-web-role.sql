-- Fanout's hosted dashboard role: reads the data, keeps sign-in sessions, can ask for a sync. Nothing else.
-- Run once in Supabase (SQL Editor) as the project owner. Safe to run again.
-- The role is created without a password, so nobody can log in as it until you give it one (last step).

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fanout_web') THEN
    CREATE ROLE fanout_web NOLOGIN;
  END IF;
END $$;

-- Fanout's tables live in their own schema, which Supabase's public API doesn't expose.
ALTER ROLE fanout_web SET search_path = fanout;
GRANT USAGE ON SCHEMA fanout TO fanout_web;

-- read everything the dashboard shows (Meta access tokens are never stored here)
GRANT SELECT ON ALL TABLES IN SCHEMA fanout TO fanout_web;
ALTER DEFAULT PRIVILEGES IN SCHEMA fanout GRANT SELECT ON TABLES TO fanout_web;

-- sign-in sessions and failed-sign-in counting
GRANT INSERT, UPDATE, DELETE ON fanout.sessions TO fanout_web;
GRANT INSERT, DELETE ON fanout.login_attempts TO fanout_web;

-- "Request sync": add a request; the Mac (as the owner) marks it done
GRANT INSERT ON fanout.sync_requests TO fanout_web;
GRANT USAGE ON SEQUENCE fanout.sync_requests_id_seq TO fanout_web;

-- Last step, run separately with a long random password you generate (don't reuse one):
--   ALTER ROLE fanout_web WITH LOGIN PASSWORD 'paste-a-long-random-password-here';
-- The hosted DATABASE_URL then uses Supabase's Transaction pooler (port 6543) with the user
-- fanout_web.<your-project-ref>.
