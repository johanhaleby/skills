ALTER TABLE loan ADD COLUMN branch INT;
ALTER TABLE loan ADD COLUMN copies INT NOT NULL DEFAULT 1;
UPDATE loan SET note = 'x' WHERE id = 1;
DELETE FROM member WHERE id = 1;
INSERT INTO member (email) VALUES ('a@example.com');
CREATE TABLE shelf (id INT);
ALTER TABLE shelf ADD COLUMN label VARCHAR(10) NOT NULL;
ALTER TABLE shelf ADD CONSTRAINT uq_shelf UNIQUE (label);
CREATE INDEX idx_shelf ON shelf (label);
