# Cập nhật IPTV có kiểm soát

`UpdateIPTV.py` cập nhật `IPTV_Master.m3u` và `Vietnam_HBO_Final.m3u` bằng Python 3.12, chỉ dùng thư viện chuẩn. Chạy lệnh tại thư mục gốc của repository. Không cần cài thêm gói bằng `pip`.

## Chạy thử trước khi xuất bản

```bash
python -m unittest discover -s tests -v
python UpdateIPTV.py --config iptv_sources.json --root . --report-dir .iptv-update --check head --workers 12 --timeout 6 --probe-limit 400 --dry-run
```

Chế độ `--dry-run` tải danh mục nguồn, phân tích và lập kế hoạch cập nhật, nhưng không ghi hai playlist. Xem `.iptv-update/summary.md` và `.iptv-update/report.json` để biết số lượng nguồn thành công, kênh được đề xuất thêm/thay thế, mục bị hoãn và lý do chặn.

Sau khi kiểm tra báo cáo, bỏ `--dry-run` để cho phép ghi kết quả đã qua kiểm tra:

```bash
python UpdateIPTV.py --config iptv_sources.json --root . --report-dir .iptv-update --check head --workers 12 --timeout 6 --probe-limit 400
```

Mã thoát `0` có nghĩa là lần chạy an toàn, không có thay đổi hoặc đã hoàn tất chạy thử. Mã `2` có nghĩa là cập nhật bị chặn; kiểm tra báo cáo trước khi chạy lại. Hai báo cáo chỉ chứa số đếm và lý do đã được làm sạch, không chứa URL luồng, token hoặc nội dung khóa/giấy phép DRM.

## Quy tắc giữ và thay kênh

Mọi bản ghi trong hai playlist hiện có đều được giữ lại. Updater không xóa kênh chỉ vì nguồn không truy cập được hoặc một lần kiểm tra không thành công. Các chỉ thị đi kèm bản ghi M3U được đọc cùng bản ghi để tránh làm mất thông tin khi xử lý.

Một luồng cũ chỉ được thay khi đồng thời đáp ứng các điều kiện sau:

1. Luồng cũ trả về HTTP `404` hoặc `410` qua `HEAD`.
2. Tên kênh chuẩn hóa trùng chính xác. Nếu cả hai có `tvg-id`, định danh đó cũng phải trùng. Chuẩn hóa chữ hoa/thường, dấu kết hợp và khoảng trắng; vẫn giữ số kênh, nhãn chất lượng, dấu câu và vùng miền, không ghép theo tên gần giống.
3. Ứng viên trả về HTTP `2xx` qua `HEAD`.

`403`, `405`, timeout, lỗi mạng và mục chưa được kiểm tra đều là **chưa xác định**, không phải bằng chứng để xóa hoặc thay kênh. Nếu chưa tìm được ứng viên đạt điều kiện, bản ghi cũ vẫn được giữ. Khi nhiều nguồn có cùng ứng viên, giá trị `priority` nhỏ hơn được ưu tiên.

Kênh mới chỉ được xét từ nguồn đã bật với `allow_new: true`, phải vượt qua kiểm tra `HEAD` và các giới hạn cấu hình. Updater tránh thêm trùng tên chuẩn hóa đã có trong một trong hai playlist. Kênh mới được thêm vào `Vietnam_HBO_Final.m3u`; danh sách kênh của `IPTV_Master.m3u` được giữ nguyên. Các nguồn cũ trong `M3U_list.txt` chỉ cung cấp ứng viên thay luồng, không tự thêm toàn bộ danh mục vào playlist.

Các bản ghi có chỉ thị bảo vệ được giữ nguyên như dữ liệu mờ, không thăm dò hoặc tự thay. Với header HTTP thường chưa được hỗ trợ (`EXTHTTP`, `EXTHEADERS`, tùy chọn cookie...), updater cũng giữ trạng thái chưa xác định để tránh coi một yêu cầu thiếu header là lỗi kênh. Header `EXTVLCOPT` cho User-Agent, Referer và Origin được áp dụng khi kiểm tra. Không tải lại logo qua mạng; logo và thông tin hiển thị sẵn có được giữ.

`HEAD` chỉ cung cấp tín hiệu HTTP về khả năng truy cập đường dẫn tại thời điểm chạy. `2xx` không xác nhận giải mã hình/tiếng, chất lượng phát, DRM hoặc khả năng phát trên mọi thiết bị. Updater không tải nội dung media từ nhà cung cấp bằng `GET`, không dùng `ffmpeg` và không đăng nhập Xtream. Việc tải tệp danh mục M3U của nguồn là một bước riêng, không phải phát thử luồng.

## Nguồn mặc định và cấu hình

`iptv_sources.json` bật sẵn hai danh mục cộng đồng của iptv-org:

| Danh mục | Phạm vi | Mặc định |
| --- | --- | --- |
| `countries/vn.m3u` | Kênh gắn với Việt Nam | Bật, cho phép xét kênh mới |
| `languages/vie.m3u` | Kênh tiếng Việt | Bật, cho phép xét kênh mới |
| Danh mục tin tức | Nguồn mở rộng tùy chọn | Tắt |
| Free-TV/IPTV | Nguồn mở rộng tùy chọn | Tắt |

Đây là các danh mục do cộng đồng tổng hợp. Khả năng truy cập có thể thay đổi theo thời gian, khu vực và nhà cung cấp; một liên kết được liệt kê không bảo đảm phát được hoặc đã được xác minh quyền phân phối. Các trường `provenance` và `license` ghi lại thông tin xuất xứ trong cấu hình, không xác nhận quyền sử dụng từng luồng.

Các trường ở cấp gốc:

| Trường | Giá trị mặc định | Ý nghĩa |
| --- | --- | --- |
| `version` | `1` | Phiên bản cấu trúc cấu hình |
| `legacy_enabled` | `true` | Đọc thêm danh mục nguồn cũ để tìm luồng thay thế |
| `legacy_file` | `M3U_list.txt` | Tệp nguồn cũ |
| `min_success_ratio` | `0.2` | Tỷ lệ tối thiểu nguồn được tải và phân tích thành công để cho phép xuất bản |
| `max_added_channels` | `200` | Giới hạn số kênh mới được thêm trong một lần chạy |
| `sources` | Mảng nguồn | Các danh mục có cấu hình rõ ràng |

Mỗi mục trong `sources` có `id`, `url`, `enabled`, `priority`, `allow_new`, `provenance` và `license`. Dùng `id` ổn định, URL danh mục M3U và số nguyên `priority`; số nhỏ hơn được ưu tiên. Đặt `enabled: false` để tạm ngừng nguồn, hoặc `allow_new: false` để chỉ dùng nguồn đó tìm ứng viên thay luồng. Khi thêm nguồn, ghi rõ xuất xứ và thông tin giấy phép mà nguồn công bố.

`M3U_list.txt` chấp nhận URL mỗi dòng, bỏ qua dòng trống và dòng chú thích bắt đầu bằng `#`. Có thể thêm hậu tố `|N` với `N` là số nguyên để đặt mức ưu tiên riêng cho dòng đó; các hậu tố khác bị từ chối. Không đặt thông tin tài khoản hoặc khóa bí mật vào nguồn công khai.

## Giới hạn kiểm tra và chặn xuất bản

| Tham số | Giá trị trong Action | Ý nghĩa |
| --- | --- | --- |
| `--check head` | `head` | Kiểm tra khả năng truy cập bằng HTTP HEAD |
| `--workers` | `12` | Số tác vụ mạng đồng thời |
| `--timeout` | `6` | Thời gian chờ mỗi yêu cầu, tính bằng giây |
| `--probe-limit` | `400` | Ngân sách kiểm tra luồng trong một lần chạy |
| `--report-dir` | `.iptv-update` | Thư mục báo cáo cục bộ |

Khi hết ngân sách kiểm tra, các luồng còn lại được ghi nhận là chưa xác định/hoãn và bản ghi cũ được giữ. Ngân sách được phân bổ cho cả kênh hiện có lẫn ứng viên; cửa sổ kiểm tra được xoay hằng ngày để không bỏ quên các mục cuối danh sách. Báo cáo không nên được hiểu là đã kiểm tra toàn bộ danh sách. Giới hạn tính theo cặp URL/header; một lần thăm dò có thể được thử lại khi gặp lỗi tạm thời. Có thể tăng giới hạn khi cần, đồng thời cân nhắc thời gian chạy và tải lên máy chủ nguồn.

Để chỉ kiểm tra việc đọc cấu hình và danh mục mà không thăm dò luồng, dùng `--check none --dry-run`. Chế độ `none` chỉ được phép khi có `--dry-run`, không thể dùng để xuất bản ứng viên chưa kiểm tra.

Nếu tỷ lệ nguồn thành công thấp hơn `min_success_ratio`, số kênh mới vượt `max_added_channels`, đầu vào/đầu ra không hợp lệ hoặc có lỗi khi ghi, cập nhật bị chặn. Updater chuẩn bị kết quả trong vùng tạm, kiểm tra cả hai playlist rồi mới thay tệp đích; nếu bước ghi gặp lỗi, updater khôi phục các tệp đã thay. Nếu đĩa/quyền truy cập tiếp tục chặn cả khôi phục, báo cáo ghi `publish_recovery_required` và giữ bản sao trong thư mục `.iptv-update-stage-*` để khôi phục thủ công; Action không commit lần chạy lỗi. Các bản ghi gốc được giữ để tránh sụt số kênh do một nguồn lỗi.

Đầu vào cũ có dòng `#EXTM3U` thuần bị lặp được sửa theo quy tắc hẹp: chỉ bỏ dòng header lặp không có thuộc tính. Header lặp chứa thuộc tính khác sẽ chặn cập nhật. Khi không có thay đổi và không cần sửa header, updater giữ nguyên byte của tệp cũ.

## GitHub Actions

Workflow `.github/workflows/update_iptv.yml` chạy kiểm thử trước updater:

- **Pull request** thay đổi updater, cấu hình, kiểm thử hoặc workflow: chỉ chạy kiểm thử, không tải nguồn và không đẩy playlist.
- **Lịch hằng ngày** lúc `17:00 UTC`, tức `00:00` ngày hôm sau tại Việt Nam: chạy updater và cho phép xuất bản nếu mọi bước kiểm tra thành công.
- **Run workflow**: `dry_run` mặc định được chọn. Bỏ chọn khi muốn cho phép ghi và đẩy hai playlist đã được xác thực.

`concurrency` giới hạn một lần chạy cùng repository và ref tại một thời điểm, không hủy lần đang chạy. Quyền ghi repository chỉ cấp cho job cập nhật. Action chỉ stage/commit `IPTV_Master.m3u` và `Vietnam_HBO_Final.m3u`; không có thay đổi thì không tạo commit. Push dùng nhánh hiện tại và không ép ghi đè. Nếu nhánh có commit mới khiến push bị từ chối, kiểm tra và chạy lại workflow trên phiên bản mới.

Cuối job cập nhật, Action luôn cố gắng đưa bản tóm tắt đã làm sạch vào trang Summary và tải artifact `iptv-update-report`, chỉ gồm `report.json` và `summary.md`, lưu trong 7 ngày. Báo cáo vẫn được thu thập khi updater chặn xuất bản; nếu lỗi xảy ra trước khi có báo cáo, Summary sẽ thông báo thiếu báo cáo. Artifact không chứa playlist, bản sao lưu, URL luồng hay thông tin xác thực.

Các script cũ như `Xtreamlist2M3u.py`, `M3U_list.py`, `VTV_sort.py`, `SyncMasterStreams.py` và `ChannelLogoFinder.py` không còn được gọi từ Action này. Workflow mới dùng một kế hoạch cập nhật và bộ kiểm tra chung trước khi ghi kết quả.
