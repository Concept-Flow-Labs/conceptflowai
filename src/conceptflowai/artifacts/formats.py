"""Supported immutable upload formats; MIME/profile pairs are server-owned."""

CSV_MEDIA_TYPE = "text/csv"
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_UPLOAD_PROFILE = "csv-upload-v1"
XLSX_UPLOAD_PROFILE = "xlsx-upload-v1"
UPLOAD_PROFILES = {
    CSV_MEDIA_TYPE: CSV_UPLOAD_PROFILE,
    XLSX_MEDIA_TYPE: XLSX_UPLOAD_PROFILE,
}
