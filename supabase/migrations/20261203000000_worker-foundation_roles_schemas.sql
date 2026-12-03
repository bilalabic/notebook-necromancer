-- Roles: login, no password (set out of band with ALTER ROLE ... PASSWORD by the operator).
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['necro_resolver','necro_link_pulse','necro_code_pulse',
                           'necro_repairer','necro_verifier','necro_reporter','necro_scheduler']
  LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I LOGIN NOINHERIT', r);
    END IF;
  END LOOP;
END $$;

CREATE SCHEMA IF NOT EXISTS engine;
CREATE SCHEMA IF NOT EXISTS verifier_private;
REVOKE ALL ON SCHEMA engine, verifier_private FROM PUBLIC, anon, authenticated, service_role;
GRANT USAGE ON SCHEMA engine TO necro_resolver, necro_link_pulse, necro_code_pulse,
  necro_repairer, necro_verifier, necro_reporter, necro_scheduler;
GRANT USAGE ON SCHEMA verifier_private TO necro_verifier, necro_reporter;
ALTER DEFAULT PRIVILEGES IN SCHEMA engine, verifier_private
  REVOKE ALL ON TABLES FROM PUBLIC, anon, authenticated, service_role;
