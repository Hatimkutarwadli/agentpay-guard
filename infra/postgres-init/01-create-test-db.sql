-- Tests run against their own database so they can freely create and drop data
-- without touching the development database.
CREATE DATABASE agentpay_test OWNER agentpay;

-- A second, separate test database so two work sessions can run the suite at the same time
-- without wiping each other's data (tests TRUNCATE between runs). Use with TEST_DATABASE_URL
-- and a different Redis DB number (e.g. TEST_REDIS_URL=redis://...:6379/2).
CREATE DATABASE agentpay_test2 OWNER agentpay;
