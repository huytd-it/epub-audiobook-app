import React, { useState } from "react";
import { ChevronDown, ChevronUp, Copy, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FontFileSelect } from "@/components/common/FontSelect";
import { Placeholder, newLayer } from "./overlayTemplates";
import { CheckField, Field, fieldClass, selectClass } from "./parts";
import { OverlayLayer } from "./types";

/** Sửa từng lớp chữ: nội dung, vị trí, kiểu chữ, khung nền, thứ tự. */
export function LayerList({ layers, onChange, placeholders, newText }: {
  layers: OverlayLayer[];
  onChange: (layers: OverlayLayer[]) => void;
  placeholders: Placeholder[];
  /** Chữ của lớp mới thêm. */
  newText: string;
}) {
  const [openLayer, setOpenLayer] = useState<number | null>(null);
  const update = (index: number, patch: Partial<OverlayLayer>) =>
    onChange(layers.map((layer, layerIndex) => (layerIndex === index ? { ...layer, ...patch } : layer)));
  const swap = (from: number, to: number) => {
    const next = [...layers];
    [next[from], next[to]] = [next[to], next[from]];
    onChange(next);
    setOpenLayer((open) => (open === from ? to : open === to ? from : open));
  };

  return (
    <div className="space-y-4">
      {layers.map((layer, index) => (
        <Card key={index}>
          <CardContent className="space-y-4 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <button type="button" className="flex min-w-0 items-center gap-2 text-left" aria-expanded={openLayer === index} onClick={() => setOpenLayer(openLayer === index ? null : index)}>
                {openLayer === index ? <ChevronUp className="h-4 w-4 shrink-0" /> : <ChevronDown className="h-4 w-4 shrink-0" />}
                <strong className="text-sm">Lớp {index + 1}</strong>
                <span className="max-w-[420px] truncate text-xs font-normal text-muted-foreground">{layer.text || "(trống)"} · {layer.position}/{layer.alignment} · {layer.font_size}px</span>
              </button>
              <div className="flex gap-1">
                <Button type="button" size="sm" variant="outline" disabled={index === 0} onClick={() => swap(index, index - 1)}>Lên</Button>
                <Button type="button" size="sm" variant="outline" disabled={index === layers.length - 1} onClick={() => swap(index, index + 1)}>Xuống</Button>
                <Button type="button" size="sm" variant="outline" onClick={() => { const copy = { ...layer, box: { ...layer.box }, shadow: { ...layer.shadow } }; const next = [...layers]; next.splice(index + 1, 0, copy); onChange(next); setOpenLayer(index + 1); }}><Copy className="h-3.5 w-3.5" /> Nhân bản</Button>
                <Button type="button" size="sm" variant="ghost" onClick={() => { onChange(layers.filter((_, itemIndex) => itemIndex !== index)); setOpenLayer((prev) => (prev === index ? null : prev !== null && prev > index ? prev - 1 : prev)); }}>Xóa</Button>
              </div>
            </div>
            {openLayer === index && (
            <div className="space-y-4">

            <Field label="Nội dung"><input className={fieldClass} value={layer.text} onChange={(event) => update(index, { text: event.target.value })} /></Field>
            <div className="flex flex-wrap gap-1.5">
              {placeholders.map((item) => (
                <Button key={item.key} type="button" size="sm" variant="outline" onClick={() => update(index, { text: layer.text + "{" + item.key + "}" })} title={item.label}>
                  {"{" + item.key + "}"} {item.label}
                </Button>
              ))}
            </div>

            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              <Field label="Position"><select className={selectClass} value={layer.position} onChange={(event) => update(index, { position: event.target.value as OverlayLayer["position"] })}><option value="top">Top</option><option value="center">Center</option><option value="bottom">Bottom</option></select></Field>
              <Field label="Alignment"><select className={selectClass} value={layer.alignment} onChange={(event) => update(index, { alignment: event.target.value as OverlayLayer["alignment"] })}><option value="left">Left</option><option value="center">Center</option><option value="right">Right</option></select></Field>
              <Field label="Font size"><input type="number" min={12} max={200} className={fieldClass} value={layer.font_size} onChange={(event) => update(index, { font_size: Number(event.target.value) })} /></Field>
              <Field label="Font"><FontFileSelect value={layer.font_path} onChange={(font_path) => update(index, { font_path })} /></Field>
              <Field label="Kiểu chữ"><select className={selectClass} value={layer.text_transform || "none"} onChange={(event) => update(index, { text_transform: event.target.value as OverlayLayer["text_transform"] })}><option value="none">Giữ nguyên</option><option value="uppercase">CHỮ HOA</option><option value="lowercase">chữ thường</option><option value="titlecase">Viết Hoa Từng Từ</option></select></Field>
              <Field label="Text color"><input type="color" className={fieldClass} value={layer.text_color} onChange={(event) => update(index, { text_color: event.target.value })} /></Field>
            </div>

            <details className="rounded-md border border-border">
              <summary className="cursor-pointer px-3 py-2 text-xs font-semibold">Nâng cao — khoảng dòng, viền chữ, bóng, box nền, lề & lệch vị trí</summary>
              <div className="space-y-4 border-t border-border p-3">
                <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                  <Field label="Khoảng cách dòng"><input type="number" min={0} max={100} className={fieldClass} value={layer.line_spacing ?? 8} onChange={(event) => update(index, { line_spacing: Number(event.target.value) })} /></Field>
                  <Field label="Chiều rộng tối đa (%)"><input type="number" min={20} max={100} className={fieldClass} value={layer.max_width ?? 90} onChange={(event) => update(index, { max_width: Number(event.target.value) })} /></Field>
                  <Field label="Độ dày viền chữ"><input type="number" min={0} max={20} className={fieldClass} value={layer.stroke_width ?? 0} onChange={(event) => update(index, { stroke_width: Number(event.target.value) })} /></Field>
                  <Field label="Màu viền chữ"><input type="color" className={fieldClass} value={layer.stroke_color || "#000000"} onChange={(event) => update(index, { stroke_color: event.target.value })} /></Field>
                  <Field label="Margin"><input type="number" className={fieldClass} value={layer.margin} onChange={(event) => update(index, { margin: Number(event.target.value) })} /></Field>
                  <Field label="Offset X"><input type="number" className={fieldClass} value={layer.offset_x} onChange={(event) => update(index, { offset_x: Number(event.target.value) })} /></Field>
                  <Field label="Offset Y"><input type="number" className={fieldClass} value={layer.offset_y} onChange={(event) => update(index, { offset_y: Number(event.target.value) })} /></Field>
                </div>

                <div className="grid gap-4 lg:grid-cols-2">
                  <div className="space-y-3">
                    <CheckField label="Đổ bóng" checked={layer.shadow.enabled} onChange={(enabled) => update(index, { shadow: { ...layer.shadow, enabled } })} />
                    <div className="grid grid-cols-2 gap-3">
                      <Field label="Màu bóng"><input type="color" className={fieldClass} value={layer.shadow.color} onChange={(event) => update(index, { shadow: { ...layer.shadow, color: event.target.value } })} /></Field>
                      <Field label="Độ lệch"><input type="number" min={0} max={20} className={fieldClass} value={layer.shadow.offset} onChange={(event) => update(index, { shadow: { ...layer.shadow, offset: Number(event.target.value) } })} /></Field>
                    </div>
                  </div>
                  <div className="space-y-3">
                    <CheckField label="Hiện box nền" checked={layer.box.enabled} onChange={(enabled) => update(index, { box: { ...layer.box, enabled } })} />
                    <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
                      <Field label="Màu"><input type="color" className={fieldClass} value={layer.box.color} onChange={(event) => update(index, { box: { ...layer.box, color: event.target.value } })} /></Field>
                      <Field label="Opacity"><input type="number" min={0} max={100} className={fieldClass} value={layer.box.opacity} onChange={(event) => update(index, { box: { ...layer.box, opacity: Number(event.target.value) } })} /></Field>
                      <Field label="Padding X"><input type="number" min={0} max={200} className={fieldClass} value={layer.box.padding_x} onChange={(event) => update(index, { box: { ...layer.box, padding_x: Number(event.target.value) } })} /></Field>
                      <Field label="Padding Y"><input type="number" min={0} max={200} className={fieldClass} value={layer.box.padding_y} onChange={(event) => update(index, { box: { ...layer.box, padding_y: Number(event.target.value) } })} /></Field>
                      <Field label="Bo góc"><input type="number" min={0} max={200} className={fieldClass} value={layer.box.radius} onChange={(event) => update(index, { box: { ...layer.box, radius: Number(event.target.value) } })} /></Field>
                    </div>
                  </div>
                </div>
                <div className="grid gap-3 border-t border-border pt-3 sm:grid-cols-2">
                  <div className="space-y-2 rounded-md border border-border p-3">
                    <div className="text-xs font-semibold">Viền box & gradient</div>
                    <div className="grid grid-cols-2 gap-2">
                      <Field label="Viền ngoài (px)"><input type="number" min={0} max={40} className={fieldClass} value={layer.box.border?.width ?? 0} onChange={(event) => update(index, { box: { ...layer.box, border: { width: Number(event.target.value) || 0, color: layer.box.border?.color || "#D8A84E" } } })} /></Field>
                      <Field label="Màu viền ngoài"><input type="color" className={fieldClass} value={layer.box.border?.color || "#D8A84E"} onChange={(event) => update(index, { box: { ...layer.box, border: { width: layer.box.border?.width ?? 0, color: event.target.value } } })} /></Field>
                      <Field label="Viền trong (px)"><input type="number" min={0} max={40} className={fieldClass} value={layer.box.inner?.width ?? 0} onChange={(event) => update(index, { box: { ...layer.box, inner: { width: Number(event.target.value) || 0, color: layer.box.inner?.color || "#D8A84E", gap: layer.box.inner?.gap ?? 12 } } })} /></Field>
                      <Field label="Khoảng viền trong"><input type="number" min={0} max={200} className={fieldClass} value={layer.box.inner?.gap ?? 0} onChange={(event) => update(index, { box: { ...layer.box, inner: { width: layer.box.inner?.width ?? 0, color: layer.box.inner?.color || "#D8A84E", gap: Number(event.target.value) || 0 } } })} /></Field>
                    </div>
                    <Field label="Gradient ngang (mã màu, cách nhau bằng dấu phẩy)">
                      <input className={fieldClass} placeholder="#DC2626, #F97316, #FACC15" value={(layer.box.gradient?.stops || []).join(", ")} onChange={(event) => {
                        const stops = event.target.value.split(",").map((s) => s.trim()).filter(Boolean);
                        update(index, { box: { ...layer.box, gradient: stops.length >= 2 ? { stops } : undefined } });
                      }} />
                    </Field>
                    <p className="text-[11px] text-muted-foreground">Để trống trường gradient để dùng màu nền phẳng ở ô Màu phía trên.</p>
                  </div>
                  <div className="space-y-2 rounded-md border border-border p-3">
                    <div className="text-xs font-semibold">Quầng sáng & chữ dọc</div>
                    <CheckField label="Xoay chữ dọc (90°)" checked={Boolean(layer.vertical)} onChange={(value) => update(index, { vertical: value })} />
                    <div className="grid grid-cols-2 gap-2">
                      <Field label="Giới hạn chiều cao dọc (%)"><input type="number" min={20} max={100} className={fieldClass} value={layer.max_height ?? 72} disabled={!layer.vertical} onChange={(event) => update(index, { max_height: Number(event.target.value) || 72 })} /></Field>
                      <Field label="Bán kính mờ sáng (glow)"><input type="number" min={0} max={80} className={fieldClass} value={layer.glow?.blur ?? 0} onChange={(event) => update(index, { glow: { blur: Number(event.target.value) || 0, color: layer.glow?.color || "#FF8A3D", color2: layer.glow?.color2 } })} /></Field>
                      <Field label="Màu sáng"><input type="color" className={fieldClass} value={layer.glow?.color || "#FF8A3D"} onChange={(event) => update(index, { glow: { blur: layer.glow?.blur ?? 0, color: event.target.value, color2: layer.glow?.color2 } })} /></Field>
                      <Field label="Màu sáng phụ"><input type="color" className={fieldClass} value={layer.glow?.color2 || "#FF5A2A"} onChange={(event) => update(index, { glow: { blur: layer.glow?.blur ?? 0, color: layer.glow?.color || "#FF8A3D", color2: event.target.value } })} /></Field>
                    </div>
                    <p className="text-[11px] text-muted-foreground">Glow &gt; 0 sẽ làm mờ quầng sáng quanh chữ (cần tải lại preview). Chữ dọc tự thu nhỏ nếu tràn khung.</p>
                  </div>
                </div>
              </div>
            </details>
            </div>)}

          </CardContent>
        </Card>
      ))}

      <Button type="button" variant="outline" onClick={() => { onChange([...layers, newLayer(newText)]); setOpenLayer(layers.length); }}>
        <Plus className="h-3.5 w-3.5" /> Thêm lớp chữ
      </Button>
    </div>
  );
}
