import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertTriangle,
  CheckCircle2,
  Eye,
  FolderOpen,
  ListPlus,
  Lock,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Trash2,
  Upload,
  XCircle,
} from "lucide-react";
import { api, post, postForm, postJson, Chapter, InboxProcessResult, InboxStatus } from "@/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";
import {
  ExtendPlan,
  PatchDurationEstimate,
  PlannedPatch,
  PlannedRangeCheck,
  ReimportPlan,
  errorText,
  PUBLISH_STATUS_LABEL,
} from "./types";
import { CheckField, SectionHead, fieldClass } from "./parts";
import { Numbering, numberBounds, rangeLabel, resolveRange } from "./chapterRange";

/** Nhập liệu của một range. `start`/`end` theo cách đánh số đang chọn;
 * `value` là số chương/patch hoặc số patch, tùy `mode`. */
type BuildRangeDraft = { id: number; start: string; end: string; mode: "size" | "count"; value: string };

type PatchSpan = { patch_index: number; chapter_start: number; chapter_end: number };

type BuildRangePreview = {
  index: number;
  start_chapter: number;
  end_chapter: string | number | null;
  patch_size: number;
  effective_start: number;
  effective_end: number;
  planned_count: number;
  chapter_counts: number[];
  first_patch: PatchSpan | null;
  last_patch: PatchSpan | null;
  /** Phần patch cũ nằm ngoài range. */
  leftovers: PatchSpan[];
  replaced_count: number;
  kept_locked: number;
  fully_locked: boolean;
};

type BuildBatchPreview = {
  ranges: BuildRangePreview[];
  locked_prefix: {
    start_chapter: number;
    end_chapter: number;
    patch_count: number;
    patch_sizes: number[];
    blocked_patch_index: number | null;
  } | null;
  patches: PlannedPatch[];
  blocked_end_chapter: number | null;
  blocked_patch_index: number | null;
  /** Patch giữ nguyên nội dung nhưng đổi số để số patch theo thứ tự chương. */
  renumbered_count: number;
};

type EstimatedPatch = PatchDurationEstimate & { patch_index: number };

/** Lỗi ô chia patch của một range, chặn trước khi gọi backend. */
function valueError(range: BuildRangeDraft) {
  const value = Number(range.value || 1);
  if (!Number.isInteger(value) || value < 1) {
    return `${range.mode === "count" ? "Số patch" : "Chương / patch"} phải là số nguyên từ 1.`;
  }
  if (range.mode === "count" && !range.value) return "Nhập số patch cần chia.";
  return "";
}

/** "10 chương/patch, patch cuối 4" hoặc "3 patch × 4 chương + 1 patch × 3 chương". */
function describeSizes(counts: number[]) {
  const groups: { size: number; patches: number }[] = [];
  for (const size of counts) {
    const last = groups[groups.length - 1];
    if (last?.size === size) last.patches++;
    else groups.push({ size, patches: 1 });
  }
  if (!groups.length) return "";
  if (groups.length === 1) return `${groups[0].size} chương/patch`;
  if (groups.length === 2 && groups[1].patches === 1) {
    return `${groups[0].size} chương/patch, patch cuối ${groups[1].size} chương`;
  }
  return groups.map((group) => `${group.patches} patch × ${group.size} chương`).join(" + ");
}

function formatEstimate(seconds: number) {
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? `~${minutes}p` : `~${Math.floor(minutes / 60)}g${String(minutes % 60).padStart(2, "0")}p`;
}

function listPatches(patches: EstimatedPatch[]) {
  const shown = patches
    .slice(0, 5)
    .map((patch) => `#${patch.patch_index + 1} (${formatEstimate(patch.estimated_seconds ?? 0)})`)
    .join(", ");
  return patches.length > 5 ? `${shown} và ${patches.length - 5} patch khác` : shown;
}

/** Cảnh báo cho các patch ước tính vượt/sát giới hạn 12 giờ của YouTube. */
function durationWarnings(patches: EstimatedPatch[]) {
  const over = patches.filter((patch) => patch.duration_warning === "over");
  const near = patches.filter((patch) => patch.duration_warning === "near");
  const sizes = [...over, ...near].flatMap((patch) => patch.suggested_patch_size ?? []);
  return {
    over: over.length
      ? `${over.length} patch ước tính dài hơn 12 giờ, sẽ bị dừng khi ghép audio vì YouTube không nhận: ${listPatches(over)}.`
      : "",
    near: near.length ? `${near.length} patch sát mức 12 giờ, có thể vượt: ${listPatches(near)}.` : "",
    hint: sizes.length ? `Nên đặt tối đa ${Math.min(...sizes)} chương/patch.` : "",
  };
}

function confirmDuration(patches: EstimatedPatch[]) {
  const { over, hint } = durationWarnings(patches);
  return !over || window.confirm([over, hint, "Vẫn tạo patch?"].filter(Boolean).join("\n\n"));
}

function DurationWarning({ patches, className }: { patches: EstimatedPatch[]; className?: string }) {
  const { over, near, hint } = durationWarnings(patches);
  if (!over && !near) return null;
  return (
    <div
      role="alert"
      className={cn(
        "flex items-start gap-1.5 px-3 py-2 text-xs",
        over ? "bg-red-50 text-red-800" : "bg-amber-50 text-amber-900",
        className
      )}
    >
      <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
      <div className="space-y-1">
        {over && <div>{over}</div>}
        {near && <div>{near}</div>}
        {hint && <div className="font-medium">{hint}</div>}
      </div>
    </div>
  );
}

/** Báo cáo từng patch sau khi xử lý inbox / upload kết quả: nhận audio, hoặc
 * bị từ chối kèm lý do, và trạng thái đưa vào dây chuyền YouTube. */
export function InboxReportList({ report }: { report?: InboxProcessResult }) {
  if (!report) return null;
  const { results, renamed, publish_warning } = report;
  const issues = results.filter((item) => item.status === "error" || item.status === "skipped");
  const okCount = results.filter((item) => item.status === "ok").length;

  return (
    <div className="space-y-3">
      {publish_warning && !report.publish_ready && (
        <div className="flex items-start gap-2 rounded-md bg-amber-50 px-3 py-2 text-[11px] text-amber-900">
          <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
          <span>{publish_warning}</span>
        </div>
      )}

      {results.length > 0 && (
        <div className="overflow-hidden rounded-md border border-border">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-muted/30 px-3 py-2">
            <span className="text-xs font-medium">
              Kết quả từng patch: {okCount} nhận · {issues.length} từ chối / bỏ qua
            </span>
            {report.publish_ready && (
              <span className="text-[10px] font-medium text-emerald-700">
                Auto-upload bật — patch đã nhận sẽ tự đăng lên YouTube
              </span>
            )}
          </div>
          <div className="max-h-72 overflow-auto">
            {results.map((item) => (
              <div
                key={item.filename}
                className="flex flex-col gap-1 border-b border-border px-3 py-2 last:border-0 sm:flex-row sm:items-start sm:gap-3"
              >
                <span className="inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium sm:mt-0.5">
                  {item.status === "ok" ? (
                    <span className="inline-flex items-center gap-1 rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-700">
                      <CheckCircle2 className="h-2.5 w-2.5" /> Đã nhận
                    </span>
                  ) : item.status === "skipped" ? (
                    <span className="inline-flex items-center gap-1 rounded bg-amber-50 px-1.5 py-0.5 text-amber-800">
                      <AlertTriangle className="h-2.5 w-2.5" /> Bỏ qua
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 rounded bg-red-50 px-1.5 py-0.5 text-red-700">
                      <XCircle className="h-2.5 w-2.5" /> Từ chối
                    </span>
                  )}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                    <span className="break-all font-mono text-[11px] font-medium">{item.filename}</span>
                    {item.patch_index != null && (
                      <span className="text-[10px] text-muted-foreground">
                        Patch #{item.patch_index + 1}
                        {item.patch_name ? ` · ${item.patch_name}` : ""}
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 text-[11px] text-muted-foreground">
                    {item.status !== "ok"
                      ? item.detail || "không rõ lý do"
                      : `Audio ${item.audio ? "đã cài" : "giữ nguyên"}${
                          item.timeline
                            ? ` · timeline ${item.timeline === "installed" ? "cài mới" : item.timeline === "rejected" ? "bị từ chối" : item.timeline}`
                            : ""
                        }`}
                  </div>
                  {item.publish_status && (
                    <div className="mt-1">
                      <span
                        className={cn(
                          "inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium",
                          item.publish_status === "queued"
                            ? "bg-blue-50 text-blue-700"
                            : item.publish_status === "blocked_active_pipeline" || item.publish_status === "enqueue_failed"
                              ? "bg-red-50 text-red-700"
                              : item.publish_status.startsWith("skipped_")
                                ? "bg-muted text-muted-foreground"
                                : "bg-emerald-50 text-emerald-700"
                        )}
                      >
                        {item.publish_status === "queued" && item.job_id != null && (
                          <Link to="/queue" className="underline">#{item.job_id}</Link>
                        )}
                        {PUBLISH_STATUS_LABEL[item.publish_status] || item.publish_status}
                      </span>
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {renamed.length > 0 && (
        <details className="text-[11px] text-muted-foreground">
          <summary className="cursor-pointer font-medium text-foreground">
            Đổi tên {renamed.length} file theo tên chuẩn
          </summary>
          <div className="mt-2 space-y-1 pl-1">
            {renamed.map((item) => (
              <div key={`${item.from}-${item.to}`} className="break-all font-mono">
                {item.from} → {item.to}
              </div>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}

export function BuildPanel({
  bookId,
  chapters,
  defaultPatchSize,
  failedCount,
  onMessage,
  onRefresh,
  onBusyChange,
}: {
  bookId: string;
  chapters: Chapter[];
  defaultPatchSize?: number;
  failedCount: number;
  onMessage: (message: string) => void;
  onRefresh: () => Promise<void> | void;
  onBusyChange: (busy: boolean) => void;
}) {
  const [ranges, setRanges] = useState<BuildRangeDraft[]>([
    { id: 1, start: "", end: "", mode: "size", value: "" },
  ]);
  // Chỉ tự tính kế hoạch sau khi người dùng đụng vào form.
  const [touched, setTouched] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const previewRequest = useRef(0);
  const [batchPreview, setBatchPreview] = useState<BuildBatchPreview>();
  const [rangeChecks, setRangeChecks] = useState<PlannedRangeCheck[]>([]);
  const [building, setBuilding] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [inbox, setInbox] = useState<InboxStatus>();
  const [inboxReport, setInboxReport] = useState<InboxProcessResult>();
  const [processingInbox, setProcessingInbox] = useState(false);

  const [reimportPlan, setReimportPlan] = useState<ReimportPlan>();
  const [extendPlan, setExtendPlan] = useState<ExtendPlan>();
  const [updateChanged, setUpdateChanged] = useState(false);
  const [working, setWorking] = useState(false);
  // Nguồn EPUB cho cập nhật: file gốc đã lưu hay file mới tải lên.
  const [updateSource, setUpdateSource] = useState<"stored" | "upload">("stored");
  const [updateFile, setUpdateFile] = useState<File | null>(null);
  // Khoảng mục (1-based, gồm cả hai đầu) trong file EPUB mới — chỉ xét/nạp các
  // mục này, bỏ qua phần đầu để tránh diff lại từ đầu gây khớp nhầm.
  const [rangeFrom, setRangeFrom] = useState("");
  const [rangeTo, setRangeTo] = useState("");
  const [previewing, setPreviewing] = useState(false);
  const [lastImport, setLastImport] = useState("");

  const rangeParams = () => {
    const query = new URLSearchParams();
    if (rangeFrom) query.set("parsed_start", rangeFrom);
    if (rangeTo) query.set("parsed_end", rangeTo);
    return query.toString();
  };

  const rangeForm = (form: FormData) => {
    if (rangeFrom) form.set("parsed_start", rangeFrom);
    if (rangeTo) form.set("parsed_end", rangeTo);
    return form;
  };

  const loadPlans = useCallback(async () => {
    try {
      const [reimport, extend] = await Promise.all([
        api<ReimportPlan>(`/books/${bookId}/reimport/preview`).catch(() => undefined),
        api<ExtendPlan>(`/books/${bookId}/patches/extend/preview`),
      ]);
      setReimportPlan(reimport);
      setExtendPlan(extend);
    } catch (error) {
      onMessage(errorText(error));
    }
  }, [bookId, onMessage]);

  const loadInbox = useCallback(async () => {
    try {
      setInbox(await api<InboxStatus>(`/books/${bookId}/patches/result-inbox`));
    } catch (error) {
      onMessage(errorText(error));
    }
  }, [bookId, onMessage]);

  useEffect(() => {
    loadPlans();
    loadInbox();
  }, [loadPlans, loadInbox]);

  const openInbox = async () => {
    try {
      const result = await post(`/books/${bookId}/patches/result-inbox/open`) as { path: string };
      setInbox((current) => ({ path: result.path, files: current?.files || [], count: current?.count || 0 }));
      onMessage(`Đã mở folder nhận kết quả: ${result.path}`);
    } catch (error) {
      onMessage(errorText(error));
    }
  };

  const processInbox = async () => {
    setProcessingInbox(true);
    onBusyChange(true);
    try {
      const report = await api<InboxProcessResult>(`/books/${bookId}/patches/result-inbox/process`, {
        method: "POST",
      });
      const problems = report.results.filter((item) => item.status === "error" || item.status === "skipped");
      const installedNote = report.publish_ready
        ? " Auto-upload đang bật — patch đã nhận sẽ chạy tiếp dây chuyền đăng."
        : report.auto_upload
          ? ` Auto-upload bật nhưng chưa sẵn sàng.${report.publish_warning ? ` ${report.publish_warning}` : ""}`
          : "";
      setInboxReport(report);
      onMessage(
        `Đã xử lý ${report.installed} audio, đổi tên ${report.renamed.length} file.${installedNote}${
          problems.length ? ` ${problems.length} mục bị từ chối — xem chi tiết bên dưới.` : ""
        }`
      );
      await Promise.all([loadInbox(), onRefresh()]);
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setProcessingInbox(false);
      onBusyChange(false);
    }
  };

  const runIncremental = async (action: () => Promise<string>) => {
    setWorking(true);
    onBusyChange(true);
    try {
      onMessage(await action());
      await Promise.all([loadPlans(), onRefresh()]);
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setWorking(false);
      onBusyChange(false);
    }
  };

  /** Xem trước diff mà chưa ghi gì: nạp file (upload hoặc gốc) + khoảng chọn. */
  const previewUpdate = async () => {
    if (updateSource === "upload" && !updateFile) {
      onMessage("Hãy chọn file EPUB mới trước khi xem trước.");
      return;
    }
    setPreviewing(true);
    try {
      if (updateSource === "upload" && updateFile) {
        const form = rangeForm(new FormData());
        form.set("epub_file", updateFile);
        setReimportPlan(await postForm<ReimportPlan>(`/books/${bookId}/reimport/preview`, form));
      } else {
        const query = rangeParams();
        setReimportPlan(
          await api<ReimportPlan>(`/books/${bookId}/reimport/preview${query ? `?${query}` : ""}`).catch(
            () => undefined
          )
        );
      }
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setPreviewing(false);
    }
  };

  /** Nạp chương mới vào DB theo đúng nguồn + khoảng đã xem trước. */
  const importUpdate = () =>
    runIncremental(async () => {
      const form = rangeForm(new FormData());
      form.set("update_changed", updateChanged ? "true" : "false");
      if (updateSource === "upload") {
        if (!updateFile) throw new Error("Chưa chọn file EPUB mới.");
        form.set("epub_file", updateFile);
      }
      const result = await postForm<{
        inserted: number;
        updated: number;
        skipped_changed: number;
        updated_chapter_indices?: number[];
        skipped_changed_indices?: number[];
        existing_patches?: boolean;
        patches_created?: number;
        patches_replaced?: number;
        patches_too_long?: number[];
      }>(`/books/${bookId}/reimport`, form);
      const parts = [`thêm ${result.inserted} chương`, `cập nhật ${result.updated} chương`];
      if (result.skipped_changed) {
        parts.push(`bỏ qua ${result.skipped_changed} chương đổi nội dung nhưng đã có audio hoàn thành`);
      }
      let summary = `Đã nạp: ${parts.join(", ")}.`;
      if (result.updated_chapter_indices?.length) {
        summary += ` Chương đổi nội dung đã ghi: ${result.updated_chapter_indices.map((index) => `#${index + 1}`).join(", ")}.`;
      }
      if (result.skipped_changed_indices?.length) {
        summary += ` Chương đổi nội dung được giữ nguyên: ${result.skipped_changed_indices.map((index) => `#${index + 1}`).join(", ")}.`;
      }
      if (result.patches_created) {
        summary += ` Tự động gộp/tạo ${result.patches_created} patch`;
        summary += result.patches_replaced ? ` (gộp lại ${result.patches_replaced} patch cuối chưa đủ chương).` : ".";
        if (result.patches_too_long?.length) {
          summary += ` Cảnh báo: patch ${result.patches_too_long.map((index) => `#${index + 1}`).join(", ")} ước tính dài hơn 12 giờ, YouTube sẽ không nhận — hãy chia lại với ít chương hơn.`;
        }
      } else if (result.inserted && result.existing_patches) {
        summary += " Chương mới đã được chèn đúng thứ tự mục lục và cập nhật vào patch tương ứng.";
      } else if (result.inserted) {
        summary += " Chưa có patch nào — hãy xây dựng patch bên trên.";
      }
      setLastImport(summary);
      return summary;
    });

  const extendPatches = () => {
    if (!confirmDuration(extendPlan?.patches ?? [])) return;
    return runIncremental(async () => {
      const result = await post(`/books/${bookId}/patches/extend`) as { created: number; replaced?: number };
      const created = result.created;
      if (!created) return "Không có chương nào cần tạo patch.";
      const regrouped = result.replaced
        ? ` Đã gộp lại ${result.replaced} patch cuối chưa có video theo số chương/patch.`
        : "";
      return `Đã tạo/cập nhật ${created} patch cho các chương mới.${regrouped}`;
    });
  };

  const updateRange = (id: number, patch: Partial<Omit<BuildRangeDraft, "id">>) => {
    setTouched(true);
    setRanges((current) => current.map((range) => (range.id === id ? { ...range, ...patch } : range)));
  };

  const addRange = () => {
    setTouched(true);
    setRanges((current) => {
      const last = current[current.length - 1];
      const nextStart = last?.end ? String(Number(last.end) + 1) : "";
      return [...current, { id: (last?.id ?? 0) + 1, start: nextStart, end: "", mode: "size", value: "" }];
    });
  };

  const removeRange = (id: number) => {
    setTouched(true);
    setRanges((current) => (current.length > 1 ? current.filter((range) => range.id !== id) : current));
  };

  const chapterMax = Math.max(0, chapters.length - 1);
  const hasNumbers = chapters.some((chapter) => !chapter.is_excluded && chapter.chapter_no != null);
  const [preferredNumbering, setNumbering] = useState<Numbering>("real");
  const numbering: Numbering = hasNumbers ? preferredNumbering : "order";
  const bounds = numberBounds(chapters, numbering);
  const resolved = ranges.map((range) => resolveRange(chapters, numbering, range.start, range.end));
  const inputErrors = ranges.map((range, index) => resolved[index].error || valueError(range));
  const inputsValid = inputErrors.every((error) => !error);
  /** "#24 (chương 231–235)" — số patch trùng với cột # ở tab Patches. */
  const patchText = (patch: PatchSpan) =>
    `#${patch.patch_index + 1} (${numbering === "real" ? "chương" : "mục"} ${rangeLabel(
      chapters,
      numbering,
      patch.chapter_start,
      patch.chapter_end
    )})`;

  /** Đổi cách đánh số thì các số đã gõ không còn cùng nghĩa. */
  const changeNumbering = (next: Numbering) => {
    setNumbering(next);
    setRanges((current) => current.map((range) => ({ ...range, start: "", end: "" })));
  };

  const rangesPayload = () =>
    ranges.map((range, index) => {
      const target = resolved[index];
      return {
        // Backend nhận chapter_index (từ 0).
        start_chapter: target.error === undefined ? String(target.start) : "",
        end_chapter: target.error === undefined ? String(target.end) : "",
        patch_size: range.mode === "size" ? range.value : "",
        patch_count: range.mode === "count" ? range.value : "",
      };
    });

  const preview = async (request: number) => {
    try {
      // Xem trước toàn bộ range theo đúng thứ tự áp dụng, kèm soát khoảng chương.
      const payload = rangesPayload();
      const [result, checks] = await Promise.all([
        postJson<BuildBatchPreview>(`/books/${bookId}/patches/auto-build/batch-preview`, { ranges: payload }),
        Promise.all(
          payload.map((range) => {
            const query = new URLSearchParams(Object.entries(range).filter(([, value]) => value));
            return api<PlannedRangeCheck>(`/books/${bookId}/patches/auto-build/range-check?${query}`).catch(
              () => undefined
            );
          })
        ),
      ]);
      if (request !== previewRequest.current) return;
      setBatchPreview(result);
      setRangeChecks(checks.filter((check): check is PlannedRangeCheck => Boolean(check)));
    } catch (error) {
      if (request === previewRequest.current) setPreviewError(errorText(error));
    }
  };

  // Gõ xong một nhịp là tính lại; câu trả lời của lần nhập cũ bị bỏ.
  useEffect(() => {
    const request = ++previewRequest.current;
    setBatchPreview(undefined);
    setRangeChecks([]);
    setPreviewError("");
    if (!touched || !inputsValid) return;
    const timer = window.setTimeout(() => void preview(request), 400);
    return () => window.clearTimeout(timer);
  }, [bookId, ranges, numbering, chapters.length, touched, inputsValid]);

  const build = async () => {
    setBuilding(true);
    onBusyChange(true);
    try {
      // Tính lại kế hoạch ngay trước khi tạo: range có thể đã đổi sau lần xem trước,
      // hoặc chưa từng được xem trước.
      const plan = await postJson<BuildBatchPreview>(`/books/${bookId}/patches/auto-build/batch-preview`, {
        ranges: rangesPayload(),
      });
      if (!confirmDuration(plan.patches)) {
        setBatchPreview(plan);
        setRangeChecks([]);
        return;
      }
      const result = await postJson<{
        results: { created: number; replaced: number; kept_locked: number; blocked_patch_index?: number | null }[];
        created: number;
        replaced: number;
        kept_locked: number;
      }>(`/books/${bookId}/patches/auto-build-batch`, {
        ranges: rangesPayload(),
      });
      setTouched(false);
      setBatchPreview(undefined);
      setRangeChecks([]);
      const blockedPatchIndex = result.results.find((item) => item.blocked_patch_index != null)?.blocked_patch_index;
      const notes = [
        result.created ? `tạo ${result.created} patch` : "",
        result.replaced ? `thay thế ${result.replaced} patch cũ chưa khóa` : "",
        plan.renumbered_count ? `đánh số lại ${plan.renumbered_count} patch` : "",
        result.kept_locked
          ? blockedPatchIndex != null
            ? `giữ nguyên ${result.kept_locked} patch trong vùng khóa tới patch #${blockedPatchIndex + 1} có video`
            : `giữ nguyên ${result.kept_locked} patch đã khóa (có video)`
          : "",
      ].filter(Boolean);
      onMessage(notes.length ? `Đã xây dựng lại: ${notes.join(", ")}.` : "Không có patch nào thay đổi.");
      await onRefresh();
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setBuilding(false);
      onBusyChange(false);
    }
  };

  const retryFailed = async () => {
    onBusyChange(true);
    try {
      await post(`/books/${bookId}/patches/retry-failed`);
      onMessage("Đã đưa các patch lỗi vào hàng đợi.");
      await onRefresh();
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      onBusyChange(false);
    }
  };

  const uploadResults = async (files: FileList | null) => {
    if (!files?.length) return;
    setUploading(true);
    onBusyChange(true);
    try {
      const form = new FormData();
      Array.from(files).forEach((file) => form.append("files", file));
      const report = await postForm<InboxProcessResult>(`/books/${bookId}/patches/upload-results`, form);
      const problems = report.results.filter((item) => item.status === "error" || item.status === "skipped");
      setInboxReport(report);
      onMessage(
        `Đã nhận ${report.installed} kết quả audio.${
          problems.length ? ` ${problems.length} mục bị từ chối — xem chi tiết bên dưới.` : ""
        }`
      );
      await onRefresh();
    } catch (error) {
      onMessage(errorText(error));
    } finally {
      setUploading(false);
      onBusyChange(false);
    }
  };

  const previewIssues = Array.from(
    new Map(
      rangeChecks
        .flatMap((check) => check.issues)
        .map((issue) => [`${issue.code}:${issue.message}`, issue])
    ).values()
  );
  const previewHasError = rangeChecks.some((check) => check.has_error);

  const headerClass = "border-b border-border bg-muted/20 px-4 py-3";
  const rangeGrid = "grid grid-cols-[1.75rem_repeat(4,minmax(0,1fr))_2rem] items-center gap-2";
  const autoSize = `Tự động (${defaultPatchSize ?? 10})`;
  const needsFile = updateSource === "upload" && !updateFile;

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className={headerClass}>
          <SectionHead
            icon={RefreshCw}
            title="Xây dựng patch"
            action={
              <Button asChild variant="link" size="sm" className="h-auto p-0 text-xs">
                <Link to="/queue">Hàng đợi →</Link>
              </Button>
            }
          />
        </CardHeader>

        <CardContent className="space-y-3 p-4">
          <div className="space-y-1.5">
            {hasNumbers ? (
              <label className="flex items-center gap-2 pb-1 text-[11px] text-muted-foreground">
                Nhập theo
                <select
                  className={cn(fieldClass, "w-auto")}
                  value={numbering}
                  onChange={(event) => changeNumbering(event.target.value as Numbering)}
                >
                  <option value="real">Số chương thật (trong tiêu đề)</option>
                  <option value="order">Thứ tự mục lục</option>
                </select>
              </label>
            ) : (
              <div className="pb-1 text-[11px] text-amber-700">
                Không đọc được số chương trong tiêu đề — đang nhập theo thứ tự mục lục.
              </div>
            )}
            <div className={cn(rangeGrid, "text-[11px] font-medium text-muted-foreground")}>
              <span />
              <span>
                Từ chương ({bounds.min}–{bounds.max})
              </span>
              <span>Tới chương</span>
              <span>Chia theo</span>
              <span>Giá trị</span>
              <span />
            </div>
            {ranges.map((range, index) => {
              const planned = batchPreview?.ranges[index];
              const target = resolved[index];
              const widened =
                planned &&
                !planned.fully_locked &&
                target.error === undefined &&
                (planned.effective_start !== target.start || planned.effective_end !== target.end);
              return (
                <div key={range.id} className="space-y-1">
                  <div className={rangeGrid}>
                    <span className="text-center font-mono text-[11px] text-muted-foreground">#{index + 1}</span>
                    <input
                      className={fieldClass}
                      type="number"
                      min={bounds.min}
                      max={bounds.max}
                      placeholder={String(bounds.min)}
                      aria-label={`Từ chương · range ${index + 1}`}
                      value={range.start}
                      onChange={(event) => updateRange(range.id, { start: event.target.value })}
                    />
                    <input
                      className={fieldClass}
                      type="number"
                      min={bounds.min}
                      max={bounds.max}
                      placeholder={String(bounds.max)}
                      aria-label={`Tới chương · range ${index + 1}`}
                      value={range.end}
                      onChange={(event) => updateRange(range.id, { end: event.target.value })}
                    />
                    <select
                      className={fieldClass}
                      aria-label={`Chia theo · range ${index + 1}`}
                      value={range.mode}
                      onChange={(event) =>
                        updateRange(range.id, { mode: event.target.value as BuildRangeDraft["mode"], value: "" })
                      }
                    >
                      <option value="size">Chương / patch</option>
                      <option value="count">Số patch</option>
                    </select>
                    <input
                      className={fieldClass}
                      type="number"
                      min="1"
                      placeholder={range.mode === "count" ? "Số patch" : autoSize}
                      aria-label={`${range.mode === "count" ? "Số patch" : "Chương / patch"} · range ${index + 1}`}
                      value={range.value}
                      onChange={(event) => updateRange(range.id, { value: event.target.value })}
                    />
                    {ranges.length > 1 ? (
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="h-8 w-8 text-muted-foreground hover:text-destructive"
                        title="Xóa range"
                        aria-label={`Xóa range ${index + 1}`}
                        onClick={() => removeRange(range.id)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    ) : (
                      <span />
                    )}
                  </div>
                  <div className="pl-9 text-[11px]" aria-live="polite">
                    {touched && inputErrors[index] ? (
                      <span className="text-red-700">{inputErrors[index]}</span>
                    ) : planned ? (
                      planned.fully_locked ? (
                        <span className="text-muted-foreground">Trong vùng khóa — không tạo patch nào.</span>
                      ) : (
                        <span>
                          {target.error === undefined && numbering === "real" && !widened && (
                            <span className="text-muted-foreground">
                              mục {target.start + 1}–{target.end + 1}{" "}
                            </span>
                          )}
                          → <span className="font-semibold">{planned.planned_count} patch</span>
                          {planned.planned_count > 0 && ` · ${describeSizes(planned.chapter_counts)}`}
                          {planned.leftovers.length > 0 && (
                            <span className="text-amber-700">
                              {" "}
                              · patch cũ bị cắt: thêm {planned.leftovers.length} patch cho phần ngoài range (
                              {planned.leftovers.map(patchText).join(", ")})
                            </span>
                          )}
                          {widened && (
                            <span className="text-amber-700">
                              {" "}
                              · thực tế áp dụng chương{" "}
                              {rangeLabel(chapters, numbering, planned.effective_start, planned.effective_end)} (do
                              vùng khóa)
                            </span>
                          )}
                          {planned.first_patch && planned.last_patch && (
                            <span className="block text-muted-foreground">
                              {planned.planned_count > 1
                                ? `Patch đầu ${patchText(planned.first_patch)} · patch cuối ${patchText(planned.last_patch)}`
                                : `Patch ${patchText(planned.first_patch)}`}
                            </span>
                          )}
                        </span>
                      )
                    ) : touched && inputsValid && !previewError ? (
                      <span className="text-muted-foreground">Đang tính...</span>
                    ) : null}
                  </div>
                </div>
              );
            })}
            {previewError && <div className="text-xs text-red-700">{previewError}</div>}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={addRange}
              title="Mỗi range có số chương/patch riêng, áp dụng lần lượt từ trên xuống"
            >
              <Plus className="h-3.5 w-3.5" /> Thêm range
            </Button>
            <span className="inline-flex items-center gap-1 text-[11px] text-muted-foreground">
              <Lock className="h-3 w-3" /> Patch đã có video được giữ nguyên
            </span>
            <div className="ml-auto flex flex-wrap items-center gap-2">
              {failedCount > 0 && (
                <Button variant="outline" size="sm" onClick={retryFailed}>
                  <RotateCcw className="h-3.5 w-3.5" /> Retry lỗi ({failedCount})
                </Button>
              )}
              <Button size="sm" onClick={build} disabled={building || !inputsValid}>
                {building
                  ? "Đang xây dựng..."
                  : batchPreview
                    ? `Build ${batchPreview.patches.length} patch`
                    : "Build patch"}
              </Button>
            </div>
          </div>

          {batchPreview && (
            <div className="overflow-hidden rounded-md border border-border">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-muted/40 px-3 py-1.5">
                <span className="text-xs font-medium">
                  Kế hoạch: {batchPreview.patches.length} patch mới
                  {batchPreview.locked_prefix ? ` · giữ ${batchPreview.locked_prefix.patch_count} patch khóa` : ""}
                  {batchPreview.renumbered_count
                    ? ` · đánh số lại ${batchPreview.renumbered_count} patch theo thứ tự chương`
                    : ""}
                </span>
              </div>

              <DurationWarning patches={batchPreview.patches} className="border-b border-border" />

              {previewIssues.length > 0 && (
                <div
                  className={cn(
                    "space-y-1 border-b border-border px-3 py-2 text-xs",
                    previewHasError ? "bg-red-50 text-red-800" : "bg-amber-50 text-amber-900"
                  )}
                >
                  {previewIssues.map((issue, index) => (
                    <div key={`${issue.code}-${index}`} className="flex items-start gap-1.5">
                      <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                      <span>{issue.message}</span>
                    </div>
                  ))}
                </div>
              )}

              <div className="max-h-72 overflow-auto">
                <Table>
                  <TableHeader className="sticky top-0 bg-card">
                    <TableRow>
                      <TableHead colSpan={2}>{numbering === "real" ? "Chương" : "Mục"}</TableHead>
                      <TableHead>Chương / patch</TableHead>
                      <TableHead>Kết quả</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {batchPreview.locked_prefix && (
                      <TableRow className="bg-slate-50">
                        <TableCell className="py-1.5 font-mono text-xs" colSpan={2}>
                          {rangeLabel(
                            chapters,
                            numbering,
                            batchPreview.locked_prefix.start_chapter,
                            batchPreview.locked_prefix.end_chapter
                          )}
                        </TableCell>
                        <TableCell className="py-1.5 font-mono text-xs">
                          {batchPreview.locked_prefix.patch_sizes.length
                            ? batchPreview.locked_prefix.patch_sizes.join(", ")
                            : "—"}
                        </TableCell>
                        <TableCell className="py-1.5 text-xs">
                          <span className="inline-flex items-center gap-1 font-medium text-slate-700">
                            <Lock className="h-3 w-3" /> Khóa · giữ {batchPreview.locked_prefix.patch_count} patch
                            {batchPreview.locked_prefix.blocked_patch_index != null
                              ? ` (tới #${batchPreview.locked_prefix.blocked_patch_index + 1})`
                              : ""}
                          </span>
                        </TableCell>
                      </TableRow>
                    )}
                    {batchPreview.ranges.map((range) => {
                      const target = resolved[range.index];
                      const [from, to] =
                        range.fully_locked && target.error === undefined
                          ? [target.start, target.end]
                          : [range.effective_start, range.effective_end];
                      return (
                        <TableRow key={range.index}>
                          <TableCell className="py-1.5 font-mono text-xs" colSpan={2}>
                            {rangeLabel(chapters, numbering, from, to)}
                          </TableCell>
                          <TableCell className="py-1.5 font-mono text-xs">{range.patch_size}</TableCell>
                          <TableCell className="py-1.5 text-xs">
                            {range.fully_locked ? (
                              <span className="text-muted-foreground">Trong vùng khóa — bỏ qua</span>
                            ) : (
                              <span>
                                Tạo <span className="font-mono font-semibold">{range.planned_count}</span> patch
                                {range.replaced_count > 0 && (
                                  <span className="text-muted-foreground"> · thay {range.replaced_count} patch cũ</span>
                                )}
                              </span>
                            )}
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              </div>

              {batchPreview.patches.length > 0 && (
                <details className="border-t border-border px-3 py-2 text-xs">
                  <summary className="cursor-pointer font-medium text-muted-foreground hover:text-foreground">
                    Chi tiết {batchPreview.patches.length} patch
                  </summary>
                  <div className="mt-2 max-h-56 overflow-auto rounded-md border border-border">
                    <Table>
                      <TableHeader className="sticky top-0 bg-card">
                        <TableRow>
                          <TableHead>#</TableHead>
                          <TableHead>Chương</TableHead>
                          <TableHead>Số chương</TableHead>
                          <TableHead>Tên</TableHead>
                          <TableHead>Ghi chú</TableHead>
                          <TableHead className="text-right">Ước tính</TableHead>
                          <TableHead className="text-right">Chunk</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {batchPreview.patches.map((item) => (
                          <TableRow key={item.patch_index}>
                            <TableCell className="py-1.5 font-mono text-xs">#{item.patch_index + 1}</TableCell>
                            <TableCell className="py-1.5 text-xs">
                              {item.chapter_start + 1}–{item.chapter_end + 1}
                            </TableCell>
                            <TableCell
                              className={cn(
                                "py-1.5 font-mono text-xs",
                                item.chapter_no_start == null ? "text-amber-700" : "text-muted-foreground"
                              )}
                            >
                              {item.chapter_no_start == null ? "—" : `${item.chapter_no_start}–${item.chapter_no_end}`}
                            </TableCell>
                            <TableCell className="py-1.5 text-xs">{item.name}</TableCell>
                            <TableCell className="py-1.5 text-xs">
                              {item.replaces?.length ? (
                                <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-800">
                                  Gộp từ #{item.replaces.map((index) => index + 1).join(", #")}
                                </span>
                              ) : (
                                <span className="text-muted-foreground">Mới</span>
                              )}
                            </TableCell>
                            <TableCell
                              className={cn(
                                "whitespace-nowrap py-1.5 text-right font-mono text-xs",
                                item.duration_warning === "over" && "font-semibold text-red-700",
                                item.duration_warning === "near" && "font-semibold text-amber-700"
                              )}
                            >
                              {item.estimated_seconds != null ? formatEstimate(item.estimated_seconds) : "—"}
                            </TableCell>
                            <TableCell className="py-1.5 text-right font-mono text-xs">{item.chunk_count}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </div>
                </details>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className={headerClass}>
          <SectionHead
            icon={FolderOpen}
            title="Nhận kết quả audio"
            action={
              <span className="font-mono text-[11px] text-muted-foreground">{inbox?.count || 0} mục chờ</span>
            }
          />
        </CardHeader>
        <CardContent className="space-y-3 p-4">
          <div className="flex flex-wrap items-center gap-2">
            <div
              className="min-w-0 flex-1 truncate rounded-md border border-border bg-muted/20 px-2.5 py-1.5 font-mono text-[11px]"
              title={`Chép zip / thư mục batch từ Drive, hoặc ${bookId}_001.wav + ${bookId}_001.timeline.json vào folder này`}
            >
              {inbox?.path || "Đang tạo folder..."}
            </div>
            <Button size="sm" variant="outline" onClick={openInbox}>
              <FolderOpen className="h-3.5 w-3.5" /> Mở
            </Button>
            <Button
              size="sm"
              variant="ghost"
              className="px-2"
              onClick={loadInbox}
              disabled={processingInbox}
              title="Quét lại"
              aria-label="Quét lại"
            >
              <RefreshCw className="h-3.5 w-3.5" />
            </Button>
            <Button asChild size="sm" variant="ghost" title="Upload trực tiếp zip batch / WAV / timeline">
              <label className="cursor-pointer">
                <input
                  className="hidden"
                  type="file"
                  multiple
                  accept=".zip,.wav,.json"
                  onChange={(event) => {
                    uploadResults(event.target.files);
                    event.currentTarget.value = "";
                  }}
                />
                <Upload className="h-3.5 w-3.5" /> {uploading ? "Đang upload..." : "Upload"}
              </label>
            </Button>
            <Button size="sm" onClick={processInbox} disabled={processingInbox || !inbox?.count}>
              <Play className="h-3.5 w-3.5" /> {processingInbox ? "Đang xử lý..." : "Xử lý"}
            </Button>
          </div>
          <InboxReportList report={inboxReport} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader className={headerClass}>
          <SectionHead
            icon={ListPlus}
            title="Cập nhật sách"
            action={
              <div className="flex rounded-md border border-border bg-card p-0.5">
                {(
                  [
                    { value: "stored", label: "EPUB gốc" },
                    { value: "upload", label: "EPUB mới" },
                  ] as const
                ).map((option) => (
                  <button
                    key={option.value}
                    type="button"
                    onClick={() => setUpdateSource(option.value)}
                    className={cn(
                      "rounded px-2.5 py-1 text-[11px] font-medium transition-colors",
                      updateSource === option.value
                        ? "bg-primary text-primary-foreground"
                        : "text-muted-foreground hover:text-foreground"
                    )}
                  >
                    {option.label}
                  </button>
                ))}
              </div>
            }
          />
        </CardHeader>
        <CardContent className="space-y-3 p-4 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            {updateSource === "upload" && (
              <>
                <label className="inline-flex">
                  <input
                    className="hidden"
                    type="file"
                    accept=".epub"
                    onChange={(event) => {
                      setUpdateFile(event.target.files?.[0] || null);
                      setLastImport("");
                      event.currentTarget.value = "";
                    }}
                  />
                  <span className="inline-flex h-8 cursor-pointer items-center gap-2 rounded-md border border-input px-3 text-xs font-medium hover:bg-muted">
                    <Upload className="h-3.5 w-3.5" /> {updateFile ? "Đổi file" : "Chọn file EPUB"}
                  </span>
                </label>
                {updateFile && (
                  <span className="inline-flex min-w-0 items-center gap-2 rounded-md bg-muted/40 px-2.5 py-1.5">
                    <span className="max-w-48 truncate font-mono text-[11px]">{updateFile.name}</span>
                    <button
                      className="text-muted-foreground hover:text-foreground"
                      title="Bỏ chọn file"
                      onClick={() => setUpdateFile(null)}
                    >
                      <XCircle className="h-3.5 w-3.5" />
                    </button>
                  </span>
                )}
              </>
            )}
            <input
              className={cn(fieldClass, "h-8 w-24")}
              type="number"
              min="1"
              placeholder="Từ mục 1"
              title="Từ mục (trong file EPUB) — trống = từ đầu file"
              aria-label="Từ mục"
              value={rangeFrom}
              onChange={(event) => setRangeFrom(event.target.value)}
            />
            <span className="text-muted-foreground">–</span>
            <input
              className={cn(fieldClass, "h-8 w-24")}
              type="number"
              min="1"
              placeholder="Hết file"
              title="Đến mục — trống = đến hết file"
              aria-label="Đến mục"
              value={rangeTo}
              onChange={(event) => setRangeTo(event.target.value)}
            />
            <CheckField checked={updateChanged} onChange={setUpdateChanged} label="Ghi đè chương đổi nội dung" />
            <div className="ml-auto flex items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={previewUpdate}
                disabled={previewing || working || needsFile}
              >
                <Eye className="h-3.5 w-3.5" /> {previewing ? "Đang xem..." : "Xem trước"}
              </Button>
              <Button size="sm" onClick={importUpdate} disabled={working || previewing || needsFile}>
                <RefreshCw className={cn("h-3.5 w-3.5", working && "animate-spin")} />
                {working ? "Đang nạp..." : "Nạp chương mới"}
              </Button>
            </div>
          </div>

          {lastImport && <div className="rounded-md bg-emerald-50 px-3 py-2 text-emerald-800">{lastImport}</div>}

          {reimportPlan ? (
            <div className="flex flex-wrap gap-x-5 gap-y-1 rounded-md bg-muted/30 px-3 py-2">
              <PlanStat label="Đang có" value={reimportPlan.existing_count} />
              <PlanStat
                label={
                  reimportPlan.ranged
                    ? `Mục ${reimportPlan.parsed_start || 1}–${reimportPlan.parsed_end || reimportPlan.parsed_count}`
                    : "Trong EPUB"
                }
                value={reimportPlan.parsed_count}
              />
              <PlanStat label="Không đổi" value={reimportPlan.matched_count} />
              <PlanStat label="Mới" value={reimportPlan.added.length} tone="good" />
              <PlanStat label="Đổi nội dung" value={reimportPlan.changed.length} tone="warn" />
            </div>
          ) : (
            <div className="text-muted-foreground">
              {updateSource === "upload"
                ? "Chọn file EPUB rồi bấm Xem trước."
                : "Không đọc được EPUB gốc — hãy tải file EPUB mới lên."}
            </div>
          )}

          {reimportPlan && reimportPlan.added.length > 0 && (
            <ChapterList title={`${reimportPlan.added.length} chương sẽ thêm`} more={reimportPlan.added.length - 50}>
              {reimportPlan.added.slice(0, 50).map((chapter, index) => (
                <ChapterRow
                  key={`${chapter.title}-${index}`}
                  tag={chapter.chapter_no ?? "—"}
                  title={chapter.title}
                  meta={chapter.char_count.toLocaleString("vi-VN")}
                />
              ))}
            </ChapterList>
          )}

          {reimportPlan && reimportPlan.changed.length > 0 && (
            <ChapterList
              tone="warn"
              title={`${reimportPlan.changed.length} chương đổi nội dung — ${
                updateChanged ? "ghi đè (trừ chương đã có audio)" : "giữ nguyên"
              }`}
              more={reimportPlan.changed.length - 50}
            >
              {reimportPlan.changed.slice(0, 50).map((chapter) => (
                <ChapterRow
                  key={chapter.chapter_index}
                  tag={`#${chapter.chapter_index + 1}${chapter.chapter_no != null ? ` · Ch. ${chapter.chapter_no}` : ""}`}
                  title={chapter.title}
                  meta={`${chapter.old_char_count.toLocaleString("vi-VN")} → ${chapter.new_char_count.toLocaleString("vi-VN")}`}
                />
              ))}
            </ChapterList>
          )}

          {reimportPlan && reimportPlan.removed.length > 0 && (
            <ChapterList
              tone="muted"
              title={`${reimportPlan.removed.length} chương không còn trong EPUB mới — giữ nguyên`}
              more={reimportPlan.removed.length - 30}
            >
              {reimportPlan.removed.slice(0, 30).map((chapter) => (
                <ChapterRow key={chapter.chapter_index} tag={`#${chapter.chapter_index + 1}`} title={chapter.title} />
              ))}
            </ChapterList>
          )}

          <div className="space-y-2 border-t border-border pt-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">Patch bổ sung</span>
              <span className="text-muted-foreground">
                {extendPlan?.patches.length
                  ? `${extendPlan.uncovered_chapters} chương chưa có patch`
                  : "Mọi chương đã có patch"}
              </span>
              {extendPlan && extendPlan.patches.length > 0 && (
                <Button
                  size="sm"
                  className="ml-auto"
                  onClick={extendPatches}
                  disabled={working}
                  title="Patch cuối chưa có video được gộp lại cho đủ số chương/patch"
                >
                  <ListPlus className="h-3.5 w-3.5" />
                  {extendPlan.patches.some((patch) => patch.replaces?.length)
                    ? `Gộp & tạo ${extendPlan.patches.length} patch`
                    : `Thêm ${extendPlan.patches.length} patch`}
                </Button>
              )}
            </div>
            {extendPlan && <DurationWarning patches={extendPlan.patches} className="rounded-md" />}
            {extendPlan && extendPlan.patches.length > 0 && (
              <div className="flex flex-wrap gap-1">
                {extendPlan.patches.map((patch) => (
                  <span key={patch.patch_index} className="rounded bg-muted px-2 py-1 font-mono text-[10px]">
                    #{patch.patch_index + 1} · Ch. {patch.chapter_start + 1}–{patch.chapter_end + 1} · {patch.chunk_count} chunk
                    {patch.estimated_seconds != null ? ` · ${formatEstimate(patch.estimated_seconds)}` : ""}
                    {patch.replaces?.length ? ` · gộp từ #${patch.replaces.map((i) => i + 1).join(", #")}` : ""}
                  </span>
                ))}
              </div>
            )}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

function PlanStat({ label, value, tone }: { label: string; value: number; tone?: "good" | "warn" }) {
  return (
    <span className="inline-flex items-baseline gap-1.5">
      <span className="text-muted-foreground">{label}</span>
      <span
        className={cn(
          "font-mono font-semibold",
          value > 0 && tone === "good" && "text-emerald-600",
          value > 0 && tone === "warn" && "text-amber-600"
        )}
      >
        {value}
      </span>
    </span>
  );
}

function ChapterList({
  title,
  tone,
  more,
  children,
}: {
  title: string;
  tone?: "warn" | "muted";
  more: number;
  children: React.ReactNode;
}) {
  return (
    <div
      className={cn(
        "rounded-md border",
        tone === "warn" ? "border-amber-200 bg-amber-50/50" : tone === "muted" ? "border-slate-200 bg-slate-50/70" : "border-border"
      )}
    >
      <div
        className={cn(
          "border-b px-3 py-1.5 font-medium",
          tone === "warn" ? "border-amber-200 text-amber-900" : tone === "muted" ? "border-slate-200 text-slate-800" : "border-border bg-muted/30"
        )}
      >
        {title}
      </div>
      <div className="max-h-36 overflow-auto">
        {children}
        {more > 0 && <div className="px-3 py-1 text-[11px] text-muted-foreground">… và {more} chương nữa.</div>}
      </div>
    </div>
  );
}

function ChapterRow({ tag, title, meta }: { tag: React.ReactNode; title: string; meta?: string }) {
  return (
    <div className="flex items-center gap-3 border-b border-border/60 px-3 py-1 last:border-0">
      <span className="shrink-0 font-mono text-[10px] text-muted-foreground">{tag}</span>
      <span className="min-w-0 flex-1 truncate">{title}</span>
      {meta && <span className="shrink-0 font-mono text-[10px] text-muted-foreground">{meta}</span>}
    </div>
  );
}
