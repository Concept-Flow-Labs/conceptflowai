export interface paths {
    "/api/v1/artifacts/uploads": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Reserve */
        post: operations["reserve_api_v1_artifacts_uploads_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/artifacts/{artifact_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Metadata */
        get: operations["metadata_api_v1_artifacts__artifact_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/artifacts/{artifact_id}/complete": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Complete */
        post: operations["complete_api_v1_artifacts__artifact_id__complete_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/artifacts/{artifact_id}/download": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Download */
        get: operations["download_api_v1_artifacts__artifact_id__download_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/artifacts/{artifact_id}/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Preview */
        get: operations["preview_api_v1_artifacts__artifact_id__preview_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/callback": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Callback */
        get: operations["callback_api_v1_auth_callback_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/login": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Login */
        get: operations["login_api_v1_auth_login_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/logout": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Logout */
        post: operations["logout_api_v1_auth_logout_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/session": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Session */
        get: operations["session_api_v1_auth_session_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/capabilities": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Capabilities */
        get: operations["capabilities_api_v1_capabilities_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connection-imports/{job_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Job */
        get: operations["job_api_v1_connection_imports__job_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connection-imports/{job_id}/cancel": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Cancel */
        post: operations["cancel_api_v1_connection_imports__job_id__cancel_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connection-imports/{job_id}/files": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Files */
        get: operations["files_api_v1_connection_imports__job_id__files_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connections/{connection_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Connection */
        get: operations["connection_api_v1_connections__connection_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connections/{connection_id}/activate": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Activate */
        post: operations["activate_api_v1_connections__connection_id__activate_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connections/{connection_id}/imports": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Imports */
        get: operations["imports_api_v1_connections__connection_id__imports_get"];
        put?: never;
        /** Import Files */
        post: operations["import_files_api_v1_connections__connection_id__imports_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connections/{connection_id}/pause": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Pause */
        post: operations["pause_api_v1_connections__connection_id__pause_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connections/{connection_id}/polls": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Polls */
        get: operations["polls_api_v1_connections__connection_id__polls_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connections/{connection_id}/revoke": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Revoke */
        post: operations["revoke_api_v1_connections__connection_id__revoke_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connector-catalog": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Catalog */
        get: operations["catalog_api_v1_connector_catalog_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/connectors/oauth/callback": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Callback */
        get: operations["callback_api_v1_connectors_oauth_callback_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/deliveries/{effect_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Detail */
        get: operations["detail_api_v1_deliveries__effect_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/deliveries/{effect_id}/attempts": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Attempts */
        get: operations["attempts_api_v1_deliveries__effect_id__attempts_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/deliveries/{effect_id}/cancel": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Cancel */
        post: operations["cancel_api_v1_deliveries__effect_id__cancel_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/deliveries/{effect_id}/decision": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Decide */
        post: operations["decide_api_v1_deliveries__effect_id__decision_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/deliveries/{effect_id}/events": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Events */
        get: operations["events_api_v1_deliveries__effect_id__events_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/deliveries/{effect_id}/reconcile": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Reconcile */
        post: operations["reconcile_api_v1_deliveries__effect_id__reconcile_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/deliveries/{effect_id}/retry": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Retry */
        post: operations["retry_api_v1_deliveries__effect_id__retry_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/delivery/standing-authorizations/{authorization_id}/revoke": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Revoke */
        post: operations["revoke_api_v1_delivery_standing_authorizations__authorization_id__revoke_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/hooks/{trigger_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Hook */
        post: operations["hook_api_v1_hooks__trigger_id__post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/input-collections/{collection_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Collection */
        get: operations["collection_api_v1_input_collections__collection_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/input-collections/{collection_id}/items": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Items */
        get: operations["items_api_v1_input_collections__collection_id__items_get"];
        put?: never;
        /** Enroll */
        post: operations["enroll_api_v1_input_collections__collection_id__items_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/input-collections/{collection_id}/pause": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Pause Collection */
        post: operations["pause_collection_api_v1_input_collections__collection_id__pause_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/input-collections/{collection_id}/resume": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Resume Collection */
        post: operations["resume_collection_api_v1_input_collections__collection_id__resume_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/input-items/{item_id}/release": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Release */
        post: operations["release_api_v1_input_items__item_id__release_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/planning/jobs/{job_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Job */
        get: operations["job_api_v1_planning_jobs__job_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/planning/jobs/{job_id}/apply": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Apply */
        post: operations["apply_api_v1_planning_jobs__job_id__apply_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/planning/jobs/{job_id}/cancel": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Cancel */
        post: operations["cancel_api_v1_planning_jobs__job_id__cancel_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/planning/jobs/{job_id}/clarify": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Clarify */
        post: operations["clarify_api_v1_planning_jobs__job_id__clarify_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/planning/providers": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Providers */
        get: operations["providers_api_v1_planning_providers_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runs/{run_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get */
        get: operations["get_api_v1_runs__run_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runs/{run_id}/cancel": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Cancel */
        post: operations["cancel_api_v1_runs__run_id__cancel_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runs/{run_id}/deliveries": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Deliveries */
        get: operations["deliveries_api_v1_runs__run_id__deliveries_get"];
        put?: never;
        /** Prepare */
        post: operations["prepare_api_v1_runs__run_id__deliveries_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runs/{run_id}/events": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Events */
        get: operations["events_api_v1_runs__run_id__events_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runs/{run_id}/result/{format}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Download Result */
        get: operations["download_result_api_v1_runs__run_id__result__format__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runs/{run_id}/resume": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Resume */
        post: operations["resume_api_v1_runs__run_id__resume_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runs/{run_id}/steps": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Steps */
        get: operations["steps_api_v1_runs__run_id__steps_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runs/{run_id}/steps/{step_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Step */
        get: operations["step_api_v1_runs__run_id__steps__step_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/runs/{run_id}/steps/{step_id}/action-input": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Action Input */
        get: operations["action_input_api_v1_runs__run_id__steps__step_id__action_input_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/schedules/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Preview */
        post: operations["preview_api_v1_schedules_preview_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/schedules/{binding_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Schedule */
        get: operations["schedule_api_v1_schedules__binding_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/schedules/{binding_id}/activate": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Activate */
        post: operations["activate_api_v1_schedules__binding_id__activate_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/schedules/{binding_id}/occurrences": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Occurrences */
        get: operations["occurrences_api_v1_schedules__binding_id__occurrences_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/schedules/{binding_id}/pause": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Pause */
        post: operations["pause_api_v1_schedules__binding_id__pause_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/templates": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Templates */
        get: operations["templates_api_v1_templates_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/templates/{template_version_id}/instantiate": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Instantiate Template */
        post: operations["instantiate_template_api_v1_templates__template_version_id__instantiate_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/triggers/{trigger_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get */
        get: operations["get_api_v1_triggers__trigger_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/triggers/{trigger_id}/activate": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Activate */
        post: operations["activate_api_v1_triggers__trigger_id__activate_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/triggers/{trigger_id}/pause": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Pause */
        post: operations["pause_api_v1_triggers__trigger_id__pause_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/triggers/{trigger_id}/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Preview */
        get: operations["preview_api_v1_triggers__trigger_id__preview_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/triggers/{trigger_id}/revoke": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Revoke */
        post: operations["revoke_api_v1_triggers__trigger_id__revoke_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Metadata */
        get: operations["metadata_api_v1_workflows__workflow_id__get"];
        put?: never;
        post?: never;
        /** Delete */
        delete: operations["delete_api_v1_workflows__workflow_id__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/archive": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Archive */
        post: operations["archive_api_v1_workflows__workflow_id__archive_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/delivery/standing-authorizations": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Standing */
        get: operations["standing_api_v1_workflows__workflow_id__delivery_standing_authorizations_get"];
        put?: never;
        /** Create Standing */
        post: operations["create_standing_api_v1_workflows__workflow_id__delivery_standing_authorizations_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/draft": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Draft */
        get: operations["draft_api_v1_workflows__workflow_id__draft_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /** Edit */
        patch: operations["edit_api_v1_workflows__workflow_id__draft_patch"];
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/export": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Export */
        get: operations["export_api_v1_workflows__workflow_id__export_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/functions/{node_id}/test": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Test Function */
        post: operations["test_function_api_v1_workflows__workflow_id__functions__node_id__test_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/preflight": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Preflight */
        post: operations["preflight_api_v1_workflows__workflow_id__preflight_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/preview-run": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Preview */
        post: operations["preview_api_v1_workflows__workflow_id__preview_run_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/publish": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Publish */
        post: operations["publish_api_v1_workflows__workflow_id__publish_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/revisions": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** History */
        get: operations["history_api_v1_workflows__workflow_id__revisions_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/revisions/{revision}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Revision */
        get: operations["revision_api_v1_workflows__workflow_id__revisions__revision__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/runs": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Library */
        get: operations["library_api_v1_workflows__workflow_id__runs_get"];
        put?: never;
        /** Accept */
        post: operations["accept_api_v1_workflows__workflow_id__runs_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/triggers": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Listing */
        get: operations["listing_api_v1_workflows__workflow_id__triggers_get"];
        put?: never;
        /** Create */
        post: operations["create_api_v1_workflows__workflow_id__triggers_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/unarchive": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Unarchive */
        post: operations["unarchive_api_v1_workflows__workflow_id__unarchive_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workflows/{workflow_id}/validate": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Validate */
        post: operations["validate_api_v1_workflows__workflow_id__validate_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Workspaces */
        get: operations["workspaces_api_v1_workspaces_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Workspace */
        get: operations["workspace_api_v1_workspaces__workspace_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/connections": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Connections */
        get: operations["connections_api_v1_workspaces__workspace_id__connections_get"];
        put?: never;
        /** Create */
        post: operations["create_api_v1_workspaces__workspace_id__connections_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/connections/providers": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Providers */
        get: operations["providers_api_v1_workspaces__workspace_id__connections_providers_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/deletion": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Status */
        get: operations["status_api_v1_workspaces__workspace_id__deletion_get"];
        put?: never;
        /** Request Deletion */
        post: operations["request_deletion_api_v1_workspaces__workspace_id__deletion_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/deletion-plan": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Plan */
        get: operations["plan_api_v1_workspaces__workspace_id__deletion_plan_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/delivery/policies": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Setup */
        get: operations["setup_api_v1_workspaces__workspace_id__delivery_policies_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/functions/test": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Test Unsaved Function */
        post: operations["test_unsaved_function_api_v1_workspaces__workspace_id__functions_test_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/input-collections": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Collections */
        get: operations["collections_api_v1_workspaces__workspace_id__input_collections_get"];
        put?: never;
        /** Create Collection */
        post: operations["create_collection_api_v1_workspaces__workspace_id__input_collections_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/notifications": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Inbox */
        get: operations["inbox_api_v1_workspaces__workspace_id__notifications_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/notifications/read": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Mark Read */
        post: operations["mark_read_api_v1_workspaces__workspace_id__notifications_read_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/planning/jobs": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Jobs */
        get: operations["jobs_api_v1_workspaces__workspace_id__planning_jobs_get"];
        put?: never;
        /** Create */
        post: operations["create_api_v1_workspaces__workspace_id__planning_jobs_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/preview-run": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Preview Unsaved */
        post: operations["preview_unsaved_api_v1_workspaces__workspace_id__preview_run_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/schedules": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Schedules */
        get: operations["schedules_api_v1_workspaces__workspace_id__schedules_get"];
        put?: never;
        /** Create Schedule */
        post: operations["create_schedule_api_v1_workspaces__workspace_id__schedules_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/usage": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Get Usage */
        get: operations["get_usage_api_v1_workspaces__workspace_id__usage_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/workflow-import-preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Preview Import */
        post: operations["preview_import_api_v1_workspaces__workspace_id__workflow_import_preview_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/workflow-imports": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Import Workflow */
        post: operations["import_workflow_api_v1_workspaces__workspace_id__workflow_imports_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace_id}/workflows": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Library */
        get: operations["library_api_v1_workspaces__workspace_id__workflows_get"];
        put?: never;
        /** Create */
        post: operations["create_api_v1_workspaces__workspace_id__workflows_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace}/connector-connections": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Connections */
        get: operations["connections_api_v1_workspaces__workspace__connector_connections_get"];
        put?: never;
        /** Create */
        post: operations["create_api_v1_workspaces__workspace__connector_connections_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace}/connector-connections/{connection_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Connection */
        get: operations["connection_api_v1_workspaces__workspace__connector_connections__connection_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace}/connector-connections/{connection_id}/oauth/start": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Start */
        post: operations["start_api_v1_workspaces__workspace__connector_connections__connection_id__oauth_start_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace}/connector-connections/{connection_id}/{action}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Transition */
        post: operations["transition_api_v1_workspaces__workspace__connector_connections__connection_id___action__post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace}/connector-effects": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Effects */
        get: operations["effects_api_v1_workspaces__workspace__connector_effects_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace}/connector-effects/{effect_id}/{action}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /** Decide */
        post: operations["decide_api_v1_workspaces__workspace__connector_effects__effect_id___action__post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/workspaces/{workspace}/connector-policies": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Policies */
        get: operations["policies_api_v1_workspaces__workspace__connector_policies_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/health/live": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Live */
        get: operations["live_health_live_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/health/ready": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /** Ready */
        get: operations["ready_health_ready_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
}
export type webhooks = Record<string, never>;
export interface components {
    schemas: {
        /** ActionInputView */
        ActionInputView: {
            /** Input Json */
            input_json: string;
            /** Node Id */
            node_id: string;
            /**
             * Workflow Id
             * Format: uuid
             */
            workflow_id: string;
        };
        /** AppliedPlanView */
        AppliedPlanView: {
            draft: components["schemas"]["DraftView"];
            job: components["schemas"]["PlanningJobView"];
            workflow: components["schemas"]["WorkflowView"];
        };
        /** ArtifactView */
        ArtifactView: {
            /** Error Code */
            error_code: string | null;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** File Name */
            file_name: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Media Type */
            media_type: string;
            /** Sha256 */
            sha256: string | null;
            /** Size Bytes */
            size_bytes: number;
            /** State */
            state: string;
            /**
             * Upload Expires At
             * Format: date-time
             */
            upload_expires_at: string;
            /** Validation Policy */
            validation_policy: string | null;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** AttemptView */
        AttemptView: {
            /** Attempt Number */
            attempt_number: number;
            /** Error Code */
            error_code: string | null;
            /** Error Details */
            error_details: {
                [key: string]: number;
            } | null;
            /** Finished At */
            finished_at: string | null;
            /** Input Digest */
            input_digest: string | null;
            /** Outcome */
            outcome: string;
            /**
             * Started At
             * Format: date-time
             */
            started_at: string;
        };
        /** Capabilities */
        Capabilities: {
            /** Artifact Media Types */
            artifact_media_types: string[];
            /**
             * Deployment Profile
             * @default local_foundation
             * @enum {string}
             */
            deployment_profile: "local_foundation" | "native_standalone";
            /** Executable Node Types */
            executable_node_types: string[];
            /** Expression Operators */
            expression_operators: string[];
            features: components["schemas"]["Features"];
            /** Graph Schema Versions */
            graph_schema_versions: string[];
            limits: components["schemas"]["Limits"];
            /** Model Providers */
            model_providers: string[];
        };
        /** CatalogDefinition */
        CatalogDefinition: {
            /**
             * Format
             * @default conceptflowai-connector-catalog-v1
             * @constant
             */
            format: "conceptflowai-connector-catalog-v1";
            /** Operations */
            operations: components["schemas"]["OperationDefinition"][];
            /** Providers */
            providers: components["schemas"]["ProviderDefinition"][];
            /**
             * Version
             * @default 1
             * @constant
             */
            version: 1;
        };
        /** ChangeView */
        ChangeView: {
            /** After */
            after: string | null;
            /** Before */
            before: string | null;
            /** Kind */
            kind: string;
            /** Label */
            label: string;
        };
        /** CheckIssue */
        CheckIssue: {
            /** Code */
            code: string;
            /** Column */
            column?: number | null;
            /** Line */
            line?: number | null;
            /** Message */
            message: string;
            /** Node Id */
            node_id?: string | null;
            /** Path */
            path: string;
        };
        /** ConnectionFileView */
        ConnectionFileView: {
            /**
             * Artifact Id
             * Format: uuid
             */
            artifact_id: string;
            /**
             * Collection Id
             * Format: uuid
             */
            collection_id: string;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error Code */
            error_code: string | null;
            /** File Name */
            file_name: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Input Item Id */
            input_item_id: string | null;
            /** Media Type */
            media_type: string;
            /** Sha256 */
            sha256: string;
            /** Size Bytes */
            size_bytes: number;
            /** State */
            state: string;
        };
        /** ConnectionImportView */
        ConnectionImportView: {
            /** Attempts */
            attempts: number;
            /**
             * Connection Id
             * Format: uuid
             */
            connection_id: string;
            /** Connection Version */
            connection_version: number;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Dispatched At */
            dispatched_at: string | null;
            /** Error Code */
            error_code: string | null;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** File Count */
            file_count: number;
            /** Finished At */
            finished_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            /** Poll Occurrence Id */
            poll_occurrence_id?: string | null;
            /** Request Allowance */
            request_allowance: number;
            /** Request Day */
            request_day: string | null;
            /** Reservation State */
            reservation_state: string;
            /** Retry Of Job Id */
            retry_of_job_id: string | null;
            /** Revocation Generation */
            revocation_generation: number;
            /** Scope Hash */
            scope_hash: string;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /** Total Bytes */
            total_bytes: number;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** ConnectionPollView */
        ConnectionPollView: {
            /**
             * Connection Id
             * Format: uuid
             */
            connection_id: string;
            /** Connection Version */
            connection_version: number;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Due From
             * Format: date-time
             */
            due_from: string;
            /** Error Code */
            error_code: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Job Id */
            job_id: string | null;
            /** Revocation Generation */
            revocation_generation: number;
            /**
             * Scheduled For
             * Format: date-time
             */
            scheduled_for: string;
            /** Scope Hash */
            scope_hash: string;
            /** Skipped Count */
            skipped_count: number;
            /** State */
            state: string;
        };
        /** ConnectionProviderView */
        ConnectionProviderView: {
            /** Account Identity */
            account_identity: string;
            /** Credential Version */
            credential_version: number;
            /** Daily Request Limit */
            daily_request_limit: number;
            /** Folder */
            folder: string;
            /** Grant Max Days */
            grant_max_days: number;
            /** Id */
            id: string;
            /** Label */
            label: string;
            /** Max Import Bytes */
            max_import_bytes: number;
            /** Max Messages Per Import */
            max_messages_per_import: number;
            /** Minimum Poll Minutes */
            minimum_poll_minutes: number | null;
            /** Minimum Poll Worst Case Requests Per Day */
            minimum_poll_worst_case_requests_per_day: number | null;
            /** Policy Hash */
            policy_hash: string;
            /**
             * Poll Quota Shared With Manual
             * @default true
             */
            poll_quota_shared_with_manual: boolean;
            /**
             * Provider
             * @default imap
             * @constant
             */
            provider: "imap";
            /** Request Allowance */
            request_allowance: number;
            /** Server */
            server: string;
            /** Source Identity */
            source_identity: string;
        };
        /** ConnectionView */
        ConnectionView: {
            /** Authorized At */
            authorized_at: string | null;
            /** Authorized Role */
            authorized_role: string;
            /**
             * Collection Id
             * Format: uuid
             */
            collection_id: string;
            /** Collection Policy Hash */
            collection_policy_hash: string;
            /** Collection Policy Version */
            collection_policy_version: number;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Credential Version */
            credential_version: number;
            /** Daily Request Limit */
            daily_request_limit: number;
            /** Error Code */
            error_code: string | null;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** Grant Max Days */
            grant_max_days: number;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Max Import Bytes */
            max_import_bytes: number;
            /** Max Messages Per Import */
            max_messages_per_import: number;
            /** Name */
            name: string;
            /** Next Poll At */
            next_poll_at?: string | null;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            /** Policy Hash */
            policy_hash: string;
            /** Policy Id */
            policy_id: string;
            /** Poll Every Minutes */
            poll_every_minutes?: number | null;
            /** Provider */
            provider: string;
            /** Replaces Connection Id */
            replaces_connection_id: string | null;
            /** Requests Per Operation */
            requests_per_operation: number;
            /** Revocation Generation */
            revocation_generation: number;
            /** Scope Hash */
            scope_hash: string;
            /** Source Identity */
            source_identity: string;
            /** Start Mode */
            start_mode: string;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** ConnectorConnectionView */
        ConnectorConnectionView: {
            /** Authorized At */
            authorized_at: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Credential Source */
            credential_source: string;
            /** Credential Version */
            credential_version: number;
            /** Daily Request Limit */
            daily_request_limit: number;
            /** Error Code */
            error_code: string | null;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** Grant Max Days */
            grant_max_days: number;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Max Requests */
            max_requests: number;
            /** Name */
            name: string;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            /** Permissions */
            permissions: {
                [key: string]: unknown;
            };
            /** Policy Hash */
            policy_hash: string;
            /** Policy Id */
            policy_id: string;
            /** Provider */
            provider: string;
            /** Revocation Generation */
            revocation_generation: number;
            /** Scope Hash */
            scope_hash: string;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /** Subject Hash */
            subject_hash: string | null;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** ConnectorConnectionsView */
        ConnectorConnectionsView: {
            /** Connections */
            connections: components["schemas"]["ConnectorConnectionView"][];
        };
        /** ConnectorEffectView */
        ConnectorEffectView: {
            /** Approved At */
            approved_at: string | null;
            /** Arguments */
            arguments: {
                [key: string]: unknown;
            };
            /** Broker Digest */
            broker_digest: string;
            /** Catalog Hash */
            catalog_hash: string;
            /**
             * Connection Id
             * Format: uuid
             */
            connection_id: string;
            /** Connection Version */
            connection_version: number;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Dispatched At */
            dispatched_at: string | null;
            /** Effect Kind */
            effect_kind: string;
            /** Error Code */
            error_code: string | null;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** Finished At */
            finished_at: string | null;
            /** Grant Generation */
            grant_generation: number;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Node Id */
            node_id: string;
            /** Operation Id */
            operation_id: string;
            /** Operation Version */
            operation_version: number;
            /** Output Schema */
            output_schema: {
                [key: string]: unknown;
            };
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            /** Policy Hash */
            policy_hash: string;
            /** Request Hash */
            request_hash: string;
            /** Result */
            result: unknown;
            /** Result Pointer */
            result_pointer: string;
            /**
             * Run Id
             * Format: uuid
             */
            run_id: string;
            /** Scope Hash */
            scope_hash: string;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /**
             * Step Id
             * Format: uuid
             */
            step_id: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** ConnectorEffectsView */
        ConnectorEffectsView: {
            /** Effects */
            effects: components["schemas"]["ConnectorEffectView"][];
        };
        /** ConnectorPoliciesView */
        ConnectorPoliciesView: {
            /** Policies */
            policies: {
                [key: string]: unknown;
            }[];
        };
        /** CreatedJsonTriggerView */
        CreatedJsonTriggerView: {
            /** Authorized At */
            authorized_at: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Definition Hash */
            definition_hash: string;
            /** Error Code */
            error_code: string | null;
            /** Execution Hash */
            execution_hash: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Input Schema Hash */
            input_schema_hash: string;
            /** Inputs */
            inputs: {
                [key: string]: unknown;
            };
            /**
             * Kind
             * @enum {string}
             */
            kind: "webhook" | "timer";
            /** Max Active Runs */
            max_active_runs: number;
            /** Max Artifact Bytes */
            max_artifact_bytes: number;
            /** Misfire Grace Seconds */
            misfire_grace_seconds: number;
            /** Name */
            name: string;
            /** Next Due At */
            next_due_at: string | null;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            recurrence: components["schemas"]["Recurrence"] | null;
            /** Revision */
            revision: number;
            /** Run Timeout Seconds */
            run_timeout_seconds: number;
            /** Scope Hash */
            scope_hash: string;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /** Webhook Token */
            webhook_token: string | null;
            /**
             * Workflow Id
             * Format: uuid
             */
            workflow_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** CreatedWorkflow */
        CreatedWorkflow: {
            draft: components["schemas"]["DraftView"];
            workflow: components["schemas"]["WorkflowView"];
        };
        /** DeliveryAttemptView */
        DeliveryAttemptView: {
            /** Dispatch Started At */
            dispatch_started_at: string | null;
            /**
             * Effect Id
             * Format: uuid
             */
            effect_id: string;
            /** Finished At */
            finished_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Kind */
            kind: string;
            /** Number */
            number: number;
            /** Provider Message Id */
            provider_message_id: string | null;
            /** Provider Request Id */
            provider_request_id: string | null;
            /** Receipt */
            receipt: {
                [key: string]: unknown;
            } | null;
            /**
             * Started At
             * Format: date-time
             */
            started_at: string;
            /** State */
            state: string;
        };
        /** DeliveryEffectView */
        DeliveryEffectView: {
            /**
             * Approval Expires At
             * Format: date-time
             */
            approval_expires_at: string;
            /**
             * Artifact Expires At
             * Format: date-time
             */
            artifact_expires_at: string;
            /**
             * Artifact Id
             * Format: uuid
             */
            artifact_id: string;
            /** Artifact Sha256 */
            artifact_sha256: string;
            /** Attempts */
            attempts: number;
            /** Cancel Requested */
            cancel_requested: boolean;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error Code */
            error_code: string | null;
            /** Execution Hash */
            execution_hash: string;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** Finished At */
            finished_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Max Attempts */
            max_attempts: number;
            payload: components["schemas"]["DeliveryPayloadView"];
            /** Payload Hash */
            payload_hash: string;
            /** Provider */
            provider: string;
            /**
             * Recipient Binding Id
             * Format: uuid
             */
            recipient_binding_id: string;
            /** Reconcile Requested */
            reconcile_requested: boolean;
            /** Reconciliation Attempts */
            reconciliation_attempts: number;
            /** Revision */
            revision: number;
            /**
             * Run Id
             * Format: uuid
             */
            run_id: string;
            /** Sender Identity Hash */
            sender_identity_hash: string;
            /** Standing Authorization Id */
            standing_authorization_id: string | null;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /** Template Version */
            template_version: string;
            /**
             * Workflow Id
             * Format: uuid
             */
            workflow_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** DeliveryEventView */
        DeliveryEventView: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error Code */
            error_code: string | null;
            /** Event Type */
            event_type: string;
            /** Sequence */
            sequence: number;
            /** State */
            state: string;
        };
        /** DeliveryPayloadView */
        DeliveryPayloadView: {
            /** App Link */
            app_link: string;
            /** Attachments */
            attachments?: unknown[];
            /** Created At */
            created_at: string;
            /** Html Body */
            html_body?: null;
            /** Message Id */
            message_id: string;
            /** Recipient */
            recipient: string;
            /** Sender */
            sender: string;
            /** Subject */
            subject: string;
            /** Template Version */
            template_version: string;
            /** Text Body */
            text_body: string;
        };
        /** DeliveryProviderView */
        DeliveryProviderView: {
            /** Available */
            available: boolean;
            /** Id */
            id: string;
            /** Label */
            label: string;
            /** Policy Version */
            policy_version: string;
            /** Profile */
            profile: string;
            /** Reason Code */
            reason_code: string | null;
            /** Sender */
            sender: string;
            /** Sender Identity Hash */
            sender_identity_hash: string;
            /** Template Version */
            template_version: string;
        };
        /** DeliverySetupView */
        DeliverySetupView: {
            /** Enabled */
            enabled: boolean;
            /** Providers */
            providers: components["schemas"]["DeliveryProviderView"][];
            /** Reason Code */
            reason_code: string | null;
            template: components["schemas"]["DeliveryTemplateView"];
            /** Verified Recipient */
            verified_recipient: string | null;
        };
        /** DeliveryTemplateView */
        DeliveryTemplateView: {
            /** App Link Pattern */
            app_link_pattern: string;
            /** Subject */
            subject: string;
            /** Text Body */
            text_body: string;
            /** Version */
            version: string;
        };
        /** @enum {string} */
        DependencyName: "database" | "redis" | "queue" | "object_store";
        /** @enum {string} */
        DependencyStatus: "ok" | "unavailable";
        /** DownloadView */
        DownloadView: {
            /** Expires In Seconds */
            expires_in_seconds: number;
            /** Url */
            url: string;
        };
        /** DraftView */
        DraftView: {
            /** Definition */
            definition: {
                [key: string]: unknown;
            };
            /** Definition Hash */
            definition_hash: string | null;
            /** Draft Edit Token */
            draft_edit_token: string;
            /** Execution Hash */
            execution_hash?: null;
            /** Impact Summary */
            impact_summary: string[];
            /** Issues */
            issues: {
                [key: string]: string;
            }[];
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /** Valid */
            valid: boolean;
            /**
             * Workflow Id
             * Format: uuid
             */
            workflow_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** Features */
        Features: {
            /**
             * Ai Planning
             * @default false
             */
            ai_planning: boolean;
            /**
             * Artifacts
             * @default false
             */
            artifacts: boolean;
            /**
             * Billing
             * @default false
             */
            billing: boolean;
            /**
             * Connections
             * @default false
             */
            connections: boolean;
            /**
             * Connector Catalog
             * @default true
             */
            connector_catalog: boolean;
            /**
             * Connectors
             * @default false
             */
            connectors: boolean;
            /**
             * Custom Python
             * @default false
             */
            custom_python: boolean;
            /**
             * Execution
             * @default false
             */
            execution: boolean;
            /**
             * Identity
             * @default false
             */
            identity: boolean;
            /**
             * Json Triggers
             * @default false
             */
            json_triggers: boolean;
            /**
             * Live Email
             * @default false
             */
            live_email: boolean;
            /**
             * Private Network
             * @default false
             */
            private_network: boolean;
            /**
             * Schedules
             * @default false
             */
            schedules: boolean;
            /**
             * Team Sharing
             * @default false
             */
            team_sharing: boolean;
            /**
             * Webhooks
             * @default false
             */
            webhooks: boolean;
            /**
             * Workflow Persistence
             * @default false
             */
            workflow_persistence: boolean;
            /**
             * Workspace Deletion Requests
             * @default false
             */
            workspace_deletion_requests: boolean;
        };
        /** HTTPValidationError */
        HTTPValidationError: {
            /** Detail */
            detail?: components["schemas"]["ValidationError"][];
        };
        /** ImportPreviewView */
        ImportPreviewView: {
            /** Description */
            description: string;
            /** Document Hash */
            document_hash: string;
            /** Issues */
            issues: {
                [key: string]: string;
            }[];
            /** Name */
            name: string;
            /** Node Count */
            node_count: number;
            /** Ready For Report Editor */
            ready_for_report_editor: boolean;
            /** Required Inputs */
            required_inputs: string[];
            /** Warnings */
            warnings: string[];
        };
        /** InputCollectionView */
        InputCollectionView: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Header Row */
            header_row: number;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Max Size Bytes */
            max_size_bytes: number;
            /** Name */
            name: string;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            /** Policy Hash */
            policy_hash: string;
            /** Policy Version */
            policy_version: number;
            /** Required Columns */
            required_columns: string[];
            /** Sheet Name */
            sheet_name: string | null;
            /**
             * Source Format
             * @enum {string}
             */
            source_format: "csv" | "xlsx";
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** InputItemView */
        InputItemView: {
            /**
             * Artifact Id
             * Format: uuid
             */
            artifact_id: string;
            /** Artifact Sha256 */
            artifact_sha256: string;
            /** Artifact Size Bytes */
            artifact_size_bytes: number;
            /**
             * Collection Id
             * Format: uuid
             */
            collection_id: string;
            /** Columns */
            columns: string[];
            /** Consumed At */
            consumed_at: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error Code */
            error_code: string | null;
            /**
             * Finalized At
             * Format: date-time
             */
            finalized_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Media Type */
            media_type: string;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            /** Reserved Run Id */
            reserved_run_id: string | null;
            /** Row Count */
            row_count: number;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** JsonTriggerAdmissionView */
        JsonTriggerAdmissionView: {
            /** Execution Hash */
            execution_hash: string;
            /** Replayed */
            replayed: boolean;
            /** Revision */
            revision: number;
            /**
             * Run Id
             * Format: uuid
             */
            run_id: string;
            /** State */
            state: string;
        };
        /** JsonTriggerView */
        JsonTriggerView: {
            /** Authorized At */
            authorized_at: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Definition Hash */
            definition_hash: string;
            /** Error Code */
            error_code: string | null;
            /** Execution Hash */
            execution_hash: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Input Schema Hash */
            input_schema_hash: string;
            /** Inputs */
            inputs: {
                [key: string]: unknown;
            };
            /**
             * Kind
             * @enum {string}
             */
            kind: "webhook" | "timer";
            /** Max Active Runs */
            max_active_runs: number;
            /** Max Artifact Bytes */
            max_artifact_bytes: number;
            /** Misfire Grace Seconds */
            misfire_grace_seconds: number;
            /** Name */
            name: string;
            /** Next Due At */
            next_due_at: string | null;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            recurrence: components["schemas"]["Recurrence"] | null;
            /** Revision */
            revision: number;
            /** Run Timeout Seconds */
            run_timeout_seconds: number;
            /** Scope Hash */
            scope_hash: string;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workflow Id
             * Format: uuid
             */
            workflow_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** LibraryRunView */
        LibraryRunView: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Finished At */
            finished_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Revision */
            revision: number;
            /** State */
            state: string;
        };
        /** LifecycleView */
        LifecycleView: {
            /** Archived At */
            archived_at: string | null;
            /** Lifecycle Etag */
            lifecycle_etag: string;
            /**
             * Lifecycle State
             * @enum {string}
             */
            lifecycle_state: "ACTIVE" | "ARCHIVED";
            /** Lifecycle Version */
            lifecycle_version: number;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workflow Id
             * Format: uuid
             */
            workflow_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** Limits */
        Limits: {
            /** Graph Max Edges */
            graph_max_edges: number;
            /** Graph Max Nodes */
            graph_max_nodes: number;
            /** Run Active Timeout Seconds */
            run_active_timeout_seconds: number;
            /** Run Artifact Max Bytes */
            run_artifact_max_bytes: number;
            /** Runtime Max Active Runs */
            runtime_max_active_runs: number;
            /** Step Inline Json Max Bytes */
            step_inline_json_max_bytes: number;
            /** Table Max Rows */
            table_max_rows: number;
            /** Upload Max Bytes */
            upload_max_bytes: number;
        };
        /** Liveness */
        Liveness: {
            /**
             * Status
             * @default ok
             * @constant
             */
            status: "ok";
        };
        /** NotificationView */
        NotificationView: {
            /** Category */
            category: string;
            /** Error Code */
            error_code: string | null;
            /** Event Key */
            event_key: string;
            /**
             * Occurred At
             * Format: date-time
             */
            occurred_at: string;
            /** Read At */
            read_at: string | null;
            /** State */
            state: string;
            /** Target */
            target: string;
            /** Title */
            title: string;
        };
        /** NotificationsReadView */
        NotificationsReadView: {
            /** Marked */
            marked: number;
        };
        /** OAuthStartView */
        OAuthStartView: {
            /** Authorization Url */
            authorization_url: string;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
        };
        /** OccurrencePreview */
        OccurrencePreview: {
            /** Local Time */
            local_time: string;
            /**
             * Scheduled For
             * Format: date-time
             */
            scheduled_for: string;
        };
        /** OperationDefinition */
        OperationDefinition: {
            /** Auth Modes */
            auth_modes: string[];
            /**
             * Description
             * @default
             */
            description: string;
            /** Docs Url */
            docs_url: string;
            /**
             * Effect
             * @enum {string}
             */
            effect: "read" | "write";
            /**
             * Implementation State
             * @default contract
             * @enum {string}
             */
            implementation_state: "contract" | "implemented";
            /** Input Schema */
            input_schema: {
                [key: string]: unknown;
            };
            /** Label */
            label: string;
            limits?: components["schemas"]["OperationLimits"];
            /**
             * Oauth Scopes
             * @default []
             */
            oauth_scopes: string[];
            /** Operation Id */
            operation_id: string;
            /** Output Schema */
            output_schema: {
                [key: string]: unknown;
            };
            /** Pagination Notes */
            pagination_notes: string;
            /** Provider */
            provider: string;
            /** Replay Notes */
            replay_notes: string;
            /**
             * Resource Fields
             * @default []
             */
            resource_fields: string[];
            /**
             * Result Pointer
             * @default
             */
            result_pointer: string;
            /**
             * Scope Alternatives
             * @default []
             */
            scope_alternatives: string[][];
            /**
             * Token Kinds
             * @default []
             */
            token_kinds: string[];
            /**
             * Version
             * @default 1
             * @constant
             */
            version: 1;
        };
        /** OperationLimits */
        OperationLimits: {
            /**
             * Max Binary Bytes
             * @default 98304
             */
            max_binary_bytes: number;
            /**
             * Max Page Items
             * @default 100
             */
            max_page_items: number;
            /**
             * Max Requests
             * @default 1
             */
            max_requests: number;
            /**
             * Max Response Bytes
             * @default 262144
             */
            max_response_bytes: number;
            /**
             * Timeout Seconds
             * @default 30
             */
            timeout_seconds: number;
        };
        /** PlanningJobView */
        PlanningJobView: {
            /** Applied Draft Edit Token */
            applied_draft_edit_token: string | null;
            /** Applied Workflow Id */
            applied_workflow_id: string | null;
            /** Attempts */
            attempts: number;
            /** Charged Cost Microusd */
            charged_cost_microusd: number | null;
            /** Charged Tokens */
            charged_tokens: number;
            /** Cost Mode */
            cost_mode: string;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error Code */
            error_code: string | null;
            /** Finished At */
            finished_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Max Attempts */
            max_attempts: number;
            /** Model */
            model: string;
            /** Parent Job Id */
            parent_job_id: string | null;
            /** Policy Version */
            policy_version: string;
            /** Preview Source */
            preview_source?: string | null;
            /** Provider */
            provider: string;
            /** Reserved Cost Microusd */
            reserved_cost_microusd: number | null;
            /** Reserved Tokens */
            reserved_tokens: number;
            result: components["schemas"]["PlanningResultView"] | null;
            /** Result Hash */
            result_hash: string | null;
            /** Result Kind */
            result_kind: string | null;
            /**
             * Retain Until
             * Format: date-time
             */
            retain_until: string;
            /** Started At */
            started_at: string | null;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /** Target Workflow Id */
            target_workflow_id: string | null;
            /** Usage Anomaly */
            usage_anomaly: boolean;
            /**
             * Workflow Id
             * Format: uuid
             */
            workflow_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** PlanningModelView */
        PlanningModelView: {
            /** Id */
            id: string;
            /** Label */
            label: string;
        };
        /** PlanningProviderView */
        PlanningProviderView: {
            /** External Processing */
            external_processing: boolean;
            /** Id */
            id: string;
            /** Label */
            label: string;
            /** Models */
            models: components["schemas"]["PlanningModelView"][];
            /** Streaming */
            streaming: boolean;
            /** Structured Output */
            structured_output: boolean;
        };
        /** PlanningQuestion */
        PlanningQuestion: {
            /** Choices */
            choices: string[];
            /** Id */
            id: string;
            /** Label */
            label: string;
            /** Required */
            required: boolean;
        };
        /** PlanningResultView */
        PlanningResultView: {
            /** Assumptions */
            assumptions: string[];
            /** Blockers */
            blockers: string[];
            /** Capabilities Needed */
            capabilities_needed: string[];
            /**
             * Kind
             * @enum {string}
             */
            kind: "clarification" | "proposal" | "unsupported" | "explanation";
            proposal: components["schemas"]["ProposalView"] | null;
            /** Questions */
            questions: components["schemas"]["PlanningQuestion"][];
            /**
             * Response Schema Version
             * @default 1.0
             * @constant
             */
            response_schema_version: "1.0";
            /** Summary */
            summary: string;
        };
        /** PreflightView */
        PreflightView: {
            /** Execution Hash */
            execution_hash?: string | null;
            /**
             * Issue Count
             * @default 0
             */
            issue_count: number;
            /** Issues */
            issues: components["schemas"]["CheckIssue"][];
            /**
             * Issues Truncated
             * @default false
             */
            issues_truncated: boolean;
            /** Output */
            output?: unknown;
            /** Valid */
            valid: boolean;
        };
        /** PreviewView */
        PreviewView: {
            /**
             * Fold Policy
             * @default earlier
             * @constant
             */
            fold_policy: "earlier";
            /**
             * Gap Policy
             * @default skip
             * @constant
             */
            gap_policy: "skip";
            /**
             * Horizon
             * @default 1970–2100 UTC
             */
            horizon: string;
            /** Misfire Grace Seconds */
            misfire_grace_seconds: number;
            /** Occurrences */
            occurrences: components["schemas"]["OccurrencePreview"][];
        };
        /** ProposalView */
        ProposalView: {
            /** Changes */
            changes: components["schemas"]["ChangeView"][];
            /** Definition */
            definition: {
                [key: string]: unknown;
            };
            /** Definition Hash */
            definition_hash: string;
            /** Draft Edit Token */
            draft_edit_token: string | null;
            /**
             * Mode
             * @enum {string}
             */
            mode: "create" | "patch";
            /** Operations */
            operations: {
                [key: string]: unknown;
            }[];
        };
        /** ProviderDefinition */
        ProviderDefinition: {
            /** Auth Modes */
            auth_modes: string[];
            /** Default Base Url */
            default_base_url: string;
            /** Description */
            description: string;
            /** Docs Url */
            docs_url: string;
            /** Id */
            id: string;
            /** Label */
            label: string;
            /** Setup Notes */
            setup_notes: string;
        };
        /** Readiness */
        Readiness: {
            /** Checks */
            checks: {
                [key: string]: components["schemas"]["DependencyStatus"];
            };
            /**
             * Status
             * @enum {string}
             */
            status: "ready" | "not_ready";
        };
        /**
         * Recurrence
         * @description Strict discriminated JSON object; serialization contains only its fields.
         *
         *     Weekly weekday numbers follow datetime.weekday():0Monday through6Sunday.
         *     Monthly dates absent from a month are skipped, never clamped to month-end.
         */
        Recurrence: components["schemas"]["_Interval"] | components["schemas"]["_Daily"] | components["schemas"]["_Weekly"] | components["schemas"]["_Monthly"];
        /** RevisionView */
        RevisionView: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Definition */
            definition: {
                [key: string]: unknown;
            };
            /** Definition Hash */
            definition_hash: string;
            /**
             * Execution Available
             * @default false
             */
            execution_available: boolean;
            /** Execution Hash */
            execution_hash: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Pinned Dependencies */
            pinned_dependencies: {
                [key: string]: unknown;
            }[];
            /**
             * Publisher User Id
             * Format: uuid
             */
            publisher_user_id: string;
            /** Revision */
            revision: number;
            /**
             * Workflow Id
             * Format: uuid
             */
            workflow_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** RunEventView */
        RunEventView: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error Code */
            error_code: string | null;
            /** Event Type */
            event_type: string;
            /** Node Id */
            node_id: string | null;
            /** Sequence */
            sequence: number;
            /** State */
            state: string;
            /** Step Id */
            step_id: string | null;
        };
        /** RunSummary */
        RunSummary: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error Code */
            error_code: string | null;
            /** Execution Hash */
            execution_hash: string;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** Finished At */
            finished_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Revision */
            revision: number;
            /** Started At */
            started_at: string | null;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /** Workflow Id */
            workflow_id: string | null;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** RunView */
        RunView: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error Code */
            error_code: string | null;
            /** Execution Hash */
            execution_hash: string;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /** Finished At */
            finished_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Inputs */
            inputs: {
                [key: string]: unknown;
            };
            /** Outputs */
            outputs: {
                [key: string]: unknown;
            } | null;
            /** Presentation */
            presentation: {
                [key: string]: unknown;
            };
            /** Resumed From Run Id */
            resumed_from_run_id?: string | null;
            /** Revision */
            revision: number;
            /** Started At */
            started_at: string | null;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /** Workflow Id */
            workflow_id: string | null;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** ScheduleOccurrenceView */
        ScheduleOccurrenceView: {
            /**
             * Binding Id
             * Format: uuid
             */
            binding_id: string;
            /** Binding Version */
            binding_version: number;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error Code */
            error_code: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Item Id */
            item_id: string | null;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            /** Run Id */
            run_id: string | null;
            /**
             * Scheduled For
             * Format: date-time
             */
            scheduled_for: string;
            /** Skipped Count */
            skipped_count: number;
            /** State */
            state: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** ScheduleView */
        ScheduleView: {
            /** Authorized At */
            authorized_at: string | null;
            /**
             * Collection Id
             * Format: uuid
             */
            collection_id: string;
            /** Collection Policy Hash */
            collection_policy_hash: string;
            /** Collection Policy Version */
            collection_policy_version: number;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Error Code */
            error_code: string | null;
            /** Execution Hash */
            execution_hash: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Input Pointer */
            input_pointer: string;
            /** Max Active Runs */
            max_active_runs: number;
            /** Max Artifact Bytes */
            max_artifact_bytes: number;
            /** Misfire Grace Seconds */
            misfire_grace_seconds: number;
            /** Next Due At */
            next_due_at: string | null;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            recurrence: components["schemas"]["Recurrence"];
            /** Revision */
            revision: number;
            /** Run Timeout Seconds */
            run_timeout_seconds: number;
            /** Scope Hash */
            scope_hash: string;
            /** Source Node Id */
            source_node_id: string;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workflow Id
             * Format: uuid
             */
            workflow_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** SessionView */
        SessionView: {
            /** Csrf Token */
            csrf_token: string;
            /** Email */
            email: string | null;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /**
             * User Id
             * Format: uuid
             */
            user_id: string;
        };
        /** StandingAuthorizationView */
        StandingAuthorizationView: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Daily Limit */
            daily_limit: number;
            /** Execution Hash */
            execution_hash: string;
            /**
             * Expires At
             * Format: date-time
             */
            expires_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Max Uses */
            max_uses: number;
            /** Provider */
            provider: string;
            /** Recipient */
            recipient: string;
            /**
             * Recipient Binding Id
             * Format: uuid
             */
            recipient_binding_id: string;
            /** Revision */
            revision: number;
            /** Revoked At */
            revoked_at: string | null;
            /** Scope Hash */
            scope_hash: string;
            /** Sender */
            sender: string;
            /** Sender Identity Hash */
            sender_identity_hash: string;
            /** State Version */
            state_version: number;
            /** Template Version */
            template_version: string;
            /** Used Count */
            used_count: number;
            /**
             * Workflow Id
             * Format: uuid
             */
            workflow_id: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** StepDetailView */
        StepDetailView: {
            /** Attempts */
            attempts: number;
            /** Error Code */
            error_code: string | null;
            /** Error Details */
            error_details: {
                [key: string]: number;
            } | null;
            /** History */
            history: components["schemas"]["AttemptView"][];
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Node Id */
            node_id: string;
            /** Output */
            output: {
                [key: string]: unknown;
            } | null;
            /** State */
            state: string;
        };
        /** StepView */
        StepView: {
            /** Attempts */
            attempts: number;
            /** Error Code */
            error_code: string | null;
            /** Error Details */
            error_details: {
                [key: string]: number;
            } | null;
            /** Finished At */
            finished_at: string | null;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Node Id */
            node_id: string;
            /** Ordinal */
            ordinal: number;
            /** Started At */
            started_at: string | null;
            /** State */
            state: string;
        };
        /** TemplateDataRequirement */
        TemplateDataRequirement: {
            /**
             * Format
             * @enum {string}
             */
            format: "csv" | "xlsx";
            /** Header Row */
            header_row?: number | null;
            /** Input Name */
            input_name: string;
            /** Max Rows */
            max_rows: number;
            /** Notes */
            notes?: string[];
            /** Required Columns */
            required_columns: string[];
            /** Sheet Name */
            sheet_name?: string | null;
        };
        /** TemplateIssue */
        TemplateIssue: {
            /** Code */
            code: string;
            /** Message */
            message: string;
            /** Path */
            path: string;
        };
        /** TemplateNodeDependency */
        TemplateNodeDependency: {
            /** Contract Digest */
            contract_digest: string;
            /** Type */
            type: string;
            /** Type Version */
            type_version: string;
        };
        /** TemplateVersionView */
        TemplateVersionView: {
            /**
             * Compatibility
             * @enum {string}
             */
            compatibility: "ready" | "connection_required" | "incompatible";
            /** Data Requirements */
            data_requirements: components["schemas"]["TemplateDataRequirement"][];
            /** Description */
            description: string;
            /** Document Hash */
            document_hash: string;
            /** Is Latest */
            is_latest: boolean;
            /** Issues */
            issues: components["schemas"]["TemplateIssue"][];
            /** Name */
            name: string;
            /** Node Dependencies */
            node_dependencies: components["schemas"]["TemplateNodeDependency"][];
            /** Publisher */
            publisher: string;
            /** Ready For Report Editor */
            ready_for_report_editor: boolean;
            /** Required Inputs */
            required_inputs: string[];
            /** Required Services */
            required_services: string[];
            /** Template Id */
            template_id: string;
            /**
             * Template Version Id
             * Format: uuid
             */
            template_version_id: string;
            /** Version */
            version: string;
            /**
             * Visibility
             * @constant
             */
            visibility: "installation";
            /** Warnings */
            warnings: string[];
        };
        /** TriggerPreviewView */
        TriggerPreviewView: {
            /** Occurrences */
            occurrences: string[];
        };
        /** UploadView */
        UploadView: {
            artifact: components["schemas"]["ArtifactView"];
            /** Upload Headers */
            upload_headers: {
                [key: string]: string;
            };
            /**
             * Upload Method
             * @default PUT
             */
            upload_method: string;
            /** Upload Url */
            upload_url: string | null;
        };
        /** UsageLimits */
        UsageLimits: {
            /** Run Active Timeout Seconds */
            run_active_timeout_seconds: number;
            /** Run Artifact Max Bytes */
            run_artifact_max_bytes: number;
            /** Table Max Rows */
            table_max_rows: number;
            /** Upload Max Bytes */
            upload_max_bytes: number;
        };
        /** UsageMetric */
        UsageMetric: {
            /** Enabled */
            enabled: boolean;
            /** Enforced */
            enforced: boolean;
            /** Id */
            id: string;
            /** Known */
            known: boolean;
            /** Label */
            label: string;
            /** Limit */
            limit: number | null;
            /** Note */
            note: string;
            /** Remaining */
            remaining: number | null;
            /** Reserved */
            reserved: number;
            /**
             * Scope
             * @enum {string}
             */
            scope: "workspace" | "actor";
            /** Settled */
            settled: number;
            /**
             * Unit
             * @enum {string}
             */
            unit: "runs" | "tokens" | "microusd" | "notices" | "bytes" | "requests" | "imports";
        };
        /** UsageView */
        UsageView: {
            /** Blocked */
            blocked: boolean;
            /**
             * Generated At
             * Format: date-time
             */
            generated_at: string;
            limits: components["schemas"]["UsageLimits"];
            /** Metrics */
            metrics: components["schemas"]["UsageMetric"][];
            /**
             * Period End
             * Format: date-time
             */
            period_end: string;
            /**
             * Period Start
             * Format: date-time
             */
            period_start: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** ValidationError */
        ValidationError: {
            /** Context */
            ctx?: Record<string, never>;
            /** Input */
            input?: unknown;
            /** Location */
            loc: (string | number)[];
            /** Message */
            msg: string;
            /** Error Type */
            type: string;
        };
        /** WorkflowLibraryView */
        WorkflowLibraryView: {
            /** Archived At */
            archived_at: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Deletion Etag */
            deletion_etag: string;
            /** Description */
            description: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Lifecycle Etag */
            lifecycle_etag: string;
            /**
             * Lifecycle State
             * @enum {string}
             */
            lifecycle_state: "ACTIVE" | "ARCHIVED";
            /** Lifecycle Version */
            lifecycle_version: number;
            /** Name */
            name: string;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            /** Published Revision */
            published_revision: number | null;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
            /** Your Active Schedule Count */
            your_active_schedule_count: number;
            your_last_run: components["schemas"]["LibraryRunView"] | null;
        };
        /** WorkflowView */
        WorkflowView: {
            /** Archived At */
            archived_at: string | null;
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Deletion Etag */
            deletion_etag: string;
            /** Description */
            description: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Lifecycle Etag */
            lifecycle_etag: string;
            /**
             * Lifecycle State
             * @enum {string}
             */
            lifecycle_state: "ACTIVE" | "ARCHIVED";
            /** Lifecycle Version */
            lifecycle_version: number;
            /** Name */
            name: string;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            /** Published Revision */
            published_revision: number | null;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** WorkspaceDeletionPlanView */
        WorkspaceDeletionPlanView: {
            /** Active Work */
            active_work: {
                [key: string]: number;
            };
            /** Artifact Pin Count */
            artifact_pin_count: number;
            /**
             * Backup Retention Notice
             * @default
             */
            backup_retention_notice: string;
            /** Download Capability Max Seconds */
            download_capability_max_seconds: number;
            /** Lifecycle State */
            lifecycle_state: string;
            /** Lifecycle Version */
            lifecycle_version: number;
            /** Max Upload Capability Expires At */
            max_upload_capability_expires_at: string | null;
            /** Max Worker Deadline At */
            max_worker_deadline_at: string | null;
            /**
             * Observed At
             * Format: date-time
             */
            observed_at: string;
            /**
             * Outstanding Max Capability Expiry
             * Format: date-time
             */
            outstanding_max_capability_expiry: string;
            /** Plan Hash */
            plan_hash: string;
            /** Policy Version */
            policy_version: string;
            /** Record Counts */
            record_counts: {
                [key: string]: number;
            };
            /**
             * Request Enabled
             * @default false
             */
            request_enabled: boolean;
            /** Uncertain Effects */
            uncertain_effects: number;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
            /**
             * Workspace Name
             * @default
             */
            workspace_name: string;
        };
        /** WorkspaceDeletionView */
        WorkspaceDeletionView: {
            /**
             * Backup Retention Notice
             * @default
             */
            backup_retention_notice: string;
            /**
             * Generation
             * Format: uuid
             */
            generation: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Not Before
             * Format: date-time
             */
            not_before: string;
            /**
             * Owner User Id
             * Format: uuid
             */
            owner_user_id: string;
            /** Phase */
            phase: string;
            /** Plan Hash */
            plan_hash: string;
            /** Policy Version */
            policy_version: string;
            /**
             * Requested At
             * Format: date-time
             */
            requested_at: string;
            /** State */
            state: string;
            /** State Version */
            state_version: number;
            /**
             * Workspace Id
             * Format: uuid
             */
            workspace_id: string;
        };
        /** WorkspaceView */
        WorkspaceView: {
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /**
             * Lifecycle State
             * @default ACTIVE
             */
            lifecycle_state: string;
            /**
             * Lifecycle Version
             * @default 1
             */
            lifecycle_version: number;
            /** Name */
            name: string;
            /** Role */
            role: string;
        };
        /** _Daily */
        _Daily: {
            /**
             * @description discriminator enum property added by openapi-typescript
             * @enum {string}
             */
            kind: "daily";
            /** Local Time */
            local_time: string;
            /** Timezone */
            timezone: string;
        };
        /** _Interval */
        _Interval: {
            /**
             * Anchor
             * Format: date-time
             */
            anchor: string;
            /** Interval Minutes */
            interval_minutes: number;
            /**
             * @description discriminator enum property added by openapi-typescript
             * @enum {string}
             */
            kind: "interval";
            /** Timezone */
            timezone: string;
        };
        /** _Monthly */
        _Monthly: {
            /** Day Of Month */
            day_of_month: number;
            /**
             * @description discriminator enum property added by openapi-typescript
             * @enum {string}
             */
            kind: "monthly";
            /** Local Time */
            local_time: string;
            /** Timezone */
            timezone: string;
        };
        /** _Weekly */
        _Weekly: {
            /**
             * @description discriminator enum property added by openapi-typescript
             * @enum {string}
             */
            kind: "weekly";
            /** Local Time */
            local_time: string;
            /** Timezone */
            timezone: string;
            /** Weekdays */
            weekdays: number[];
        };
    };
    responses: never;
    parameters: never;
    requestBodies: never;
    headers: never;
    pathItems: never;
}
export type $defs = Record<string, never>;
export interface operations {
    reserve_api_v1_artifacts_uploads_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** File Name */
                    file_name: string;
                    /**
                     * Media Type
                     * @enum {string}
                     */
                    media_type: "text/csv" | "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
                    /** Sha256 */
                    sha256: string;
                    /** Size Bytes */
                    size_bytes: number;
                    /**
                     * Workspace Id
                     * Format: uuid
                     */
                    workspace_id: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["UploadView"];
                };
            };
        };
    };
    metadata_api_v1_artifacts__artifact_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                artifact_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ArtifactView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    complete_api_v1_artifacts__artifact_id__complete_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
            };
            path: {
                artifact_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ArtifactView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    download_api_v1_artifacts__artifact_id__download_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                artifact_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DownloadView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    preview_api_v1_artifacts__artifact_id__preview_get: {
        parameters: {
            query?: {
                sheet_name?: string | null;
                header_row?: number;
            };
            header?: never;
            path: {
                artifact_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    callback_api_v1_auth_callback_get: {
        parameters: {
            query?: {
                code?: string | null;
                state?: string | null;
                error?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    login_api_v1_auth_login_get: {
        parameters: {
            query?: {
                return_to?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    logout_api_v1_auth_logout_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
        };
    };
    session_api_v1_auth_session_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SessionView"];
                };
            };
        };
    };
    capabilities_api_v1_capabilities_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Capabilities"];
                };
            };
        };
    };
    job_api_v1_connection_imports__job_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                job_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionImportView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    cancel_api_v1_connection_imports__job_id__cancel_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                job_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionImportView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    files_api_v1_connection_imports__job_id__files_get: {
        parameters: {
            query?: {
                limit?: number;
            };
            header?: never;
            path: {
                job_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionFileView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    connection_api_v1_connections__connection_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                connection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    activate_api_v1_connections__connection_id__activate_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
            };
            path: {
                connection_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Scope Hash */
                    scope_hash: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    imports_api_v1_connections__connection_id__imports_get: {
        parameters: {
            query?: {
                limit?: number;
            };
            header?: never;
            path: {
                connection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionImportView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    import_files_api_v1_connections__connection_id__imports_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
                "Idempotency-Key": string;
            };
            path: {
                connection_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Retry Of Job Id */
                    retry_of_job_id?: string | null;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionImportView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    pause_api_v1_connections__connection_id__pause_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                connection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    polls_api_v1_connections__connection_id__polls_get: {
        parameters: {
            query?: {
                limit?: number;
            };
            header?: never;
            path: {
                connection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionPollView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    revoke_api_v1_connections__connection_id__revoke_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                connection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    catalog_api_v1_connector_catalog_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CatalogDefinition"];
                };
            };
        };
    };
    callback_api_v1_connectors_oauth_callback_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            303: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
        };
    };
    detail_api_v1_deliveries__effect_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                effect_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeliveryEffectView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    attempts_api_v1_deliveries__effect_id__attempts_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                effect_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeliveryAttemptView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    cancel_api_v1_deliveries__effect_id__cancel_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                effect_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeliveryEffectView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    decide_api_v1_deliveries__effect_id__decision_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
                "Idempotency-Key": string;
            };
            path: {
                effect_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Decision
                     * @enum {string}
                     */
                    decision: "approve" | "deny";
                    /** Payload Hash */
                    payload_hash: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeliveryEffectView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    events_api_v1_deliveries__effect_id__events_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                effect_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeliveryEventView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    reconcile_api_v1_deliveries__effect_id__reconcile_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                effect_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeliveryEffectView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    retry_api_v1_deliveries__effect_id__retry_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                effect_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeliveryEffectView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    revoke_api_v1_delivery_standing_authorizations__authorization_id__revoke_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                authorization_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["StandingAuthorizationView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    hook_api_v1_hooks__trigger_id__post: {
        parameters: {
            query?: never;
            header: {
                Authorization: string;
                "Idempotency-Key": string;
            };
            path: {
                trigger_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    [key: string]: unknown;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JsonTriggerAdmissionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    collection_api_v1_input_collections__collection_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                collection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InputCollectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    items_api_v1_input_collections__collection_id__items_get: {
        parameters: {
            query?: {
                limit?: number;
                after?: string | null;
                artifact_sha256?: string | null;
            };
            header?: never;
            path: {
                collection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InputItemView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    enroll_api_v1_input_collections__collection_id__items_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                collection_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Artifact Id
                     * Format: uuid
                     */
                    artifact_id: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InputItemView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    pause_collection_api_v1_input_collections__collection_id__pause_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                collection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InputCollectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    resume_collection_api_v1_input_collections__collection_id__resume_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                collection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InputCollectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    release_api_v1_input_items__item_id__release_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                item_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InputItemView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    job_api_v1_planning_jobs__job_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                job_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PlanningJobView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    apply_api_v1_planning_jobs__job_id__apply_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
            };
            path: {
                job_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Result Hash */
                    result_hash: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AppliedPlanView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    cancel_api_v1_planning_jobs__job_id__cancel_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                job_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PlanningJobView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    clarify_api_v1_planning_jobs__job_id__clarify_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                job_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Answers */
                    answers: {
                        /** Question Id */
                        question_id: string;
                        /** Value */
                        value: string;
                    }[];
                };
            };
        };
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PlanningJobView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    providers_api_v1_planning_providers_get: {
        parameters: {
            query?: {
                workspace_id?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PlanningProviderView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    get_api_v1_runs__run_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    cancel_api_v1_runs__run_id__cancel_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
            };
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    deliveries_api_v1_runs__run_id__deliveries_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeliveryEffectView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    prepare_api_v1_runs__run_id__deliveries_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Artifact Id */
                    artifact_id?: string | null;
                    /** Provider Id */
                    provider_id: string;
                    /** Standing Authorization Id */
                    standing_authorization_id?: string | null;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeliveryEffectView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    events_api_v1_runs__run_id__events_get: {
        parameters: {
            query?: {
                after?: number;
                limit?: number;
            };
            header?: never;
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunEventView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    download_result_api_v1_runs__run_id__result__format__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                run_id: string;
                format: "json" | "pdf" | "file";
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": string;
                    "application/octet-stream": string;
                    "application/pdf": string;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    resume_api_v1_runs__run_id__resume_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
                "If-Match": string;
            };
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    steps_api_v1_runs__run_id__steps_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                run_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["StepView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    step_api_v1_runs__run_id__steps__step_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                run_id: string;
                step_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["StepDetailView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    action_input_api_v1_runs__run_id__steps__step_id__action_input_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                run_id: string;
                step_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ActionInputView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    preview_api_v1_schedules_preview_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * After
                     * Format: date-time
                     */
                    after?: string;
                    /**
                     * Count
                     * @default 5
                     */
                    count?: number;
                    /**
                     * Recurrence
                     * @description Strict discriminated JSON object; serialization contains only its fields.
                     *
                     *     Weekly weekday numbers follow datetime.weekday():0Monday through6Sunday.
                     *     Monthly dates absent from a month are skipped, never clamped to month-end.
                     */
                    recurrence: {
                        /**
                         * Anchor
                         * Format: date-time
                         */
                        anchor: string;
                        /** Interval Minutes */
                        interval_minutes: number;
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "interval";
                        /** Timezone */
                        timezone: string;
                    } | {
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "daily";
                        /** Local Time */
                        local_time: string;
                        /** Timezone */
                        timezone: string;
                    } | {
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "weekly";
                        /** Local Time */
                        local_time: string;
                        /** Timezone */
                        timezone: string;
                        /** Weekdays */
                        weekdays: number[];
                    } | {
                        /** Day Of Month */
                        day_of_month: number;
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "monthly";
                        /** Local Time */
                        local_time: string;
                        /** Timezone */
                        timezone: string;
                    };
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PreviewView"];
                };
            };
        };
    };
    schedule_api_v1_schedules__binding_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                binding_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduleView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    activate_api_v1_schedules__binding_id__activate_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
            };
            path: {
                binding_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Scope Hash */
                    scope_hash: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduleView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    occurrences_api_v1_schedules__binding_id__occurrences_get: {
        parameters: {
            query?: {
                limit?: number;
                before?: string | null;
            };
            header?: never;
            path: {
                binding_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduleOccurrenceView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    pause_api_v1_schedules__binding_id__pause_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                binding_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduleView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    templates_api_v1_templates_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TemplateVersionView"][];
                };
            };
        };
    };
    instantiate_template_api_v1_templates__template_version_id__instantiate_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                template_version_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Name */
                    name: string;
                    /** Reviewed Hash */
                    reviewed_hash: string;
                    /**
                     * Workspace Id
                     * Format: uuid
                     */
                    workspace_id: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CreatedWorkflow"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    get_api_v1_triggers__trigger_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trigger_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JsonTriggerView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    activate_api_v1_triggers__trigger_id__activate_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
                "Idempotency-Key": string;
            };
            path: {
                trigger_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Scope Hash */
                    scope_hash: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JsonTriggerView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    pause_api_v1_triggers__trigger_id__pause_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
                "Idempotency-Key": string;
            };
            path: {
                trigger_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JsonTriggerView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    preview_api_v1_triggers__trigger_id__preview_get: {
        parameters: {
            query?: {
                count?: number;
            };
            header?: never;
            path: {
                trigger_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TriggerPreviewView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    revoke_api_v1_triggers__trigger_id__revoke_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
                "Idempotency-Key": string;
            };
            path: {
                trigger_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JsonTriggerView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    metadata_api_v1_workflows__workflow_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkflowView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    delete_api_v1_workflows__workflow_id__delete: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            204: {
                headers: {
                    [name: string]: unknown;
                };
                content?: never;
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    archive_api_v1_workflows__workflow_id__archive_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
                "Idempotency-Key": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LifecycleView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    standing_api_v1_workflows__workflow_id__delivery_standing_authorizations_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["StandingAuthorizationView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    create_standing_api_v1_workflows__workflow_id__delivery_standing_authorizations_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Allow Report Link Processing
                     * @constant
                     */
                    allow_report_link_processing: true;
                    /**
                     * Daily Limit
                     * @default 3
                     */
                    daily_limit?: number;
                    /** Execution Hash */
                    execution_hash: string;
                    /**
                     * Expires In Days
                     * @default 7
                     */
                    expires_in_days?: number;
                    /**
                     * Max Uses
                     * @default 5
                     */
                    max_uses?: number;
                    /** Provider Id */
                    provider_id: string;
                    /** Revision */
                    revision: number;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["StandingAuthorizationView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    draft_api_v1_workflows__workflow_id__draft_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DraftView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    edit_api_v1_workflows__workflow_id__draft_patch: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Operations */
                    operations: ({
                        /** Node */
                        node: {
                            [key: string]: unknown;
                        };
                        /**
                         * Op
                         * @constant
                         */
                        op: "add_node";
                    } | {
                        /** Node Id */
                        node_id: string;
                        /**
                         * Op
                         * @constant
                         */
                        op: "remove_node";
                    } | {
                        /** Changes */
                        changes: {
                            [key: string]: unknown;
                        };
                        /** Label */
                        label?: string | null;
                        /** Node Id */
                        node_id: string;
                        /**
                         * Op
                         * @constant
                         */
                        op: "update_node_config";
                    } | {
                        /** Node Id */
                        node_id: string;
                        /**
                         * Op
                         * @constant
                         */
                        op: "set_node_version";
                        /** Type Version */
                        type_version: string;
                    } | {
                        /** Binding */
                        binding: {
                            [key: string]: unknown;
                        };
                        /** Input Name */
                        input_name: string;
                        /** Node Id */
                        node_id: string;
                        /**
                         * Op
                         * @constant
                         */
                        op: "set_binding";
                    } | {
                        /** Input Name */
                        input_name: string;
                        /** Node Id */
                        node_id: string;
                        /**
                         * Op
                         * @constant
                         */
                        op: "remove_binding";
                    } | {
                        /** Alias */
                        alias: string;
                        /**
                         * Connection Id
                         * Format: uuid
                         */
                        connection_id: string;
                        /**
                         * Op
                         * @constant
                         */
                        op: "set_connection_binding";
                    } | {
                        /** Alias */
                        alias: string;
                        /**
                         * Op
                         * @constant
                         */
                        op: "remove_connection_binding";
                    } | {
                        /** From Node Id */
                        from_node_id: string;
                        /**
                         * Op
                         * @constant
                         */
                        op: "connect_control";
                        /** Port */
                        port: string;
                        /** To Node Id */
                        to_node_id: string;
                    } | {
                        /** From Node Id */
                        from_node_id: string;
                        /**
                         * Op
                         * @constant
                         */
                        op: "disconnect_control";
                        /** Port */
                        port: string;
                        /** To Node Id */
                        to_node_id: string;
                    } | {
                        /** Description */
                        description?: string | null;
                        /** Name */
                        name?: string | null;
                        /**
                         * Op
                         * @constant
                         */
                        op: "set_metadata";
                    } | {
                        /**
                         * Op
                         * @constant
                         */
                        op: "set_input_schema";
                        /** Schema */
                        schema: {
                            [key: string]: unknown;
                        };
                    } | {
                        /**
                         * Op
                         * @constant
                         */
                        op: "set_outputs";
                        /** Outputs */
                        outputs: {
                            [key: string]: unknown;
                        };
                    } | {
                        /**
                         * Op
                         * @constant
                         */
                        op: "set_policy";
                        /** Policy */
                        policy: {
                            [key: string]: unknown;
                        };
                    } | {
                        /**
                         * Op
                         * @constant
                         */
                        op: "set_layout";
                        /** Ui */
                        ui: {
                            [key: string]: unknown;
                        };
                    } | {
                        /** Node Id */
                        node_id: string;
                        /**
                         * Op
                         * @constant
                         */
                        op: "set_entry_node";
                    })[];
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DraftView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    export_api_v1_workflows__workflow_id__export_get: {
        parameters: {
            query?: {
                revision?: number | null;
            };
            header?: never;
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    test_function_api_v1_workflows__workflow_id__functions__node_id__test_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
            };
            path: {
                workflow_id: string;
                node_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Config */
                    config: {
                        [key: string]: unknown;
                    };
                    /** Inputs */
                    inputs: unknown;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PreflightView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    preflight_api_v1_workflows__workflow_id__preflight_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Inputs */
                    inputs?: {
                        [key: string]: unknown;
                    };
                    /** Revision */
                    revision: number;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PreflightView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    preview_api_v1_workflows__workflow_id__preview_run_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
                "If-Match": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Inputs */
                    inputs?: {
                        [key: string]: unknown;
                    };
                    /** Through Node Id */
                    through_node_id?: string | null;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    publish_api_v1_workflows__workflow_id__publish_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
                "Idempotency-Key": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RevisionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    history_api_v1_workflows__workflow_id__revisions_get: {
        parameters: {
            query?: {
                limit?: number;
                before?: number | null;
            };
            header?: never;
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RevisionView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    revision_api_v1_workflows__workflow_id__revisions__revision__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workflow_id: string;
                revision: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RevisionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    library_api_v1_workflows__workflow_id__runs_get: {
        parameters: {
            query?: {
                limit?: number;
                before?: string | null;
            };
            header?: never;
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunSummary"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    accept_api_v1_workflows__workflow_id__runs_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Inputs */
                    inputs?: {
                        [key: string]: unknown;
                    };
                    /** Revision */
                    revision: number;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    listing_api_v1_workflows__workflow_id__triggers_get: {
        parameters: {
            query?: {
                limit?: number;
            };
            header?: never;
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["JsonTriggerView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    create_api_v1_workflows__workflow_id__triggers_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Execution Hash */
                    execution_hash: string;
                    /** Inputs */
                    inputs?: {
                        [key: string]: unknown;
                    };
                    /**
                     * Kind
                     * @enum {string}
                     */
                    kind: "webhook" | "timer";
                    /** Name */
                    name: string;
                    recurrence?: ({
                        /**
                         * Anchor
                         * Format: date-time
                         */
                        anchor: string;
                        /** Interval Minutes */
                        interval_minutes: number;
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "interval";
                        /** Timezone */
                        timezone: string;
                    } | {
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "daily";
                        /** Local Time */
                        local_time: string;
                        /** Timezone */
                        timezone: string;
                    } | {
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "weekly";
                        /** Local Time */
                        local_time: string;
                        /** Timezone */
                        timezone: string;
                        /** Weekdays */
                        weekdays: number[];
                    } | {
                        /** Day Of Month */
                        day_of_month: number;
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "monthly";
                        /** Local Time */
                        local_time: string;
                        /** Timezone */
                        timezone: string;
                    }) | null;
                    /** Revision */
                    revision: number;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CreatedJsonTriggerView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    unarchive_api_v1_workflows__workflow_id__unarchive_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
                "Idempotency-Key": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LifecycleView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    validate_api_v1_workflows__workflow_id__validate_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
            };
            path: {
                workflow_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    workspaces_api_v1_workspaces_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceView"][];
                };
            };
        };
    };
    workspace_api_v1_workspaces__workspace_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    connections_api_v1_workspaces__workspace_id__connections_get: {
        parameters: {
            query?: {
                limit?: number;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    create_api_v1_workspaces__workspace_id__connections_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Collection Id
                     * Format: uuid
                     */
                    collection_id: string;
                    /** Collection Policy Hash */
                    collection_policy_hash: string;
                    /** Collection Policy Version */
                    collection_policy_version: number;
                    /**
                     * Grant Days
                     * @default 30
                     */
                    grant_days?: number;
                    /** Name */
                    name: string;
                    /** Policy Id */
                    policy_id: string;
                    /** Poll Every Minutes */
                    poll_every_minutes?: number | null;
                    /** Replaces Connection Id */
                    replaces_connection_id?: string | null;
                    /**
                     * Start Mode
                     * @default new_only
                     * @enum {string}
                     */
                    start_mode?: "new_only" | "existing";
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    providers_api_v1_workspaces__workspace_id__connections_providers_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectionProviderView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    status_api_v1_workspaces__workspace_id__deletion_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceDeletionView"] | null;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    request_deletion_api_v1_workspaces__workspace_id__deletion_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "If-Match": string;
                "Idempotency-Key": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Confirmation
                     * @constant
                     */
                    confirmation: "DELETE";
                    /** Plan Hash */
                    plan_hash: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceDeletionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    plan_api_v1_workspaces__workspace_id__deletion_plan_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkspaceDeletionPlanView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    setup_api_v1_workspaces__workspace_id__delivery_policies_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DeliverySetupView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    test_unsaved_function_api_v1_workspaces__workspace_id__functions_test_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Config */
                    config: {
                        [key: string]: unknown;
                    };
                    /** Inputs */
                    inputs: unknown;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PreflightView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    collections_api_v1_workspaces__workspace_id__input_collections_get: {
        parameters: {
            query?: {
                limit?: number;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InputCollectionView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    create_collection_api_v1_workspaces__workspace_id__input_collections_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Header Row
                     * @default 1
                     */
                    header_row?: number;
                    /**
                     * Max Size Bytes
                     * @default 26214400
                     */
                    max_size_bytes?: number;
                    /** Name */
                    name: string;
                    /**
                     * Required Columns
                     * @default []
                     */
                    required_columns?: string[];
                    /** Sheet Name */
                    sheet_name?: string | null;
                    /**
                     * Source Format
                     * @default csv
                     * @enum {string}
                     */
                    source_format?: "csv" | "xlsx";
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["InputCollectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    inbox_api_v1_workspaces__workspace_id__notifications_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["NotificationView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    mark_read_api_v1_workspaces__workspace_id__notifications_read_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Event Keys */
                    event_keys: string[];
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["NotificationsReadView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    jobs_api_v1_workspaces__workspace_id__planning_jobs_get: {
        parameters: {
            query?: {
                limit?: number;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PlanningJobView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    create_api_v1_workspaces__workspace_id__planning_jobs_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Allow External Processing
                     * @default false
                     */
                    allow_external_processing?: boolean;
                    /** Artifact Id */
                    artifact_id?: string | null;
                    /** Draft Edit Token */
                    draft_edit_token?: string | null;
                    /** Graph Mode */
                    graph_mode?: ("edit" | "insert") | null;
                    /** Graph Port */
                    graph_port?: string | null;
                    /**
                     * Header Row
                     * @default 1
                     */
                    header_row?: number;
                    /** Model */
                    model: string;
                    /** Node Id */
                    node_id?: string | null;
                    /** Prompt */
                    prompt: string;
                    /** Provider */
                    provider: string;
                    /**
                     * Purpose
                     * @default workflow
                     * @enum {string}
                     */
                    purpose?: "workflow" | "branching_workflow" | "workflow_authoring" | "python_function" | "python_source_review" | "python_requirements" | "guided_python_function";
                    /** Review Source */
                    review_source?: string | null;
                    /** Sheet Name */
                    sheet_name?: string | null;
                    /** Unsaved Definition */
                    unsaved_definition?: {
                        [key: string]: unknown;
                    } | null;
                    /** Workflow Id */
                    workflow_id?: string | null;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PlanningJobView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    preview_unsaved_api_v1_workspaces__workspace_id__preview_run_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Definition */
                    definition: {
                        [key: string]: unknown;
                    };
                    /** Inputs */
                    inputs?: {
                        [key: string]: unknown;
                    };
                    /** Through Node Id */
                    through_node_id?: string | null;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            202: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RunView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    schedules_api_v1_workspaces__workspace_id__schedules_get: {
        parameters: {
            query?: {
                limit?: number;
                workflow_id?: string | null;
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduleView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    create_schedule_api_v1_workspaces__workspace_id__schedules_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Collection Id
                     * Format: uuid
                     */
                    collection_id: string;
                    /** Collection Policy Version */
                    collection_policy_version: number;
                    /** Execution Hash */
                    execution_hash: string;
                    /**
                     * Recurrence
                     * @description Strict discriminated JSON object; serialization contains only its fields.
                     *
                     *     Weekly weekday numbers follow datetime.weekday():0Monday through6Sunday.
                     *     Monthly dates absent from a month are skipped, never clamped to month-end.
                     */
                    recurrence: {
                        /**
                         * Anchor
                         * Format: date-time
                         */
                        anchor: string;
                        /** Interval Minutes */
                        interval_minutes: number;
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "interval";
                        /** Timezone */
                        timezone: string;
                    } | {
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "daily";
                        /** Local Time */
                        local_time: string;
                        /** Timezone */
                        timezone: string;
                    } | {
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "weekly";
                        /** Local Time */
                        local_time: string;
                        /** Timezone */
                        timezone: string;
                        /** Weekdays */
                        weekdays: number[];
                    } | {
                        /** Day Of Month */
                        day_of_month: number;
                        /**
                         * Kind
                         * @constant
                         */
                        kind: "monthly";
                        /** Local Time */
                        local_time: string;
                        /** Timezone */
                        timezone: string;
                    };
                    /** Revision */
                    revision: number;
                    /**
                     * Workflow Id
                     * Format: uuid
                     */
                    workflow_id: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ScheduleView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    get_usage_api_v1_workspaces__workspace_id__usage_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["UsageView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    preview_import_api_v1_workspaces__workspace_id__workflow_import_preview_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Package Json */
                    package_json: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ImportPreviewView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    import_workflow_api_v1_workspaces__workspace_id__workflow_imports_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Name */
                    name: string;
                    /** Package Json */
                    package_json: string;
                    /** Reviewed Hash */
                    reviewed_hash: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CreatedWorkflow"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    library_api_v1_workspaces__workspace_id__workflows_get: {
        parameters: {
            query?: {
                limit?: number;
                before?: string | null;
                state?: "active" | "draft" | "unpublished" | "published" | "archived" | "all";
            };
            header?: never;
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["WorkflowLibraryView"][];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    create_api_v1_workspaces__workspace_id__workflows_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workspace_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Definition */
                    definition?: {
                        [key: string]: unknown;
                    } | null;
                    /**
                     * Description
                     * @default
                     */
                    description?: string;
                    /** Name */
                    name?: string | null;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CreatedWorkflow"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    connections_api_v1_workspaces__workspace__connector_connections_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectorConnectionsView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    create_api_v1_workspaces__workspace__connector_connections_post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
            };
            path: {
                workspace: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /**
                     * Credential Source
                     * @default operator
                     * @enum {string}
                     */
                    credential_source?: "operator" | "oauth";
                    /** Expires At */
                    expires_at?: string | null;
                    /** Name */
                    name: string;
                    /** Policy Id */
                    policy_id: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectorConnectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    connection_api_v1_workspaces__workspace__connector_connections__connection_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace: string;
                connection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectorConnectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    start_api_v1_workspaces__workspace__connector_connections__connection_id__oauth_start_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace: string;
                connection_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["OAuthStartView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    transition_api_v1_workspaces__workspace__connector_connections__connection_id___action__post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
                "If-Match": string;
            };
            path: {
                workspace: string;
                connection_id: string;
                action: "activate" | "pause" | "revoke";
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Expected Version */
                    expected_version: number;
                    /** Scope Hash */
                    scope_hash: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectorConnectionView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    effects_api_v1_workspaces__workspace__connector_effects_get: {
        parameters: {
            query?: {
                run_id?: string | null;
            };
            header?: never;
            path: {
                workspace: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectorEffectsView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    decide_api_v1_workspaces__workspace__connector_effects__effect_id___action__post: {
        parameters: {
            query?: never;
            header: {
                Origin: string;
                "X-CSRF-Token": string;
                "Idempotency-Key": string;
                "If-Match": string;
            };
            path: {
                workspace: string;
                effect_id: string;
                action: "approve" | "deny";
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": {
                    /** Expected Version */
                    expected_version: number;
                    /** Request Hash */
                    request_hash: string;
                };
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectorEffectView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    policies_api_v1_workspaces__workspace__connector_policies_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                workspace: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ConnectorPoliciesView"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    live_health_live_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Liveness"];
                };
            };
        };
    };
    ready_health_ready_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Readiness"];
                };
            };
            /** @description Service Unavailable */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["Readiness"];
                };
            };
        };
    };
}
