import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { AlertCircle, FileText } from "lucide-react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Spinner } from "@/components/ui/spinner";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useTranslation } from "@/i18n";

const IMAGE_MIME_BY_EXTENSION: Record<string, string> = {
  avif: "image/avif",
  bmp: "image/bmp",
  gif: "image/gif",
  ico: "image/x-icon",
  jpeg: "image/jpeg",
  jpg: "image/jpeg",
  png: "image/png",
  svg: "image/svg+xml",
  webp: "image/webp",
};

export interface FileContentViewerProps {
  path: string;
  content: string;
  imageUrl?: string;
  loading?: boolean;
  error?: string;
  truncated?: boolean;
  viewMode?: "preview" | "source";
}

export function isMarkdownPath(path: string) {
  return /\.(md|markdown)$/i.test(path);
}

export function isImagePath(path: string) {
  const ext = path.split(".").pop()?.toLowerCase() ?? "";
  return Boolean(ext && Object.prototype.hasOwnProperty.call(IMAGE_MIME_BY_EXTENSION, ext));
}

export function createImageObjectUrl(blob: Blob, path: string): string {
  const ext = path.split(".").pop()?.toLowerCase() ?? "";
  const mime = IMAGE_MIME_BY_EXTENSION[ext];
  const normalized =
    mime && blob.type !== mime ? new Blob([blob], { type: mime }) : blob;
  return URL.createObjectURL(normalized);
}

export function FileContentViewer({
  path,
  content,
  imageUrl,
  loading = false,
  error = "",
  truncated = false,
  viewMode,
}: FileContentViewerProps) {
  const { t } = useTranslation();
  const canPreviewMarkdown = isMarkdownPath(path);
  const canPreviewImage = isImagePath(path);

  if (loading) {
    return (
      <div
        role="status"
        className="grid min-h-56 place-items-center text-sm text-muted-foreground"
      >
        <div className="flex items-center gap-2">
          <Spinner aria-hidden="true" className="size-4 motion-reduce:animate-none" />
          {t("Loading file content…")}
        </div>
      </div>
    );
  }

  if (error) {
    const errorDetail = error.trim();
    const showDescription = Boolean(
      errorDetail && errorDetail !== t("Unable to preview file"),
    );
    return (
      <div className="p-4">
        <Alert variant="destructive">
          <AlertCircle />
          <AlertTitle>{t("Unable to preview file")}</AlertTitle>
          {showDescription && <AlertDescription>{errorDetail}</AlertDescription>}
        </Alert>
      </div>
    );
  }

  if (canPreviewImage && imageUrl) {
    const fileName = path.split("/").pop() || path;
    return (
      <div className="grid min-h-56 flex-1 place-items-center overflow-auto bg-muted/25 p-4">
        <img
          src={imageUrl}
          alt={fileName}
          className="max-h-full max-w-full rounded-md object-contain"
        />
      </div>
    );
  }

  const source = (
    <pre className="min-h-56 overflow-auto bg-muted/25 p-4 font-mono text-xs leading-5 whitespace-pre text-foreground">
      <code>{content}</code>
    </pre>
  );

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {truncated ? (
        <div className="border-b border-warning/25 bg-warning/10 px-4 py-2 text-xs text-warning">
          {t("This preview is truncated.")}
        </div>
      ) : null}

      {canPreviewMarkdown ? (
        viewMode !== undefined ? (
          viewMode === "preview" ? (
            <div className="min-h-0 flex-1 overflow-auto p-5">
              {content ? (
                <article className="chat-markdown max-w-none">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
                </article>
              ) : (
                <EmptyFile />
              )}
            </div>
          ) : (
            <div className="min-h-0 flex-1 overflow-auto">
              {content ? source : <EmptyFile />}
            </div>
          )
        ) : (
          <Tabs defaultValue="preview" className="min-h-0 flex-1">
            <TabsList className="h-10 w-full justify-start gap-5 border-b px-4">
              <TabsTrigger value="preview" className="h-10 border-b-2 border-transparent px-0 data-active:border-primary">
                {t("Rendered")}
              </TabsTrigger>
              <TabsTrigger value="source" className="h-10 border-b-2 border-transparent px-0 data-active:border-primary">
                {t("Source")}
              </TabsTrigger>
            </TabsList>
            <TabsContent value="preview" className="min-h-0 overflow-auto p-5">
              {content ? (
                <article className="chat-markdown max-w-none">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
                </article>
              ) : (
                <EmptyFile />
              )}
            </TabsContent>
            <TabsContent value="source" className="min-h-0 overflow-auto">
              {content ? source : <EmptyFile />}
            </TabsContent>
          </Tabs>
        )
      ) : content ? (
        source
      ) : (
        <EmptyFile />
      )}
    </div>
  );
}

function EmptyFile() {
  const { t } = useTranslation();
  return (
    <div className="grid min-h-56 place-items-center text-sm text-muted-foreground">
      <div className="flex flex-col items-center gap-2">
        <FileText className="size-6 opacity-60" />
        {t("This file is empty")}
      </div>
    </div>
  );
}
