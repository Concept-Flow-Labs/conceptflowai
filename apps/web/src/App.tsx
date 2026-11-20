import {
  createContext,
  lazy,
  Suspense,
  useContext,
  useRef,
  useState,
  type FormEvent,
} from "react";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  Link,
  matchPath,
  Navigate,
  NavLink,
  Outlet,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useSearchParams,
} from "react-router-dom";
import golden from "../../../packages/workflow-schema/fixtures/sales-report.valid.json";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import {
  ApiError,
  commandIdentity,
  mutate,
  request,
  type Capabilities,
  type CreatedWorkflow,
  type Session,
  type Workspace,
  type Workflow,
  type RunSummary,
  type CommandIdentity,
} from "./api";
import {
  Brand,
  AppFooter,
  Empty,
  ErrorNotice,
  Loading,
  PageHeading,
  MobileMenuToggle,
  shortDate,
  Status,
} from "./ui";
import { WorkflowPage } from "./WorkflowPage";
import { RunPage } from "./RunPage";
import { runHistoryKey } from "./queryPolicy";
import { useCommandScope } from "./useCommandScope";
import { blankWorkflow, upgradeAggregate } from "./graph";
import { WorkflowPortability } from "./WorkflowPortability";
import {
  WorkflowLibraryCard,
  WorkflowLifecycleControl,
  WorkflowLifecycleResult,
} from "./WorkflowLifecycleViews";
import {
  libraryEmptyTitle,
  libraryPath,
  libraryQueryKey,
  workflowArchived,
  workflowFilter,
  type WorkflowLibraryItem,
  type WorkflowState,
} from "./workflowLifecycle";
import { planningAvailable } from "./planning";
import { canViewUsage } from "./usage";
import { canManageRepeating } from "./scheduling";
import { canManageConnections } from "./connections";
import { NotificationsNav } from "./NotificationViews";
import {
  canReviewWorkspaceDeletion,
  workspaceIsFenced,
} from "./workspaceDeletion";
import { WorkspaceDeletionBanner } from "./WorkspaceDeletionViews";
const GraphBuilderPage = lazy(async () => ({
  default: (await import("./GraphBuilderPage")).GraphBuilderPage,
}));
const TemplatesPage = lazy(async () => ({
  default: (await import("./TemplatesPage")).TemplatesPage,
}));

const PlanningPage = lazy(async () => ({
  default: (await import("./PlanningPage")).PlanningPage,
}));
const DeliveryPage = lazy(async () => ({
  default: (await import("./DeliveryPage")).DeliveryPage,
}));
const WorkflowDeliveryPage = lazy(async () => ({
  default: (await import("./WorkflowDeliveryPage")).WorkflowDeliveryPage,
}));
const UsagePage = lazy(async () => ({
  default: (await import("./UsagePage")).UsagePage,
}));
const InputCollectionsPage = lazy(async () => ({
  default: (await import("./InputCollectionsPage")).InputCollectionsPage,
}));
const SchedulesPage = lazy(async () => ({
  default: (await import("./SchedulesPage")).SchedulesPage,
}));
const ConnectionsPage = lazy(async () => ({
  default: (await import("./ConnectionsPage")).ConnectionsPage,
}));
const ConnectorsPage = lazy(async () => ({
  default: (await import("./ConnectorsPage")).ConnectorsPage,
}));
const ConnectionImportPage = lazy(async () => ({
  default: (await import("./ConnectionsPage")).ConnectionImportPage,
}));
const NotificationsPage = lazy(async () => ({
  default: (await import("./NotificationsPage")).NotificationsPage,
}));
const WorkspaceDeletionPage = lazy(async () => ({
  default: (await import("./WorkspaceDeletionPage")).WorkspaceDeletionPage,
}));

interface WorkspaceContext {
  session: Session;
  workspace: Workspace;
  workspaces: Workspace[];
  capabilities: Capabilities;
  setWorkspace: (id: string) => void;
}
const Context = createContext<WorkspaceContext | null>(null);
export function useWorkspace() {
  const value = useContext(Context);
  if (!value) throw new Error("A workspace is required.");
  return value;
}

export function App() {
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/app/workflows" replace />} />
      <Route
        path="/app/workspaces/:workspaceId/deletion"
        element={
          <Suspense
            fallback={<Loading label="Loading workspace lifecycle settings…" />}
          >
            <WorkspaceDeletionPage />
          </Suspense>
        }
      />
      <Route path="/app" element={<Shell />}>
        <Route index element={<Navigate to="workflows" replace />} />
        <Route path="workflows" element={<Library />} />
        <Route
          path="templates"
          element={
            <Suspense
              fallback={<Loading label="Loading workflow templates…" />}
            >
              <TemplatesPage />
            </Suspense>
          }
        />
        <Route path="workflows/:workflowId" element={<WorkflowPage />} />
        <Route
          path="workflows/:workflowId/build"
          element={
            <Suspense fallback={<Loading label="Loading workflow canvas…" />}>
              <GraphBuilderPage />
            </Suspense>
          }
        />
        <Route
          path="plans"
          element={
            <Suspense fallback={<Loading label="Loading workflow planning…" />}>
              <PlanningPage />
            </Suspense>
          }
        />
        <Route
          path="plans/:jobId"
          element={
            <Suspense fallback={<Loading label="Loading planning request…" />}>
              <PlanningPage />
            </Suspense>
          }
        />
        <Route path="runs" element={<Runs />} />
        <Route path="runs/:runId" element={<RunPage />} />
        <Route
          path="inputs"
          element={
            <Suspense fallback={<Loading label="Loading input collections…" />}>
              <InputCollectionsPage />
            </Suspense>
          }
        />
        <Route
          path="inputs/:collectionId"
          element={
            <Suspense fallback={<Loading label="Loading input collection…" />}>
              <InputCollectionsPage />
            </Suspense>
          }
        />
        <Route
          path="schedules"
          element={
            <Suspense fallback={<Loading label="Loading schedules…" />}>
              <SchedulesPage />
            </Suspense>
          }
        />
        <Route
          path="schedules/:scheduleId"
          element={
            <Suspense fallback={<Loading label="Loading schedule…" />}>
              <SchedulesPage />
            </Suspense>
          }
        />
        <Route
          path="usage"
          element={
            <Suspense fallback={<Loading label="Loading workspace usage…" />}>
              <UsagePage />
            </Suspense>
          }
        />
        <Route
          path="connectors"
          element={
            <Suspense fallback={<Loading label="Loading connectors…" />}>
              <ConnectorsPage />
            </Suspense>
          }
        />
        <Route
          path="connections"
          element={
            <Suspense fallback={<Loading label="Loading source grants…" />}>
              <ConnectionsPage />
            </Suspense>
          }
        />
        <Route
          path="notifications"
          element={
            <Suspense fallback={<Loading label="Loading private notices…" />}>
              <NotificationsPage />
            </Suspense>
          }
        />
        <Route
          path="connections/:connectionId"
          element={
            <Suspense fallback={<Loading label="Loading source grant…" />}>
              <ConnectionsPage />
            </Suspense>
          }
        />
        <Route
          path="connection-imports/:jobId"
          element={
            <Suspense fallback={<Loading label="Loading attachment import…" />}>
              <ConnectionImportPage />
            </Suspense>
          }
        />
        <Route
          path="deliveries/:deliveryId"
          element={
            <Suspense fallback={<Loading label="Loading delivery review…" />}>
              <DeliveryPage />
            </Suspense>
          }
        />
        <Route
          path="workflows/:workflowId/delivery"
          element={
            <Suspense
              fallback={<Loading label="Loading delivery authorizations…" />}
            >
              <WorkflowDeliveryPage />
            </Suspense>
          }
        />
        <Route
          path="*"
          element={
            <Empty
              title="Page not found"
              action={
                <Link className="button" to="/app/workflows">
                  Open workflows
                </Link>
              }
            >
              This page is not available in your workspace.
            </Empty>
          }
        />
      </Route>
      <Route path="*" element={<Navigate to="/app/workflows" replace />} />
    </Routes>
  );
}

function Shell() {
  const client = useQueryClient();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [workspaceId, setWorkspace] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const session = useQuery({
    queryKey: ["session"],
    queryFn: async () => (await request<Session>("/api/v1/auth/session")).value,
  });
  const capabilities = useQuery({
    queryKey: ["capabilities"],
    queryFn: async () =>
      (await request<Capabilities>("/api/v1/capabilities")).value,
  });
  const workspaces = useQuery({
    queryKey: ["workspaces", session.data?.user_id],
    enabled: !!session.data,
    queryFn: async () =>
      (await request<Workspace[]>("/api/v1/workspaces")).value,
  });
  const logout = useMutation({
    mutationFn: async () => {
      if (session.data)
        await mutate<void>("/api/v1/auth/logout", session.data.csrf_token);
    },
    onSuccess: () => {
      client.clear();
      window.location.assign("/app/");
    },
  });
  const unauthorized =
    session.error instanceof ApiError && session.error.status === 401;
  if (unauthorized)
    return (
      <main className="sign-in">
        <div className="sign-in-story">
          <Brand />
          <p className="eyebrow">LESS REPEATING. MORE FINISHING.</p>
          <h1>
            Your data.
            <br />A clear path
            <br />
            to a finished report.
          </h1>
          <p>
            Save a workflow once. Bring a fresh CSV, check the figures, and
            leave with a report you can use.
          </p>
          <div className="sign-in-flow">
            <span>CSV</span>
            <i />
            <span>Exact totals</span>
            <i />
            <span>Private PDF</span>
          </div>
        </div>
        <div className="sign-in-card">
          <span className="mini-label">YOUR WORKSPACE</span>
          <h2>Welcome to ConceptFlow</h2>
          <p>Sign in to open your workflows and private files.</p>
          <a
            className="button button-wide"
            href="/api/v1/auth/login?return_to=/app"
          >
            Sign in to your workspace
          </a>
          <p className="muted small">
            Your files and run results stay private to your account.
          </p>
        </div>
      </main>
    );
  const error = session.error || capabilities.error || workspaces.error;
  if (error)
    return (
      <main className="boot">
        <Brand />
        <ErrorNotice
          error={error}
          onRetry={() =>
            void Promise.all([
              session.refetch(),
              capabilities.refetch(),
              workspaces.refetch(),
            ])
          }
        />
      </main>
    );
  if (session.isPending || capabilities.isPending || workspaces.isPending)
    return (
      <main className="boot">
        <Brand />
        <Loading />
      </main>
    );
  const active =
    workspaces.data?.find((item) => item.id === workspaceId) ??
    workspaces.data?.[0];
  if (!session.data || !capabilities.data || !active)
    return (
      <main className="boot">
        <Empty title="Your workspace is being prepared">
          Refresh in a moment to continue.
        </Empty>
      </main>
    );
  const workspaceTools = [
    { to: "/app/usage", label: "Usage", allowed: canViewUsage(active.role) },
    {
      to: "/app/connections",
      label: "Mailbox connections",
      allowed: canManageConnections(active.role),
    },
    {
      to: `/app/workspaces/${active.id}/deletion`,
      label: "Workspace deletion",
      allowed: canReviewWorkspaceDeletion(active.role),
    },
  ].filter((tool) => tool.allowed);
  const workspaceToolActive =
    workspaceTools.some((tool) =>
      matchPath({ path: tool.to, end: false }, pathname),
    ) || !!matchPath("/app/connection-imports/:jobId", pathname);
  return (
    <Context.Provider
      value={{
        session: session.data,
        workspace: active,
        workspaces: workspaces.data ?? [],
        capabilities: capabilities.data,
        setWorkspace,
      }}
    >
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <div className="app-shell">
        <aside className={`sidebar${menuOpen ? " nav-open" : ""}`}>
          <Link
            to="/app/workflows"
            className="brand-link"
            aria-label="ConceptFlow home"
          >
            <Brand />
          </Link>
          <MobileMenuToggle
            expanded={menuOpen}
            buttonRef={menuButton}
            onToggle={() => setMenuOpen((open) => !open)}
          />
          {workspaces.data && workspaces.data.length > 1 ? (
            <div className="workspace-picker">
              <label htmlFor="workspace">Workspace</label>
              <select
                id="workspace"
                value={active.id}
                onChange={(event) => {
                  setWorkspace(event.target.value);
                  setMenuOpen(false);
                  navigate("/app/workflows");
                }}
              >
                {workspaces.data.map((item) => (
                  <option value={item.id} key={item.id}>
                    {item.name}
                  </option>
                ))}
              </select>
            </div>
          ) : (
            <p className="current-workspace">
              <span>Workspace</span> <strong>{active.name}</strong>
            </p>
          )}
          <nav
            id="main-navigation"
            aria-label="Main navigation"
            onKeyDown={(event) => {
              if (menuOpen && event.key === "Escape") {
                event.preventDefault();
                setMenuOpen(false);
                menuButton.current?.focus();
              }
            }}
            onClick={(event) => {
              if (
                menuOpen &&
                event.target instanceof Element &&
                event.target.closest("a")
              ) {
                setMenuOpen(false);
                menuButton.current?.focus();
              }
            }}
          >
            <NotificationsNav
              workspaceId={active.id}
              actorId={session.data.user_id}
              enabled={!workspaceIsFenced(active.lifecycle_state)}
            />
            <NavLink
              to="/app/workflows"
              className={({ isActive }) =>
                isActive ? "nav-item active" : "nav-item"
              }
            >
              <span aria-hidden="true">▦</span>Workflows
            </NavLink>
            <NavLink
              to="/app/templates"
              className={({ isActive }) =>
                isActive ? "nav-item active" : "nav-item"
              }
            >
              <span aria-hidden="true">▧</span>Templates
            </NavLink>
            <NavLink
              to="/app/runs"
              className={({ isActive }) =>
                isActive ? "nav-item active" : "nav-item"
              }
            >
              <span aria-hidden="true">◷</span>Run history
            </NavLink>
            {planningAvailable(capabilities.data) && (
              <NavLink
                to="/app/plans"
                className={({ isActive }) =>
                  isActive ? "nav-item active" : "nav-item"
                }
              >
                <span aria-hidden="true">✦</span>AI planning
              </NavLink>
            )}
            {canManageRepeating(active.role) && (
              <>
                <NavLink
                  to="/app/inputs"
                  className={({ isActive }) =>
                    isActive ? "nav-item active" : "nav-item"
                  }
                >
                  <span aria-hidden="true">▤</span>Inputs
                </NavLink>
                <NavLink
                  to="/app/schedules"
                  className={({ isActive }) =>
                    isActive ? "nav-item active" : "nav-item"
                  }
                >
                  <span aria-hidden="true">◷</span>Schedules
                </NavLink>
              </>
            )}
            <NavLink
              to="/app/connectors"
              className={({ isActive }) =>
                isActive ? "nav-item active" : "nav-item"
              }
            >
              <span aria-hidden="true">⌘</span>Connectors
            </NavLink>
            {workspaceTools.length > 0 && (
              <details className="workspace-tools" open={workspaceToolActive}>
                <summary className="nav-item">Workspace tools</summary>
                {workspaceTools.map((tool) => (
                  <NavLink key={tool.to} to={tool.to} className="nav-item">
                    {tool.label}
                  </NavLink>
                ))}
              </details>
            )}
          </nav>
          <div className="account">
            <div className="avatar" aria-hidden="true">
              {(session.data.email ?? "You").slice(0, 1).toUpperCase()}
            </div>
            <div className="account-detail">
              <span>{session.data.email ?? "Your account"}</span>
              <span className="account-role">{active.role}</span>
            </div>
            <button
              className="sign-out"
              type="button"
              onClick={() => logout.mutate()}
              disabled={logout.isPending}
            >
              Sign out
            </button>
          </div>
        </aside>
        <div className="app-content">
          <header className="topbar">
            <span>Work, with a clear flow.</span>
            <span className="private-badge">
              <svg viewBox="0 0 16 16" aria-hidden="true">
                <path d="M4 7V5a4 4 0 0 1 8 0v2M3 7h10v7H3z" />
              </svg>
              Private workspace
            </span>
          </header>
          <main id="main" tabIndex={-1} className="main-content">
            <ErrorNotice error={logout.error} />
            {workspaceIsFenced(active.lifecycle_state) ? (
              <WorkspaceDeletionBanner
                workspaceId={active.id}
                owner={active.role === "owner"}
              />
            ) : (
              <Outlet />
            )}
          </main>
          <AppFooter />
        </div>
      </div>
    </Context.Provider>
  );
}

function Library() {
  const { session, workspace } = useWorkspace();
  return <WorkflowLibrary key={`${workspace.id}:${session.user_id}`} />;
}

function WorkflowLibrary() {
  const { session, workspace, capabilities } = useWorkspace();
  const client = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [showCreate, setShowCreate] = useState(false);
  const [createMode, setCreateMode] = useState<"report" | "blank">("report");
  const [search, setSearch] = useState("");
  const [params, setParams] = useSearchParams();
  const state = workflowFilter(params.get("state"));
  const [reviews, setReviews] = useState<Record<string, WorkflowState>>({});
  const [lastChanged, setLastChanged] = useState<WorkflowState | null>(null);
  const createIdentity = useRef<CommandIdentity | null>(null);
  const captureCompletion = useCommandScope(workspace.id);
  const workflows = useInfiniteQuery({
    queryKey: libraryQueryKey(workspace.id, session.user_id, state),
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) =>
      (
        await request<WorkflowLibraryItem[]>(
          libraryPath(workspace.id, state, pageParam),
        )
      ).value,
    getNextPageParam: (page) =>
      page.length === 50 ? page.at(-1)?.id : undefined,
  });
  const create = useMutation({
    mutationFn: async () => {
      const isCurrent = captureCompletion();
      createIdentity.current = commandIdentity(
        createIdentity.current,
        JSON.stringify([workspace.id, name.trim(), createMode]),
      );
      const definition =
        createMode === "report"
          ? upgradeAggregate(
              golden as unknown as WorkflowDefinition,
              "aggregate",
            )
          : blankWorkflow("draft", name.trim());
      if (createMode === "report") {
        const aggregate = definition.nodes.find(
          (node) => node.id === "aggregate",
        );
        if (aggregate) aggregate.label = "Calculate totals";
      }
      const result = (
        await mutate<CreatedWorkflow>(
          `/api/v1/workspaces/${workspace.id}/workflows`,
          session.csrf_token,
          {
            name: name.trim(),
            description:
              createMode === "report"
                ? "Sales totals grouped from a CSV, with a private PDF report."
                : "A custom linear workflow built from the available report steps.",
            definition,
          },
          { key: createIdentity.current.key },
        )
      ).value;
      return { result, isCurrent, build: createMode === "blank" };
    },
    onSuccess: async ({ result, isCurrent, build }) => {
      await client.invalidateQueries({
        queryKey: ["library", result.workflow.workspace_id],
      });
      if (isCurrent())
        navigate(
          `/app/workflows/${result.workflow.id}${build ? "/build" : ""}`,
        );
    },
  });
  const canEdit = ["owner", "admin", "builder"].includes(workspace.role);
  const all = workflows.data?.pages.flat() ?? [];
  const filtered = all.filter((item) =>
    `${item.name} ${item.description}`
      .toLowerCase()
      .includes(search.toLowerCase()),
  );
  function submit(event: FormEvent) {
    event.preventDefault();
    if (name.trim()) create.mutate();
  }
  return (
    <>
      <PageHeading
        eyebrow="YOUR WORKSPACE"
        title="Workflow library"
        action={
          canEdit && (
            <div className="heading-actions">
              {planningAvailable(capabilities) && (
                <Link className="button button-secondary" to="/app/plans">
                  Describe a workflow
                </Link>
              )}
              <button
                className="button button-secondary"
                type="button"
                disabled={create.isPending}
                onClick={() => {
                  setCreateMode("blank");
                  setShowCreate(true);
                }}
              >
                Start blank workflow
              </button>
              <button
                className="button"
                type="button"
                disabled={create.isPending}
                onClick={() => {
                  setCreateMode("report");
                  setShowCreate(true);
                }}
              >
                New report workflow
              </button>
            </div>
          )
        }
      >
        A repeatable path from your source data to a finished report.
      </PageHeading>
      <section className="welcome-strip">
        <div className="welcome-illustration" aria-hidden="true">
          <span>CSV</span>
          <i />
          <span>Σ</span>
          <i />
          <span>PDF</span>
        </div>
        <div>
          <h2>Start with a sales report</h2>
          <p>
            Upload a CSV, group exact revenue totals, and create a downloadable
            PDF.
          </p>
        </div>
        <Link className="button button-secondary" to="/app/templates">
          Browse templates
        </Link>
      </section>
      <WorkflowPortability />
      {showCreate && (
        <section
          className="panel create-panel"
          aria-labelledby="create-heading"
        >
          <form onSubmit={submit}>
            <div>
              <h2 id="create-heading">
                {createMode === "blank"
                  ? "Name your blank workflow"
                  : "Name your report workflow"}
              </h2>
              <p className="muted">
                {createMode === "blank"
                  ? "Start with an empty canvas, then add and connect the available steps."
                  : "We’ll add the four report steps. You can adjust the settings next."}
              </p>
            </div>
            <label htmlFor="workflow-name">Workflow name</label>
            <div className="inline-form">
              <input
                autoFocus
                id="workflow-name"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="e.g. Monthly regional sales"
                maxLength={200}
                required
                disabled={create.isPending}
              />
              <button
                className="button"
                disabled={create.isPending || !name.trim()}
              >
                {create.isPending ? "Creating…" : "Create workflow"}
              </button>
              <button
                className="button button-secondary"
                type="button"
                onClick={() => setShowCreate(false)}
                disabled={create.isPending}
              >
                Cancel
              </button>
            </div>
            <ErrorNotice error={create.error} />
          </form>
        </section>
      )}
      {lastChanged && (
        <WorkflowLifecycleResult
          workflow={lastChanged}
          onConfirmed={setLastChanged}
        />
      )}
      {Object.values(reviews).map((workflow) => (
        <section
          key={workflow.id}
          className="panel"
          aria-label={`Workflow state review: ${workflow.name}`}
        >
          <WorkflowLifecycleControl
            workflow={workflow}
            reviewImmediately
            onClose={() =>
              setReviews((previous) => {
                const next = { ...previous };
                delete next[workflow.id];
                return next;
              })
            }
            onConfirmed={(latest) => {
              setLastChanged(latest);
              setReviews((previous) => {
                const next = { ...previous };
                delete next[workflow.id];
                return next;
              });
            }}
          />
        </section>
      ))}
      <section className="library-section" aria-labelledby="library-heading">
        <div className="section-heading">
          <h2 id="library-heading">
            Saved workflows{" "}
            <span className="count">
              {all.length}
              {workflows.hasNextPage ? "+" : ""} loaded
            </span>
          </h2>
          <label className="library-filter">
            <span>Workflow state</span>
            <select
              value={state}
              onChange={(event) => {
                const next = new URLSearchParams(params);
                next.set("state", event.target.value);
                setParams(next);
              }}
            >
              <option value="active">Active</option>
              <option value="draft">Draft</option>
              <option value="published">Published</option>
              <option value="archived">Archived</option>
              <option value="all">All states</option>
            </select>
          </label>
          <label className="search">
            <span className="sr-only">Search loaded workflows</span>
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search loaded workflows…"
            />
          </label>
        </div>
        <ErrorNotice
          error={workflows.error}
          onRetry={() => void workflows.refetch()}
        />
        {workflows.isPending ? (
          <Loading label="Loading workflows…" />
        ) : workflows.error && !workflows.data ? null : filtered.length ? (
          <div className="workflow-grid">
            {filtered.map((item) => (
              <WorkflowLibraryCard
                key={item.id}
                workflow={item}
                actorId={session.user_id}
                action={
                  canEdit && (
                    <button
                      type="button"
                      className="button button-small button-secondary library-state-button"
                      disabled={!!reviews[item.id]}
                      onClick={() =>
                        setReviews((previous) => ({
                          ...previous,
                          [item.id]: item,
                        }))
                      }
                    >
                      {workflowArchived(item)
                        ? "Restore workflow"
                        : "Archive workflow"}
                    </button>
                  )
                }
              />
            ))}
          </div>
        ) : (
          <Empty
            title={libraryEmptyTitle(state, search)}
            action={
              !search && canEdit && state !== "archived" ? (
                <button
                  className="button"
                  type="button"
                  onClick={() => {
                    setCreateMode("report");
                    setShowCreate(true);
                  }}
                >
                  Create a report workflow
                </button>
              ) : undefined
            }
          >
            {search
              ? "Try another search, or load more workflows in this state. Search covers only the loaded page results."
              : state === "archived"
                ? "Archived workflows keep their saved definition and history. Change the state filter to find active workflows."
                : "Create a report workflow or change the state filter to find other saved workflows."}
          </Empty>
        )}
        {workflows.hasNextPage && (
          <div className="load-more">
            <button
              type="button"
              className="button button-secondary"
              onClick={() => void workflows.fetchNextPage()}
              disabled={workflows.isFetchingNextPage}
            >
              Load more workflows
            </button>
          </div>
        )}
      </section>
    </>
  );
}

function Runs() {
  const { workspace, session } = useWorkspace();
  const [params, setParams] = useSearchParams();
  const workflows = useQuery({
    queryKey: ["workflow-picker", workspace.id, session.user_id],
    queryFn: async () =>
      (
        await request<Workflow[]>(
          `/api/v1/workspaces/${workspace.id}/workflows?limit=100&state=all`,
        )
      ).value,
  });
  const selected = params.get("workflow") ?? workflows.data?.[0]?.id;
  const runs = useQuery({
    queryKey: runHistoryKey(selected, 100),
    enabled: !!selected,
    queryFn: async () =>
      (
        await request<RunSummary[]>(
          `/api/v1/workflows/${selected}/runs?limit=100`,
        )
      ).value,
    refetchInterval: (query) =>
      query.state.data?.some((run) =>
        ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(run.state),
      )
        ? 2000
        : false,
  });
  return (
    <>
      <PageHeading eyebrow="YOUR WORKSPACE" title="Run history">
        See which version ran, what happened, and where your report is.
      </PageHeading>
      {workflows.data?.length ? (
        <section className="panel">
          <label htmlFor="history-workflow">Workflow</label>
          <select
            id="history-workflow"
            value={selected}
            onChange={(event) => setParams({ workflow: event.target.value })}
          >
            {workflows.data.map((item) => (
              <option value={item.id} key={item.id}>
                {item.name}
              </option>
            ))}
          </select>
        </section>
      ) : null}
      <ErrorNotice
        error={workflows.error || runs.error}
        onRetry={() => {
          void workflows.refetch();
          if (selected) void runs.refetch();
        }}
      />
      {workflows.isPending || (selected && runs.isPending) ? (
        <Loading label="Loading run history…" />
      ) : workflows.error || runs.error ? null : runs.data?.length ? (
        <section className="panel table-panel">
          <table>
            <thead>
              <tr>
                <th>Run</th>
                <th>Status</th>
                <th>Workflow version</th>
                <th>Started</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {runs.data.map((run) => (
                <tr key={run.id}>
                  <td>
                    <Link to={`/app/runs/${run.id}`}>{run.id.slice(0, 8)}</Link>
                  </td>
                  <td>
                    <Status state={run.state} />
                  </td>
                  <td>Version {run.revision}</td>
                  <td>{shortDate(run.created_at)}</td>
                  <td>
                    <Link className="text-link" to={`/app/runs/${run.id}`}>
                      View run
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ) : (
        <Empty
          title="No runs yet"
          action={
            selected && (
              <Link className="button" to={`/app/workflows/${selected}`}>
                Open workflow
              </Link>
            )
          }
        >
          Upload a file and start a report from a workflow. Its progress and
          results will appear here.
        </Empty>
      )}
    </>
  );
}
