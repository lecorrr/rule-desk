-- For the bank's own people: finishing the documents that the rules gave to a person.
CREATE OR REPLACE PACKAGE back_office AUTHID DEFINER AS

    -- ORA-20201: the document is not waiting for a person.
    not_in_review CONSTANT PLS_INTEGER := -20201;

    PROCEDURE finish(p_document_id IN documents.id%TYPE, p_status IN documents.status%TYPE);

END back_office;
/

CREATE OR REPLACE PACKAGE BODY back_office AS

    PROCEDURE finish(p_document_id IN documents.id%TYPE, p_status IN documents.status%TYPE) IS
        l_client_code documents.client_code%TYPE;
        l_payee_iban  documents.payee_iban%TYPE;
    BEGIN
        UPDATE documents
        SET status = p_status
        WHERE id = p_document_id
          AND status = 'in_review'
          AND p_status IN ('posted', 'rejected')
        RETURNING client_code, payee_iban INTO l_client_code, l_payee_iban;

        IF SQL%ROWCOUNT = 0 THEN
            raise_application_error(
                not_in_review, 'document ' || p_document_id || ' cannot become ' || p_status
            );
        END IF;

        IF p_status = 'posted' THEN
            INSERT INTO known_payees (client_code, payee_iban, first_posted_at)
            VALUES (l_client_code, l_payee_iban, SYSTIMESTAMP);
        END IF;
    EXCEPTION
        WHEN DUP_VAL_ON_INDEX THEN
            NULL; -- the client has paid this payee before
    END finish;

END back_office;
/
