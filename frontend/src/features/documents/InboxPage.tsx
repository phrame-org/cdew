import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  ChevronLeft,
  ChevronRight,
  Eye,
  FileText,
  Loader2,
  RotateCcw,
  Trash2,
  UploadCloud,
  UserRound,
  Wand2,
} from "lucide-react";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button, buttonVariants } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { useMe } from "@/features/auth/api";
import {
  type DirectoryPatient,
  type DirectoryStatus,
  directoryErrorDetail,
  useAssignPatient,
  usePatientDirectory,
} from "@/features/patients/api";
import { PatientPicker } from "@/features/patients/PatientPicker";
import { useJob } from "@/features/pipeline/api";
import { cn } from "@/lib/utils";
import {
  canRetryDoc,
  DOCUMENTS_PAGE_SIZE,
  isDocProcessing,
  type SourceDocument,
  useClassifyDocument,
  useDeleteDocument,
  useDocuments,
  useRetryDocument,
  useUploadDocument,
} from "./api";
import { classificationText, iconTint, statusPill, timeAgo } from "./status";

/** Live pipeline-stage label while a job is running (design §4 stages). */
const STAGE_LABELS: Record<string, string> = {
  ingest: "Ingesting…",
  parse: "Parsing…",
  classify: "Classifying…",
  extract: "Extracting…",
  done: "Finishing…",
};

const TABS = [
  { value: "all", label: "All Documents" },
  { value: "needs_classification", label: "Needs Classification" },
  { value: "classified", label: "Ready for Review" },
  { value: "parse_failed", label: "Parse Failed" },
];

function buildPages(cur: number, total: number): (number | "…")[] {
  if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1);
  const pages: (number | "…")[] = [1];
  const l = Math.max(2, cur - 1);
  const r = Math.min(total - 1, cur + 1);
  if (l > 2) pages.push("…");
  for (let i = l; i <= r; i++) pages.push(i);
  if (r < total - 1) pages.push("…");
  pages.push(total);
  return pages;
}

/** Drop-zone hero: drag-and-drop or pick a file, tagged with a patient — picked
 * from the directory (admins signed in via promop, #31 Part B) or a free-text ref. */
function UploadHero({
  patientRef,
  setPatientRef,
  directory,
}: {
  patientRef: string;
  setPatientRef: (v: string) => void;
  directory: DirectoryStatus | undefined;
}) {
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<number | null>(null);
  const [dragging, setDragging] = useState(false);
  const [patient, setPatient] = useState<DirectoryPatient | null>(null);
  const [manual, setManual] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const upload = useUploadDocument();
  const job = useJob(jobId);
  const jobStatus = job.data?.status;
  const canPick = Boolean(directory?.host && directory.connected);
  const picking = canPick && !manual;
  // A document always belongs to a patient: no upload until one is chosen.
  const hasPatient = picking ? patient !== null : patientRef.trim() !== "";
  const needPatient = picking ? "Pick a patient first" : "Enter a patient ref first";

  useEffect(() => {
    if (jobStatus === "completed") {
      qc.invalidateQueries({ queryKey: ["documents"] });
      toast.success("Document processed");
    } else if (jobStatus === "failed") {
      qc.invalidateQueries({ queryKey: ["documents"] });
      toast.error("Processing failed");
    }
  }, [jobStatus, qc]);

  const doUpload = (file?: File | null) => {
    if (!file) return;
    if (!hasPatient) {
      toast.error(needPatient);
      return;
    }
    upload.mutate(
      picking ? { file, personId: patient!.person_id } : { file, patientRef: patientRef.trim() },
      {
        onSuccess: (d) => {
          setJobId(d.job_id ?? null);
          if (fileRef.current) fileRef.current.value = "";
          toast.info(d.deduplicated ? "Deduplicated to existing document" : "Uploaded — processing…");
          qc.invalidateQueries({ queryKey: ["documents"] });
        },
        onError: (err) => toast.error(directoryErrorDetail(err) ?? "Upload failed"),
      },
    );
  };

  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(hasPatient); // no drop highlight until a patient is chosen
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        doUpload(e.dataTransfer.files?.[0]);
      }}
      className={cn(
        "rounded-xl border-2 border-dashed p-8 text-center transition-colors",
        dragging ? "border-primary bg-primary/5" : "border-border bg-muted/30",
      )}
    >
      <input
        ref={fileRef}
        type="file"
        className="hidden"
        onChange={(e) => doUpload(e.target.files?.[0])}
      />
      <div className="mx-auto flex size-14 items-center justify-center rounded-2xl bg-primary text-primary-foreground">
        {upload.isPending ? <Loader2 className="size-7 animate-spin" /> : <UploadCloud className="size-7" />}
      </div>
      <h2 className="mt-4 text-lg font-semibold">Upload Source Documents</h2>
      <p className="mx-auto mt-1 max-w-md text-sm text-muted-foreground">
        Drag and drop patient charts, lab results, imaging reports, or office visit notes here. Supports PDF, HL7,
        and DICOM formats.
      </p>

      <div className="mt-5 flex flex-wrap items-center justify-center gap-3">
        <Button
          onClick={() => fileRef.current?.click()}
          disabled={upload.isPending || !hasPatient}
          title={hasPatient ? undefined : needPatient}
        >
          {upload.isPending ? "Uploading…" : "Select File"}
        </Button>
      </div>
      {!hasPatient && <p className="mt-2 text-xs text-muted-foreground">{needPatient}, then select or drop a file.</p>}

      {picking ? (
        <div className="mx-auto mt-4 flex max-w-lg items-center justify-center gap-2">
          <span className="shrink-0 text-xs text-muted-foreground">Patient</span>
          <PatientPicker value={patient} onChange={setPatient} className="flex-1" />
          <button
            type="button"
            className="shrink-0 text-xs text-muted-foreground underline-offset-2 hover:underline"
            onClick={() => setManual(true)}
          >
            Enter a ref
          </button>
        </div>
      ) : (
        <div className="mx-auto mt-4 flex max-w-md items-center justify-center gap-2">
          <span className="text-xs text-muted-foreground">Patient ref</span>
          <Input
            className="h-8 w-40 bg-background"
            value={patientRef}
            onChange={(e) => setPatientRef(e.target.value)}
            placeholder="PT-001"
          />
          {canPick && (
            <button
              type="button"
              className="text-xs text-muted-foreground underline-offset-2 hover:underline"
              onClick={() => setManual(false)}
            >
              Search patients
            </button>
          )}
        </div>
      )}
      {directory?.host && !directory.connected && (
        <p className="mt-2 text-xs text-muted-foreground">
          Sign in again with {directory.host} to pick patients from its directory.
        </p>
      )}
    </div>
  );
}

/** Assign an inbox document to a directory patient (admins, #31 Part B). */
function AssignPatientDialog({ doc, onClose }: { doc: SourceDocument | null; onClose: () => void }) {
  const [patient, setPatient] = useState<DirectoryPatient | null>(null);
  const assign = useAssignPatient();

  const close = () => {
    setPatient(null);
    onClose();
  };
  const confirm = () => {
    if (!doc || !patient) return;
    assign.mutate(
      { documentId: doc.id, personId: patient.person_id },
      {
        onSuccess: () => {
          toast.success("Patient assigned");
          close();
        },
        onError: (err) => toast.error(directoryErrorDetail(err) ?? "Assign failed"),
      },
    );
  };

  return (
    <Dialog open={doc !== null} onOpenChange={(open) => !open && close()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Assign patient</DialogTitle>
          <DialogDescription>
            Link “{doc?.original_filename || (doc ? `doc#${doc.id}` : "")}” to a patient. Currently{" "}
            <span className="font-mono">{doc?.patient_ref}</span>.
          </DialogDescription>
        </DialogHeader>
        <PatientPicker value={patient} onChange={setPatient} autoFocus inlineResults />
        <DialogFooter>
          <Button variant="outline" onClick={close}>
            Cancel
          </Button>
          <Button disabled={!patient || assign.isPending} onClick={confirm}>
            {assign.isPending ? "Assigning…" : "Assign"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Inbox (design §3): upload a document, browse recent activity, open one to review. */
export function InboxPage() {
  const navigate = useNavigate();
  const [patientRef, setPatientRef] = useState(""); // no default: every upload names its real patient
  const [tab, setTab] = useState("all");
  const [page, setPage] = useState(1);
  const [toDelete, setToDelete] = useState<SourceDocument | null>(null);
  const [toAssign, setToAssign] = useState<SourceDocument | null>(null);

  const docs = useDocuments(undefined, tab === "all" ? undefined : tab, page);
  const del = useDeleteDocument();
  const classify = useClassifyDocument();
  const retry = useRetryDocument();
  const me = useMe();
  const roles = me.data?.roles ?? [];
  const canDelete = roles.some((r) => r === "reviewer" || r === "admin");
  const isAdmin = roles.includes("admin");
  const directory = usePatientDirectory(isAdmin);
  const canAssign = Boolean(directory.data?.host && directory.data.connected);

  const rows = docs.data?.results ?? [];
  const count = docs.data?.count ?? 0;
  const totalPages = Math.max(1, Math.ceil(count / DOCUMENTS_PAGE_SIZE));
  const first = count === 0 ? 0 : (page - 1) * DOCUMENTS_PAGE_SIZE + 1;
  const last = (page - 1) * DOCUMENTS_PAGE_SIZE + rows.length;

  const confirmDelete = () => {
    if (!toDelete) return;
    del.mutate(toDelete.id, {
      onSuccess: () => toast.success("Document deleted"),
      onError: (err) => {
        const s = (err as { response?: { status?: number } }).response?.status;
        toast.error(s === 403 ? "You need the reviewer role to delete" : "Delete failed");
      },
    });
    setToDelete(null);
  };

  return (
    <section className="space-y-8">
      <UploadHero patientRef={patientRef} setPatientRef={setPatientRef} directory={directory.data} />

      {/* Recent activity */}
      <div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-lg font-semibold tracking-tight">Recent Activity</h2>
          <div className="inline-flex items-center gap-1 rounded-lg bg-muted p-1 text-sm">
            {TABS.map((t) => (
              <button
                key={t.value}
                onClick={() => {
                  setTab(t.value);
                  setPage(1);
                }}
                className={cn(
                  "rounded-md px-3 py-1.5 font-medium transition-colors",
                  tab === t.value
                    ? "bg-primary text-primary-foreground shadow-sm"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>

        {/* column headers */}
        <div className="mt-4 grid grid-cols-[1fr_8rem_10rem_1fr_22rem] gap-3 border-b px-4 pb-2 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
          <span>Document Name &amp; ID</span>
          <span>Date Added</span>
          <span>Status</span>
          <span>Classification</span>
          <span className="text-right">Action</span>
        </div>

        <div className="mt-3 space-y-3">
          {docs.isPending &&
            Array.from({ length: 4 }).map((_, i) => (
              <div key={i} className="flex items-center gap-3 rounded-lg border bg-card p-3">
                <Skeleton className="size-10 rounded-lg" />
                <Skeleton className="h-4 w-56" />
              </div>
            ))}

          {!docs.isPending &&
            rows.map((d) => {
              const pill = statusPill(d);
              return (
                <div
                  key={d.id}
                  className="grid cursor-pointer grid-cols-[1fr_8rem_10rem_1fr_22rem] items-center gap-3 rounded-lg border bg-card px-4 py-3 transition-colors hover:border-primary/40 hover:bg-accent/40"
                  onClick={() => navigate(`/inbox/${d.id}`)}
                >
                  <div className="flex min-w-0 items-center gap-3">
                    <div className={cn("flex size-10 shrink-0 items-center justify-center rounded-lg", iconTint(d))}>
                      <FileText className="size-5" />
                    </div>
                    <div className="min-w-0">
                      <div className="truncate text-sm font-semibold">{d.original_filename || `doc#${d.id}`}</div>
                      <div className="truncate text-xs text-muted-foreground">
                        {d.patient_name && <span className="font-medium text-foreground/80">{d.patient_name} · </span>}
                        <span className="font-mono">{d.patient_ref}</span>
                      </div>
                    </div>
                  </div>
                  <div className="text-sm text-muted-foreground">{timeAgo(d.created_at)}</div>
                  <div>
                    {isDocProcessing(d) ? (
                      <span className="inline-flex items-center gap-1.5 rounded-md bg-blue-600 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-white">
                        <Loader2 className="size-3 animate-spin" />
                        {STAGE_LABELS[d.job?.stage ?? ""] ?? "Processing…"}
                      </span>
                    ) : canRetryDoc(d) && d.status === "received" ? (
                      <span
                        className="inline-flex items-center rounded-md bg-destructive/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-destructive"
                        title={d.job?.stalled ? "Processing stopped without finishing — Retry" : "Processing failed — Retry"}
                      >
                        {d.job?.stalled ? "Stalled" : "Failed"}
                      </span>
                    ) : (
                      <span
                        className={cn(
                          "inline-flex items-center rounded-md px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide",
                          pill.className,
                        )}
                      >
                        {pill.label}
                      </span>
                    )}
                  </div>
                  <div className="truncate text-sm text-muted-foreground">{classificationText(d)}</div>
                  <div className="flex justify-end gap-1.5" onClick={(e) => e.stopPropagation()}>
                    <Button
                      variant="outline"
                      size="sm"
                      className="h-8"
                      onClick={() => navigate(`/inbox/${d.id}`)}
                    >
                      <Eye className="size-4" /> View
                    </Button>
                    {canDelete && d.status === "needs_classification" && d.has_text && (
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-8 text-muted-foreground"
                        title="Classify this document and run the extractors it routes to"
                        disabled={isDocProcessing(d) || classify.isPending}
                        onClick={() =>
                          classify.mutate(d.id, {
                            onSuccess: () => toast.info("Classifying…"),
                            onError: (err) => toast.error(directoryErrorDetail(err) ?? "Could not classify"),
                          })
                        }
                      >
                        <Wand2 className="size-4" /> Classify
                      </Button>
                    )}
                    {canDelete && canRetryDoc(d) && (
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-8 text-muted-foreground"
                        title="Run the pipeline again: parse, classify and extract"
                        disabled={retry.isPending}
                        onClick={() =>
                          retry.mutate(d.id, {
                            onSuccess: () => toast.info("Retrying…"),
                            onError: (err) => toast.error(directoryErrorDetail(err) ?? "Could not retry"),
                          })
                        }
                      >
                        <RotateCcw className="size-4" /> Retry
                      </Button>
                    )}
                    {canAssign && !d.verified && (
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-8 text-muted-foreground"
                        title="Assign to a patient"
                        onClick={() => setToAssign(d)}
                      >
                        <UserRound className="size-4" /> Patient
                      </Button>
                    )}
                    {canDelete && (
                      <Button
                        variant="ghost"
                        size="sm"
                        className="h-8 text-muted-foreground hover:text-destructive"
                        disabled={del.isPending}
                        onClick={() => setToDelete(d)}
                      >
                        <Trash2 className="size-4" /> Delete
                      </Button>
                    )}
                  </div>
                </div>
              );
            })}

          {!docs.isPending && rows.length === 0 && (
            <div className="rounded-lg border border-dashed py-12 text-center text-sm text-muted-foreground">
              No documents in this queue yet.
            </div>
          )}
        </div>

        {/* pagination */}
        {count > 0 && (
          <div className="mt-6 flex flex-wrap items-center justify-between gap-3 border-t pt-4 text-sm">
            <span className="text-muted-foreground">
              Showing {first}–{last} of {count} document{count === 1 ? "" : "s"}
            </span>
            <div className="flex items-center gap-1">
              <Button
                variant="outline"
                size="icon"
                className="size-8"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                aria-label="Previous page"
              >
                <ChevronLeft className="size-4" />
              </Button>
              {buildPages(page, totalPages).map((p, i) =>
                p === "…" ? (
                  <span key={`e${i}`} className="px-2 text-muted-foreground">
                    …
                  </span>
                ) : (
                  <Button
                    key={p}
                    variant={p === page ? "default" : "outline"}
                    size="icon"
                    className="size-8"
                    onClick={() => setPage(p)}
                  >
                    {p}
                  </Button>
                ),
              )}
              <Button
                variant="outline"
                size="icon"
                className="size-8"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                aria-label="Next page"
              >
                <ChevronRight className="size-4" />
              </Button>
            </div>
          </div>
        )}
      </div>

      <AssignPatientDialog doc={toAssign} onClose={() => setToAssign(null)} />

      <AlertDialog open={toDelete !== null} onOpenChange={(open) => !open && setToDelete(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete document?</AlertDialogTitle>
            <AlertDialogDescription>
              This permanently removes “{toDelete?.original_filename || (toDelete ? `doc#${toDelete.id}` : "")}” and all
              of its extractions. This can’t be undone.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction className={buttonVariants({ variant: "destructive" })} onClick={confirmDelete}>
              Delete
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
