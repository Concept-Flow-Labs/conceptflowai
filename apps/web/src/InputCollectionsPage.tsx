import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useWorkspace } from "./App";
import {
  ApiError,
  commandIdentity,
  mutate,
  request,
  sha256,
  uploadTabular,
  validateFile,
  type Artifact,
  type CommandIdentity,
} from "./api";
import {
  canManageRepeating,
  collectionCanEnroll,
  collectionColumns,
  collectionPolicyValid,
  inputReleaseKey,
  type CollectionCreateRequest,
  type InputCollection,
  type InputItem,
} from "./scheduling";
import {
  CollectionScope,
  InputItemRow,
  RepeatingDisabled,
} from "./SchedulingViews";
import { useTabularPreview } from "./useTabularPreview";
import { WorkbookSelector } from "./WorkbookSelector";
import { tabularMediaType, XLSX_MEDIA_TYPE } from "./spreadsheets";
import { Empty, ErrorNotice, Loading, PageHeading, Status, bytes } from "./ui";
import { useCommandScope } from "./useCommandScope";

export function InputCollectionsPage() {
  const { collectionId } = useParams();
  const { workspace } = useWorkspace();
  return collectionId ? (
    <CollectionDetail key={collectionId} collectionId={collectionId} />
  ) : (
    <CollectionsLibrary key={workspace.id} />
  );
}
function CollectionsLibrary() {
  const { workspace, session, capabilities } = useWorkspace();
  const client = useQueryClient();
  const navigate = useNavigate();
  const capture = useCommandScope(workspace.id);
  const identity = useRef<CommandIdentity | null>(null);
  const [name, setName] = useState("");
  const [format, setFormat] = useState<"csv" | "xlsx">("csv");
  const [columns, setColumns] = useState("");
  const [sheet, setSheet] = useState("");
  const [header, setHeader] = useState(1);
  const [maxMiB, setMaxMiB] = useState(
    Math.min(25, capabilities.limits.upload_max_bytes / 1048576),
  );
  const allowed = canManageRepeating(workspace.role);
  const enabled = capabilities.features.schedules;
  const collections = useQuery({
    queryKey: ["input-collections", workspace.id],
    enabled: allowed,
    queryFn: async () =>
      (
        await request<InputCollection[]>(
          `/api/v1/workspaces/${workspace.id}/input-collections?limit=100`,
        )
      ).value,
  });
  const create = useMutation({
    mutationFn: async () => {
      const maxBytes = maxMiB * 1048576;
      if (
        !allowed ||
        !enabled ||
        !name.trim() ||
        !collectionPolicyValid(
          format,
          sheet,
          header,
          maxBytes,
          capabilities.limits.upload_max_bytes,
        )
      )
        throw new Error(
          "Review the collection name, source selection and file-size bound.",
        );
      const payload: CollectionCreateRequest = {
        name: name.trim(),
        source_format: format,
        required_columns: collectionColumns(columns),
        sheet_name: format === "xlsx" ? sheet : null,
        header_row: format === "xlsx" ? header : 1,
        max_size_bytes: maxBytes,
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([workspace.id, payload]),
      );
      const current = capture();
      const result = (
        await mutate<InputCollection>(
          `/api/v1/workspaces/${workspace.id}/input-collections`,
          session.csrf_token,
          payload,
          { key: identity.current.key },
        )
      ).value;
      return { result, current };
    },
    onSuccess: ({ result, current }) => {
      void client.invalidateQueries({
        queryKey: ["input-collections", workspace.id],
      });
      if (current()) navigate(`/app/inputs/${result.id}`);
    },
  });
  if (!allowed)
    return (
      <Empty title="Input collection access is restricted">
        A workspace owner, admin or builder can manage recurring inputs.
      </Empty>
    );
  return (
    <>
      <PageHeading eyebrow="FRESH REPORT INPUTS" title="Input collections">
        Enroll files deliberately for future reports. Schedules select the next
        available unprocessed file; one-time report samples stay outside these
        queues.
      </PageHeading>
      {!enabled && <RepeatingDisabled />}
      <ErrorNotice
        error={collections.error}
        onRetry={() => void collections.refetch()}
      />
      <section className="panel recent-runs">
        <h2>Your input collections</h2>
        {collections.isPending ? (
          <Loading label="Loading input collections…" />
        ) : collections.data?.length ? (
          collections.data.map((collection) => (
            <Link key={collection.id} to={`/app/inputs/${collection.id}`}>
              <Status state={collection.state} />
              <span>{collection.name}</span>
              <span>
                {collection.source_format.toUpperCase()} · policy{" "}
                {collection.policy_version}
              </span>
              <span className="text-link">Open collection</span>
            </Link>
          ))
        ) : (
          <p className="muted">No collection has been created.</p>
        )}
        <p className="field-help">Showing up to 100 collections.</p>
      </section>
      <form
        className="panel planning-form"
        aria-label="Create input collection"
        onSubmit={(event) => {
          event.preventDefault();
          create.mutate();
        }}
      >
        <h2>Create a collection</h2>
        <fieldset disabled={!enabled || create.isPending}>
          <legend className="sr-only">Collection source policy</legend>
          <label htmlFor="collection-name">Collection name</label>
          <input
            id="collection-name"
            required
            maxLength={200}
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="Monthly sales files"
          />
          <label htmlFor="collection-format">Accepted file format</label>
          <select
            id="collection-format"
            value={format}
            onChange={(event) =>
              setFormat(event.target.value as "csv" | "xlsx")
            }
          >
            <option value="csv">CSV</option>
            <option value="xlsx">XLSX workbook</option>
          </select>
          {format === "xlsx" && (
            <div className="settings-row">
              <div>
                <label htmlFor="collection-sheet">Exact worksheet name</label>
                <input
                  id="collection-sheet"
                  required
                  maxLength={62}
                  value={sheet}
                  onChange={(event) => setSheet(event.target.value)}
                />
              </div>
              <div>
                <label htmlFor="collection-header">
                  Physical header row (1–20)
                </label>
                <input
                  id="collection-header"
                  type="number"
                  min={1}
                  max={20}
                  required
                  value={header || ""}
                  onChange={(event) =>
                    setHeader(event.target.valueAsNumber || 0)
                  }
                />
              </div>
            </div>
          )}
          <label htmlFor="collection-columns">
            Required column names, one exact name per line
          </label>
          <textarea
            id="collection-columns"
            rows={4}
            value={columns}
            onChange={(event) => setColumns(event.target.value)}
            maxLength={40200}
          />
          <label htmlFor="collection-size">Maximum file size (MiB)</label>
          <input
            id="collection-size"
            type="number"
            min={1 / 1048576}
            max={Math.min(25, capabilities.limits.upload_max_bytes / 1048576)}
            step="any"
            value={maxMiB || ""}
            required
            onChange={(event) => setMaxMiB(event.target.valueAsNumber || 0)}
          />
          <p className="field-help">
            The source policy is fixed for this collection. It must be
            compatible with the published workflow selected by a schedule. Each
            uploaded file is validated before it can be enrolled.
          </p>
          <button
            className="button"
            type="submit"
            disabled={!enabled || create.isPending}
          >
            {create.isPending ? "Creating…" : "Create input collection"}
          </button>
        </fieldset>
        <ErrorNotice error={create.error} />
      </form>
    </>
  );
}
function CollectionDetail({ collectionId }: { collectionId: string }) {
  const { workspace, session, capabilities, setWorkspace } = useWorkspace();
  const client = useQueryClient();
  const [artifactId, setArtifactId] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<unknown>(null);
  const [duplicateConsent, setDuplicateConsent] = useState("");
  const [releaseConsent, setReleaseConsent] = useState("");
  const [added, setAdded] = useState(false);
  const uploadIdentity = useRef<CommandIdentity | null>(null);
  const enrollIdentity = useRef<CommandIdentity | null>(null);
  const collection = useQuery({
    queryKey: ["input-collection", collectionId],
    queryFn: () =>
      request<InputCollection>(`/api/v1/input-collections/${collectionId}`),
  });
  const itemPages = useInfiniteQuery({
    queryKey: ["input-items", collectionId],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) =>
      (
        await request<InputItem[]>(
          `/api/v1/input-collections/${collectionId}/items?limit=100${pageParam ? `&after=${pageParam}` : ""}`,
        )
      ).value,
    getNextPageParam: (last) =>
      last.length === 100 ? last.at(-1)?.id : undefined,
    refetchInterval: (query) =>
      query.state.data?.pages.flat().some((item) => item.state === "RESERVED")
        ? 3000
        : false,
  });
  const items = { ...itemPages, data: itemPages.data?.pages.flat() };
  const artifact = useQuery({
    queryKey: ["artifact", artifactId],
    enabled: !!artifactId,
    queryFn: async () =>
      (await request<Artifact>(`/api/v1/artifacts/${artifactId}`)).value,
    refetchInterval: (query) =>
      query.state.data &&
      ["UPLOADING", "SCAN_PENDING", "SCANNING"].includes(query.state.data.state)
        ? 1000
        : false,
  });
  const preview = useTabularPreview(
    artifactId,
    artifact.data?.state === "READY",
    {
      sheetName: collection.data?.value.sheet_name ?? "",
      headerRow: collection.data?.value.header_row ?? 1,
    },
  );
  useEffect(() => {
    if (collection.data) setWorkspace(collection.data.value.workspace_id);
  }, [collection.data, setWorkspace]);
  const allowed =
    !!collection.data &&
    workspace.id === collection.data.value.workspace_id &&
    canManageRepeating(workspace.role);
  const enabled = capabilities.features.schedules;
  const matches = useQuery({
    queryKey: ["input-duplicates", collectionId, artifact.data?.sha256],
    enabled: artifact.data?.state === "READY" && !!artifact.data.sha256,
    queryFn: async () =>
      (
        await request<InputItem[]>(
          `/api/v1/input-collections/${collectionId}/items?limit=1&artifact_sha256=${artifact.data?.sha256}`,
        )
      ).value,
  });
  const duplicate = !!matches.data?.length;
  const duplicateScope = JSON.stringify([
    collectionId,
    collection.data?.value.policy_version,
    artifactId,
    artifact.data?.sha256,
  ]);
  function clearFile() {
    setArtifactId(null);
    setDuplicateConsent("");
    uploadIdentity.current = null;
    enrollIdentity.current = null;
    setUploadError(null);
  }
  async function chooseFile(file: File | undefined) {
    if (!file || !collection.data) return;
    setAdded(false);
    setUploadError(null);
    setArtifactId(null);
    setDuplicateConsent("");
    if (
      tabularMediaType(file.name) !==
      (collection.data.value.source_format === "csv"
        ? "text/csv"
        : XLSX_MEDIA_TYPE)
    ) {
      setUploadError(
        new Error(
          `Choose a ${collection.data.value.source_format.toUpperCase()} file for this collection.`,
        ),
      );
      return;
    }
    const problem = validateFile(
      file,
      Math.min(
        collection.data.value.max_size_bytes,
        capabilities.limits.upload_max_bytes,
      ),
    );
    if (problem) {
      setUploadError(new Error(problem));
      return;
    }
    setUploading(true);
    try {
      const digest = await sha256(file);
      uploadIdentity.current = commandIdentity(
        uploadIdentity.current,
        JSON.stringify([
          collection.data.value.workspace_id,
          file.name,
          file.size,
          digest,
        ]),
      );
      const saved = await uploadTabular(
        file,
        collection.data.value.workspace_id,
        session.csrf_token,
        digest,
        uploadIdentity.current.key,
      );
      client.setQueryData(["artifact", saved.id], saved);
      setArtifactId(saved.id);
    } catch (error) {
      setUploadError(error);
    } finally {
      setUploading(false);
    }
  }
  const enroll = useMutation({
    mutationFn: async () => {
      if (
        !enabled ||
        !allowed ||
        !matches.isSuccess ||
        matches.isFetching ||
        !collection.data ||
        !artifactId ||
        !collectionCanEnroll(
          collection.data.value,
          artifact.data,
          preview.data,
        ) ||
        (duplicate && duplicateConsent !== duplicateScope)
      )
        throw new Error(
          "Choose a ready file matching this collection and review any duplicate-content warning.",
        );
      const payload = { artifact_id: artifactId };
      enrollIdentity.current = commandIdentity(
        enrollIdentity.current,
        JSON.stringify([collectionId, payload]),
      );
      return mutate<InputItem>(
        `/api/v1/input-collections/${collectionId}/items`,
        session.csrf_token,
        payload,
        { key: enrollIdentity.current.key },
      );
    },
    onSuccess: () => {
      setAdded(true);
      clearFile();
      void items.refetch();
    },
    onError: (error) => {
      if (error instanceof ApiError && [409, 422].includes(error.status)) {
        void collection.refetch();
        void matches.refetch();
        void items.refetch();
      }
    },
  });
  const changeState = useMutation({
    mutationFn: (action: "pause" | "resume") => {
      if (!collection.data?.etag)
        throw new Error("Refresh the collection before changing its state.");
      return mutate<InputCollection>(
        `/api/v1/input-collections/${collectionId}/${action}`,
        session.csrf_token,
        undefined,
        { token: collection.data.etag },
      );
    },
    onSuccess: (result) => {
      client.setQueryData(["input-collection", collectionId], result);
      void client.invalidateQueries({ queryKey: ["input-collections"] });
      void client.invalidateQueries({ queryKey: ["schedules"] });
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409)
        void collection.refetch();
    },
  });
  const release = useMutation({
    mutationFn: (item: InputItem) => {
      if (
        item.state !== "NEEDS_ATTENTION" ||
        releaseConsent !== inputReleaseKey(item)
      )
        throw new Error(
          "Confirm release of this exact unconsumed assignment first.",
        );
      return mutate<InputItem>(
        `/api/v1/input-items/${item.id}/release`,
        session.csrf_token,
        undefined,
        { token: `"${item.state_version}"` },
      );
    },
    onSuccess: () => {
      setReleaseConsent("");
      void items.refetch();
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) {
        setReleaseConsent("");
        void items.refetch();
      }
    },
  });
  if (collection.isPending)
    return <Loading label="Loading input collection…" />;
  if (collection.error || !collection.data)
    return (
      <ErrorNotice
        error={collection.error}
        onRetry={() => void collection.refetch()}
      />
    );
  const value = collection.data.value;
  const busy = changeState.isPending || release.isPending || enroll.isPending;
  return (
    <>
      <Link className="text-link breadcrumb" to="/app/inputs">
        All input collections
      </Link>
      <PageHeading
        eyebrow="RECURRING INPUT COLLECTION"
        title={value.name}
        action={<Status state={value.state} />}
      >
        Every enrolled file keeps its immutable digest and assignment. Source
        consumption is separate from later report or delivery outcomes.
      </PageHeading>
      {!enabled && <RepeatingDisabled />}
      <ErrorNotice
        error={changeState.error || release.error}
        onRetry={() => {
          void collection.refetch();
          void items.refetch();
        }}
      />
      <section className="panel">
        <h2>Fixed source policy</h2>
        <CollectionScope collection={value} />
        <div className="heading-actions">
          {value.state === "ACTIVE" ? (
            <button
              className="button button-secondary"
              type="button"
              disabled={!allowed || busy}
              onClick={() => changeState.mutate("pause")}
            >
              Pause collection
            </button>
          ) : (
            value.state === "PAUSED" && (
              <button
                className="button button-secondary"
                type="button"
                disabled={!allowed || busy || !enabled}
                onClick={() => changeState.mutate("resume")}
              >
                Resume collection
              </button>
            )
          )}
          <Link className="text-link" to="/app/schedules">
            Open schedules
          </Link>
        </div>
      </section>
      <section className="panel planning-form">
        <h2>Upload, validate, then enroll a file</h2>
        <p>
          A successful upload is not enrollment. Use the separate button after
          validation to add this file to the future-run queue.
        </p>
        <label htmlFor="collection-file">Private source file</label>
        <input
          id="collection-file"
          type="file"
          accept={
            value.source_format === "csv"
              ? ".csv,text/csv"
              : `.xlsx,${XLSX_MEDIA_TYPE}`
          }
          disabled={
            !allowed ||
            !enabled ||
            value.state !== "ACTIVE" ||
            uploading ||
            busy
          }
          onChange={(event) => {
            void chooseFile(event.target.files?.[0]);
            event.target.value = "";
          }}
        />
        {uploading && <p role="status">Uploading the private file…</p>}
        <ErrorNotice
          error={uploadError || artifact.error || preview.error || enroll.error}
        />
        {artifact.data && (
          <>
            <div className="file-summary">
              <div>
                <strong>{artifact.data.file_name}</strong>
                <p>{bytes(artifact.data.size_bytes)}</p>
              </div>
              <Status state={artifact.data.state} />
            </div>
            {preview.workbook && (
              <WorkbookSelector
                inspection={preview.workbook}
                value={{
                  sheetName: value.sheet_name ?? "",
                  headerRow: value.header_row,
                }}
                disabled
                onChange={() => {}}
              />
            )}
            {preview.data && (
              <p>
                Validated header names:{" "}
                {preview.data.columns
                  .map((column) =>
                    typeof column === "string" ? column : column.name,
                  )
                  .join(", ")}
              </p>
            )}
            {!collectionCanEnroll(value, artifact.data, preview.data) &&
              artifact.data.state === "READY" && (
                <p className="field-help danger-text">
                  This file must match the collection's format, required
                  columns, selected worksheet/header and size limit before
                  enrollment.
                </p>
              )}
            {duplicate && (
              <div className="notice notice-warning">
                <div>
                  <strong>Matching file content is already enrolled</strong>
                  <p>
                    Another intentional enrollment can produce another report. A
                    retry of the same enrollment command returns the existing
                    item.
                  </p>
                  <label className="checkbox-label">
                    <input
                      type="checkbox"
                      checked={duplicateConsent === duplicateScope}
                      disabled={busy}
                      onChange={(event) =>
                        setDuplicateConsent(
                          event.target.checked ? duplicateScope : "",
                        )
                      }
                    />
                    <span>
                      I intend to add this matching content again as a separate
                      input.
                    </span>
                  </label>
                </div>
              </div>
            )}
            <div className="heading-actions">
              <button
                className="button"
                type="button"
                disabled={
                  !allowed ||
                  !enabled ||
                  !matches.isSuccess ||
                  matches.isFetching ||
                  busy ||
                  !!preview.error ||
                  !collectionCanEnroll(value, artifact.data, preview.data) ||
                  (duplicate && duplicateConsent !== duplicateScope)
                }
                onClick={() => enroll.mutate()}
              >
                {enroll.isPending
                  ? "Enrolling…"
                  : "Add validated file to collection"}
              </button>
              <button
                className="button button-secondary"
                type="button"
                disabled={busy || uploading}
                onClick={clearFile}
              >
                Clear selected upload
              </button>
            </div>
          </>
        )}
        {added && (
          <p className="success-text" role="status">
            The validated file was explicitly enrolled. Its queue item is listed
            below.
          </p>
        )}
      </section>
      <ErrorNotice
        error={matches.error}
        onRetry={() => void matches.refetch()}
      />
      <ErrorNotice error={items.error} onRetry={() => void items.refetch()} />
      <section className="panel">
        <div className="section-heading">
          <h2>Files and assignments</h2>
          <button
            className="button button-small button-secondary"
            type="button"
            disabled={items.isFetching}
            onClick={() => void items.refetch()}
          >
            Refresh queue
          </button>
        </div>
        {items.isPending ? (
          <Loading label="Loading input assignments…" />
        ) : items.data?.length ? (
          items.data.map((item) => (
            <InputItemRow
              key={item.id}
              item={item}
              canRelease={allowed && !release.isPending}
              pending={release.isPending && release.variables?.id === item.id}
              confirmation={releaseConsent}
              onConfirm={setReleaseConsent}
              onRelease={() => release.mutate(item)}
            />
          ))
        ) : (
          <p className="muted">
            No files have been enrolled. Uploading a one-time report sample does
            not add it here.
          </p>
        )}
        {items.hasNextPage && (
          <button
            className="button button-secondary"
            type="button"
            disabled={items.isFetchingNextPage}
            onClick={() => void items.fetchNextPage()}
          >
            Load more input assignments
          </button>
        )}
        <p className="field-help">
          Items are shown oldest finalized first, in pages of up to 100.
        </p>
      </section>
    </>
  );
}
