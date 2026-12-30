import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, Clapperboard, Loader2, RefreshCw, Search, Shuffle, Upload, X } from "lucide-react";
import { api, postJson } from "@/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { confirmDialog } from "@/components/ui/confirm";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { useThumbnailEpoch, versionQuery } from "./PatchThumbnail";
import { CheckField, fieldClass, selectClass } from "./parts";
import { errorText } from "./types";

type VideoInfo = { width?: number; height?: number; duration?: number; vertical: boolean; low_res: boolean };
type VaultVideo = {
  asset_id: number;
  video_asset_ids: number[];
  info: VideoInfo | null;
  post_id: number;
  title: string;
  author: string;
  poster_id: number;
  used_books: Array<{ id: number; title: string }>;
  used_here: boolean;
};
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
type PoolItem = {
  id: number;
  source_key: string;
  source_title: string;
  source_author: string;
  frame_no: number;
  width: number;
  height: number;
  is_current: boolean;
  assigned_here: boolean;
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
const CANDIDATE_MULTIPLIERS = [2, 3, 6, 12] as const;
type CandidateMultiplier = (typeof CANDIDATE_MULTIPLIERS)[number];
const PHASES: Record<string, string> = {
  vault: "Đang lấy khung hình",
  render: "Đang tạo thumbnail",
  youtube: "Đang cập nhật YouTube",
};

type VaultFilters = { usage: string; orientation: string; quality: string; platform: string; author: string; keyword: string };
type Facet = { value: string; label: string; count: number };
type VaultFacets = { platforms: Facet[]; authors: Facet[]; keywords: Facet[] };
type SelectOption = readonly [value: string, label: string];

const NO_FILTERS: VaultFilters = { usage: "", orientation: "", quality: "", platform: "", author: "", keyword: "" };
const PLATFORMS: Record<string, string> = { dy: "Douyin", bili: "Bilibili" };
const VAULT_SORTS: SelectOption[] = [
  ["newest", "Mới tải trước"],
  ["oldest", "Cũ trước"],
  ["published", "Mới đăng trước"],
  ["least_used", "Ít dùng trước"],
  ["sharpest", "Nét nhất trước"],
  ["longest", "Dài nhất trước"],
  ["largest", "Nặng nhất trước"],
  ["title", "Tiêu đề A–Z"],
];

/** Giữ mục đang chọn trong danh sách kể cả khi từ khoá tìm làm nó không còn video nào. */
function facetOptions(all: string, facets: Facet[], selected: string, names: Record<string, string> = {}): SelectOption[] {
  const options: SelectOption[] = facets.map((f) => [f.value, `${names[f.value] || f.label} (${f.count})`]);
  if (selected && !facets.some((f) => f.value === selected)) options.push([selected, `${names[selected] || "Đang chọn"} (0)`]);
  return [["", all], ...options];
}

function FilterSelect({ label, value, options, onChange }: {
  label: string;
  value: string;
  options: SelectOption[];
  onChange: (value: string) => void;
}) {
  return (
    <select
      className={cn(selectClass, "h-8 w-auto max-w-44 px-2 text-xs", value && "border-primary text-primary")}
      value={value}
      aria-label={label}
      onChange={(event) => onChange(event.target.value)}
    >
      {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
    </select>
  );
}

const durationText = (seconds: number) => {
  const total = Math.round(seconds);
  const [h, m, s] = [Math.floor(total / 3600), Math.floor((total % 3600) / 60), total % 60];
  return `${h ? `${h}:${String(m).padStart(2, "0")}` : m}:${String(s).padStart(2, "0")}`;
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
  const [sort, setSort] = useState("newest");
  const [filters, setFilters] = useState<VaultFilters>(NO_FILTERS);
  const [facets, setFacets] = useState<VaultFacets>({ platforms: [], authors: [], keywords: [] });
  const requestId = useRef(0);
  const filtered = Object.values(filters).some(Boolean);
  const setFilter = (key: keyof VaultFilters, value: string) => setFilters((prev) => ({ ...prev, [key]: value }));

  const load = useCallback(async (q: string, offset: number) => {
    const current = ++requestId.current;
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams({ q, sort, ...filters, offset: String(offset), limit: String(PAGE), book_id: bookId });
      const page = await api<{ total: number; items: VaultVideo[]; facets: VaultFacets }>(`/api/mediavault/videos?${params}`);
      if (current !== requestId.current) return;
      setItems((prev) => (offset ? [...prev, ...page.items] : page.items));
      setTotal(page.total);
      setFacets(page.facets);
      const known = page.items.flatMap((video) => (video.info ? [[video.asset_id, video.info] as const] : []));
      if (known.length) setInfos((prev) => ({ ...prev, ...Object.fromEntries(known) }));
    } catch (err) {
      if (current === requestId.current) setError(errorText(err));
    } finally {
      if (current === requestId.current) setLoading(false);
    }
  }, [bookId, sort, filters]);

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
        <div className="space-y-2">
          <div className="flex gap-2">
            <div className="relative min-w-0 flex-1">
              <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
              <input
                className={cn(fieldClass, "pl-9")}
                value={query}
                placeholder="Tìm tiêu đề, tác giả"
                aria-label="Tìm video trong Vault"
                onChange={(event) => setQuery(event.target.value)}
              />
            </div>
            <select
              className={cn(selectClass, "w-40 shrink-0 sm:w-48")}
              value={sort}
              aria-label="Sắp xếp video"
              onChange={(event) => setSort(event.target.value)}
            >
              {VAULT_SORTS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </div>
          <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Lọc video">
            <FilterSelect label="Mức sử dụng" value={filters.usage} onChange={(value) => setFilter("usage", value)}
              options={[["", "Mọi video"], ["unused", "Chưa dùng ở sách nào"], ["unused_here", "Chưa dùng ở sách này"], ["used_here", "Đã dùng ở sách này"]]} />
            <FilterSelect label="Khung hình" value={filters.orientation} onChange={(value) => setFilter("orientation", value)}
              options={[["", "Ngang và dọc"], ["landscape", "Video ngang"], ["portrait", "Video dọc"]]} />
            <FilterSelect label="Độ nét" value={filters.quality} onChange={(value) => setFilter("quality", value)}
              options={[["", "Mọi độ nét"], ["hd", "Từ 720p"]]} />
            {(facets.platforms.length > 1 || filters.platform) && (
              <FilterSelect label="Nền tảng" value={filters.platform} onChange={(value) => setFilter("platform", value)}
                options={facetOptions("Mọi nền tảng", facets.platforms, filters.platform, PLATFORMS)} />
            )}
            {(facets.authors.length > 1 || filters.author) && (
              <FilterSelect label="Tác giả" value={filters.author} onChange={(value) => setFilter("author", value)}
                options={facetOptions("Mọi tác giả", facets.authors, filters.author)} />
            )}
            {(facets.keywords.length > 0 || filters.keyword) && (
              <FilterSelect label="Từ khoá" value={filters.keyword} onChange={(value) => setFilter("keyword", value)}
                options={facetOptions("Mọi từ khoá", facets.keywords, filters.keyword)} />
            )}
            {filtered && (
              <Button type="button" size="sm" variant="ghost" onClick={() => setFilters(NO_FILTERS)}>
                <X className="h-3.5 w-3.5" /> Xoá lọc
              </Button>
            )}
            <span className="ml-auto flex items-center gap-1.5 text-xs text-muted-foreground" role="status">
              {loading && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              {loading ? "Đang tải..." : !error && `${total} video`}
            </span>
          </div>
        </div>
        <div className="min-h-[240px] flex-1 overflow-y-auto">
          {error ? (
            <div className="space-y-3 py-12 text-center text-sm text-destructive">
              <p>{error}</p>
              <Button size="sm" variant="outline" onClick={() => void load(query, 0)}>Thử lại</Button>
            </div>
          ) : !items.length ? (
            <p className="py-12 text-center text-sm text-muted-foreground">
              {loading ? "Đang tải..." : filtered || query ? "Không có video nào khớp" : "Không có video nào"}
            </p>
          ) : (
            <div className={cn("grid grid-cols-2 gap-3 p-0.5 sm:grid-cols-3 lg:grid-cols-4", loading && "opacity-60")}>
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
                      {Boolean(info?.duration) && (
                        <span className="absolute bottom-1 right-1 rounded-sm bg-black/70 px-1 text-[10px] font-medium tabular-nums text-white">
                          {durationText(info?.duration || 0)}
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

function PatchThumbDialog({ bookId, patch, open, onOpenChange, onMessage, onChanged, epoch }: {
  bookId: string;
  patch: PatchRow | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onMessage: (message: string) => void;
  onChanged: () => Promise<void>;
  epoch: number;
}) {
  const [items, setItems] = useState<PoolItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<PoolItem | null>(null);
  const [busy, setBusy] = useState("");
  const [version, setVersion] = useState("");

  const loadCandidates = useCallback(async (p: PatchRow) => {
    setLoading(true);
    setError("");
    try {
      const result = await api<{ items: PoolItem[] }>(`/books/${bookId}/patches/${p.id}/vault-candidates?limit=500`);
      setItems(result.items);
      setSelected(result.items.find((i) => i.is_current) || result.items[0] || null);
    } catch (err) {
      setError(errorText(err));
      setItems([]);
      setSelected(null);
    } finally {
      setLoading(false);
    }
  }, [bookId]);

  useEffect(() => {
    if (!open || !patch) return;
    setVersion(patch.version || "");
    void loadCandidates(patch);
  }, [open, patch, loadCandidates]);

  if (!patch) return null;
  const currentItem = items.find((i) => i.is_current) || null;
  const apply = async (item: PoolItem) => {
    if (item.is_current || busy) return;
    const pushYoutube = patch.uploaded;
    if (pushYoutube) {
      const confirmed = await confirmDialog({
        title: `Đổi thumbnail tập ${patch.episode} trên YouTube?`,
        message: "Thumbnail hiện tại trên YouTube sẽ bị thay bằng ảnh đã chọn.",
        kind: "warning",
        confirmLabel: "Đổi và cập nhật",
      });
      if (!confirmed) return;
    }
    setBusy(`set:${item.id}`);
    try {
      await postJson(`/books/${bookId}/patches/${patch.id}/vault-thumb`, {
        action: "set",
        image_id: item.id,
        push_youtube: pushYoutube,
      });
      onMessage(`Đã dùng ảnh khung ${item.frame_no || item.id} cho tập ${patch.episode}${pushYoutube ? " và cập nhật lên YouTube" : ""}.`);
      setVersion(String(Date.now()));
      await loadCandidates(patch);
      await onChanged();
    } catch (err) {
      onMessage(errorText(err));
    } finally {
      setBusy("");
    }
  };

  const clearCurrent = async () => {
    if (busy || !currentItem) return;
    setBusy("clear");
    try {
      await postJson(`/books/${bookId}/patches/${patch.id}/vault-thumb`, { action: "clear", push_youtube: patch.uploaded });
      onMessage(`Đã bỏ ảnh Vault của tập ${patch.episode}, quay về nền chung.`);
      setVersion(String(Date.now()));
      await loadCandidates(patch);
      await onChanged();
    } catch (err) {
      onMessage(errorText(err));
    } finally {
      setBusy("");
    }
  };

  const previewSrc = selected ? `/books/${bookId}/vault-thumbs/pool/${selected.id}` : "";
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92vh] w-[calc(100%-2rem)] max-w-6xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>
            Tập {patch.episode} — chọn khung hình
          </DialogTitle>
          <DialogDescription className="sr-only">
            Xem lớn thumbnail và các ảnh ứng viên của tập {patch.episode}
          </DialogDescription>
        </DialogHeader>

        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_300px]">
          <div className="space-y-3">
            <div className="relative aspect-video overflow-hidden rounded-md border border-border bg-muted">
              {previewSrc ? (
                <img src={previewSrc} alt={`Ứng viên tập ${patch.episode}`} className="h-full w-full object-contain bg-black" />
              ) : (
                <div className="flex h-full items-center justify-center px-4 text-center text-sm text-muted-foreground">
                  {loading ? "Đang tải ứng viên…" : error || "Chưa có ứng viên nào trong kho"}
                </div>
              )}
              {busy && <Loader2 className="absolute left-1/2 top-1/2 h-6 w-6 -translate-x-1/2 -translate-y-1/2 animate-spin" />}
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span className="min-w-0 flex-1 truncate" title={selected?.source_title || patch.source_title}>
                {selected ? `${selected.source_title || "Không rõ nguồn"} · khung ${selected.frame_no || selected.id} · ${selected.width || "?"}×${selected.height || "?"}` : patch.source_title || patch.name}
              </span>
              {selected?.is_current && <span className="rounded bg-primary px-1.5 py-0.5 font-semibold text-primary-foreground">Đang dùng</span>}
              {patch.uploaded && <span className="rounded bg-emerald-50 px-1.5 py-0.5 font-semibold text-emerald-700">Đã đăng YouTube</span>}
              {patch.needs_push && <span className="rounded bg-amber-50 px-1.5 py-0.5 font-semibold text-amber-700">Chờ đẩy YouTube</span>}
            </div>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" disabled={!selected || Boolean(busy) || selected.is_current} onClick={() => selected && void apply(selected)}>
                {busy.startsWith("set:") ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
                Dùng ảnh này
              </Button>
              <Button size="sm" variant="outline" disabled={!currentItem || Boolean(busy)} onClick={() => void clearCurrent()}>
                Về nền chung
              </Button>
              <span className="ml-auto text-[11px] text-muted-foreground">Ảnh lớn là khung nguồn; thumbnail thật (đã chèn chữ lớp phủ) hiện ở lưới phía sau.</span>
            </div>
            {error && !loading && <p className="text-xs text-destructive" role="status">{error}</p>}
            <img
              src={`/books/${bookId}/patches/${patch.id}/thumbnail${versionQuery(version || patch.version, epoch)}`}
              alt={`Thumbnail hiện tại tập ${patch.episode}`}
              className="hidden"
              aria-hidden="true"
            />
          </div>

          <div className="space-y-2">
            <div className="text-xs font-semibold">Ứng viên của tập ({items.length})</div>
            {loading ? (
              <div className="flex items-center gap-2 py-8 text-xs text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Đang tải…</div>
            ) : items.length === 0 ? (
              <p className="py-6 text-xs text-muted-foreground">Kho chưa có ảnh tự do. Chọn thêm video ở bước trên và tạo với hệ số cao hơn để có nhiều khung chọn.</p>
            ) : (
              <div className="grid max-h-[52vh] grid-cols-3 gap-2 overflow-y-auto pr-1 lg:grid-cols-2">
                {items.map((item) => {
                  const active = selected?.id === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      aria-pressed={active}
                      title={`${item.source_title || "Không rõ nguồn"} · khung ${item.frame_no || item.id}`}
                      onClick={() => setSelected(item)}
                      className={cn(
                        "overflow-hidden rounded-md border text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        active ? "border-primary ring-1 ring-primary" : "border-border hover:border-primary/50",
                        item.is_current && "ring-1 ring-emerald-500"
                      )}
                    >
                      <span className="relative block aspect-video bg-muted">
                        <img src={`/books/${bookId}/vault-thumbs/pool/${item.id}`} alt="" loading="lazy" className="h-full w-full object-cover" />
                        {item.is_current && (
                          <span className="absolute left-1 top-1 rounded bg-emerald-600 px-1 py-0.5 text-[9px] font-bold text-white">Đang dùng</span>
                        )}
                        {active && (
                          <span className="absolute right-1 top-1 rounded-full bg-primary p-0.5 text-primary-foreground"><Check className="h-3 w-3" /></span>
                        )}
                      </span>
                      <span className="block truncate px-1.5 py-1 text-[10px] text-muted-foreground">
                        #{item.id} · khung {item.frame_no || item.id}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}
            <p className="text-[11px] leading-4 text-muted-foreground">
              Bấm vào ảnh để xem lớn bên trái. Bấm “Dùng ảnh này” để đặt làm ảnh chính của tập (tự vẽ lại thumbnail; tập đã đăng sẽ cập nhật lên YouTube).
            </p>
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" size="sm" onClick={() => onOpenChange(false)}>Đóng</Button>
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
  const epoch = useThumbnailEpoch();
  const [data, setData] = useState<Overview>();
  const [loadError, setLoadError] = useState("");
  const [pickerOpen, setPickerOpen] = useState(false);
  const [videos, setVideos] = useState<VaultVideo[]>([]);
  const [onlyMissing, setOnlyMissing] = useState(true);
  const [includeUploaded, setIncludeUploaded] = useState(true);
  const [pushYoutube, setPushYoutube] = useState(false);
  const [busy, setBusy] = useState<string>("");
  const [filter, setFilter] = useState<"all" | "missing" | "pending" | "published">("all");
  const [epQuery, setEpQuery] = useState("");
  const [multiplier, setMultiplier] = useState<CandidateMultiplier>(3);
  const [previewPatch, setPreviewPatch] = useState<PatchRow | null>(null);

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
  // Cùng công thức với backend: MediaVault lấy số khung như nhau ở mỗi video.
  const videoCount = videos.reduce((sum, video) => sum + video.video_asset_ids.length, 0);
  const framesPerVideo = videoCount ? Math.ceil((targets.length * multiplier) / videoCount) : 0;
  const eligiblePatchCount = (data?.patches || []).filter((patch) => !patch.is_first).length;
  const needsPush = (data?.patches || []).filter((patch) => patch.needs_push);
  const allPatches = data?.patches || [];
  const missingCount = allPatches.filter((patch) => !patch.is_first && patch.image_id == null).length;
  const publishedCount = allPatches.filter((patch) => patch.uploaded).length;
  const shownPatches = allPatches.filter((patch) => {
    const q = epQuery.trim();
    if (q && !String(patch.episode).includes(q)) return false;
    if (filter === "missing") return !patch.is_first && patch.image_id == null;
    if (filter === "pending") return patch.needs_push;
    if (filter === "published") return patch.uploaded;
    return true;
  });
  const noTargetsReason = !eligiblePatchCount
    ? "Sách chưa có tập nào ngoài tập 1."
    : onlyMissing && !targets.length
      ? "Các tập đều đã có ảnh Vault. Bỏ chọn “Chỉ tập chưa có ảnh Vault” để tạo lại."
      : !includeUploaded && !targets.length
        ? "Không còn tập chưa đăng phù hợp với bộ lọc hiện tại."
        : "";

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
      const result = await postJson<{ targets: number; videos: number; images: number }>(`/books/${bookId}/vault-thumbs/generate`, {
        asset_ids: videos.map((video) => video.asset_id),
        only_missing: onlyMissing,
        include_uploaded: includeUploaded,
        push_youtube: pushYoutube,
        multiplier,
      });
      onMessage(`Đang lấy ${result.images} ảnh từ ${result.videos} video cho ${result.targets} tập.`);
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
          <div className="text-sm font-semibold">Các tập — thumbnail từ Vault</div>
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
              <label className="flex items-center gap-1.5 text-xs font-medium">
                Ứng viên / tập
                <select
                  className={cn(fieldClass, "w-20")}
                  value={multiplier}
                  aria-label="Số ứng viên trên mỗi tập"
                  onChange={(event) => setMultiplier(Number(event.target.value) as CandidateMultiplier)}
                >
                  {CANDIDATE_MULTIPLIERS.map((m) => (<option key={m} value={m}>×{m}</option>))}
                </select>
              </label>
              <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
                {!targets.length && noTargetsReason && (
                  <span className="text-xs text-muted-foreground" role="status">{noTargetsReason}</span>
                )}
                {targets.length > 0 && (
                  <span className="text-xs text-muted-foreground" role="status">
                    {framesPerVideo * videoCount} ảnh · {framesPerVideo} khung/video
                  </span>
                )}
                <Button
                  size="sm"
                  disabled={!targets.length || Boolean(busy) || running}
                  title={!targets.length ? noTargetsReason || "Không có tập phù hợp với bộ lọc hiện tại." : undefined}
                  onClick={() => void generate()}
                >
                  {busy === "generate" && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  Tạo thumbnail cho {targets.length} tập
                </Button>
              </div>
            </div>
          </div>
        )}

        {running && job && (
          <div className="space-y-1.5" role="status">
            <div className="flex items-center gap-2 text-xs">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              {PHASES[job.phase || ""] || "Đang chờ"}
              {job.progress_total ? ` ${job.progress_current ?? 0}/${job.progress_total}` : ""}
            </div>
            {Boolean(job.progress_total) && (
              <div className="h-1.5 overflow-hidden rounded-full bg-muted">
                <div className="h-full bg-primary transition-all" style={{ width: `${Math.min(100, Math.round(((job.progress_current ?? 0) / (job.progress_total || 1)) * 100))}%` }} />
              </div>
            )}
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

        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Lọc tập">
          <Button type="button" size="sm" variant={filter === "all" ? "default" : "outline"} onClick={() => setFilter("all")}>Tất cả ({`${allPatches.length}`})</Button>
          <Button type="button" size="sm" variant={filter === "missing" ? "default" : "outline"} onClick={() => setFilter("missing")}>Chưa có Vault ({`${missingCount}`})</Button>
          <Button type="button" size="sm" variant={filter === "pending" ? "default" : "outline"} onClick={() => setFilter("pending")}>Chờ đẩy YouTube ({`${needsPush.length}`})</Button>
          <Button type="button" size="sm" variant={filter === "published" ? "default" : "outline"} onClick={() => setFilter("published")}>Đã đăng ({`${publishedCount}`})</Button>
          <span className="relative ml-auto">
            <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-muted-foreground" />
            <input className={cn(fieldClass, "w-36 pl-8")} placeholder="Số tập…" value={epQuery} onChange={(event) => setEpQuery(event.target.value)} aria-label="Tìm số tập" />
          </span>
        </div>
        {data && shownPatches.length === 0 && (
          <p className="text-xs text-muted-foreground" role="status">Không có tập nào khớp bộ lọc.</p>
        )}
        {data && (
          <div className="grid max-h-[640px] grid-cols-2 gap-3 overflow-y-auto p-0.5 sm:grid-cols-3 xl:grid-cols-4">
            {shownPatches.map((patch) => {
              const working = busy === `patch:${patch.id}`;
              return (
                <div key={patch.id} className="overflow-hidden rounded-md border border-border">
                  <button
                    type="button"
                    className="relative block aspect-video w-full bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    title={`Xem lớn & chọn khung — Tập ${patch.episode}`}
                    aria-label={`Xem lớn và chọn khung tập ${patch.episode}`}
                    onClick={() => setPreviewPatch(patch)}
                  >
                    <img
                      src={`/books/${bookId}/patches/${patch.id}/thumbnail${versionQuery(patch.version, epoch)}`}
                      alt={`Thumbnail tập ${patch.episode}`}
                      loading="lazy"
                      className={cn("h-full w-full object-cover", working && "opacity-50")}
                    />
                    {working && <Loader2 className="absolute left-1/2 top-1/2 h-5 w-5 -translate-x-1/2 -translate-y-1/2 animate-spin" />}
                    <span className="absolute bottom-1 right-1 rounded bg-black/60 px-1.5 py-0.5 text-[10px] font-medium text-white">Xem lớn</span>
                  </button>
                  <div className="flex h-9 items-center gap-1 px-2 text-xs">
                    <span className="min-w-0 flex-1 truncate" title={patch.source_title || patch.name}>
                      Tập {patch.episode}
                      <span className="text-muted-foreground">
                        {patch.is_first ? " · ảnh chính" : patch.needs_push ? " · Vault · chờ đẩy" : patch.image_id != null ? (patch.uploaded ? " · Vault · đã đăng" : " · Vault") : " · nền chung"}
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
      <PatchThumbDialog
        bookId={bookId}
        patch={previewPatch}
        open={previewPatch != null}
        onOpenChange={(open) => { if (!open) setPreviewPatch(null); }}
        onMessage={onMessage}
        onChanged={load}
        epoch={epoch}
      />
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
