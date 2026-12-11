CREATE TABLE member (
    id BIGINT NOT NULL AUTO_INCREMENT,
    email VARCHAR(200) NOT NULL,
    PRIMARY KEY (id)
);

CREATE TABLE loan (
    id BIGINT NOT NULL AUTO_INCREMENT,
    member_id BIGINT NOT NULL,
    code VARCHAR(100),
    note VARCHAR(100),
    state VARCHAR(20) NOT NULL DEFAULT 'open',
    fee DECIMAL(10,2),
    payload TEXT,
    PRIMARY KEY (id),
    KEY idx_loan_note (note),
    CONSTRAINT fk_loan_member FOREIGN KEY (member_id) REFERENCES member (id)
);
