-- What the desk remembers. A change is one JSON record that the desk reads and writes as a whole. The
-- columns beside it are computed from the record, so that they cannot say anything else.

CREATE TABLE rule_sets
(
    digest  VARCHAR2(64 CHAR) NOT NULL,
    content CLOB              NOT NULL,
    CONSTRAINT rule_sets_pk PRIMARY KEY (digest),
    CONSTRAINT rule_sets_digest_is_sha256 CHECK (REGEXP_LIKE(digest, '^[0-9a-f]{64}$')),
    CONSTRAINT rule_sets_content_is_json CHECK (content IS JSON)
);

-- Results of checks. They are large and never change, so they live apart from the changing record, under
-- their own digest like the rules.
CREATE TABLE checks
(
    digest VARCHAR2(64 CHAR) NOT NULL,
    result CLOB              NOT NULL,
    CONSTRAINT checks_pk PRIMARY KEY (digest),
    CONSTRAINT checks_digest_is_sha256 CHECK (REGEXP_LIKE(digest, '^[0-9a-f]{64}$')),
    CONSTRAINT checks_result_is_json CHECK (result IS JSON)
);

CREATE TABLE changes
(
    pull_request NUMBER(10)        NOT NULL,
    revision     NUMBER(9)         NOT NULL,
    record       CLOB              NOT NULL,
    check_digest VARCHAR2(64 CHAR),
    stage        VARCHAR2(11 CHAR)
        GENERATED ALWAYS AS (JSON_VALUE(record, '$.stage' RETURNING VARCHAR2(11 CHAR))) VIRTUAL,
    release_no   NUMBER(9)
        GENERATED ALWAYS AS (JSON_VALUE(record, '$.release.number' RETURNING NUMBER(9))) VIRTUAL,
    under_watch  NUMBER(1)
        GENERATED ALWAYS AS
        (
            CASE JSON_VALUE(record, '$.stage' RETURNING VARCHAR2(11 CHAR)) WHEN 'watch' THEN 1 END
        ) VIRTUAL,
    CONSTRAINT changes_pk PRIMARY KEY (pull_request),
    CONSTRAINT changes_check_fk FOREIGN KEY (check_digest) REFERENCES checks (digest),
    CONSTRAINT changes_record_is_json CHECK (record IS JSON),
    CONSTRAINT changes_stage_is_known CHECK
    (
        stage IS NOT NULL AND stage IN
        (
            'checking', 'approval', 'approved', 'test', 'scheduled', 'watch',
            'done', 'rolled_back', 'declined', 'aborted'
        )
    ),
    CONSTRAINT changes_release_is_one_change UNIQUE (release_no),
    -- Production has room for one change at a time, whatever the program thinks.
    CONSTRAINT changes_one_under_watch UNIQUE (under_watch),
    CONSTRAINT changes_revision_is_a_count CHECK (revision > 0)
);

CREATE INDEX changes_check ON changes (check_digest);

CREATE SEQUENCE release_numbers NOCACHE;

-- What happened to a change, in order. The desk adds to it and cannot change it. `issue_comment` is what it
-- writes in the issue about the step. NULL: the step is not worth a comment.
CREATE TABLE events
(
    id            NUMBER(12)                        GENERATED ALWAYS AS IDENTITY,
    pull_request  NUMBER(10)                        NOT NULL,
    happened_at   TIMESTAMP(6) WITH LOCAL TIME ZONE NOT NULL,
    stage         VARCHAR2(11 CHAR)                 NOT NULL,
    summary       VARCHAR2(1000 CHAR)               NOT NULL,
    issue_comment CLOB,
    CONSTRAINT events_pk PRIMARY KEY (id),
    CONSTRAINT events_change_fk FOREIGN KEY (pull_request) REFERENCES changes (pull_request),
    CONSTRAINT events_stage_is_known CHECK
    (
        stage IN
        (
            'checking', 'approval', 'approved', 'test', 'scheduled', 'watch',
            'done', 'rolled_back', 'declined', 'aborted'
        )
    ),
    CONSTRAINT events_issue_comment_is_json CHECK (issue_comment IS JSON)
);

CREATE INDEX events_of_a_change ON events (pull_request, id);

-- What each product has got about a change. Where `revision` is behind the change, an update is still due.
-- `state` is what the desk needs to know for the next one, such as the id of its comment.
CREATE TABLE deliveries
(
    pull_request NUMBER(10)                        NOT NULL,
    target       VARCHAR2(10 CHAR)                 NOT NULL,
    revision     NUMBER(9)                         DEFAULT 0 NOT NULL,
    state        CLOB                              DEFAULT '{}' NOT NULL,
    failures     NUMBER(9)                         DEFAULT 0 NOT NULL,
    not_before   TIMESTAMP(6) WITH LOCAL TIME ZONE,
    last_error   VARCHAR2(1000 CHAR),
    CONSTRAINT deliveries_pk PRIMARY KEY (pull_request, target),
    CONSTRAINT deliveries_change_fk FOREIGN KEY (pull_request) REFERENCES changes (pull_request),
    CONSTRAINT deliveries_target_is_known CHECK (target IN ('bitbucket', 'jira', 'confluence')),
    CONSTRAINT deliveries_counts_are_counts CHECK (revision >= 0 AND failures >= 0),
    CONSTRAINT deliveries_state_is_json CHECK (state IS JSON)
);
