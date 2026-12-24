# Tiến độ dự án Smart Pig Barn

ENG 318 Embedded Systems, Final Project · Trần Hồng Phúc (240028), Nguyễn Ngọc Anh Thư (240065)
Cập nhật: 24/12/2026 (lần 2)

## Tóm tắt

| Phần | Trạng thái |
|---|---|
| Code ESP32-S3 (8 task FreeRTOS) | Xong, đã nạp và chạy trên board thật |
| Code Raspberry Pi (`link.py`, `rtos.py`, `measure.py`, server) | Xong, đã chạy với board thật |
| Test phần mềm | Pass hết (model C, đường truyền, demo T1–T5) |
| Test trên phần cứng với firmware mới | Report ghi Passed cả 13; còn thiếu số liệu T7, thời gian T8 |
| Số đo phần cứng (mục 4.3–4.5 của report) | Đã điền, **nhưng task AI chạy 0 lần**, phải đo lại (xem bước 4) |
| Report (`report/ENG318_TeamID_FinalProject.md`) | Còn 5 chỗ `TODO`; **mục 9 (khai báo AI) đang bị xóa** |
| README cho GitHub | Xong |
| Commit, push lên GitHub | Đã push tới commit `20e758d`; report đang có thay đổi chưa commit |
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

Làm theo thứ tự từ 0 tới 7. Lệnh có `curl` chạy trên Pi; nếu chạy từ laptop thì thay `localhost` bằng IP của Pi.

Đã xong:

- [x] Mục 1.4 của report: phần lấy từ tài liệu môn học (template `YoloUNO_PlatformIO-DHT20_LCD`, file mẫu `esp32_sample.cpp`, bài UART tuần 5 `protocol.py`). Nhóm đọc lại xem có thiếu gì không.
- [x] Tài liệu tham khảo [7]–[12]: cả 6 đều đúng; đã thêm DOI cho [7], [8], [9] và ghi rõ edition của [12].
- [x] Ngưỡng mặc định trong report và README khớp `server.py`; tên nút trên web ghi đúng chữ tiếng Việt hiện trên màn hình.

### 0. Lưu lại thay đổi hiện tại

- [x] Commit việc dọn thư mục `chuong-heo-pi/` và file CSV 8,5 MB:
  ```bash
  git add -A chuong-heo README.md report progress.md .gitignore
  git commit -m "Remove old prototype and unused fan/light models"
  ```
  **Xong khi:** `git status` không còn file nào trong `chuong-heo/`.

### 1. Nạp firmware mới cho ESP32

- [x] Nạp firmware:
  ```bash
  sudo systemctl stop chuong-heo        # chỉ cần nếu board đang cắm vào Pi
  cd chuong-heo/esp32
  pio run -t upload
  ```
  Serial Monitor hiện ký tự lạ là bình thường, vì firmware gửi khung nhị phân có CRC.
  **Xong khi:** PlatformIO báo `SUCCESS`.

### 2. Cập nhật code trên Pi

- [x] Chép code sang Pi và cài:
  ```bash
  scp -r chuong-heo pi@raspberrypi.local:~
  ssh pi@raspberrypi.local
  cd ~/chuong-heo/pi && bash install.sh
  journalctl -u chuong-heo -f           # xem log, Ctrl+C để thoát
  ```
  - Muốn giữ đàn heo và cài đặt cũ: chép `config.json` và `barn.db` cũ vào `~/chuong-heo/pi/` **trước khi** chạy `install.sh`.
  - Pi đang chạy bản cũ `chuong-heo-pi` cũng không sao, `install.sh` mới ghi đè service.
- [x] Kiểm tra (bảng 8 task của ESP đã có số, nên phần này chạy được):
  - LCD hiện `P` ở cuối dòng 1.
  - Web `http://<IP Pi>:8080` hiện số đo cảm biến.
  - Mục "Trạng thái tác vụ (ESP32-S3 và Pi)" ở cuối trang có bảng 8 task của ESP32, khoảng 5 s sau khi kết nối.

### 3. Chạy lại T1–T13 trên board (vừa test vừa quay video luôn)

| Xong | Test | Làm gì | Cần thấy |
|:-:|---|---|---|
| [ ] | T1 | Cân heo mới 40 kg, 85 ngày | Cổng D4 mở, giữ 5 s, đóng; web hiện "Model AI trên ESP32 đang tính" rồi "khả năng đạt… 0%" |
| [ ] | T2 | Cân 96 kg, 150 ngày | Cổng D8 mở rồi đóng, khoảng 96% |
| [ ] | T3 | Lúc cổng đang mở, cân thêm 1 con | Báo "Đang có heo đi qua cổng" |
| [ ] | T4 | Cân 300 kg, 60 ngày | Ra khu xuất bán, nhật ký ghi lý do |
| [ ] | T5 | Lúc cổng đang mở, bấm Đóng cổng trên web | Nhật ký ghi "Cổng bị điều khiển tay, đã hủy phân loại" |
| [ ] | T6 | Bấm nút BOOT | Đèn D7 chớp 10 s, có ghi bữa ăn |
| [ ] | T7 | Chạy lệnh ở dưới bảng | Bảng "Đường truyền" có số khung sai CRC và số lần gửi lại, số lệnh mất = 0 |
| [ ] | T8 | Mở cổng và chạy mái, rồi `sudo systemctl stop chuong-heo` | Khoảng 5 s sau mái dừng, cổng đóng, LCD hiện `!`. **Bấm giờ** |
| [ ] | T9 | `sudo date -s "23:59:30"` rồi chờ qua 00:00 | Có file `reports/<ngày cũ>.json` |
| [ ] | T10 | Rút dây DHT20, chờ 10 s, cắm lại | `i2c_err` tăng, hệ thống vẫn chạy, số đo trở lại |
| [ ] | T11 | Làm ấm DHT20 lên trên 30 °C, rồi để nguội | Quạt bật trên 30 °C, chỉ tắt khi dưới 29 °C |
| [ ] | T12 | Che LDR; nhỏ nước lên cảm biến mưa | Đèn chuồng bật; mái che ra rồi tự dừng |
| [ ] | T13 | Thêm giờ ăn sớm hơn 1 phút so với giờ hiện tại | Tới giờ, đèn D7 chớp 10 s |

Lệnh cho T7:
```bash
curl -H "Content-Type: application/json" -d '{"corrupt": 0.05, "esp_every": 20}' http://localhost:8080/api/cmd
# cân 5–10 con, bật tắt quạt vài lần, rồi tắt chế độ làm hỏng khung:
curl -H "Content-Type: application/json" -d '{"corrupt": 0, "esp_every": 0}' http://localhost:8080/api/cmd
curl http://localhost:8080/api/tasks    # chép phần "link"
```

**Xong khi:** cả 13 test pass. Test nào fail thì sửa bảng 4.1 trong report, hoặc gửi log để sửa code.

### 4. Đo số liệu cho mục 4.3–4.5

- [x] Chạy `measure.py` lần 1, đã dán vào mục 4.3–4.5.
- [ ] **Đo lại**: lần 1 không cân con nào nên task AI chạy 0 lần, thời gian suy luận là `None`. E16 (1,5 điểm) chưa có số đo làm bằng chứng. Chạy lại:
  ```bash
  cd ~/chuong-heo/pi && python3 measure.py 300
  ```
  Trong 5 phút đó: bật "Phân loại bằng AI", cân 4–5 con **chưa đạt cân mục tiêu và có nhập tuổi**, bật tắt quạt vài lần.
  **Xong khi:** dòng AI trong bảng có Runs > 0 và dòng "Inference time" có số.
- [ ] Đo thời gian về trạng thái an toàn (T8) bằng đồng hồ hoặc video, điền vào dòng "Response time with the Pi disconnected".
- [ ] Số liệu T7 trên board thật (từ `curl .../api/tasks`, phần "link") điền vào chỗ TODO cuối mục 4.1.
- [ ] Mục 4.6: so sánh số đo với giá trị thiết kế, nhận xét stack. Task Display chỉ còn **596 byte** stack trống (trên 3072), thấp nhất. Hoặc tăng lên 4096 trong `main.cpp` rồi nạp lại, hoặc giải thích trong 4.6 là vẫn dư khoảng 19%. Gửi file đo mới cho Claude để viết giúp đoạn này.

**Xong khi:** report không còn TODO trong mục 4.

### 5. Ảnh và video

- [ ] Ảnh phần cứng (Hình 6): chụp board, ghi chú tên từng linh kiện.
- [ ] Ảnh màn hình web khi cắm board thật:
  - [ ] cảnh cân heo (thay Hình 4)
  - [ ] hồ sơ một con heo (thay Hình 5)
  - [ ] bảng trạng thái tác vụ (bằng chứng E12, E14)
- [ ] Video 5–10 phút, có đủ các element nhóm khai:

  | Element | Cần quay |
  |---|---|
  | E01, E02, E04 | Bảng task trên web |
  | E03 | T1 và T2 |
  | E05 | T8 và T10 |
  | E06 | LCD và DHT20 |
  | E07 | Nút bấm, LDR, mưa, servo |
  | E10 | T7 |
  | E12, E14 | Dashboard |
  | E13 | Báo cáo ngày (nút tải Markdown/CSV) |
  | E16 | Xác suất AI chọn cổng |
  | A02 | Cột core trong bảng task |

Bỏ ảnh vào `report/figures/` rồi chèn vào report.

### 6. Điền phần chỉ nhóm biết trong report

- [ ] Trang bìa: **Team ID còn trống**, link video còn TODO. Link GitHub và ngày nộp đã có (đã sửa dòng link bị xuống dòng làm vỡ bảng).
- [ ] Mục 7: hiện **tất cả đang ghi DONE** dù chưa có ảnh, video và số đo AI. Chỉ để DONE khi đã có bằng chứng thật.
- [x] Mục 8: đã ghi phần việc và 50%/50%. Còn sửa cột "Commits" thành số commit thay cho %, hiện tại Pipu13: 5, Stella: 4 (`git shortlog -sn`).
- [ ] **Mục 9 đã bị xóa**, phải có lại vì đề bắt buộc khai báo dùng AI; mục lục và mục 1.4 vẫn nhắc tới "Section 9". Xóa nhầm thì lấy lại từ commit `20e758d`.
- [ ] Hỏi thầy: nối Serial qua cổng USB có được tính là UART cho M3 và E10 không.
- [ ] Xóa khối ghi chú ở đầu file report, xuất PDF tên `ENG318_<TeamID>_FinalProject.pdf`.

Kiểm tra còn sót bao nhiêu chỗ:
```bash
grep -c TODO report/ENG318_TeamID_FinalProject.md
```
**Xong khi:** kết quả là 0.

### 7. Nộp bài

- [ ] Mỗi bạn commit phần mình làm (đề yêu cầu lịch sử commit phải cho thấy cả hai), rồi `git push`.
- [ ] Repo để public, hoặc share cho thầy.
- [ ] Tuần 15, demo: mỗi bạn chuẩn bị giải thích phần mình phụ trách. Câu dễ bị hỏi: vì sao chọn mức ưu tiên các task, FSM chạy ra sao, CRC và gửi lại hoạt động thế nào, RMS bound là gì.
- [ ] Tuần 16: nộp PDF, link GitHub và video lên LMS.

## Mốc thời gian (theo đề)

| Việc | Hạn |
|---|---|
| Demo trực tiếp và hỏi đáp | Tuần 15 |
| Nộp report PDF, code và video | Tuần 16 |

## Rủi ro cần để ý

- **Firmware mới chưa chạy trên board thật.** Nếu lỗi, firmware cũ vẫn còn trong lịch sử git (commit `17a8aaf`). Nhưng firmware cũ không đạt các element E01–E04, E10 và E16 như report khai.
- **Điểm số:** tổng điểm element nhóm khai là 11,5, trần là 8. Còn dư 3,5 điểm, nên nếu thiếu bằng chứng cho một vài element thì vẫn có thể đạt trần.
- **Model học từ dữ liệu mô phỏng.** Report đã ghi rõ giới hạn này; nếu thầy hỏi thì trả lời đúng như vậy.
