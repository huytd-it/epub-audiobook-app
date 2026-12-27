import React from "react";
import { FontCatalog, cssFontFor, useFontCatalog } from "@/lib/fonts";
import { cn } from "@/lib/utils";
import { OverlayLayer } from "./types";

const SAMPLE = { episode: "001", patch_index: "0", patch_name: "Mở đầu", chapter: "1-10", chapter_start: "1", chapter_end: "10" };

/** Màu #RRGGBB kèm độ mờ theo %. */
const withAlpha = (color: string, opacity: number) =>
  `${color}${Math.round(Math.max(0, Math.min(100, opacity)) * 2.55).toString(16).padStart(2, "0")}`;

/** Vẽ gần đúng một layer bằng CSS theo cùng quy tắc với server. Số đo tính theo
 * cạnh ngắn 1080px nên khung chứa phải là 16:9 hoặc 1:1 (`cqh` = cạnh ngắn). */
function layerStyle(layer: OverlayLayer, catalog: FontCatalog): { block: React.CSSProperties; text: React.CSSProperties } {
  const u = (px: number) => `${(px / 10.8).toFixed(3)}cqh`;
  const { box } = layer;
  const move: string[] = [];
  const block: React.CSSProperties = { position: "absolute", width: "max-content" };
  if (layer.position === "top") block.top = u(layer.margin + layer.offset_y);
  else if (layer.position === "bottom") block.bottom = u(layer.margin - layer.offset_y);
  else {
    block.top = `calc(50% + ${u(layer.offset_y)})`;
    move.push("translateY(-50%)");
  }
  if (layer.alignment === "left") block.left = u(layer.margin + layer.offset_x);
  else if (layer.alignment === "right") block.right = u(layer.margin - layer.offset_x);
  else {
    block.left = `calc(50% + ${u(layer.offset_x)})`;
    move.push("translateX(-50%)");
  }
  if (move.length) block.transform = move.join(" ");
  if (box.enabled) {
    const stops = box.gradient?.stops || [];
    block.padding = `${u(box.padding_y)} ${u(box.padding_x)}`;
    block.borderRadius = u(box.radius);
    block.background = stops.length >= 2
      ? `linear-gradient(90deg, ${stops.map((stop) => withAlpha(stop, box.opacity)).join(", ")})`
      : withAlpha(box.color, box.opacity);
    if (box.border?.width) block.boxShadow = `inset 0 0 0 ${u(box.border.width)} ${box.border.color}`;
    if (box.inner?.width) {
      block.outline = `${u(box.inner.width)} solid ${box.inner.color}`;
      block.outlineOffset = u(-(box.border?.width || 0) - box.inner.gap - box.inner.width);
    }
  }
  const glow = layer.glow?.blur ? layer.glow : undefined;
  // Bóng của server toả đều quanh chữ, nhìn như viền dày thêm.
  const stroke = layer.stroke_width + (layer.shadow.enabled ? layer.shadow.offset : 0);
  const text: React.CSSProperties = {
    ...cssFontFor(layer.font_path, catalog),
    fontSize: u(layer.font_size),
    lineHeight: "normal",
    color: layer.text_color,
    textTransform: layer.text_transform === "titlecase" ? "capitalize" : layer.text_transform,
    ...(layer.vertical
      ? { writingMode: "vertical-rl", maxHeight: `${layer.max_height ?? 72}cqh` }
      : { textAlign: layer.alignment, maxWidth: `${layer.max_width}cqw` }),
    ...(stroke
      ? { WebkitTextStroke: `${u(stroke * 2)} ${layer.stroke_width ? layer.stroke_color : layer.shadow.color}`, paintOrder: "stroke fill" }
      : {}),
    ...(glow ? { textShadow: `0 0 ${u(glow.blur * 2)} ${glow.color}, 0 0 ${u(glow.blur)} ${glow.color2 || glow.color}` } : {}),
  };
  return { block, text };
}

/** Bản xem trước nhanh bằng CSS cho lưới mẫu; ảnh thật do server vẽ. */
export function LayerPreview({ layers, square, background, focus, bookTitle }: {
  layers: OverlayLayer[];
  square: boolean;
  background?: string;
  /** Tâm cắt nền, dạng `object-position`. */
  focus?: string;
  bookTitle: string;
}) {
  const catalog = useFontCatalog();
  const values: Record<string, string> = { ...SAMPLE, book_title: bookTitle };
  return (
    <span
      aria-hidden
      className={cn("relative block overflow-hidden bg-slate-700", square ? "aspect-square" : "aspect-video")}
      style={{ containerType: "size" }}
    >
      {background && (
        <img src={`/video/backgrounds/preview?path=${encodeURIComponent(background)}`} alt="" loading="lazy" decoding="async" className="absolute inset-0 h-full w-full object-cover" style={{ objectPosition: focus }} />
      )}
      {layers.map((layer, index) => {
        const { block, text } = layerStyle(layer, catalog);
        return (
          <span key={index} style={block}>
            <span className="block" style={text}>{layer.text.replace(/\{(\w+)\}/g, (match, key) => values[key] ?? match)}</span>
          </span>
        );
      })}
    </span>
  );
}
