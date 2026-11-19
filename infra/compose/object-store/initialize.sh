#!/bin/sh
# Disposable local-development credentials only; API and worker use scoped users.
set -eu

mcli alias set local http://objectstore:9000 \
    conceptflowai-root conceptflowai-object-root-local-secret
mcli mb --ignore-existing local/conceptflowai-dev
mcli version enable local/conceptflowai-dev
mcli anonymous set none local/conceptflowai-dev
mcli cors set local/conceptflowai-dev /bootstrap/cors.xml

mcli admin policy create local conceptflowai-api /bootstrap/api-policy.json
mcli admin user add local conceptflowai-local conceptflowai-object-local-secret
mcli admin policy attach local conceptflowai-api --user conceptflowai-local

mcli admin policy create local conceptflowai-artifact-worker /bootstrap/worker-policy.json
mcli admin user add local conceptflowai-worker conceptflowai-object-worker-secret
mcli admin policy attach local conceptflowai-artifact-worker --user conceptflowai-worker

mcli admin policy create local conceptflowai-runtime /bootstrap/runtime-policy.json
mcli admin user add local conceptflowai-runtime conceptflowai-object-runtime-secret
mcli admin policy attach local conceptflowai-runtime --user conceptflowai-runtime

printf '%s\n' 'Private, versioned object bucket and restricted application identities are ready.'
