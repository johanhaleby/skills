CREATE TABLE doc (
    id BIGINT NOT NULL,
    body GEOMETRY NOT NULL,
    SPATIAL KEY ft (body)
);
