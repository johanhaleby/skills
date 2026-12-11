CREATE TABLE loan_new AS SELECT * FROM loan;
CREATE UNIQUE INDEX uq_loan_new_id ON loan_new (id);
