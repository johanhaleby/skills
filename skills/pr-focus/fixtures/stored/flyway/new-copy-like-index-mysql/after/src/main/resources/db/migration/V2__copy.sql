CREATE TABLE loan_new LIKE loan;
CREATE UNIQUE INDEX uq_loan_new_id ON loan_new (id);
