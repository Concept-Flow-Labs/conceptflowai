-- Disposable local-development principal; never use these credentials in hosting.
-- Also run via `make db-roles` when the PostgreSQL volume already exists.
DO $roles$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_app') THEN
        CREATE ROLE conceptflowai_app LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_runtime_worker') THEN
        CREATE ROLE conceptflowai_runtime_worker LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_artifact_worker') THEN
        CREATE ROLE conceptflowai_artifact_worker LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_planning_worker') THEN
        CREATE ROLE conceptflowai_planning_worker LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_delivery_worker') THEN
        CREATE ROLE conceptflowai_delivery_worker LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_delivery_authorizer') THEN
        CREATE ROLE conceptflowai_delivery_authorizer NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_scheduler_worker') THEN
        CREATE ROLE conceptflowai_scheduler_worker LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_scheduler_authorizer') THEN
        CREATE ROLE conceptflowai_scheduler_authorizer NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_connection_worker') THEN
        CREATE ROLE conceptflowai_connection_worker LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_connection_authorizer') THEN
        CREATE ROLE conceptflowai_connection_authorizer NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_connector_worker') THEN
        CREATE ROLE conceptflowai_connector_worker LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'conceptflowai_connector_authorizer') THEN
        CREATE ROLE conceptflowai_connector_authorizer NOLOGIN;
    END IF;
END
$roles$;

ALTER ROLE conceptflowai_app WITH
    LOGIN PASSWORD 'conceptflowai-runtime-local'
    NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_app;
GRANT CONNECT ON DATABASE conceptflowai TO conceptflowai_app;
ALTER ROLE conceptflowai_artifact_worker WITH
    LOGIN PASSWORD 'conceptflowai-artifact-worker-local'
    NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_artifact_worker;
GRANT CONNECT ON DATABASE conceptflowai TO conceptflowai_artifact_worker;
ALTER ROLE conceptflowai_runtime_worker WITH
    LOGIN PASSWORD 'conceptflowai-runtime-worker-local'
    NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_runtime_worker;
GRANT CONNECT ON DATABASE conceptflowai TO conceptflowai_runtime_worker;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
ALTER ROLE conceptflowai_planning_worker WITH
    LOGIN PASSWORD 'conceptflowai-planning-worker-local'
    NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_planning_worker;
GRANT CONNECT ON DATABASE conceptflowai TO conceptflowai_planning_worker;
ALTER ROLE conceptflowai_delivery_worker WITH
    LOGIN PASSWORD 'conceptflowai-delivery-worker-local'
    NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_delivery_worker;
GRANT CONNECT ON DATABASE conceptflowai TO conceptflowai_delivery_worker;
ALTER ROLE conceptflowai_delivery_authorizer WITH
    NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_delivery_authorizer;

-- Scheduler credentials are generated into the ignored worker environment by
-- the local setup utility; no reusable scheduler password is stored here.
ALTER ROLE conceptflowai_scheduler_worker WITH
    LOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_scheduler_worker;
GRANT CONNECT ON DATABASE conceptflowai TO conceptflowai_scheduler_worker;
ALTER ROLE conceptflowai_scheduler_authorizer WITH
    NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_scheduler_authorizer;

-- Inbound-source credentials are injected only into the parent worker process.
-- Database login passwords are generated outside this file; no reusable secret
-- or mailbox credential is stored in role definitions or application tables.
ALTER ROLE conceptflowai_connection_worker WITH
    LOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_connection_worker;
GRANT CONNECT ON DATABASE conceptflowai TO conceptflowai_connection_worker;
ALTER ROLE conceptflowai_connection_authorizer WITH
    NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_connection_authorizer;

-- The outbound broker receives a generated private database password separately.
ALTER ROLE conceptflowai_connector_worker WITH
    LOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_connector_worker;
GRANT CONNECT ON DATABASE conceptflowai TO conceptflowai_connector_worker;
ALTER ROLE conceptflowai_connector_authorizer WITH
    NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_connector_authorizer;

-- Separate explicit deletion operator. No login password is committed here.
DO $purge_roles$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='conceptflowai_purge_operator') THEN
        CREATE ROLE conceptflowai_purge_operator LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='conceptflowai_purge_authorizer') THEN
        CREATE ROLE conceptflowai_purge_authorizer NOLOGIN;
    END IF;
END
$purge_roles$;
ALTER ROLE conceptflowai_purge_operator WITH
    LOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_purge_operator;
GRANT CONNECT ON DATABASE conceptflowai TO conceptflowai_purge_operator;
ALTER ROLE conceptflowai_purge_authorizer WITH
    NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
REVOKE ALL ON DATABASE conceptflowai FROM conceptflowai_purge_authorizer;
