import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  FileText,
  Film,
  Layers,
  Link2,
  Mic,
  Pencil,
  RotateCcw,
  Settings,
  Trash2,
  UploadCloud,
  Video,
} from "lucide-react";
import { api, Patch, post, postForm, postJson } from "@/api";
import { pushRecentBook } from "@/lib/recentBooks";
import { Header, LoadingState } from "@/components/common/Header";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { StatusBadge } from "@/components/common/StatusBadge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { AudioFinish, AudioSettings, ConfigTab, NormalizationSettings, errorText } from "./book-detail/types";
import { useBookDetail, useChapterAudio, useChapterValidation, useTtsOptions } from "./book-detail/useBookDetail";
import { showToast } from "@/components/ui/toast";
import { CheckField, LiveIndicator, TabBar } from "./book-detail/parts";
import { PatchesPanel } from "./book-detail/PatchesPanel";
import { BuildPanel } from "./book-detail/BuildPanel";
import { ExportPanel } from "./book-detail/ExportPanel";
import { TextBundlePanel } from "./book-detail/TextBundlePanel";
import { ChaptersPanel } from "./book-detail/ChaptersPanel";
import { ChapterDialog, ChapterTab } from "./book-detail/ChapterDialog";
import { ConfigDialog, DeletePatchDialog, PatchPreviewDialog, TitleNormalizeDialog } from "./book-detail/dialogs";
import { OverlayEditor } from "./book-detail/OverlayEditor";
import { VaultThumbsPanel } from "./book-detail/VaultThumbsPanel";
import { AiPanel } from "./book-detail/AiPanel";
import { ChunkFolderUploadDialog } from "./book-detail/ChunkFolderUploadDialog";

type MainTab = "patches" | "build" | "chapters" | "thumbnail" | "ai";

/** Hai bước chạy hàng loạt cần xác nhận trước khi vào hàng đợi. */
type BatchKind = "audio" | "video";

/** Tùy chọn tự động hoá khi chạy hàng loạt: dựng video (bắt buộc nếu muốn
 * auto-upload) và/hoặc upload YouTube. */
export type BatchAutomation = {
  autoCreateVideo: boolean;
  autoUploadYoutube: boolean;
  retryCount: number;
};

const DEFAULT_AUTOMATION: BatchAutomation = {
  autoCreateVideo: false,
  autoUploadYoutube: false,
  retryCount: 2,
};

/** Hộp thoại xác nhận chạy hàng loạt — dùng chung cho TTS và dựng video — kèm
 * thiết lập tự động hoá patch pipeline. Ràng buộc ở nhánh audio: upload YouTube
 * bắt buộc kéo theo dựng video (upload => create); nhánh video chỉ còn lựa chọn
 * upload vì video là bước đang chạy. */
export function BatchRunDialog({
  kind,
  targets,
  existingTargets,
  publishedTargets,
  skippedTargets,
  overrideCount,
  automation,
  onAutomationChange,
  open,
  onOpenChange,
  onConfirm,
  running,
}: {
  kind: BatchKind;
  targets: number;
  existingTargets: number;
  publishedTargets: number;
  skippedTargets: number;
  /** Số patch có giọng riêng — chúng giữ nguyên giọng đó thay vì giọng dialog. */
  overrideCount: number;
  automation: BatchAutomation;
  onAutomationChange: (patch: Partial<BatchAutomation>) => void;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onConfirm: () => void;
  running: boolean;
}) {
  const isAudio = kind === "audio";
  const isRequeue = !isAudio && existingTargets === targets && targets > 0;
  const toggleUpload = (value: boolean) => {
    onAutomationChange({ autoUploadYoutube: value, autoCreateVideo: value ? true : automation.autoCreateVideo });
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-lg overflow-auto">
        <DialogHeader>
          <DialogTitle>
            {isAudio
              ? `Tạo audio cho ${targets} patch`
              : isRequeue
                ? `Đưa lại ${targets} patch vào hàng đợi video`
                : `Xếp ${targets} patch vào hàng đợi video`}
          </DialogTitle>
          <DialogDescription>
            {isAudio
              ? "Đưa các patch vào hàng đợi TTS. Bật tự động hoá để nối tiếp dây chuyền video/YouTube ngay sau khi audio hoàn thành."
              : "Mỗi patch sẽ có đúng một job video đang hoạt động. Nếu patch đã nằm trong hàng đợi, hệ thống giữ nguyên job hiện tại thay vì tạo bản trùng."}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          {!isAudio && (
            <div className="space-y-1.5 rounded-md border border-border bg-muted/20 p-3 text-xs">
              <div className="font-medium">{targets} patch đủ điều kiện</div>
              <div className="text-muted-foreground">
                {existingTargets > 0
                  ? `${existingTargets} patch đã có video sẽ được đưa lại vào hàng đợi. Video hiện tại chỉ bị thay thế sau khi bản mới dựng thành công.`
                  : "Các patch sẽ được đưa vào hàng đợi tạo video mới."}
              </div>
              {publishedTargets > 0 && (
                <div className="text-amber-700">
                  {publishedTargets} patch đã publish chỉ dựng lại video local; video YouTube hiện tại vẫn được giữ nguyên.
                </div>
              )}
              {skippedTargets > 0 && (
                <div className="text-amber-700">
                  Bỏ qua {skippedTargets} patch chưa có audio hoặc đang upload YouTube.
                </div>
              )}
            </div>
          )}

          {isAudio && overrideCount > 0 && (
            <div className="rounded-md border border-primary/30 bg-primary/5 px-3 py-2 text-[11px]">
              {overrideCount} patch có giọng riêng sẽ <span className="font-semibold">giữ nguyên giọng đó</span> thay
              vì giọng trong cấu hình sách. Reset về “Theo sách” ở cột Giọng đọc nếu muốn đổi hàng loạt.
            </div>
          )}

          <div className="space-y-3 rounded-md border border-border p-3">
            {isAudio && (
              <CheckField
                checked={automation.autoCreateVideo}
                disabled={automation.autoUploadYoutube}
                onChange={(value) => onAutomationChange({ autoCreateVideo: value })}
                label="Tự động dựng video sau khi audio xong"
              />
            )}
            <CheckField
              checked={automation.autoUploadYoutube && (isAudio || publishedTargets < targets)}
              disabled={!isAudio && publishedTargets === targets && targets > 0}
              onChange={isAudio ? toggleUpload : (value) => onAutomationChange({ autoUploadYoutube: value })}
              label={
                isAudio
                  ? "Tự động upload lên YouTube sau khi dựng video"
                  : publishedTargets > 0
                    ? "Tự động upload các patch chưa publish sau khi dựng xong"
                    : "Tự động upload lên YouTube sau khi dựng video xong"
              }
            />
            {isAudio && automation.autoUploadYoutube && (
              <div className="rounded-md bg-muted/40 px-3 py-2 text-[11px] text-muted-foreground">
                Đã bật kéo theo dựng video bắt buộc — video là tiền đề của upload, nên không thể tắt mục trên khi
                upload vẫn bật.
              </div>
            )}
          </div>

          {isAudio && (
            <label className="block text-xs font-medium">
              <span className="flex items-baseline justify-between gap-2">
                Số lần thử lại khi lỗi
                <span className="font-normal text-muted-foreground">0–10 · mặc định 2</span>
              </span>
              <input
                type="number"
                min="0"
                max="10"
                className="mt-1.5 h-9 w-full rounded-md border border-input bg-background px-3 text-sm outline-none transition focus:border-primary focus:ring-2 focus:ring-primary/15"
                value={automation.retryCount}
                onChange={(event) =>
                  onAutomationChange({ retryCount: Math.max(0, Math.min(10, Number(event.target.value) || 0)) })
                }
              />
            </label>
          )}
        </div>

        <DialogFooter>
          <Button onClick={onConfirm} disabled={running || !targets}>
            {running
              ? "Đang gửi..."
              : isAudio
                ? `Đưa ${targets} patch vào hàng đợi`
                : `Đưa ${targets} patch vào hàng đợi video`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

type ChapterChoice = "config" | "show" | "hide";

type DescriptionPushResult = {
  items: Array<{
    patch_id: number;
    patch_index?: number;
    status: "updated" | "preview" | "skipped" | "failed";
    reason?: string;
    description?: string;
  }>;
  updated: number;
  preview: number;
  skipped: number;
  failed: number;
  requested: number;
};

/** Dựng lại description từ cấu hình YouTube hiện tại và đẩy lên các video đã
 * đăng. Tiêu đề, tags và quyền riêng tư không đổi. Danh sách tên chương có thể
 * theo cấu hình sách hoặc bật/tắt riêng cho lượt cập nhật này. */
function DescriptionUpdateDialog({
  bookId,
  patchIds,
  open,
  onOpenChange,
  onDone,
}: {
  bookId: string;
  /** Các patch đã đăng YouTube sẽ được cập nhật. */
  patchIds: number[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDone: () => void;
}) {
  const [chapters, setChapters] = useState<ChapterChoice>("config");
  const [preview, setPreview] = useState<DescriptionPushResult>();
  const [busy, setBusy] = useState<"preview" | "apply">();

  useEffect(() => {
    if (!open) return;
    setChapters("config");
    setPreview(undefined);
  }, [open]);

  // Đổi lựa chọn thì bản xem trước cũ không còn đúng.
  useEffect(() => setPreview(undefined), [chapters]);

  const send = async (dryRun: boolean) =>
    postJson<DescriptionPushResult>(`/books/${bookId}/patches/youtube-description`, {
      patch_ids: patchIds,
      chapters_enabled: chapters === "config" ? null : chapters === "show",
      dry_run: dryRun,
    });

  const runPreview = async () => {
    setBusy("preview");
    try {
      setPreview(await send(true));
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setBusy(undefined);
    }
  };

  const apply = async () => {
    setBusy("apply");
    try {
      const result = await send(false);
      const failed = result.items.find((item) => item.status === "failed");
      showToast(
        `Đã cập nhật description ${result.updated}/${patchIds.length} video` +
          (result.skipped ? ` · bỏ qua ${result.skipped}` : "") +
          (result.failed ? ` · ${result.failed} lỗi: ${failed?.reason || ""}` : "") +
          "."
      );
      onOpenChange(false);
      onDone();
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setBusy(undefined);
    }
  };

  const sample = preview?.items.find((item) => item.description !== undefined);
  const choices: { value: ChapterChoice; label: string; hint: string }[] = [
    { value: "config", label: "Theo cấu hình sách", hint: "Dùng checkbox trong Cấu hình › YouTube" },
    { value: "show", label: "Hiển thị tên chương", hint: "Thêm khối “📖 Nội dung:” liệt kê tên chương" },
    { value: "hide", label: "Ẩn danh sách chương", hint: "Description không có khối chương" },
  ];

  return (
    <Dialog open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-auto">
        <DialogHeader>
          <DialogTitle>Cập nhật description {patchIds.length} video YouTube</DialogTitle>
          <DialogDescription>
            Description được dựng lại từ cấu hình YouTube hiện tại của sách rồi ghi đè lên video đã đăng. Tiêu đề, tags
            và quyền riêng tư giữ nguyên. Patch chưa đăng sẽ được bỏ qua.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <div className="space-y-2 rounded-md border border-border p-3">
            <div className="text-xs font-semibold">Danh sách chương trong description</div>
            {choices.map((choice) => (
              <label key={choice.value} className="flex cursor-pointer items-start gap-2 text-xs">
                <input
                  type="radio"
                  name="description-chapters"
                  className="mt-0.5"
                  checked={chapters === choice.value}
                  onChange={() => setChapters(choice.value)}
                  disabled={Boolean(busy)}
                />
                <span>
                  <span className="font-medium">{choice.label}</span>
                  <span className="block text-[11px] text-muted-foreground">{choice.hint}</span>
                </span>
              </label>
            ))}
          </div>

          {preview && (
            <div className="space-y-2">
              <div className="text-[11px] text-muted-foreground">
                {preview.preview} video sẽ được cập nhật
                {preview.skipped ? ` · ${preview.skipped} bỏ qua (chưa đăng)` : ""}
                {preview.failed ? ` · ${preview.failed} lỗi` : ""}
              </div>
              {sample ? (
                <div>
                  <div className="mb-1 text-[11px] font-medium">
                    Xem trước{sample.patch_index !== undefined ? ` — tập ${sample.patch_index + 1}` : ""}
                  </div>
                  <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-md border border-border bg-muted/30 p-3 font-sans text-xs">
                    {sample.description}
                  </pre>
                </div>
              ) : (
                <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                  Không có video nào đã đăng trong các patch được chọn.
                </div>
              )}
            </div>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" disabled={Boolean(busy)} onClick={runPreview}>
            {busy === "preview" ? "Đang dựng..." : "Xem trước"}
          </Button>
          <Button disabled={Boolean(busy) || !patchIds.length || (preview !== undefined && !preview.preview)} onClick={apply}>
            {busy === "apply" ? "Đang cập nhật..." : `Cập nhật ${patchIds.length} video`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

type YoutubeRemapItem = {
  patch_id: number;
  patch_index: number;
  name: string;
  chapter_no_start?: number | null;
  chapter_no_end?: number | null;
  title: string;
  youtube_video_id: string;
  youtube_url: string;
  source: "upload" | "legacy" | "playlist";
  source_id: number | null;
  upload_id: number | null;
  video_id: number | null;
  match: string;
  status: "create" | "update" | "unchanged" | "skip";
  reason: string | null;
  will_create_upload: boolean;
  previous_youtube_video_id: string | null;
};

type YoutubeRemapDuplicate = {
  patch_id: number;
  patch_index: number;
  youtube_video_id: string;
  title: string;
  source: string;
  source_id: number;
  kept_youtube_video_id: string;
  reason: string;
};

type YoutubeRemapUnresolved = {
  source: string;
  upload_id: number | null;
  video_id: number | null;
  title: string;
  youtube_video_id: string;
  reason: string;
};

type YoutubeRemapResult = {
  book_id: number;
  dry_run: boolean;
  playlist: { status: "ok" | "none" | "error"; error: string | null; total: number };
  counts: {
    create: number;
    update: number;
    unchanged: number;
    skip: number;
    applied: number;
    failed: number;
    matched: number;
    duplicate: number;
    unresolved: number;
    /** Tập đang gắn video khác với video trong playlist. */
    playlist_conflict: number;
  };
  items: YoutubeRemapItem[];
  duplicates: YoutubeRemapDuplicate[];
  unresolved: YoutubeRemapUnresolved[];
};

const REMAP_STATUS_LABEL: Record<YoutubeRemapItem["status"], string> = {
  create: "Gắn mới",
  update: "Cập nhật",
  unchanged: "Giữ nguyên",
  skip: "Bỏ qua",
};

const REMAP_STATUS_CLASS: Record<YoutubeRemapItem["status"], string> = {
  create: "border-emerald-200 bg-emerald-50 text-emerald-700",
  update: "border-amber-200 bg-amber-50 text-amber-800",
  unchanged: "border-border bg-muted text-muted-foreground",
  skip: "border-red-200 bg-red-50 text-red-700",
};

const REMAP_MATCH_LABEL: Record<string, string> = {
  episode: "số đầu tiên trong tiêu đề",
  chapter: "khoảng chương",
  legacy_link: "link video cũ",
  source: "nguồn render",
};

const REMAP_SOURCE_LABEL: Record<YoutubeRemapItem["source"], string> = {
  upload: "app đăng",
  legacy: "videos cũ",
  playlist: "playlist YouTube",
};

const REMAP_REASON_LABEL: Record<string, string> = {
  pipeline_active: "pipeline đang chạy",
  sync_published_stage: "đồng bộ stage published",
};

const REMAP_UNRESOLVED_LABEL: Record<string, string> = {
  missing_title: "thiếu tiêu đề",
  book_has_no_patches: "sách chưa có patch",
  no_episode_or_chapter: "tiêu đề không có số",
  episode_missing: "không có patch mang số này",
  chapter_ambiguous: "khoảng chương trùng nhiều patch",
  chapter_out_of_range: "khoảng chương ngoài phạm vi",
  already_linked_other_patch: "video đã gắn patch khác",
  youtube_id_other_book: "YouTube ID thuộc sách khác",
  title_other_book: "tiêu đề là của sách khác",
  no_book_in_title: "playlist dùng chung, tiêu đề không có tên sách",
  conflicting_patches: "cùng YouTube ID khớp nhiều patch",
};

/** Dò tiêu đề các video YouTube đã upload (và bảng videos cũ, playlist của sách) để gắn lại URL
 * video với đúng patch. Chạy dry-run trước để xem kế hoạch rồi mới áp dụng. */
function YoutubeRemapDialog({
  bookId,
  open,
  onOpenChange,
  onDone,
}: {
  bookId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDone: () => void;
}) {
  const [preview, setPreview] = useState<YoutubeRemapResult>();
  const [busy, setBusy] = useState<"preview" | "apply">();
  const [preferPlaylist, setPreferPlaylist] = useState(false);

  const send = useCallback((dryRun: boolean, prefer: boolean) =>
    postJson<YoutubeRemapResult>(`/books/${bookId}/patches/youtube-remap`, { dry_run: dryRun, prefer_playlist: prefer }),
  [bookId]);

  const runPreview = useCallback(async (prefer: boolean) => {
    setBusy("preview");
    try {
      setPreview(await send(true, prefer));
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setBusy(undefined);
    }
  }, [send]);

  useEffect(() => {
    if (!open) return;
    setPreview(undefined);
    setPreferPlaylist(false);
    void runPreview(false);
  }, [open, runPreview]);

  const apply = async () => {
    setBusy("apply");
    try {
      const result = await send(false, preferPlaylist);
      const counts = result.counts;
      showToast(
        `Đã mapping ${counts.applied} video YouTube: ${counts.create} gắn mới, ${counts.update} cập nhật, ${counts.unchanged} giữ nguyên` +
          (counts.skip ? `, ${counts.skip} bỏ qua` : "") +
          (counts.duplicate ? ` · ${counts.duplicate} trùng slot` : "") +
          (counts.unresolved ? ` · ${counts.unresolved} chưa khớp` : "") +
          (result.playlist.status === "error" ? " · chưa đọc được playlist" : "") +
          "."
      );
      onOpenChange(false);
      onDone();
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setBusy(undefined);
    }
  };

  const pending = (preview?.counts.create ?? 0) + (preview?.counts.update ?? 0);
  const counts = preview?.counts;

  return (
    <Dialog open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <DialogContent className="max-h-[90vh] max-w-3xl overflow-auto">
        <DialogHeader>
          <DialogTitle>Mapping lại URL video YouTube theo tên video</DialogTitle>
          <DialogDescription>
            Lấy số đầu tiên trong tiêu đề video (không tính số trong tên sách) làm số patch: “PHẦN 27” gắn vào patch #27.
            Nếu số đầu tiên viết là “Chương 27” thì dò theo khoảng chương. Gồm cả video trong playlist của sách; chỉ cập
            nhật liên kết trong DB, không đổi gì trên YouTube.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          {busy === "preview" && !preview && (
            <div className="py-6 text-center text-xs text-muted-foreground">Đang dò tên video...</div>
          )}

          {preview && counts && (
            <>
              {preview.playlist.status === "error" && (
                <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900" role="status">
                  Chưa đọc được playlist: {preview.playlist.error}. Danh sách dưới đây chỉ gồm video đã đăng bằng app.
                </div>
              )}
              {preview.playlist.status === "none" && (
                <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-xs text-muted-foreground" role="status">
                  Sách chưa chọn playlist nên chỉ dò video đã đăng bằng app. Chọn playlist ở Cấu hình → YouTube để dò đủ.
                </div>
              )}

              {(counts.playlist_conflict > 0 || preferPlaylist) && (
                <CheckField
                  label={
                    preferPlaylist
                      ? "Ưu tiên video trong playlist"
                      : `Ưu tiên video trong playlist (${counts.playlist_conflict} tập đang gắn video khác)`
                  }
                  checked={preferPlaylist}
                  disabled={Boolean(busy)}
                  onChange={(value) => {
                    setPreferPlaylist(value);
                    void runPreview(value);
                  }}
                />
              )}

              <div className="flex flex-wrap gap-1.5 text-[11px]">
                {preview.playlist.total > 0 && (
                  <span className="rounded border border-border px-1.5 py-0.5">Playlist {preview.playlist.total} video</span>
                )}
                <span className="rounded border border-border px-1.5 py-0.5">Khớp {counts.matched}</span>
                <span className="rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 text-emerald-700">
                  Gắn mới {counts.create}
                </span>
                <span className="rounded border border-amber-200 bg-amber-50 px-1.5 py-0.5 text-amber-800">
                  Cập nhật {counts.update}
                </span>
                <span className="rounded border border-border bg-muted px-1.5 py-0.5 text-muted-foreground">
                  Giữ nguyên {counts.unchanged}
                </span>
                {counts.skip > 0 && (
                  <span className="rounded border border-red-200 bg-red-50 px-1.5 py-0.5 text-red-700">
                    Bỏ qua {counts.skip}
                  </span>
                )}
                {counts.duplicate > 0 && (
                  <span className="rounded border border-amber-200 bg-amber-50 px-1.5 py-0.5 text-amber-800">
                    Trùng slot {counts.duplicate}
                  </span>
                )}
                {counts.unresolved > 0 && (
                  <span className="rounded border border-red-200 bg-red-50 px-1.5 py-0.5 text-red-700">
                    Chưa khớp {counts.unresolved}
                  </span>
                )}
              </div>

              {preview.items.length > 0 ? (
                <div className="max-h-72 space-y-1.5 overflow-auto rounded-md border border-border p-2">
                  {preview.items.map((item) => (
                    <div
                      key={`${item.patch_id}-${item.youtube_video_id}`}
                      className="rounded border border-border/70 px-2.5 py-2 text-xs"
                    >
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-[11px] text-muted-foreground">#{item.patch_index + 1}</span>
                        <span className="min-w-0 flex-1 truncate font-medium" title={item.name}>
                          {item.name || `Patch ${item.patch_index + 1}`}
                        </span>
                        <span
                          className={cn(
                            "shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-medium",
                            REMAP_STATUS_CLASS[item.status]
                          )}
                        >
                          {REMAP_STATUS_LABEL[item.status]}
                        </span>
                      </div>
                      <div className="mt-1 flex min-w-0 items-center gap-1.5 text-[11px] text-muted-foreground">
                        <a
                          href={item.youtube_url}
                          target="_blank"
                          rel="noreferrer"
                          className="shrink-0 font-mono text-primary hover:underline"
                          title={item.title || item.youtube_video_id}
                        >
                          {item.youtube_video_id}
                        </a>
                        <span className="truncate">{item.title || "(không có tiêu đề)"}</span>
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[10px] text-muted-foreground">
                        <span>khớp: {REMAP_MATCH_LABEL[item.match] || item.match}</span>
                        <span>nguồn: {REMAP_SOURCE_LABEL[item.source]}</span>
                        {item.will_create_upload && <span>· tạo dòng upload hoàn tất</span>}
                        {item.reason && <span>· {REMAP_REASON_LABEL[item.reason] || item.reason}</span>}
                        {item.previous_youtube_video_id && item.previous_youtube_video_id !== item.youtube_video_id && (
                          <span>· thay cho {item.previous_youtube_video_id}</span>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
                  Không tìm thấy video YouTube nào khớp với các patch của sách này.
                </div>
              )}

              {preview.duplicates.length > 0 && (
                <div className="rounded-md border border-amber-200 bg-amber-50 p-2.5 text-xs text-amber-900">
                  <div className="font-medium">Trùng slot ({preview.duplicates.length})</div>
                  <ul className="mt-1 list-disc space-y-0.5 pl-4">
                    {preview.duplicates.map((dup, idx) => (
                      <li key={`${dup.patch_id}-${dup.youtube_video_id}-${idx}`}>
                        Tập {dup.patch_index + 1}: giữ <span className="font-mono">{dup.kept_youtube_video_id}</span>, bỏ{" "}
                        <span className="font-mono">{dup.youtube_video_id}</span>
                        {dup.title ? ` — ${dup.title}` : ""}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {preview.unresolved.length > 0 && (
                <div className="rounded-md border border-border bg-muted/30 p-2.5 text-xs">
                  <div className="font-medium">Chưa khớp ({preview.unresolved.length})</div>
                  <ul className="mt-1 list-disc space-y-0.5 pl-4 text-muted-foreground">
                    {preview.unresolved.map((item, idx) => (
                      <li key={`${item.source}-${item.youtube_video_id || item.video_id || idx}`}>
                        {item.title || "(không tiêu đề)"}
                        {item.youtube_video_id ? ` · ${item.youtube_video_id}` : ""} ·{" "}
                        {REMAP_UNRESOLVED_LABEL[item.reason] || item.reason}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" disabled={Boolean(busy)} onClick={() => void runPreview(preferPlaylist)}>
            {busy === "preview" ? "Đang dò..." : "Xem trước lại"}
          </Button>
          <Button disabled={Boolean(busy) || !pending} onClick={() => void apply()}>
            {busy === "apply" ? "Đang gắn..." : `Áp dụng ${pending} thay đổi`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function BookDetail() {
  const { id } = useParams();
  const bookId = id || "";

  const [tab, setTab] = useState<MainTab>("patches");
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [previewPatch, setPreviewPatch] = useState<Patch>();
  const [previewOpen, setPreviewOpen] = useState(false);
  const [configOpen, setConfigOpen] = useState(false);
  const [configTab, setConfigTab] = useState<ConfigTab>("audio");
  const [chapterOpen, setChapterOpen] = useState(false);
  const [chapterIndex, setChapterIndex] = useState<number>();
  const [chapterTab, setChapterTab] = useState<ChapterTab>();
  const [normalizeOpen, setNormalizeOpen] = useState(false);
  const [renameOpen, setRenameOpen] = useState(false);
  const [bookTitle, setBookTitle] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [busyCount, setBusyCount] = useState(0);
  const [running, setRunning] = useState<"audio" | "video" | "youtube">();
  const [batchOpen, setBatchOpen] = useState(false);
  const [batchKind, setBatchKind] = useState<BatchKind>("audio");
  const [batchTargets, setBatchTargets] = useState<number[]>([]);
  const [batchSkipped, setBatchSkipped] = useState(0);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [resetVoiceTargets, setResetVoiceTargets] = useState<number[]>([]);
  const [resettingVoices, setResettingVoices] = useState(false);
  const [sourceOpen, setSourceOpen] = useState(false);
  const [sourceFile, setSourceFile] = useState<File>();
  const [sourceBusy, setSourceBusy] = useState<"delete" | "upload">();
  const [reimportOpen, setReimportOpen] = useState(false);
  const [reimporting, setReimporting] = useState(false);
  const [chunkUploadOpen, setChunkUploadOpen] = useState(false);
  const [descriptionTargets, setDescriptionTargets] = useState<number[]>([]);
  const [youtubeRemapOpen, setYoutubeRemapOpen] = useState(false);
  const [automation, setAutomation] = useState<BatchAutomation>(DEFAULT_AUTOMATION);
  const [settings, setSettings] = useState<AudioSettings>({
    modelId: "edge-tts",
    voiceId: "",
    dialogueVoiceId: "",
    maxChars: "400",
    withEffects: false,
    ttsOptions: {},
    chunkPauseMs: "300",
    chapterPauseMs: "1500",
  });
  const [exportSettings, setExportSettings] = useState<AudioSettings>({
    modelId: "omnivoice",
    voiceId: "",
    maxChars: "1200",
    withEffects: false,
    ttsOptions: {},
    autoCreateVideo: true,
    autoUploadYoutube: false,
    kaggleAccountId: "",
  });
  const [normalization, setNormalization] = useState<NormalizationSettings>({
    numbers: true,
    junk: true,
    spellcheck: true,
    dictionary: false,
    transliteration: false,
    abbreviations: true,
    breaks: true,
  });

  const setBusy = useCallback(
    (busy: boolean) => setBusyCount((count) => Math.max(0, count + (busy ? 1 : -1))),
    []
  );

  // Dừng polling khi đang mở dialog hoặc đang chạy thao tác: tránh ghi đè state giữa chừng.
  const paused =
    previewOpen || configOpen || chapterOpen || normalizeOpen || renameOpen || batchOpen || sourceOpen ||
    reimportOpen || chunkUploadOpen || resetVoiceTargets.length > 0 || descriptionTargets.length > 0 ||
    youtubeRemapOpen || busyCount > 0;
  const { data, exports, pipeline, loading, error, live, setLive, updatedAt, refreshing, refresh } = useBookDetail(
    bookId,
    paused
  );
  const { ttsModels, voiceOptions, currentVoiceName } = useTtsOptions(data, settings.modelId);
  const chapterVal = useChapterValidation(bookId);
  const chapterAudio = useChapterAudio(bookId);

  // Ghi nhận ebook đang làm — Dashboard và Shell đọc từ đây để hiện "Quay lại"
  useEffect(() => {
    if (!data?.book) return;
    pushRecentBook({ id: data.book.id, title: data.book.title, original_filename: data.book.original_filename });
  }, [data?.book?.id, data?.book?.title, data?.book?.original_filename]);

  useEffect(() => {
    if (!data) return;
    let cancelled = false;
    api<{
      model_id: string; voice_id: string; dialogue_voice_id?: string; max_chars: number;
      with_effects: boolean; tts_options: Record<string, string | number>;
      chunk_pause_ms: number; chapter_pause_ms: number;
    } & AudioFinish>(`/books/${bookId}/audio-settings`)
      .then((saved) => {
        if (cancelled) return;
        setSettings({
          modelId: saved.model_id,
          voiceId: saved.voice_id || "",
          dialogueVoiceId: saved.dialogue_voice_id || "",
          maxChars: saved.max_chars ? String(saved.max_chars) : "",
          withEffects: saved.with_effects,
          ttsOptions: saved.tts_options || {},
          chunkPauseMs: String(saved.chunk_pause_ms ?? 300),
          chapterPauseMs: String(saved.chapter_pause_ms ?? 1500),
          finish: {
            noise_color: saved.noise_color,
            noise_level_db: saved.noise_level_db,
            natural_pauses: saved.natural_pauses,
            auto_music: saved.auto_music,
            music_level_db: saved.music_level_db,
          },
        });
      })
      .catch((err) => !cancelled && showToast(errorText(err)));
    return () => {
      cancelled = true;
    };
  }, [bookId, Boolean(data)]);

  useEffect(() => {
    if (!data) return;
    let cancelled = false;
    api<{
      model_id: string; voice_id: string; max_chars: number; with_effects: boolean;
      auto_create_video?: boolean; auto_upload_youtube?: boolean; kaggle_account_id?: number;
    }>(`/books/${bookId}/export-audio-settings`)
      .then((saved) => {
        if (cancelled) return;
        setExportSettings({
          modelId: saved.model_id,
          voiceId: saved.voice_id || "",
          maxChars: saved.max_chars ? String(saved.max_chars) : "",
          withEffects: saved.with_effects,
          ttsOptions: {},
          autoCreateVideo: saved.auto_create_video ?? true,
          autoUploadYoutube: saved.auto_upload_youtube ?? false,
          kaggleAccountId: saved.kaggle_account_id ? String(saved.kaggle_account_id) : "",
        });
      })
      .catch((err) => !cancelled && showToast(errorText(err)));
    return () => {
      cancelled = true;
    };
  }, [bookId, Boolean(data)]);

  useEffect(() => {
    if (!data) return;
    setNormalization({
      numbers: Boolean(data.book.normalize_numbers_enabled),
      junk: Boolean(data.book.normalize_junk_enabled),
      spellcheck: Boolean(data.book.normalize_spellcheck_enabled),
      dictionary: Boolean(data.book.normalize_dictionary_enabled),
      transliteration: Boolean(data.book.normalize_transliteration_enabled),
      // Sách tạo trước khi có hai cột này không mang giá trị -> mặc định bật,
      // đúng với default của cột và của NormalizationOptions.
      abbreviations: data.book.normalize_abbreviations_enabled === undefined
        ? true
        : Boolean(data.book.normalize_abbreviations_enabled),
      breaks: data.book.normalize_breaks_enabled === undefined
        ? true
        : Boolean(data.book.normalize_breaks_enabled),
    });
  }, [
    data?.book.id,
    data?.book.normalize_numbers_enabled,
    data?.book.normalize_junk_enabled,
    data?.book.normalize_spellcheck_enabled,
    data?.book.normalize_dictionary_enabled,
    data?.book.normalize_transliteration_enabled,
    data?.book.normalize_abbreviations_enabled,
    data?.book.normalize_breaks_enabled,
  ]);

  const updateSettings = useCallback(
    (patch: Partial<AudioSettings>) => setSettings((current) => ({ ...current, ...patch })),
    []
  );
  const updateExportSettings = useCallback(
    (patch: Partial<AudioSettings>) => setExportSettings((current) => ({ ...current, ...patch })),
    []
  );

  const exportTtsOptions = useTtsOptions(data, exportSettings.modelId);

  // Model mặc định phải nằm trong danh sách backend trả về.
  useEffect(() => {
    if (!ttsModels.length) return;
    if (ttsModels.some((model) => model.id === settings.modelId)) return;
    updateSettings({ modelId: ttsModels[0].id });
  }, [ttsModels, settings.modelId, updateSettings]);

  // Voice tự chọn lại khi đổi model, nhưng không đè lên lựa chọn hợp lệ của người dùng.
  useEffect(() => {
    if (!ttsModels.length) return;
    if (settings.voiceId && voiceOptions.some((option) => option.value === settings.voiceId)) return;
    const next = voiceOptions[0]?.value || currentVoiceName;
    if (next !== settings.voiceId) updateSettings({ voiceId: next });
  }, [ttsModels, voiceOptions, settings.modelId, settings.voiceId, currentVoiceName, updateSettings]);

  useEffect(() => {
    if (!exportTtsOptions.ttsModels.length) return;
    if (exportTtsOptions.ttsModels.some((model) => model.id === exportSettings.modelId)) return;
    updateExportSettings({ modelId: exportTtsOptions.ttsModels[0].id });
  }, [exportSettings.modelId, exportTtsOptions.ttsModels, updateExportSettings]);

  useEffect(() => {
    if (!exportTtsOptions.ttsModels.length) return;
    if (
      exportSettings.voiceId &&
      exportTtsOptions.voiceOptions.some((option) => option.value === exportSettings.voiceId)
    ) return;
    const next = exportTtsOptions.voiceOptions[0]?.value || exportTtsOptions.currentVoiceName;
    if (next !== exportSettings.voiceId) updateExportSettings({ voiceId: next });
  }, [exportSettings, exportTtsOptions, updateExportSettings]);

  const patches = useMemo(() => data?.patches || [], [data]);
  const patchIds = useMemo(() => patches.map((patch) => patch.id), [patches]);
  const selectedVoiceOverrides = useMemo(
    () => patches.filter((patch) => selectedIds.includes(patch.id) && (patch.tts_model || patch.tts_voice_id)),
    [patches, selectedIds]
  );

  const resetPatchVoices = useCallback(async () => {
    if (!resetVoiceTargets.length || resettingVoices) return;
    setResettingVoices(true);
    setBusy(true);
    try {
      const result = await postJson<{ reset: number }>(`/books/${bookId}/patches/reset-voices`, {
        patch_ids: resetVoiceTargets,
      });
      showToast(`Đã reset giọng riêng của ${result.reset} patch về theo sách.`);
      setResetVoiceTargets([]);
      await refresh();
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setResettingVoices(false);
      setBusy(false);
    }
  }, [bookId, refresh, resetVoiceTargets, resettingVoices, setBusy]);

  // Chỉ loại bỏ patch đã biến mất — giữ nguyên lựa chọn qua các nhịp làm mới.
  useEffect(() => {
    setSelectedIds((current) => {
      const next = current.filter((patchId) => patchIds.includes(patchId));
      return next.length === current.length ? current : next;
    });
  }, [patchIds]);

  const stats = useMemo(() => {
    const done = patches.filter((patch) => patch.status === "done").length;
    const failed = patches.filter((patch) => patch.status === "failed").length;
    const pipelines = pipeline ? Object.values(pipeline.pipelines) : [];
    const videos = pipelines.filter(
      (item) => item.video_status === "done" || item.stage === "video_done" || item.stage === "published"
    ).length;
    const uploads = pipelines.filter((item) => item.upload_state === "published").length;
    return {
      done,
      failed,
      videos,
      uploads,
      hasAudio: Boolean(pipeline?.has_final_audio) || done > 0,
      hasVideo: videos > 0 || Boolean(data?.book.final_video_path),
      hasYoutube: uploads > 0,
    };
  }, [patches, pipeline, data?.book.final_video_path]);

  const runBatch = useCallback(
    async (kind: "audio" | "video" | "youtube") => {
      const requested = selectedIds.length
        ? patches.filter((patch) => selectedIds.includes(patch.id))
        : patches;
      const eligible = requested.filter((patch) => {
        if (kind === "audio") return true;
        const currentPipeline = pipeline?.pipelines[String(patch.id)];
        if (kind === "youtube") return currentPipeline?.video_status === "done";
        return (
          patch.status === "done" &&
          currentPipeline?.upload_state !== "active" &&
          currentPipeline?.upload_state !== "postprocessing"
        );
      });
      const targets = eligible.map((patch) => patch.id);
      if (!targets.length) {
        showToast(
          kind === "audio"
            ? "Không có patch để tạo âm thanh."
            : kind === "video"
              ? "Không có patch đã có audio và sẵn sàng để tạo video."
              : "Không có patch đã có video để upload YouTube."
        );
        return;
      }

      // TTS và dựng video hàng loạt cần xác nhận + thiết lập tự động hoá
      // (dựng video / upload YouTube). Bước YouTube chạy ngay như cũ.
      if (kind === "audio" || kind === "video") {
        setBatchKind(kind);
        setBatchTargets(targets);
        setBatchSkipped(requested.length - eligible.length);
        setBatchOpen(true);
        return;
      }

      const forceNewTargets = targets.filter(
        (patchId) => pipeline?.pipelines[String(patchId)]?.can_force_new
      );
      if (
        forceNewTargets.length > 0 &&
        !window.confirm(
          `Có ${forceNewTargets.length} patch đã đăng lên YouTube. Tiếp tục sẽ tạo video YouTube mới và giữ nguyên video cũ.`
        )
      ) {
        return;
      }

      setRunning(kind);
      setBusy(true);
      try {
        const endpoint = "youtube-upload";
        const label = "YouTube";
        let queued = 0;
        let firstError: unknown;
        // Gửi tuần tự để hàng đợi giữ đúng thứ tự patch.
        for (const patchId of targets) {
          try {
            const form = new FormData();
            if (forceNewTargets.includes(patchId)) form.append("force_new", "true");
            const result = await postForm<{ status: "queued" | "skipped"; detail?: string }>(
              `/books/${bookId}/patches/${patchId}/${endpoint}`,
              form
            );
            if (result.status === "queued") {
              queued++;
            } else if (!firstError) {
              firstError = new Error(result.detail || "YouTube đã bỏ qua patch này.");
            }
          } catch (err) {
            if (!firstError) firstError = err;
          }
        }
        showToast(
          queued === targets.length
            ? `Đã đưa ${queued} patch vào hàng đợi ${label}.`
            : `Đã đưa ${queued}/${targets.length} patch vào hàng đợi ${label}. ${errorText(firstError)}`
        );
        await refresh();
      } catch (err) {
        showToast(errorText(err));
      } finally {
        setRunning(undefined);
        setBusy(false);
      }
    },
    [bookId, patches, pipeline, selectedIds, refresh, setBusy]
  );

  /** Patch đã đăng trong lựa chọn hiện tại (hoặc cả sách khi chưa chọn gì). */
  const openDescriptionUpdate = useCallback(() => {
    const scope = selectedIds.length ? patches.filter((patch) => selectedIds.includes(patch.id)) : patches;
    const published = scope
      .filter((patch) => {
        const item = pipeline?.pipelines[String(patch.id)];
        return item?.upload_state === "published" || item?.stage === "published";
      })
      .map((patch) => patch.id);
    if (!published.length) {
      showToast("Không có patch nào đã đăng YouTube để cập nhật description.");
      return;
    }
    setDescriptionTargets(published);
  }, [patches, pipeline, selectedIds]);

  const openPatch = useCallback((patch: Patch) => {
    setPreviewPatch(patch);
    setPreviewOpen(true);
  }, []);

  const openConfig = useCallback((next: ConfigTab) => {
    setConfigTab(next);
    setConfigOpen(true);
  }, []);

  /** Chạy TTS hàng loạt với tự động hoá đã chọn trong dialog xác nhận. */
  const confirmBatchTts = useCallback(async () => {
    const targets = batchTargets;
    if (!targets.length || running) return;
    const nextAutomation = {
      autoCreateVideo: automation.autoUploadYoutube || automation.autoCreateVideo,
      autoUploadYoutube: automation.autoUploadYoutube,
      retryCount: automation.retryCount,
    };
    setRunning("audio");
    setBusy(true);
    try {
      const result = await postJson<{
        queued: number;
        auto_create_video: boolean;
        auto_upload_youtube: boolean;
        retry_count: number;
      }>(`/books/${bookId}/tts/generate`, {
        patch_ids: targets,
        model_id: settings.modelId,
        voice_id: settings.voiceId || undefined,
        dialogue_voice_id: settings.dialogueVoiceId || undefined,
        max_chars: settings.maxChars ? Number(settings.maxChars) : undefined,
        with_effects: settings.withEffects,
        tts_options: settings.ttsOptions,
        auto_create_video: nextAutomation.autoCreateVideo,
        auto_upload_youtube: nextAutomation.autoUploadYoutube,
        retry_count: nextAutomation.retryCount,
      });
      const chain = result.auto_upload_youtube
        ? " → tự động dựng video và upload YouTube"
        : result.auto_create_video
          ? " → tự động dựng video"
          : "";
      showToast(
        `Đã đưa ${result.queued} patch vào hàng đợi TTS${chain}.${
          result.retry_count ? ` Tối đa ${result.retry_count + 1} lần thử mỗi patch.` : ""
        }`
      );
      await refresh();
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setRunning(undefined);
      setBusy(false);
      setBatchOpen(false);
    }
  }, [automation, batchTargets, bookId, refresh, running, setBusy, settings]);

  /** Dựng video hàng loạt; upload_youtube nối tiếp ngay trong cùng job nếu người
   * dùng bật tự động hoá ở hộp thoại. Gửi tuần tự để hàng đợi giữ đúng thứ tự. */
  const confirmBatchVideo = useCallback(async () => {
    const targets = batchTargets;
    if (!targets.length || running) return;
    setRunning("video");
    setBusy(true);
    try {
      let queued = 0;
      let alreadyQueued = 0;
      let firstError: unknown;
      for (const patchId of targets) {
        try {
          const currentPipeline = pipeline?.pipelines[String(patchId)];
          const requeue = currentPipeline?.video_status === "done";
          // Dựng lại video local không được âm thầm tạo thêm một video YouTube.
          // Patch chưa publish vẫn có thể nối tiếp auto-upload như cấu hình trong dialog.
          const uploadYoutube = automation.autoUploadYoutube && !currentPipeline?.can_force_new;
          const form = new FormData();
          form.append("upload_youtube", uploadYoutube ? "true" : "false");
          if (requeue) form.append("requeue", "true");
          const result = await postForm<{ status: "queued"; job_id: number; deduplicated: boolean }>(
            `/books/${bookId}/patches/${patchId}/generate-video?ajax=1`,
            form
          );
          if (result.deduplicated) alreadyQueued++;
          else queued++;
        } catch (err) {
          if (!firstError) firstError = err;
        }
      }
      const accepted = queued + alreadyQueued;
      const uploadableCount = targets.filter(
        (patchId) => !pipeline?.pipelines[String(patchId)]?.can_force_new
      ).length;
      const chain = automation.autoUploadYoutube && uploadableCount > 0
        ? ` → ${uploadableCount} patch sẽ tự động upload YouTube`
        : "";
      const deduplicated = alreadyQueued
        ? ` ${alreadyQueued} patch đã có sẵn trong hàng đợi nên không tạo job trùng.`
        : "";
      showToast(
        accepted === targets.length
          ? `Đã đưa ${queued} patch vào hàng đợi video${chain}.${deduplicated}`
          : `Đã nhận ${accepted}/${targets.length} patch vào hàng đợi video${chain}.${deduplicated} ${errorText(firstError)}`
      );
      await refresh();
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setRunning(undefined);
      setBusy(false);
      setBatchOpen(false);
    }
  }, [automation, batchTargets, bookId, pipeline, refresh, running, setBusy]);

  const openChapter = useCallback((index: number, tab?: ChapterTab) => {
    setChapterIndex(index);
    setChapterTab(tab);
    setChapterOpen(true);
  }, []);

  const openRename = useCallback(() => {
    if (!data) return;
    setBookTitle(data.book.title);
    setRenameOpen(true);
  }, [data]);

  const renameBook = useCallback(async () => {
    const title = bookTitle.trim();
    if (!title || renaming) return;
    setRenaming(true);
    try {
      const form = new FormData();
      form.append("title", title);
      await postForm(`/books/${bookId}/rename`, form);
      showToast("Đã đổi tên sách.");
      setRenameOpen(false);
      await refresh();
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setRenaming(false);
    }
  }, [bookId, bookTitle, refresh, renaming]);

  const deleteBookSource = useCallback(async () => {
    if (sourceBusy) return;
    setSourceBusy("delete");
    try {
      await post(`/books/${bookId}/source/delete`);
      setSelectedIds([]);
      setSourceFile(undefined);
      showToast("Đã xóa EPUB gốc và dữ liệu patch. Cấu hình sản xuất và thumbnail được giữ lại.");
      await Promise.all([refresh(), chapterVal.reload()]);
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setSourceBusy(undefined);
    }
  }, [bookId, chapterVal, refresh, sourceBusy]);

  /** Đọc lại chương từ chính EPUB đang lưu: bỏ mọi chỉnh sửa mục lục và patch
   * phái sinh, giữ EPUB, cấu hình sản xuất và thumbnail. */
  const reimportChapters = useCallback(async () => {
    if (reimporting) return;
    setReimporting(true);
    try {
      const result = await api<{ chapters: number; reordered?: boolean }>(`/books/${bookId}/chapters/reimport`, {
        method: "POST",
      });
      setSelectedIds([]);
      setReimportOpen(false);
      showToast(
        `Đã nạp lại ${result.chapters} chương từ EPUB gốc${
          result.reordered ? ", đã tự sắp xếp lại theo số chương" : ""
        }. Hãy xây dựng patch mới.`
      );
      await Promise.all([refresh(), chapterVal.reload()]);
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setReimporting(false);
    }
  }, [bookId, chapterVal, refresh, reimporting]);

  const uploadBookSource = useCallback(async () => {
    if (!sourceFile || sourceBusy) return;
    setSourceBusy("upload");
    try {
      const form = new FormData();
      form.append("epub_file", sourceFile);
      const result = await postForm<{ chapters: number; reordered?: boolean }>(`/books/${bookId}/source`, form);
      showToast(
        `Đã tải EPUB mới với ${result.chapters} chương${
          result.reordered ? ", đã tự sắp xếp lại theo số chương" : ""
        }. Bạn có thể xây dựng patch mới.`
      );
      setSourceOpen(false);
      setSourceFile(undefined);
      setTab("chapters");
      await Promise.all([refresh(), chapterVal.reload()]);
    } catch (err) {
      showToast(errorText(err));
    } finally {
      setSourceBusy(undefined);
    }
  }, [bookId, chapterVal, refresh, sourceBusy, sourceFile]);

  // Sau khi ghi chương (sửa nội dung hoặc chuẩn hoá tiêu đề): làm mới báo cáo kiểm tra
  // trước (không bị inFlight-guard chặn), rồi làm mới data chính — best-effort.
  const onChapterSaved = useCallback(async () => {
    await chapterVal.reload();
    await refresh();
  }, [chapterVal, refresh]);

  // Kho chunk theo chương đổi (xoá chunk / ghép lại patch): làm mới cột Audio, rồi
  // patch (ghép lại đưa patch về pending và xếp hàng TTS).
  const reloadChapterAudio = chapterAudio.reload;
  const onChapterAudioChanged = useCallback(() => {
    void reloadChapterAudio();
    void refresh();
  }, [reloadChapterAudio, refresh]);

  // TTS chạy nền ghi thêm chunk: đang ở tab Mục lục thì làm mới cột Audio theo nhịp
  // làm mới của trang.
  useEffect(() => {
    if (tab === "chapters" || tab === "patches") void reloadChapterAudio();
  }, [tab, updatedAt, reloadChapterAudio]);

  if (loading && !data) return <LoadingState text={`Đang mở hồ sơ sách #${bookId}...`} />;
  if (!data)
    return (
      <div className="space-y-4">
        <Button asChild variant="ghost" size="sm" className="px-0">
          <Link to="/books" className="gap-1.5 text-xs">
            <ArrowLeft className="h-3.5 w-3.5" /> Trở lại Thư viện
          </Link>
        </Button>
        <div className="rounded-md border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800">
          Không tải được hồ sơ sách #{bookId}. {error}
        </div>
        <Button size="sm" onClick={refresh}>
          Thử lại
        </Button>
      </div>
    );

  const hasBookSource = Boolean(data.book.epub_path);
  const selectionLabel = selectedIds.length ? `${selectedIds.length} patch đã chọn` : "Toàn bộ patch";

  const tiles = [
    { icon: FileText, value: data.chapters.length, label: "Chương" },
    { icon: Layers, value: patches.length, label: "Patches" },
    { icon: CheckCircle2, value: stats.done, label: "Audio xong", accent: stats.done > 0 },
    { icon: AlertTriangle, value: stats.failed, label: "Lỗi", danger: stats.failed > 0 },
    { icon: Film, value: stats.videos, label: "Video", accent: stats.videos > 0 },
    { icon: Video, value: stats.uploads, label: "YouTube", accent: stats.uploads > 0 },
  ];

  // ExportPanel renders a fixed Kaggle bar only on tab=patches (with an internal
  // spacer), plus this page renders a fixed selection bar when patches are selected.
  // Reserve page bottom so the last card (TextBundle) is not hidden behind them.
  const KAGGLE_H = 52; // 48px bar + 4px breathing
  const SELECT_H = 60;
  const bottomReserve =
    tab === "patches"
      ? selectedIds.length
        ? KAGGLE_H + SELECT_H
        : KAGGLE_H
      : selectedIds.length
        ? SELECT_H
        : 0;
  return (
    <div className={cn("space-y-5")} style={bottomReserve ? { paddingBottom: bottomReserve } : undefined}>
      <Header
        title={
          <span className="flex flex-wrap items-center gap-2">
            <span>{data.book.title}</span>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="h-7 w-7 shrink-0"
              title="Đổi tên sách"
              aria-label="Đổi tên sách"
              onClick={openRename}
            >
              <Pencil className="h-3.5 w-3.5" />
            </Button>
            {chapterVal.report && !chapterVal.report.numbering.is_continuous && (
              <button
                onClick={() => setTab("chapters")}
                title={`Thiếu ${chapterVal.report.numbering.missing_count} số · trùng ${chapterVal.report.numbering.duplicate_count} số`}
                className="inline-flex items-center gap-1 rounded-md bg-amber-100 px-2 py-1 text-xs font-semibold text-amber-900 hover:bg-amber-200"
              >
                <AlertTriangle className="h-3.5 w-3.5" /> Chương không liên tục
              </button>
            )}
            {chapterVal.report &&
              chapterVal.report.titles.fixable + chapterVal.report.titles.no_name + chapterVal.report.titles.unknown > 0 && (
                <button
                  onClick={() => setTab("chapters")}
                  className="inline-flex items-center gap-1 rounded-md bg-amber-50 px-2 py-1 text-xs font-semibold text-amber-800 hover:bg-amber-100"
                >
                  {chapterVal.report.titles.fixable + chapterVal.report.titles.no_name + chapterVal.report.titles.unknown}{" "}
                  tiêu đề sai định dạng
                </button>
              )}
          </span>
        }
        subtitle={`#${bookId} · ${data.book.original_filename || "Chưa có EPUB"} · ${new Date(data.book.created_at).toLocaleDateString("vi-VN")}`}
        action={
          <div className="flex flex-wrap items-center justify-end gap-2">
            <Button type="button" variant="outline" size="sm" onClick={() => setSourceOpen(true)}>
              <UploadCloud className="h-3.5 w-3.5" /> {hasBookSource ? "Quản lý EPUB" : "Upload EPUB"}
            </Button>
            <LiveIndicator
              live={live}
              refreshing={refreshing}
              updatedAt={updatedAt}
              onToggle={() => setLive(!live)}
              onRefresh={refresh}
            />
            <StatusBadge value={data.book.status} />
          </div>
        }
      />

      {!hasBookSource && (
        <div className="flex flex-col gap-3 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900 sm:flex-row sm:items-center">
          <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600" />
          <div className="flex-1">
            <div className="font-bold">Sách chưa có EPUB nguồn</div>
            <div className="mt-0.5 text-amber-800">Cấu hình sản xuất và thumbnail vẫn được giữ. Upload EPUB mới để tạo lại mục lục và patch.</div>
          </div>
          <Button type="button" size="sm" onClick={() => setSourceOpen(true)}>
            <UploadCloud className="h-3.5 w-3.5" /> Chọn EPUB mới
          </Button>
        </div>
      )}

      {Boolean(data.last_error) && (
        <div className="flex items-start gap-3 rounded-md border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
          <div className="min-w-0">
            <div className="font-bold">Lỗi xử lý gần nhất</div>
            <div className="mt-1 break-words font-mono">
              {String(
                (data.last_error as { detail?: string; message?: string }).detail ||
                  (data.last_error as { message?: string }).message ||
                  JSON.stringify(data.last_error)
              )}
            </div>
          </div>
        </div>
      )}

      <div className="grid grid-cols-3 gap-2 sm:gap-3 lg:grid-cols-6">
        {tiles.map(({ icon: Icon, value, label, accent, danger }) => (
          <Card key={label} className="shadow-none">
            <CardContent className="flex items-center gap-2.5 p-3 sm:gap-3 sm:p-4">
              <Icon
                className={cn(
                  "h-4 w-4 shrink-0",
                  danger ? "text-red-600" : accent ? "text-emerald-600" : "text-primary"
                )}
              />
              <div className="min-w-0">
                <div className="font-mono text-lg font-bold leading-none">{value}</div>
                <div className="mt-1 truncate text-[11px] text-muted-foreground">{label}</div>
              </div>
            </CardContent>
          </Card>
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <TabBar<MainTab>
          className="min-w-0 flex-1"
          value={tab}
          onChange={setTab}
          tabs={[
            { value: "patches", label: "Patches & Export", badge: patches.length },
            { value: "build", label: "Xây dựng" },
            { value: "chapters", label: "Mục lục", badge: data.chapters.length },
            { value: "thumbnail", label: "Thumbnail" },
            { value: "ai", label: "AI" },
          ]}
        />
        <div className="flex shrink-0 items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={!stats.hasYoutube || Boolean(running)}
            title="Dựng lại description từ cấu hình và cập nhật lên các video đã đăng"
            onClick={openDescriptionUpdate}
          >
            <FileText className="h-3.5 w-3.5" /> Description
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={!patches.length || Boolean(running)}
            title="Dò tên video YouTube đã upload và gắn lại URL video với patch tương ứng"
            onClick={() => setYoutubeRemapOpen(true)}
          >
            <Link2 className="h-3.5 w-3.5" /> Mapping YouTube
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={() => openConfig("audio")}>
            <Settings className="h-3.5 w-3.5" /> Cấu hình
          </Button>
        </div>
      </div>

      {tab === "patches" && (
        <div className="space-y-5">
          <PatchesPanel
            bookId={bookId}
            patches={patches}
            chapters={data.chapters}
            pipelines={pipeline?.pipelines || {}}
            selectedIds={selectedIds}
            onSelectionChange={setSelectedIds}
            onOpenPatch={openPatch}
            onMessage={showToast}
            onRefresh={refresh}
            onBusyChange={setBusy}
            chapterAudio={chapterAudio.summary}
          />
          <ExportPanel
            bookId={bookId}
            patches={patches}
            selectedIds={selectedIds}
            accounts={exports.accounts}
            syncTargets={exports.sync_targets}
            kaggleAccounts={exports.kaggle_accounts}
            settings={exportSettings}
            onSettingsChange={updateExportSettings}
            ttsModels={exportTtsOptions.ttsModels}
            voiceOptions={exportTtsOptions.voiceOptions}
            onMessage={showToast}
            onRefresh={refresh}
            onBusyChange={setBusy}
          />
          <TextBundlePanel
            bookId={bookId}
            bookTitle={data.book.title}
            onMessage={showToast}
            onRefresh={refresh}
            onBusyChange={setBusy}
          />
        </div>
      )}

      {tab === "build" && (
        <BuildPanel
          bookId={bookId}
          chapters={data.chapters}
          defaultPatchSize={data.book.patch_size}
          failedCount={stats.failed}
          onMessage={showToast}
          onRefresh={refresh}
          onBusyChange={setBusy}
        />
      )}

      {tab === "chapters" && (
        <ChaptersPanel
          bookId={bookId}
          chapters={data.chapters}
          audio={chapterAudio.summary}
          onAudioChanged={onChapterAudioChanged}
          onMessage={showToast}
          report={chapterVal.report}
          loading={chapterVal.loading}
          onAnalyze={chapterVal.reload}
          onOpenChapter={openChapter}
          onOpenNormalize={() => setNormalizeOpen(true)}
          onReimport={() => setReimportOpen(true)}
          canReimport={hasBookSource}
          onUploadChunks={() => setChunkUploadOpen(true)}
        />
      )}

      {tab === "thumbnail" && (
        <OverlayEditor
          bookId={bookId}
          bookTitle={data.book.title}
          patchIds={patchIds}
          onMessage={showToast}
          onSaved={refresh}
          vaultPanel={<VaultThumbsPanel bookId={bookId} onMessage={showToast} />}
        />
      )}

      {tab === "ai" && (
        <AiPanel bookId={bookId} onMessage={showToast} onSaved={refresh} />
      )}

      {/* Thanh hành động theo lựa chọn: chỉ hiện khi có patch được chọn. */}
      {selectedIds.length > 0 && (
        <div className="fixed inset-x-0 bottom-0 z-40 border-t border-border bg-card/95 backdrop-blur-sm md:left-64">
          <div className="mx-auto flex max-w-7xl items-center gap-2 overflow-x-auto px-4 py-2.5 sm:px-6 lg:px-8">
            <span className="shrink-0 text-xs font-medium">{selectionLabel}</span>
            <Button variant="ghost" size="sm" className="shrink-0" onClick={() => setSelectedIds([])}>
              Bỏ chọn
            </Button>
            <div className="ml-auto flex shrink-0 items-center gap-2">
              <Button size="sm" disabled={Boolean(running)} onClick={() => runBatch("audio")}>
                <Mic className="h-3.5 w-3.5" /> Âm thanh
              </Button>
              <Button size="sm" variant="outline" disabled={Boolean(running)} onClick={() => runBatch("video")}>
                <Film className="h-3.5 w-3.5" /> Video
              </Button>
              <Button size="sm" variant="outline" disabled={Boolean(running)} onClick={() => runBatch("youtube")}>
                <Video className="h-3.5 w-3.5" /> YouTube
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={Boolean(running)}
                title="Cập nhật description của các video đã đăng trong lựa chọn"
                onClick={openDescriptionUpdate}
              >
                <FileText className="h-3.5 w-3.5" /> Description
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={Boolean(running) || resettingVoices || !selectedVoiceOverrides.length}
                title="Xóa giọng riêng của các patch đã chọn để kế thừa cấu hình sách"
                onClick={() => setResetVoiceTargets(selectedVoiceOverrides.map((patch) => patch.id))}
              >
                <RotateCcw className="h-3.5 w-3.5" /> Reset giọng
              </Button>
              <Button size="sm" variant="outline" disabled={Boolean(running)} onClick={() => setDeleteOpen(true)}>
                <Trash2 className="h-3.5 w-3.5" /> Xóa
              </Button>
            </div>
          </div>
        </div>
      )}

      <DeletePatchDialog
        bookId={bookId}
        patchIds={selectedIds}
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        onMessage={showToast}
        onDeleted={refresh}
      />
      <Dialog
        open={resetVoiceTargets.length > 0}
        onOpenChange={(open) => {
          if (!open && !resettingVoices) setResetVoiceTargets([]);
        }}
      >
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Reset giọng riêng của {resetVoiceTargets.length} patch?</DialogTitle>
            <DialogDescription>
              Các patch này sẽ kế thừa model và giọng đọc từ cấu hình sách trong lần tạo audio tiếp theo.
              Audio/video đã tạo sẽ không bị xóa hoặc thay đổi.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" disabled={resettingVoices} onClick={() => setResetVoiceTargets([])}>
              Hủy
            </Button>
            <Button disabled={resettingVoices} onClick={resetPatchVoices}>
              <RotateCcw className="h-3.5 w-3.5" /> {resettingVoices ? "Đang reset..." : "Reset về theo sách"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <PatchPreviewDialog

        bookId={bookId}
        patch={previewPatch}
        chapters={data.chapters}
        open={previewOpen}
        onOpenChange={setPreviewOpen}
        onMessage={showToast}
        data={data}
        defaultModelId={settings.modelId}
        defaultVoiceId={settings.voiceId}
      />

      <DescriptionUpdateDialog
        bookId={bookId}
        patchIds={descriptionTargets}
        open={descriptionTargets.length > 0}
        onOpenChange={(open) => !open && setDescriptionTargets([])}
        onDone={refresh}
      />

      <YoutubeRemapDialog
        bookId={bookId}
        open={youtubeRemapOpen}
        onOpenChange={setYoutubeRemapOpen}
        onDone={refresh}
      />

      <BatchRunDialog
        kind={batchKind}
        targets={batchTargets.length}
        existingTargets={batchTargets.filter(
          (patchId) => pipeline?.pipelines[String(patchId)]?.video_status === "done"
        ).length}
        publishedTargets={batchTargets.filter(
          (patchId) => pipeline?.pipelines[String(patchId)]?.can_force_new
        ).length}
        skippedTargets={batchSkipped}
        overrideCount={
          batchKind === "audio"
            ? batchTargets.filter((patchId) => {
                const patch = patches.find((item) => item.id === patchId);
                return patch?.tts_model || patch?.tts_voice_id;
              }).length
            : 0
        }
        automation={automation}
        onAutomationChange={(patch) => setAutomation((current) => ({ ...current, ...patch }))}
        open={batchOpen}
        onOpenChange={setBatchOpen}
        onConfirm={batchKind === "audio" ? confirmBatchTts : confirmBatchVideo}
        running={Boolean(running)}
      />

      <Dialog open={renameOpen} onOpenChange={setRenameOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Đổi tên sách</DialogTitle>
            <DialogDescription>Tên mới sẽ được dùng cho metadata và các bước xuất bản tiếp theo.</DialogDescription>
          </DialogHeader>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void renameBook();
            }}
            className="space-y-4"
          >
            <Input
              autoFocus
              value={bookTitle}
              onChange={(event) => setBookTitle(event.target.value)}
              aria-label="Tên sách"
              placeholder="Nhập tên sách"
            />
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setRenameOpen(false)} disabled={renaming}>
                Hủy
              </Button>
              <Button type="submit" disabled={!bookTitle.trim() || renaming}>
                {renaming ? "Đang lưu..." : "Lưu tên"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog
        open={sourceOpen}
        onOpenChange={(open) => {
          if (sourceBusy) return;
          setSourceOpen(open);
          if (!open) setSourceFile(undefined);
        }}
      >
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>{hasBookSource ? "Gỡ EPUB gốc" : "Upload EPUB mới"}</DialogTitle>
            <DialogDescription>
              {hasBookSource
                ? "Thao tác này xóa EPUB, mục lục, patch và các đầu ra audio/video của patch. Cấu hình sản xuất, branding, overlay và artwork thumbnail của sách vẫn được giữ lại."
                : "EPUB mới sẽ được nạp vào chính hồ sơ sách này. Tên đã chỉnh, cấu hình sản xuất và thumbnail hiện tại không bị thay đổi."}
            </DialogDescription>
          </DialogHeader>

          {hasBookSource ? (
            <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-800">
              <div className="font-semibold">Dữ liệu sẽ bị xóa vĩnh viễn</div>
              <div className="mt-1 break-all font-mono text-[11px]">{data.book.original_filename}</div>
              <div className="mt-1">{data.chapters.length} chương · {patches.length} patch</div>
            </div>
          ) : (
            <label className="flex cursor-pointer flex-col items-center gap-3 rounded-md border-2 border-dashed border-border bg-muted/20 px-5 py-7 text-center transition-colors hover:border-primary/60">
              <UploadCloud className="h-8 w-8 text-primary" />
              <span className="text-sm font-semibold">{sourceFile ? sourceFile.name : "Chọn tệp EPUB từ máy"}</span>
              <span className="text-[11px] text-muted-foreground">
                {sourceFile ? `${(sourceFile.size / 1024 / 1024).toFixed(2)} MB` : "Chỉ hỗ trợ định dạng .epub"}
              </span>
              <input
                type="file"
                accept=".epub,application/epub+zip"
                className="hidden"
                disabled={Boolean(sourceBusy)}
                onChange={(event) => setSourceFile(event.target.files?.[0])}
              />
            </label>
          )}

          <DialogFooter>
            <Button type="button" variant="outline" disabled={Boolean(sourceBusy)} onClick={() => setSourceOpen(false)}>
              Hủy
            </Button>
            {hasBookSource ? (
              <Button type="button" variant="destructive" disabled={Boolean(sourceBusy)} onClick={deleteBookSource}>
                <Trash2 className="h-3.5 w-3.5" /> {sourceBusy === "delete" ? "Đang xóa..." : "Xóa EPUB và patch"}
              </Button>
            ) : (
              <Button type="button" disabled={!sourceFile || Boolean(sourceBusy)} onClick={uploadBookSource}>
                <UploadCloud className="h-3.5 w-3.5" /> {sourceBusy === "upload" ? "Đang tải..." : "Upload EPUB"}
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={reimportOpen}
        onOpenChange={(open) => {
          if (reimporting) return;
          setReimportOpen(open);
        }}
      >
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Xóa &amp; nạp lại mục lục</DialogTitle>
            <DialogDescription>
              Đọc lại chương từ chính EPUB đang lưu của sách này. Mọi chỉnh sửa nội dung chương, chuẩn hoá tiêu đề và
              đánh dấu loại trừ sẽ mất. EPUB, cấu hình sản xuất, branding và thumbnail được giữ nguyên.
            </DialogDescription>
          </DialogHeader>

          <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-800">
            <div className="font-semibold">Patch và đầu ra của patch cũng bị xóa</div>
            <div className="mt-1">
              Patch tham chiếu chương theo số thứ tự nên không thể giữ lại sau khi nạp lại: {patches.length} patch cùng
              audio/video đã dựng sẽ bị xóa.
            </div>
            <div className="mt-1 break-all font-mono text-[11px]">{data.book.original_filename}</div>
          </div>

          <DialogFooter>
            <Button type="button" variant="outline" disabled={reimporting} onClick={() => setReimportOpen(false)}>
              Hủy
            </Button>
            <Button type="button" variant="destructive" disabled={reimporting} onClick={reimportChapters}>
              <RotateCcw className="h-3.5 w-3.5" /> {reimporting ? "Đang nạp lại..." : "Xóa và nạp lại"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ChunkFolderUploadDialog
        bookId={bookId}
        chapters={data.chapters}
        maxChars={settings.maxChars}
        open={chunkUploadOpen}
        onOpenChange={setChunkUploadOpen}
        onMessage={showToast}
        onChanged={onChapterAudioChanged}
      />

      <ConfigDialog
        bookId={bookId}
        open={configOpen}
        onOpenChange={setConfigOpen}
        tab={configTab}
        onTabChange={setConfigTab}
        settings={settings}
        onSettingsChange={updateSettings}
        normalization={normalization}
        onNormalizationChange={(patch) => setNormalization((current) => ({ ...current, ...patch }))}
        onNormalizationSaved={refresh}
        chapterCount={data.chapters.length}
        ttsModels={ttsModels}
        voiceOptions={voiceOptions}
         voiceClipPath={data.book.voice_clip_path}
         onMessage={showToast}
         patchIds={patchIds}
         onSaved={refresh}
       />

      <ChapterDialog
        bookId={bookId}
        chapterIndex={chapterIndex}
        chapterCount={data.chapters.length}
        open={chapterOpen}
        onOpenChange={setChapterOpen}
        onChapterIndexChange={setChapterIndex}
        onMessage={showToast}
        onSaved={onChapterSaved}
        onAudioChanged={onChapterAudioChanged}
        initialTab={chapterTab}
      />

      <TitleNormalizeDialog
        bookId={bookId}
        open={normalizeOpen}
        onOpenChange={setNormalizeOpen}
        onMessage={showToast}
        onOpenChapter={openChapter}
        onApplied={onChapterSaved}
      />
    </div>
  );
}
