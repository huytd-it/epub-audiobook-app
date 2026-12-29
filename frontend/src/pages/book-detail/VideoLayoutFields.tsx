import React, { useEffect, useRef, useState } from "react";
import { Layers, Plus, Trash2, Type } from "lucide-react";
import { Button } from "@/components/ui/button";
import { FontFileSelect } from "@/components/common/FontSelect";
import { cn } from "@/lib/utils";
import { cssFontFor, useFontCatalog } from "@/lib/fonts";
import { VideoConfig, VideoTextOverlay } from "./types";
import { CheckField, Field, fieldClass, selectClass } from "./parts";

const CARD_DEFAULT_MIN = 70;
const CARD_DEFAULT_MAX = 80;
const CARD_LIMIT_MIN = 30;
const CARD_LIMIT_MAX = 100;
const CARD_POSITION_DEFAULT = 50;
const MAX_TEXT_LAYERS = 6;

export const DEFAULT_TEXT_OVERLAY: VideoTextOverlay = {
  enabled: true,
  text: "{book_title}",
  font_path: "",
  font_size: 48,
  color: "#ffffff",
  opacity: 100,
  x: 50,
  y: 8,
  align: "center",
  max_width: 80,
  stroke_width: 2,
  stroke_color: "#000000",
  box_enabled: false,
  box_color: "#000000",
  box_opacity: 50,
  box_padding: 16,
};

const PLACEHOLDERS = ["{book_title}", "{patch_name}", "{episode}", "{chapter}", "{chapter_start}", "{chapter_end}"];
const PREVIEW_SAMPLE: Record<string, string> = {
  "{book_title}": "Tên truyện",
  "{patch_name}": "Tập 12",
  "{episode}": "012",
  "{chapter}": "111-120",
  "{chapter_start}": "111",
  "{chapter_end}": "120",
};

function rgba(hex: string, opacity: number) {
  const value = /^#[0-9a-f]{6}$/i.test(hex) ? hex : "#000000";
  const n = parseInt(value.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${Math.max(0, Math.min(1, opacity))})`;
}

/** Khung xem trước 16:9; trả về hệ số px-trên-khung-1080p để vẽ đúng tỉ lệ. */
function PreviewStage({ className, children }: { className?: string; children: (scale: number) => React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [scale, setScale] = useState(0.3);
  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    const update = () => setScale(node.clientHeight / 1080 || 0.3);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return (
    <div
      ref={ref}
      className={cn(
        "relative aspect-video w-full overflow-hidden rounded-md border border-border",
        "bg-[radial-gradient(circle_at_30%_20%,#4b5563,#111827_70%)]",
        className
      )}
    >
      {children(scale)}
    </div>
  );
}

type CardConfig = Pick<
  VideoConfig,
  | "background_card_enabled"
  | "background_card_width_min"
  | "background_card_width_max"
  | "background_card_tilt_enabled"
  | "background_card_x"
  | "background_card_y"
>;

/** Chế độ card: ảnh gốc của sách/tập (chưa vẽ chữ, logo) làm nền, ảnh/video nền đặt lên thành card.
 * Chiều rộng + góc nghiêng ngẫu nhiên theo từng patch, cố định trong một video; có thể chỉnh vị trí
 * tâm card và tắt độ nghiêng. */
export function BackgroundCardFields({ config, onChange }: { config: CardConfig; onChange: (patch: Partial<CardConfig>) => void }) {
  const enabled = config.background_card_enabled ?? true;
  const low = config.background_card_width_min ?? CARD_DEFAULT_MIN;
  const high = config.background_card_width_max ?? CARD_DEFAULT_MAX;
  const tiltEnabled = config.background_card_tilt_enabled ?? true;
  const x = config.background_card_x ?? CARD_POSITION_DEFAULT;
  const y = config.background_card_y ?? CARD_POSITION_DEFAULT;
  const centered = x === CARD_POSITION_DEFAULT && y === CARD_POSITION_DEFAULT;
  const setLow = (value: number) => onChange({ background_card_width_min: value, background_card_width_max: Math.max(high, value) });
  const setHigh = (value: number) => onChange({ background_card_width_max: value, background_card_width_min: Math.min(low, value) });
  const outline = (width: number, dashed: boolean, rotate: number) => (
    <div
      className={cn("absolute aspect-video", dashed ? "border-2 border-dashed border-white/70" : "border-[3px] border-white bg-sky-900/80 shadow-[6px_10px_18px_rgba(0,0,0,0.55)]")}
      style={{
        width: `${width}%`,
        left: `${x}%`,
        top: `${y}%`,
        transform: `translate(-50%, -50%) rotate(${rotate}deg)`,
      }}
    />
  );

  return (
    <section className="space-y-3 rounded-md border border-border p-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 text-xs font-semibold">
            <Layers className="h-4 w-4 text-primary" /> Nền dạng card trên ảnh gốc
          </div>
          <p className="mt-1 text-[11px] leading-4 text-muted-foreground">
            Ảnh nền gốc của sách (chưa chèn chữ, logo) làm nền tĩnh, ảnh/video nền đặt lên trên như một tấm card có viền và bóng đổ. Có thể chỉnh
            vị trí và tắt độ nghiêng; chiều rộng (và góc nghiêng khi bật) được chọn ngẫu nhiên theo từng tập, giữ cố định suốt một video.
          </p>
        </div>
        <CheckField checked={enabled} onChange={(value) => onChange({ background_card_enabled: value })} label="Bật" />
      </div>
      <div className={enabled ? "grid gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]" : "pointer-events-none grid gap-3 opacity-45 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]"}>
        <PreviewStage>
          {() => (
            <>
              {outline((low + high) / 2, false, tiltEnabled ? -3 : 0)}
              {outline(low, true, 0)}
              {outline(high, true, 0)}
              <span className="absolute bottom-1 left-1 z-10 rounded bg-black/70 px-1.5 py-0.5 text-[10px] text-white/90">Viền trắng: card · Nét đứt: rộng nhỏ nhất / lớn nhất</span>
            </>
          )}
        </PreviewStage>
        <div className="space-y-3">
          <Field label={`Rộng nhỏ nhất: ${low}%`} hint="% chiều rộng khung hình">
            <input className="w-full accent-primary" type="range" min={CARD_LIMIT_MIN} max={CARD_LIMIT_MAX} step="1" value={low} onChange={(event) => setLow(Number(event.target.value))} />
          </Field>
          <Field label={`Rộng lớn nhất: ${high}%`} hint="Giới hạn max width của nền">
            <input className="w-full accent-primary" type="range" min={CARD_LIMIT_MIN} max={CARD_LIMIT_MAX} step="1" value={high} onChange={(event) => setHigh(Number(event.target.value))} />
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label={`Ngang (X): ${x}%`} hint="0 = trái · 100 = phải">
              <input className="w-full accent-primary" type="range" min={0} max={100} step="1" value={x} onChange={(event) => onChange({ background_card_x: Number(event.target.value) })} />
            </Field>
            <Field label={`Dọc (Y): ${y}%`} hint="0 = trên · 100 = dưới">
              <input className="w-full accent-primary" type="range" min={0} max={100} step="1" value={y} onChange={(event) => onChange({ background_card_y: Number(event.target.value) })} />
            </Field>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CheckField
              checked={tiltEnabled}
              onChange={(value) => onChange({ background_card_tilt_enabled: value })}
              label="Bật độ nghiêng ngẫu nhiên"
            />
            {!centered && (
              <button
                type="button"
                className="text-[11px] font-medium text-primary hover:underline"
                onClick={() => onChange({ background_card_x: CARD_POSITION_DEFAULT, background_card_y: CARD_POSITION_DEFAULT })}
              >
                Về chính giữa
              </button>
            )}
          </div>
          <p className="text-[11px] leading-4 text-muted-foreground">
            Mỗi tập nhận một chiều rộng ngẫu nhiên trong khoảng {low}%-{high}%.{" "}
            {tiltEnabled ? "Góc nghiêng ngẫu nhiên 1,5°-4,5°; tắt để card thẳng đứng." : "Card đang thẳng đứng (không nghiêng)."}{" "}
            Tâm card đặt tại {x}% ngang, {y}% dọc. Đặt hai giá trị rộng bằng nhau để cố định kích thước.
          </p>
        </div>
      </div>
    </section>
  );
}

/** Các lớp chữ đè lên toàn bộ video (vẽ một lần thành ảnh trong suốt khi render). */
export function VideoTextOverlayFields({ value, onChange }: { value: VideoTextOverlay[] | undefined; onChange: (layers: VideoTextOverlay[]) => void }) {
  const layers = value || [];
  const catalog = useFontCatalog();
  const update = (index: number, patch: Partial<VideoTextOverlay>) => onChange(layers.map((layer, i) => (i === index ? { ...layer, ...patch } : layer)));
  const remove = (index: number) => onChange(layers.filter((_, i) => i !== index));
  const add = () => onChange([...layers, { ...DEFAULT_TEXT_OVERLAY, y: layers.length ? Math.min(92, 8 + layers.length * 12) : 8 }]);
  const sample = (text: string) => PLACEHOLDERS.reduce((out, key) => out.split(key).join(PREVIEW_SAMPLE[key]), text);

  return (
    <section className="space-y-3 rounded-md border border-border p-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 text-xs font-semibold">
            <Type className="h-4 w-4 text-primary" /> Chữ trên video
          </div>
          <p className="mt-1 text-[11px] leading-4 text-muted-foreground">
            Lớp chữ cố định hiển thị suốt video, nằm dưới logo/watermark. Hỗ trợ placeholder: {PLACEHOLDERS.join(" ")}.
          </p>
        </div>
        <Button type="button" variant="outline" size="sm" disabled={layers.length >= MAX_TEXT_LAYERS} onClick={add}>
          <Plus className="h-4 w-4" /> Thêm lớp chữ
        </Button>
      </div>

      {layers.length > 0 && (
        <PreviewStage>
          {(scale) =>
            layers.filter((layer) => layer.enabled).map((layer, index) => {
              const pad = layer.box_enabled ? layer.box_padding * scale : 0;
              const shift = layer.align === "left" ? "0%" : layer.align === "right" ? "-100%" : "-50%";
              return (
                <div
                  key={index}
                  className="absolute whitespace-pre-wrap leading-[1.25]"
                  style={{
                    left: `${layer.x}%`,
                    top: `${layer.y}%`,
                    transform: `translate(${shift}, -50%)`,
                    maxWidth: `${layer.max_width}%`,
                    width: "max-content",
                    textAlign: layer.align,
                    fontSize: `${Math.max(4, layer.font_size * scale)}px`,
                    color: layer.color,
                    opacity: layer.opacity / 100,
                    padding: `${pad}px`,
                    borderRadius: `${pad * 0.6}px`,
                    background: layer.box_enabled ? rgba(layer.box_color, layer.box_opacity / 100) : undefined,
                    WebkitTextStroke: layer.stroke_width ? `${layer.stroke_width * scale * 2}px ${layer.stroke_color}` : undefined,
                    paintOrder: "stroke fill",
                    ...cssFontFor(layer.font_path, catalog),
                  }}
                >
                  {sample(layer.text)}
                </div>
              );
            })
          }
        </PreviewStage>
      )}

      {layers.map((layer, index) => (
        <div key={index} className={cn("space-y-3 rounded-md bg-muted/30 p-3", !layer.enabled && "opacity-60")}>
          <div className="flex items-center justify-between gap-3">
            <CheckField checked={layer.enabled} onChange={(enabled) => update(index, { enabled })} label={`Lớp chữ ${index + 1}`} />
            <Button type="button" variant="ghost" size="icon" className="h-7 w-7 text-destructive" title="Xoá lớp chữ" onClick={() => remove(index)}>
              <Trash2 className="h-4 w-4" />
            </Button>
          </div>
          <textarea
            className={cn(fieldClass, "h-auto min-h-[60px] py-2")}
            rows={2}
            maxLength={300}
            value={layer.text}
            onChange={(event) => update(index, { text: event.target.value })}
            placeholder="{book_title} - {patch_name}"
          />
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Field label="Font">
              <FontFileSelect value={layer.font_path} onChange={(font_path) => update(index, { font_path })} />
            </Field>
            <Field label={`Cỡ chữ: ${layer.font_size}`}>
              <input className="w-full accent-primary" type="range" min="12" max="240" step="2" value={layer.font_size} onChange={(event) => update(index, { font_size: Number(event.target.value) })} />
            </Field>
            <Field label="Màu chữ">
              <input className="h-9 w-full cursor-pointer rounded-md border border-border bg-background p-1" type="color" value={layer.color} onChange={(event) => update(index, { color: event.target.value })} />
            </Field>
            <Field label={`Độ rõ: ${layer.opacity}%`}>
              <input className="w-full accent-primary" type="range" min="0" max="100" step="5" value={layer.opacity} onChange={(event) => update(index, { opacity: Number(event.target.value) })} />
            </Field>
            <Field label={`Ngang: ${Math.round(layer.x)}%`}>
              <input className="w-full accent-primary" type="range" min="0" max="100" step="1" value={layer.x} onChange={(event) => update(index, { x: Number(event.target.value) })} />
            </Field>
            <Field label={`Dọc: ${Math.round(layer.y)}%`}>
              <input className="w-full accent-primary" type="range" min="0" max="100" step="1" value={layer.y} onChange={(event) => update(index, { y: Number(event.target.value) })} />
            </Field>
            <Field label="Căn lề">
              <select className={selectClass} value={layer.align} onChange={(event) => update(index, { align: event.target.value as VideoTextOverlay["align"] })}>
                <option value="left">Trái</option>
                <option value="center">Giữa</option>
                <option value="right">Phải</option>
              </select>
            </Field>
            <Field label={`Rộng tối đa: ${layer.max_width}%`}>
              <input className="w-full accent-primary" type="range" min="10" max="100" step="5" value={layer.max_width} onChange={(event) => update(index, { max_width: Number(event.target.value) })} />
            </Field>
            <Field label={`Viền chữ: ${layer.stroke_width}px`}>
              <input className="w-full accent-primary" type="range" min="0" max="12" step="1" value={layer.stroke_width} onChange={(event) => update(index, { stroke_width: Number(event.target.value) })} />
            </Field>
            <Field label="Màu viền">
              <input className="h-9 w-full cursor-pointer rounded-md border border-border bg-background p-1" type="color" value={layer.stroke_color} onChange={(event) => update(index, { stroke_color: event.target.value })} />
            </Field>
            <Field label="Khung nền">
              <CheckField checked={layer.box_enabled} onChange={(box_enabled) => update(index, { box_enabled })} label="Hiện khung" />
            </Field>
            <Field label="Màu khung">
              <input className="h-9 w-full cursor-pointer rounded-md border border-border bg-background p-1 disabled:opacity-45" type="color" disabled={!layer.box_enabled} value={layer.box_color} onChange={(event) => update(index, { box_color: event.target.value })} />
            </Field>
            <Field label={`Độ đậm khung: ${layer.box_opacity}%`}>
              <input className="w-full accent-primary disabled:opacity-45" type="range" min="0" max="100" step="5" disabled={!layer.box_enabled} value={layer.box_opacity} onChange={(event) => update(index, { box_opacity: Number(event.target.value) })} />
            </Field>
            <Field label={`Padding khung: ${layer.box_padding}px`}>
              <input className="w-full accent-primary disabled:opacity-45" type="range" min="0" max="80" step="2" disabled={!layer.box_enabled} value={layer.box_padding} onChange={(event) => update(index, { box_padding: Number(event.target.value) })} />
            </Field>
          </div>
        </div>
      ))}
    </section>
  );
}