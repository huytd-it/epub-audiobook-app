import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, Clapperboard, Loader2, RefreshCw, Search, Shuffle, Upload, X } from "lucide-react";
import { api, postJson } from "@/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { confirmDialog } from "@/components/ui/confirm";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { CheckField, fieldClass } from "./parts";
import { errorText } from "./types";

type VaultVideo = {
  asset_id: number;
  post_id: number;
  title: string;
  author: string;
  poster_id: number;
  used_books: Array<{ id: number; title: string }>;
  used_here: boolean;
};
type VideoInfo = { width?: number; height?: number; duration?: number; vertical: boolean; low_res: boolean };
type PatchRow = {
  id: number;
  episode: number;
  name: string;
  is_first: boolean;
  image_id: number | null;
  source_title: string;
  source_author: string;
  uploaded: boolean;
  needs_push: boolean;
  version: string;
};
type Overview = {
  patches: PatchRow[];
  pool: { total: number; free: number; sources: number };
  job: null | {
    id: number;
    status: string;
    phase: string | null;
    progress_current: number | null;
    progress_total: number | null;
    error_message: string | null;
    result: null | { assigned?: number; missing?: number; pushed?: number; push_failed?: number };
  };
};

const PAGE = 48;
const ACTIVE = new Set(["pending", "running", "cancelling"]);
const PHASES: Record<string, string> = {
  vault: "Đang lấy khung hình",
  render: "Đang tạo thumbnail",
  youtube: "Đang cập nhật YouTube",
};

function VaultPicker({ bookId, open, onOpenChange, onPick }: {
  bookId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onPick: (videos: VaultVideo[]) => void;
}) {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<VaultVideo[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [picked, setPicked] = useState<Map<number, VaultVideo>>(new Map());
  const [infos, setInfos] = useState<Record<number, VideoInfo>>({});
  const requestId = useRef(0);

  const load = useCallback(async (q: string, offset: number) => {
    const current = ++requestId.current;
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams({ q, offset: String(offset), limit: String(PAGE), book_id: bookId });
      const page = await api<{ total: number; items: VaultVideo[] }>(`/api/mediavault/videos?${params}`);
      if (current !== requestId.current) return;
      setItems((prev) => (offset ? [...prev, ...page.items] : page.items));
      setTotal(page.total);
    } catch (err) {
      if (current === requestId.current) setError(errorText(err));
    } finally {
      if (current === requestId.current) setLoading(false);
    }
  }, [bookId]);

  useEffect(() => {
    if (!open) return;
    const timer = window.setTimeout(() => void load(query, 0), query ? 300 : 0);
    return () => window.clearTimeout(timer);
  }, [open, query, load]);

  useEffect(() => {
    if (open) setPicked(new Map());
  }, [open]);

  const toggle = (video: VaultVideo) => {
    setPicked((prev) => {
      const next = new Map(prev);
      if (next.has(video.asset_id)) next.delete(video.asset_id);
      else next.set(video.asset_id, video);
      return next;
    });
    // Kích thước chỉ đọc khi chọn: MediaVault phải mở file để biết.
    if (!infos[video.asset_id]) {
      api<VideoInfo>(`/api/mediavault/assets/${video.asset_id}/info`)
        .then((info) => setInfos((prev) => ({ ...prev, [video.asset_id]: info })))
        .catch(() => undefined);
    }
  };

  const vertical = [...picked.keys()].filter((id) => infos[id]?.vertical).length;
  const lowRes = [...picked.keys()].filter((id) => infos[id]?.low_res).length;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[88vh] w-[calc(100%-2rem)] max-w-5xl flex-col">
        <DialogHeader>
          <DialogTitle>Chọn video từ Vault</DialogTitle>
          <DialogDescription className="sr-only">Chọn các video để lấy khung hình làm thumbnail</DialogDescription>
        </DialogHeader>
        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
          <input
            className={cn(fieldClass, "pl-9")}
            value={query}
            placeholder="Tìm tiêu đề, tác giả"
            aria-label="Tìm video trong Vault"
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
        <div className="min-h-[240px] flex-1 overflow-y-auto">
          {error ? (
            <div className="space-y-3 py-12 text-center text-sm text-destructive">
              <p>{error}</p>
              <Button size="sm" variant="outline" onClick={() => void load(query, 0)}>Thử lại</Button>
            </div>
          ) : !items.length ? (
            <p className="py-12 text-center text-sm text-muted-foreground">
              {loading ? "Đang tải..." : "Không có video nào"}
            </p>
          ) : (
            <div className="grid grid-cols-2 gap-3 p-0.5 sm:grid-cols-3 lg:grid-cols-4">
              {items.map((video) => {
                const active = picked.has(video.asset_id);
                const info = infos[video.asset_id];
                return (
                  <button
                    key={video.asset_id}
                    type="button"
                    aria-pressed={active}
                    title={video.title}
                    onClick={() => toggle(video)}
                    className={cn(
                      "overflow-hidden rounded-md border text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                      active ? "border-primary ring-1 ring-primary" : "border-border hover:border-primary/50"
                    )}
                  >
                    <span className="relative block aspect-video bg-muted">
                      <img
                        src={`/api/mediavault/assets/${video.poster_id}/thumb?w=360`}
                        alt=""
                        loading="lazy"
                        className="h-full w-full object-cover"
                      />
                      {active && (
                        <span className="absolute right-1.5 top-1.5 rounded-full bg-primary p-1 text-primary-foreground">
                          <Check className="h-3 w-3" />
                        </span>
                      )}
                      <span className="absolute bottom-1 left-1 flex gap-1 text-[10px] font-medium text-white">
                        {info?.vertical && <span className="rounded-sm bg-amber-700 px-1">Dọc</span>}
                        {info?.low_res && <span className="rounded-sm bg-amber-700 px-1">Nét thấp</span>}
                        {video.used_books.length > 0 && (
                          <span
                            className="rounded-sm bg-black/70 px-1"
                            title={video.used_books.map((book) => book.title).join(", ")}
                          >
                            {video.used_here ? "Đã dùng ở sách này" : "Đã dùng ở sách khác"}
                          </span>
                        )}
                      </span>
                    </span>
                    <span className="block space-y-0.5 p-2">
                      <span className="line-clamp-2 text-xs font-medium">{video.title || "Không có tiêu đề"}</span>
                      <span className="block truncate text-[11px] text-muted-foreground">{video.author}</span>
                    </span>
                  </button>
                );
              })}
            </div>
          )}
          {!error && items.length > 0 && items.length < total && (
            <div className="py-3 text-center">
              <Button size="sm" variant="outline" disabled={loading} onClick={() => void load(query, items.length)}>
                {loading ? "Đang tải..." : "Tải thêm"}
              </Button>
            </div>
          )}
        </div>
        {(vertical > 0 || lowRes > 0) && (
          <p className="text-xs text-amber-700" role="status">
            {[
              vertical > 0 && `${vertical} video dọc sẽ bị cắt mất phần trên và dưới`,
              lowRes > 0 && `${lowRes} video độ phân giải thấp, thumbnail có thể mờ`,
            ].filter(Boolean).join(" · ")}
          </p>
        )}
        <DialogFooter className="gap-2">
          <Button variant="outline" size="sm" onClick={() => onOpenChange(false)}>Hủy</Button>
          <Button size="sm" disabled={!picked.size} onClick={() => onPick([...picked.values()])}>
            Dùng {picked.size || ""} video
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Thumbnail riêng cho từng tập, lấy khung hình từ video trong MediaVault. */
export function VaultThumbsPanel({ bookId, onMessage }: {
  bookId: string;
  onMessage: (message: string) => void;
}) {
  const [data, setData] = useState<Overview>();
  const [loadError, setLoadError] = useState("");
  const [pickerOpen, setPickerOpen] = useState(false);
  const [videos, setVideos] = useState<VaultVideo[]>([]);
  const [onlyMissing, setOnlyMissing] = useState(true);
  const [includeUploaded, setIncludeUploaded] = useState(true);
  const [pushYoutube, setPushYoutube] = useState(true);
  const [busy, setBusy] = useState<string>("");

  const load = useCallback(async () => {
    try {
      setData(await api<Overview>(`/books/${bookId}/vault-thumbs`));
      setLoadError("");
    } catch (error) {
      setLoadError(errorText(error));
    }
  }, [bookId]);

  useEffect(() => { void load(); }, [load]);

  const running = Boolean(data?.job && ACTIVE.has(data.job.status));
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => void load(), 2500);
    return () => window.clearInterval(timer);
  }, [running, load]);

  const targets = useMemo(() => (data?.patches || []).filter((patch) =>
    !patch.is_first && (!onlyMissing || patch.image_id == null) && (includeUploaded || !patch.uploaded)
  ), [data, onlyMissing, includeUploaded]);
  const uploadedTargets = targets.filter((patch) => patch.uploaded).length;
  const needsPush = (data?.patches || []).filter((patch) => patch.needs_push);

  const generate = async () => {
    if (uploadedTargets > 0 && pushYoutube) {
      const confirmed = await confirmDialog({
        title: `Đổi thumbnail ${uploadedTargets} video đã đăng?`,
        message: "Thumbnail hiện tại trên YouTube sẽ bị thay.",
        kind: "warning",
        confirmLabel: "Tạo và cập nhật",
      });
      if (!confirmed) return;
    }
    setBusy("generate");
    try {
      const result = await postJson<{ targets: number; videos: number }>(`/books/${bookId}/vault-thumbs/generate`, {
        asset_ids: videos.map((video) => video.asset_id),
        only_missing: onlyMissing,
        include_uploaded: includeUploaded,
        push_youtube: pushYoutube,
      });
      onMessage(`Đang tạo thumbnail cho ${result.targets} tập từ ${result.videos} video.`);
      setVideos([]);
      await load();
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setBusy("");
    }
  };

  const change = async (patch: PatchRow, action: "next" | "clear") => {
    setBusy(`patch:${patch.id}`);
    try {
      await postJson(`/books/${bookId}/patches/${patch.id}/vault-thumb`, { action });
      await load();
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setBusy("");
    }
  };

  const push = async () => {
    const confirmed = await confirmDialog({
      title: `Cập nhật thumbnail ${needsPush.length} video trên YouTube?`,
      kind: "warning",
      confirmLabel: "Cập nhật",
    });
    if (!confirmed) return;
    setBusy("push");
    try {
      const result = await postJson<{ pushed: number; failed: Array<{ episode: number; error: string }> }>(
        `/books/${bookId}/vault-thumbs/push`, {}
      );
      onMessage(result.failed.length
        ? `Đã cập nhật ${result.pushed} video, lỗi ${result.failed.length}: tập ${result.failed[0].episode} — ${result.failed[0].error}`
        : `Đã cập nhật thumbnail ${result.pushed} video.`);
      await load();
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setBusy("");
    }
  };

  const job = data?.job;
  return (
    <Card>
      <CardContent className="space-y-4 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-sm font-semibold">Thumbnail từng tập từ Vault</div>
          <div className="flex flex-wrap gap-2">
            {needsPush.length > 0 && (
              <Button size="sm" variant="outline" disabled={Boolean(busy) || running} onClick={() => void push()}>
                {busy === "push" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                Cập nhật lên YouTube ({needsPush.length})
              </Button>
            )}
            <Button size="sm" variant={videos.length ? "outline" : "default"} disabled={running} onClick={() => setPickerOpen(true)}>
              <Clapperboard className="h-3.5 w-3.5" /> Chọn video
            </Button>
          </div>
        </div>

        {loadError && (
          <div className="flex items-center gap-2 text-xs text-destructive">
            {loadError}
            <Button size="sm" variant="ghost" onClick={() => void load()}><RefreshCw className="h-3.5 w-3.5" /> Thử lại</Button>
          </div>
        )}

        {videos.length > 0 && (
          <div className="space-y-3 rounded-md border border-border p-3">
            <div className="flex flex-wrap gap-2">
              {videos.map((video) => (
                <div key={video.asset_id} className="relative h-14 w-24 overflow-hidden rounded border border-border bg-muted" title={video.title}>
                  <img src={`/api/mediavault/assets/${video.poster_id}/thumb?w=200`} alt="" className="h-full w-full object-cover" />
                  <button
                    type="button"
                    aria-label={`Bỏ ${video.title || "video"}`}
                    className="absolute right-0.5 top-0.5 rounded bg-black/65 p-1 text-white hover:bg-black"
                    onClick={() => setVideos((prev) => prev.filter((item) => item.asset_id !== video.asset_id))}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </div>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
              <CheckField label="Chỉ tập chưa có ảnh Vault" checked={onlyMissing} onChange={setOnlyMissing} />
              <CheckField label="Gồm cả tập đã đăng" checked={includeUploaded} onChange={setIncludeUploaded} />
              <CheckField label="Cập nhật luôn trên YouTube" checked={pushYoutube && includeUploaded} disabled={!includeUploaded} onChange={setPushYoutube} />
              <Button size="sm" className="ml-auto" disabled={!targets.length || Boolean(busy) || running} onClick={() => void generate()}>
                {busy === "generate" && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                Tạo thumbnail cho {targets.length} tập
              </Button>
            </div>
          </div>
        )}

        {running && job && (
          <div className="flex items-center gap-2 text-xs" role="status">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            {PHASES[job.phase || ""] || "Đang chờ"}
            {job.progress_total ? ` ${job.progress_current ?? 0}/${job.progress_total}` : ""}
          </div>
        )}
        {!running && job?.status === "failed" && (
          <p className="text-xs text-destructive">Lượt gần nhất lỗi: {job.error_message || "không rõ"}</p>
        )}
        {!running && job?.status === "done" && Boolean(job.result?.missing || job.result?.push_failed) && (
          <p className="text-xs text-amber-700">
            {[
              job.result?.missing && `Thiếu ảnh cho ${job.result.missing} tập, hãy chọn thêm video`,
              job.result?.push_failed && `${job.result.push_failed} video chưa cập nhật được trên YouTube`,
            ].filter(Boolean).join(" · ")}
          </p>
        )}

        {data && (
          <div className="grid max-h-[640px] grid-cols-2 gap-3 overflow-y-auto p-0.5 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
            {data.patches.map((patch) => {
              const working = busy === `patch:${patch.id}`;
              return (
                <div key={patch.id} className="overflow-hidden rounded-md border border-border">
                  <div className="relative aspect-video bg-muted">
                    <img
                      src={`/books/${bookId}/patches/${patch.id}/thumbnail?v=${encodeURIComponent(patch.version || "")}`}
                      alt={`Thumbnail tập ${patch.episode}`}
                      loading="lazy"
                      className={cn("h-full w-full object-cover", working && "opacity-50")}
                    />
                    {working && <Loader2 className="absolute left-1/2 top-1/2 h-5 w-5 -translate-x-1/2 -translate-y-1/2 animate-spin" />}
                  </div>
                  <div className="flex h-9 items-center gap-1 px-2 text-xs">
                    <span className="min-w-0 flex-1 truncate" title={patch.source_title || patch.name}>
                      Tập {patch.episode}
                      <span className="text-muted-foreground">
                        {patch.is_first ? " · ảnh chính" : patch.needs_push ? " · chưa lên YouTube" : patch.uploaded ? " · đã đăng" : ""}
                      </span>
                    </span>
                    {patch.image_id != null && (
                      <>
                        <Button
                          size="icon" variant="ghost" className="h-7 w-7" title="Đổi ảnh khác"
                          aria-label={`Đổi ảnh tập ${patch.episode}`}
                          disabled={Boolean(busy) || running} onClick={() => void change(patch, "next")}
                        >
                          <Shuffle className="h-3.5 w-3.5" />
                        </Button>
                        <Button
                          size="icon" variant="ghost" className="h-7 w-7" title="Về ảnh chung"
                          aria-label={`Bỏ ảnh Vault tập ${patch.episode}`}
                          disabled={Boolean(busy) || running} onClick={() => void change(patch, "clear")}
                        >
                          <X className="h-3.5 w-3.5" />
                        </Button>
                      </>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </CardContent>
      <VaultPicker
        bookId={bookId}
        open={pickerOpen}
        onOpenChange={setPickerOpen}
        onPick={(picked) => {
          setVideos(picked);
          setPickerOpen(false);
        }}
      />
    </Card>
  );
}
