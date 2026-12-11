ALTER TABLE loan ADD COLUMN isbn varchar(20) UNIQUE,
    ADD COLUMN owner_id bigint REFERENCES member (id);
