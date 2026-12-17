# Sudo Market · cửa hàng BTC và tư vấn trong lúc mua

Đây là một ứng dụng Flask/SQLite riêng của SudoCode. Không thay thế [web demo Streamlit của agent gốc](../README.md#6-web-demo), không sửa dữ liệu gốc của BTC và không dùng chung dữ liệu người mua với CRM mẫu. Dùng cho demo trên máy cá nhân hoặc môi trường thử nghiệm cô lập. Không có giao dịch thanh toán/đơn vận chuyển thật.

## Chạy trên Windows (PowerShell)

Giải nén gói nguồn vào một thư mục. Mở PowerShell tại **thư mục có cả `catalog` và `storefront`**. Dùng Python 3.10+ (đã kiểm thử bằng Python 3.12).

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r storefront\requirements.txt
.\.venv\Scripts\python.exe -m storefront
```

Mở **http://127.0.0.1:5050**. Nếu không có lệnh `py`, dùng `python -m venv .venv` ở bước đầu. Đổi cổng: `.\.venv\Scripts\python.exe -m storefront --port 5060`. Nếu phát triển trên macOS/Linux, tạo venv bằng `python3 -m venv .venv`, sau đó chạy `.venv/bin/python` tương ứng. Tắt bằng Ctrl+C. Chạy lại cùng thư mục sẽ giữ nguyên tài khoản, giỏ và đơn.

### Khởi tạo admin, nhân viên

Mặc định **không có mật khẩu quản trị mẫu**. Nếu cần các màn vận hành, đặt hai bộ thông tin đăng nhập trong PowerShell **trước khi tạo cơ sở dữ liệu lần đầu**. Làm bước này trước khi khởi động để ứng dụng nhận biến môi trường khi tải. Chọn **hai email khác nhau** và mật khẩu riêng (ít nhất 8 ký tự). Dùng tài khoản thử nghiệm, tuyệt đối không dùng mật khẩu thật ở nơi khác:

```powershell
$adm = Get-Credential -Message 'Tạo admin demo — nhập email và mật khẩu mới'
$env:STOREFRONT_ADMIN_EMAIL = $adm.UserName
$env:STOREFRONT_ADMIN_PASSWORD = $adm.GetNetworkCredential().Password
$staff = Get-Credential -Message 'Tạo nhân viên demo — nhập email khác và mật khẩu mới'
$env:STOREFRONT_STAFF_EMAIL = $staff.UserName
$env:STOREFRONT_STAFF_PASSWORD = $staff.GetNetworkCredential().Password
.\.venv\Scripts\python.exe -m storefront
```

Các biến trên chỉ được dùng khi cơ sở dữ liệu được khởi tạo, ở lần đầu cửa hàng truy cập dữ liệu (ví dụ khi trang chủ tải giỏ hoặc danh mục). Nếu DB đã được khởi tạo mà chưa cấu hình hai tài khoản này, chọn một DB mới bằng `$env:STOREFRONT_DB = "$PWD\demo-moi.sqlite3"` rồi khởi động lại; không xoá dữ liệu cũ. Không commit file dữ liệu, mật khẩu hay khóa phiên. Đăng nhập ở `/account`, vào `/staff` hoặc `/admin`. Dùng cửa sổ riêng tư/browser khác để demo đồng thời hai vai trò. Khách hàng tự tạo tài khoản ở giao diện.

## Demo đề xuất

[Xem hai ảnh giao diện hiện tại](../README.md#xem-demo-sudo-market). Video trong cùng mục ghi lại giao diện trước, nên vị trí nút và cách trình bày có thể khác.

1. Tìm AirPure Y trong catalog hoặc hỏi trợ lý về máy lọc cho phòng 25 m² có trẻ nhỏ. Xem thẻ sản phẩm, thông số, giá, tình trạng hàng và link chi tiết.
2. Thêm đúng SKU vào giỏ, đăng nhập/tạo tài khoản khách hàng rồi xin báo giá COD. Kiểm tra địa chỉ, số lượng, tổng tiền; chỉ xác nhận sau khi xem lại. Điều kiện tồn kho, khuyến mãi và giới hạn COD lấy theo dữ liệu và quy tắc BTC.
3. Xem đơn ở `/orders`. Dùng tài khoản khác trong phiên trình duyệt khác: không thấy đơn của khách thứ nhất.
4. Vào `/staff` với tài khoản nhân viên, nhận/xử lý đơn theo trạng thái cho phép. Tải lại `/orders` bằng tài khoản khách. Admin thao tác dữ liệu **riêng** trong bản sao SQLite, không ghi đè fixtures gốc.

## Thiết kế giao diện

- Dùng [Be Vietnam Pro](https://github.com/google/fonts/tree/main/ofl/bevietnampro) để hiển thị tiếng Việt. Các tệp WOFF2 regular, semibold và bold được phục vụ từ ứng dụng; trình duyệt không cần lấy font qua CDN. Xem [giấy phép SIL OFL 1.1](static/fonts/be-vietnam-pro/OFL.txt).
- Nền kem `#f6f5ef`, điểm nhấn xanh lục đậm `#20584a`, viền mảnh và góc bo 6 px cho nút/ô lọc chính. Chữ và ảnh hàng hóa được ưu tiên hơn các mảng trang trí.
- Nhãn **Còn hàng**, **Hết hàng** và **Ngừng bán** lấy theo dữ liệu tồn/trạng thái trong ứng dụng. **Chỉ còn hàng** lọc trên dữ liệu đó; với sản phẩm có biến thể, khách chọn mẫu và xem tình trạng đúng biến thể. Giá và tồn của bộ demo không phải giá và tồn bên ngoài.

## Dữ liệu và bảo mật

- Dữ liệu mẫu ban đầu: `catalog/products.json`, `inventory_timeline.json`, `promotions.json`. Thời điểm dữ liệu là ngày tham chiếu của bộ BTC; giá/tồn trong demo không phải giá bán hiện tại bên ngoài.
- Cửa hàng mở tại loopback; chỉ sử dụng địa chỉ, số điện thoại và tài khoản thử nghiệm. Thư mục cục bộ mặc định: `storefront/instance/`; giữ bí mật cả DB lẫn file khóa phiên. Có thể cấu hình `STOREFRONT_DATA_DIR`, `STOREFRONT_DB`, và `STOREFRONT_SECRET_KEY`. Tài khoản, đơn và giỏ thuộc phiên được kiểm tra lại ở máy chủ.
- Không triển khai development server ra Internet. Muốn vận hành thật cần HTTPS, `STOREFRONT_HTTPS=1`, khóa phiên do hệ thống quản lý, WSGI server, giám sát/sao lưu, chính sách PII và các tích hợp thanh toán–vận chuyển phù hợp. Không có cổng thẻ hay xác nhận giao hàng ngoài đời trong bản này.

## Kiểm thử

Tại thư mục gốc sau khi cài dependencies:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s storefront/tests -v
.\.venv\Scripts\python.exe eval/mock_tools.py --selftest
```

Bộ kiểm thử storefront dùng database tạm mỗi lần chạy. Các bộ kiểm thử của harness AI gốc vẫn vận hành độc lập; xem [README gốc của SudoCode](../README.md) để cài và chạy riêng. Xem [kết quả và phạm vi kiểm thử Storefront](VALIDATION.md).

### Chat và giới hạn bản demo

Web tái sử dụng bộ định tuyến, chuẩn hoá tiếng Việt, tìm SKU, bộ sinh phản hồi và guardrail của repo gốc trong một adapter riêng. Mặc định chat chạy **offline theo quy tắc/catalog**, không giả làm phiên LLM trực tuyến; ảnh minh họa theo nhóm sản phẩm được gắn nhãn. Giá, giỏ và đơn dùng cùng dữ liệu với UI. Chat không gọi trực tiếp các lệnh ghi của CRM demo: khách thêm giỏ bằng nút và tự xem/xác nhận báo giá COD. Yêu cầu gọi lại/chuyển nhân viên được lưu thành phiếu sau khi khách xác nhận; nhân viên nhận và đánh dấu xử lý trong khu vận hành. Ứng dụng không tự gọi điện hoặc nhắn người thật. Yêu cầu đổi trả được tiếp nhận, không tự hoàn tiền hay vận chuyển. Web không thay đổi chế độ ASR, trí nhớ cuộc gọi của UI Streamlit hoặc tập đánh giá BTC.

Để thử LLM đã cấu hình sẵn trong SudoCode, chọn `STOREFRONT_CHAT_BACKEND=deepseek` hoặc `qwen` và cấu hình provider/dependencies theo [README gốc](../README.md). Không gửi tin nhắn thô, địa chỉ hay số điện thoại mua hàng cho generator; khi provider không khả dụng, adapter quay về trả lời catalog. Kiểm thử mặc định không cần key, **không xác nhận chất lượng LLM trực tuyến**.

### Kiểm thử trình duyệt (tuỳ chọn)

Cài thêm Python Playwright và Chromium rồi chạy:

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m storefront.tests.browser_smoke
```

Bài thử tự mở một web cục bộ, dữ liệu tạm và tài khoản giả. Nó đi từ thẻ chat đến giỏ, tạo tài khoản, COD, xác nhận của nhân viên và lịch sử đơn; sau đó kiểm tra trên màn hình 390px. Nếu Chromium đã cài ở vị trí khác, chỉ định đường dẫn qua `CHROMIUM_EXECUTABLE`. Dùng `--screenshots <thư-mục>` để lưu ảnh.
