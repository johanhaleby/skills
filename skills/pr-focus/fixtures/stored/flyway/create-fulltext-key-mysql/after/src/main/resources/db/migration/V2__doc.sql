CREATE TABLE doc (
    id BIGINT NOT NULL,
    body TEXT,
    FULLTEXT KEY ft (body)
);
