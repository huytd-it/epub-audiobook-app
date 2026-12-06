# Nối với novel-platform (web đọc)

Audiobook không tự crawl/dịch: nó lấy **chương đã xuất bản** từ `novel-platform`
qua `/internal`, rồi đẩy **link video YouTube + mốc giây từng chương** ngược lại
để web đọc hiện nút Nghe và seek đúng chương.

## Cấu hình

Trong `.env` (cùng file với các cấu hình khác):

```ini
PLATFORM_URL=http://172.16.0.10:8000   # core-api trong mạng nội bộ, KHÔNG qua Cloudflare Tunnel
PLATFORM_TOKEN=...                     # một token trong INTERNAL_TOKENS của core-api (>= 32 ký tự)
PLATFORM_TIMEOUT_SECONDS=120
PLATFORM_ENABLED=true
```

`/internal` chỉ nhận request từ IP trong `INTERNAL_ALLOWED_IPS` của core-api và
có token hợp lệ. Đi qua Cloudflare Tunnel (hoặc sai IP) thì server trả 404 trần;
app báo lỗi kèm hướng dẫn thay vì tưởng "sách không tồn tại".

## Nhập / đồng bộ truyện

Trang **Web đọc** (`/platform`):

1. Danh sách lấy từ catalog công khai của Reader (`GET /api/books`) — chỉ sách
   **đã xuất bản** mới nhập được.
2. Bấm **Nhập**: app gọi `/internal/books/{uid}/chapters?with_content=true`,
   tạo sách local và chép chương. Có thể chia patch mặc định ngay (mặc định bật,
   10 chương/patch).
3. Lần sau bấm **Đồng bộ**: chỉ chương đổi nội dung mới bị ghi lại; metadata
   sách cũng được cập nhật.

Liên kết dùng **uid bền vững**, không dùng index:

| Bảng | Cột | Ý nghĩa |
|---|---|---|
| `book` | `platform_uid`, `platform_slug` | `books.id`/`slug` bên web đọc |
| `chapter` | `platform_uid`, `platform_hash` | `chapters.id` + `content_hash` lần đồng bộ gần nhất |
| `patch` | `source_snapshot_json` | `{chapter_index: content_hash}` tại lúc TTS xong |
| `patch` | `source_stale_at`, `source_stale_reason` | "cần TTS lại" khi chương nguồn đã đổi |
| `youtube_uploads` | `platform_status`, `platform_error`, `platform_pushed_at` | kết quả đẩy link video |

Đồng bộ **không bao giờ xoá** chương, patch hay audio local khi bên web đọc bớt
chương.

## Cảnh báo patch cũ

Lúc một patch TTS xong, app chụp hash nội dung của các chương trong patch. Lần
đồng bộ sau, chương nào có hash khác snapshot thì patch đó được đánh dấu **cần
TTS lại** kèm lý do. Patch **không tự render lại** — người dùng quyết định.

## Đẩy link video

Sau khi upload YouTube xong (thumbnail + playlist done), app tự:

- `PUT /internal/videos/youtube/{video_id}` với `book_uid`, `episode`
  (`patch_index + 1`), privacy, và từng chương `{chapter_uid, start_s, end_s,
  source_hash}`. `start_s` lấy từ timeline WAV cộng độ dài intro (nếu video chèn
  intro trước phần đọc) để khớp đúng video trên YouTube.
- `PUT /internal/books/{uid}/playlist` khi đã biết playlist của sách.

Lỗi mạng/platform **không làm hỏng** upload YouTube: kết quả ghi vào
`youtube_uploads.platform_*` và có thể đẩy lại bằng `POST
/api/platform/uploads/{id}/push`.