import React, { useEffect, useState } from "react";
import { Headphones, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { CheckField, Field, selectClass } from "./parts";
import { AudioFinish, errorText } from "./types";

const NOISE_COLORS: { value: AudioFinish["noise_color"]; label: string }[] = [
  { value: "white", label: "Ồn trắng" },
  { value: "pink", label: "Ồn hồng (dịu hơn)" },
  { value: "brown", label: "Ồn nâu (trầm)" },
  { value: "off", label: "Tắt" },
];

type Props = {
  value: AudioFinish;
  onChange: (patch: Partial<AudioFinish>) => void;
  /** Nghe thử trên chunk của sách này; bỏ trống = sách có audio gần nhất. */
  bookId?: number | string;
  chunkPauseMs: number;
  chapterPauseMs: number;
  withEffects: boolean;
};

/** Nền ồn + nhịp nghỉ áp lúc ghép patch, kèm nghe thử với giá trị đang chỉnh (chưa cần lưu). */
export function AudioFinishFields({ value, onChange, bookId, chunkPauseMs, chapterPauseMs, withEffects }: Props) {
  const [preview, setPreview] = useState<{ url: string; label: string; notes: string }>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!preview) return;
    return () => URL.revokeObjectURL(preview.url);
  }, [preview]);

  const listen = async () => {
    setLoading(true);
    setError("");
    try {
      const response = await fetch("/production-settings/audio-preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          book_id: Number(bookId) || 0,
          audio: { ...value, chunk_pause_ms: chunkPauseMs, chapter_pause_ms: chapterPauseMs, with_effects: withEffects },
        }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.detail || `Lỗi ${response.status}`);
      }
      const color = NOISE_COLORS.find((item) => item.value === value.noise_color)?.label || value.noise_color;
      setPreview({
        url: URL.createObjectURL(await response.blob()),
        notes: decodeURIComponent(response.headers.get("X-Preview-Notes") || ""),
        label:
          (value.noise_color === "off" ? "Không nền" : `${color} ${value.noise_level_db} dB`) +
          (value.natural_pauses ? ", nhịp nghỉ tự nhiên" : ", nhịp nghỉ đều") +
          (value.auto_music ? `, nhạc theo cảnh ${value.music_level_db} dB` : ""),
      });
    } catch (err) {
      setError(errorText(err));
    } finally {
      setLoading(false);
    }
  };

  const off = value.noise_color === "off";
  return (
    <div className="space-y-3 rounded-md border border-border p-4 sm:col-span-2">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Field label="Nền ồn" hint="Bớt cảm giác máy đọc">
          <select
            className={selectClass}
            value={value.noise_color}
            onChange={(event) => onChange({ noise_color: event.target.value as AudioFinish["noise_color"] })}
          >
            {NOISE_COLORS.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </Field>
        <Field label={`Mức nền: ${value.noise_level_db} dB`} hint="Gần -40 là nghe rõ tiếng xì">
          <input
            type="range"
            className="h-9 w-full accent-primary disabled:opacity-50"
            min={-70}
            max={-40}
            step={1}
            disabled={off}
            aria-label="Mức nền ồn (dB)"
            value={value.noise_level_db}
            onChange={(event) => onChange({ noise_level_db: Number(event.target.value) })}
          />
        </Field>
      </div>
      <CheckField
        checked={value.natural_pauses}
        onChange={(natural_pauses) => onChange({ natural_pauses })}
        label="Nhịp nghỉ tự nhiên (dài ngắn nhẹ theo câu, câu bị cắt giữa chừng nghỉ ngắn hơn)"
      />
      <CheckField
        checked={value.auto_music}
        onChange={(auto_music) => onChange({ auto_music })}
        label="Nhạc nền theo cảnh (tự chọn nhạc buồn, vui, căng thẳng, hành động... theo nội dung; đoạn trung tính để trống)"
      />
      {value.auto_music && (
        <Field label={`Mức nhạc: ${value.music_level_db} dB so với giọng`} hint="Gần -12 là nhạc bắt đầu lấn lời đọc">
          <input
            type="range"
            className="h-9 w-full accent-primary"
            min={-36}
            max={-12}
            step={1}
            aria-label="Mức nhạc nền so với giọng đọc (dB)"
            value={value.music_level_db}
            onChange={(event) => onChange({ music_level_db: Number(event.target.value) })}
          />
        </Field>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="button" variant="outline" size="sm" onClick={listen} disabled={loading}>
          {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Headphones className="h-4 w-4" />}
          {loading ? (value.auto_music || withEffects ? "Đang tìm cảnh phù hợp..." : "Đang ghép...") : "Nghe thử"}
        </Button>
        {preview && !error && <span className="text-xs text-muted-foreground">{preview.label}</span>}
        {error && (
          <span role="alert" className="text-xs text-destructive">
            {error}
          </span>
        )}
      </div>
      {preview && <audio key={preview.url} controls autoPlay className="h-9 w-full" src={preview.url} />}
      {preview?.notes && <p className="whitespace-pre-wrap text-xs text-muted-foreground">{preview.notes}</p>}
      <p className="text-xs text-muted-foreground">
        Chỉ áp lúc ghép patch: đổi xong ghép lại là đủ, không phải tạo lại giọng đọc.
      </p>
    </div>
  );
}
