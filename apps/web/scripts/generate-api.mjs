import { spawnSync } from "node:child_process";
import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import openapiTS, { astToString } from "openapi-typescript";

const directory = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(directory, "../../..");
const python = path.join(root, ".venv/bin/python");
const source = `
import json
from pydantic import SecretStr
from conceptflowai.api.app import create_app
from conceptflowai.config import Settings
settings = Settings(
    _env_file=None, database_url=SecretStr('postgresql://schema:schema@localhost/schema'),
    redis_url=SecretStr('redis://localhost:6379/0'), artifacts_enabled=True,
    object_store_endpoint='http://localhost:9000', object_store_bucket='schema-fixture',
    object_store_access_key=SecretStr('schema-fixture'), object_store_secret_key=SecretStr('schema-fixture'),
    oidc_issuer_url=None, oidc_client_id=None,
)
print(json.dumps(create_app(settings).openapi(), sort_keys=True))
`;
const result = spawnSync(python, ["-c", source], {
  cwd: root,
  encoding: "utf8",
  maxBuffer: 16 * 1024 * 1024,
});
if (result.status !== 0) {
  process.stderr.write(
    "Unable to load the local API schema; bootstrap Python dependencies first.\n",
  );
  process.exit(1);
}
const generated = astToString(await openapiTS(JSON.parse(result.stdout)));
const target = path.resolve(directory, "../src/generated/api.d.ts");
if (process.argv.includes("--check")) {
  if ((await readFile(target, "utf8")) !== generated) {
    process.stderr.write(
      "Frontend API types differ from FastAPI. Run pnpm --filter @conceptflowai/web generate:api.\n",
    );
    process.exit(1);
  }
} else {
  await writeFile(target, generated);
}
