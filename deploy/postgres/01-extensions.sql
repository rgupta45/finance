-- Runs once, when the data volume is first created.
-- Apache AGE adds the company relationship graph (C10) to Postgres (D-018).
CREATE EXTENSION IF NOT EXISTS age;
