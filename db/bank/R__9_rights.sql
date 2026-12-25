-- Who may do what. The engine cannot change rules, the desk cannot change documents or decisions, and
-- nobody can change a decision that was made. SELECT stands only where Oracle demands it, for an UPDATE
-- with a condition and for RETURNING: unlike READ it also lets a user lock the table.

GRANT READ ON rule_sets TO engine;
GRANT EXECUTE ON rule_reading TO engine;
GRANT SELECT, UPDATE (decided) ON clients TO engine;
GRANT SELECT, UPDATE (status) ON documents TO engine;
GRANT READ, INSERT ON known_payees TO engine;
GRANT READ, INSERT ON decisions TO engine;
GRANT SELECT, INSERT, UPDATE (posted_total, posted_count) ON client_days TO engine;

GRANT READ ON documents TO desk;
GRANT READ ON decisions TO desk;
GRANT READ ON rule_sets TO desk;
GRANT READ ON rule_switches TO desk;
GRANT EXECUTE ON rule_switching TO desk;

GRANT READ, INSERT ON clients TO bank_app;
GRANT SELECT, INSERT ON documents TO bank_app;
GRANT EXECUTE ON back_office TO bank_app;
