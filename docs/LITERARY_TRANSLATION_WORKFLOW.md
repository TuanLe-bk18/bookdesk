# Dịch và biên tập tiểu thuyết Anh–Việt

## Phạm vi thay đổi

Áp dụng cho `api/aps_v2_router.py → api/aps_v2_service.py → core_v2/orchestrator.py`,
và các renderer AST dùng chung. Đây là thay đổi source trong checkout
checkout hiện tại; không cài app, đổi cấu hình đang
chạy, sửa job cũ hoặc dịch lại sách. Không dùng OpenAI inference API để biên tập.

### Nhập và giữ cấu trúc EPUB

- `api/services/epub_text.py` đọc container, manifest và **OPF spine**, bỏ head,
  CSS và navigation khỏi phần văn bản. Không dùng thứ tự tệp trong ZIP.
- Giữ đoạn, heading (kể cả heading bọc bởi thẻ anchor), ngắt phần và các span
  nghiêng/đậm/gạch bỏ. Hỗ trợ thẻ semantic, inline style và CSS class đơn giản;
  không phải trình duyệt CSS đầy đủ. Không giữ hình ảnh/bố cục trang như bản gốc.
- Không giải nén ra filesystem hay tải tài nguyên từ mạng; EPUB hỏng báo lỗi
  rõ ràng, không đọc byte ZIP như văn bản thay thế.
- EPUB được đánh dấu `source_format` để bỏ qua bộ dọn header/footer dành cho
  PDF. Tránh xóa nhầm tiêu đề phần lặp trong tiểu thuyết.
- Chunker giữ phần mở đầu ngắn và ranh giới phần. Bộ xuất giữ strike tới EPUB,
  DOCX/PDF; DOCX đọc lại được strike. EPUB tách theo cấp heading cao nhất có
  trong tài liệu. Kiểu sách không ép toàn bộ blockquote thành chữ nghiêng.

### Bản nháp Gemini

- Prompt văn học EN→VI riêng: cú pháp Việt, nhịp câu, điểm nhìn, mỉa mai, mức độ
  tục, xưng hô theo bằng chứng; không tự gán phương ngữ Việt hoặc thêm tình tiết.
- Kiểm tra người hỏi/người được hỏi, chủ thể/đối tượng, quan hệ gia đình, phạm vi
  nhấn mạnh; phân biệt ngữ cảnh tham khảo với phần cần dịch.
- Khi `LITERARY_QUALITY_ENABLED=false`, profile `novel` có lượt chỉnh câu tự động bằng model đang chọn trong phạm
  vi bước chỉnh lúc ghép của app cũ: từ 4 chunk và tổng bản dịch ≤15.000 ký tự.
  Lượt này nhận cả nguyên tác, bản dịch, DNA và glossary; trả lại từng chunk có ID.
  Nếu lỗi, thiếu/đảo chunk, cắt cụt, sai ngôn ngữ hoặc lệch cấu trúc/độ dài quá mức,
  giữ bản dịch trước chỉnh. Kiểm tra này không chứng minh độ trung thành ngữ nghĩa.
- Sau đó ghép nguyên văn các chunk đã chấp nhận; xuất sách, kiểm tra và gói biên
  tập dùng cùng bản dịch. ChatGPT web là bước biên tập bổ sung, không bắt buộc.
  Trong chế độ này, tiểu thuyết dài không có lượt biên tập tự động toàn sách.
  Với tài liệu đủ điều kiện chỉnh, số lượt giữ nguyên nhưng token đầu vào tăng
  do có thêm nguyên tác; chưa đo chi phí/thời gian thực tế của lượt song ngữ.
- Bản novel rỗng, cắt cụt hoặc bị nhận diện sai ngôn ngữ sau retry sẽ báo lỗi.
  Bộ nhận diện ngôn ngữ là heuristic; đoạn rất ngắn có thể là `unknown`.
- Cache phân biệt prompt thực, DNA, glossary, ngữ cảnh, model và mức thinking.
  Không ghi kết quả fallback dưới khóa model trước đó. Các cache cũ thiếu ngữ
  cảnh sẽ không được tái sử dụng trên đường mới; không xóa cache cũ.
- Model riêng của job vẫn giữ mức thinking và luồng duyệt fallback hiện có.
  Preflight kiểm lựa chọn cụ thể. Gemini 3.7/3.8 không nhận `temperature` trên
  đường request OpenAI-compatible, bao gồm tên model có tiền tố Vertex `google/`.

## Biên tập bằng ChatGPT Chat web

Job **mới** được xác định là novel, EN→VI sẽ tự xuất thêm gói `editorial`.
Trong trang chi tiết job, chọn **Gói biên tập song ngữ · ChatGPT web**.
Gói ZIP dùng endpoint download và kiểm quyền chủ job sẵn có. Không cần kết nối
Local Knowledge để tải hoặc upload từng phần vào ChatGPT.

```text
editorial-.../
  manifest.json          # Thứ tự, chunk gốc, word count, SHA-256, trạng thái nháp
  README.md              # Cách làm và yêu cầu duyệt
  style-guide.md         # DNA/glossary máy trích, cần phân biệt với quyết định duyệt
  decisions.md           # Xưng hô, quan hệ, thuật ngữ; dẫn chứng và trạng thái duyệt
  review-progress.csv    # Theo dõi từng đơn vị, model/thinking/thời gian/câu hỏi
  packets/00001.md       # Yêu cầu + nguồn + bản Việt + ngữ cảnh, upload từng file
  source/00001.md        # Nguồn tham chiếu, không sửa
  draft/00001.md         # Bản Gemini, không sửa
  manuscript/00001.md    # Chỉ lưu phần bản dịch đã sửa tại đây
```

Gói ghép các chunk liền nhau, nhắm 1.200 từ và tối đa 1.500 từ nguyên tác mỗi
đơn vị, giữ điểm bắt đầu phần/chương. Không tự cắt một chunk lớn vì không thể
đoán vị trí tương ứng trong bản Việt: chunk quá cỡ được đánh dấu trong manifest.
Đơn vị đầu/cuối phần có thể ngắn hơn. Đây là nhóm chunk có căn chỉnh nguồn,
không phải công cụ tự hiểu và phân đoạn cảnh theo cốt truyện.

Thực hiện **một lượt biên tập song ngữ**, trong đó tự kiểm nghĩa, văn phong và
định dạng trước khi trả lời. Các lượt tiếp theo chỉ dành cho chỗ còn nghi vấn.
Bảng nhận xét phải phản ánh thay đổi trước/sau thật, không tự nhận công cho
chi tiết đã có ở bản Gemini. Không mặc định mọi thay từ là sửa một lỗi nghĩa.

Gửi kèm `decisions.md` mới nhất khi mở chat khác. Packet là bản chụp tại thời
điểm xuất gói; không tự cập nhật theo những quyết định người dùng sửa về sau.
Nếu dùng Local Knowledge, đọc đủ nguồn/bản nháp và chỉ sửa manuscript theo
hợp đồng Editor của connector; source/manifest nên giữ quyền đọc.

Sau khi người đọc song ngữ duyệt, ghép bản Markdown mới mà không gọi model:

```bash
venv/bin/python scripts/assemble_editorial.py /path/to/editorial-bundle /path/to/reviewed.md
```

Lệnh kiểm đủ ID, thứ tự, hash nguồn/bản nháp, symlink và bản sửa không rỗng;
không ghi đè output. Nó **không chứng minh dịch đúng, không tự xác nhận đã duyệt,
không tự nhập lại job hoặc thay EPUB cũ**. Bản Markdown là bản thảo trung gian
để xuất bản qua renderer. Job cũ chưa có gói không được tự tạo gói từ bản Việt
đơn lẻ, vì thiếu ánh xạ nguồn đáng tin cậy.

## Bằng chứng và giới hạn

Hai lượt ChatGPT do người dùng chạy trước đợt sửa code: Sol 5.6 / High,
1.330 từ khoảng 2 phút và 1.369 từ hơn 1 phút. Có cải thiện cụ thể nhưng vẫn
còn lỗi/điểm cần sửa; đây không phải kết quả đánh giá prompt mới hoặc quota Plus.
Không chạy thêm benchmark hay provider thật trong đợt triển khai này.

Kiểm tra cục bộ trên EPUB nguồn: thứ tự các phần đúng, giới thiệu
tác giả ở cuối, giữ 13 span gạch bỏ, 4 heading, không mất ký tự nội dung qua
chia chunk (so sánh bỏ khoảng trắng); source SHA-256 không đổi. Các mục EPUB
không có heading được giữ ranh giới bằng ngắt phần, không khôi phục một-một
35 tệp spine gốc. Chưa khẳng định dàn trang trùng sách xuất bản.

Kiểm chứng code dùng fixture tổng hợp, client giả, thư mục tạm và DB/mock:
spine đảo thứ tự ZIP, inline/CSS, thiếu file, mixed body, cache/context/thinking,
fallback, novel assembly, bundle/packet/CLI integrity, ZIP/ownership download,
EPUB/DOCX round-trip, và TypeScript. Không dùng nội dung sách làm fixture repo.
Các cảnh báo hiện có từ cấu hình secret phát triển và thư viện SWIG được giữ
riêng với kết quả test; không thay credential/cấu hình trong đợt này.

Kết quả ngày 2026-09-26: **232 test liên quan passed, 6 warnings**; frontend
`tsc --noEmit --incremental false` passed; `git diff --check` passed. Chạy test
với `venv/bin/python -m pytest ... --confcutdir=tests/unit -o addopts='' -q`;
đây là suite chọn theo phạm vi thay đổi, không phải toàn bộ suite của repo.

Bổ sung khôi phục lượt chỉnh câu song ngữ: **71 test passed, 6 warnings** trong
`test_literary_translation.py`, `test_literary_workflow.py`, `test_repair_pass.py`,
`test_semantic_repair.py`; `git diff --check` passed. Bao gồm giới hạn số lượt,
fallback giữ bản cũ, căn chỉnh chunk và cùng bản sửa tới render/verifier/handoff.
Đây là test offline, chưa đánh giá văn phong bằng model thật hay restart app.

## Đợt ưu tiên: kiểm tra ngữ nghĩa và repair

- Hai verifier nhận cặp chunk đầy đủ, không cắt riêng 2.000 ký tự mỗi ngôn ngữ.
  Nếu một bên vượt 24.000 ký tự, để `unverified` và không gọi model trên mẫu cắt.
- Semantic verdict có ba trạng thái: đạt, có lỗi, chưa xác minh. Lỗi provider,
  phản hồi cắt cụt hoặc JSON không hợp lệ không còn được coi là đúng nghĩa.
- Lấy mẫu semantic trải đều toàn sách trong giới hạn số lượt đang cấu hình.
  Repair nhận lỗi cụ thể và bản dịch trước sửa; bản sửa ngữ nghĩa chỉ được nhận
  và ghi cache khi kiểm tra lại kết luận faithful, cùng kiểm tra cấu trúc hiện có.
- Verifier cuối trả `quality_level=unverified`, `quality_score=null` khi kiểm tra
  mẫu chưa hoàn tất; lưu số chunk thử kiểm tra, kiểm tra thành công và tổng số.
  Chấm điểm mẫu không chứng minh chất lượng toàn sách hay chuẩn xuất bản.
- Không đổi cấu hình runtime: semantic repair vẫn mặc định tắt theo settings;
  verifier cuối và repair cấu trúc tiếp tục theo cấu hình hiện có. Số lượt kiểm
  tra được giữ giới hạn; lượng token mỗi lượt tăng khi đọc đủ cặp chunk.
- Kiểm thử offline bao phủ dữ liệu cuối đoạn, cặp EN–VI khác độ dài, JSON lỗi,
  mất kết nối, kết quả cắt cụt, lấy mẫu cuối sách, feedback vào repair, từ chối
  cache khi kiểm tra lại chưa xác minh, pipeline novel/auto và API score null.

## Hoàn thiện ngày 2026-09-27: chế độ chất lượng cho sách dài

`LITERARY_QUALITY_ENABLED=true` là mặc định mới trong source, chỉ áp dụng khi
profile thực tế là `novel`, EN→VI (kể cả Auto nhận diện thành novel). Các job mới
sau khi backend nạp code sẽ chạy:

```text
Đọc từng phần toàn sách, trích hồ sơ có dẫn chứng
→ Gemini dịch với hồ sơ liên quan và glossary
→ Gemini biên tập song ngữ từng chunk
→ kiểm tra đủ nguyên tác/bản sửa, nhận hoặc giữ bản trước
→ ghép, xuất sách + gói ChatGPT + báo cáo
```

- Mỗi quan sát/thuật ngữ máy trích phải có trích đoạn tồn tại trong chunk nguồn;
  vẫn là đề xuất, không phải quyết định đã duyệt. Không tự dùng tiết lộ tương lai
  để giải thích lại đoạn trước. Xung đột thuật ngữ được ghi riêng để duyệt.
- Glossary người dùng được tải đầy đủ, rồi chọn mục liên quan cho từng chunk;
  không giới hạn ở 6.000 ký tự đầu. Glossary đã duyệt ưu tiên hơn đề xuất máy.
- Biên tập có nguồn, bản nháp, ngữ cảnh EN/VI trước–sau và quyết định theo phạm
  vi chunk. Cả bản giữ nguyên cũng được kiểm tra nghĩa. Nếu bản giữ nguyên bị
  xác định sai nghĩa nghiêm trọng, thử một lượt repair có feedback rồi kiểm lại.
- Lượt biên tập lỗi/không qua kiểm tra giữ bản trước và ghi trạng thái cần duyệt.
  `first-draft/` trong gói giữ bản trước biên tập; `draft/` là bản app đã chấp nhận.
- `book-context.json`, `editing-progress.json`, `consistency-report.json` đi kèm
  gói. Rà nhất quán dựa trên quy tắc chỉ gợi ý chỗ cần đọc lại, không chứng nhận
  đã đúng mọi đại từ, quan hệ hay giọng văn.

### Chi phí và tiếp tục khi gián đoạn

Với N chunk chưa có cache, thường có khoảng N lượt trích hồ sơ + N lượt dịch +
N lượt biên tập + N lượt kiểm nghĩa, ngoài DNA/verifier cuối và retry/repair khi
cần. Đây là số lượt theo thiết kế, không phải đo latency hoặc giá tiền thực tế.
Tắt `LITERARY_QUALITY_ENABLED` để quay về ngân sách lượt chỉnh cũ. Không tự gọi
ChatGPT web hay OpenAI API riêng; các lượt tự động dùng client/model của job.

Checkpoint nằm tại `outputs/v2/.literary/<source_hash>/`; DNA và bản dịch cũng
được cache. Model/thinking, nguyên tác, bản nháp, glossary, ngữ cảnh hoặc quyết
định liên quan thay đổi thì phần tương ứng không dùng lại cache cũ. Chỉ lưu kết
quả biên tập đã được kiểm tra chấp nhận; lỗi được thử lại khi chạy tiếp. Tiến độ
được lưu sau từng chunk. Job restart giữ model/thinking và template đã chọn.

### Quyết định xưng hô/giọng kể đã duyệt

Trong `decisions.json` của gói, thêm quy tắc theo mẫu (chỉ số chunk bắt đầu từ 0):

```json
{
  "source_hash": "GIU_NGUYEN_HASH_TRONG_GOI",
  "decisions": [{
    "status": "approved",
    "evidence_chunk": 12,
    "quote": "TRICH_NGUYEN_VAN_CO_TRONG_CHUNK_12",
    "start_chunk": 12,
    "end_chunk": 30,
    "rule": "Quy ước xưng hô và hoàn cảnh áp dụng đã được người biên tập duyệt."
  }]
}
```

Dùng công cụ local để kiểm tra và áp dụng; không gọi model hoặc sửa sách cũ:

```bash
venv/bin/python scripts/update_book_decisions.py outputs/v2/.literary/<source_hash> /path/decisions.json --check
venv/bin/python scripts/update_book_decisions.py outputs/v2/.literary/<source_hash> /path/decisions.json
```

Công cụ kiểm hash/quote/phạm vi, lưu lịch sử và báo chunk bị ảnh hưởng. Các lần
dịch tiếp theo dùng quyết định mới; cache của prompt bị ảnh hưởng tự mất hiệu lực.
Quyết định trong file Markdown chỉ để trao đổi; engine đọc JSON đã áp dụng.

### Nhập bản ChatGPT trong app

1. Tải gói biên tập của job mới, gửi từng packet cho ChatGPT web.
2. Lưu bản sửa vào `manuscript/ID.md`; giữ nguyên `source/` và `draft/`.
3. Nén lại cả gói ZIP. Trong chi tiết job, chọn **Nhập ZIP đã biên tập**.
4. App đối chiếu source/draft với bản gốc trên server, ráp theo thứ tự server,
   rà nhất quán toàn bản thảo và tạo bản EPUB, Markdown, Word nếu renderer khả dụng,
   kèm báo cáo JSON. Mỗi lần nhập có phiên bản riêng, giữ tất cả bản gốc.

Nhập ZIP không gọi model. ZIP khác sách, thiếu/thay nguồn, thiếu/thêm đoạn, path
không an toàn hoặc vượt giới hạn bị từ chối. ZIP từ Finder có thư mục bao ngoài
và metadata macOS được hỗ trợ. Giới hạn: 75 MB nén, 200 MB giải nén, 20.000 file,
8 MB/file. File quyết định/style trong ZIP nhập không tự cập nhật engine; áp dụng
quyết định bằng công cụ trên. Nội dung biên tập không tự được coi là đã duyệt xuất bản.

Gói cũ chỉ có EPUB dịch và không có nguồn/căn chỉnh vẫn không đủ để nhập theo
luồng này. Không tự thay hoặc dịch lại sách đã hoàn tất trước đợt sửa.
Đã xác minh các chỉnh sửa có sẵn ngoài phạm vi và hash hai EPUB không thay đổi.

Job `complete`, điểm verifier và hash gói đều không đồng nghĩa đã đạt chất
lượng xuất bản. Xưng hô xuyên sách, tính trung thành và nhịp văn vẫn cần duyệt.

### Kiểm chứng tích hợp ngày 2026-09-27

- PASS: 372 test thuộc 26 module unit liên quan đến book quality, editorial
  import, văn học, EPUB, semantic verification/repair, cache/context/glossary/TM,
  chunking, rendering và job repository. Chạy bằng `venv/bin/python -m pytest`
  với `--confcutdir=tests/unit -o addopts='' -q --tb=short`.
- Test import dùng renderer EPUB thật, kiểm tra chữ nghiêng và gạch xóa trong
  nội dung EPUB; các test gọi model dùng mock, không phát sinh lượt dịch trả phí.
- PASS: frontend `tsc --noEmit --incremental false`; `git diff --check`.
- Còn 6 cảnh báo môi trường sẵn có: secret phát triển mặc định và SWIG
  deprecation. Không có test thất bại.
- Đây là bằng chứng ở mã nguồn và kiểm tra cục bộ. Chưa khởi động lại backend,
  kiểm tra giao diện trình duyệt, dịch lại sách hay đo chất lượng/chi phí
  với provider thật cho phiên bản này.
