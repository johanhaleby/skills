ALTER TABLE loan ADD CONSTRAINT fk_loan_again FOREIGN KEY (member_id) REFERENCES member (id);
