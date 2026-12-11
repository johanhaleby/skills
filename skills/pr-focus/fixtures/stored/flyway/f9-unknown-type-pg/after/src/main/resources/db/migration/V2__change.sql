ALTER TABLE loan ALTER COLUMN payload TYPE jsonb USING payload::jsonb;
