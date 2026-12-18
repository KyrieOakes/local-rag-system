\set ON_ERROR_STOP on
\getenv dev_password MYRAG_DEV_PASSWORD
\getenv test_password MYRAG_TEST_PASSWORD
CREATE ROLE myrag_dev LOGIN PASSWORD :'dev_password';
CREATE ROLE myrag_test LOGIN PASSWORD :'test_password';
CREATE DATABASE myrag_dev;
CREATE DATABASE myrag_test;
REVOKE ALL ON DATABASE myrag_dev, myrag_test FROM PUBLIC;
GRANT CONNECT ON DATABASE myrag_dev TO myrag_dev;
GRANT CONNECT, CREATE ON DATABASE myrag_test TO myrag_test;

\connect myrag_dev
CREATE EXTENSION vector;
CREATE SCHEMA app AUTHORIZATION myrag_dev;

\connect myrag_test
CREATE EXTENSION vector;
