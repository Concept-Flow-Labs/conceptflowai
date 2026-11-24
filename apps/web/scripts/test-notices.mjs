import assert from "node:assert/strict";
import {
  chmodSync,
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  generateNotices,
  NoticeError,
  REACT_FALLBACK,
  renderNotices,
} from "./generate-notices.mjs";

const PROJECT = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../..",
);

function fixture(t) {
  const root = mkdtempSync(path.join(os.tmpdir(), "conceptflowai-notices-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(path.join(root, "apps/web/dist/assets"), { recursive: true });
  mkdirSync(path.join(root, "node_modules/.pnpm"), { recursive: true });
  writeFileSync(
    path.join(root, "package.json"),
    JSON.stringify({ packageManager: "pnpm@10.11.0" }),
  );
  writeFileSync(
    path.join(root, "apps/web/package.json"),
    JSON.stringify({ version: "0.1.0" }),
  );
  writeFileSync(path.join(root, "pnpm-lock.yaml"), "lockfileVersion: '9.0'\n");
  writeFileSync(
    path.join(root, "LICENSE"),
    "Application MIT license fixture\n",
  );
  const groups = {};
  function add(
    name,
    version = "1.0.0",
    license = "MIT",
    files = { LICENSE: "Upstream copyright and permission text\n" },
    extra = {},
  ) {
    const directory = path.join(
      root,
      "node_modules/.pnpm",
      `${name.replaceAll("/", "+")}@${version}`,
      "node_modules",
      name,
    );
    mkdirSync(directory, { recursive: true });
    writeFileSync(
      path.join(directory, "package.json"),
      JSON.stringify({
        name,
        version,
        license,
        repository: "https://github.com/example/package.git",
        ...extra,
      }),
    );
    for (const [name, text] of Object.entries(files)) {
      mkdirSync(path.dirname(path.join(directory, name)), { recursive: true });
      writeFileSync(path.join(directory, name), text);
    }
    (groups[license] ??= []).push({
      name,
      versions: [version],
      paths: [directory],
      license,
    });
    return directory;
  }
  return { root, groups, add };
}

function rejects(action, code) {
  assert.throws(
    action,
    (error) => error instanceof NoticeError && error.message === code,
  );
}

function installedFile(prefix, suffix) {
  const store = path.join(PROJECT, "node_modules/.pnpm");
  const directory = readdirSync(store).find((entry) =>
    entry.startsWith(prefix),
  );
  assert.ok(directory, "locked frontend dependencies must be installed");
  return path.join(store, directory, "node_modules", suffix);
}

function reactFixture(t) {
  const value = fixture(t);
  const compiler = value.add(
    "react-compiler-runtime",
    REACT_FALLBACK.sourceVersion,
    "MIT",
    {},
    {
      repository: {
        url: "git+https://github.com/facebook/react.git",
        directory: "compiler/packages/react-compiler-runtime",
      },
    },
  );
  mkdirSync(path.join(compiler, "src"));
  copyFileSync(
    installedFile(
      "react-compiler-runtime@1.0.0_",
      "react-compiler-runtime/src/index.ts",
    ),
    path.join(compiler, REACT_FALLBACK.sourceFile),
  );
  const react = value.add(
    "react",
    REACT_FALLBACK.licenseVersion,
    "MIT",
    {},
    {
      repository: {
        url: "https://github.com/react/react.git",
        directory: "packages/react",
      },
    },
  );
  copyFileSync(
    installedFile("react@19.3.1", "react/LICENSE"),
    path.join(react, "LICENSE"),
  );
  return { ...value, compiler, react };
}

test("notices preserve real texts, exact versions/source and application license deterministically", (t) => {
  const { root, groups, add } = fixture(t);
  add("beta", "2.0.0", "ISC", {
    LICENSE: "ISC original\n",
    NOTICE: "Original additional notice\n",
  });
  add("alpha");
  const ignored = add("development-only");
  groups.MIT.pop();
  const first = renderNotices(root, groups);
  const second = renderNotices(
    root,
    Object.fromEntries(
      Object.entries(groups)
        .reverse()
        .map(([key, values]) => [key, [...values].reverse()]),
    ),
  );
  assert.equal(first, second);
  assert.ok(
    first.indexOf("=== alpha@1.0.0 ===") < first.indexOf("=== beta@2.0.0 ==="),
  );
  assert.ok(first.includes("Application MIT license fixture\n"));
  assert.ok(first.includes("Original additional notice\n"));
  assert.ok(first.includes("https://www.npmjs.com/package/beta/v/2.0.0"));
  assert.ok(first.includes("https://github.com/example/package.git"));
  assert.ok(!first.includes("development-only"));
  assert.ok(!first.includes(root));
  assert.ok(readFileSync(path.join(ignored, "LICENSE")).length > 0);
});

for (const files of [
  {},
  { NOTICE: "A notice alone is not the license text\n" },
]) {
  test(`a missing standalone license fails rather than substituting generic text (${Object.keys(files).join() || "empty"})`, (t) => {
    const { root, groups, add } = fixture(t);
    add("missing", "1.0.0", "MIT", files);
    rejects(() => renderNotices(root, groups), "NOTICE_LICENSE_TEXT_MISSING");
  });
}

test("unknown/missing license declarations and changed package versions fail closed", (t) => {
  const { root, groups, add } = fixture(t);
  const directory = add("alpha");
  rejects(
    () => renderNotices(root, { UNKNOWN: groups.MIT }),
    "NOTICE_LICENSE_MISSING",
  );
  const metadata = JSON.parse(
    readFileSync(path.join(directory, "package.json")),
  );
  delete metadata.license;
  writeFileSync(path.join(directory, "package.json"), JSON.stringify(metadata));
  rejects(() => renderNotices(root, groups), "NOTICE_PACKAGE_METADATA_CHANGED");
  metadata.license = "MIT";
  metadata.version = "2.0.0";
  writeFileSync(path.join(directory, "package.json"), JSON.stringify(metadata));
  rejects(() => renderNotices(root, groups), "NOTICE_PACKAGE_METADATA_CHANGED");
});

test("package paths and symlinked notice files cannot escape the installed store", (t) => {
  const { root, groups, add } = fixture(t);
  const directory = add("alpha");
  groups.MIT[0].paths = [root];
  rejects(() => renderNotices(root, groups), "NOTICE_PACKAGE_PATH_INVALID");
  groups.MIT[0].paths = [directory];
  rmSync(path.join(directory, "LICENSE"));
  symlinkSync(path.join(root, "LICENSE"), path.join(directory, "LICENSE"));
  rejects(() => renderNotices(root, groups), "NOTICE_FILE_INVALID");
});

test("the pinned React root license fallback preserves its original source notice", (t) => {
  const { root, groups } = reactFixture(t);
  const text = renderNotices(root, groups);
  assert.ok(
    text.includes("Copyright (c) Meta Platforms, Inc. and affiliates."),
  );
  assert.ok(
    text.includes("LICENSE file in the root directory of this source tree."),
  );
  assert.ok(text.includes("copied from installed react@19.3.1/LICENSE"));
  assert.ok(text.includes(REACT_FALLBACK.sourceSha256));
  assert.ok(text.includes(REACT_FALLBACK.licenseSha256));
});

for (const change of [
  "source-hash",
  "license-hash",
  "source-version",
  "license-version",
  "source-repository",
  "license-repository",
  "license-declaration",
]) {
  test(`React fallback rejects changed ${change}`, (t) => {
    const { root, groups, compiler, react } = reactFixture(t);
    if (change === "source-hash")
      writeFileSync(
        path.join(compiler, REACT_FALLBACK.sourceFile),
        "changed source\n",
      );
    else if (change === "license-hash")
      writeFileSync(path.join(react, "LICENSE"), "changed license\n");
    else {
      const directory =
        change.startsWith("license-") && change !== "license-declaration"
          ? react
          : compiler;
      const metadata = JSON.parse(
        readFileSync(path.join(directory, "package.json")),
      );
      const entry = groups.MIT.find((item) => item.paths[0] === directory);
      if (change.endsWith("version")) {
        metadata.version = "9.9.9";
        entry.versions = [metadata.version];
      } else if (change.endsWith("repository"))
        metadata.repository.url = "https://github.com/unrelated/project.git";
      else {
        metadata.license = "ISC";
        entry.license = "ISC";
        groups.MIT = groups.MIT.filter((item) => item !== entry);
        groups.ISC = [entry];
      }
      writeFileSync(
        path.join(directory, "package.json"),
        JSON.stringify(metadata),
      );
    }
    rejects(
      () => renderNotices(root, groups),
      "NOTICE_REACT_PROVENANCE_CHANGED",
    );
  });
}

test("generation uses pinned offline production metadata and writes the served assets directory", (t) => {
  const { root, groups, add } = fixture(t);
  add("alpha");
  const command = path.join(root, "pnpm-fixture");
  const calls = path.join(root, "calls.jsonl");
  writeFileSync(
    command,
    `#!${process.execPath}\nimport fs from 'node:fs';\nconst args=process.argv.slice(2);\nfs.appendFileSync(${JSON.stringify(calls)},JSON.stringify({args,offline:process.env.npm_config_offline})+'\\n');\nconsole.log(args[0]==='--version'?'10.11.0':JSON.stringify(${JSON.stringify(groups)}));\n`,
  );
  // A .mjs extension avoids inheriting an unrelated package module policy.
  const executable = command + ".mjs";
  copyFileSync(command, executable);
  chmodSync(executable, 0o755);
  const first = generateNotices(root, executable);
  const target = path.join(
    root,
    "apps/web/dist/assets/THIRD_PARTY_NOTICES.txt",
  );
  const contents = readFileSync(target, "utf8");
  assert.match(contents, /^ConceptFlowAI Third-Party Licenses\n/);
  assert.deepEqual(generateNotices(root, executable), first);
  assert.equal(readFileSync(target, "utf8"), contents);
  assert.deepEqual(
    generateNotices(root, executable, { development: true }),
    first,
  );
  assert.equal(
    readFileSync(
      path.join(root, "apps/web/.vite/notices/assets/THIRD_PARTY_NOTICES.txt"),
      "utf8",
    ),
    contents,
  );
  const observed = readFileSync(calls, "utf8")
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.deepEqual(observed[1].args, [
    "--filter",
    "@conceptflowai/web...",
    "licenses",
    "list",
    "--prod",
    "--json",
  ]);
  assert.ok(observed.every((call) => call.offline === "true"));
  assert.equal(first.packages, 1);
});
