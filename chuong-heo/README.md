# Chuồng heo thông minh: ESP32-S3 + Raspberry Pi

    ESP32-S3 (FreeRTOS, 8 task)  --USB Serial, khung CRC-->  Raspberry Pi (server.py)  --WebSocket/HTTP-->  trình duyệt, terminal
    cảm biến, LCD, servo, quạt, đèn,                        SQLite, dự báo, báo cáo ngày,
    máy trạng thái cổng, AI chọn khu                        bộ lập lịch rtos.py

| File | Việc |
|---|---|
| `esp32/main.cpp` | 8 task FreeRTOS: cảm biến, LCD, nút, máy trạng thái cổng, AI, khung CRC, thống kê |
| `esp32/model.h` | model dạng C cho ESP32, do `train.py` xuất ra |
| `esp32/platformio.ini` | project PlatformIO cho YoloUNO: `cd esp32 && pio run -t upload` |
| `pi/link.py` | khung truyền: CRC-16, xác nhận, gửi lại, nhịp tim |
| `pi/rtos.py` | bộ lập lịch theo ưu tiên, hàng đợi, semaphore, đo thời gian task |
| `pi/measure.py` | đo trên board thật cho mục 4 của báo cáo: `python3 measure.py 300` |
| `tests/` | so model C với scikit-learn; test đường truyền khi khung bị hỏng |
| `pi/server.py` | đầu mối duy nhất: Serial, WebSocket, HTTP API, tự động theo ngưỡng |
| `pi/db.py` | SQLite `barn.db`, 4 heo mẫu |
| `pi/analytics.py` | tăng trọng, phân loại, khẩu phần, FCR, bất thường, gợi ý thuốc và vaccine |
| `pi/report.py` | báo cáo ngày JSON, Markdown, CSV |
| `pi/train.py` | train `model.joblib` và xuất `esp32/model.h`, dùng thêm lần cân thật trong `barn.db` |
| `pi/thu_model.py` | thử model trong terminal |
| `pi/demo_can.py` | nhập cân, cho ăn trong terminal |
| `pi/web/` | giao diện 3D |

Tự sinh khi chạy: `barn.db`, `config.json` (ngưỡng và cấu hình), `model.joblib`, `reports/`.

## Cài trên Pi

    cd pi && bash install.sh

Đường dẫn không được có dấu cách. Script cài thư viện, train model và cho dashboard tự chạy khi bật nguồn.
Mở `http://<IP của Pi>:8080`. Xem log: `journalctl -u chuong-heo -f`.

Giữ dữ liệu bản cũ: chép `config.json` cũ vào `pi/` TRƯỚC khi chạy lần đầu. Ngưỡng và đàn heo được chuyển sang tự động.

Chạy thử không cần board: `python3 server.py --demo` (dữ liệu riêng, không đụng `barn.db`).

## Nạp firmware

    cd esp32 && pio run -t upload

Nếu board đang cắm vào Pi thì tắt service trước: `sudo systemctl stop chuong-heo`. Firmware chỉ nhận khung có CRC
nên không gõ lệnh tay qua Serial Monitor được nữa; điều khiển qua web hoặc `curl` tới `/api/cmd`.
Ký tự cuối dòng 1 của LCD: `P` là đang nối với Pi, `!` là mất liên lạc (sau 5 giây board tự về trạng thái an toàn).

## AI hoạt động thế nào

1. Heo mới: mạng nơ-ron 8 nơ-ron ẩn đoán tăng trọng 14 ngày tới từ số ký và tuổi.
2. Heo cân lại: trộn số đo thật với model. Trọng số của số đo = ngày theo dõi / (ngày theo dõi + `mix_days`); `mix_days` chọn trên tập val.
3. Chọn cổng: hồi quy logistic chạy TRÊN ESP32 (task AI, `model.h`) đoán heo có đạt cân nặng mục tiêu trong 14 ngày tới không. Số liệu ngoài vùng đã học thì Pi chỉ định cổng theo mốc số ký.
4. Khẩu phần: bảng NRC 2012 theo số ký, chỉnh theo tăng trọng dự đoán và ngày muốn bán (trong khoảng 80-110% khả năng).
5. Bất thường: sụt cân, chậm lớn, thấp hơn dự báo, số cân vô lý.

`train.py` chỉ nhận lần cân thật khi số ngày trên lịch khớp số ngày tuổi, nên số nhập để demo không làm hỏng model.

## HTTP API

    curl http://localhost:8080/api/pigs
    curl "http://localhost:8080/api/report?fmt=md"
    curl -H "Content-Type: application/json" -d '{"weigh": 42, "age": 88}' http://localhost:8080/api/cmd

## Giới hạn cần nêu trong báo cáo

- File CSV train (heo_so_ky_mo_phong.csv) là DỮ LIỆU MÔ PHỎNG, các con số sai số và F1 chưa nói được gì về heo thật.
- Lượng cám là số tính toán, mạch không có cân cám. FCR là ước tính.
- Vị trí mái che ước tính theo thời gian servo chạy.
- Phần sức khỏe chỉ nhắc lịch và dấu hiệu, không chẩn đoán, không kê thuốc hay liều.
- Trang không có mật khẩu: ai cùng mạng đều điều khiển được, đừng mở cổng 8080 ra internet.

## Nguồn

- Tăng trọng và lượng cám, NRC 2012: https://www.merckvetmanual.com/multimedia/table/dietary-nutrient-requirements-of-growing-pigs-allowed-ad-lib-feed-90-dry-matter
- Ngưỡng stress nhiệt (THI 74/79/84 độ F): https://pmc.ncbi.nlm.nih.gov/articles/PMC7201167
- Mất điện giải khi nóng: https://www.agric.wa.gov.au/node/2277
- Cho ăn lúc mát: https://www.ontario.ca/page/avoid-production-losses-swine-due-heat-stress
- Bệnh bắt buộc tiêm phòng, 35/VBHN-BNNMT 2025, Phụ lục 07: https://datafiles.chinhphu.vn/cpp/files/vbpq/2025/8/35-vbhn-bnnmt.pdf
- Tuổi tiêm heo con: https://www.greenfeed.com.vn/thuc-an-chan-nuoi-gia-suc-gia-cam/en/lich-tiem-phong-vaccine-cho-heo-huong-dan-chi-tiet-theo-tung-giai-doan/
- Tẩy giun: https://www2.hawaii.edu/~halina/432/SwineVacc.pdf
