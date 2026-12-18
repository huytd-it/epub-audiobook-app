#Requires -Version 5.1
<#
Dọn file video local đã upload YouTube thành công để giải phóng ổ đĩa.

Ứng viên phải khớp CẢ HAI điều kiện trong DB:
  - youtube_uploads.status = 'done'
  - videos.upload_status   = 'uploaded' và cùng đường dẫn file

Script mở menu tương tác để chọn xem trước. Có thể xem trạng thái TOÀN BỘ file:
  - SẼ XOÁ: đủ điều kiện xoá
  - GIỮ: chưa uploaded / chưa có YouTube done / đang dùng / file tạm...
  - MẤT FILE: DB còn record nhưng file không còn trên đĩa

Không xoá gì cho đến khi chọn mục "Xoá file" và nhập xác nhận.
Không xoá lịch sử upload YouTube hay sửa metadata trong DB.

Ví dụ:
  powershell -ExecutionPolicy Bypass -File scripts\cleanup_uploaded_videos.ps1
  powershell -ExecutionPolicy Bypass -File scripts\cleanup_uploaded_videos.ps1 -Action overview
  powershell -ExecutionPolicy Bypass -File scripts\cleanup_uploaded_videos.ps1 -Action status
  powershell -ExecutionPolicy Bypass -File scripts\cleanup_uploaded_videos.ps1 -Action status -StatusFilter delete -BookId 47
#>
param(
    [ValidateSet("menu", "overview", "list", "status", "delete")]
    [string]$Action = "menu",
    [ValidateSet("all", "delete", "keep", "missing")]
    [string]$StatusFilter = "all",
    [int]$BookId = 0
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot

try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch {
}

function Find-Python {
    $venvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
        return $venvPython
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $cmd = Get-Command py -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "Không tìm thấy Python (.venv\Scripts\python.exe hoặc python trong PATH)."
}

$PythonExe = Find-Python
$PythonQuery = @'
import json
import os
import sqlite3
import sys
from pathlib import Path

project_root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(project_root))

from app import db
from app.config import settings

ACTIVE_JOB_STATUSES = ("pending", "running", "cancelling")


def path_key(value):
    try:
        resolved = Path(value).expanduser().resolve(strict=False)
    except OSError:
        resolved = Path(os.path.abspath(str(value)))
    return os.path.normcase(str(resolved))


def resolve(value):
    try:
        return Path(value).expanduser().resolve(strict=False)
    except OSError:
        return Path(os.path.abspath(str(value)))


def under_books_root(path, books_root):
    try:
        rel = path.relative_to(books_root)
    except ValueError:
        return False
    return bool(rel.parts)


def active_job_blobs(conn):
    placeholders = ",".join("?" for _ in ACTIVE_JOB_STATUSES)
    try:
        rows = conn.execute(
            f"SELECT payload_json, result_json FROM job WHERE status IN ({placeholders})",
            ACTIVE_JOB_STATUSES,
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    blobs = []
    for row in rows:
        for value in (row["payload_json"], row["result_json"]):
            if value:
                blobs.append(str(value).casefold())
    return blobs


def referenced_by_active_job(path, blobs):
    if not blobs:
        return False
    path_text = str(path)
    escaped = json.dumps(path_text)[1:-1]
    alternatives = {
        path_text.casefold(),
        path_text.replace("\\", "/").casefold(),
        escaped.casefold(),
        escaped.replace("\\\\", "/").casefold(),
    }
    return any(alt and alt in blob for blob in blobs for alt in alternatives)


def join_ids(rows, value_field):
    parts = []
    for row in sorted(rows, key=lambda r: int(r["id"])):
        parts.append(f"{int(row['id'])}:{row[value_field]}")
    return parts


def main():
    root = Path(settings.data_root).expanduser().resolve(strict=False)
    books_root = (root / "books").resolve(strict=False)
    conn = db.connect(settings.db_path)
    try:
        upload_rows_by_key = {}
        for row in conn.execute(
            "SELECT id, video_path, youtube_video_id, status FROM youtube_uploads"
            " WHERE video_path IS NOT NULL AND TRIM(video_path) != ''"
        ):
            upload_rows_by_key.setdefault(path_key(row["video_path"]), []).append(row)

        video_rows_by_key = {}
        for row in conn.execute(
            "SELECT id, file_path, upload_status, book_id FROM videos"
            " WHERE file_path IS NOT NULL AND TRIM(file_path) != ''"
        ):
            video_rows_by_key.setdefault(path_key(row["file_path"]), []).append(row)

        refs = {
            "active_upload_keys": set(),
            "not_uploaded_video_keys": set(),
            "final_video_keys": set(),
            "unfinished_pipeline_keys": set(),
        }
        for row in conn.execute(
            "SELECT video_path FROM youtube_uploads"
            " WHERE status != 'done' AND video_path IS NOT NULL AND TRIM(video_path) != ''"
        ):
            refs["active_upload_keys"].add(path_key(row["video_path"]))
        for row in conn.execute(
            "SELECT file_path FROM videos"
            " WHERE upload_status != 'uploaded' AND file_path IS NOT NULL AND TRIM(file_path) != ''"
        ):
            refs["not_uploaded_video_keys"].add(path_key(row["file_path"]))
        for row in conn.execute(
            "SELECT final_video_path FROM book"
            " WHERE final_video_path IS NOT NULL AND TRIM(final_video_path) != ''"
        ):
            refs["final_video_keys"].add(path_key(row["final_video_path"]))
        try:
            for row in conn.execute(
                "SELECT video_path FROM patch_pipeline"
                " WHERE upload_status != 'done' AND video_path IS NOT NULL AND TRIM(video_path) != ''"
            ):
                refs["unfinished_pipeline_keys"].add(path_key(row["video_path"]))
        except sqlite3.OperationalError:
            pass

        blobs = active_job_blobs(conn)

        disk_by_key = {}
        for sub in ("videos", "patch_videos"):
            for directory in books_root.glob(f"*/{sub}"):
                if not directory.is_dir():
                    continue
                for found in directory.rglob("*"):
                    if found.is_file():
                        disk_by_key[path_key(found)] = found

        all_keys = set(disk_by_key) | set(video_rows_by_key) | set(upload_rows_by_key)
        all_files = []
        candidates = []
        skipped = {}

        for key in all_keys:
            video_rows = video_rows_by_key.get(key, [])
            upload_rows = upload_rows_by_key.get(key, [])
            if key in disk_by_key:
                path = resolve(disk_by_key[key])
            elif video_rows:
                path = resolve(video_rows[0]["file_path"])
            else:
                path = resolve(upload_rows[0]["video_path"])

            exists = path.is_file()
            size = 0
            if exists:
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0

            try:
                rel = path.relative_to(root)
                relative = str(rel)
                rel_parts = rel.parts
            except ValueError:
                relative = str(path)
                rel_parts = ()

            book_id = None
            if len(rel_parts) >= 2 and rel_parts[0] == "books" and rel_parts[1].isdigit():
                book_id = int(rel_parts[1])
            if book_id is None:
                for row in video_rows:
                    if row["book_id"] is not None:
                        book_id = int(row["book_id"])
                        break

            done_uploads = [r for r in upload_rows if r["status"] == "done"]
            uploaded_videos = [r for r in video_rows if r["upload_status"] == "uploaded"]

            if not under_books_root(path, books_root):
                status = "keep" if exists else "missing"
                reason = "ngoài data_root/books"
            elif not exists:
                status = "missing"
                if done_uploads and uploaded_videos:
                    reason = "file không còn trên đĩa"
                elif video_rows or upload_rows:
                    reason = "DB còn record nhưng file không còn trên đĩa"
                else:
                    reason = "file không còn trên đĩa"
            elif path.is_symlink():
                status = "keep"
                reason = "symlink"
            elif key in refs["active_upload_keys"]:
                status = "keep"
                reason = "còn upload chưa done cùng đường dẫn"
            elif key in refs["not_uploaded_video_keys"]:
                status = "keep"
                other_statuses = sorted({str(r["upload_status"]) for r in video_rows if r["upload_status"] != "uploaded"})
                reason = "video chưa uploaded"
                if other_statuses:
                    reason += " (" + ",".join(other_statuses) + ")"
            elif key in refs["final_video_keys"]:
                status = "keep"
                reason = "là final_video_path của sách"
            elif key in refs["unfinished_pipeline_keys"]:
                status = "keep"
                reason = "patch_pipeline chưa upload xong"
            elif referenced_by_active_job(path, blobs):
                status = "keep"
                reason = "đang được job còn sống tham chiếu"
            elif done_uploads and uploaded_videos:
                if size <= 0:
                    status = "keep"
                    reason = "không đọc được file"
                else:
                    status = "delete"
                    reason = "đủ điều kiện: YouTube done + video uploaded"
            elif done_uploads and not uploaded_videos:
                status = "keep"
                reason = "có YouTube done nhưng không có bản ghi video uploaded"
            elif uploaded_videos and not done_uploads:
                upload_statuses = sorted({str(r["status"]) for r in upload_rows})
                reason = "video uploaded nhưng YouTube chưa done"
                if upload_statuses:
                    reason += " (" + ",".join(upload_statuses) + ")"
                status = "keep"
            elif video_rows and upload_rows:
                status = "keep"
                reason = "chưa đủ điều kiện xoá"
            elif video_rows:
                video_statuses = sorted({str(r["upload_status"]) for r in video_rows})
                status = "keep"
                reason = "video chưa upload YouTube (" + ",".join(video_statuses) + ")"
            elif upload_rows:
                upload_statuses = sorted({str(r["status"]) for r in upload_rows})
                status = "keep"
                reason = "có upload YouTube nhưng không có video (" + ",".join(upload_statuses) + ")"
            else:
                status = "keep"
                reason = "chưa có trong DB (file lạ/tạm render)"

            if done_uploads and uploaded_videos and status != "delete":
                skipped[reason] = skipped.get(reason, 0) + 1

            item = {
                "path": str(path),
                "relative": relative,
                "size": int(size),
                "book_id": book_id,
                "status": status,
                "reason": reason,
                "exists": bool(exists),
                "video_statuses": join_ids(video_rows, "upload_status"),
                "youtube_statuses": join_ids(upload_rows, "status"),
                "youtube_ids": sorted({str(r["youtube_video_id"]) for r in done_uploads if r["youtube_video_id"]}),
                "upload_ids": sorted(int(r["id"]) for r in done_uploads),
                "video_ids": sorted(int(r["id"]) for r in uploaded_videos),
            }
            all_files.append(item)
            if status == "delete":
                candidates.append(item)

        all_files.sort(key=lambda item: (item["relative"].casefold(), Path(item["path"]).name.casefold()))
        candidates.sort(key=lambda item: (item["relative"].casefold(), Path(item["path"]).name.casefold()))
        print(json.dumps({
            "data_root": str(root),
            "books_root": str(books_root),
            "candidates": candidates,
            "all_files": all_files,
            "skipped": skipped,
        }, ensure_ascii=False))
    finally:
        conn.close()


main()
'@

function Get-CleanupData {
    $env:PYTHONIOENCODING = "utf-8"
    $output = $PythonQuery | & $PythonExe - $ProjectRoot
    if ($LASTEXITCODE -ne 0) {
        throw "Không đọc được dữ liệu từ DB (python exit code $LASTEXITCODE)."
    }
    $text = ($output | Out-String).Trim()
    if (-not $text) {
        throw "Python không trả về dữ liệu."
    }
    return ($text | ConvertFrom-Json)
}

function Format-Size([long]$Bytes) {
    $value = [double]$Bytes
    $units = @("B", "KB", "MB", "GB", "TB")
    foreach ($unit in $units) {
        if ($value -lt 1024 -or $unit -eq "TB") {
            if ($unit -eq "B") { return ("{0} B" -f [int]$value) }
            return ("{0:N1} {1}" -f $value, $unit)
        }
        $value = $value / 1024
    }
}

function Get-StatusLabel([string]$Status) {
    switch ($Status) {
        "delete" { return "SẼ XOÁ" }
        "keep" { return "GIỮ" }
        "missing" { return "MẤT FILE" }
        default { return $Status.ToUpperInvariant() }
    }
}

function Get-StatusColor([string]$Status) {
    switch ($Status) {
        "delete" { return "Yellow" }
        "missing" { return "DarkYellow" }
        default { return "Gray" }
    }
}

function Get-BookGroups([object[]]$Items) {
    $source = @($Items)
    $groups = @()
    $grouped = $source | Group-Object -Property { if ($null -eq $_.book_id) { "?" } else { [string]$_.book_id } }
    foreach ($g in $grouped) {
        $bytes = 0
        foreach ($item in $g.Group) { $bytes += [long]$item.size }
        $groups += [PSCustomObject]@{
            Key = [string]$g.Name
            BookId = if ($g.Name -match "^\d+$") { [int]$g.Name } else { $null }
            Count = $g.Count
            Bytes = $bytes
        }
    }
    $sorted = $groups | Sort-Object -Property @{ Expression = { if ($null -eq $_.BookId) { [int]::MaxValue } else { [int]$_.BookId } } }
    return @($sorted)
}

function Show-Overview {
    $totalBytes = 0
    foreach ($item in $script:Candidates) { $totalBytes += [long]$item.size }
    $deleteCount = @($script:AllFiles | Where-Object { $_.status -eq "delete" }).Count
    $keepCount = @($script:AllFiles | Where-Object { $_.status -eq "keep" }).Count
    $missingCount = @($script:AllFiles | Where-Object { $_.status -eq "missing" }).Count
    Write-Host ""
    Write-Host "Tổng file đủ điều kiện dọn: $($script:Candidates.Count) file ($(Format-Size $totalBytes))" -ForegroundColor Cyan
    Write-Host "Toàn bộ file theo dõi: $($script:AllFiles.Count) — Sẽ xoá: $deleteCount, Giữ: $keepCount, Mất file: $missingCount"
    Write-Host "DATA_ROOT: $($script:Data.data_root)"
    Write-Host "DB giữ nguyên lịch sử upload và metadata; chỉ xoá file local."
    $skipProps = @($script:Data.skipped.PSObject.Properties)
    if ($skipProps.Count -gt 0) {
        Write-Host ""
        Write-Host "Bỏ qua an toàn (trong nhóm đã upload YouTube):" -ForegroundColor Yellow
        foreach ($prop in $skipProps) {
            Write-Host ("  {0} file — {1}" -f $prop.Value, $prop.Name)
        }
    }
    Write-Host ""
    Write-Host ("{0,4}  {1,-8}  {2,8}  {3,12}" -f "STT", "Sách", "Số file", "Dung lượng")
    Write-Host ("{0,4}  {1,-8}  {2,8}  {3,12}" -f "---", "-----", "-------", "---------")
    $index = 0
    foreach ($book in (Get-BookGroups -Items $script:Candidates)) {
        $index++
        $label = if ($null -ne $book.BookId) { "#$($book.BookId)" } else { "#?" }
        Write-Host ("{0,4}  {1,-8}  {2,8}  {3,12}" -f $index, $label, $book.Count, (Format-Size $book.Bytes))
    }
}

function Select-BookScope([object[]]$Items) {
    $source = @($Items)
    $books = @(Get-BookGroups -Items $source)
    if ($books.Count -eq 0) {
        Write-Host "Không có file nào để chọn." -ForegroundColor Yellow
        return $null
    }
    Write-Host ""
    Write-Host "Chọn phạm vi:"
    Write-Host "  0 = Tất cả ($($source.Count) file)"
    for ($i = 0; $i -lt $books.Count; $i++) {
        $label = if ($null -ne $books[$i].BookId) { "#$($books[$i].BookId)" } else { "#?" }
        Write-Host ("  {0} = Sách {1} ({2} file, {3})" -f ($i + 1), $label, $books[$i].Count, (Format-Size $books[$i].Bytes))
    }
    $raw = Read-Host "Nhập số lựa chọn (Enter để huỷ)"
    if ([string]::IsNullOrWhiteSpace($raw)) { return $null }
    $number = 0
    if (-not [int]::TryParse($raw.Trim(), [ref]$number)) {
        Write-Host "Lựa chọn không hợp lệ." -ForegroundColor Red
        return $null
    }
    if ($number -eq 0) {
        return [PSCustomObject]@{ Label = "tất cả"; BookFilter = $null; Items = $source }
    }
    if ($number -lt 1 -or $number -gt $books.Count) {
        Write-Host "Lựa chọn không hợp lệ." -ForegroundColor Red
        return $null
    }
    $book = $books[$number - 1]
    $targetKey = $book.Key
    $selected = @($source | Where-Object {
        $itemKey = if ($null -eq $_.book_id) { "?" } else { [string]$_.book_id }
        $itemKey -eq $targetKey
    })
    $label = if ($null -ne $book.BookId) { "sách #$($book.BookId)" } else { "sách #?" }
    return [PSCustomObject]@{ Label = $label; BookFilter = $targetKey; Items = $selected }
}

function Select-StatusFilter {
    Write-Host ""
    Write-Host "Lọc trạng thái file:"
    Write-Host "  0 = Tất cả trạng thái"
    Write-Host "  1 = SẼ XOÁ (đủ điều kiện xoá)"
    Write-Host "  2 = GIỮ (không xoá)"
    Write-Host "  3 = MẤT FILE (DB còn record, file không có trên đĩa)"
    $raw = Read-Host "Nhập số lựa chọn (Enter để huỷ)"
    if ([string]::IsNullOrWhiteSpace($raw)) { return $null }
    switch ($raw.Trim()) {
        "0" { return "all" }
        "1" { return "delete" }
        "2" { return "keep" }
        "3" { return "missing" }
        default {
            Write-Host "Lựa chọn không hợp lệ." -ForegroundColor Red
            return $null
        }
    }
}

function Show-Files([int]$FilterBookId) {
    $items = $script:Candidates
    if ($FilterBookId -gt 0) {
        $items = @($script:Candidates | Where-Object {
            ($null -ne $_.book_id) -and ([int]$_.book_id -eq $FilterBookId)
        })
    }
    $items = @($items)
    if ($items.Count -eq 0) {
        Write-Host "Không có file trong phạm vi đã chọn." -ForegroundColor Yellow
        return
    }
    $bytes = 0
    foreach ($item in $items) { $bytes += [long]$item.size }
    Write-Host ""
    Write-Host "Danh sách $($items.Count) file sẽ xoá ($(Format-Size $bytes)):" -ForegroundColor Cyan
    $index = 0
    foreach ($item in $items) {
        $index++
        $uploads = ($item.upload_ids | Select-Object -First 3) -join ","
        if (@($item.upload_ids).Count -gt 3) { $uploads += "..." }
        $yt = ""
        if ($item.youtube_ids -and @($item.youtube_ids).Count -gt 0) {
            $yt = " | YouTube: " + (@($item.youtube_ids) -join ", ")
        }
        Write-Host ("[{0}/{1}] {2}  ({3})  upload #{4}{5}" -f $index, $items.Count, $item.relative, (Format-Size $item.size), $uploads, $yt)
    }
}

function Show-StatusRows([object[]]$Items, [string]$Title) {
    $source = @($Items)
    $bytes = 0
    foreach ($item in $source) {
        if ($item.status -ne "missing") { $bytes += [long]$item.size }
    }
    Write-Host ""
    Write-Host "===== TRẠNG THÁI FILE: $Title =====" -ForegroundColor Cyan
    Write-Host "Số dòng: $($source.Count) — dung lượng file còn trên đĩa: $(Format-Size $bytes)"
    if ($source.Count -eq 0) {
        Write-Host "Không có file trong phạm vi/lọc đã chọn." -ForegroundColor Yellow
        return
    }
    $index = 0
    foreach ($item in $source) {
        $index++
        $statusLabel = Get-StatusLabel -Status $item.status
        $color = Get-StatusColor -Status $item.status
        $sizeText = if ($item.status -eq "missing") { "—" } else { Format-Size $item.size }
        $videoText = ""
        if ($item.video_statuses -and @($item.video_statuses).Count -gt 0) {
            $videoText = "video:" + (@($item.video_statuses) -join ",")
        }
        $ytText = ""
        if ($item.youtube_statuses -and @($item.youtube_statuses).Count -gt 0) {
            $ytText = "yt:" + (@($item.youtube_statuses) -join ",")
        }
        $ytIdText = ""
        if ($item.youtube_ids -and @($item.youtube_ids).Count -gt 0) {
            $ytIdText = "YouTube:" + (@($item.youtube_ids) -join ",")
        }
        Write-Host ("[{0}/{1}] [{2}] {3}  ({4})  {5}  {6}  {7}  {8}" -f $index, $source.Count, $statusLabel, $item.relative, $sizeText, $videoText, $ytText, $ytIdText, $item.reason) -ForegroundColor $color
    }
}

function Get-StatusItems([string]$Filter) {
    $all = @($script:AllFiles)
    switch ($Filter) {
        "delete" { return @($all | Where-Object { $_.status -eq "delete" }) }
        "keep" { return @($all | Where-Object { $_.status -eq "keep" }) }
        "missing" { return @($all | Where-Object { $_.status -eq "missing" }) }
        default { return $all }
    }
}

function Get-StatusFilterLabel([string]$Filter) {
    switch ($Filter) {
        "delete" { return "SẼ XOÁ" }
        "keep" { return "GIỮ" }
        "missing" { return "MẤT FILE" }
        default { return "Tất cả trạng thái" }
    }
}

function Invoke-Delete {
    $scope = Select-BookScope -Items $script:Candidates
    if ($null -eq $scope) { return }
    $items = @($scope.Items)
    if ($items.Count -eq 0) {
        Write-Host "Không có file để xoá." -ForegroundColor Yellow
        return
    }
    $bytes = 0
    foreach ($item in $items) { $bytes += [long]$item.size }
    Write-Host ""
    Write-Host "Sắp xoá $($items.Count) file trong $($scope.Label) ($(Format-Size $bytes))." -ForegroundColor Yellow
    Write-Host "Lịch sử upload YouTube và metadata DB sẽ được giữ nguyên." -ForegroundColor Yellow
    $confirm = Read-Host "Gõ chính xác XOA để xác nhận xoá (Enter để huỷ)"
    if ($confirm -ne "XOA") {
        Write-Host "Đã huỷ, không xoá file nào."
        return
    }

    $booksRoot = [System.IO.Path]::GetFullPath([string]$script:Data.books_root).TrimEnd('\', '/')
    $sep = [System.IO.Path]::DirectorySeparatorChar
    $deleted = 0
    $freed = [long]0
    $failed = 0
    $index = 0
    foreach ($item in $items) {
        $index++
        $fullPath = [System.IO.Path]::GetFullPath([string]$item.path)
        if (-not $fullPath.StartsWith($booksRoot + $sep, [System.StringComparison]::OrdinalIgnoreCase)) {
            $failed++
            Write-Host "[LỖI] Từ chối xoá ngoài data_root/books: $fullPath" -ForegroundColor Red
            continue
        }
        try {
            if (Test-Path -LiteralPath $fullPath -PathType Leaf) {
                Remove-Item -LiteralPath $fullPath -Force -ErrorAction Stop
                $deleted++
                $freed += [long]$item.size
                if (($deleted % 25 -eq 0) -or ($deleted -eq $items.Count)) {
                    Write-Host ("[xoá] {0}/{1} — đã xoá {2} file, giải phóng {3}" -f $index, $items.Count, $deleted, (Format-Size $freed))
                }
            }
        } catch {
            $failed++
            Write-Host "[LỖI] Không xoá được $($fullPath): $($_.Exception.Message)" -ForegroundColor Red
        }
    }
    Write-Host ""
    Write-Host ("[xong] Đã xoá {0}/{1} file, giải phóng {2}" -f $deleted, $items.Count, (Format-Size $freed)) -ForegroundColor Green
    if ($failed -gt 0) {
        Write-Host "Có $failed file lỗi/không xoá được." -ForegroundColor Yellow
    }
    Write-Host "Lịch sử upload YouTube và metadata DB được giữ nguyên."
}

$script:Data = Get-CleanupData
$script:Candidates = @($script:Data.candidates)
$script:AllFiles = @($script:Data.all_files)

if ($Action -eq "overview") {
    Show-Overview
    exit 0
}
if ($Action -eq "list") {
    Show-Files -FilterBookId $BookId
    exit 0
}
if ($Action -eq "status") {
    $items = @(Get-StatusItems -Filter $StatusFilter)
    if ($BookId -gt 0) {
        $items = @($items | Where-Object { ($null -ne $_.book_id) -and ([int]$_.book_id -eq $BookId) })
    }
    $label = Get-StatusFilterLabel -Filter $StatusFilter
    if ($BookId -gt 0) { $label = "$label · sách #$BookId" }
    Show-StatusRows -Items $items -Title $label
    exit 0
}
if ($Action -eq "delete") {
    Invoke-Delete
    exit 0
}

while ($true) {
    $totalBytes = 0
    foreach ($item in $script:Candidates) { $totalBytes += [long]$item.size }
    Write-Host ""
    Write-Host "===== DỌN VIDEO ĐÃ UPLOAD YOUTUBE =====" -ForegroundColor Cyan
    Write-Host "Hiện có $($script:Candidates.Count) file sẽ xoá ($(Format-Size $totalBytes)) — chưa xoá gì."
    Write-Host "Toàn bộ file theo dõi: $($script:AllFiles.Count) (Sẽ xoá / Giữ / Mất file)"
    Write-Host "  1. Xem tổng quan theo sách"
    Write-Host "  2. Xem trạng thái toàn bộ file (chọn trạng thái + sách)"
    Write-Host "  3. Chọn sách để xem danh sách file sẽ xoá"
    Write-Host "  4. Xoá file đã upload (có xác nhận)"
    Write-Host "  5. Thoát"
    $choice = Read-Host "Chọn (1-5)"
    if ($null -eq $choice) { $choice = "" } else { $choice = $choice.Trim() }
    switch ($choice) {
        "1" { Show-Overview }
        "2" {
            $filter = Select-StatusFilter
            if ($null -ne $filter) {
                $items = @(Get-StatusItems -Filter $filter)
                if ($items.Count -eq 0) {
                    Write-Host "Không có file nào thuộc trạng thái này." -ForegroundColor Yellow
                } else {
                    $scope = Select-BookScope -Items $items
                    if ($null -ne $scope) {
                        $title = "$(Get-StatusFilterLabel -Filter $filter) · $($scope.Label)"
                        Show-StatusRows -Items $scope.Items -Title $title
                    }
                }
            }
        }
        "3" {
            $scope = Select-BookScope -Items $script:Candidates
            if ($null -ne $scope) {
                $items = @($scope.Items)
                if ($items.Count -eq 0) {
                    Write-Host "Không có file trong phạm vi đã chọn." -ForegroundColor Yellow
                } else {
                    Show-Files -FilterBookId 0 | Out-Null
                    $bytes = 0
                    foreach ($item in $items) { $bytes += [long]$item.size }
                    Write-Host ""
                    Write-Host "Danh sách $($items.Count) file sẽ xoá trong $($scope.Label) ($(Format-Size $bytes)):" -ForegroundColor Cyan
                    $index = 0
                    foreach ($item in $items) {
                        $index++
                        $uploads = ($item.upload_ids | Select-Object -First 3) -join ","
                        if (@($item.upload_ids).Count -gt 3) { $uploads += "..." }
                        $yt = ""
                        if ($item.youtube_ids -and @($item.youtube_ids).Count -gt 0) {
                            $yt = " | YouTube: " + (@($item.youtube_ids) -join ", ")
                        }
                        Write-Host ("[{0}/{1}] {2}  ({3})  upload #{4}{5}" -f $index, $items.Count, $item.relative, (Format-Size $item.size), $uploads, $yt)
                    }
                }
            }
        }
        "4" {
            Invoke-Delete
            $script:Data = Get-CleanupData
            $script:Candidates = @($script:Data.candidates)
            $script:AllFiles = @($script:Data.all_files)
        }
        "5" { exit 0 }
        default { Write-Host "Lựa chọn không hợp lệ." -ForegroundColor Red }
    }
}
