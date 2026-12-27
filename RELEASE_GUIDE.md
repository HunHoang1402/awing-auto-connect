# Phát hành và cập nhật AWING Auto-Connect

## Mô hình phát hành

Mã nguồn công khai tại `HunHoang1402/awing-auto-connect` (giấy phép MIT). Dùng một repo GitHub **public** riêng chỉ để phát hành installer và ghi chú phiên bản, ví dụ `awing-auto-connect-releases`. Repo public không cần chứa mã nguồn. Không tạo GitHub token để nhúng vào app.

Updater gọi API GitHub Releases công khai, chỉ nhận bản stable mới nhất, tự tải asset có tên `AWINGAutoConnect-Setup.exe`, rồi kiểm tra SHA-256 digest do GitHub cung cấp trước khi cho phép cài.

## Tạo repo phát hành

1. Trên GitHub, chọn **New repository**.
2. Đặt tên, ví dụ `awing-auto-connect-releases`, và chọn **Public**.
3. Không đưa mã nguồn, cấu hình bí mật, log người dùng hoặc token vào repo này.
4. Bật xác thực hai bước cho tài khoản có quyền phát hành. Chỉ dùng repo này làm nơi chứa release assets và release notes.

Sau khi tạo repo, đặt biến môi trường `AWING_GITHUB_RELEASE_REPOSITORY` thành `OWNER/REPOSITORY`. Đây là tên công khai của repo, không phải secret. App sẽ nhúng tên này vào bản build.

## Chuẩn bị máy build Windows

Cài Python project dependencies trong virtual environment cùng Inno Setup 6 hoặc 7. Sau đó mở PowerShell tại thư mục dự án:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
$env:AWING_GITHUB_RELEASE_REPOSITORY = "OWNER/awing-auto-connect-releases"
$env:ISCC = "E:\Inno Setup 7\ISCC.exe"
python .\app\build.py
```

Lệnh build tạo `dist\AWINGAutoConnect.exe`, `dist\AWINGAutoConnect-Setup.exe` và các file `.sha256`. Bộ cài là per-user, đặt app tại `%LOCALAPPDATA%\Programs\AWINGAutoConnect`, không yêu cầu quyền Administrator. Cấu hình và log tiếp tục ở `%LOCALAPPDATA%\AWINGAutoConnect`.

Máy build hiện dùng Inno Setup 7.1.1 tại `E:\Inno Setup 7\ISCC.exe`; đặt `ISCC` theo đường dẫn thực tế trên máy. Nhà phát triển Inno Setup yêu cầu license thương mại nếu sử dụng trong bối cảnh thương mại; hãy xác nhận điều kiện đó trước khi phân phối trong doanh nghiệp.

## Phát hành phiên bản

1. Bản source hiện tại là `1.2.11` (release đã đăng gần nhất dùng tag `v1.2.11`). Với release sau, tăng `app/__init__.py` theo semantic version: patch cho sửa lỗi (ví dụ `1.2.12`), minor cho tính năng mới (ví dụ `1.3.0`).
2. Build bằng lệnh ở trên.
3. Trong repo public, tạo một GitHub Release stable với tag trùng phiên bản app, ví dụ `v1.2.12`.
4. Tải lên asset tên chính xác `AWINGAutoConnect-Setup.exe` từ thư mục `dist`.
5. Publish release. Không đánh dấu **Pre-release**.

App đang chạy sẽ tự kiểm tra lúc mở và định kỳ mỗi 6 giờ, tải bộ cài trong nền và hiện nút **Update** trên màn hình chính (tab **Bảo mật** cũng có **Restart to Update**) khi tải xong. Nút này xác thực PIN nếu điều khiển đang khóa, đóng app, chạy cài đặt silent per-user rồi khởi động lại app mới. Bộ cài được khởi chạy tách khỏi Job Object của app để không bị đóng theo app.

## Chuyển người dùng hiện tại

Các bản `.rar`/`.exe` cũ chưa có updater. Người dùng hiện tại cần tải và chạy bộ cài mới một lần; những bản tiếp theo mới được cập nhật qua nút trong app. Cài đặt giữ nguyên dữ liệu ở `%LOCALAPPDATA%\AWINGAutoConnect`.

## Bảo vệ phát hành

- Chỉ dùng tài khoản đã bật xác thực hai bước để publish release.
- Kiểm tra tag, version và installer trước khi publish; release stable phải có asset với đúng tên ở trên.
- Không nhúng PAT, mật khẩu hay private key trong repo phát hành hoặc `.exe`.
- SHA-256 xác nhận file tải khớp digest API trả về. Để xác nhận danh tính nhà phát hành kể cả khi tài khoản/release bị chiếm quyền, hãy ký Authenticode cả `.exe` và installer bằng chứng thư tổ chức của bạn trước khi phát hành.
