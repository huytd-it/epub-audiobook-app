export type Book = {
  id: number;
  title: string;
  status: string;
  priority: number;
  original_filename: string;
  epub_path?: string;
  created_at: string;
  updated_at?: string;
  /** Newest updated_at across the book and its patches (library summary only). */
  last_activity_at?: string;
  /** Descriptive OPF metadata saved at upload — grounds AI generation. */
  author?: string;
  description?: string;
  language?: string;
  publisher?: string;
  subjects?: string;
  cover_image_path?: string | null;
  ai_content_json?: string | null;
  ai_thumbnail_path?: string | null;
  normalize_numbers_enabled?: number;
  normalize_junk_enabled?: number;
  normalize_spellcheck_enabled?: number;
  normalize_dictionary_enabled?: number;
  normalize_transliteration_enabled?: number;
  normalize_abbreviations_enabled?: number;
  normalize_breaks_enabled?: number;
  patches?: { total: number; done: number; active: number; failed: number };
};
export type Patch = { id: number; book_id: number; patch_index: number; chapter_start: number; chapter_end: number; chapter_no_start?: number | null; chapter_no_end?: number | null; name: string; status: string; chunk_count: number; next_chunk_index: number; error_message: string | null; audio_path?: string | null; image_path?: string | null; /** Dấu cấu hình thumbnail, đổi khi ảnh cần tải lại. */ thumbnail_version?: string; tts_model?: string | null; tts_voice_id?: string | null; /** Patch đã có video / đang tổng hợp: không bị gộp hay xóa khi build lại. */ locked?: boolean; lock_reason?: string | null; /** Nội dung chương đã đổi so với bản audio đã tạo. */ content_changed?: boolean; content_change_reason?: string | null; source_stale_at?: string | null; source_stale_reason?: string | null };
/** Một dòng của trang Quản lý Patch (GET /api/ui/patches). */
export type PatchPhase = "queued" | "tts_partial" | "tts_failed" | "not_started" | "publish_failed" | "publish_pending" | "complete";
export type PatchGroup = "unfinished" | "not_started" | "queued" | "complete" | "all";
export type PatchOverviewItem = {
  patch_id: number; book_id: number; book_title: string; patch_index: number; name: string;
  chapter_start: number; chapter_end: number; chapter_no_start: number | null; chapter_no_end: number | null;
  status: string; phase: PatchPhase; has_patch_image: boolean; thumbnail_status: string; thumbnail_version?: string;
  chunk_count: number; next_chunk_index: number;
  error_message: string | null;
  pipeline: { stage: string; video_status: string; upload_status: string } | null;
  youtube_video_id: string | null;
  live_job: { id: number; job_type: string; status: string; progress_current: number; progress_total: number } | null;
  updated_at: string;
};
export type PatchOverview = {
  items: PatchOverviewItem[]; counts: Record<PatchGroup, number>; total: number; page: number;
  per_page: number; total_pages: number; books: Array<{ id: number; title: string }>;
};
export type ContinuePatchesResult = {
  tts_queued: number; enqueued_render: number; enqueued_upload: number; already_live: number;
  skipped: Array<{ patch_id?: number; book_id?: number; reason: string; error?: string | null; count?: number }>;
};
export type Chapter = {
  id: number;
  chapter_index: number;
  title: string;
  char_count: number;
  is_excluded: boolean;
  chapter_no?: number | null;
};
/** Tiến độ/thống kê render video: `detail` khi đang chạy, `result.render` khi đã xong. */
export type RenderDetail = {
  kind?: string;
  resolution?: string;
  fps?: number;
  codec?: string;
  background?: string;
  effects?: string;
  video_sec?: number;
  encoded_sec?: number;
  speed?: number | null;
  encode_fps?: number | null;
  eta_sec?: number | null;
  estimated_sec?: number | null;
  /** false: ETA còn là ước lượng từ lịch sử, ffmpeg chưa báo frame nào. */
  measured?: boolean;
  render_sec?: number;
  active_chunk?: number | null;
  active_chunks?: number;
  total_chunks?: number;
};
export type Job = {
  id: number;
  job_type: string;
  status: string;
  phase: string;
  percent: number;
  book_id: number | null;
  production_name: string | null;
  book_title?: string | null;
  error_message: string | null;
  created_at: string;
  attempt_count?: number;
  max_attempts?: number;
  patch_id?: number | null;
  progress_current?: number;
  progress_total?: number;
  started_at?: string | null;
  finished_at?: string | null;
  /** Số giây đã chạy (job đang chạy) hoặc tổng thời gian chạy (job đã kết thúc). */
  elapsed_sec?: number | null;
  /** Client timestamp used to keep the displayed elapsed clock moving between polls. */
  _clientReceivedAt?: number;
  /** Chi tiết tiến độ trong bộ nhớ của job đang chạy (hiện chỉ job render video). */
  detail?: RenderDetail | null;
  payload?: Record<string, unknown>;
  result?: Record<string, unknown> | null;
};
export type Media = { music: Array<{ id: number; name: string; duration_sec: number | null; description?: string; license?: string }>; photos: Array<{ name: string; size: number; is_video: boolean }>; voices: Array<{ name: string; size: number; description?: string }> };

export type MusicItem = {
  id: number;
  name: string;
  duration_sec: number | null;
  description?: string;
  license?: string;
  /** Không khí để tự chọn làm nhạc nền theo cảnh; "" = không dùng. */
  mood?: string;
};
export type MusicMood = { value: string; label: string };
export type PhotoItem = { name: string; size: number; modified?: number; size_kb?: number; is_video: boolean };
export type VoiceItem = {
  name: string;
  size: number;
  size_kb?: number;
  description?: string;
  /** Gender slug from /voices/taxonomy; "" when unclassified. */
  gender?: string;
  /** Story-genre slugs from /voices/taxonomy. */
  genre?: string[];
};

/** One selectable {slug, label} pair from GET /voices/taxonomy. */
export type VoiceTag = { value: string; label: string };
export type VoiceTaxonomy = { genders: VoiceTag[]; genres: VoiceTag[] };

/** What ffprobe could read about one clip — shared by the voice and music
 *  libraries, which both feed the audio editor. */
export type AudioClipInfo = {
  name?: string;
  size?: number;
  duration_sec?: number | null;
  sample_rate?: number | null;
  channels?: number | null;
  codec?: string | null;
  bit_rate?: number | null;
};

/** GET /voices/{name}/info — clip metadata plus the probe. */
export type VoiceInfo = VoiceItem & AudioClipInfo;

/** GET /music/{id}/info — track metadata plus the probe. */
export type MusicInfo = MusicItem & AudioClipInfo;

/** Body of POST /voices/{name}/process and /music/{id}/process. Omitted fields
 *  mean "leave alone". */
export type AudioClipOps = {
  trim_start?: number;
  trim_end?: number | null;
  highpass?: boolean;
  lowpass?: boolean;
  denoise?: boolean;
  trim_silence?: boolean;
  normalize?: boolean;
  gain_db?: number;
  fade_in?: number;
  fade_out?: number;
  mono?: boolean;
  sample_rate?: number | null;
};

/** Result of either library's /process: the re-probed clip plus Vietnamese
 *  labels for what was applied. */
export type AudioProcessResult = AudioClipInfo & { applied: string[] };

export type EffectItem = {
  id: number;
  marker: string;
  file_path: string;
  description: string;
  /** Cụm từ trong lời kể làm hiệu ứng tự phát, cách nhau dấu phẩy; trống = chỉ theo marker. */
  triggers: string;
  gain_db: number;
  /** Lý do file không dùng được; trống = ổn. */
  problem: string;
};

export type YouTubeUploadItem = {
  id: number;
  video_path: string;
  title: string;
  description: string;
  tags: string[];
  privacy_status: string;
  playlist_id?: string;
  not_for_kids: boolean;
  ai_labels_enabled: boolean;
  /** Khai báo "Sử dụng AI" / containsSyntheticMedia - tách hẳn khỏi ai_labels (tag SEO). */
  altered_content: boolean;
  status: string;
  /** Phần trăm byte đã đẩy lên YouTube, do app/youtube.py ghi lại sau mỗi khối. */
  upload_progress?: number;
  youtube_video_id?: string;
  error_message?: string;
  created_at: string;
};

/** Query params accepted by GET /youtube/uploads; all optional, "" = no filter. */
export type YouTubeUploadFilters = {
  search?: string;
  status?: string;
  privacy_status?: string;
  /** "yes" | "no" | "" */
  has_playlist?: string;
  /** "1" | "0" | "" */
  not_for_kids?: string;
  /** "1" | "0" | "" */
  ai_labels_enabled?: string;
  /** "1" | "0" | "" */
  altered_content?: string;
  date_from?: string;
  date_to?: string;
  sort?: string;
  order?: "asc" | "desc";
};

/** One row of the editable upload sheet from GET /youtube/uploads/export. */
export type YouTubeUploadRecord = {
  id: number | string;
  title: string;
  description: string;
  tags: string;
  privacy_status: string;
  playlist_id: string;
  video_path: string;
  not_for_kids: string;
  ai_labels_enabled: string;
  altered_content: string;
  status: string;
  youtube_video_id: string;
  created_at: string;
};

/** Per-row verdict of POST /youtube/uploads/import. */
export type YouTubeImportRow = {
  row: number;
  id: number | string | null;
  status: "updated" | "created" | "unchanged" | "skipped" | "error";
  changes: Record<string, unknown>;
  message: string;
  warning: string;
};

export type YouTubeImportSummary = {
  mode: string;
  dry_run: boolean;
  total: number;
  counts: Record<string, number>;
  results: YouTubeImportRow[];
};

export type PlaylistItem = {
  id: string;
  title: string;
  description: string;
  itemCount: number;
  privacy: string;
  thumbnail?: string;
  /** Playlist creation time (YouTube snippet.publishedAt). */
  published_at?: string;
  /** Newest of creation time and the latest cached video in the playlist. */
  updated_at?: string;
};

export type PlaylistItemDetail = {
  playlist_item_id: string;
  playlist_id: string;
  video_id: string;
  title: string;
  description: string;
  thumbnail: string;
  position: number;
  published_at: string;
};

export type ChannelVideo = {
  video_id: string;
  title: string;
  thumbnail: string;
  published_at: string;
};

/** One row of the local channel-videos cache (GET /youtube/api/channel/videos/cached). */
export type CachedChannelVideo = {
  video_id: string;
  title: string;
  description: string;
  tags: string[];
  privacy_status: string;
  category_id?: string | null;
  thumbnail?: string | null;
  duration_sec?: number | null;
  view_count?: number | null;
  published_at?: string | null;
  /** Every playlist id this video currently belongs to. */
  playlist_ids: string[];
  synced_at: string;
};

export type CachedChannelVideosResponse = {
  items: CachedChannelVideo[];
  total: number;
  page: number;
  page_size: number;
  synced_at: string | null;
};

export type ChannelVideosSyncStatus = { count: number; synced_at: string | null };

/** Filters accepted by GET /youtube/api/channel/videos/cached; "" = no filter. */
export type ChannelVideoFilters = {
  search?: string;
  privacy_status?: string;
  /** "yes" | "no" | "" */
  has_playlist?: string;
  playlist_id?: string;
  date_from?: string;
  date_to?: string;
  sort?: "title" | "published_at" | "view_count" | "duration_sec";
  order?: "asc" | "desc";
};

/** requested/succeeded/skipped/failed batch result shared by every bulk playlist/video route. */
export type BatchResult = {
  requested: number;
  succeeded: number;
  skipped: number;
  failed: number;
  items: Array<{ key: string; status: "succeeded" | "skipped" | "failed"; message: string }>;
  partial?: boolean;
};

export type DriveTarget = {
  id: number;
  name: string;
  account_email: string;
  folder_path: string;
  rclone_remote: string | null;
  created_at: string;
};

export type DriveAccount = {
  id: number;
  account_email: string;
  created_at: string;
};

export type DriveClient = {
  id: number;
  name: string;
  client_id: string;
  client_secret: string;
  created_at: string;
};

export type KaggleAccount = {
  id: number;
  label: string;
  username: string;
  status: "idle" | "busy" | "cooldown" | "disabled";
  cooldown_until: string | null;
  in_use_by_job_id: number | null;
  remaining_quota_hours: number;
  created_at: string;
  updated_at: string;
  /** "server2" = API key nằm trên server 2, đọc lúc chạy. */
  source?: AccountSourceKind;
};

/** Kết quả xử lý từng patch từ inbox / upload kết quả hàng loạt. */
export type UploadResult = {
  patch_id?: number;
  patch_index?: number;
  patch_name?: string;
  filename: string;
  status: "ok" | "error" | "skipped" | string;
  detail?: string;
  audio?: boolean;
  timeline?: string;
  publish_status?: string;
  job_id?: number | null;
  publish_error?: string | null;
};

export type InboxStatus = {
  path: string;
  files: string[];
  count: number;
};

export type InboxProcessResult = {
  ok: boolean;
  installed: number;
  renamed: { from: string; to: string }[];
  results: UploadResult[];
  path: string;
  auto_upload?: boolean;
  publish_ready?: boolean;
  publish_warning?: string | null;
};

export type TtsGenerateResult = {
  queued: number;
  auto_create_video: boolean;
  auto_upload_youtube: boolean;
  retry_count: number;
};

export type PublishResult = {
  metadata: Record<string, unknown>;
  pipeline: Record<string, unknown>;
};

export type PatchExport = {
  id: number;
  patch_id: number;
  drive_folder_id: string;
  drive_folder_link: string;
  status: string;
  exported_chunk_count: number;
  imported_chunk_count: number;
  error_message: string | null;
  created_at: string;
  updated_at: string;
  drive_account_id: number | null;
  account_email: string | null;
  sync_target_id: number | null;
  local_folder_path: string | null;
  sync_target_name: string | null;
  sync_target_email: string | null;
};

/** Kết quả nhập file text sách (POST /text-bundles/import). */
export type TextBundleSummary = {
  status: string;
  mode: "merge" | "new";
  dry_run: boolean;
  /** True khi file tạo sách mới trên máy này; False khi gộp vào sách có sẵn. */
  created: boolean;
  /** Cách tìm ra sách đích: target (chọn tay), book_id, bundle_id, origin, title; rỗng khi tạo mới. */
  matched_by: "" | "target" | "book_id" | "bundle_id" | "origin" | "title";
  identity: {
    bundle_id: string | null;
    source_machine_id: string | null;
    source_book_id: number | null;
    machine_id: string;
    /** id sách trên từng máy: { machine_id: book_id } */
    book_ids: Record<string, number>;
  };
  book_id: number;
  title: string;
  chapters: { created: number; updated: number };
  patches: { created: number; updated: number; skipped: number };
  replace_rules: number;
  /** patch_index của những patch đổi nội dung và đã bị đưa về trạng thái chờ. */
  text_changed: number[];
  warnings: string[];
  book_updated?: boolean;
};

export type VideoItem = {
  id: number;
  filename: string;
  original_name: string;
  file_path: string;
  file_size_bytes: number;
  resolution: string;
  upload_status: string;
  created_at: string;
  title?: string;
  description?: string;
  tags?: string;
  privacy?: string;
  batch_id?: string;
};

/** Một tài khoản mạng xã hội đã kết nối (GET /socials/api/overview). Không bao giờ kèm token. */
export type SocialPlatform = "youtube" | "facebook" | "tiktok";
export type SocialAccount = {
  id: number;
  platform: SocialPlatform;
  label: string;
  external_id: string;
  display_name: string | null;
  /** Outbound proxy ghim cho tài khoản; null = theo policy của mạng. */
  egress_endpoint_id: number | null;
  is_default: boolean;
  status: string;
  last_error: string | null;
  has_refresh_token: boolean;
  token_expiry: string;
  created_at: string;
  updated_at: string;
  /** "server2" = nạp từ kho tài khoản trên server 2 (token đọc lúc chạy, không lưu ở máy này). */
  source?: AccountSourceKind;
};
export type AccountSourceKind = "local" | "server2";
export type AccountSourceConfig = { urls: string[]; username: string; has_password: boolean; configured: boolean };
export type AccountSourceSyncSummary = Record<
  "kaggle" | "youtube",
  { added: number; updated: number; removed: number; files: number; skipped: { file: string; reason: string }[] }
>;
export type SocialsOverview = Record<SocialPlatform, { configured: boolean; accounts: SocialAccount[] }>;

/** Điểm thoát mạng: outbound proxy hoặc Vercel relay. URL đã che mật khẩu, secret không trả về. */
export type EgressEndpoint = {
  id: number;
  kind: "proxy" | "relay";
  label: string;
  url: string;
  has_secret: boolean;
  region: string;
  enabled: boolean;
  fail_count: number;
  cooldown_until: string | null;
  last_used_at: string | null;
  last_error: string | null;
};
export type EgressRule = { mode: "direct" | "proxy" | "relay"; strategy: "round_robin" | "sticky"; endpoint_ids: number[] };
export type EgressState = {
  endpoints: EgressEndpoint[];
  policy: Record<string, EgressRule>;
  scopes: string[];
  /** Scope được phép dùng relay (mạng xã hội thì không: upload vượt giới hạn body). */
  relay_scopes: string[];
  /** Tài khoản đang ghim proxy lệch với định tuyến của luồng (chỉ cảnh báo). */
  pinned_conflicts: EgressPinnedConflict[];
};
export type EgressPinnedConflict = {
  account_id: number;
  platform: SocialPlatform;
  label: string;
  endpoint_id: number;
  endpoint_label: string;
  scope: string;
  reason: string;
};

/**
 * Tài khoản YouTube mà mọi request /youtube/* đang nhắm tới (header X-Social-Account).
 * Chỉ không gian làm việc YouTube trong Socials hub đặt giá trị này và gỡ khi rời đi;
 * null = backend dùng tài khoản mặc định, là hành vi của mọi trang khác.
 */
let youtubeAccountId: number | null = null;
export function setYouTubeAccount(accountId: number | null): void {
  youtubeAccountId = accountId;
}

function withAccount(url: string, init?: RequestInit): RequestInit | undefined {
  if (youtubeAccountId == null || !url.startsWith("/youtube/")) return init;
  const headers = new Headers(init?.headers);
  headers.set("X-Social-Account", String(youtubeAccountId));
  return { ...init, headers };
}

export async function api<T>(url: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, withAccount(url, init));
  } catch (error) {
    if (error instanceof TypeError) {
      throw new Error("Không kết nối được backend. Kiểm tra backend còn chạy rồi thử lại.");
    }
    throw error;
  }
  if (!response.ok) {
    let message = `Lỗi ${response.status}`;
    try {
      const body = await response.json();
      message = body.detail?.message || body.detail || message;
    } catch {}
    throw new Error(message);
  }
  const type = response.headers.get("content-type") || "";
  if ((!init?.method || init.method.toUpperCase() === "GET") && type.includes("text/html")) {
    throw new Error("API trả về trang HTML thay vì dữ liệu. Hãy tải lại giao diện và kiểm tra đường dẫn backend.");
  }
  return (type.includes("json") ? await response.json() : await response.text()) as T;
}

export const post = (url: string, body?: BodyInit) => api(url, { method: "POST", body });
export const del = (url: string, body?: BodyInit) => api(url, { method: "DELETE", body });
export const postJson = <T>(url: string, data: any) =>
  api<T>(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
export const patchJson = <T>(url: string, data: any) =>
  api<T>(url, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
export const put = <T>(url: string, data: any) =>
  api<T>(url, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
export const postForm = <T>(url: string, formData: FormData) =>
  api<T>(url, { method: "POST", body: formData });
