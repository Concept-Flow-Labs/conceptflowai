#!/bin/sh
set -eu

cd "$(dirname "$0")/../.."

dotenv=/dev/null
if [ -f .env ]; then
    dotenv=.env
fi
openai_profile=

compose() {
    if [ "$openai_profile" = enabled ]; then
        set -- --profile openai "$@"
    fi
    docker compose --env-file "$dotenv" -f infra/compose/contributor.yml --profile identity "$@"
}

compose_python() {
    compose -f infra/compose/contributor-python.yml "$@"
}

start() {
    compose_command=$1
    shift
    previous_planner=
    if [ "$openai_profile" = enabled ]; then
        previous_planner=$("$compose_command" ps --all --quiet planning)
    fi
    "$compose_command" up --no-build --wait --remove-orphans "$@"
    if [ -n "$previous_planner" ] && [ "$("$compose_command" ps --quiet planning)" = "$previous_planner" ]; then
        # Compose keeps the existing container when only the secret's contents change.
        "$compose_command" up --no-build --no-deps --wait --force-recreate planning
    fi
}

action=${1:-up}
if [ "$#" -gt 0 ]; then
    shift
fi

case "$action" in
    up|up-python|logs|ps|restart)
        # The rendered API configuration contains only the public marker.
        config=$(compose config --format json)
        if printf '%s\n' "$config" | grep -Eq '"OPENAI_API_KEY"[[:space:]]*:[[:space:]]*"worker-only"' &&
            ! printf '%s\n' "$config" |
                grep -Eiq '"PLANNING_(ENABLED|EXTERNAL_PROCESSING_ALLOWED)"[[:space:]]*:[[:space:]]*"(0|false|f|no|n|off)"'; then
            openai_profile=enabled
        fi
        ;;
esac

case "$action" in
    up)
        compose build web
        start compose "$@"
        printf '\nOpen http://localhost:8000/app/\n'
        ;;
    up-python)
        docker build -f infra/images/python-function.Dockerfile -t conceptflowai-contributor-python:local .
        CFA_SANDBOX_IMAGE_ID=$(docker image inspect conceptflowai-contributor-python:local --format '{{.Id}}')
        export CFA_SANDBOX_IMAGE_ID
        compose_python build web sandbox
        start compose_python "$@"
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
