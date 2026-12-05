-- One database per service: services never share tables.
-- Runs once, the first time the Postgres volume is created.
CREATE DATABASE auth OWNER connectplus;
-- Added in later phases:
-- CREATE DATABASE users  OWNER connectplus;
-- CREATE DATABASE groups OWNER connectplus;
-- CREATE DATABASE splits OWNER connectplus;
