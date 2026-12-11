ALTER TABLE loan
    DROP COLUMN note,
    ADD COLUMN branch INT NOT NULL,
    ADD KEY idx_loan_code (code);
