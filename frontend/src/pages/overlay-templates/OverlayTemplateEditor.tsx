import React, { useEffect, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { Save } from "lucide-react";
import { postJson, put } from "@/api";
import { Header, LoadingState } from "@/components/common/Header";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { confirmDialog } from "@/components/ui/confirm";
import { showToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";
import { LayerList } from "@/pages/book-detail/LayerList";
import { OverlayVariant, Placeholder, TEMPLATES_API, fetchTemplates, newLayer, normalizeLayer } from "@/pages/book-detail/overlayTemplates";
import { Field, fieldClass } from "@/pages/book-detail/parts";
import { OverlayLayer, errorText } from "@/pages/book-detail/types";
import { SampleBackgroundSelect, useSampleBackground } from "./SampleBackground";
import { VariantSwitch } from "./VariantSwitch";

type Draft = {
  name: string;
  tone: string;
  layers: OverlayLayer[];
  /** null: bìa podcast suy từ các lớp thumbnail. */
  podcast_layers: OverlayLayer[] | null;
};

const LIST_PATH = "/overlay-templates";
const NO_BOX: OverlayLayer["box"] = { enabled: false, color: "#000000", opacity: 90, padding_x: 38, padding_y: 14, radius: 0 };

/** Mẫu mới: đủ ba lớp tập, tựa đề, chương để sửa tiếp. */
const blankDraft = (): Draft => ({
  name: "",
  tone: "",
  layers: [
    { ...newLayer("Tập {episode}"), font_size: 66, margin: 54 },
    { ...newLayer("{book_title}"), position: "bottom", font_size: 120, margin: 54, offset_y: -86, text_color: "#FFFFFF", stroke_width: 10, box: NO_BOX },
    { ...newLayer("Chương {chapter}"), position: "bottom", font_size: 58, margin: 54, text_color: "#FACC15", stroke_width: 8, box: NO_BOX },
  ],
  podcast_layers: null,
});

/** Tạo hoặc sửa một mẫu. `/overlay-templates/new?from=ID` tạo bản sao. */
export function OverlayTemplateEditor() {
  const { id } = useParams();
  const [params] = useSearchParams();
  const from = params.get("from");
  const navigate = useNavigate();
  const sample = useSampleBackground();
  const [draft, setDraft] = useState<Draft>();
  const [placeholders, setPlaceholders] = useState<Placeholder[]>([]);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [variant, setVariant] = useState<OverlayVariant>("thumbnail");
  const [title, setTitle] = useState("Kiếm Đạo Độc Tôn");
  const [preview, setPreview] = useState("");
  const [previewError, setPreviewError] = useState("");
  /** Nội dung lúc mở, để biết đã sửa hay chưa. */
  const original = useRef("");
  /** Lớp riêng của bìa trước khi chuyển sang tự động, để bật lại không mất. */
  const podcastDraft = useRef<OverlayLayer[]>(undefined);

  useEffect(() => {
    let alive = true;
    setDraft(undefined);
    setError("");
    fetchTemplates()
      .then((library) => {
        if (!alive) return;
        const source = library.templates.find((template) => String(template.id) === (id || from));
        if (!source && (id || from)) {
          setError("Không tìm thấy mẫu này.");
          return;
        }
        const next: Draft = source
          ? {
              name: id ? source.name : `${source.name} (bản sao)`,
              tone: source.tone,
              layers: source.layers,
              podcast_layers: source.podcast_custom ? source.podcast_layers : null,
            }
          : blankDraft();
        original.current = JSON.stringify(next);
        podcastDraft.current = undefined;
        setPlaceholders(library.placeholders);
        setDraft(next);
      })
      .catch((err) => alive && setError(errorText(err)));
    return () => {
      alive = false;
    };
  }, [id, from]);

  const dirty = Boolean(draft) && JSON.stringify(draft) !== original.current;
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const square = variant === "podcast";
  const layers = draft?.layers;
  const podcastLayers = draft?.podcast_layers;
  useEffect(() => {
    if (!layers) return;
    // Hủy lượt cũ: ảnh trả về trễ không được đè lên bản xem trước mới hơn.
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const response = await fetch(`${TEMPLATES_API}/preview`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ layers, podcast_layers: podcastLayers, square, background_path: sample.path || "", book_title: title }),
          signal: controller.signal,
        });
        if (!response.ok) throw new Error((await response.json().catch(() => null))?.detail || `Lỗi ${response.status}`);
        setPreview(URL.createObjectURL(await response.blob()));
        setPreviewError("");
      } catch (err) {
        if (!controller.signal.aborted) setPreviewError(errorText(err));
      }
    }, 250);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [layers, podcastLayers, square, sample.path, title]);

  useEffect(() => () => {
    if (preview) URL.revokeObjectURL(preview);
  }, [preview]);

  if (error) {
    return (
      <div className="space-y-4">
        <Header title="Mẫu thumbnail" action={<Button size="sm" variant="outline" onClick={() => navigate(LIST_PATH)}>Về danh sách</Button>} />
        <div role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-900">{error}</div>
      </div>
    );
  }
  if (!draft) return <LoadingState text="Đang tải mẫu..." />;

  const update = (patch: Partial<Draft>) => setDraft((current) => (current ? { ...current, ...patch } : current));

  const setPodcastCustom = async (custom: boolean) => {
    if (custom === (draft.podcast_layers !== null)) return;
    if (!custom) {
      podcastDraft.current = draft.podcast_layers || undefined;
      update({ podcast_layers: null });
      return;
    }
    if (podcastDraft.current) {
      update({ podcast_layers: podcastDraft.current });
      return;
    }
    try {
      const result = await postJson<{ layers: OverlayLayer[] }>(`${TEMPLATES_API}/podcast-layers`, { layers: draft.layers });
      update({ podcast_layers: result.layers.map(normalizeLayer) });
    } catch (err) {
      showToast(errorText(err), "error");
    }
  };

  const leave = async () => {
    if (dirty && !(await confirmDialog({ title: "Bỏ các thay đổi chưa lưu?", confirmLabel: "Bỏ thay đổi", cancelLabel: "Ở lại" }))) return;
    navigate(LIST_PATH);
  };

  const save = async () => {
    setSaving(true);
    try {
      if (id) await put(`${TEMPLATES_API}/${id}`, draft);
      else await postJson(TEMPLATES_API, draft);
      showToast(`Đã lưu mẫu "${draft.name.trim()}".`, "success");
      navigate(LIST_PATH);
    } catch (err) {
      showToast(errorText(err), "error");
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4">
      <Header
        title={id ? "Sửa mẫu" : from ? "Nhân bản mẫu" : "Tạo mẫu"}
        action={
          <>
            <Button size="sm" variant="outline" onClick={() => void leave()}>Về danh sách</Button>
            <Button size="sm" disabled={saving || !draft.name.trim() || (Boolean(id) && !dirty)} onClick={() => void save()}><Save className="h-4 w-4" /> {saving ? "Đang lưu..." : "Lưu mẫu"}</Button>
          </>
        }
      />

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_420px]">
        <div className="min-w-0 space-y-4">
          <Card>
            <CardContent className="grid gap-3 p-4 sm:grid-cols-[1fr_2fr]">
              <Field label="Tên mẫu"><input className={fieldClass} maxLength={80} value={draft.name} onChange={(event) => update({ name: event.target.value })} /></Field>
              <Field label="Mô tả ngắn"><input className={fieldClass} maxLength={200} value={draft.tone} onChange={(event) => update({ tone: event.target.value })} /></Field>
            </CardContent>
          </Card>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <VariantSwitch value={variant} onChange={setVariant} />
            {square && (
              <div className="flex gap-1.5" role="group" aria-label="Lớp chữ của bìa podcast">
                <Button type="button" size="sm" variant={draft.podcast_layers ? "outline" : "default"} aria-pressed={!draft.podcast_layers} title={'Nhãn "Sách nói" và tên sách, theo kiểu chữ của thumbnail'} onClick={() => void setPodcastCustom(false)}>Theo thumbnail</Button>
                <Button type="button" size="sm" variant={draft.podcast_layers ? "default" : "outline"} aria-pressed={Boolean(draft.podcast_layers)} onClick={() => void setPodcastCustom(true)}>Lớp riêng</Button>
              </div>
            )}
          </div>

          {!square ? (
            <LayerList key="thumbnail" layers={draft.layers} onChange={(next) => update({ layers: next })} placeholders={placeholders} newText="Tập {episode}" />
          ) : draft.podcast_layers ? (
            <LayerList key="podcast" layers={draft.podcast_layers} onChange={(next) => update({ podcast_layers: next })} placeholders={placeholders.filter((item) => item.key === "book_title")} newText="{book_title}" />
          ) : null}
        </div>

        <aside className="xl:sticky xl:top-4">
          <Card>
            <CardContent className="space-y-3 p-3">
              {preview ? (
                <img src={preview} alt="Xem trước mẫu" className={cn("w-full rounded-md border border-border", square ? "aspect-square" : "aspect-video")} />
              ) : (
                <div className={cn("rounded-md border border-dashed border-border bg-muted/30", square ? "aspect-square" : "aspect-video")} />
              )}
              {previewError && <p role="alert" className="text-xs text-red-700">{previewError}</p>}
              <Field label="Tên sách thử"><input className={fieldClass} value={title} onChange={(event) => setTitle(event.target.value)} /></Field>
              <div className="space-y-1.5 text-xs font-medium">
                Ảnh nền thử
                <SampleBackgroundSelect sample={sample} />
              </div>
            </CardContent>
          </Card>
        </aside>
      </div>
    </div>
  );
}