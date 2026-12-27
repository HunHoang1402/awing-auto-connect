# AWING Auto-Connect

Ứng dụng Windows tự động duy trì kết nối Wi-Fi cổng **AWING**. Khi phiên Wi-Fi hết, ứng dụng đăng nhập lại thẳng bằng HTTP (không cần mở trình duyệt). Nếu cách đó thất bại, ứng dụng dự phòng bằng Edge (tự bỏ qua cảnh báo HTTPS-First, tự nhấn **Continue to site** và bấm **KẾT NỐI INTERNET** sau khi hết đếm ngược).

Phiên bản hiện tại: **1.2.11**. **[Tải bộ cài mới nhất](https://github.com/HunHoang1402/awing-auto-connect-releases/releases/latest)**.

> Đây là công cụ cá nhân, **không liên kết với AWING hay iNET**.

## Yêu cầu hệ thống
- Windows 10 / Windows 11 (64-bit).
- Đã có sẵn **Microsoft Edge** và **Edge WebView2 Runtime** (mặc định có sẵn trên Windows 10/11). Edge chỉ được mở khi đăng nhập HTTP thất bại; giao diện dùng WebView2.
- Không cần cài Python.

## Hướng dẫn sử dụng nhanh
1. Tải `AWINGAutoConnect-Setup.exe` từ [trang phát hành](https://github.com/HunHoang1402/awing-auto-connect-releases/releases/latest), chạy và cài đặt cho tài khoản Windows hiện tại; không cần quyền Administrator.
2. Mở **AWING Auto-Connect** từ Start Menu.
3. Ở tab **Kết nối**:
   - Bấm nút nguồn tròn **BẬT** để bot tự động kiểm tra mạng định kỳ và kết nối lại mỗi khi hết phiên Wi-Fi.
   - Bấm **Kết nối ngay** để kích hoạt kết nối lại tức thì.
   - Bấm **Kiểm tra mạng** để kiểm tra trạng thái kết nối hiện tại.

### Cách kết nối lại
- **Phát hiện mất mạng:** trong 30 giây cuối của phiên, ứng dụng kiểm tra Internet mỗi 0,25 giây và chỉ cần 1 lần thất bại là bắt đầu kết nối lại (độ trễ phát hiện khoảng 1 giây trên máy thử, bản 1.2.0 là khoảng 3,4 giây). Ngoài khoảng đó cần 2 lần kiểm tra liên tiếp để tránh báo nhầm.
- **Đăng nhập HTTP là mặc định:** không giữ Edge chạy nền. Lỗi mạng tạm thời (timeout) được thử lại bằng HTTP cho tới khi có mạng, không mở Edge.
- **Edge dự phòng:** chỉ mở khi đăng nhập HTTP thất bại không phải do lỗi mạng (ví dụ portal đổi cấu trúc), dùng profile tạm riêng rồi đóng ngay sau khi xong.
- **Thời gian:** router AWING giữ phản hồi đăng nhập khoảng 10–20 giây nên tổng thời gian mất mạng thường khoảng 19–29 giây; ứng dụng không rút ngắn được phần này. Số đo trên máy thử, mẫu còn ít.
- Muốn quay lại cách cũ (Edge mở sẵn), đặt `"fast_login": false` trong `%LOCALAPPDATA%\AWINGAutoConnect\config.json` (hoặc tắt công tắc **Đăng nhập HTTP** trong tab Cài đặt). Ở chế độ Edge, bot bấm ngay khi portal báo nút đã sẵn sàng; có thể chỉnh **Chờ trước khi bấm** (`"wait_before_click"`, giây) trong tab Cài đặt hoặc cùng file cấu hình.

## Bảo mật & Cài đặt (Tab **Bảo mật**)
- **Đặt / Đổi mã PIN:** Sử dụng `PBKDF2-HMAC-SHA256` (210.000 vòng, salt 16 byte) và mã hóa cấu hình bằng **Windows DPAPI**.
- **Khóa điều khiển:** Khi bật khóa, các thao tác bật/tắt bot, **Kết nối ngay**, thay đổi cài đặt, cập nhật/khởi động lại, mở khóa hoặc đóng ứng dụng đều yêu cầu nhập đúng mã PIN. Nếu không giải mã được cấu hình PIN (ví dụ cấu hình bị hỏng), app giữ trạng thái khóa và từ chối mọi thao tác; xóa `config.json` để đặt lại PIN.
- **Tự khởi động cùng Windows:** Ghi khóa vào `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` (không cần quyền Administrator).
- **Cô lập trình duyệt & Whitelist:** Khi cần dùng Edge dự phòng, bot chạy trên profile Edge tạm riêng biệt (không ảnh hưởng profile cá nhân) và chỉ cho phép host cổng AWING (`192.168.200.1`, `v1.awingconnect.vn`, `connect.awing.vn`, `awifi.vn`), host kiểm tra mạng (`www.msftconnecttest.com`) và các bước chuyển hướng HTTP về đúng danh sách này. Tiến trình Edge được gắn vào Windows Job Object để tự đóng nếu app bị tắt cưỡng bức; bộ cài cập nhật nằm ngoài Job Object.
- Xem chi tiết kiến trúc bảo mật trong [SECURITY.md](SECURITY.md).

## Cập nhật ứng dụng

Ứng dụng tự kiểm tra bản stable mới trên GitHub Releases khi mở và mỗi 6 giờ. Bản cập nhật được tải và xác thực SHA-256 ở nền; khi tải xong, nút **Update** xuất hiện ở màn hình chính (chỉ hiện khi có bản mới); bấm nút để cài bản mới và khởi động lại ứng dụng. Có thể kiểm tra tay và dùng **Restart to Update** trong tab Bảo mật. Sau khi cập nhật, **tự động kết nối đang tắt**, hãy bấm lại nút **BẬT**. Cần kết nối Internet để kiểm tra và tải bản cập nhật.

Hướng dẫn tạo repo phát hành và build installer nằm trong [RELEASE_GUIDE.md](RELEASE_GUIDE.md).

### Chạy bằng Python để xem log trực tiếp

Cài các gói phụ thuộc trong môi trường Python, sau đó chạy từ thư mục dự án:

```powershell
python -u .\connect.py
```

Bot chạy ở cửa sổ console hiện tại, in trạng thái và log đã lọc thông tin nhạy cảm, dùng chung cấu hình và thư mục log với app. Nhấn `Ctrl+C` để dừng bot và đóng trình duyệt tự động. Chế độ console không có giao diện, khóa PIN hay updater; để dùng các tính năng đó hãy mở ứng dụng từ Start Menu. Có thể chạy `run.bat` để mở cùng chế độ console này.

## Nhật ký hoạt động (Tab **Nhật ký**)
- Xem trạng thái kết nối trực tiếp trên giao diện (đã tự động ẩn thông tin nhạy cảm như địa chỉ MAC, `chap_id`, `chap_challenge`, `sessionId`).
- Thư mục lưu cấu hình và log: `%LOCALAPPDATA%\AWINGAutoConnect\`.

## Kiểm tra toàn vẹn file tải xuống (SHA-256)
Sau khi build, có thể đối chiếu installer với file checksum:

```powershell
Get-FileHash .\dist\AWINGAutoConnect-Setup.exe -Algorithm SHA256
Get-Content .\dist\AWINGAutoConnect-Setup.exe.sha256
```

Hai chuỗi mã SHA-256 trùng khớp nghĩa là file ứng dụng còn nguyên vẹn.

## Lịch sử phiên bản & báo lỗi
- Thay đổi của từng phiên bản: [trang phát hành](https://github.com/HunHoang1402/awing-auto-connect-releases/releases).
- Báo lỗi hoặc góp ý: [GitHub Issues](https://github.com/HunHoang1402/awing-auto-connect/issues). Trước khi đính kèm log, hãy kiểm tra và xóa thông tin cá nhân còn sót.

## Giấy phép
Mã nguồn phát hành theo giấy phép [MIT](LICENSE).
