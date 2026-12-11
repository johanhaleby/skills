ALTER TABLE loan ADD CONSTRAINT fk_again FOREIGN KEY (member_id) REFERENCES member (id);
