import React, { useMemo } from "react";
import { Combobox, ComboboxOption } from "@/components/ui/combobox";
import { cssFontFor, useFontCatalog } from "@/lib/fonts";

const FONT_PLACEHOLDER = "Tìm font...";
/** Danh mục luôn có font bundle, nên rỗng nghĩa là chưa tải xong. */
const emptyMessage = (loaded: boolean) => (loaded ? "Không có font phù hợp" : "Đang tải danh sách font...");

/** Chọn file font (giá trị là đường dẫn, "" = mặc định): có tìm kiếm, mỗi font
 * hiện bằng chính mặt chữ của nó. Dùng cho chữ trên thumbnail và trên video. */
export function FontFileSelect({ value, onChange }: { value: string; onChange: (path: string) => void }) {
  const catalog = useFontCatalog();
  const options = useMemo(() => {
    const list: ComboboxOption[] = [
      { value: "", label: "Mặc định", searchText: "Mặc định" },
      ...catalog.fonts.map((font) => ({
        value: font.path,
        label: font.name,
        searchText: font.name,
        style: cssFontFor(font.path, catalog),
      })),
    ];
    // Font đã lưu nhưng không còn trong danh mục: vẫn hiện tên file thay vì cả đường dẫn.
    if (value && !catalog.fonts.some((font) => font.path === value)) {
      const name = value.split(/[\\/]/).pop() || value;
      list.push({ value, label: name, searchText: name });
    }
    return list;
  }, [catalog, value]);
  return <Combobox options={options} value={value} onChange={onChange} placeholder={FONT_PLACEHOLDER} emptyMessage={emptyMessage(catalog.fonts.length > 0)} />;
}

/** Chọn font theo tên family (libass tìm font phụ đề theo tên này). */
export function FontFamilySelect({
  value,
  onChange,
  families,
}: {
  value: string;
  onChange: (family: string) => void;
  /** Family luôn có, đứng trước các family trong danh mục font. */
  families: string[];
}) {
  const catalog = useFontCatalog();
  const options = useMemo<ComboboxOption[]>(
    () =>
      Array.from(new Set([...families, ...catalog.subtitle_families, value]))
        .filter(Boolean)
        .map((name) => ({ value: name, label: name, style: { fontFamily: `"${name}"` } })),
    [catalog, families, value]
  );
  return <Combobox options={options} value={value} onChange={onChange} placeholder={FONT_PLACEHOLDER} emptyMessage={emptyMessage(catalog.fonts.length > 0)} />;
}