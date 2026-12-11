ALTER TABLE loan
    DROP COLUMN note,
    ADD COLUMN branch int NOT NULL;
