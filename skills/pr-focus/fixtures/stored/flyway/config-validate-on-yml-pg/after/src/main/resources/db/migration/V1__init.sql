CREATE TABLE member (
    id bigserial PRIMARY KEY,
    email varchar(250) NOT NULL
);

CREATE TABLE loan (
    id bigserial PRIMARY KEY,
    member_id bigint NOT NULL,
    code varchar(100),
    note varchar(100),
    state varchar(20) NOT NULL DEFAULT 'open',
    fee numeric(10,2),
    payload text,
    CONSTRAINT fk_loan_member FOREIGN KEY (member_id) REFERENCES member (id)
);

CREATE INDEX idx_loan_note ON loan (note);
