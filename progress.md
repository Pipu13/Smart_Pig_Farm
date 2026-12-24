# Tiến độ dự án Smart Pig Barn

ENG 318 Embedded Systems, Final Project · Trần Hồng Phúc (240028), Nguyễn Ngọc Anh Thư (240065)
Cập nhật: 24/12/2026

## Tóm tắt

| Phần | Trạng thái |
|---|---|
| Code ESP32-S3 (8 task FreeRTOS) | Xong, build thành công cho YoloUNO. **Chưa chạy trên board thật** |
| Code Raspberry Pi (`link.py`, `rtos.py`, `measure.py`, server) | Xong, đã chạy ở chế độ demo |
| Test phần mềm | Pass hết (model C, đường truyền, demo T1–T5) |
| Test trên phần cứng với firmware mới | **Chưa làm** |
| Số đo phần cứng (mục 4.3–4.5 của report) | **Chưa có** |
| Report (`report/ENG318_TeamID_FinalProject.md`) | Đủ khung theo file chấm điểm, còn 44 chỗ `TODO` |
| README cho GitHub | Xong |
| Commit, push lên GitHub | **Chưa làm**, mọi thay đổi đang nằm trên máy |
| Video demo, ảnh phần cứng | **Chưa có** |

## Những gì đã thay đổi

### Report

- Chuyển bản PDF draft sang Markdown: `report/ENG318_TeamID_FinalProject.md`, kèm 5 hình trong `report/figures/`.
- Bổ sung theo file chấm điểm:
  - bảng M1–M4
  - mục tiêu
  - bảng chuyển trạng thái FSM
  - danh sách element không làm
  - bảng RMS theo core và bảng First/Best/Worst Fit
  - mục tự đánh giá, mục phân công
  - mục khai báo dùng AI
  - 12 tài liệu tham khảo
- Mục 4.1 có 13 test (thêm T11–T13). Mỗi test có 2 cột: mô phỏng và phần cứng.
- Mục 6 Source code guide viết đầy đủ: cấu trúc thư mục, yêu cầu, cài đặt, nạp firmware, cấu hình, lệnh chạy, xử lý lỗi.
- Đã sửa các số liệu theo kết quả test thật. Ví dụ: lệch xác suất giữa model C và scikit-learn là 4,6×10⁻⁶ (draft ghi 1,6×10⁻⁶); test đường truyền phát hiện 6 + 12 khung hỏng, gửi lại 15 lệnh, mất 0 lệnh.
- Bỏ câu "chạy firmware trên PC với FreeRTOS giả lập". Repo không có công cụ đó, nên giữ câu này sẽ là khai sai.

### Firmware ESP32-S3 (`chuong-heo/esp32/`)

- `main.cpp` viết lại từ 2 task thành 8 task, đúng bảng 2.2 của report:

  | Task | Ưu tiên | Chu kỳ | Stack | Core |
  |---|---|---|---|---|
  | Control | 5 | sự kiện | 4096 | 1 |
  | CommRx | 4 | 10 ms | 6144 | 0 |
  | Input | 4 | 20 ms | 2560 | 1 |
  | AI | 3 | sự kiện | 4096 | 1 |
  | Sensor | 3 | 500 ms | 5120 | 1 |
  | CommTx | 2 | sự kiện | 4096 | 0 |
  | Display | 1 | sự kiện | 3072 | 0 |
  | Stats | 1 | 5000 ms | 5120 | 0 |

- Đối tượng dùng chung giữa các task: 3 hàng đợi (`ctrlQ`, `aiQ`, `txQ`), 1 binary semaphore (`dataReady`), 3 mutex (`stateMutex`, `i2cMutex`, `bufMutex`). Không có biến dùng chung nào thiếu bảo vệ.
- **FSM cổng chạy trên ESP:** Idle → Infer → Close other → Open → Hold → Close. Dùng timer, mỗi sự kiện timer mang số thứ tự để bỏ qua sự kiện cũ. Điều khiển cổng bằng tay sẽ hủy phân loại.
- **AI trên ESP:** task AI chạy `model.h` (logistic regression + mạng nơ-ron 2-8-1) và đo thời gian suy luận.
- **Khung truyền:**
  - Định dạng: `0xAA | len | seq | JSON | CRC-16`.
  - ESP xác nhận từng lệnh và nhớ 16 số thứ tự gần nhất để lệnh gửi lại không chạy hai lần.
  - Khung bị cắt quá 100 ms thì bỏ.
  - Mất liên lạc với Pi 5 s thì về trạng thái an toàn: dừng mái, tắt đèn cho ăn, đóng cổng, quạt tự điều khiển theo nhiệt độ.
- **Đo thời gian:** mỗi task tự ghi số lần chạy, thời gian trung bình, thời gian lâu nhất và stack còn trống. Task Stats gửi lên Pi mỗi 5 s.
- **Chế độ test T7:** lệnh `{"corrupt": N}` làm hỏng 1 trong N khung ESP gửi đi.
- **Project PlatformIO:** thêm `platformio.ini` và `boards/yolo_uno.json` (lấy từ template của thầy). Nạp bằng `cd chuong-heo/esp32 && pio run -t upload`.
- Thư viện LCD dùng bản marcoschwartz (hàm `init()`), giống code cũ. Không dùng thư viện LCD trong template của thầy vì bản đó dùng `begin()`.

### Raspberry Pi (`chuong-heo/pi/`)

- `link.py` (mới): khung truyền, CRC, gửi lại sau 0,3 s (tối đa 3 lần), nhịp tim mỗi 1 s, đo thời gian khứ hồi, chế độ làm hỏng khung để test T7.
- `rtos.py` (mới): bộ lập lịch theo ưu tiên, có hàng đợi và semaphore, đo thời gian chạy từng task. Có 7 task:

  | Task | Ưu tiên | Kích hoạt |
  |---|---|---|
  | Dispatch | 6 | hàng đợi rx |
  | Link | 5 | 100 ms |
  | Roof | 4 | 50 ms |
  | Feeder | 3 | 200 ms |
  | Logger | 2 | hàng đợi log |
  | Clock | 1 | 1 s |
  | Monitor | 1 | 2 s |

- `measure.py` (mới): đo N giây trên board thật rồi in bảng Markdown cho mục 4.3–4.5 của report. Kết quả được lưu vào `measure_<ngày>.md`.
- `server.py`:
  - Dùng `link.py` và `rtos.py`. Phân loại heo giờ do ESP quyết định; Pi chỉ chỉ định cổng khi số liệu nằm ngoài vùng model đã học.
  - Ghi nhật ký qua hàng đợi.
  - Thêm API `/api/tasks`, lệnh `stats_reset` và `corrupt`.
  - Tự gửi lại cấu hình khi ESP khởi động lại.
  - Bản `--demo` giả lập board với đúng khung truyền, FSM và model như firmware.
- `train.py`: train xong tự xuất `../esp32/model.h`.
- `web/index.html`: thêm bảng "Trạng thái tác vụ (ESP32-S3 và Pi)", hiển thị bước "AI trên ESP32 đang tính", nhận tin `out` mới.

### Test (`chuong-heo/tests/`)

- `test_model_equivalence.py`: so model C với scikit-learn trên 300 con heo test. Kết quả: **300/300 quyết định giống nhau**.
- `test_link.py`: 175 lệnh, làm hỏng 5% khung mỗi chiều. Kết quả: **mất 0 lệnh, không lệnh nào chạy 2 lần**.

### Khác

- `README.md` ở thư mục gốc viết lại bằng tiếng Anh cho GitHub. `chuong-heo/README.md` (tiếng Việt) cập nhật theo code mới.
- Thêm `.gitignore` để không đưa `barn.db`, `config.json`, `model.joblib`, `reports/`, `.pio/` lên GitHub.
- Dọn code:
  - Xóa thư mục `chuong-heo-pi/` (prototype cũ, đã được `chuong-heo/` thay thế). `install.sh` của nó tạo cùng service `chuong-heo` trên cùng cổng 8080, lỡ chạy sẽ ghi đè bản chính. Cần lại thì lấy từ lịch sử git, ví dụ `git checkout d9df0f7 -- chuong-heo-pi`.
  - Xóa 2 model quạt/đèn không dùng tới trong `train.py`, cùng file dữ liệu 8,5 MB `chuong_heo_training_mo_phong.csv`. Train lại cho ra `model.h` giống hệt, test vẫn pass.

## Việc còn lại

Đã kiểm tra thêm: các ngưỡng mặc định ghi trong report và README (đèn 1200/1300, mưa 2500/2600 trong 30 s, quạt 30/29 °C, 90 kg, giữ cổng 5 s) khớp với `server.py`. Tên nút trên web trong report và README giờ ghi đúng chữ tiếng Việt hiện trên màn hình.


### 1. Chạy trên phần cứng

- [ ] Nạp firmware mới: `cd chuong-heo/esp32 && pio run -t upload`.
- [ ] Cập nhật code trên Pi: chép thư mục `chuong-heo` sang rồi chạy `cd pi && bash install.sh`.
- [ ] Kiểm tra LCD hiện `P` và dashboard có bảng trạng thái tác vụ của ESP32.
- [ ] Chạy lại **T1–T13** với firmware mới. Kết quả "Passed" hiện ghi trong report là từ firmware cũ; test nào không pass thì sửa lại bảng 4.1.
- [ ] T7 trên board: gửi `{"corrupt": 0.05, "esp_every": 20}` tới `/api/cmd`, cân vài con, rồi gửi `{"corrupt": 0, "esp_every": 0}` để tắt. Ghi lại thống kê đường truyền.
- [ ] T8: bấm giờ (hoặc quay video có đồng hồ) từ lúc tắt server tới lúc mái dừng và cổng đóng.
- [ ] Chạy `python3 measure.py 300` trên Pi, trong lúc đó cân vài con và bật tắt thiết bị.

### 2. Điền report

- [ ] Mục 4.3–4.5: chép các bảng mà `measure.py` in ra.
- [ ] Mục 4.6: so số đo với số thiết kế, kết luận lập lịch được hay không.
- [ ] Hình 6: ảnh phần cứng có chú thích từng linh kiện. Thay Hình 4–5 bằng ảnh chụp khi cắm board thật.
- [x] Mục 1.4: phần lấy từ tài liệu môn học. Đã điền theo file trên máy: template `YoloUNO_PlatformIO-DHT20_LCD` (file board, DHT20 + LCD), file mẫu `esp32_sample.cpp` (task nhận lệnh → hàng đợi → task điều khiển, có mutex), bài UART tuần 5 `protocol.py` (`find_port()`, kiểu tin JSON có ack). Nhóm đọc lại xem có thiếu gì không.
- [ ] Mục 7: cột Status của bảng tự đánh giá.
- [ ] Mục 8: phân công, tỉ lệ đóng góp, số commit của từng bạn.
- [ ] Mục 9: xác nhận có dùng Gemini không; ghi mỗi bạn đã sửa, test và giải thích được phần nào.
- [ ] Trang bìa: Team ID, link GitHub, link video, ngày nộp.
- [x] Kiểm tra lại tài liệu tham khảo [7]–[12]: cả 6 đều đúng năm, số trang. Đã thêm DOI cho [7], [8], [9]; ghi rõ [12] là bản pre-release 161204.
- [ ] Hỏi thầy: nối Serial qua cổng USB có được tính là UART cho M3 và E10 không.
- [ ] Xóa phần ghi chú ở đầu file, xuất PDF tên `ENG318_<TeamID>_FinalProject.pdf`.

### 3. Video và demo

- [ ] Video 5–10 phút trên phần cứng thật, có đủ mọi element nhóm khai trong bảng tự đánh giá:
  - E01, E02, E04: bảng task trên dashboard
  - E03: FSM cổng
  - E05: rút USB và rút DHT20
  - E06: DHT20 và LCD
  - E07: ADC, nút, PWM
  - E10: thống kê đường truyền
  - E12, E14: dashboard
  - E13: báo cáo ngày
  - E16: AI chọn cổng
  - A02: số liệu tải trên từng core
- [ ] Mỗi bạn chuẩn bị giải thích phần mình làm cho buổi demo tuần 15.

## Mốc thời gian (theo đề)

| Việc | Hạn |
|---|---|
| Demo trực tiếp và hỏi đáp | Tuần 15 |
| Nộp report PDF, code và video | Tuần 16 |

## Rủi ro cần để ý

- **Firmware mới chưa chạy trên board thật.** Nếu lỗi, firmware cũ vẫn còn trong lịch sử git (commit `17a8aaf`). Nhưng firmware cũ không đạt các element E01–E04, E10 và E16 như report khai.
- **Điểm số:** tổng điểm element nhóm khai là 11,5, trần là 8. Còn dư 3,5 điểm, nên nếu thiếu bằng chứng cho một vài element thì vẫn có thể đạt trần.
- **Model học từ dữ liệu mô phỏng.** Report đã ghi rõ giới hạn này; nếu thầy hỏi thì trả lời đúng như vậy.
