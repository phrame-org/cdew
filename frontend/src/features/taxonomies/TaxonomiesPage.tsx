import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { Plus, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import {
  type PromptVersion,
  useDocumentTypes,
  usePromptActions,
  usePromptDefinitions,
  usePromptVersions,
} from "@/features/prompts/api";
import { TestSetPanel } from "@/features/prompts/TestSetPanel";
import { VersionToolbar } from "@/features/prompts/VersionToolbar";
import { humanize } from "@/lib/utils";

interface TaxRow {
  type: string;
  prompt: string;
  threshold: number;
  promop_doc_type: string; // promop's PatientDocument.doc_type (P3, #97); "" = none
  // Exclusive rank, 0 = not exclusive. Routed → only the routed types of the
  // highest rank stay (classify.apply_taxonomy); `true` in a taxonomy is rank 1.
  exclusive: number;
}

const EMPTY_ROW: TaxRow = { type: "", prompt: "", threshold: 0.5, promop_doc_type: "", exclusive: 0 };

const exclusiveRank = (v: unknown): number =>
  v === true ? 1 : typeof v === "number" && Number.isInteger(v) && v > 0 ? v : 0;
const NONE = "__none__"; // Select can't hold "" as a value

// `prompt` is the canonical per-type field; older versions used `description`.
function toRows(taxonomy: unknown[]): TaxRow[] {
  return (
    taxonomy as {
      type?: string;
      prompt?: string;
      description?: string;
      threshold?: number;
      promop_doc_type?: string;
      exclusive?: boolean | number;
    }[]
  ).map((t) => ({
    type: t.type ?? "",
    prompt: t.prompt ?? t.description ?? "",
    threshold: typeof t.threshold === "number" ? t.threshold : 0.5,
    promop_doc_type: t.promop_doc_type ?? "",
    exclusive: exclusiveRank(t.exclusive),
  }));
}

/** Rows as saved: an unset promop document type and a zero `exclusive` rank are left out. */
const toTaxonomy = (rows: TaxRow[]) =>
  rows.map(({ promop_doc_type, exclusive, ...r }) => ({
    ...r,
    ...(promop_doc_type ? { promop_doc_type } : {}),
    ...(exclusive ? { exclusive } : {}),
  }));

/** Taxonomies (design §8): the classifier's prompt + the list of document types
 * it scores. Each row is a type with the description that guides classification
 * and the confidence threshold to route it. */
export function TaxonomiesPage() {
  const defs = usePromptDefinitions();
  const classifiers = useMemo(() => defs.data?.filter((d) => d.kind === "classifier") ?? [], [defs.data]);
  const [defId, setDefId] = useState<number | null>(null);

  useEffect(() => {
    if (defId == null && classifiers.length) setDefId(classifiers[0].id);
  }, [classifiers, defId]);

  const def = classifiers.find((d) => d.id === defId) ?? null;
  const versions = usePromptVersions(defId);
  const actions = usePromptActions(defId);
  const docTypes = useDocumentTypes();

  const [selVersion, setSelVersion] = useState<PromptVersion | null>(null);
  const [prompt, setPrompt] = useState("");
  const [model, setModel] = useState("");
  const [rows, setRows] = useState<TaxRow[]>([]);

  useEffect(() => {
    if (!versions.data?.length) return;
    if (selVersion && versions.data.some((v) => v.id === selVersion.id)) return;
    const active = versions.data.find((v) => v.id === def?.active_version?.id);
    setSelVersion(active ?? versions.data[versions.data.length - 1]);
  }, [versions.data, def?.active_version?.id, selVersion]);

  useEffect(() => {
    if (!selVersion) return;
    setPrompt(selVersion.prompt_text);
    setModel(selVersion.model);
    setRows(toRows(selVersion.taxonomy));
  }, [selVersion]);

  const isDraft = selVersion?.status === "draft";
  const setRow = (i: number, patch: Partial<TaxRow>) =>
    setRows((rs) => rs.map((r, idx) => (idx === i ? { ...r, ...patch } : r)));

  const onSave = () => {
    if (!selVersion) return;
    actions.saveDraft.mutate(
      { id: selVersion.id, prompt_text: prompt, model, taxonomy: toTaxonomy(rows) },
      { onSuccess: (v) => { setSelVersion(v); toast.success("Draft saved"); } },
    );
  };

  if (!classifiers.length) {
    return <p className="text-sm text-muted-foreground">No classifier definition found.</p>;
  }

  return (
    <section className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Taxonomies</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          The document types the classifier scores. Add, edit, or remove types; each type carries a
          per-type <span className="font-medium">prompt</span> that the classifier uses{" "}
          <span className="font-medium">together with</span> the overall Classification prompt below, and
          names the <span className="font-medium">promop document type</span> it corresponds to (CDEW-only types
          use Other). Edit on a draft, then publish a new version.
        </p>
      </div>

      {classifiers.length > 1 && (
        <div className="flex gap-1">
          {classifiers.map((c) => (
            <Button
              key={c.id}
              variant={c.id === defId ? "secondary" : "ghost"}
              size="sm"
              onClick={() => {
                setDefId(c.id);
                setSelVersion(null);
              }}
            >
              {c.key}
            </Button>
          ))}
        </div>
      )}

      {def && (
        <Tabs defaultValue="editor">
          <TabsList>
            <TabsTrigger value="editor">{humanize(def.key)}</TabsTrigger>
            <TabsTrigger value="testset">Test Set</TabsTrigger>
          </TabsList>

          <TabsContent value="editor" className="mt-4">
            <Card>
              <CardContent className="space-y-4">
            <VersionToolbar
              def={def}
              versions={versions.data}
              selVersion={selVersion}
              onSelect={setSelVersion}
              actions={actions}
              onSave={onSave}
              canSave={isDraft}
            />

            {selVersion && (
              <>
                <div className="space-y-1.5">
                  <Label>Classification prompt</Label>
                  <p className="text-xs text-muted-foreground">
                    Applied to every document, combined with each type’s per-type prompt below.
                  </p>
                  <Textarea
                    className="h-24 font-mono text-xs"
                    value={prompt}
                    disabled={!isDraft}
                    onChange={(e) => setPrompt(e.target.value)}
                  />
                </div>

                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <Label>Types</Label>
                    {isDraft && (
                      <Button variant="outline" size="sm" onClick={() => setRows((rs) => [...rs, { ...EMPTY_ROW }])}>
                        <Plus />
                        Type
                      </Button>
                    )}
                  </div>
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Type (slug)</TableHead>
                        <TableHead className="w-44">promop document type</TableHead>
                        <TableHead>Prompt (how to classify it)</TableHead>
                        <TableHead className="w-24">Threshold</TableHead>
                        <TableHead
                          className="w-20 text-center"
                          title="Exclusive rank (blank = not exclusive). When exclusive types are routed, only those of the highest rank stay: a marrow report (1) drops its IHC panel; a records bundle (2) drops even a marrow report inside it"
                        >
                          Exclusive
                        </TableHead>
                        <TableHead className="w-10" />
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {rows.map((r, i) => (
                        <TableRow key={i} className="align-top">
                          <TableCell>
                            <Input
                              className="w-36 font-mono"
                              value={r.type}
                              disabled={!isDraft}
                              onChange={(e) => setRow(i, { type: e.target.value })}
                              placeholder="lab_results"
                            />
                          </TableCell>
                          <TableCell>
                            <Select
                              value={r.promop_doc_type || NONE}
                              onValueChange={(v) => setRow(i, { promop_doc_type: !v || v === NONE ? "" : v })}
                              disabled={!isDraft}
                            >
                              <SelectTrigger className="w-44">
                                <SelectValue>
                                  {r.promop_doc_type
                                    ? (docTypes.data?.find((d) => d.code === r.promop_doc_type)?.label ??
                                      r.promop_doc_type)
                                    : "— none —"}
                                </SelectValue>
                              </SelectTrigger>
                              <SelectContent>
                                <SelectItem value={NONE}>— none —</SelectItem>
                                {(docTypes.data ?? []).map((d) => (
                                  <SelectItem key={d.code} value={d.code}>
                                    {d.label}
                                  </SelectItem>
                                ))}
                              </SelectContent>
                            </Select>
                          </TableCell>
                          <TableCell className="whitespace-normal">
                            <Textarea
                              className="min-h-9"
                              value={r.prompt}
                              disabled={!isDraft}
                              onChange={(e) => setRow(i, { prompt: e.target.value })}
                              placeholder="How to recognise this type…"
                            />
                          </TableCell>
                          <TableCell>
                            <Input
                              type="number"
                              min={0}
                              max={1}
                              step={0.05}
                              className="w-20"
                              value={r.threshold}
                              disabled={!isDraft}
                              onChange={(e) => setRow(i, { threshold: Number(e.target.value) })}
                            />
                          </TableCell>
                          <TableCell className="text-center">
                            <Select
                              value={r.exclusive ? String(r.exclusive) : NONE}
                              onValueChange={(v) => setRow(i, { exclusive: exclusiveRank(Number(v)) })}
                              disabled={!isDraft}
                            >
                              <SelectTrigger className="mx-auto w-16" aria-label={`${r.type || "type"} exclusive rank`}>
                                <SelectValue>{r.exclusive || "—"}</SelectValue>
                              </SelectTrigger>
                              <SelectContent>
                                <SelectItem value={NONE}>—</SelectItem>
                                {[...new Set([1, 2, 3, r.exclusive])]
                                  .filter((n) => n > 0)
                                  .sort((a, b) => a - b)
                                  .map((n) => (
                                    <SelectItem key={n} value={String(n)}>
                                      {n}
                                    </SelectItem>
                                  ))}
                              </SelectContent>
                            </Select>
                          </TableCell>
                          <TableCell>
                            {isDraft && (
                              <Button
                                variant="ghost"
                                size="icon"
                                aria-label="Remove"
                                onClick={() => setRows((rs) => rs.filter((_, idx) => idx !== i))}
                              >
                                <Trash2 className="text-destructive" />
                              </Button>
                            )}
                          </TableCell>
                        </TableRow>
                      ))}
                      {rows.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={6} className="py-6 text-center text-muted-foreground">
                            No types yet.
                          </TableCell>
                        </TableRow>
                      )}
                    </TableBody>
                  </Table>
                </div>

                <div className="space-y-1.5">
                  <Label>Model</Label>
                  <Input
                    className="w-64"
                    value={model}
                    disabled={!isDraft}
                    onChange={(e) => setModel(e.target.value)}
                    placeholder="gemini-2.5-flash"
                  />
                </div>
              </>
            )}
              </CardContent>
            </Card>
          </TabsContent>

          <TabsContent value="testset" className="mt-4">
            {selVersion ? (
              <TestSetPanel def={def} version={selVersion} />
            ) : (
              <p className="text-sm text-muted-foreground">Select a version to run the test set.</p>
            )}
          </TabsContent>
        </Tabs>
      )}
    </section>
  );
}
