-- =====================================================================================
-- Grant test: can anon or authenticated touch anything in the public schema?
--
-- Run it in the Supabase SQL editor after EVERY migration. An EMPTY result means pass.
-- Any row is a violation: it names the kind of object, the object, the role and the privilege.
--
-- It checks tables, views and other relations (table-level and column-level privileges), sequences,
-- and functions (extension-owned functions are skipped). It does not check USAGE on the schema
-- itself, which anon and authenticated keep on purpose.
--
-- To see that the test can fail, run it once before 004: it should list many rows.
-- =====================================================================================

-- Tables, views and other relations: table-level privileges
SELECT 'relation' AS kind, c.relname::text AS object, r.rolname AS role, p.priv
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
  CROSS JOIN (VALUES ('anon'), ('authenticated')) AS r(rolname)
  CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'),
                     ('REFERENCES'), ('TRIGGER'), ('MAINTAIN')) AS p(priv)
 WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
   AND CASE WHEN p.priv = 'MAINTAIN' AND current_setting('server_version_num')::int < 170000
            THEN false                                   -- the MAINTAIN privilege exists from Postgres 17
            ELSE has_table_privilege(r.rolname, c.oid, p.priv) END
UNION ALL
-- Column-level grants that exist without a table-level grant (REVOKE ALL ON TABLE does not remove them)
SELECT 'column', c.relname::text, r.rolname, p.priv
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
  CROSS JOIN (VALUES ('anon'), ('authenticated')) AS r(rolname)
  CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS p(priv)
 WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
   AND has_any_column_privilege(r.rolname, c.oid, p.priv)
   AND NOT has_table_privilege(r.rolname, c.oid, p.priv)
UNION ALL
-- Sequences
SELECT 'sequence', c.relname::text, r.rolname, p.priv
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
  CROSS JOIN (VALUES ('anon'), ('authenticated')) AS r(rolname)
  CROSS JOIN (VALUES ('USAGE'), ('SELECT'), ('UPDATE')) AS p(priv)
 WHERE c.relkind = 'S'
   AND has_sequence_privilege(r.rolname, c.oid, p.priv)
UNION ALL
-- Functions and procedures (extension-owned ones are skipped)
SELECT 'function', pr.oid::regprocedure::text, r.rolname, 'EXECUTE'
  FROM pg_proc pr
  JOIN pg_namespace n ON n.oid = pr.pronamespace AND n.nspname = 'public'
  CROSS JOIN (VALUES ('anon'), ('authenticated')) AS r(rolname)
 WHERE pr.prokind IN ('f', 'p')
   AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = pr.oid AND d.deptype = 'e')
   AND has_function_privilege(r.rolname, pr.oid, 'EXECUTE')
ORDER BY 1, 2, 3, 4;
