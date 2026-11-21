#!/bin/sh
set -eu

cd "$(dirname "$0")/../.."

compose() {
    docker compose --env-file /dev/null -f infra/compose/contributor.yml --profile identity "$@"
}

compose_python() {
    compose -f infra/compose/contributor-python.yml "$@"
}

action=${1:-up}
if [ "$#" -gt 0 ]; then
    shift
fi

case "$action" in
    up)
        compose build web
        compose up --no-build --wait --remove-orphans "$@"
        printf '\nOpen http://localhost:8000/app/\n'
        ;;
    up-python)
        docker build -f infra/images/python-function.Dockerfile -t conceptflowai-contributor-python:local .
        CFA_SANDBOX_IMAGE_ID=$(docker image inspect conceptflowai-contributor-python:local --format '{{.Id}}')
        export CFA_SANDBOX_IMAGE_ID
        compose_python build web sandbox
        compose_python up --no-build --wait --remove-orphans "$@"
        printf '\nOpen http://localhost:8000/app/\n'
        ;;
    check)
        compose build web
        compose run --rm --no-deps checks
        ;;
    down)
        compose down --remove-orphans "$@"
        ;;
    *)
        compose "$action" "$@"
        ;;
esac
