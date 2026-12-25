-- What the internet bank keeps: clients and their payment documents in hryvnias.
--
-- A bank already has such tables. The engine and the desk need these columns of them and no others.
--
-- Money is a whole number of kopiykas. Moments are TIMESTAMP WITH LOCAL TIME ZONE: Oracle stores them in
-- one zone, whatever zone the session that writes them is in. Clients read them with SYS_EXTRACT_UTC,
-- because the Python driver drops the zone of a value without a word.

CREATE TABLE clients
(
    code    VARCHAR2(10 CHAR)  NOT NULL,
    name    VARCHAR2(160 CHAR) NOT NULL,
    -- How many documents of this client have a decision. Whoever holds the lock on this row decides for
    -- the client, and nobody else does.
    decided NUMBER(12)         DEFAULT 0 NOT NULL,
    CONSTRAINT clients_pk PRIMARY KEY (code),
    CONSTRAINT clients_code_is_a_code CHECK (REGEXP_LIKE(code, '^([0-9]{8}|[0-9]{10})$')),
    CONSTRAINT clients_decided_is_a_count CHECK (decided >= 0)
);

CREATE TABLE documents
(
    id           NUMBER(18)                         GENERATED ALWAYS AS IDENTITY,
    client_code  VARCHAR2(10 CHAR)                  NOT NULL,
    payee_iban   VARCHAR2(29 CHAR)                  NOT NULL,
    payee_tax_id VARCHAR2(10 CHAR)                  NOT NULL,
    amount       NUMBER(15)                         NOT NULL,
    purpose      VARCHAR2(420 CHAR)                 NOT NULL,
    channel      VARCHAR2(4 CHAR)                   NOT NULL,
    submitted_at TIMESTAMP(6) WITH LOCAL TIME ZONE  DEFAULT SYSTIMESTAMP NOT NULL,
    status       VARCHAR2(9 CHAR)                   DEFAULT 'waiting' NOT NULL,
    CONSTRAINT documents_pk PRIMARY KEY (id),
    CONSTRAINT documents_client_fk FOREIGN KEY (client_code) REFERENCES clients (code),
    CONSTRAINT documents_payee_iban_is_ukrainian CHECK (REGEXP_LIKE(payee_iban, '^UA[0-9]{27}$')),
    CONSTRAINT documents_payee_tax_id_is_a_code
        CHECK (REGEXP_LIKE(payee_tax_id, '^([0-9]{8}|[0-9]{10})$')),
    CONSTRAINT documents_amount_is_positive CHECK (amount > 0),
    CONSTRAINT documents_channel_is_known CHECK (channel IN ('web', 'file', 'api')),
    CONSTRAINT documents_status_is_known
        CHECK (status IN ('waiting', 'posted', 'in_review', 'rejected'))
);

-- Only documents without a decision are in this index, so it stays small however old the table gets.
-- The engine finds clients with work in it, and then the work of one client.
CREATE INDEX documents_waiting ON documents
(
    CASE status WHEN 'waiting' THEN client_code END,
    CASE status WHEN 'waiting' THEN id END
);

-- "Did this client send the same amount to the same payee before?" is answered from the index alone.
CREATE INDEX documents_same_payment ON documents (client_code, payee_iban, amount, id, submitted_at);

-- When a client's first payment to a payee was posted, by the engine or by a person.
CREATE TABLE known_payees
(
    client_code     VARCHAR2(10 CHAR)                 NOT NULL,
    payee_iban      VARCHAR2(29 CHAR)                 NOT NULL,
    first_posted_at TIMESTAMP(6) WITH LOCAL TIME ZONE NOT NULL,
    CONSTRAINT known_payees_pk PRIMARY KEY (client_code, payee_iban),
    CONSTRAINT known_payees_client_fk FOREIGN KEY (client_code) REFERENCES clients (code)
);
