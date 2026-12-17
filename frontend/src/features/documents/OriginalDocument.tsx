import { useEffect, useState } from "react";
import { useTheme } from "next-themes";

import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

import { useDocumentPreview } from "./api";

type FileUrl = { url: string | null; failed: boolean };

/** Authed blob URL for the original document; fetched only when `enabled`,
 * revoked on unmount (the JWT isn't a cookie, so a plain `src` URL can't load it).
 * The result is tagged with its document id, so switching documents never shows
 * the previous one's (revoked) URL. */
function useDocumentFileUrl(id: number | null, enabled = true): FileUrl {
  const [state, setState] = useState<{ id: number; url: string | null; failed: boolean } | null>(null);
  useEffect(() => {
    if (!enabled || id == null) return;
    let obj: string | null = null;
    let cancelled = false;
    api
      .get(`/documents/${id}/file/`, { responseType: "blob" })
      .then((r) => {
        if (!cancelled) {
          obj = URL.createObjectURL(r.data as Blob);
          setState({ id, url: obj, failed: false });
        }
      })
      .catch(() => {
        if (!cancelled) setState({ id, url: null, failed: true });
      });
    return () => {
      cancelled = true;
      if (obj) URL.revokeObjectURL(obj);
    };
  }, [id, enabled]);
  return state && state.id === id ? { url: state.url, failed: state.failed } : { url: null, failed: false };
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
  const file = useDocumentFileUrl(docId, native || preview.isError);
  const url = file.url;
  const { resolvedTheme } = useTheme();
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const imageFailed = url != null && failedUrl === url;

  if (!native) {
    if (preview.data) {
      // sandbox="" — no scripts, no same-origin access, no popups. The page is
      // built from the uploaded file, so it must not run as the app; its own CSP
      // blocks remote loads and its links target a (blocked) new window.
      return (
        <iframe
          sandbox=""
          referrerPolicy="no-referrer"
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
  if (file.failed) {
    return <Notice>The original couldn’t be loaded — read its parsed text instead.</Notice>;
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
  const reason = imageFailed
    ? `This browser can’t display ${mime}.`
    : preview.isError
      ? "This file couldn’t be previewed."
      : `No inline preview for ${mime || "this file type"}.`;
  return (
    <Notice>
      {reason}{" "}
      <a href={url} target="_blank" rel="noreferrer" className="text-primary hover:underline">
        Open in a new tab
      </a>
      , or read its parsed text.
    </Notice>
  );
}

function Notice({ children }: { children: React.ReactNode }) {
  return <div className="rounded-md border p-6 text-center text-sm text-muted-foreground">{children}</div>;
}
