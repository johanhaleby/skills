-- DROP TABLE loan;
/* DELETE FROM loan; */
CREATE FUNCTION purge() RETURNS void AS $body$
BEGIN
    DELETE FROM member;
    DROP TABLE loan;
END;
$body$ LANGUAGE plpgsql;
