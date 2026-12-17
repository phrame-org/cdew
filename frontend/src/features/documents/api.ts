import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { KEYS } from "@/lib/keys";

export interface SourceDocument {
  id: number;
  patient_ref: string;
  person_id: number | null; // set when an admin picked a directory patient (#31 Part B)
  patient_name: string;
  origin: string;
  original_filename: string;
  mime: string;
  sha256: string;
  byte_size: number;
  status: string;
  created_at: string;
  has_text: boolean;
  classification: { outcome: string; routed_types: string[]; reason: string } | null;
  category: string;
  verified: boolean;
  verified_at: string | null;
  deduplicated?: boolean;
  job_id?: number | null;
  /** Latest pipeline job (live). `stalled`: in flight but untouched for PIPELINE_STALE_MINUTES. */
  job?: { status: string; stage: string; stalled?: boolean } | null;
}

/** Is the document's pipeline job actively running? (A stalled job isn't.) */
export function isDocProcessing(d: SourceDocument): boolean {
  return (d.job?.status === "queued" || d.job?.status === "running") && !d.job?.stalled;
}

/** Can a reviewer retry the pipeline? Its latest job failed or stalled. */
export function canRetryDoc(d: SourceDocument): boolean {
  return !d.verified && (d.job?.status === "failed" || Boolean(d.job?.stalled));
}

export interface DocumentText {
  document: number;
  parser: string;
  version: string;
  content: string;
  char_len: number;
  pages: { index: number; char_start: number; char_end: number; char_len: number }[];
}

export interface ExtractionRecord {
  id: number;
  document: number;
  extractor_key: string;
  object_type: string; // catalog object type (#96); "" for legacy-extractor facts
  domain: string;
  payload: Record<string, unknown>;
  provenance: {
    // Code-point offsets into the parsed text (Python indexes) — convert with
    // lib/offsets.ts before slicing a JS string.
    char_start: number;
    char_end: number;
    snippet: string;
    bbox: { page: number; rects: number[][] } | null; // normalized 0..1, #68
    extractor: { key: string; version_id: number };
  };
  confidence: number;
  status: string;
}

export interface Geometry {
  // unavailable: no engine applies (e.g. plain text) — the document is shown without highlights
  status: "pending" | "ready" | "failed" | "unavailable";
  engine: string; // pdf_text | tesseract | docai
  pages: { page: number; width: number; height: number; has_image: boolean }[];
  errors: { code: string }[];
}

interface Paginated<T> {
  count: number;
  results: T[];
}

export const DOCUMENTS_PAGE_SIZE = 50; // DRF PAGE_SIZE (settings/base.py)

export function useDocuments(patientRef?: string, status?: string, page?: number) {
  return useQuery({
    queryKey: [...KEYS.documents(patientRef, status), page ?? 1],
    queryFn: async () => {
      const params: Record<string, string> = {};
      if (patientRef) params.patient_ref = patientRef;
      if (status) params.status = status;
      if (page && page > 1) params.page = String(page);
      return (await api.get<Paginated<SourceDocument>>("/documents/", { params })).data;
    },
    // Poll while any document on the page is still being processed.
    refetchInterval: (q: { state: { data?: Paginated<SourceDocument> } }) =>
      (q.state.data?.results ?? []).some(isDocProcessing) ? 1500 : false,
  });
}

export function useDocument(id: number | null) {
  return useQuery({
    queryKey: id ? ["documents", id, "detail"] : ["documents", "none", "detail"],
    enabled: id != null,
    queryFn: async () => (await api.get<SourceDocument>(`/documents/${id}/`)).data,
  });
}

export function useDocumentText(id: number | null) {
  return useQuery({
    queryKey: id ? KEYS.documentText(id) : ["documents", "none", "text"],
    enabled: id != null,
    queryFn: async () => (await api.get<DocumentText>(`/documents/${id}/text/`)).data,
  });
}

/** A type the browser shows itself (PDF, images); others get the HTML preview. */
export const isNative = (mime: string) => mime === "application/pdf" || mime.startsWith("image/");

/** The original as an HTML page, for types the browser can't show itself
 * (DOCX, XLSX, Markdown, text — backend documents/preview.py). */
export function useDocumentPreview(id: number | null, enabled = true) {
  return useQuery({
    queryKey: id ? KEYS.documentPreview(id) : ["documents", "none", "preview"],
    enabled: enabled && id != null,
    staleTime: Infinity, // the original never changes
    retry: false,
    queryFn: async () => (await api.get<{ mime: string; html: string }>(`/documents/${id}/preview/`)).data,
  });
}

export function useDocumentExtractions(id: number | null) {
  return useQuery({
    queryKey: id ? ["documents", id, "extractions"] : ["documents", "none", "extractions"],
    enabled: id != null,
    queryFn: async () => (await api.get<ExtractionRecord[]>(`/documents/${id}/extractions/`)).data,
  });
}

/** Geometry status for the review overlay (#69/#70). Polls while pending. Only
 * fetched when `enabled` (the reviewer switched to the document-image view). */
export function useGeometry(id: number | null, enabled: boolean) {
  return useQuery({
    queryKey: ["documents", id, "geometry"],
    enabled: enabled && id != null,
    queryFn: async () => (await api.get<Geometry>(`/documents/${id}/geometry/`)).data,
    refetchInterval: (q: { state: { data?: Geometry } }) => (q.state.data?.status === "pending" ? 1500 : false),
  });
}

/** Trigger on-demand geometry compute; seeds the poll query with the result. */
export function useTriggerGeometry(id: number | null) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => (await api.post<Geometry>(`/documents/${id}/geometry/`)).data,
    onSuccess: (d) => qc.setQueryData(["documents", id, "geometry"], d),
  });
}

export function useUploadDocument() {
  const qc = useQueryClient();
  return useMutation({
    /** Either a free-text `patientRef` or a directory `personId` (admins). */
    mutationFn: async ({ file, patientRef, personId }: { file: File; patientRef?: string; personId?: number }) => {
      const form = new FormData();
      form.append("file", file);
      if (personId != null) form.append("person_id", String(personId));
      else form.append("patient_ref", patientRef ?? "");
      return (
        await api.post<SourceDocument>("/documents/", form, {
          headers: { "Content-Type": "multipart/form-data" },
        })
      ).data;
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["documents"] }),
  });
}

/** "Classify now" (reviewer): classify a parsed document waiting in
 * needs_classification and run the extractors it routes to. Returns the job. */
export function useClassifyDocument() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: number) => (await api.post<{ id: number; status: string }>(`/documents/${id}/classify/`)).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["documents"] });
      qc.invalidateQueries({ queryKey: ["jobs"] });
    },
  });
}

/** Retry (reviewer): run the whole pipeline again after a failed or stalled job. */
export function useRetryDocument() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: number) => (await api.post<{ id: number; status: string }>(`/documents/${id}/retry/`)).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["documents"] });
      qc.invalidateQueries({ queryKey: ["jobs"] });
    },
  });
}

/** Delete a document (reviewer-gated). Cascades text/classification/extractions. */
export function useDeleteDocument() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (id: number) => {
      await api.delete(`/documents/${id}/`);
      return id;
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["documents"] }),
  });
}
