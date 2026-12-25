import { useEffect, useState } from "react";
import { api } from "@/api";

export type FontFile = { name: string; path: string };
export type BundledFont = FontFile & { file: string; family: string; style: string; weight: number; url: string };
export type FontCatalog = { fonts: FontFile[]; bundled: BundledFont[]; subtitle_families: string[] };

const EMPTY: FontCatalog = { fonts: [], bundled: [], subtitle_families: [] };
let pending: Promise<FontCatalog> | null = null;
let injected = false;

/** Nạp @font-face cho font bundle (Google Fonts trong frontend/public/fonts) để
 * dropdown và khung xem trước hiển thị đúng mặt chữ sẽ render ra video. */
function injectFontFaces(bundled: BundledFont[]) {
  if (injected || typeof document === "undefined" || !bundled.length) return;
  injected = true;
  const style = document.createElement("style");
  style.dataset.fontCatalog = "true";
  style.textContent = bundled
    .map((font) => `@font-face{font-family:"${font.family}";src:url("${font.url}") format("truetype");font-weight:${font.weight};font-display:swap;}`)
    .join("\n");
  document.head.appendChild(style);
}

export function loadFontCatalog(): Promise<FontCatalog> {
  if (!pending) {
    pending = api<FontCatalog>("/api/fonts")
      .then((catalog) => {
        injectFontFaces(catalog.bundled || []);
        return { ...EMPTY, ...catalog };
      })
      .catch((error) => {
        pending = null;
        console.error(error);
        return EMPTY;
      });
  }
  return pending;
}

export function useFontCatalog(): FontCatalog {
  const [catalog, setCatalog] = useState<FontCatalog>(EMPTY);
  useEffect(() => {
    let alive = true;
    loadFontCatalog().then((value) => alive && setCatalog(value));
    return () => {
      alive = false;
    };
  }, []);
  return catalog;
}

/** CSS font-family + weight tương ứng một file font (để xem trước). Font Windows
 * không nằm trong danh mục bundle thì đoán family từ nhãn "Segoe UI — Hiện đại". */
export function cssFontFor(path: string, catalog: FontCatalog): { fontFamily?: string; fontWeight?: number } {
  if (!path) return {};
  const bundled = catalog.bundled.find((font) => font.path === path);
  if (bundled) return { fontFamily: `"${bundled.family}"`, fontWeight: bundled.weight };
  const file = catalog.fonts.find((font) => font.path === path);
  const guess = (file?.name || path.split(/[\\/]/).pop() || "").split(" — ")[0].replace(/\.(ttf|otf|ttc)$/i, "");
  return guess ? { fontFamily: `"${guess}"` } : {};
}