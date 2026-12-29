import React, { useEffect, useState } from "react";
import { AlertTriangle, AudioLines, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import { api, postForm, postJson, EffectItem } from "@/api";
import { Header, LoadingState, EmptyState } from "@/components/common/Header";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { Field } from "@/pages/book-detail/parts";

const errorMessage = (error: unknown) => (error instanceof Error ? error.message : String(error));

export function EffectsPage() {
  const [items, setItems] = useState<EffectItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [marker, setMarker] = useState("");
  const [description, setDescription] = useState("");
  const [triggers, setTriggers] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [edit, setEdit] = useState<EffectItem | null>(null);
  const [search, setSearch] = useState("");

  const load = () => {
    setLoading(true);
    api<{ effects: EffectItem[] }>("/effects/list")
      .then((res) => setItems(res.effects || []))
      .finally(() => setLoading(false));
  };
  useEffect(load, []);

  const add = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!file) return;
    const form = new FormData();
    form.append("marker", marker);
    form.append("description", description);
    form.append("triggers", triggers);
    form.append("file", file);
    try {
      await postForm("/effects/add", form);
      setMarker("");
      setDescription("");
      setTriggers("");
      setFile(null);
      load();
    } catch (error) {
      alert(errorMessage(error));
    }
  };

  const remove = async (id: number) => {
    if (!confirm("Xóa hiệu ứng này?")) return;
    try {
      await postForm(`/effects/${id}/delete`, new FormData());
      load();
    } catch (error) {
      alert(errorMessage(error));
    }
  };

  const save = async () => {
    if (!edit) return;
    try {
      await postJson(`/effects/${edit.id}/edit`, {
        marker: edit.marker,
        description: edit.description,
        triggers: edit.triggers,
        gain_db: edit.gain_db,
      });
      setEdit(null);
      load();
    } catch (error) {
      alert(errorMessage(error));
    }
  };

  // Các dòng cùng marker là biến thể của một hiệu ứng: một thẻ, nhiều clip.
  const groups = new Map<string, EffectItem[]>();
  const wanted = search.trim().toLowerCase();
  for (const item of items) {
    if (wanted && !`${item.marker} ${item.triggers}`.toLowerCase().includes(wanted)) continue;
    groups.set(item.marker, [...(groups.get(item.marker) || []), item]);
  }

  if (loading) return <LoadingState text="Đang tải thư viện hiệu ứng..." />;
  return (
    <div className="space-y-6">
      <Header
        title="Thư viện hiệu ứng âm thanh"
        subtitle="Hiệu ứng tự phát theo cụm từ trong truyện, hoặc đúng chỗ bạn viết marker. Bật “Thêm hiệu ứng âm thanh” trong cấu hình âm thanh để dùng."
        action={
          <Button variant="outline" size="sm" onClick={load}>
            <RefreshCw className="h-4 w-4" /> Làm mới
          </Button>
        }
      />

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm">
            <Plus className="h-4 w-4 text-primary" /> Thêm hiệu ứng
          </CardTitle>
        </CardHeader>
        <CardContent>
          <form onSubmit={add} className="space-y-3">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <Input placeholder="Marker, ví dụ [Đóng cửa] (trùng tên = thêm biến thể)" value={marker} onChange={(e) => setMarker(e.target.value)} required />
              <Input placeholder="Mô tả" value={description} onChange={(e) => setDescription(e.target.value)} />
              <Input type="file" accept="audio/*" onChange={(e) => setFile(e.target.files?.[0] || null)} required />
            </div>
            <div className="flex flex-col gap-3 md:flex-row">
              <Input
                className="flex-1"
                placeholder="Cụm từ tự kích hoạt, cách nhau dấu phẩy (bỏ trống = dùng gợi ý theo tên nếu có)"
                value={triggers}
                onChange={(e) => setTriggers(e.target.value)}
              />
              <Button type="submit">
                <Plus className="h-4 w-4" /> Thêm
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      {items.length === 0 ? (
        <EmptyState text="Chưa có hiệu ứng nào." />
      ) : (
        <>
          <div className="flex items-center justify-between gap-4">
            <Input
              className="max-w-md"
              placeholder="Tìm theo tên hoặc cụm từ..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <span className="text-xs text-muted-foreground">
              {groups.size} hiệu ứng, {items.length} clip
            </span>
          </div>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
            {[...groups.entries()].map(([name, variants]) => (
              <Card key={name}>
                <CardHeader className="p-4 pb-2">
                  <CardTitle className="flex items-center gap-2 text-sm">
                    <AudioLines className="h-4 w-4 text-primary" />
                    {name}
                    {variants.length > 1 && (
                      <span className="text-xs font-normal text-muted-foreground">{variants.length} biến thể</span>
                    )}
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-3 p-4 pt-1">
                  {variants.map((item) => (
                    <div key={item.id} className="space-y-1">
                      <div className="flex items-center gap-1">
                        <audio controls preload="none" className="h-9 min-w-0 flex-1" src={`/effects/${item.id}/audio`} />
                        <Button variant="ghost" size="icon" aria-label={`Sửa ${name} #${item.id}`} onClick={() => setEdit(item)}>
                          <Pencil className="h-4 w-4" />
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          className="text-destructive"
                          aria-label={`Xóa ${name} #${item.id}`}
                          onClick={() => remove(item.id)}
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      </div>
                      {item.problem && (
                        <p className="flex items-center gap-1.5 text-xs text-destructive">
                          <AlertTriangle className="h-3.5 w-3.5 shrink-0" /> Không dùng được: {item.problem}
                        </p>
                      )}
                      <p className="text-xs text-muted-foreground">
                        {item.description || "Chưa có mô tả"}
                        {item.gain_db ? ` · ${item.gain_db > 0 ? "+" : ""}${item.gain_db} dB` : ""}
                      </p>
                    </div>
                  ))}
                  <p className="line-clamp-3 text-xs" title={variants[0].triggers}>
                    {variants[0].triggers ? (
                      <>
                        <span className="text-muted-foreground">Xét khi gặp:</span> {variants[0].triggers}
                      </>
                    ) : (
                      <span className="text-muted-foreground">Chỉ phát ở chỗ có marker</span>
                    )}
                  </p>
                </CardContent>
              </Card>
            ))}
          </div>
        </>
      )}

      <Dialog open={!!edit} onOpenChange={(open) => !open && setEdit(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Sửa hiệu ứng</DialogTitle>
          </DialogHeader>
          {edit && (
            <div className="space-y-3">
              <Field label="Marker">
                <Input value={edit.marker} onChange={(e) => setEdit({ ...edit, marker: e.target.value })} />
              </Field>
              <Field label="Mô tả">
                <Input value={edit.description} onChange={(e) => setEdit({ ...edit, description: e.target.value })} />
              </Field>
              <Field label="Cụm từ tự kích hoạt" hint="Cách nhau dấu phẩy">
                <Textarea rows={4} value={edit.triggers} onChange={(e) => setEdit({ ...edit, triggers: e.target.value })} />
              </Field>
              <p className="text-xs text-muted-foreground">
                Lời kể có cụm từ này thì model đọc ngữ cảnh rồi mới quyết định có phát hay không; lời thoại, câu phủ định
                và câu hỏi được bỏ qua. Marker và cụm từ dùng chung cho mọi biến thể cùng tên.
              </p>
              <Field label={`Âm lượng: ${edit.gain_db > 0 ? "+" : ""}${edit.gain_db} dB`} hint="0 = nằm dưới giọng đọc một chút">
                <input
                  type="range"
                  className="h-9 w-full accent-primary"
                  min={-24}
                  max={12}
                  step={1}
                  aria-label="Âm lượng hiệu ứng (dB)"
                  value={edit.gain_db}
                  onChange={(e) => setEdit({ ...edit, gain_db: Number(e.target.value) })}
                />
              </Field>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setEdit(null)}>
              Hủy
            </Button>
            <Button onClick={save}>Lưu</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
