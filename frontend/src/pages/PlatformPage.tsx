import { useCallback, useEffect, useState } from "react";
import { BookOpen, CloudDownload, Globe, RefreshCw, AlertTriangle, ArrowUpRight } from "lucide-react";
import { api, postJson } from "@/api";
import { Header, LoadingState } from "@/components/common/Header";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/toast";

type PlatformBook = { id: string; slug: string; title: string; author?: string; chapter_count?: number; imported_book_id?: number | null };
type LinkedBook = { id: number; title: string; platform_uid: string; platform_slug: string; stale_patches: number };
type PlatformState = { configured: boolean; books: PlatformBook[]; linked: LinkedBook[] };
type ImportSummary = {
  created: boolean; book_id: number | null; dry_run: boolean;
  chapters: { inserted: number; updated: number; unchanged: number };
  stale_patches: Array<{ patch_id: number; patch_index: number; reason: string }>;
};

export function PlatformPage() {
  const [state, setState] = useState<PlatformState | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [patchSize, setPatchSize] = useState(10);
  const [buildPatches, setBuildPatches] = useState(true);

  const load = useCallback(() => {
    setLoading(true);
    api<PlatformState>("/api/platform/books")
      .then(setState)
      .catch((err) => showToast(`Không tải được kho web đọc: ${err.message}`, "error"))
      .finally(() => setLoading(false));
  }, []);
  useEffect(load, [load]);

  const report = (label: string, summary: ImportSummary) => {
    const c = summary.chapters;
    showToast(
      `${label}: +${c.inserted} chương, sửa ${c.updated}, không đổi ${c.unchanged}` +
        (summary.stale_patches.length ? ` · ${summary.stale_patches.length} patch cần TTS lại` : ""),
      "success",
    );
  };

  const importBook = async (book: PlatformBook) => {
    setBusy(book.id);
    try {
      const summary = await postJson<ImportSummary>("/api/platform/import", {
        uid: book.id, slug: book.slug, patch_size: patchSize, build_patches: buildPatches,
      });
      report(book.imported_book_id ? "Đồng bộ" : "Nhập", summary);
      load();
    } catch (err: any) {
      showToast(err.message, "error");
    } finally {
      setBusy(null);
    }
  };

  const syncBook = async (book: LinkedBook) => {
    setBusy(book.platform_uid);
    try {
      const summary = await postJson<ImportSummary>(`/api/platform/books/${book.id}/sync`, {});
      report(book.title, summary);
      load();
    } catch (err: any) {
      showToast(err.message, "error");
    } finally {
      setBusy(null);
    }
  };

  if (loading && !state) return <LoadingState />;

  return (
    <div className="space-y-6">
      <Header
        title="Web đọc"
        subtitle="Kho chương dùng chung của novel-platform. Nhập truyện đã dịch về đây để TTS → video, và tự đẩy link YouTube ngược lên web đọc sau khi upload."
        action={<Button variant="outline" size="sm" onClick={load}><RefreshCw className="h-4 w-4" /> Tải lại</Button>}
      />

      {!state?.configured && (
        <Card className="border-amber-300">
          <CardHeader>
            <CardTitle className="text-sm flex items-center gap-2 text-amber-700">
              <AlertTriangle className="h-4 w-4" /> Chưa cấu hình novel-platform
            </CardTitle>
          </CardHeader>
          <CardContent className="text-xs space-y-1">
            <p>Điền <code>PLATFORM_URL</code> (vd <code>http://172.16.0.10:8000</code>, không qua Cloudflare Tunnel) và <code>PLATFORM_TOKEN</code> trong <code>.env</code> rồi khởi động lại backend.</p>
          </CardContent>
        </Card>
      )}

      <div className="flex flex-wrap items-end gap-3">
        <label className="text-xs space-y-1">
          <span className="block text-muted-foreground">Số chương mỗi patch khi tạo mới</span>
          <Input className="w-28" type="number" min={1} max={200} value={patchSize}
                 onChange={(e) => setPatchSize(Math.max(1, Number(e.target.value) || 1))} />
        </label>
        <label className="flex items-center gap-2 text-xs pb-2">
          <input type="checkbox" checked={buildPatches} onChange={(e) => setBuildPatches(e.target.checked)} />
          Chia patch mặc định khi nhập truyện mới
        </label>
      </div>

      <Card>
        <CardHeader><CardTitle className="text-sm flex items-center gap-2"><BookOpen className="h-4 w-4" /> Sách đã nối ({state?.linked.length ?? 0})</CardTitle></CardHeader>
        <CardContent className="space-y-2">
          {!state?.linked.length && <p className="text-xs text-muted-foreground">Chưa có sách nào được nhập từ web đọc.</p>}
          {state?.linked.map((book) => (
            <div key={book.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-2 text-xs">
              <div className="min-w-0">
                <div className="font-semibold truncate">{book.title}</div>
                <div className="text-muted-foreground font-mono truncate">{book.platform_slug} · {book.platform_uid}</div>
              </div>
              <div className="flex items-center gap-2">
                {book.stale_patches > 0 && <Badge variant="destructive">{book.stale_patches} patch cần TTS lại</Badge>}
                <Button size="sm" variant="outline" disabled={busy === book.platform_uid} onClick={() => syncBook(book)}>
                  <RefreshCw className="h-3.5 w-3.5" /> Đồng bộ
                </Button>
              </div>
            </div>
          ))}
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle className="text-sm flex items-center gap-2"><Globe className="h-4 w-4" /> Kho trên web đọc ({state?.books.length ?? 0})</CardTitle></CardHeader>
        <CardContent className="space-y-2">
          {state?.books.map((book) => (
            <div key={book.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-2 text-xs">
              <div className="min-w-0">
                <div className="font-semibold truncate">{book.title}</div>
                <div className="text-muted-foreground truncate">{book.author || "—"} · {book.chapter_count ?? 0} chương · <span className="font-mono">{book.slug}</span></div>
              </div>
              <Button size="sm" disabled={busy === book.id} onClick={() => importBook(book)}>
                {book.imported_book_id ? <><RefreshCw className="h-3.5 w-3.5" /> Đồng bộ</> : <><CloudDownload className="h-3.5 w-3.5" /> Nhập</>}
                <ArrowUpRight className="h-3.5 w-3.5 opacity-40" />
              </Button>
            </div>
          ))}
          {state && !state.books.length && <p className="text-xs text-muted-foreground">Web đọc chưa có sách nào được xuất bản.</p>}
        </CardContent>
      </Card>
    </div>
  );
}
