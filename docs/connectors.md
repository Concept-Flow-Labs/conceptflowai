# Workflow connectors

ConceptFlowAI includes a versioned catalog of **96 operations across 20 provider
families**. Open **Connectors → Operation catalog** to inspect the exact argument
and default result schemas, authentication, resource scope, pagination and replay
rules for each operation. A catalog entry marked **CONTRACT** is reviewable but
cannot execute; **AVAILABLE** means an implementation exists. It can appear while
the feature is disabled; the broker, optional driver and account still require
configuration and verification.

These connectors use typed JSON workflows. They can be combined with isolated
Python steps; they cannot be inserted into the file-to-PDF report profile. An
external service account, operator policy and active account grant are required.
To import IMAP attachments, open **Workspace tools → Mailbox connections**.

## Use an account in a workflow

1. In the [private connector settings](#operator-setup), configure the provider, owner, exact
   operations, resource IDs, fields, expiry and request limits. Credentials stay
   in the separate broker configuration or encrypted credential store.
2. In **Connectors → Account grants**, enter **Account name**, select
   **Configured policy**, and choose a credential source when OAuth is offered.
   Choose **Create draft account grant**. For OAuth, choose **Sign in with
   provider**, grant consent, and return to **Connectors**. Consent alone does
   not activate the local grant.
3. Expand **Review exact account scope**, review the operations, resources,
   fields, expiry and limits, check the review box, then choose **Activate
   account grant**. **Pause grant** blocks further dispatches; **Revoke grant**
   is permanent. Create a replacement grant when scope or credentials change.
4. In a blank workflow, choose **Open graph editor** to save the draft and open
   the full operation picker. In the graph editor, add a **Connection Node**. Bind
   its connection alias to your active account grant, choose the operation,
   configure its arguments, and declare compatible input/output schemas. Use
   typed input values or an earlier node's output; never put credentials in a
   node, prompt, literal input or generated Python source.
5. Validate, save and publish the workflow. Running a read uses the reviewed
   grant. A write pauses the run with an exact external request to review.
   Check its account, destination and resolved arguments, then choose **Approve
   external action** or **Deny action**. Approval authorizes that one request.
6. Inspect the run result. An **UNKNOWN** action may already have happened at the
   provider. Inspect the destination before starting a replacement run; the
   application never silently resends an uncertain action.

Normal reads can disclose provider data to your workflow. Restrict the grant
even when it contains no writes. A provider's own permissions still apply and
can be broader than the application's exact resource policy.

## Capabilities by provider

All reads return one bounded response/page. Continue only by explicitly passing
the returned cursor to a separately admitted operation. There are no implicit
recursive crawls, automatic pagination, bulk deletes or background subscriptions.

### Google Drive — 7 operations

| Operation | Capability |
| --- | --- |
| `google_drive.files_list` | List one approved folder, optionally matching a name substring; return a cursor and incomplete-search indicator. |
| `google_drive.file_get` | Read approved file metadata. |
| `google_drive.file_download` | Download an ordinary file into a bounded binary envelope. |
| `google_drive.file_export` | Export a native Workspace document to an explicitly supported MIME type. |
| `google_drive.folder_create` | Create a named folder under an approved parent. |
| `google_drive.file_create` | Create a small file with explicit metadata and base64 content under an approved parent. |
| `google_drive.file_update` | Update approved metadata, content, or both on one approved file. |

The application caps downloaded/uploaded decoded content at 96 KiB, below the
provider's larger upload/export allowances. Metadata changes require approved
`file_metadata` fields. `drive.file` grants only app-authorized files; broad
Drive scopes require Google's applicable consent/verification. Folder permission
does not silently approve every descendant as a direct file target. See
[Drive authorization](https://developers.google.com/workspace/drive/api/guides/api-specific-auth),
[downloads](https://developers.google.com/workspace/drive/api/guides/manage-downloads)
and [uploads](https://developers.google.com/workspace/drive/api/guides/manage-uploads).

### Google Sheets — 5 operations

| Operation | Capability |
| --- | --- |
| `google_sheets.spreadsheet_get` | Read spreadsheet and sheet metadata. |
| `google_sheets.values_get` | Read an explicitly approved bounded A1 rectangle as a text matrix. |
| `google_sheets.spreadsheet_create` | Create a named spreadsheet with optional sheet names. |
| `google_sheets.values_update` | Replace a bounded matrix inside the approved rectangle using RAW values. |
| `google_sheets.values_append` | Append RAW rows to the logical table found using the approved range. |

Reads default to `FORMATTED_VALUE`; unformatted/formula views are explicit
options. Output `rows` contains strings: booleans become `TRUE`/`FALSE`, empty
cells become `""`, and numbers use decimal text. Read rectangles have at most
10,000 cells. Writes have at most 100 rows and 100 columns. For a mixed string,
number or boolean matrix, provide `values_json`, a JSON array-of-arrays string;
it is mutually exclusive with native `values`. Nested objects, null, nonfinite
numbers and unsafe integers fail validation. RAW writes do not evaluate a string
beginning with `=` as a formula.

For append, the range locates a logical table; **it is not a destination cell
ACL**. Rows may be added beyond that range, so grant this operation only when
extending that spreadsheet table is intended. OAuth scopes cover spreadsheets,
not individual tabs. See [values](https://developers.google.com/workspace/sheets/api/guides/values),
[append semantics](https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets.values/append)
and [scopes](https://developers.google.com/workspace/sheets/api/scopes).

### OneDrive and SharePoint files — 8 operations each

The following operation names exist under both `onedrive.` and `sharepoint.`;
for example, `onedrive.item_get` and `sharepoint.item_get`.

| Suffix | Capability |
| --- | --- |
| `items_list` | List one approved folder's direct children. |
| `item_get` | Read one approved item's metadata. |
| `items_search` | Search an approved drive and return a bounded page. |
| `file_download` | Download approved file content through checked, credential-free redirects. |
| `folder_create` | Create a folder under an approved parent; conflicts fail. |
| `file_create` | Create a small named file under an approved parent; conflicts fail. |
| `file_update` | Explicitly replace content of one approved file. |
| `item_update` | Rename an approved item using a supplied strong ETag and approved metadata field. |

The current profiles use global `graph.microsoft.com/v1.0`, not sovereign-cloud
endpoints. Decoded content is at most 96 KiB. File replacement is an explicit
overwrite, without a claimed compare-and-swap guarantee. Rename conflicts require
a fresh ETag and review. Signed download URLs never enter workflow outputs;
the operator must approve the actual HTTPS download origin, and authorization
headers are stripped before following it. See [downloads](https://learn.microsoft.com/en-us/graph/api/driveitem-get-content?view=graph-rest-1.0)
and [item updates](https://learn.microsoft.com/en-us/graph/api/driveitem-update?view=graph-rest-1.0).

### SharePoint sites and lists — 7 additional operations

| Operation | Capability |
| --- | --- |
| `sharepoint.site_get` | Read one approved site's metadata. |
| `sharepoint.sites_search` | Search sites, keeping only approved site IDs. |
| `sharepoint.lists_list` | List lists in an approved site, keeping approved list IDs. |
| `sharepoint.list_items` | Read one page of list items and approved fields. |
| `sharepoint.list_item_get` | Read one approved list item and approved fields. |
| `sharepoint.list_item_create` | Create a list item from approved field names. |
| `sharepoint.list_item_update` | Update an approved list item using a strong ETag. |

Fields are supplied as a map or mutually exclusive `fields_json` string.
The default output is stable metadata; declare explicit typed `fields` in your
result schema to consume approved service fields. Selected Graph permissions
require both consent and resource assignment; consent alone grants no resource
access. Drive/site search has additional selected-permission limitations. See
[selected permissions](https://learn.microsoft.com/en-us/graph/permissions-selected-overview),
[drive search](https://learn.microsoft.com/en-us/graph/api/driveitem-search?view=graph-rest-1.0)
and [site search](https://learn.microsoft.com/en-us/graph/api/site-search?view=graph-rest-1.0).

### Microsoft Teams — 7 operations

| Operation | Capability |
| --- | --- |
| `teams.channels_list` | List approved channels in an approved team. |
| `teams.messages_list` | Read a bounded channel message page. |
| `teams.message_get` | Read one approved message. |
| `teams.replies_list` | Read one approved message's reply page. |
| `teams.message_send` | Send a plain-text channel message. |
| `teams.message_reply` | Add a plain-text reply to an approved message. |
| `teams.message_update` | Update an approved message's plain-text content. |

Ordinary sending/replies/updates require a **delegated user token** and provider
authorization. Migration application permission is not treated as ordinary send
permission. Attachment upload, chat/bot delivery, rich cards and DLP-only app
updates are outside this profile. See [message permissions](https://learn.microsoft.com/en-us/graph/api/channel-post-messages?view=graph-rest-1.0)
and [update restrictions](https://learn.microsoft.com/en-us/graph/api/chatmessage-update?view=graph-rest-1.0).

### Slack — 6 operations

| Operation | Capability |
| --- | --- |
| `slack.conversations.list` | List conversations, retaining approved channels. |
| `slack.conversations.info` | Read approved channel metadata. |
| `slack.conversations.history` | Read one channel history page, optionally bounded by timestamps. |
| `slack.messages.search` | Search messages with a user grant; retain approved channels. |
| `slack.messages.create` | Send plain text to an approved channel, optionally as a thread reply. |
| `slack.messages.update` | Update a message owned by the authenticated user/bot. |

Read/history scopes depend on conversation type. Search requires a user token
and `search:read`; writes require `chat:write` and applicable channel access.
Filtering search/list results to approved channels can leave a short or empty
page and does not prove the entire search is exhausted. Files, rich blocks,
admin APIs, event subscriptions and app installation management are excluded.
See [Slack OAuth](https://docs.slack.dev/authentication/installing-with-oauth/).

### Notion — 8 operations

| Operation | Capability |
| --- | --- |
| `notion.pages.search` | Search titles among approved shared resources. |
| `notion.pages.get` | Read an approved page and approved properties. |
| `notion.pages.create` | Create a page under an approved page/data-source parent. |
| `notion.pages.update` | Change approved page properties. |
| `notion.blocks.list` | Read one level/page of approved blocks. |
| `notion.blocks.append` | Append bounded plain-text paragraph blocks. |
| `notion.data_sources.get` | Read approved data-source metadata/schema. |
| `notion.data_sources.query` | Query an approved data source using approved property filters/sorts. |

API version is pinned to `2026-03-11`. Pages must be shared with the connection.
Record `read_content`, `insert_content` or `update_content` as applicable in the
local policy's `scopes`; these are integration capabilities, **not OAuth query
scope strings**. There is no recursive block crawl, arbitrary block builder,
archive/trash/template control or file upload. Keep explicitly typed properties
in the output schema when needed. See [authorization](https://developers.notion.com/guides/authorization/overview).

### Salesforce — 6 operations

| Operation | Capability |
| --- | --- |
| `salesforce.objects.list` | List allowed objects. |
| `salesforce.objects.describe` | Describe approved fields on one allowed object. |
| `salesforce.records.get` | Read approved fields from one record. |
| `salesforce.records.query` | Select approved fields using bounded typed AND comparisons and an explicit locator. |
| `salesforce.records.create` | Create a record with approved fields. |
| `salesforce.records.update` | Update approved fields, optionally with `If-Unmodified-Since`. |

REST version is pinned to `v68.0` and an exact My Domain origin. This profile
constructs its own selection; it does not accept arbitrary SOQL, Apex, tooling,
bulk jobs or delete. Result object types are rechecked; an unprovable empty
locator page fails closed. The provider's object/field/user permissions and API
entitlement still apply. Use an External Client App for new OAuth registrations.
See [Salesforce OAuth](https://developer.salesforce.com/docs/platform/api-rest/guide/intro-oauth-and-connected-apps.html).

### HubSpot — 5 operations

| Operation | Capability |
| --- | --- |
| `hubspot.records.list` | Read a bounded object page and approved properties. |
| `hubspot.records.get` | Read one object's approved properties by record ID. |
| `hubspot.records.search` | Search with approved scalar property filters/sorts. |
| `hubspot.records.create` | Create one CRM record with approved properties. |
| `hubspot.records.update` | Update approved properties on one CRM record. |

CRM and OAuth token endpoints use the `2026-09` API profile. Scope requirements
are checked against the object type; contacts, companies, deals, tickets and
custom objects can require different entitlements. Search is eventually indexed,
limited locally to 100 records/3,000 UTF-8 request bytes, and cannot prove an
uncertain write did not occur. Only `next.after` is accepted; next-page URLs are
not followed. Associations, batch writes, deletion and sensitive-data access are
not implicitly enabled. See [current OAuth](https://developers.hubspot.com/docs/api-reference/latest/authentication/manage-oauth-tokens).

### Generic HTTPS JSON — 4 operations

| Operation | Capability |
| --- | --- |
| `http.get_json` | Read an exact approved origin/path using approved query/header fields. |
| `http.post_json` | Submit an approved JSON object. |
| `http.put_json` | Replace an approved JSON object. |
| `http.patch_json` | Patch an approved JSON object. |

Choose no auth, bearer, `X-API-Key`, or HTTP Basic. Basic credentials are stored
as JSON containing `username` and `password`. POST/PUT/PATCH always require
approval, even for services whose own POST happens to be read-only. Body map or
mutually exclusive `body_json` must contain only approved top-level fields.
No arbitrary origin, redirects, cookies, proxy/auth-header injection or request
method override is accepted. The default output contains HTTP status; set
`result_pointer` to `/body` and declare service fields to consume response data.
An HTTP success code means acceptance, not eventual business completion.

### Webhooks

Use `webhook.send_json` to POST an approved JSON object to an exact HTTPS
origin and path. The run pauses for approval of the destination and payload.
Any HTTP 2xx acknowledgement returns `status_code`, including replies with
plain text or no body. The broker discards the response body and does not follow
redirects. Configure bearer, `X-API-Key`, or Basic authentication in the broker,
or choose `none` for a destination that is intentionally unauthenticated. Keep
secrets out of URLs and payloads.

To start a workflow when another system sends an event, create an
[Authenticated webhook](workflows.md#start-from-a-webhook-or-json-timer) on the
published workflow. The sender uses the trigger's bearer token and supplies a
stable idempotency key for retries.

### SQL databases — up to 3 operations each

All three operations are available for PostgreSQL, MySQL, SQL Server, MariaDB,
CockroachDB and Oracle Database. SQLite supports `sqlite.select` on a local,
read-only snapshot.

| Suffix | Capability |
| --- | --- |
| `select` | Read approved columns with bound scalar predicates and an explicit row bound. |
| `insert` | Insert one row with approved columns from `values_json`. |
| `update` | Update one row identified by approved primary-key equality; the key itself cannot change. |

There is no arbitrary SQL, expression, join, stored procedure, DDL, transaction
script or delete. Table/column names are validated and values are bound, not
interpolated. Reads stop at 1,000 rows and expose truncation; they do not implement
offset/cursor traversal. The default select output exposes columns/count/status;
declare typed `rows` to consume cells. Decimals, large integers, dates, UUIDs and
binary values use lossless strings. Writes are bounded single-row transactions;
a lost commit response is uncertain. Network connections verify TLS. The operator
approves the exact host, port, database, schema and any private-network CIDR.

PostgreSQL uses the included `psycopg` driver. The `connector-mysql` extra selects
MySQL Connector/Python on CPython 3.13–3.14 and PyMySQL on 3.15 and newer. Both
use verified TLS and the account's selected authentication method. SQL Server
uses the `connector-sqlserver` extra. Its native driver has additional operating
system requirements, including OpenSSL on macOS. Driver calls run in a separate
bounded process. [SQL Server driver installation](https://learn.microsoft.com/en-us/sql/connect/python/mssql-python/installation)

Install the extras you need from your release wheel in the app environment. For
example, to add MariaDB, MongoDB and Oracle drivers together:

```sh
python -m pip install './conceptflowai-0.1.0-py3-none-any.whl[connector-mariadb,connector-mongodb,connector-oracle]'
```

For a source checkout, use `uv sync --locked --extra connector-mariadb` or
substitute the relevant extra. Restart ConceptFlowAI after installing drivers.

CockroachDB also uses `psycopg` and expects a direct TLS SQL endpoint. MariaDB
uses the `connector-mariadb` extra and a `mysql_native_password` account. Use
InnoDB for tables receiving writes so a rejected multi-row update can roll back.
Oracle uses the `connector-oracle` extra with a direct Thin-mode TCPS listener
and a service name. Use exact identifier case in table and column allowlists.
TLS requirements and driver setup are documented by [CockroachDB](https://www.cockroachlabs.com/docs/stable/build-a-python-app-with-cockroachdb-psycopg3),
[MariaDB](https://mariadb.com/docs/server/security/encryption/data-in-transit-encryption)
and [Oracle](https://python-oracledb.readthedocs.io/en/stable/user_guide/connection_handling.html#securely-encrypting-network-traffic-to-oracle-database).

For SQLite, set `base_url` to a label such as `sqlite://report-snapshot` and
`database_name` to the absolute path of an operator-managed, standalone
snapshot. Use `auth_mode=none`, `token_kind=none`, exact unqualified table names
and column allowlists. Store the snapshot in a directory controlled by the
broker operator. Publish a new snapshot file through the operator when data
changes. Choose a consistent backup copy that can be read without journal or
WAL sidecars. SQLite reads ordinary tables and opens the file with the
[read-only, immutable URI options](https://www.sqlite.org/uri.html).

### MongoDB — 3 operations

| Operation | Capability |
| --- | --- |
| `mongodb.find` | Read up to 100 documents with approved top-level fields and optional scalar comparisons. Declare `documents` in the output schema to use returned fields. |
| `mongodb.insert` | Insert one document from approved scalar fields in `values_json`. |
| `mongodb.update` | Update approved scalar fields on one document by `_id`. Pass the ID as `id_json`; set `object_id` when it is a BSON ObjectId encoded as a 24-character hexadecimal string. |

Install the `connector-mongodb` extra. Configure a direct TLS host and port and
a SCRAM-SHA-256 user defined in the selected database. Approve exact collection
names and top-level fields. Include `_id` in the field allowlist for updates.
A find is one bounded result with MongoDB comparison semantics and a truncation
flag. Object IDs and decimals are returned as strings. The profile uses a
single configured host and disables discovery, failover and driver retries.
[PyMongo CRUD documentation](https://www.mongodb.com/docs/languages/python/pymongo-driver/current/crud/)

### Redis — 2 operations

| Operation | Capability |
| --- | --- |
| `redis.get` | Read a UTF-8 string up to 64 KiB. The result includes `found` and includes `value` when the key exists. |
| `redis.set` | Set a UTF-8 string at one exact approved key. Supply `ttl_seconds` to set its expiry. Omitting expiry makes the key persistent. |

Use the included Redis driver, a direct TLS endpoint, and a scoped Redis ACL
user. Set `database_name` to the database index as a string such as `"0"`.
Approve full Redis keys under `keys`. The connector operates on one key at a
time and supports direct server connections. [Redis strings](https://redis.io/docs/latest/develop/data-types/strings/)

## Operator setup

Run `conceptflowai config` to locate the installation's private `config.json`.
Add a `connectors` object alongside the existing sections. Put each approved
account in its `connector_policies` array. Use `"local"` for both
`workspace_id` and `owner_user_id` to bind a policy to this installation.

For static credentials, put the referenced values in `connector_secrets`.
For OAuth, add the registered application to `connector_oauth_clients`.
Stop and restart with `conceptflowai start`, then open **Connectors → Account
grants** to review and activate a grant. The launcher manages the broker,
database roles, private socket, and vault key. Keep the installation home
and its backups private.

### Exact account policies

`connector_policies` is a JSON array. The following read-only example is a shape
to fill in, not a configured account:

```json
{
  "id": "approved_drive",
  "label": "Approved Drive files",
  "provider": "google_drive",
  "workspace_id": "local",
  "owner_user_id": "local",
  "base_url": "https://www.googleapis.com",
  "allowed_operations": ["google_drive.file_get"],
  "allowed_resource_ids": {"file_id": ["REPLACE_WITH_EXACT_FILE_ID"]},
  "allowed_fields": {},
  "scopes": ["https://www.googleapis.com/auth/drive.file"],
  "auth_mode": "oauth2",
  "token_kind": "delegated",
  "credential_version": 1,
  "daily_request_limit": 100,
  "max_requests": 1,
  "grant_max_days": 7
}
```

Resource groups use the exact names below; there are no wildcard grants.
Choose only the groups needed by your selected operations.

| Provider | Exact origin and resource/field groups | Minimal example permission |
| --- | --- | --- |
| `google_drive` | `https://www.googleapis.com`; `file_id`, `folder_id`, `parent_id`; `allowed_fields.file_metadata` for changed metadata | `drive.file` URL scope for app-authorized files; use catalog alternatives for other grants |
| `google_sheets` | `https://sheets.googleapis.com`; `spreadsheet_id`, exact A1 `range` | `https://www.googleapis.com/auth/spreadsheets.readonly` for reads; writable spreadsheets or eligible drive.file for writes |
| `onedrive` | `https://graph.microsoft.com`; `drive_id`, `item_id`, `parent_id`; `file_metadata` for rename | `Files.Read` delegated reads; choose catalog alternatives for writes/app access |
| `sharepoint` | Same Graph origin; file groups plus `site_id`, `list_id`, `item_id`; approved names under `allowed_fields.fields` | `Sites.Read.All` for site/list reads; selected grants need explicit resource assignment |
| `teams` | Same Graph origin; `team_id`, `channel_id`, `message_id` | `Channel.ReadBasic.All` channel listing; read messages and send each need their catalog scopes; ordinary sends delegated |
| `slack` | `https://slack.com`; `channels` (channel IDs) | `channels:read`, `channels:history` as needed; `chat:write` for writes; `search:read` user token for search |
| `notion` | `https://api.notion.com`; `pages`, `blocks`, `data_sources` (UUIDs); allowed property names keyed by resource UUID | Local reviewed `read_content`, `insert_content`, `update_content` capabilities; resources must be shared |
| `salesforce` | Exact `https://YOUR_DOMAIN.my.salesforce.com`; `objects`; field allowlists keyed by object API name | `api`; OAuth offline access as configured in the External Client App |
| `hubspot` | `https://api.hubapi.com`; `objects`; property allowlists keyed by object API name | Object-specific `crm.objects.contacts.read` etc.; write permission separately |
| `http` | Exact operator HTTPS origin; `path`; allowed `query`, `headers`, `body` fields | `none`, `bearer`, `api_key`, or `basic`; service/API-key token kind |
| `webhook` | Exact HTTPS origin; `path`; exact fields under `allowed_fields.body` | `none`, `bearer`, `api_key`, or `basic` |
| `postgresql` / `mysql` / `sqlserver` / `mariadb` / `cockroachdb` / `oracle` | Exact `database_host`, `database_port`, `database_name`, `database_schema`; `tables`; column allowlists keyed by table; `primary_keys` map for updates | `auth_mode=database`; `token_kind=service`; least-privilege login and exact private-network CIDR if needed |
| `sqlite` | `database_name` absolute snapshot path; `tables`; column allowlists keyed by table | `auth_mode=none`; `token_kind=none`; broker filesystem read access |
| `mongodb` | Exact `database_host`, `database_port`, `database_name`; `collections`; field allowlists keyed by collection | `auth_mode=database`; `token_kind=service`; SCRAM-SHA-256 user with collection-level privileges |
| `redis` | Exact `database_host`, `database_port`, `database_name` (database index as a string); `keys` | `auth_mode=database`; `token_kind=service`; ACL key and command restrictions |

For static bearer/API-key/Basic/database authentication, add `credential_ref`
such as `APPROVED_ACCOUNT_TOKEN` to the private policy, and set that key's value
in `connector_secrets`. Bearer/API keys are strings. Basic uses a JSON string
`{"username":"...","password":"..."}`; database credentials use the same shape
with optional trusted `ca_file` and a supported MySQL/MariaDB `auth_plugin`. No DSN,
arbitrary connection options or browser-selected credential name is accepted.
Increment the policy's credential generation when replacing an operator account;
old reviewed grants must not silently change account identity.

### Registered OAuth applications

`connector_oauth_clients` is a JSON array with one configuration per provider ID:

```json
{
  "provider": "google_drive",
  "client_id": "REPLACE_WITH_REGISTERED_CLIENT_ID",
  "client_secret": "REPLACE_WITH_PRIVATE_CLIENT_SECRET",
  "redirect_uri": "http://localhost:8000/api/v1/connectors/oauth/callback"
}
```

Register the exact externally reachable API callback. Local HTTP is accepted
only on loopback; hosted callbacks require HTTPS. The `provider` must match the
policy; Google Drive/Sheets and Microsoft families can share an upstream app but
use distinct configurations/grants. Client secrets stay inside this broker-only
array, never a browser/API policy. The user cannot select a token URL or change
the redirect/client/tenant in a callback.

| Profile | Configuration and flow |
| --- | --- |
| Google | Confidential web client, fixed Google endpoints, offline consent; no PKCE claim in this web profile. |
| Microsoft | Exact Entra `tenant_id` UUID, confidential client and mandatory S256 PKCE; requests offline access. |
| Slack | Confidential server flow by default; optional `pkce=true` only for a PKCE-enabled app. Localhost PKCE is a desktop redirect and cannot request bot scopes; use user scope or the registered confidential server flow. |
| Notion | Confidential client with HTTP Basic token authentication and JSON token body; capabilities remain configured in Notion. |
| Salesforce | Exact `salesforce_domain` My Domain origin, confidential External Client App and mandatory S256 PKCE. |
| HubSpot | Confidential client, current `/oauth/2026-09/token` endpoint; no assumed PKCE or CRM client-credentials grant. |

Provider setup references: [Google](https://developers.google.com/identity/protocols/oauth2/web-server),
[Microsoft](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow),
[Slack PKCE](https://docs.slack.dev/authentication/using-pkce/),
[Notion](https://developers.notion.com/guides/authorization/overview),
[Salesforce](https://developer.salesforce.com/docs/platform/data-loader-impl/guide/loader-eca-oauth-pkce.html),
[HubSpot](https://developers.hubspot.com/docs/api-reference/latest/authentication/manage-oauth-tokens).
Profiles and operation versions were checked against official documentation on
2026-11-20; provider app approvals, tenant permissions and entitlements remain
account-specific.

The application strips query values from Uvicorn access logs. Configure any
reverse proxy, load balancer or error collector to omit callback query strings
as well: authorization codes and OAuth state arrive in that query. Preserve the
callback's `no-store` and `no-referrer` headers.

OAuth state expires after ten minutes, is one-time and bound to the local active
session, owner, workspace, connection, client, callback and policy. Access/refresh
tokens are AES-GCM encrypted in broker-only SQL tables. Refreshes serialize per
connection across broker processes and replace rotated tokens atomically. An
uncertain single-use refresh requires reconnecting. Revoking locally deletes
usable local ciphertext; it does not claim to uninstall/revoke the upstream app.
Revoke upstream access separately in the provider when desired. Workspace purge
also removes encrypted credentials/state even while the broker is offline.

## Limits, safety and troubleshooting

Data operations have a maximum 30-second HTTP policy deadline, 256 KiB JSON
response, 96 KiB decoded binary content, one explicit page and at most three HTTP
requests including approved download redirects. Operations may impose smaller
limits. Dispatch conservatively reserves the configured `max_requests` against
the grant's `daily_request_limit`, even when fewer data requests complete.
OAuth authorization, code exchange and refresh are separate bounded management
calls outside that data-operation reservation; the counter is not a provider
invoice or a complete account-wide API quota.
Provider quota errors are reported with safe codes; automatic retries do not
hide extra external actions. Graph cursors must remain on the same original
version/resource and preserve filters. Generic HTTP redirects are rejected.

TLS verification, destination DNS checks and exact allowlists apply at egress.
Cloud signed URLs, known token fields and literal broker credential echoes are
removed before user-defined result projection. This is a credential boundary,
not a general data-loss prevention scanner: explicitly approved service content
can still contain private business data. Never broaden scope merely to suppress
a permission error.

| Symptom | Check |
| --- | --- |
| Catalog entry is CONTRACT | It cannot run yet; install/verify the implementation and matching profile. |
| No configured account policy | Correct workspace/user IDs and broker profile; refresh Connectors. |
| Broker unavailable | Private directory 0700, socket/capability 0600, worker running, matching digest/socket and restricted DB role. |
| Implementation/policy changed | Re-review installed pins/policy and create a replacement grant/run; old reviews are immutable. |
| Reconnect required | App credentials, consent/expiry and single-use refresh state; start fresh OAuth on a replacement draft grant. |
| Resource/field forbidden | Exact group key, ID, range/property/column name and provider-side access. |
| Output invalid | Declare the actual typed projected result; metadata defaults omit undeclared fields. |
| Driver unavailable | Install the matching optional extra and platform dependencies in the app environment, then restart ConceptFlowAI. |
| Write UNKNOWN | Inspect the provider's destination; never assume it failed or automatically resend it. |

Deterministic contract tests exercise requests, normalization, encryption,
authorization boundaries and failure behavior using synthetic credentials and
fake provider transports. They do not establish live provider sign-in, account
entitlements, cloud delivery or real database-driver interoperability. Verify
the operations you need against a test account with the intended permissions.
For tested platforms and drivers, see the [local release profile](operations/local-release.md#native-wheel-installation).
