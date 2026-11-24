#!/bin/sh
set -eu

cd "$(dirname "$0")/../.."

dotenv=/dev/null
if [ -f .env ]; then
    dotenv=.env
fi
openai_profile=

compose() {
    if [ -n "${CFA_DEV_AI_NODE_MODEL:-}" ]; then
        set -- -f infra/compose/contributor-ai-node.yml "$@"
    fi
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
    if [ "$openai_profile" = enabled ] || [ -n "${CFA_DEV_AI_NODE_MODEL:-}" ]; then
        # Use Compose's .env parsing and shell precedence without printing the key.
        # Only the digest enters the running service's configuration.
        credential_hash=$(docker compose --env-file "$dotenv" -f - config --hash=credential <<'EOF'
services:
  credential:
    image: scratch
    environment:
      - OPENAI_API_KEY
EOF
        )
        CFA_DEV_OPENAI_KEY_REVISION=${credential_hash#credential }
        export CFA_DEV_OPENAI_KEY_REVISION
    fi
    if [ "$openai_profile" != enabled ]; then
        # Compose can retain services that are defined under an inactive profile.
        compose --profile openai rm --stop --force planning
    fi
    "$compose_command" up --no-build --wait --remove-orphans "$@"
    printf '\nOpen http://localhost:8000/app/\n'
}

require_local_images() {
    if ! docker image inspect "$@" >/dev/null; then
        printf 'Contributor images are missing. Rerun without --no-build.\n' >&2
        exit 1
    fi
}

action=${1:-up}
if [ "$#" -gt 0 ]; then
    shift
fi

build_images=true
case "$action" in
    up|up-python)
        for option do
            case "$option" in
                --no-build|--no-build=true) build_images=false ;;
                --) break ;;
            esac
        done
        ;;
esac

case "$action" in
    up|up-python|logs|ps|restart)
        # The rendered API configuration contains only the public marker.
        config=$(compose config --format json)
        if [ -n "${CFA_DEV_AI_NODE_MODEL:-}" ] &&
            ! printf '%s\n' "$config" | grep -Eq '"OPENAI_API_KEY"[[:space:]]*:[[:space:]]*"worker-only"'; then
            printf 'Set OPENAI_API_KEY in the root .env to run AI Nodes.\n' >&2
            exit 1
        fi
        if printf '%s\n' "$config" | grep -Eq '"OPENAI_API_KEY"[[:space:]]*:[[:space:]]*"worker-only"' &&
            ! printf '%s\n' "$config" |
                grep -Eiq '"PLANNING_(ENABLED|EXTERNAL_PROCESSING_ALLOWED)"[[:space:]]*:[[:space:]]*"(0|false|f|no|n|off)"'; then
            openai_profile=enabled
        fi
        ;;
esac

case "$action" in
    up)
        if [ "$build_images" = true ]; then
            compose build web
        else
            require_local_images conceptflowai-contributor:local
        fi
        start compose "$@"
        ;;
    up-python)
        runner_image=conceptflowai-contributor-python:local
        if [ "$build_images" = true ]; then
            docker build -f infra/images/python-function.Dockerfile -t "$runner_image" .
        else
            require_local_images conceptflowai-contributor:local conceptflowai-contributor-broker:local "$runner_image"
        fi
        CFA_SANDBOX_IMAGE_ID=$(docker image inspect "$runner_image" --format '{{.Id}}')
        export CFA_SANDBOX_IMAGE_ID
        if [ "$build_images" = true ]; then
            compose_python build web sandbox
        fi
        start compose_python "$@"
        ;;
    check)
        compose build web
        compose run --rm --no-deps checks
        ;;
    down)
        compose --profile openai --profile checks down --remove-orphans "$@"
        ;;
    *)
        compose "$action" "$@"
        ;;
esac
