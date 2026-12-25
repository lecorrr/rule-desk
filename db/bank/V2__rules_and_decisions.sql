-- The rules, which of them are in force, and every decision with what it was based on.

-- A rule set never changes. It is known by the SHA-256 of its content, and whoever reads it checks that.
CREATE TABLE rule_sets
(
    digest    VARCHAR2(64 CHAR)                 NOT NULL,
    content   CLOB                              NOT NULL,
    stored_at TIMESTAMP(6) WITH LOCAL TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT rule_sets_pk PRIMARY KEY (digest),
    CONSTRAINT rule_sets_digest_is_sha256 CHECK (REGEXP_LIKE(digest, '^[0-9a-f]{64}$')),
    CONSTRAINT rule_sets_content_is_json CHECK (content IS JSON)
);

-- Every switch of rules. The one with the highest number is in force. There is no other place that says
-- which rules are in force, so nothing can disagree with the history.
CREATE TABLE rule_switches
(
    no          NUMBER(9)                         NOT NULL,
    kind        VARCHAR2(9 CHAR)                  NOT NULL,
    digest      VARCHAR2(64 CHAR)                 NOT NULL,
    release_no  NUMBER(9),
    reason      VARCHAR2(400 CHAR)                NOT NULL,
    switched_at TIMESTAMP(6) WITH LOCAL TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    switched_by VARCHAR2(128 CHAR)                DEFAULT SYS_CONTEXT('USERENV', 'SESSION_USER') NOT NULL,
    CONSTRAINT rule_switches_pk PRIMARY KEY (no),
    CONSTRAINT rule_switches_rule_set_fk FOREIGN KEY (digest) REFERENCES rule_sets (digest),
    CONSTRAINT rule_switches_kind_is_known CHECK
    (
        kind = 'first' AND no = 1 AND release_no IS NULL
        OR kind IN ('rollout', 'rollback') AND no > 1 AND release_no IS NOT NULL
    ),
    -- A release goes out once and comes back once. To try again takes a new release, and new approvals.
    CONSTRAINT rule_switches_once_per_release UNIQUE (release_no, kind)
);

CREATE INDEX rule_switches_rule_set ON rule_switches (digest);

-- One decision per document, with the facts it was based on, so that it can be made again and compared.
CREATE TABLE decisions
(
    document_id      NUMBER(18)                        NOT NULL,
    client_code      VARCHAR2(10 CHAR)                 NOT NULL,
    -- 1, 2, 3 and so on for each client: the order in which the day's totals grew.
    client_no        NUMBER(12)                        NOT NULL,
    -- The day in Kyiv on which the document was submitted. Limits per day count by it.
    kyiv_day         DATE                              NOT NULL,
    switch_no        NUMBER(9)                         NOT NULL,
    action           VARCHAR2(6 CHAR)                  NOT NULL,
    rule_id          VARCHAR2(60 CHAR)                 NOT NULL,
    -- NULL: the client had never paid this payee, or had never sent the same payment.
    payee_paid_since TIMESTAMP(6) WITH LOCAL TIME ZONE,
    same_payment_at  TIMESTAMP(6) WITH LOCAL TIME ZONE,
    decided_at       TIMESTAMP(6) WITH LOCAL TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT decisions_pk PRIMARY KEY (document_id),
    CONSTRAINT decisions_document_fk FOREIGN KEY (document_id) REFERENCES documents (id),
    CONSTRAINT decisions_switch_fk FOREIGN KEY (switch_no) REFERENCES rule_switches (no),
    -- Two engines that decide for one client at once would collide here, should the lock ever fail.
    CONSTRAINT decisions_one_at_a_time UNIQUE (client_code, client_no),
    CONSTRAINT decisions_client_no_is_a_count CHECK (client_no > 0),
    CONSTRAINT decisions_kyiv_day_is_a_day CHECK (kyiv_day = TRUNC(kyiv_day)),
    CONSTRAINT decisions_action_is_known CHECK (action IN ('post', 'review', 'reject'))
);

-- A replay reads whole days, client by client, in the order of the decisions.
CREATE INDEX decisions_by_day ON decisions (kyiv_day, client_code, client_no);

CREATE INDEX decisions_by_switch ON decisions (switch_no);

-- What a client had posted without a person on one day. A sum over the decisions, kept ready because the
-- engine needs it for every document. A replay adds it up again, and notices if the two differ.
CREATE TABLE client_days
(
    client_code  VARCHAR2(10 CHAR) NOT NULL,
    kyiv_day     DATE              NOT NULL,
    posted_total NUMBER(18)        NOT NULL,
    posted_count NUMBER(9)         NOT NULL,
    CONSTRAINT client_days_pk PRIMARY KEY (client_code, kyiv_day),
    CONSTRAINT client_days_client_fk FOREIGN KEY (client_code) REFERENCES clients (code),
    CONSTRAINT client_days_kyiv_day_is_a_day CHECK (kyiv_day = TRUNC(kyiv_day)),
    CONSTRAINT client_days_hold_something CHECK (posted_total > 0 AND posted_count > 0)
);
