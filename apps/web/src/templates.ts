import { useQuery } from "@tanstack/react-query";
import type { components, paths } from "./generated/api";
import {
  ApiError,
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
  type CreatedWorkflow,
} from "./api";

export type TemplateVersion = components["schemas"]["TemplateVersionView"];
export type TemplateInstantiation = NonNullable<
  paths["/api/v1/templates/{template_version_id}/instantiate"]["post"]["requestBody"]
>["content"]["application/json"];

export interface TemplateGroup {
  id: string;
  name: string;
  versions: TemplateVersion[];
}

export function groupTemplateVersions(
  versions: readonly TemplateVersion[],
): TemplateGroup[] {
  const groups = new Map<string, TemplateGroup>();
  for (const version of versions) {
    const group = groups.get(version.template_id);
    if (group) group.versions.push(version);
    else
      groups.set(version.template_id, {
        id: version.template_id,
        name: version.name,
        versions: [version],
      });
  }
  return Array.from(groups.values());
}

export function canCreateFromTemplate(role: string): boolean {
  return ["owner", "admin", "builder"].includes(role);
}

export function templateReportReady(template: TemplateVersion): boolean {
  return (
    template.compatibility === "ready" &&
    template.ready_for_report_editor === true
  );
}

export function templateReadiness(template: TemplateVersion): string {
  if (template.compatibility === "connection_required")
    return "Connection required";
  if (template.compatibility === "incompatible")
    return "Incompatible installed steps";
  return templateReportReady(template) ? "Ready" : "Setup required";
}

export function templateMatchesSearch(
  template: TemplateVersion,
  search: string,
): boolean {
  const query = search.trim().toLowerCase();
  return (
    !query ||
    [
      template.name,
      template.description,
      template.template_id,
      template.version,
      ...template.required_services,
      ...template.data_requirements.flatMap((requirement) => [
        requirement.format,
        ...requirement.required_columns,
      ]),
    ]
      .join(" ")
      .toLowerCase()
      .includes(query)
  );
}

export async function templateCatalog(): Promise<TemplateVersion[]> {
  return (await request<TemplateVersion[]>("/api/v1/templates")).value;
}

export function useTemplateCatalog(actorId?: string) {
  return useQuery({
    queryKey: ["templates", actorId],
    queryFn: templateCatalog,
    enabled: !!actorId,
  });
}

export function templateIdentity(
  previous: CommandIdentity | null,
  actorId: string,
  versionId: string,
  payload: TemplateInstantiation,
): CommandIdentity {
  return commandIdentity(
    previous,
    JSON.stringify([actorId, versionId, payload]),
  );
}

export function templateReviewChanged(error: unknown): boolean {
  return error instanceof ApiError && error.code === "TEMPLATE_REVIEW_CHANGED";
}

export async function instantiateTemplate(
  versionId: string,
  csrf: string,
  payload: TemplateInstantiation,
  key: string,
): Promise<CreatedWorkflow> {
  return (
    await mutate<CreatedWorkflow>(
      `/api/v1/templates/${encodeURIComponent(versionId)}/instantiate`,
      csrf,
      payload,
      { key },
    )
  ).value;
}
