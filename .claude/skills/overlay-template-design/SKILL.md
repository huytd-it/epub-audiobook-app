---
name: overlay-template-design
description: Thiết kế mẫu lớp chữ (overlay) mới cho thumbnail từng tập và bìa podcast của Xưởng Sách Nói, vẽ thử, soát lỗi rồi lưu vào thư viện ở trang /overlay-templates. Dùng khi người dùng muốn tạo mẫu thumbnail mới, thêm mẫu theo thể loại truyện hay theo ảnh tham khảo, sửa hoặc làm biến thể của một mẫu có sẵn. Không dùng để tạo ảnh nền hay chỉnh thumbnail riêng một sách.
---

# Thiết kế mẫu lớp chữ thumbnail

Một mẫu là các lớp chữ đặt lên ảnh nền bất kỳ. Cùng một mẫu sẽ chạy trên ảnh sáng lẫn ảnh tối, tên sách 2 từ lẫn 12 từ, và phần lớn người xem chỉ thấy nó rộng cỡ 168px. Mẫu tốt là mẫu vẫn đọc được ở cả ba trường hợp đó.

Chạy mọi lệnh từ thư mục gốc dự án:

```
.venv/Scripts/python.exe scripts/overlay_template.py <lệnh>
```

| Lệnh | Việc |
|---|---|
| `gallery -o out.jpg` | ảnh tổng hợp mọi mẫu đang có, kèm id và tên |
| `list` | id, tên, mẫu gốc hay tự tạo, mô tả |
| `fonts` | font dùng được, đủ dấu tiếng Việt |
| `show 5` | JSON của mẫu 5, để làm biến thể |
| `check mau.json` | soát lỗi và vẽ thử ra `mau.jpg` cạnh file JSON |
| `save mau.json` | thêm mẫu mới; `--id 5` ghi đè mẫu 5 |

## Quy trình

1. **Xem cái đã có.** Chạy `gallery` rồi mở ảnh. Mẫu mới phải khác các mẫu cũ ở bố cục hoặc font, không chỉ đổi màu.
2. **Chọn một ý.** Viết một câu mô tả không khí của mẫu (sẽ là `tone`), rồi chọn 2–3 màu, một font có cá tính cho tựa đề, một font dễ đọc cho nhãn. Có ảnh tham khảo thì lấy màu, độ đậm và vị trí chữ từ ảnh đó.
3. **Viết JSON** trong thư mục tạm, mỗi mẫu một file.
4. **Chạy `check` và mở ảnh.** Sửa hết dòng `LỖI`. Dòng `CẢNH BÁO` thì sửa, hoặc nêu lý do giữ lại. Lệnh chỉ đo được chồng lớp, tràn khung, tương phản, cỡ chữ; còn đẹp hay không phải nhìn ảnh:
   - hàng 1–2: tên ngắn và tên dài trên ảnh sáng, trung bình, tối
   - hàng 3: bìa podcast
   - hàng cuối: cỡ nhỏ trên YouTube, tựa đề và số tập phải còn đọc được

   Sau đó đặt cạnh mẫu giống nhất trong `gallery`. Trùng cả font tựa đề lẫn vị trí các lớp thì đổi một trong hai rồi `check` lại.
5. **`save`**, rồi báo tên, id và đưa ảnh thử cho người dùng xem.

`save` ghi thẳng vào thư viện thật. Chỉ dùng `--id` khi người dùng muốn sửa đúng mẫu đó; muốn thử hướng khác thì lưu thành mẫu mới. Xóa mẫu để người dùng tự làm trên trang.

## File mẫu

```json
{
  "name": "Mực Tàu",
  "tone": "Chữ trắng trên dải mực đen, cho truyện võ hiệp",
  "layers": [
    {"text": "Tập {episode}", "position": "top", "alignment": "left", "margin": 54,
     "font_path": "BeVietnamPro-Black.ttf", "font_size": 66, "text_transform": "uppercase", "text_color": "#FFFFFF",
     "box": {"color": "#111111", "opacity": 94, "padding_x": 34, "padding_y": 12, "radius": 0}},
    {"text": "{book_title}", "position": "bottom", "alignment": "left", "margin": 54, "offset_y": -88, "max_width": 78,
     "font_path": "Merriweather-Black.ttf", "font_size": 118, "text_color": "#FFFFFF",
     "stroke_width": 10, "stroke_color": "#111111"},
    {"text": "Chương {chapter}", "position": "bottom", "alignment": "left", "margin": 54,
     "font_path": "BeVietnamPro-Bold.ttf", "font_size": 58, "text_color": "#FFD9A0",
     "stroke_width": 8, "stroke_color": "#111111"}
  ],
  "podcast_layers": null
}
```

Số đo tính theo khung 1920×1080. Trường nào bỏ trống thì lấy mặc định; sai tên trường, sai màu, vượt khoảng đều bị báo lỗi.

| Trường | Giá trị |
|---|---|
| `text` | chữ và `{episode}` `{book_title}` `{chapter}` `{chapter_start}` `{chapter_end}` `{patch_name}` |
| `position` / `alignment` | `top` `center` `bottom` / `left` `center` `right` |
| `margin`, `offset_x`, `offset_y` | cách mép 0–200; dịch thêm, `offset_y` âm là lên |
| `font_path`, `font_size` | tên file trong `fonts`; 12–200 |
| `text_transform` | `none` `uppercase` `lowercase` `titlecase` |
| `max_width` | % chiều rộng khung trước khi xuống dòng, 20–100 |
| `line_spacing` | 0–100, mặc định 8 |
| `stroke_width`, `stroke_color` | viền chữ 0–20 |
| `shadow` | `{color, offset}`, offset 0–20 |
| `glow` | `{blur, color, color2}`, blur 0–80 |
| `box` | `{color, opacity, padding_x, padding_y, radius}`; thêm `border {width, color}`, `inner {width, color, gap}`, `gradient {stops: [2–5 màu]}` (chuyển ngang) |
| `vertical`, `max_height` | chữ xoay 90° đọc từ trên xuống; % chiều cao tối đa |

Lớp sau vẽ đè lên lớp trước. Khối `bottom` mọc lên trên khi tên sách xuống dòng, khối `top` mọc xuống dưới.

`podcast_layers: null` là để app tự suy bìa podcast: nhãn "Sách nói" theo kiểu lớp có `{episode}`, rồi tên sách thu nhỏ còn 84%, cùng vị trí. Chỉ viết riêng khi bản tự suy không đẹp, và khi đó không dùng số tập hay số chương.

## Nguyên tắc

- Đủ ba vai: tập, tựa đề, chương. Tựa đề lớn nhất (100–165), số tập rõ thứ hai (60–74), chương nhỏ nhất (54–62).
- Chữ luôn có chỗ dựa: khung nền đặc từ 90%, hoặc viền 8–14px màu tối. Bóng mờ không đủ trên ảnh sáng.
- Chừa góc dưới phải, YouTube đè thời lượng lên đó. Tựa đề sát đáy, căn trái thì `max_width` tối đa khoảng 78.
- Khối chữ dồn về mép, để trống giữa khung cho nhân vật trong ảnh nền.
- Hai nhãn đi cùng nhau thì cùng `margin`, sát hẳn vào nhau hoặc cách rõ, không lửng lơ.
- Mỗi mẫu một điểm nhấn: khung nền lạ, font lạ, màu lạ hoặc bố cục lạ. Các lớp khác giữ đơn giản.
- Font viết tay, font có chân mảnh cần cỡ lớn hơn và viền dày hơn; không dùng `uppercase` cho font viết tay.

Khoảng cách hay dùng:

- Chương nằm dưới tựa đề: tựa đề `offset_y` −84 đến −92, hai lớp cùng `margin`.
- Chương ghép ngay dưới nhãn tập ở mép trên: `offset_y` 112–117 cho lớp chương.
- Tập ghép ngay trên nhãn chương ở mép dưới: `offset_y` −93 đến −116 cho lớp tập.
- Nhãn đè lên viền khung tựa đề (mẫu Khung Son): tựa đề có `padding_y` lớn, `offset_y` khoảng −46.