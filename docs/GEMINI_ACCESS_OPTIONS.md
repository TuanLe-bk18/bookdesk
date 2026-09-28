# Ba nguồn Gemini trong BookDesk

Đối chiếu tài liệu Google ngày 28/09/2026. Chọn tại **Settings → API Keys → Nguồn dịch Gemini**, lưu rồi tạo job Gemini mới. Cấu hình mặc định giữ nguyên kết nối cũ.

| Phương án | Ưu điểm | Giới hạn và chi phí |
| --- | --- | --- |
| **1. AI Studio Paid Tier** | Phù hợp dịch sách dài liên tục; điều tiết theo RPM/TPM/RPD đã nhập | Cloud Billing của **project** quyết định tier. Google AI Pro không tự cấp Tier 1. API tính phí theo token; không có 20 lượt miễn phí đầu ngày cho project paid. |
| **2. AI Studio Free Tier** | Không có phí API khi các key thực sự thuộc project Free Tier; tối đa 5 project; dự phòng Flash 3.8 → 3.7 → 3.6 | Quota thuộc project, không thuộc key. Hết hạn mức thì chờ; không chuyển sang paid. Cần kiểm tra quyền truy cập model và quota thực tế trong AI Studio. |
| **3. Antigravity** | Dùng CLI chính thức và quota thuê bao đã có; không cần Gemini API key | Google AI Pro có chu kỳ 5 giờ **và giới hạn tuần**. Không có số lượt cố định. Cần `agy` đăng nhập trên backend hoặc bridge cùng máy. Đặt **AI Credit Overages = Never** để không tiêu thêm credits. |

## 300 lượt/ngày có đúng không?

`5 project × 3 model × 20 lượt = 300` chỉ là trần cấu hình khi AI Studio thực sự cấp hạn mức độc lập đó. Nhiều key của một project không tăng quota. App mặc định tính chung 20 lượt/project/ngày (100 cho 5 project); chỉ nhân theo model khi người dùng xác nhận quota độc lập.

Mọi lần gửi API đều giữ một suất, kể cả lỗi và retry; các bước phân tích, dịch, hiệu đính, kiểm tra đều dùng suất. Vì vậy 300 lượt API không đồng nghĩa 300 đoạn dịch. Các request từ ứng dụng khác không nằm trong bộ đếm BookDesk. Google có thể thay đổi quota hoặc trả 429 dù bộ đếm cục bộ vẫn còn.

Việc cho nhập nhiều project không xác nhận rằng Google cho phép tạo nhiều tài khoản để vượt hạn mức. Chỉ dùng project có quyền sử dụng hợp lệ; [Google APIs Terms](https://developers.google.com/terms) cấm tìm cách vượt các giới hạn đã được tài liệu hóa.

## Cách cấu hình

### Paid Tier

1. Bật Cloud Billing cho project và lấy API key trong AI Studio.
2. Chọn Paid Tier, nhập Project ID, key và hạn mức đang hiển thị trên tài khoản. Giá trị mặc định của app là ngân sách thận trọng, không phải quota Google xác nhận.
3. Google AI Pro và Cloud Billing là hai cơ chế khác nhau. Nếu tài khoản có Cloud credits, cần redeem và kiểm tra điều kiện áp dụng; không coi thuê bao là API miễn phí.

### Free Tier

1. Thêm tối đa 5 project độc lập; một key/project.
2. Kiểm tra project vẫn ở Free Tier rồi bật xác nhận trong form. App không thể xác minh billing từ một API key.
3. Nhập RPM, TPM, RPD thực tế. Chỉ bật quota riêng từng model khi đã kiểm tra trên AI Studio.
4. Chọn model Gemini Flash cho job. Bộ điều phối thử các project ở model đã chọn trước, rồi các model thấp hơn trong danh sách dự phòng. Lỗi key hoặc model không hợp lệ sẽ được báo để sửa.

Nếu đổi project sang Paid Tier bên Google, hãy cập nhật chế độ trong BookDesk. App không thể ngăn Google tính phí cho một key mà người dùng khai báo nhầm là free.

### Antigravity trên máy Mac / Docker

1. Cài CLI chính thức, chạy `agy` tương tác để đăng nhập và kiểm tra quota bằng `/usage`. Xem model ID bằng `agy models`. Chọn **Never** trong AI Credit Overages nếu chỉ dùng hạn mức thuê bao.
2. Backend chạy trực tiếp trên máy có `agy`: để trống Bridge URL. Có thể đặt `BOOKDESK_AGY_BIN` bằng đường dẫn CLI nếu PATH của backend không chứa nó.
3. Backend trong Docker: chạy bridge trên máy Mac trong terminal riêng. Dùng Python môi trường BookDesk đã có phụ thuộc; đọc token bí mật từ bàn phím, không ghi nó vào lịch sử lệnh:

   ```zsh
   cd /Users/tuanle/CODE/my-project/bookdesk
   read -s 'BOOKDESK_AGY_BRIDGE_TOKEN?Bridge token (ít nhất 32 ký tự): '
   export BOOKDESK_AGY_BRIDGE_TOKEN
   venv/bin/python scripts/antigravity_bridge.py
   ```

4. Trong app đặt Bridge URL `http://host.docker.internal:8318` và cùng token. Bridge mặc định chỉ lắng nghe loopback. Nếu Docker Desktop không truy cập được địa chỉ loopback của host, cần cấu hình kết nối host phù hợp; biến `BOOKDESK_AGY_BRIDGE_HOST` cho phép đổi địa chỉ bind. Không công khai bridge ra Internet.
5. Lưu rồi tạo job. CLI/model/authentication không hợp lệ sẽ báo lỗi; không tự đổi API trả phí. Trạng thái “tìm thấy CLI” chỉ là kiểm tra cài đặt, không phải đã đăng nhập hoặc còn quota.

Bridge chỉ nhận kết nối qua bearer token và xử lý một request tại một thời điểm. Agent chạy trong thư mục tạm, không có tools/MCP/skills/plugins; không đọc source repo hay dùng endpoint riêng. Mỗi request dùng phiên mới. Cấu hình Render không thể trỏ localhost về máy Mac: cần CLI trên máy backend hoặc bridge cùng host; phiên bản này không hỗ trợ bridge Internet.

## Điều tiết và tiếp tục job

- RPM/TPM dùng cửa sổ 60 giây; RPD reset lúc nửa đêm America/Los_Angeles, kể cả đổi giờ mùa hè. TPM là ước lượng bảo thủ từ kích thước đầu vào; phản hồi 429 của Google vẫn có quyền quyết định.
- SQLite `data/gemini_quota.sqlite3` giữ bộ đếm qua restart và chia sẻ giữa các worker trên cùng volume. Các bản app dùng volume độc lập không chia sẻ bộ đếm. Docker Compose đã gắn volume `/app/data`.
- Job hiển thị “đang chờ quota” và thời điểm thử lại; vẫn hủy được. Antigravity thiếu giờ reset chính xác thì kiểm tra lại sau 5 giờ; giới hạn tuần có thể làm phải chờ tiếp. Đây không phải cam kết được cấp lại quota sau đúng 5 giờ.
- Job đang chạy giữ snapshot cấu hình. Khi phục hồi sau restart, app từ chối tiếp tục nếu chế độ đã đổi, để tránh job free tiếp tục thành paid. Cần khôi phục chế độ cũ trước khi chạy lại. Các thay đổi key/hạn mức trong cùng chế độ áp dụng khi job được khởi tạo lại.
- Job chờ vẫn chiếm một slot xử lý trong bộ điều phối hiện tại. Có thể hủy để nhường slot và chạy lại với cache đoạn đã lưu; không cam kết thời gian hoàn thành sách theo số trang.
- Free/Antigravity dùng EPUB, DOCX, TXT, Markdown và PDF có lớp văn bản. PDF scan cần OCR cục bộ trước; app không tự gọi Vision API trả phí. Đường managed API hiện chỉ hỗ trợ nội dung text.
- Số tiền `0` ở Free/Antigravity là **ước tính phí Gemini API của tuyến đã chọn**, không tính thuê bao Pro hay AI credits bên Antigravity. Sai khai báo billing hoặc bật overages có thể phát sinh phí ngoài số này.

## Nguồn và mức xác minh

- [Gemini API rate limits](https://ai.google.dev/gemini-api/docs/rate-limits): quota theo project, các loại giới hạn, reset Pacific, hạn mức không được bảo đảm.
- [Gemini API billing](https://ai.google.dev/gemini-api/docs/billing/): trạng thái Free/Paid và Cloud Billing.
- [Google AI Pro benefits](https://support.google.com/googleone/answer/14534406?hl=en): quyền lợi thuê bao, điều kiện Developer Program/credits.
- [Antigravity plans](https://antigravity.google/docs/plans): chu kỳ 5 giờ, trần tuần, AI Credit Overages.
- [AGY headless protocol](https://antigravity.google/docs/cli/headless/), [custom agents](https://antigravity.google/docs/subagents/): tích hợp CLI và giới hạn khả năng agent.

Đã kiểm tra giao thức bằng executable giả, điều tiết quota, bí mật cấu hình, API và UI bằng test offline. Chưa gọi Google/Antigravity bằng tài khoản thật trong lượt triển khai này; chưa xác minh quota, chi phí, tốc độ hoặc chất lượng dịch thực tế của từng tài khoản. Phải cấu hình tài khoản và chạy thử trước khi giao cả cuốn sách.
