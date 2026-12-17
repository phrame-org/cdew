import { useEffect, useState } from "react";
import { useTheme } from "next-themes";

import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

import { useDocumentPreview } from "./api";

/** Authed blob URL for the original document; fetched only when `enabled`,
 * revoked on unmount (the JWT isn't a cookie, so a plain `src` URL can't load it). */
function useDocumentFileUrl(id: number | null, enabled = true): string | null {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!enabled || id == null) return;
    let obj: string | null = null;
    let cancelled = false;
    api
      .get(`/documents/${id}/file/`, { responseType: "blob" })
      .then((r) => {
        if (!cancelled) {
          obj = URL.createObjectURL(r.data as Blob);
          setUrl(obj);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
      if (obj) URL.revokeObjectURL(obj);
    };
  }, [id, enabled]);
  return url;
}

const isNative = (mime: string) => mime === "application/pdf" || mime.startsWith("image/");

/** The original upload, previewed inline: a PDF in the browser's viewer, an image
 * as is, and any other type (DOCX, XLSX, Markdown, text) as the HTML page the
 * backend renders from it. Used by the document page and, when there's no
 * geometry, by the review panel instead of the highlight overlay. */
export function OriginalDocument({
  docId,
  mime,
  className = "h-[70vh]",
}: {
  docId: number;
  mime: string;
  className?: string;
}) {
  const native = isNative(mime);
  const preview = useDocumentPreview(docId, !native);
  // The raw file only when it's shown, or linked to because the preview failed.
  const url = useDocumentFileUrl(docId, native || preview.isError);
  const { resolvedTheme } = useTheme();
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const imageFailed = url != null && failedUrl === url;

  if (!native) {
    if (preview.data) {
      // sandbox="" — no scripts, no same-origin access, no navigation: the
      // page is built from the uploaded file, so it must not run as the app.
      return (
        <iframe
          sandbox=""
          srcDoc={preview.data.html}
          title="Original document"
          // The page's `color-scheme: light dark` follows the frame's scheme,
          // so it matches the app's theme rather than the OS setting.
          style={{ colorScheme: resolvedTheme === "dark" ? "dark" : "light" }}
          className={cn("w-full rounded-md border bg-background", className)}
        />
      );
    }
    if (preview.isPending) return <Skeleton className={cn("w-full", className)} />;
  }
  if (!url) return <Skeleton className={cn("w-full", className)} />;
  if (mime === "application/pdf") {
    return <iframe src={url} title="Original document" className={cn("w-full rounded-md border", className)} />;
  }
  if (mime.startsWith("image/") && !imageFailed) {
    return (
      <img
        src={url}
        alt="Original document"
        onError={() => setFailedUrl(url)} // e.g. HEIC outside Safari
        className={cn("w-full rounded-md border object-contain", className)}
      />
    );
  }
  return (
    <div className="rounded-md border p-6 text-center text-sm text-muted-foreground">
      {imageFailed ? "This browser can’t display" : "No inline preview for"} {mime || "this file type"}.{" "}
      <a href={url} target="_blank" rel="noreferrer" className="text-primary hover:underline">
        Open in a new tab
      </a>
      , or read its parsed text.
    </div>
  );
}
