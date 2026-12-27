import React, { useEffect, useMemo, useState } from "react";
import { api } from "@/api";
import { Combobox } from "@/components/ui/combobox";
import { cn } from "@/lib/utils";

type Background = { name: string; path: string; is_default: boolean; is_video: boolean };

const STORAGE_KEY = "overlay-templates.background";

/** Ảnh nền dùng để xem thử mẫu; nhớ lựa chọn giữa các lần mở trang. */
export function useSampleBackground() {
  const [items, setItems] = useState<Background[]>([]);
  const [chosen, setChosen] = useState(() => localStorage.getItem(STORAGE_KEY) || "");
  useEffect(() => {
    let alive = true;
    api<{ backgrounds: Background[] }>("/video/backgrounds")
      .then((result) => alive && setItems(result.backgrounds.filter((item) => !item.is_video)))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);
  // Ảnh đã chọn có thể đã bị xóa khỏi thư viện. Ảnh mặc định chỉ là một mảng tối nên để sau cùng.
  const path = (items.find((item) => item.path === chosen) || items.find((item) => !item.is_default) || items[0])?.path;
  const choose = (next: string) => {
    localStorage.setItem(STORAGE_KEY, next);
    setChosen(next);
  };
  return { items, path, choose };
}

export function SampleBackgroundSelect({ sample, className }: { sample: ReturnType<typeof useSampleBackground>; className?: string }) {
  const options = useMemo(
    () => sample.items.map((item) => ({ value: item.path, label: item.is_default ? "Ảnh nền mặc định" : item.name, searchText: item.name })),
    [sample.items]
  );
  return (
    <Combobox
      aria-label="Ảnh nền xem thử"
      className={cn("min-w-0", className)}
      options={options}
      value={sample.path || ""}
      onChange={sample.choose}
      placeholder="Ảnh nền xem thử"
    />
  );
}