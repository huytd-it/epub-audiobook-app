import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Sparkles, Upload, X } from "lucide-react";
import { api, post, postForm, postJson } from "@/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

import { cn } from "@/lib/utils";
import { OverlayDesigner } from "./OverlayDesigner";
import { refreshThumbnails } from "./PatchThumbnail";
import { matchTemplate, newLayer, normalizeLayer, useOverlayTemplates } from "./overlayTemplates";
import { CheckField, Field, fieldClass, selectClass } from "./parts";
import {
  BackgroundItem,
  BrandingConfig,
  BrandingPosition,
  OverlayConfig,
  OverlayConfigResponse,
  OverlayLayer,
  PODCAST_COVER_SIZES,
  PodcastCover,
  ProductionMode,
  errorText,
} from "./types";
import { MediaBrowser, MediaEntry } from "@/components/media-browser/MediaBrowser";

/** Backend luôn trả về podcast_cover; giữ default cho cấu hình cũ chưa có khóa này. */
const DEFAULT_PODCAST_COVER: PodcastCover = { enabled: false, focus_x: 50, focus_y: 50, size: 1280 };

/** Số dòng hiển thị mỗi đợt trong combobox background — tránh render/load ồ ạt. */
const BG_PAGE_SIZE = 20;

/** Phong cách ảnh nền AI (Pollinations) — khóa một style cho cả sách ở Phase 2. */
const AI_BG_STYLES = [
  { value: "realistic", label: "Hiện thực (cinematic)" },
  { value: "anime", label: "Anime" },
  { value: "watercolor", label: "Màu nước" },
  { value: "oil_painting", label: "Sơn dầu" },
  { value: "fantasy_art", label: "Fantasy art" },
] as const;

/** Style "Vàng nổi bật" dùng cho Layer 1 mặc định: Cambria · size 86 · Top · Left. */
const DEFAULT_YELLOW_BOX = {
  text_color: "#111111",
  font_size: 86,
  position: "top",
  alignment: "left",
  box: { enabled: true, color: "#FACC15", opacity: 96, padding_x: 38, padding_y: 20, radius: 10 },
  shadow: { enabled: false, color: "#000000", offset: 0 },
} as const;

/** Tìm font Cambria trong danh sách backend trả về (ưu tiên path, fallback tên). */
function findCambriaFontPath(fonts: { name: string; path: string }[]): string {
  const byPath = fonts.find((font) => font.path.toLowerCase().endsWith("cambria.ttc"));
  if (byPath) return byPath.path;
  const byName = fonts.find((font) => font.name.toLowerCase().includes("cambria"));
  return byName?.path || "";
}

/** Slug hoá book title thành tên file an toàn: lowercase, khoảng trắng -> "-". */
function slugifyTitle(title: string): string {
  const slug = title
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/đ/g, "d")
    .replace(/[^a-z0-9\s-]/g, "")
    .trim()
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
  return slug || "background";
}

/** Layer trông như factory-default cũ (chưa từng tuỳ chỉnh) thì được nâng lên default mới. */
function isFactoryDefaultLayer(layer: OverlayLayer): boolean {
  return (
    (layer.text === "" || layer.text === "{book_title} - {patch_name}") &&
    !layer.box.enabled
  );
}

const BRANDING_POSITIONS: { value: BrandingPosition; label: string }[] = [
  { value: "top-left", label: "Trên trái" },
  { value: "top-right", label: "Trên phải" },
  { value: "bottom-left", label: "Dưới trái" },
  { value: "bottom-right", label: "Dưới phải" },
  { value: "center", label: "Giữa" },
];

function BrandingEditor({
  branding,
  onChange,
  logoBrowserOpen,
  onLogoBrowserOpenChange,
}: {
  branding: BrandingConfig;
  onChange: (b: BrandingConfig) => void;
  logoBrowserOpen: boolean;
  onLogoBrowserOpenChange: (open: boolean) => void;
}) {
  const updateWatermark = (patch: Partial<BrandingConfig["watermark"]>) =>
    onChange({ ...branding, watermark: { ...branding.watermark, ...patch } });
  const updateLogo = (patch: Partial<BrandingConfig["logo"]>) =>
    onChange({ ...branding, logo: { ...branding.logo, ...patch } });
  const updateTargets = (patch: Partial<BrandingConfig["targets"]>) =>
    onChange({ ...branding, targets: { ...branding.targets, ...patch } });

  return (
    <div className="space-y-3">
      <div className="rounded-md border border-border p-3 space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold">Watermark văn bản</span>
          <CheckField label="Bật" checked={branding.watermark.enabled} onChange={(enabled) => updateWatermark({ enabled })} />
        </div>
        {branding.watermark.enabled && (
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Field label="Nội dung">
              <input className={fieldClass} value={branding.watermark.text} onChange={(e) => updateWatermark({ text: e.target.value })} maxLength={200} />
            </Field>
            <Field label="Vị trí">
              <select className={selectClass} value={branding.watermark.position} onChange={(e) => updateWatermark({ position: e.target.value as BrandingPosition })}>
                {BRANDING_POSITIONS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
              </select>
            </Field>
            <Field label={`Cỡ chữ: ${branding.watermark.font_size}`}>
              <input type="range" min={12} max={120} className="w-full accent-primary" value={branding.watermark.font_size} onChange={(e) => updateWatermark({ font_size: Number(e.target.value) })} />
            </Field>
            <Field label={`Độ rõ: ${branding.watermark.opacity}%`}>
              <input type="range" min={0} max={100} className="w-full accent-primary" value={branding.watermark.opacity} onChange={(e) => updateWatermark({ opacity: Number(e.target.value) })} />
            </Field>
            <Field label="Màu chữ">
              <input type="color" className={fieldClass} value={branding.watermark.text_color} onChange={(e) => updateWatermark({ text_color: e.target.value })} />
            </Field>
            <Field label="Khoảng cách viền">
              <input type="number" min={0} max={200} className={fieldClass} value={branding.watermark.margin} onChange={(e) => updateWatermark({ margin: Number(e.target.value) })} />
            </Field>
          </div>
        )}
      </div>

      <div className="rounded-md border border-border p-3 space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold">Logo</span>
          <CheckField label="Bật" checked={branding.logo.enabled} onChange={(enabled) => updateLogo({ enabled })} />
        </div>
        {branding.logo.enabled && (
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Field label="Logo">
              <div className="flex items-center gap-1">
                <input className={fieldClass} value={branding.logo.path} readOnly placeholder="Chọn logo..." />
                <Button type="button" variant="outline" size="sm" onClick={() => onLogoBrowserOpenChange(true)}>Chọn</Button>
              </div>
            </Field>
            <Field label="Vị trí">
              <select className={selectClass} value={branding.logo.position} onChange={(e) => updateLogo({ position: e.target.value as BrandingPosition })}>
                {BRANDING_POSITIONS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
              </select>
            </Field>
            <Field label={`Kích thước: ${branding.logo.size}px`}>
              <input type="range" min={16} max={500} className="w-full accent-primary" value={branding.logo.size} onChange={(e) => updateLogo({ size: Number(e.target.value) })} />
            </Field>
            <Field label={`Độ rõ: ${branding.logo.opacity}%`}>
              <input type="range" min={0} max={100} className="w-full accent-primary" value={branding.logo.opacity} onChange={(e) => updateLogo({ opacity: Number(e.target.value) })} />
            </Field>
          </div>
        )}
      </div>

      <div className="rounded-md border border-border p-3">
        <div className="text-xs font-semibold mb-2">Mục tiêu áp dụng</div>
        <div className="flex flex-wrap gap-4">
          <CheckField label="Thumbnail" checked={branding.targets.thumbnail} onChange={(v) => updateTargets({ thumbnail: v })} />
          <CheckField label="Podcast" checked={branding.targets.podcast} onChange={(v) => updateTargets({ podcast: v })} />
          <CheckField label="Video" checked={branding.targets.video} onChange={(v) => updateTargets({ video: v })} />
        </div>
      </div>
    </div>
  );
}

const STEPS = [
  ["source", "1 · Nguồn ảnh"],
  ["layers", "2 · Chữ & lớp phủ"],
  ["episodes", "3 · Các tập"],
  ["podcast", "4 · Bìa podcast"],
  ["branding", "5 · Thương hiệu"],
] as const;
type Step = (typeof STEPS)[number][0];

export function OverlayEditor({
  bookId,
  bookTitle,
  patchIds,
  onMessage,
  onSaved,
  vaultPanel,
}: {
  bookId: string;
  bookTitle: string;
  patchIds: number[];
  onMessage: (message: string) => void;
  onSaved: () => Promise<void>;
  vaultPanel?: React.ReactNode;
}) {
  const [response, setResponse] = useState<OverlayConfigResponse>();
  const [config, setConfig] = useState<OverlayConfig>();
  const [background, setBackground] = useState<BackgroundItem>();
  const [preview, setPreview] = useState("");
  const [coverPreview, setCoverPreview] = useState("");
  const [bgUploading, setBgUploading] = useState(false);
  const [aiStyle, setAiStyle] = useState<string>("realistic");
  const [aiOnlyMissing, setAiOnlyMissing] = useState(true);
  const [aiGenerating, setAiGenerating] = useState(false);
  const [aiResult, setAiResult] = useState<{ queued: number; skipped: number; targets: number } | null>(null);
  const bgInputRef = useRef<HTMLInputElement>(null);
  // Combobox background: tìm theo tên + giới hạn số dòng để nhẹ khi thư viện lớn.
  const [bgSearch, setBgSearch] = useState("");
  const [bgOpen, setBgOpen] = useState(false);
  const [bgCount, setBgCount] = useState(BG_PAGE_SIZE);
  const bgComboRef = useRef<HTMLDivElement>(null);
  const [saving, setSaving] = useState(false);
  const [step, setStep] = useState<Step>("source");
  const layers = config?.overlays?.length ? config.overlays : config ? [config] : [];
  const podcast = config?.podcast_cover || DEFAULT_PODCAST_COVER;
  const { library, error: templatesError } = useOverlayTemplates();
  const templates = library?.templates || [];
  /** Lớp riêng của bìa trước khi chuyển sang cắt từ thumbnail, để bật lại không mất. */
  const podcastDraft = useRef<OverlayLayer[]>(undefined);

  // Danh sách ảnh (bỏ video — thumbnail overlay không dùng video) + lọc theo tên.
  const bgImages = useMemo(
    () => (response?.backgrounds || []).filter((item) => !item.is_video),
    [response]
  );
  const bgFiltered = useMemo(() => {
    const query = bgSearch.trim().toLowerCase();
    if (!query) return bgImages;
    return bgImages.filter((item) => item.name.toLowerCase().includes(query));
  }, [bgImages, bgSearch]);
  const bgShown = bgFiltered.slice(0, bgCount);

  // Đóng dropdown khi bấm ra ngoài combobox.
  useEffect(() => {
    if (!bgOpen) return;
    const onPointerDown = (event: PointerEvent) => {
      if (bgComboRef.current && !bgComboRef.current.contains(event.target as Node)) {
        setBgOpen(false);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [bgOpen]);

  // Branding state
  const [brandingMode, setBrandingMode] = useState<ProductionMode>("inherit");
  const [branding, setBranding] = useState<BrandingConfig | null>(null);
  const [brandingDraft, setBrandingDraft] = useState<BrandingConfig | null>(null);
  const [brandingSaving, setBrandingSaving] = useState(false);
  const [logoBrowserOpen, setLogoBrowserOpen] = useState(false);

  // The branding config to pass to live previews: draft in custom mode, otherwise saved effective
  const previewBranding = brandingMode === "custom" && brandingDraft ? brandingDraft : branding;

  useEffect(() => {
    let cancelled = false;
    api<OverlayConfigResponse>(`/books/${bookId}/overlay-config`)
      .then((value) => {
        if (cancelled) return;
        setResponse(value);
        const cambriaPath = findCambriaFontPath(value.fonts);
        // Layer 1 mặc định: Tập {episode} · Top · Left · Cambria · Vàng nổi bật.
        // Chỉ nâng cấu hình còn nguyên factory-default, không đè tuỳ chỉnh của user.
        const applyDefault = (layer: OverlayLayer): OverlayLayer => ({
          ...layer,
          text: "Tập {episode}",
          position: "top",
          alignment: "left",
          font_size: 86,
          font_path: layer.font_path || cambriaPath,
          text_color: DEFAULT_YELLOW_BOX.text_color,
          box: { ...DEFAULT_YELLOW_BOX.box },
          shadow: { ...DEFAULT_YELLOW_BOX.shadow },
        });
        let nextConfig = value.config;
        if (!nextConfig.overlays.length) {
          if (isFactoryDefaultLayer(nextConfig as unknown as OverlayLayer)) {
            nextConfig = { ...nextConfig, ...applyDefault(nextConfig as unknown as OverlayLayer), overlays: [] };
          } else if (cambriaPath && !(nextConfig as unknown as OverlayLayer).font_path) {
            nextConfig = { ...nextConfig, font_path: cambriaPath };
          }
        } else if (isFactoryDefaultLayer(nextConfig.overlays[0])) {
          nextConfig = {
            ...nextConfig,
            overlays: [applyDefault(nextConfig.overlays[0]), ...nextConfig.overlays.slice(1)],
          };
        }
        const cover = nextConfig.podcast_cover;
        setConfig({
          ...nextConfig,
          overlays: nextConfig.overlays.map(normalizeLayer),
          podcast_cover: cover?.overlays ? { ...cover, overlays: cover.overlays.map(normalizeLayer) } : cover,
        });
        if (value.ai_background_style) setAiStyle(value.ai_background_style);
        setBackground(
          value.backgrounds.find((item) => item.path === value.background_path && !item.is_video)
            || value.backgrounds.find((item) => !item.is_video)
        );
      })
      .catch((error) => !cancelled && onMessage(errorText(error)));
    return () => {
      cancelled = true;
    };
  }, [bookId, onMessage]);

  useEffect(() => {
    if (templatesError) onMessage(`Không tải được mẫu: ${templatesError}`);
  }, [templatesError, onMessage]);

  // Load branding config for this book
  useEffect(() => {
    let cancelled = false;
    api<{ defaults: { branding: BrandingConfig }; modes?: Record<string, ProductionMode>; effective?: { branding: BrandingConfig } }>(
      `/production-settings?book_id=${bookId}`
    )
      .then((value) => {
        if (cancelled) return;
        const mode = value.modes?.branding || "inherit";
        setBrandingMode(mode);
        const effective = value.effective?.branding || value.defaults.branding;
        setBranding(effective);
        if (mode === "custom") {
          setBrandingDraft(effective);
        }
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [bookId]);

  useEffect(() => {
    if (!config || !background || background.is_video) return;
    // Hủy lượt cũ: ảnh trả về trễ không được đè lên bản xem trước mới hơn.
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      const params = new URLSearchParams({
        live: "1",
        overlays_json: JSON.stringify(config.overlays.length ? config.overlays : [config]),
        background_path: background.path,
      });
      if (previewBranding) {
        params.set("branding_json", JSON.stringify(previewBranding));
      }
      try {
        const blob = await fetch(`/books/${bookId}/overlay-preview?${params}`, { signal: controller.signal }).then((result) => {
          if (!result.ok) throw new Error(`Lỗi ${result.status}`);
          return result.blob();
        });
        const url = URL.createObjectURL(blob);
        setPreview((old) => {
          if (old) URL.revokeObjectURL(old);
          return url;
        });
      } catch (error) {
        if (!controller.signal.aborted) onMessage(errorText(error));
      }
    }, 250);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [bookId, config, background, onMessage, previewBranding]);

  useEffect(() => () => {
    if (preview) URL.revokeObjectURL(preview);
  }, [preview]);

  // Bìa podcast: lớp phủ riêng, hoặc cắt vuông từ thumbnail nếu chưa tách.
  useEffect(() => {
    if (!config || !background || background.is_video || !config.podcast_cover?.enabled) {
      setCoverPreview((old) => {
        if (old) URL.revokeObjectURL(old);
        return "";
      });
      return;
    }
    const cover = config.podcast_cover;
    // Hủy lượt cũ: ảnh trả về trễ không được đè lên bản xem trước mới hơn.
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      const params = new URLSearchParams({
        live: "1",
        ...(cover.overlays
          ? { podcast_overlays_json: JSON.stringify(cover.overlays) }
          : { overlays_json: JSON.stringify(config.overlays.length ? config.overlays : [config]) }),
        background_path: background.path,
        podcast_cover_enabled: "on",
        podcast_focus_x: String(cover.focus_x),
        podcast_focus_y: String(cover.focus_y),
        podcast_cover_size: String(cover.size),
      });
      if (previewBranding) {
        params.set("branding_json", JSON.stringify(previewBranding));
      }
      try {
        const blob = await fetch(`/books/${bookId}/podcast-cover-preview?${params}`, { signal: controller.signal }).then((result) => {
          if (!result.ok) throw new Error(`Lỗi ${result.status}`);
          return result.blob();
        });
        const url = URL.createObjectURL(blob);
        setCoverPreview((old) => {
          if (old) URL.revokeObjectURL(old);
          return url;
        });
      } catch (error) {
        if (!controller.signal.aborted) onMessage(errorText(error));
      }
    }, 250);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [bookId, config, background, onMessage, previewBranding]);

  useEffect(() => () => {
    if (coverPreview) URL.revokeObjectURL(coverPreview);
  }, [coverPreview]);

  const updatePodcast = (patch: Partial<PodcastCover>) =>
    setConfig((current) =>
      current ? { ...current, podcast_cover: { ...(current.podcast_cover || DEFAULT_PODCAST_COVER), ...patch } } : current
    );

  /** Lớp riêng cho bìa: bản đang làm dở, hoặc cùng kiểu với mẫu thumbnail đang dùng. */
  const ownPodcastLayers = () => {
    if (podcastDraft.current) return podcastDraft.current;
    const template = matchTemplate(templates, layers, "thumbnail") || templates[0];
    return template?.podcast_layers || [newLayer("{book_title}")];
  };

  const setPodcastSeparate = (separate: boolean) => {
    if (separate === Boolean(podcast.overlays)) return;
    if (!separate) podcastDraft.current = podcast.overlays;
    updatePodcast({ overlays: separate ? ownPodcastLayers() : undefined });
  };

  /** Upload background mới: tự rename theo book title, dùng luôn sau khi tải lên. */
  const uploadBackground = async (file?: File) => {
    if (!file || bgUploading) return;
    const ext = `.${(file.name.split(".").pop() || "").toLowerCase()}`;
    if (![".jpg", ".jpeg", ".png", ".webp"].includes(ext)) {
      onMessage("Chỉ hỗ trợ ảnh JPG, PNG hoặc WebP.");
      return;
    }
    setBgUploading(true);
    try {
      const form = new FormData();
      form.append("file", file, file.name);
      form.append("name", `${slugifyTitle(bookTitle)}${ext}`);
      const result = await postForm<{ name: string; path: string }>(`/video/upload-background`, form);
      const item: BackgroundItem = { name: result.name, path: result.path, is_video: false };
      setResponse((current) =>
        current && !current.backgrounds.some((entry) => entry.path === item.path)
          ? { ...current, backgrounds: [...current.backgrounds, item] }
          : current
      );
      setBackground(item);
      onMessage(`Đã tải lên "${result.name}" và dùng làm background. Nhấn "Lưu & tạo lại thumbnail" để áp dụng.`);
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setBgUploading(false);
    }
  };

  /** Tạo ảnh nền AI riêng từng tập (Pollinations miễn phí): enqueue job
   * background_gen cho từng patch, style khóa theo sách. Ảnh xong tự được
   * thumbnail dùng trước nền chung — xem tiến độ ở trang Queue. */
  const generateAiBackgrounds = async () => {
    if (aiGenerating) return;
    setAiGenerating(true);
    setAiResult(null);
    try {
      const result = await postJson<{ queued: number; skipped: number; targets: number; style: string | null }>(
        `/books/${bookId}/patches/backgrounds/generate`,
        { style: aiStyle, patch_ids: patchIds, only_missing: aiOnlyMissing }
      );
      setAiResult(result);
      onMessage(
        result.queued > 0
          ? `Đã xếp hàng tạo ảnh nền riêng cho ${result.queued} patch (đang chạy nền có thể mất vài phút). Theo dõi tiến độ ở Hàng đợi; xong thì bấm "Tạo lại thumbnail" để áp dụng.`
          : "Không có patch nào cần tạo ảnh nền (đã đủ ảnh riêng hoặc đang có job chạy)."
      );
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setAiGenerating(false);
    }
  };

  /** Lưu cấu hình rồi tạo lại ảnh: "all" = thumbnail các tập và bìa, "podcast" = chỉ bìa. */
  const save = async (regenerate?: "all" | "podcast") => {
    if (!config) return;
    setSaving(true);
    try {
      // Branding đang sửa (draft) phải được lưu trước — nếu không thumbnail
      // tạo lại ngay sau đó sẽ render bằng branding cũ và mất chỉnh sửa.
      if (brandingMode === "custom" && brandingDraft) {
        const brandingResult = await postJson<{ effective: BrandingConfig; purged_patch_ids: number[] }>(
          `/books/${bookId}/branding-config`,
          { branding: brandingDraft },
        );
        setBranding(brandingResult.effective);
        setBrandingDraft(brandingResult.effective);
      }
      const form = new FormData();
      form.append("overlays_json", JSON.stringify(config.overlays.length ? config.overlays : [config]));
      if (background && !background.is_video) form.append("background_path", background.path);
      if (podcast.enabled) form.append("podcast_cover_enabled", "on");
      form.append("podcast_focus_x", String(podcast.focus_x));
      form.append("podcast_focus_y", String(podcast.focus_y));
      form.append("podcast_cover_size", String(podcast.size));
      form.append("podcast_overlays_json", JSON.stringify(podcast.overlays ?? null));
      await api(`/books/${bookId}/overlay-config`, { method: "POST", body: form });
      if (regenerate === "all" && patchIds.length) {
        await postJson(`/books/${bookId}/thumbnails/regenerate`, { patch_ids: patchIds });
      }
      if (regenerate && podcast.enabled) {
        await post(`/books/${bookId}/podcast-cover/regenerate`);
      }
      onMessage(
        regenerate === "podcast"
          ? "Đã lưu và tạo lại ảnh bìa podcast."
          : regenerate
            ? podcast.enabled
              ? "Đã lưu cấu hình overlay, tạo lại thumbnail và ảnh bìa podcast."
              : "Đã lưu cấu hình overlay và tạo lại thumbnail."
            : "Đã lưu đầy đủ cấu hình thumbnail overlay."
      );
      refreshThumbnails();
      await onSaved();
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setSaving(false);
    }
  };

  const saveBranding = async () => {
    if (!brandingDraft) return;
    setBrandingSaving(true);
    try {
      const result = await postJson<{ effective: BrandingConfig; purged_patch_ids: number[] }>(
        `/books/${bookId}/branding-config`,
        { branding: brandingDraft },
      );
      setBranding(result.effective);
      setBrandingDraft(result.effective);
      setBrandingMode("custom");
      // Backend đã xoá cache nhưng chưa render lại file mới — gọi regenerate
      // để thumbnail/podcast cover thực sự mang branding vừa lưu.
      if (patchIds.length) {
        await postJson(`/books/${bookId}/thumbnails/regenerate`, { patch_ids: patchIds });
      }
      if (podcast.enabled) {
        await post(`/books/${bookId}/podcast-cover/regenerate`);
      }
      onMessage("Đã lưu branding và tạo lại thumbnail.");
      refreshThumbnails();
      await onSaved();
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setBrandingSaving(false);
    }
  };

  const resetBrandingToInherit = async () => {
    try {
      await postJson(`/books/${bookId}/production-settings-mode`, { group: "branding", mode: "inherit" });
      const settings = await api<{ defaults: { branding: BrandingConfig }; effective?: { branding: BrandingConfig } }>(
        `/production-settings?book_id=${bookId}`
      );
      const effective = settings.effective?.branding || settings.defaults.branding;
      setBrandingMode("inherit");
      setBranding(effective);
      setBrandingDraft(null);
      if (patchIds.length) {
        await postJson(`/books/${bookId}/thumbnails/regenerate`, { patch_ids: patchIds });
      }
      if (podcast.enabled) {
        await post(`/books/${bookId}/podcast-cover/regenerate`);
      }
      onMessage("Đã chuyển về mặc định toàn cục.");
      refreshThumbnails();
      await onSaved();
    } catch (error) {
      onMessage(errorText(error));
    }
  };

  if (!response || !config) {
    return <div className="py-8 text-center text-xs text-muted-foreground">Đang tải cấu hình thumbnail...</div>;
  }

  return (
    <div className="space-y-4">
      <div className="rounded-md border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
        Placeholder: {response.placeholders.map((item) => `{${item.key}}`).join(", ")}
      </div>

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-4">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5" role="group" aria-label="Các bước thiết kế thumbnail">
            {STEPS.map(([id, label]) => (
              <Button key={id} type="button" size="sm" variant={step === id ? "default" : "outline"} aria-pressed={step === id} onClick={() => setStep(id)}>{label}</Button>
            ))}
          </div>
          {step === "source" && (
            <div className="space-y-4">
      <Card>
        <CardContent className="space-y-4 p-4">
          <div className="text-sm font-semibold">Background thumbnail</div>

          {/* Option 1: chọn hình có sẵn từ thư viện background */}
          <div className="space-y-2 rounded-md border border-border p-3">
            <div className="text-xs font-semibold">Option 1 — Chọn hình có sẵn từ background</div>
            <div ref={bgComboRef} className="relative">
              <input
                aria-label="Tìm background có sẵn"
                className={fieldClass}
                placeholder={background ? background.name : "Gõ tên để tìm..."}
                value={bgOpen ? bgSearch : background?.name || bgSearch}
                onFocus={() => {
                  setBgOpen(true);
                  setBgCount(BG_PAGE_SIZE);
                }}
                onChange={(event) => {
                  setBgSearch(event.target.value);
                  setBgCount(BG_PAGE_SIZE);
                  setBgOpen(true);
                }}
                onKeyDown={(event) => {
                  if (event.key === "Escape") setBgOpen(false);
                  if (event.key === "Enter" && bgShown.length === 1) {
                    setBackground(bgShown[0]);
                    setBgSearch("");
                    setBgCount(BG_PAGE_SIZE);
                    setBgOpen(false);
                  }
                }}
              />
              {bgOpen && (
                <div className="absolute inset-x-0 top-full z-20 mt-1 overflow-hidden rounded-md border border-border bg-card shadow-lg">
                  <div className="max-h-56 overflow-auto py-1">
                    {bgShown.length === 0 && (
                      <div className="px-3 py-2 text-xs text-muted-foreground">
                        Không tìm thấy ảnh nào khớp "{bgSearch.trim()}".
                      </div>
                    )}
                    {bgShown.map((item) => (
                      <button
                        key={item.path}
                        type="button"
                        onMouseDown={(event) => event.preventDefault()}
                        onClick={() => {
                          setBackground(item);
                          setBgSearch("");
                          setBgCount(BG_PAGE_SIZE);
                          setBgOpen(false);
                        }}
                        title={item.path}
                        className={cn(
                          "flex w-full items-center justify-between gap-2 px-3 py-1.5 text-left text-xs hover:bg-muted/60",
                          background?.path === item.path && "bg-primary/10 font-semibold"
                        )}
                      >
                        <span className="truncate">{item.name}</span>
                        {background?.path === item.path && <span aria-hidden>✓</span>}
                      </button>
                    ))}
                  </div>
                  <div className="flex items-center justify-between border-t border-border px-3 py-1.5 text-[11px] text-muted-foreground">
                    <span>
                      Hiển thị {bgShown.length}/{bgFiltered.length}
                      {bgImages.length !== bgFiltered.length || bgFiltered.length > bgShown.length
                        ? ` (tổng ${bgImages.length} ảnh)`
                        : ""}
                    </span>
                    {bgCount < bgFiltered.length && (
                      <button
                        type="button"
                        className="font-semibold text-primary hover:underline"
                        onMouseDown={(event) => event.preventDefault()}
                        onClick={() => setBgCount((count) => count + BG_PAGE_SIZE)}
                      >
                        Xem thêm
                      </button>
                    )}
                  </div>
                </div>
              )}
            </div>
            <p className="text-[11px] leading-4 text-muted-foreground">
              Gõ tên để lọc trong {bgImages.length} ảnh, danh sách tải từng đợt {BG_PAGE_SIZE} dòng — không load
              thumbnail ồ ạt. Preview overlay của ảnh đang chọn hiển thị ngay bên dưới.
            </p>
          </div>

          {/* Option 2: upload background mới, auto rename theo book title, dùng luôn */}
          <div className="space-y-2 rounded-md border border-border p-3">
            <div className="text-xs font-semibold">Option 2 — Upload background mới</div>
            <p className="text-[11px] leading-4 text-muted-foreground">
              File sẽ tự đổi tên theo tên sách ("{slugifyTitle(bookTitle || "background")}") rồi dùng luôn làm
              background. Nhấn "Lưu & tạo lại thumbnail" để áp dụng cho toàn bộ patch.
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <input
                ref={bgInputRef}
                type="file"
                className="hidden"
                accept=".jpg,.jpeg,.png,.webp"
                disabled={bgUploading}
                onChange={(event) => {
                  void uploadBackground(event.target.files?.[0]);
                  event.currentTarget.value = "";
                }}
              />
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={bgUploading}
                onClick={() => bgInputRef.current?.click()}
              >
                <Upload className="h-3.5 w-3.5" />
                {bgUploading ? "Đang tải lên..." : "Upload background mới"}
              </Button>
              {background && (
                <span className="text-[11px] text-muted-foreground">Đang dùng: {background.name}</span>
              )}
            </div>
          </div>

          {/* Option 3: ảnh nền AI riêng từng tập (Pollinations miễn phí) — chống Facebook lặp thumbnail */}
          <div className="space-y-2 rounded-md border border-border p-3">
            <div className="text-xs font-semibold">Option 3 — Ảnh nền AI riêng từng tập (miễn phí)</div>
            <p className="text-[11px] leading-4 text-muted-foreground">
              Sinh một ảnh nền khác nhau cho mỗi patch theo thể loại của sách — thumbnail các tập không còn lặp
              nguyên một ảnh như nền chung. Ảnh tạo chạy nền qua Pollinations (có thể mất vài phút); lỗi mạng ở
              một tập không chặn các tập khác. Xong xuôi bấm <strong>"Lưu & tạo lại thumbnail"</strong> để áp dụng.
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <select
                className={selectClass}
                value={aiStyle}
                onChange={(event) => setAiStyle(event.target.value)}
                aria-label="Phong cách ảnh nền AI"
              >
                {AI_BG_STYLES.map((item) => (
                  <option key={item.value} value={item.value}>{item.label}</option>
                ))}
              </select>
              <CheckField
                label="Chỉ patch chưa có ảnh riêng"
                checked={aiOnlyMissing}
                onChange={setAiOnlyMissing}
              />
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={aiGenerating || patchIds.length === 0}
                onClick={() => void generateAiBackgrounds()}
              >
                <Sparkles className="h-3.5 w-3.5" />
                {aiGenerating ? "Đang xếp hàng..." : `Tạo ảnh riêng cho ${patchIds.length} patch`}
              </Button>
              <Link to="/queue" className="text-xs text-primary hover:underline">
                Xem tiến độ ở Hàng đợi →
              </Link>
            </div>
            {aiResult && (
              <p className="text-[11px] text-muted-foreground">
                Đã xếp {aiResult.queued} job · bỏ qua {aiResult.skipped} (đã có ảnh hoặc đang chạy) trên{" "}
                {aiResult.targets} patch đích.
              </p>
            )}
          </div>
        </CardContent>
      </Card>
            </div>
          )}
      {background?.is_video && (
        <div role="alert" className="text-xs text-amber-700">
          Video background không hỗ trợ preview overlay; overlay sẽ được dùng khi tạo thumbnail ảnh.
        </div>
      )}

      {step === "podcast" && (
        <div className="space-y-4">
          <Card>
            <CardContent className="space-y-4 p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="text-sm font-semibold">Ảnh bìa podcast (1:1)</span>
                <CheckField
                  label="Tạo ảnh bìa podcast"
                  checked={podcast.enabled}
                  onChange={(enabled) => updatePodcast(enabled && !podcast.overlays ? { enabled, overlays: ownPodcastLayers() } : { enabled })}
                />
              </div>
              {podcast.enabled && (
                <>
                  <div className="grid gap-3 sm:grid-cols-3">
                    <Field label="Cắt ngang" hint={`${podcast.focus_x}%`}>
                      <input type="range" min={0} max={100} aria-label="Tâm khung cắt ngang" title="Ảnh nền ngang chỉ trượt được theo chiều này" className="w-full accent-primary" value={podcast.focus_x} onChange={(event) => updatePodcast({ focus_x: Number(event.target.value) })} />
                    </Field>
                    <Field label="Cắt dọc" hint={`${podcast.focus_y}%`}>
                      <input type="range" min={0} max={100} aria-label="Tâm khung cắt dọc" title="Chỉ có tác dụng với ảnh nền dọc" className="w-full accent-primary" value={podcast.focus_y} onChange={(event) => updatePodcast({ focus_y: Number(event.target.value) })} />
                    </Field>
                    <Field label="Kích thước">
                      <select className={selectClass} value={podcast.size} onChange={(event) => updatePodcast({ size: Number(event.target.value) })}>
                        {PODCAST_COVER_SIZES.map((size) => <option key={size} value={size}>{size}×{size} px</option>)}
                      </select>
                    </Field>
                  </div>
                  <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Chữ trên bìa podcast">
                    <span className="text-xs font-medium">Chữ trên bìa</span>
                    <Button type="button" size="sm" variant={podcast.overlays ? "default" : "outline"} aria-pressed={Boolean(podcast.overlays)} onClick={() => setPodcastSeparate(true)}>Lớp phủ riêng</Button>
                    <Button type="button" size="sm" variant={podcast.overlays ? "outline" : "default"} aria-pressed={!podcast.overlays} title="Dùng lại thumbnail 16:9 đã có chữ, cắt thành hình vuông" onClick={() => setPodcastSeparate(false)}>Cắt từ thumbnail</Button>
                  </div>
                  <p className="text-[11px] text-muted-foreground">Chỉ đẩy lên YouTube khi bật Podcast ở <strong>Cấu hình → YouTube</strong>.</p>
                </>
              )}
            </CardContent>
          </Card>
          {podcast.enabled && podcast.overlays && (
            <OverlayDesigner
              key="podcast"
              variant="podcast"
              layers={podcast.overlays}
              onChange={(overlays) => updatePodcast({ overlays })}
              templates={templates}
              placeholders={response.placeholders.filter((item) => item.key === "book_title")}
              background={background?.is_video ? undefined : background?.path}
              focus={`${podcast.focus_x}% ${podcast.focus_y}%`}
              bookTitle={bookTitle}
            />
          )}
        </div>
      )}

      {step === "layers" && (
        <OverlayDesigner
          key="thumbnail"
          variant="thumbnail"
          layers={layers}
          onChange={(overlays) => setConfig((current) => (current ? { ...current, overlays } : current))}
          templates={templates}
          placeholders={response.placeholders}
          background={background?.is_video ? undefined : background?.path}
          bookTitle={bookTitle}
        />
      )}
      {step === "episodes" ? vaultPanel : null}

      {step === "branding" && (
        <>
      {/* Branding section */}
      <Card>
        <CardContent className="space-y-4 p-4">
          <div className="flex items-center justify-between">
            <div>
              <div className="text-sm font-semibold">Thương hiệu (Branding)</div>
              <div className="text-xs text-muted-foreground">
                {brandingMode === "inherit"
                  ? "Đang dùng mặc định toàn cục. Chuyển sang tùy chỉnh để riêng sách này."
                  : "Sách này có cấu hình thương hiệu riêng."}
              </div>
            </div>
            <div className="flex items-center gap-2">
              {brandingMode === "custom" && (
                <Button type="button" variant="ghost" size="sm" onClick={resetBrandingToInherit}>
                  Về mặc định
                </Button>
              )}
              <Button
                type="button"
                size="sm"
                variant={brandingMode === "inherit" ? "default" : "outline"}
                onClick={() => {
                  if (brandingMode === "inherit") {
                    setBrandingDraft(branding ? JSON.parse(JSON.stringify(branding)) : null);
                    setBrandingMode("custom");
                  }
                }}
              >
                {brandingMode === "inherit" ? "Tùy chỉnh" : "Đang tùy chỉnh"}
              </Button>
            </div>
          </div>

          {brandingMode === "custom" && brandingDraft && (
            <>
              <BrandingEditor
                branding={brandingDraft}
                onChange={setBrandingDraft}
                logoBrowserOpen={logoBrowserOpen}
                onLogoBrowserOpenChange={setLogoBrowserOpen}
              />
              <div className="flex flex-wrap items-center gap-2">
                <Button type="button" size="sm" disabled={brandingSaving} onClick={saveBranding}>
                  {brandingSaving ? "Đang lưu branding..." : "Lưu branding & tạo lại thumbnail"}
                </Button>
                <span className="text-[11px] text-muted-foreground">
                  Lưu branding cũng tạo lại thumbnail/podcast cover (nếu bật) để thấy ngay.
                </span>
              </div>
            </>
          )}
          {brandingMode === "inherit" && branding && (
            <div className="rounded-md bg-muted/30 p-3 text-xs text-muted-foreground">
              <div className="font-medium text-foreground mb-1">Giá trị hiện tại (inherit):</div>
              <div>Watermark: {branding.watermark.enabled ? `"${branding.watermark.text}"` : "Tắt"}</div>
              <div>Logo: {branding.logo.enabled ? (branding.logo.path.split("/").pop() || "Đã chọn") : "Tắt"}</div>
              <div>Mục tiêu: {[
                branding.targets.thumbnail && "Thumbnail",
                branding.targets.podcast && "Podcast",
                branding.targets.video && "Video",
              ].filter(Boolean).join(", ") || "Không"}</div>
            </div>
          )}
        </CardContent>
      </Card>
        </>
      )}

      {/* Logo Browser Dialog for per-book branding */}
      {logoBrowserOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
          <div className="mx-4 flex h-[80vh] w-full max-w-4xl flex-col rounded-lg border border-border bg-card shadow-xl">
            <div className="flex items-center justify-between border-b border-border px-4 py-3">
              <span className="text-sm font-semibold">Chọn logo</span>
              <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => setLogoBrowserOpen(false)}>
                <X className="h-4 w-4" />
              </Button>
            </div>
            <div className="flex-1 overflow-hidden">
              <MediaBrowser
                category="logos"
                selectedPath={brandingDraft?.logo.path || null}
                onSelect={(entry: MediaEntry) => {
                  setBrandingDraft((prev) => prev ? { ...prev, logo: { ...prev.logo, path: entry.path } } : prev);
                  setLogoBrowserOpen(false);
                }}
                height="100%"
              />
            </div>
          </div>
        </div>
      )}

        </div>

        <aside className="space-y-4 xl:sticky xl:top-4">
          <Card>
            <CardContent className="space-y-3 p-3">
              <div className="flex items-center justify-between gap-2 text-xs font-semibold">
                {step === "podcast" ? "Bìa podcast" : "Xem trước"}
                {step === "podcast" && podcast.enabled && <span className="font-normal text-muted-foreground">{podcast.size}×{podcast.size}px</span>}
              </div>
              {step === "podcast" ? (
                podcast.enabled && coverPreview ? (
                  <img src={coverPreview} alt="Ảnh bìa podcast" className="aspect-square w-full rounded-md border border-border object-cover" />
                ) : (
                  <div className="flex aspect-square items-center justify-center rounded-md border border-dashed border-border bg-muted/30 px-3 text-center text-[11px] text-muted-foreground">
                    {!podcast.enabled ? "Chưa bật ảnh bìa podcast" : background?.is_video ? "Background video không preview được" : "Đang dựng preview…"}
                  </div>
                )
              ) : preview ? (
                <img src={preview} alt="Overlay preview" className="w-full rounded-md border border-border object-contain" />
              ) : (
                <div className="flex aspect-video items-center justify-center rounded-md border border-dashed border-border bg-muted/30 px-3 text-center text-[11px] text-muted-foreground">
                  {background?.is_video ? "Background video không preview được" : "Chọn nền để xem trước overlay"}
                </div>
              )}
              {background && <p className="text-[11px] text-muted-foreground">Nền chung: {background.name}</p>}
              {step !== "podcast" && <p className="text-[11px] leading-4 text-muted-foreground">Ảnh Vault/AI riêng của từng tập luôn thắng nền chung; tập 1 luôn giữ ảnh chính của sách.</p>}
            </CardContent>
          </Card>
          <Card>
            <CardContent className="space-y-2 p-3">
              {step === "podcast" ? (
                <Button type="button" className="w-full" disabled={saving || !podcast.enabled} onClick={() => void save("podcast")}>{saving ? "Đang lưu..." : "Lưu & tạo lại ảnh bìa"}</Button>
              ) : (
                <Button type="button" className="w-full" disabled={saving || !patchIds.length} onClick={() => void save("all")}>{saving ? "Đang lưu..." : "Lưu & tạo lại thumbnail"}</Button>
              )}
              <Button type="button" variant="outline" className="w-full" disabled={saving} onClick={() => void save()}>Chỉ lưu cấu hình</Button>
            </CardContent>
          </Card>
        </aside>
      </div>
    </div>
  );
}
