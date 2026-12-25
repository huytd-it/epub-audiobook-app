import React, { useCallback, useEffect, useRef, useState } from "react";
import { Download, ImageOff, RefreshCw } from "lucide-react";
import { postJson } from "@/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { cn } from "@/lib/utils";

/** Endpoint ảnh thumbnail của một patch (server render overlay + cache PNG). */
export function patchThumbnailUrl(bookId: number | string, patchId: number | string, v?: number) {
  const base = `/books/${bookId}/patches/${patchId}/overlay-image`;
  return v != null ? `${base}?v=${v}` : base;
}

type ThumbState = "idle" | "loading" | "ready" | "missing";

/**
 * Ảnh thumbnail nhỏ trong bảng Patches. Click mở lightbox xem lớn;
 * ảnh lỗi 404 (chưa có nền) hiện placeholder thay vì icon vỡ.
 *
 * Bọc trong <button> để click không đổi lựa chọn dòng ở PatchesPanel
 * (hàm isInteractive sẵn có bỏ qua button/a/input).
 */
export function PatchThumbnail({
  bookId,
  patchId,
  label,
  hasPatchImage,
  thumbnailReady,
  version,
  className,
  onPreview,
}: {
  bookId: number | string;
  patchId: number | string;
  label: string;
  /** Patch có ảnh nền riêng từng tập (khác ảnh chung của sách). */
  hasPatchImage?: boolean;
  /** Pipeline đã render thumbnail xong. */
  thumbnailReady?: boolean;
  /** Tăng sau khi regenerate để ép trình duyệt tải lại ảnh mới. */
  version?: number;
  className?: string;
  onPreview?: () => void;
}) {
  const [state, setState] = useState<ThumbState>("idle");
  const url = patchThumbnailUrl(bookId, patchId, version);
  const sourceLabel = hasPatchImage
    ? "Ảnh nền riêng của tập này"
    : "Ảnh nền chung của sách";

  return (
    <button
      type="button"
      onClick={onPreview}
      title={`Xem thumbnail — ${label} · ${sourceLabel}`}
      aria-label={`Xem thumbnail của ${label}`}
      className={cn(
        "group/thumb relative block h-[54px] w-24 shrink-0 overflow-hidden rounded border border-border bg-muted/40",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        className
      )}
    >
      {state !== "missing" && (
        <img
          src={url}
          alt=""
          loading="lazy"
          decoding="async"
          className="h-full w-full object-cover transition-transform group-hover/thumb:scale-[1.03]"
          onLoad={() => setState("ready")}
          onError={() => setState("missing")}
        />
      )}
      {state === "missing" && (
        <span className="flex h-full w-full flex-col items-center justify-center gap-1 px-1 text-center text-[9px] leading-tight text-muted-foreground">
          <ImageOff className="h-3.5 w-3.5" />
          Chưa có thumbnail
        </span>
      )}
      {hasPatchImage && (
        <span
          className="absolute right-0.5 top-0.5 rounded-sm bg-emerald-600/90 px-1 text-[8px] font-semibold text-white"
          title="Ảnh nền riêng từng tập"
        >
          Riêng
        </span>
      )}
      {!thumbnailReady && state !== "missing" && (
        <span
          className="absolute bottom-0.5 left-0.5 rounded-sm bg-black/55 px-1 text-[8px] text-white"
          title="Thumbnail chưa được render vào pipeline"
        >
          Chưa render
        </span>
      )}
    </button>
  );
}

/**
 * Lightbox xem thumbnail lớn: ảnh đầy đủ, nguồn nền, tải xuống
 * và tạo lại thumbnail cho riêng patch này.
 */
export function PatchThumbnailDialog({
  bookId,
  patch,
  hasPatchImage,
  open,
  onOpenChange,
  onMessage,
  onRegenerated,
}: {
  bookId: number | string;
  patch?: { id: number; patch_index: number; name: string; image_path?: string | null } | null;
  /** Cờ nguồn nền riêng — payload trang Quản lý Patch không mang image_path. */
  hasPatchImage?: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onMessage: (message: string) => void;
  /** Gọi sau khi regenerate xong để bảng tải lại ảnh (tăng version). */
  onRegenerated?: (patchId: number) => void;
}) {
  const [version, setVersion] = useState(0);
  const [regenerating, setRegenerating] = useState(false);
  const [missing, setMissing] = useState(false);
  const url = patch ? patchThumbnailUrl(bookId, patch.id, version || undefined) : "";

  useEffect(() => {
    setVersion(0);
    setMissing(false);
    setRegenerating(false);
  }, [open, patch?.id]);

  const regenerate = useCallback(async () => {
    if (!patch) return;
    setRegenerating(true);
    try {
      const result = await postJson<{ generated: number[]; failed: Array<{ error: string }> }>(
        `/books/${bookId}/thumbnails/regenerate`,
        { patch_ids: [patch.id] }
      );
      if (result.failed.length > 0) {
        onMessage(result.failed[0].error || "Tạo lại thumbnail thất bại.");
        return;
      }
      setVersion(Date.now());
      setMissing(false);
      onMessage(`Đã tạo lại thumbnail cho patch #${patch.patch_index + 1}.`);
      onRegenerated?.(patch.id);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : String(error));
    } finally {
      setRegenerating(false);
    }
  }, [bookId, patch, onMessage, onRegenerated]);

  const label = patch ? patch.name || `Patch ${patch.patch_index + 1}` : "";

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[calc(100%-2rem)] max-w-3xl">
        <DialogHeader>
          <DialogTitle>
            Thumbnail · {patch ? `#${patch.patch_index + 1}` : ""} {label}
          </DialogTitle>
          <DialogDescription>
            {hasPatchImage ?? Boolean(patch?.image_path)
              ? "Ảnh nền riêng của tập này — thumbnail không lặp với các tập khác."
              : "Đang dùng ảnh nền chung của sách cho mọi tập."}
          </DialogDescription>
        </DialogHeader>

        {missing ? (
          <div className="flex aspect-video w-full flex-col items-center justify-center gap-2 rounded-md border border-dashed border-border bg-muted/30 text-sm text-muted-foreground">
            <ImageOff className="h-8 w-8" />
            Chưa có thumbnail — đặt ảnh nền cho tập này hoặc cho cả sách trước.
          </div>
        ) : (
          patch && (
            <img
              src={url}
              alt={`Thumbnail ${label}`}
              className="max-h-[60vh] w-full rounded-md border border-border object-contain"
              onError={() => setMissing(true)}
            />
          )
        )}

        <DialogFooter className="gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={regenerating || !patch}
            onClick={() => void regenerate()}
          >
            <RefreshCw className={cn("h-3.5 w-3.5", regenerating && "animate-spin")} />
            {regenerating ? "Đang tạo lại..." : "Tạo lại thumbnail"}
          </Button>
          <Button variant="outline" size="sm" asChild disabled={!patch || missing}>
            <a href={url} download={`thumbnail_patch_${patch?.patch_index != null ? patch.patch_index + 1 : ""}.png`}>
              <Download className="h-3.5 w-3.5" /> Tải xuống
            </a>
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Hook nhỏ giữ version theo patch để bảng ép tải lại ảnh sau regenerate. */
export function useThumbnailVersions() {
  const [versions, setVersions] = useState<Record<number, number>>({});
  const bump = useCallback((patchId: number) => {
    setVersions((prev) => ({ ...prev, [patchId]: Date.now() }));
  }, []);
  return { versions, bump };
}

/** Giữ tham chiếu ổn định cho callback regenerate truyền xuống dialog. */
export function useStableRegenerated(onRegenerated?: (patchId: number) => void) {
  const ref = useRef(onRegenerated);
  ref.current = onRegenerated;
  return useCallback((patchId: number) => ref.current?.(patchId), []);
}
