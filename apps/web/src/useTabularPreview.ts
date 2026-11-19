import { useQuery } from "@tanstack/react-query";
import { request, type Preview } from "./api";
import {
  isWorkbook,
  validSheetSelection,
  type SheetSelection,
  type WorkbookInspection,
} from "./spreadsheets";
export function useTabularPreview(
  artifactId: string | null,
  ready: boolean,
  selection: SheetSelection,
) {
  const inspection = useQuery({
    queryKey: ["preview", artifactId],
    enabled: !!artifactId && ready,
    queryFn: async () =>
      (
        await request<Preview | WorkbookInspection>(
          `/api/v1/artifacts/${artifactId}/preview`,
        )
      ).value,
  });
  const workbook = isWorkbook(inspection.data) ? inspection.data : undefined;
  const selected = useQuery({
    queryKey: [
      "preview-selected",
      artifactId,
      selection.sheetName,
      selection.headerRow,
    ],
    enabled:
      !!artifactId && ready && !!workbook && validSheetSelection(selection),
    queryFn: async () => {
      const query = new URLSearchParams({
        sheet_name: selection.sheetName,
        header_row: String(selection.headerRow),
      });
      const value = (
        await request<Preview>(
          `/api/v1/artifacts/${artifactId}/preview?${query}`,
        )
      ).value;
      return {
        ...value,
        source_format: "xlsx" as const,
        sheet_name: selection.sheetName,
        header_row: selection.headerRow,
      };
    },
  });
  return {
    workbook,
    data: workbook ? selected.data : (inspection.data as Preview | undefined),
    error: inspection.error || (workbook ? selected.error : null),
    isPending: inspection.isPending || (!!workbook && selected.isPending),
    refetch: () => {
      void inspection.refetch();
      if (workbook) void selected.refetch();
    },
  };
}
