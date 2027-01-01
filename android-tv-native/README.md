# PhimTV Native 0.2.0 — Android TV

Kotlin + Android Views + Media3 cho TV Box. Package **com.phimtv.nativeapp**, Android7.0/API24 trở lên, cài song song với bản Tauri.

## Giao diện và remote

Màn khám phá bám cấu trúc app cũ: banner kênh, lưới logo lớn, tìm kiếm, nhóm và yêu thích. Di chuyển chỉ đổi banner; nhấn OK mới phát. Màn xem có danh sách bên trái và player bên phải. Nút Truyền hình hoặc Back quay lại thư viện và dừng player.

- Phím hướng chọn kênh; OK phát. Trong danh sách cạnh player, phím phải sang player, phím trái trở về danh sách.
- Toàn màn hình mở player; Back thu nhỏ, đóng tùy chọn, xóa tìm kiếm hoặc quay lại thư viện trước khi thoát.
- Ngôi sao ở thư viện lọc yêu thích; ngôi sao dưới player lưu/bỏ kênh. Nhận diện theo tên và nhóm để giữ khi URL thay đổi.
- Tùy chọn: nhập M3U, danh sách gốc, Auto/HLS/DASH và giới hạn chất lượng.
- Icon điều khiển có sẵn trong APK. Logo thiếu/lỗi/SVG dùng chữ nhận diện native; ảnh hợp lệ có cache.

## Cập nhật kênh

Nguồn mặc định là **main/app_channels.m3u** trên GitHub HYowshi/IPTV. Action xuất bản hằng ngày lúc00:00 Việt Nam sau kiểm thử và lọc khả năng truy cập. Hai playlist lưu trữ được giữ để đối chiếu.

APK đóng gói bản chụp của cùng feed để mở offline. App kiểm tra khi mở/trở lại và mỗi giờ khi chạy, chỉ tải nếu lần cập nhật thành công trước quá24giờ. Nút Làm mới cập nhật thủ công. Khi app đóng, cập nhật ở lần mở tiếp theo; không có dịch vụ nền. Ghi cache nguyên tử; lỗi mạng/nguồn không hợp lệ giữ bản trước.

HTTP404/410 khi phát: ẩn cục bộ24giờ. Ba lỗi truy cập/phản hồi máy chủ/timeout trong24giờ: ẩn6giờ. Offline/DNS/TLS/decoder không kết luận nguồn chết. Hết thời gian tạm ẩn cho phép thử lại; có hình đầu tiên xóa lịch sử lỗi endpoint. URL thay thế không kế thừa lỗi URL cũ.

M3U nhập riêng vẫn ưu tiên và không bị GitHub ghi đè. Danh sách gốc bỏ bản nhập. Xem [chính sách](DAILY_CATALOG_POLICY.md) và [updater](../docs/iptv-updater.md).

**HEAD chỉ xác minh máy chủ phản hồi, không bảo đảm phát được.** Codec, vùng mạng, quyền truy cập và chất lượng thật cần kiểm tra trên box.

## Phát và tài nguyên

Một ExoPlayer, một SurfaceView; không WebView/proxy localhost. HLS/DASH/HTTP tùy codec thiết bị. Auto chỉ thử định dạng khác khi parser báo sai định dạng cho URL không có đuôi. Kết nối chờ quá25giây có nút thử lại.

RecyclerView chỉ tạo ô cần nhìn thấy, không animation danh sách/prefetch ảnh. Logo:2worker, cache RAM4MiB, đĩa24MiB. Buffer dữ liệu mục tiêu8MiB trên lowRAM/memoryClass≤128,24MiB ở máy khác; không phải giới hạn toàn bộ RAM. Tự động/720p/1080p là giới hạn chọn track, không chuyển mã.

Native hiện là phần truyền hình; chưa có kho phim/series, EPG, tài khoản, đồng bộ đám mây hoặc DRM. Bản Tauri vẫn có chức năng riêng.

## Build

JDK17, SDKplatform36/build-tools36.0.0. Gradle8.13, AGP8.11.1, Kotlin2.2.21, Media3 1.11.2 được cố định.

Máy hiện tại cần biến theo phiên vì JAVA_HOME toàn hệ thống sai:

    $env:JAVA_HOME = 'C:/Program Files/Microsoft/jdk-17.0.19.10-hotspot'
    $env:ANDROID_HOME = 'E:/IPTV Box/.android-tools/sdk'
    ./gradlew.bat :app:testDebugUnitTest :app:lintDebug :app:assembleBenchmark

APK: **app/build/outputs/apk/benchmark/app-benchmark.apk**, versionCode3,0.2.0-tv-benchmark. Build R8/resource shrinking ký debug để thử nghiệm. Workflow **Native Android TV** kiểm tra main và cung cấp artifact APK; không tự tạo release.

## Kiểm chứng

Tests dùng M3U giả lập, HTTP loopback và HLS khung hình đen tự tạo không âm thanh; không mở kênh Internet. Codec shadow xác minh HTTP/manifest/track, không chứng minh giải mã phần cứng.

Ảnh UI được vẽ từ Activity bằng native graphics Robolectric trên Windows:1080p,720p,chữ130%,tìm kiếm trống,màn xem. Danh mục mẫu không có URL logo và không phát media. Đây không phải ảnh từ TV Box. Chưa có ADB để xác minh remote,codec,RAM/FPS hoặc độ mượt trên box đích.

Script **scripts/benchmark.ps1** đo mở lạnh,meminfo,gfxinfo trên thiết bị thật; nhận AdbPath,Serial,OutputDirectory. Script không đọc playlist/logcat toàn thiết bị.
