import React, { useState } from "react";
import { Link } from "react-router-dom";
import { Copy, Pencil, Plus, RotateCcw, Trash2 } from "lucide-react";
import { del, post } from "@/api";
import { EmptyState, Header, LoadingState } from "@/components/common/Header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { confirmDialog } from "@/components/ui/confirm";
import { Input } from "@/components/ui/input";
import { showToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";
import { LayerPreview } from "@/pages/book-detail/LayerPreview";
import { OverlayTemplate, OverlayVariant, TEMPLATES_API, layersOf, useOverlayTemplates } from "@/pages/book-detail/overlayTemplates";
import { errorText } from "@/pages/book-detail/types";
import { SampleBackgroundSelect, useSampleBackground } from "./SampleBackground";
import { VariantSwitch } from "./VariantSwitch";

const SAMPLE_TITLE = "Kiếm Đạo Độc Tôn";

/** Thư viện mẫu lớp chữ dùng ở tab Thumbnail của mọi sách. */
export function OverlayTemplatesPage() {
  const { library, error, reload } = useOverlayTemplates();
  const sample = useSampleBackground();
  const [variant, setVariant] = useState<OverlayVariant>("thumbnail");
  const [search, setSearch] = useState("");
  const [busy, setBusy] = useState(false);

  const run = async (action: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try {
      await action();
      showToast(done, "success");
      await reload();
    } catch (err) {
      showToast(errorText(err), "error");
    } finally {
      setBusy(false);
    }
  };

  const remove = async (template: OverlayTemplate) => {
    const confirmed = await confirmDialog({
      title: `Xóa mẫu "${template.name}"?`,
      message: `Sách đã áp mẫu này không đổi.${template.builtin ? " Mẫu gốc khôi phục lại được." : " Không hoàn tác được."}`,
      confirmLabel: "Xóa",
    });
    if (confirmed) await run(() => del(`${TEMPLATES_API}/${template.id}`), `Đã xóa mẫu "${template.name}".`);
  };

  const reset = async (template: OverlayTemplate) => {
    const confirmed = await confirmDialog({
      title: `Đưa "${template.name}" về bản gốc?`,
      message: "Các chỉnh sửa trên mẫu này sẽ mất.",
      confirmLabel: "Về bản gốc",
    });
    if (confirmed) await run(() => post(`${TEMPLATES_API}/${template.id}/reset`), "Đã đưa mẫu về bản gốc.");
  };

  const query = search.trim().toLocaleLowerCase("vi-VN");
  const templates = (library?.templates || []).filter((template) =>
    `${template.name} ${template.tone}`.toLocaleLowerCase("vi-VN").includes(query)
  );
  const square = variant === "podcast";

  return (
    <div className="space-y-4">
      <Header
        title="Mẫu thumbnail"
        subtitle="Mẫu lớp chữ dùng ở tab Thumbnail của sách. Sửa mẫu không đổi sách đã áp."
        action={
          <>
            {Boolean(library?.missing_builtin) && (
              <Button variant="outline" size="sm" disabled={busy} onClick={() => void run(() => post(`${TEMPLATES_API}/restore`), "Đã khôi phục mẫu gốc.")}>
                <RotateCcw className="h-4 w-4" /> Khôi phục {library?.missing_builtin} mẫu gốc
              </Button>
            )}
            <Button size="sm" asChild>
              <Link to="/overlay-templates/new"><Plus className="h-4 w-4" /> Tạo mẫu</Link>
            </Button>
          </>
        }
      />

      <div className="flex flex-wrap items-center gap-2">
        <VariantSwitch value={variant} onChange={setVariant} />
        <Input aria-label="Tìm mẫu" placeholder="Tìm mẫu..." value={search} onChange={(event) => setSearch(event.target.value)} className="w-full sm:w-52" />
        <SampleBackgroundSelect sample={sample} className="w-full sm:w-72" />
        <span className="ml-auto font-mono text-xs text-muted-foreground">{templates.length} mẫu</span>
      </div>

      {error && <div role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-900">{error}</div>}
      {!library ? (
        !error && <LoadingState text="Đang tải mẫu..." />
      ) : !templates.length ? (
        <EmptyState text={query ? "Không có mẫu nào khớp." : "Chưa có mẫu nào."} />
      ) : (
        <div className={cn("grid gap-3", square ? "grid-cols-2 md:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5" : "sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4")}>
          {templates.map((template) => (
            <Card key={template.id} className="overflow-hidden transition-colors hover:border-primary/40">
              <Link to={`/overlay-templates/${template.id}`} aria-label={`Sửa mẫu ${template.name}`} className="block focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring">
                <LayerPreview layers={layersOf(template, variant)} square={square} background={sample.path} bookTitle={SAMPLE_TITLE} />
              </Link>
              <div className="flex items-start justify-between gap-2 p-3">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <span className="truncate text-sm font-semibold">{template.name}</span>
                    {!template.builtin && <Badge variant="lime" className="shrink-0 px-1.5 text-[10px]">Tự tạo</Badge>}
                    {template.modified && <Badge variant="warning" className="shrink-0 px-1.5 text-[10px]">Đã sửa</Badge>}
                  </div>
                  <div className="truncate text-[11px] text-muted-foreground" title={template.tone}>{template.tone}</div>
                </div>
                <div className="flex shrink-0">
                  {template.modified && (
                    <Button variant="ghost" size="icon" className="h-7 w-7" title="Về bản gốc" aria-label={`Đưa ${template.name} về bản gốc`} disabled={busy} onClick={() => void reset(template)}><RotateCcw className="h-3.5 w-3.5" /></Button>
                  )}
                  <Button variant="ghost" size="icon" className="h-7 w-7" title="Sửa" asChild>
                    <Link to={`/overlay-templates/${template.id}`} aria-label={`Sửa ${template.name}`}><Pencil className="h-3.5 w-3.5" /></Link>
                  </Button>
                  <Button variant="ghost" size="icon" className="h-7 w-7" title="Nhân bản" asChild>
                    <Link to={`/overlay-templates/new?from=${template.id}`} aria-label={`Nhân bản ${template.name}`}><Copy className="h-3.5 w-3.5" /></Link>
                  </Button>
                  <Button variant="ghost" size="icon" className="h-7 w-7 text-destructive hover:text-destructive" title="Xóa" aria-label={`Xóa ${template.name}`} disabled={busy} onClick={() => void remove(template)}><Trash2 className="h-3.5 w-3.5" /></Button>
                </div>
              </div>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}