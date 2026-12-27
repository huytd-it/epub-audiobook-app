import { useCallback, useEffect, useState } from "react";
import { api } from "@/api";
import { OverlayLayer, errorText } from "./types";

/** Lớp chữ của thumbnail từng tập (16:9) hoặc của bìa podcast (1:1). */
export type OverlayVariant = "thumbnail" | "podcast";

export type Placeholder = { key: string; label: string };

/** Một mẫu trong thư viện (bảng overlay_template). */
export type OverlayTemplate = {
  id: number;
  name: string;
  tone: string;
  /** Mẫu đi kèm app: khôi phục được sau khi sửa hoặc xóa. */
  builtin: boolean;
  modified: boolean;
  layers: OverlayLayer[];
  podcast_layers: OverlayLayer[];
  /** false: lớp bìa podcast được suy từ các lớp thumbnail. */
  podcast_custom: boolean;
};

export type TemplateLibrary = {
  templates: OverlayTemplate[];
  /** Số mẫu gốc đã bị xóa. */
  missing_builtin: number;
  placeholders: Placeholder[];
};

export const TEMPLATES_API = "/api/overlay-templates";

/** Dạng phẳng mà server lưu cho viền và gradient của box. */
type SavedBox = OverlayLayer["box"] & {
  border_width?: number;
  border_color?: string;
  inner_width?: number;
  inner_color?: string;
  inner_gap?: number;
  gradient_stops?: string[];
};

/** Đưa layer đọc từ server về dạng form đang dùng, để viền và gradient đã lưu hiện lại đúng. */
export function normalizeLayer(layer: OverlayLayer): OverlayLayer {
  const { border_width, border_color, inner_width, inner_color, inner_gap, gradient_stops, ...box } = layer.box as SavedBox;
  if (!box.border && border_width) box.border = { width: border_width, color: border_color || "#000000" };
  if (!box.inner && inner_width) box.inner = { width: inner_width, color: inner_color || "#000000", gap: inner_gap || 0 };
  if (!box.gradient && gradient_stops && gradient_stops.length >= 2) box.gradient = { stops: gradient_stops };
  return { ...layer, box };
}

export const newLayer = (text: string): OverlayLayer => ({
  text,
  position: "top",
  alignment: "left",
  font_size: 86,
  font_path: "",
  text_transform: "none",
  line_spacing: 8,
  max_width: 90,
  stroke_width: 0,
  stroke_color: "#000000",
  text_color: "#111111",
  margin: 40,
  offset_x: 0,
  offset_y: 0,
  shadow: { enabled: false, color: "#000000", offset: 0 },
  box: { enabled: true, color: "#FACC15", opacity: 96, padding_x: 38, padding_y: 20, radius: 10 },
});

export async function fetchTemplates(): Promise<TemplateLibrary> {
  const library = await api<TemplateLibrary>(TEMPLATES_API);
  return {
    ...library,
    templates: library.templates.map((template) => ({
      ...template,
      layers: template.layers.map(normalizeLayer),
      podcast_layers: template.podcast_layers.map(normalizeLayer),
    })),
  };
}

/** Thư viện mẫu; tải lại khi quay về tab trình duyệt để thấy mẫu vừa thêm ở nơi khác. */
export function useOverlayTemplates() {
  const [library, setLibrary] = useState<TemplateLibrary>();
  const [error, setError] = useState("");
  const reload = useCallback(async () => {
    try {
      setLibrary(await fetchTemplates());
      setError("");
    } catch (err) {
      setError(errorText(err));
    }
  }, []);
  useEffect(() => {
    void reload();
    const onFocus = () => void reload();
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [reload]);
  return { library, error, reload };
}

export const layersOf = (template: OverlayTemplate, variant: OverlayVariant) =>
  variant === "podcast" ? template.podcast_layers : template.layers;

/** Mẫu đang dùng: so kiểu các lớp với mẫu, bỏ qua phần chữ vì người dùng hay sửa. */
export function matchTemplate(templates: OverlayTemplate[], layers: OverlayLayer[], variant: OverlayVariant) {
  const style = (items: OverlayLayer[]) =>
    JSON.stringify(items.map((layer) => [layer.font_path, layer.font_size, layer.text_color, layer.position, layer.alignment, layer.box.enabled && layer.box.color]));
  const current = style(layers);
  return templates.find((template) => style(layersOf(template, variant)) === current);
}
