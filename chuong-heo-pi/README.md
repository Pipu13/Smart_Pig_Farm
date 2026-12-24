# Chuồng heo 3D trên Raspberry Pi

    ESP32-S3 (Yolo Uno) --USB--> Raspberry Pi (server.py) --Wi-Fi--> trình duyệt

## Cài

1. Chép cả thư mục `chuong-heo-pi` sang Pi, ví dụ `scp -r chuong-heo-pi pi@raspberrypi.local:~`
2. Cắm board vào cổng USB của Pi, tắt Serial Monitor nếu đang mở.
3. Trên Pi: `cd ~/chuong-heo-pi && bash install.sh`
4. Mở địa chỉ mà script in ra, dạng `http://<IP của Pi>:8080`.

Script cài xong thì dashboard tự chạy mỗi khi Pi bật nguồn.

Đang chạy bản cũ thì chép đè các file mới lên rồi chạy lại `bash install.sh`.

## Theo dõi từng con heo

- Mới cài hoặc bấm "Đặt lại 4 con heo mẫu": có heo số 1–4, mỗi khu 2 con. Heo mới nhận số 5, 6...
- Bấm vào heo trong hình 3D, thẻ số hoặc dòng trong danh sách để xem chi tiết.
- Demo cân lần sau trong cùng một ngày: chọn heo cũ rồi tăng số ngày tuổi.

| Số liệu | Cách tính |
|---|---|
| Tăng trọng vừa đo | (kg lần này - kg lần trước) / số ngày |
| Tăng trọng dự đoán | mạng nơ-ron 8 nơ-ron ẩn, chạy trên Pi (`growth.py`) |
| Cám mỗi ngày | bảng NRC 2012 theo số ký; phần duy trì 197 kcal ME x kg^0,60 giữ nguyên, phần tăng trọng tỉ lệ với dự đoán |
| Nước | 2-3 lít mỗi kg cám |

Model train bằng DỮ LIỆU MÔ PHỎNG quanh đường tăng trọng NRC 2012, chưa phải số cân thật.
Train lại: `sudo apt install python3-sklearn`, `python3 train_growth.py`, rồi khởi động lại service.

Phần sức khỏe chỉ nhắc lịch và dấu hiệu cần gọi thú y, không kê thuốc hay liều.

Nguồn:
- NRC 2012, bảng trong Merck Veterinary Manual: https://www.merckvetmanual.com/multimedia/table/dietary-nutrient-requirements-of-growing-pigs-allowed-ad-lib-feed-90-dry-matter
- Bệnh bắt buộc tiêm phòng: 35/VBHN-BNNMT (2025), Phụ lục 07: https://datafiles.chinhphu.vn/cpp/files/vbpq/2025/8/35-vbhn-bnnmt.pdf
- Tuổi tiêm heo con: https://www.greenfeed.com.vn/thuc-an-chan-nuoi-gia-suc-gia-cam/en/lich-tiem-phong-vaccine-cho-heo-huong-dan-chi-tiet-theo-tung-giai-doan/
- Vaccine dịch tả châu Phi: https://nongnghiepmoitruong.vn/philippines-khuyen-cao-su-dung-vacxin-dich-ta-lon-chau-phi-cua-viet-nam-d353096.html
- Tẩy giun: https://www2.hawaii.edu/~halina/432/SwineVacc.pdf
- Nước uống: https://extension.sdstate.edu/considerations-water-sustainable-swine-production
- Cấm kháng sinh phòng bệnh từ 1/1/2026: https://nongnghiepmoitruong.vn/vaccine-giup-dan-heo-khoe-manh-d786163.html

## Phân loại heo theo số ký

Nhập số ký trên web, hoặc trong terminal của Pi:

    python3 demo_can.py

Gõ `40 85` cho heo mới 40 kg, 85 ngày tuổi. Gõ `#2 60 128` để cân lại heo số 2.

- Dưới 90 kg: nuôi lớn, mở servo 2 (D4).
- Từ 90 kg: xuất bán, mở servo 3 (D8).

Pi đóng cổng kia nếu đang mở, mở đúng cổng, giữ 5 giây cho heo đi qua rồi đóng lại.
Mốc 90 kg và 5 giây sửa trong "Cài đặt thiết bị".

## Cho ăn theo giờ

Tới giờ hẹn, đèn ở chân D7 chớp 10 giây, giả làm lúc đổ thức ăn. Thêm hoặc xóa giờ ngay trên web.
Giờ lấy theo đồng hồ của Pi. Nếu lệch, chạy `sudo timedatectl set-timezone Asia/Ho_Chi_Minh`
rồi `sudo systemctl restart chuong-heo`.

## Tự động theo ngưỡng

| Thiết bị | Mặc định | Tắt lại khi |
|---|---|---|
| Đèn | LDR dưới 1200 | LDR trên 1300 |
| Mái che | A0 cảm biến mưa dưới 2500 | A0 trên 2600 trong 30 giây |
| Quạt | nhiệt độ trên 30 độ C | dưới 29 độ C |

Sửa ngưỡng hoặc tắt từng mục ngay trên web. Bấm tay vẫn được, thiết bị giữ nguyên tới lần vượt ngưỡng kế tiếp.

## Mái che mưa

Servo 1 (D3) kéo mái che khi mưa.
Servo này quay liên tục nên Pi tính vị trí theo thời gian. Lần đầu cần chỉnh:

1. Kéo thanh "Chạy tay servo 1" để thu mái hết, rồi bấm "Thu" ở dòng "Mái thực tế đang".
2. Đo số giây mái đi hết hành trình ở tốc độ 3 và nhập vào "Hành trình mái".
3. Bấm "Che" mà mái lại thu thì bật "Đảo chiều mái".

Cổng nào mở ngược chiều thì đổi góc đóng và góc mở của servo đó cho nhau.

## Lệnh hay dùng

- Xem log: `journalctl -u chuong-heo -f`
- Khởi động lại: `sudo systemctl restart chuong-heo`
- Tắt để nạp code cho ESP32: `sudo systemctl stop chuong-heo`
- Xem giao diện mô phỏng: thêm `#demo` vào cuối địa chỉ rồi tải lại trang

## Lưu ý

- Ai vào được cùng mạng đều điều khiển được, vì trang không có mật khẩu. Đừng mở cổng 8080 ra internet.
- Nếu dây USB tuột lúc servo đang quay thì board vẫn cho quay tiếp. Nên có công tắc hành trình hoặc công tắc nguồn cho servo.
