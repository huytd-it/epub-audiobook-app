import React, { useCallback, useEffect, useState, useSyncExternalStore } from "react";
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

type VersionPart = string | number | null | undefined;

/** Ghép các dấu phiên bản thành `?v=`. Trình duyệt giữ ảnh đã giải mã theo URL trong
 * suốt phiên, bất kể Cache-Control, nên ảnh đổi thì URL cũng phải đổi. */
export function versionQuery(...parts: VersionPart[]) {
  const value = parts.filter(Boolean).join("-");
  return value ? `?v=${encodeURIComponent(value)}` : "";
}

/** Endpoint ảnh thumbnail của một patch (server render overlay + cache PNG). */
export function patchThumbnailUrl(bookId: number | string, patchId: number | string, ...version: VersionPart[]) {
  return `/books/${bookId}/patches/${patchId}/overlay-image${versionQuery(...version)}`;
}

let allEpoch = 0;
let latestEpoch = 0;
const patchEpochs = new Map<number, number>();
const epochListeners = new Set<() => void>();
const subscribeEpoch = (listener: () => void) => {
  epochListeners.add(listener);
  return () => { epochListeners.delete(listener); };
};

/** Tải lại thumbnail đang hiện sau khi server vẽ lại: một tập, hoặc tất cả nếu bỏ trống.
 * Giữ ở cấp module để đóng/mở hộp thoại hay đổi trang không quay về ảnh cũ. */
export function refreshThumbnails(patchId?: number) {
  latestEpoch = Date.now();
  if (patchId == null) allEpoch = latestEpoch;
  else patchEpochs.set(patchId, latestEpoch);
  epochListeners.forEach((listener) => listener());
}

/** Lần vẽ lại gần nhất của một tập; bỏ trống thì của bất kỳ tập nào. */
export const useThumbnailEpoch = (patchId?: number) =>
  useSyncExternalStore(subscribeEpoch, () =>
    patchId == null ? latestEpoch : Math.max(allEpoch, patchEpochs.get(patchId) || 0));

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
  contentVersion,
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
  /** Dấu cấu hình thumbnail từ server: đổi nền, chữ, tên hay branding là đổi. */
  contentVersion?: string;
  className?: string;
  onPreview?: () => void;
}) {
  const [state, setState] = useState<ThumbState>("idle");
  const url = patchThumbnailUrl(bookId, patchId, contentVersion, useThumbnailEpoch(Number(patchId)));
  // Ảnh từng lỗi 404 phải được thử lại khi có nền mới.
  useEffect(() => setState("idle"), [url]);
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
}: {
  bookId: number | string;
  patch?: { id: number; patch_index: number; name: string; image_path?: string | null; thumbnail_version?: string } | null;
  /** Cờ nguồn nền riêng — payload trang Quản lý Patch không mang image_path. */
  hasPatchImage?: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onMessage: (message: string) => void;
}) {
  const [regenerating, setRegenerating] = useState(false);
  const [missing, setMissing] = useState(false);
  const epoch = useThumbnailEpoch(patch?.id);
  const url = patch ? patchThumbnailUrl(bookId, patch.id, patch.thumbnail_version, epoch) : "";

  useEffect(() => {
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
      refreshThumbnails(patch.id);
      setMissing(false);
      onMessage(`Đã tạo lại thumbnail cho patch #${patch.patch_index + 1}.`);
    } catch (error) {
      onMessage(error instanceof Error ? error.message : String(error));
    } finally {
      setRegenerating(false);
    }
  }, [bookId, patch, onMessage]);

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
