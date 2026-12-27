import React, { useMemo, useState } from "react";
import { Check, Settings2, Undo2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import { LayerList } from "./LayerList";
import { LayerPreview } from "./LayerPreview";
import { OverlayTemplate, OverlayVariant, Placeholder, layersOf, matchTemplate } from "./overlayTemplates";
import { OverlayLayer } from "./types";

function TemplateGallery({ variant, layers, templates, background, focus, bookTitle, canUndo, onApply, onUndo }: {
  variant: OverlayVariant;
  layers: OverlayLayer[];
  templates: OverlayTemplate[];
  background?: string;
  focus?: string;
  bookTitle: string;
  canUndo: boolean;
  onApply: (layers: OverlayLayer[]) => void;
  onUndo: () => void;
}) {
  const square = variant === "podcast";
  const active = useMemo(() => matchTemplate(templates, layers, variant), [templates, layers, variant]);

  return (
    <Card>
      <CardContent className="space-y-3 p-4">
        <div className="flex min-h-8 flex-wrap items-center justify-between gap-2">
          <div>
            <span className="text-sm font-semibold">Mẫu ({templates.length})</span>
            <span className="ml-2 text-[11px] text-muted-foreground">Thay toàn bộ lớp hiện tại</span>
          </div>
          <div className="flex gap-2">
            {canUndo && (
              <Button type="button" size="sm" variant="outline" onClick={onUndo}><Undo2 className="h-3.5 w-3.5" /> Hoàn tác</Button>
            )}
            {/* Mở tab mới để không mất cấu hình chưa lưu của sách. */}
            <Button size="sm" variant="ghost" asChild>
              <a href="/overlay-templates" target="_blank" rel="noreferrer"><Settings2 className="h-3.5 w-3.5" /> Quản lý mẫu</a>
            </Button>
          </div>
        </div>
        <div className={cn("grid max-h-[27rem] gap-2 overflow-y-auto p-0.5", square ? "grid-cols-3 md:grid-cols-4 2xl:grid-cols-5" : "grid-cols-2 md:grid-cols-3 2xl:grid-cols-4")}>
          {templates.map((template) => {
            const selected = template === active;
            return (
              <button
                key={template.id}
                type="button"
                aria-pressed={selected}
                aria-label={`Áp mẫu ${template.name}`}
                title={template.tone}
                onClick={() => onApply(layersOf(template, variant))}
                className={cn(
                  "overflow-hidden rounded-md border bg-card text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  selected ? "border-primary ring-1 ring-primary" : "border-border hover:border-primary/50"
                )}
              >
                <LayerPreview layers={layersOf(template, variant)} square={square} background={background} focus={focus} bookTitle={bookTitle} />
                <span className="flex items-center justify-between gap-1 px-2 py-1.5 text-xs font-medium">
                  <span className="truncate">{template.name}</span>
                  {selected && <Check className="h-3.5 w-3.5 shrink-0 text-primary" />}
                </span>
              </button>
            );
          })}
        </div>
      </CardContent>
    </Card>
  );
}

/** Chọn mẫu và chỉnh từng lớp chữ. Thumbnail và bìa podcast mỗi bên một danh sách lớp. */
export function OverlayDesigner({ variant, layers, onChange, templates, placeholders, background, focus, bookTitle }: {
  variant: OverlayVariant;
  layers: OverlayLayer[];
  onChange: (layers: OverlayLayer[]) => void;
  templates: OverlayTemplate[];
  placeholders: Placeholder[];
  /** Đường dẫn ảnh nền đang chọn, dùng làm nền cho ô mẫu. */
  background?: string;
  /** Tâm cắt nền của bìa podcast, dạng `object-position`. */
  focus?: string;
  bookTitle: string;
}) {
  /** Các lớp ngay trước lần áp mẫu gần nhất; sửa tay thì bỏ để không hoàn tác mất chỉnh sửa. */
  const [beforeTemplate, setBeforeTemplate] = useState<OverlayLayer[]>();
  /** Đổi mỗi lần áp mẫu để danh sách lớp đóng lại từ đầu. */
  const [applied, setApplied] = useState(0);

  return (
    <div className="space-y-4">
      <TemplateGallery
        variant={variant}
        layers={layers}
        templates={templates}
        background={background}
        focus={focus}
        bookTitle={bookTitle}
        canUndo={Boolean(beforeTemplate)}
        onApply={(next) => {
          setBeforeTemplate(beforeTemplate ?? layers);
          setApplied((count) => count + 1);
          onChange(next);
        }}
        onUndo={() => {
          if (beforeTemplate) onChange(beforeTemplate);
          setBeforeTemplate(undefined);
          setApplied((count) => count + 1);
        }}
      />
      <LayerList
        key={applied}
        layers={layers}
        onChange={(next) => {
          setBeforeTemplate(undefined);
          onChange(next);
        }}
        placeholders={placeholders}
        newText={variant === "podcast" ? "{book_title}" : "Tập {episode}"}
      />
    </div>
  );
}
