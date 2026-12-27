import type { Chapter } from "@/api";

/** "real": số chương trong tiêu đề; "order": thứ tự trong mục lục (từ 1). */
export type Numbering = "real" | "order";

type Resolved = { error: string } | { error?: undefined; start: number; end: number };

const numbered = (chapters: Chapter[]) =>
  chapters.filter((chapter) => !chapter.is_excluded && chapter.chapter_no != null);

export function numberBounds(chapters: Chapter[], numbering: Numbering) {
  if (numbering === "order") return { min: 1, max: chapters.length };
  const numbers = numbered(chapters).map((chapter) => chapter.chapter_no as number);
  return numbers.length ? { min: Math.min(...numbers), max: Math.max(...numbers) } : { min: 0, max: 0 };
}

/** Đổi "từ / tới chương" người dùng nhập thành chapter_index (từ 0). Ô trống là
 * đầu / cuối sách. */
export function resolveRange(chapters: Chapter[], numbering: Numbering, from: string, to: string): Resolved {
  const { min, max } = numberBounds(chapters, numbering);
  const first = from ? Number(from) : min;
  const last = to ? Number(to) : max;
  if (!Number.isInteger(first) || first < min || first > max) {
    return { error: `"Từ chương" phải từ ${min} đến ${max}.` };
  }
  if (!Number.isInteger(last) || last < first || last > max) {
    return { error: `"Tới chương" phải từ ${first} đến ${max}.` };
  }
  const lastIndex = chapters.length - 1;
  if (numbering === "order") return { start: first - 1, end: last - 1 };

  const list = numbered(chapters);
  // Đánh số lại theo quyển: một số chương nằm ở hai nơi thì không đoán được.
  for (const value of [from && first, to && last]) {
    if (value === "") continue;
    const positions = list.flatMap((chapter, position) => (chapter.chapter_no === value ? [position] : []));
    if (positions.length && positions[positions.length - 1] - positions[0] !== positions.length - 1) {
      const places = positions.map((position) => list[position].chapter_index + 1).join(", ");
      return { error: `Chương ${value} xuất hiện nhiều lần (mục ${places}). Hãy nhập theo thứ tự mục lục.` };
    }
  }

  const start = from ? list.find((chapter) => (chapter.chapter_no as number) >= first)!.chapter_index : 0;
  let end = lastIndex;
  if (to) {
    // Lấy cả chương không đánh số (ngoại truyện...) đứng trước chương kế tiếp.
    const upTo = list.filter((chapter) => (chapter.chapter_no as number) <= last);
    const tail = upTo[upTo.length - 1].chapter_index;
    const next = list.find((chapter) => chapter.chapter_index > tail);
    end = next ? next.chapter_index - 1 : lastIndex;
  }
  if (end < start) return { error: "Số chương trong khoảng này không theo thứ tự. Hãy nhập theo thứ tự mục lục." };
  return { start, end };
}

/** Nhãn của một đoạn chapter_index theo cách đánh số đang chọn. */
export function rangeLabel(chapters: Chapter[], numbering: Numbering, start: number, end: number) {
  if (numbering === "order") return `${start + 1}–${end + 1}`;
  const numbers = numbered(chapters)
    .filter((chapter) => chapter.chapter_index >= start && chapter.chapter_index <= end)
    .map((chapter) => chapter.chapter_no as number);
  return numbers.length ? `${Math.min(...numbers)}–${Math.max(...numbers)}` : "không số";
}
