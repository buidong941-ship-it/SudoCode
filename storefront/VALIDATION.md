# Phạm vi kiểm thử bản giao

- Nền: SudoCode `main` tại commit `59effd9e5894f776f279ded9853214607d6bdf3f`. Phần triển khai mới chỉ nằm trong `storefront/`. Tất cả tệp được theo dõi ở commit gốc giữ nguyên nội dung.
- Cloud, Python 3.12, SQLite, Flask 3.1.3, Chromium headless. Dữ liệu và tài khoản mua hàng tạo cho từng bài test, không có giao dịch, cuộc gọi hoặc thông báo bên ngoài.
- Kiểm thử HTTP: danh mục BTC; khách vãng lai, sáp nhập giỏ khi đăng ký; quyền khách/nhân viên/admin; trạng thái đơn; đơn riêng tư qua web và chat; gợi ý AirPure Y; báo giá lại khi admin đổi giá; xác nhận trùng không tạo hai đơn; mở lại database vẫn còn đơn; yêu cầu sau bán; phân quyền và audit; tạo/nhận/hoàn tất phiếu gọi lại với xác nhận và kiểm tra danh tính người dùng.
- Kiểm thử Chromium thật: trang chủ → thẻ tư vấn AirPure Y có hình minh họa và link đúng → giỏ → tài khoản → báo giá và xác nhận COD → nhân viên nhận và cập nhật đơn → khách thấy trạng thái. Kiểm tra khu admin, màn hình mobile 390 px, panel chat và lỗi JavaScript.
- Gốc: `eval/mock_tools.py --selftest` chạy thành công. `tests/smoke.py` nguyên bản chạy đủ 7 kịch bản, 39 lượt, mỗi cấu hình full/no-memory ở chế độ offline, MCP stdio.
- Không kiểm chứng API LLM trả phí hoặc ASR live, thanh toán hay vận chuyển thật, bảo mật/khả năng chịu tải ở mức production. Bộ kiểm thử quyền không thay thế đánh giá vận hành trước khi triển khai.
