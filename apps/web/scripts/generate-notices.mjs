import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  lstatSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  realpathSync,
  writeFileSync,
} from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../..",
);
const MAX_FILE_BYTES = 1024 * 1024;
const MAX_OUTPUT_BYTES = 16 * 1024 * 1024;
const LICENSE_FILE = /^(?:licen[cs]e|copying|notice)(?:$|[._-])/i;
const PACKAGE_NAME = /^(?:@[a-z0-9._-]+\/)?[a-z0-9._-]+$/i;
const VERSION = /^[0-9][0-9A-Za-z.+_-]{0,100}$/;

export const REACT_FALLBACK = Object.freeze({
  sourceVersion: "1.0.0",
  sourceFile: "src/index.ts",
  sourceSha256:
    "00997f9bc1803d169814374f14e23a6ed262d306ed068042d056d590af8320ca",
  licenseVersion: "19.3.1",
  licenseSha256:
    "da6d3703ed11cbe42bd212c725957c98da23cbff1998c05fa4b3d976d1a58e93",
});

export class NoticeError extends Error {}

function ensure(condition, code) {
  if (!condition) throw new NoticeError(code);
}

function sha256(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

function readText(file) {
  const info = lstatSync(file);
  ensure(
    info.isFile() &&
      !info.isSymbolicLink() &&
      info.size > 0 &&
      info.size <= MAX_FILE_BYTES,
    "NOTICE_FILE_INVALID",
  );
  const bytes = readFileSync(file);
  const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  ensure(!text.includes("\0") && text.trim().length > 0, "NOTICE_FILE_INVALID");
  return { text, sha256: sha256(bytes) };
}

function singleLine(value) {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= 2000 &&
    !/[\u0000-\u001f\u007f]/.test(value)
  );
}

function section(label, content) {
  return `${label}\n${content.text}${content.text.endsWith("\n") ? "" : "\n"}`;
}

function packageRecords(root, groups) {
  ensure(
    groups !== null && typeof groups === "object" && !Array.isArray(groups),
    "NOTICE_METADATA_INVALID",
  );
  const store = realpathSync(path.join(root, "node_modules/.pnpm"));
  const records = new Map();
  for (const [license, entries] of Object.entries(groups)) {
    ensure(
      singleLine(license) &&
        !/^(?:UNKNOWN|UNLICENSED|NOASSERTION|NONE)$/i.test(license) &&
        Array.isArray(entries),
      "NOTICE_LICENSE_MISSING",
    );
    for (const entry of entries) {
      ensure(
        PACKAGE_NAME.test(entry.name ?? "") &&
          entry.license === license &&
          Array.isArray(entry.versions) &&
          entry.versions.length > 0 &&
          entry.versions.every(
            (version) => typeof version === "string" && VERSION.test(version),
          ) &&
          Array.isArray(entry.paths) &&
          entry.paths.length > 0,
        "NOTICE_METADATA_INVALID",
      );
      const found = new Set();
      for (const location of entry.paths) {
        ensure(
          typeof location === "string" && path.isAbsolute(location),
          "NOTICE_PACKAGE_PATH_INVALID",
        );
        const directory = realpathSync(location);
        const relative = path.relative(store, directory);
        ensure(
          relative !== "" &&
            !relative.startsWith(`..${path.sep}`) &&
            relative !== ".." &&
            !path.isAbsolute(relative),
          "NOTICE_PACKAGE_PATH_INVALID",
        );
        const metadata = JSON.parse(
          readText(path.join(directory, "package.json")).text,
        );
        ensure(
          metadata.name === entry.name &&
            entry.versions.includes(metadata.version) &&
            metadata.license === license,
          "NOTICE_PACKAGE_METADATA_CHANGED",
        );
        found.add(metadata.version);
        const key = `${metadata.name}@${metadata.version}`;
        const files = readdirSync(directory)
          .filter((name) => LICENSE_FILE.test(name))
          .sort();
        const texts = files.map((name) => ({
          name,
          ...readText(path.join(directory, name)),
        }));
        const record = {
          name: metadata.name,
          version: metadata.version,
          license,
          directory,
          metadata,
          texts,
        };
        if (records.has(key)) {
          const existing = records.get(key);
          ensure(
            JSON.stringify(existing.metadata) === JSON.stringify(metadata) &&
              JSON.stringify(existing.texts) === JSON.stringify(texts),
            "NOTICE_PACKAGE_CONTENT_CHANGED",
          );
        } else {
          records.set(key, record);
        }
      }
      ensure(
        entry.versions.every((version) => found.has(version)),
        "NOTICE_PACKAGE_VERSION_MISSING",
      );
    }
  }
  ensure(records.size > 0 && records.size <= 2000, "NOTICE_METADATA_INVALID");
  return records;
}

function reactCompilerFallback(record, records) {
  const peer = records.get(`react@${REACT_FALLBACK.licenseVersion}`);
  ensure(
    record.version === REACT_FALLBACK.sourceVersion &&
      record.license === "MIT" &&
      record.metadata.repository?.url ===
        "git+https://github.com/facebook/react.git" &&
      record.metadata.repository?.directory ===
        "compiler/packages/react-compiler-runtime" &&
      peer?.license === "MIT" &&
      peer.metadata.repository?.url === "https://github.com/react/react.git" &&
      peer.metadata.repository?.directory === "packages/react",
    "NOTICE_REACT_PROVENANCE_CHANGED",
  );
  const source = readText(
    path.join(record.directory, REACT_FALLBACK.sourceFile),
  );
  const license = readText(path.join(peer.directory, "LICENSE"));
  ensure(
    source.sha256 === REACT_FALLBACK.sourceSha256 &&
      license.sha256 === REACT_FALLBACK.licenseSha256,
    "NOTICE_REACT_PROVENANCE_CHANGED",
  );
  const notice = source.text.match(/^\/\*\*[\s\S]*?\*\//)?.[0];
  ensure(
    notice?.includes("Copyright (c) Meta Platforms, Inc. and affiliates.") &&
      notice.includes("LICENSE file in the root directory"),
    "NOTICE_REACT_PROVENANCE_CHANGED",
  );
  return [
    "This package omits a standalone LICENSE. Its original source notice is preserved below.",
    `Source: ${REACT_FALLBACK.sourceFile}; SHA-256: ${source.sha256}`,
    notice,
    `The referenced React repository root MIT text is copied from installed react@${peer.version}/LICENSE.`,
    `License SHA-256: ${license.sha256}`,
    "Upstream root: https://github.com/react/react/blob/main/LICENSE",
    section("LICENSE (React repository root provenance)", license),
  ].join("\n");
}

export function renderNotices(root, groups) {
  const records = packageRecords(root, groups);
  const application = JSON.parse(
    readText(path.join(root, "apps/web/package.json")).text,
  );
  ensure(
    VERSION.test(application.version ?? ""),
    "NOTICE_APPLICATION_METADATA_INVALID",
  );
  const output = [
    "ConceptFlowAI Third-Party Licenses",
    "",
    "The ConceptFlowAI web app includes third-party software and fonts.",
    "Their license terms and copyright notices are provided below, along with",
    "the MIT license for ConceptFlowAI.",
    "",
    `Application version: ${application.version}`,
    `pnpm-lock.yaml SHA-256: ${sha256(readFileSync(path.join(root, "pnpm-lock.yaml")))}`,
    "Inventory scope: pnpm10 production dependency closure of @conceptflowai/web and its workspace dependencies.",
    "Some production peers/types may be included even when not emitted into a browser chunk.",
    "This inventory preserves upstream texts; redistribution review remains a release responsibility.",
    "",
    "=== ConceptFlowAI application / workspace source ===",
    section(
      "LICENSE (repository MIT license)",
      readText(path.join(root, "LICENSE")),
    ),
  ];
  for (const [key, record] of [...records].sort(([left], [right]) =>
    left < right ? -1 : left > right ? 1 : 0,
  )) {
    const repository = record.metadata.repository;
    const source =
      typeof repository === "string" ? repository : repository?.url;
    ensure(
      source === undefined || singleLine(source),
      "NOTICE_PACKAGE_METADATA_CHANGED",
    );
    output.push(
      `=== ${key} ===`,
      `Declared license: ${record.license}`,
      `Package: https://www.npmjs.com/package/${record.name}/v/${record.version}`,
      ...(source ? [`Source repository: ${source}`] : []),
      ...(repository?.directory && singleLine(repository.directory)
        ? [`Source directory: ${repository.directory}`]
        : []),
    );
    if (
      record.texts.some((text) =>
        /^(?:licen[cs]e|copying)(?:$|[._-])/i.test(text.name),
      )
    ) {
      for (const text of record.texts)
        output.push(section(`${text.name} (SHA-256: ${text.sha256})`, text));
    } else {
      ensure(
        record.name === "react-compiler-runtime",
        "NOTICE_LICENSE_TEXT_MISSING",
      );
      for (const text of record.texts)
        output.push(section(`${text.name} (SHA-256: ${text.sha256})`, text));
      output.push(reactCompilerFallback(record, records));
    }
  }
  const text = output.join("\n") + "\n";
  ensure(
    Buffer.byteLength(text) <= MAX_OUTPUT_BYTES,
    "NOTICE_OUTPUT_TOO_LARGE",
  );
  return text;
}

function pnpmResult(command, args, root) {
  const result = spawnSync(command, args, {
    cwd: root,
    encoding: "utf8",
    maxBuffer: MAX_OUTPUT_BYTES,
    timeout: 30_000,
    env: { ...process.env, npm_config_offline: "true" },
  });
  ensure(result.status === 0, "NOTICE_PNPM_FAILED");
  return result.stdout;
}

export function generateNotices(
  root = ROOT,
  command = process.env.npm_execpath ?? "pnpm",
  { development = false } = {},
) {
  const project = JSON.parse(readText(path.join(root, "package.json")).text);
  ensure(
    project.packageManager === "pnpm@10.11.0" &&
      pnpmResult(command, ["--version"], root).trim() === "10.11.0",
    "NOTICE_PNPM_VERSION_INVALID",
  );
  const groups = JSON.parse(
    pnpmResult(
      command,
      [
        "--filter",
        "@conceptflowai/web...",
        "licenses",
        "list",
        "--prod",
        "--json",
      ],
      root,
    ),
  );
  const output = renderNotices(root, groups);
  const target = path.join(
    root,
    development ? "apps/web/.vite/notices" : "apps/web/dist",
    "assets/THIRD_PARTY_NOTICES.txt",
  );
  if (development) mkdirSync(path.dirname(target), { recursive: true });
  ensure(lstatSync(path.dirname(target)).isDirectory(), "NOTICE_BUILD_MISSING");
  writeFileSync(target, output, { flag: "w", mode: 0o644 });
  return {
    packages: Object.values(groups).flat().length,
    bytes: Buffer.byteLength(output),
  };
}

if (
  process.argv[1] &&
  path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)
) {
  try {
    const result = generateNotices(ROOT, undefined, {
      development: process.argv.includes("--dev"),
    });
    process.stdout.write(
      `Generated frontend notices (${result.packages} production entries; ${result.bytes} bytes).\n`,
    );
  } catch (error) {
    process.stderr.write(
      `Frontend notice generation failed: ${error instanceof NoticeError ? error.message : "NOTICE_INPUT_INVALID"}.\n`,
    );
    process.exitCode = 1;
  }
}
