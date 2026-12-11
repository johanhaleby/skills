ALTER TABLE loan ADD CONSTRAINT positive_amount CHECK (amount > 0);
