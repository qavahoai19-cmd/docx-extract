# Clone và chạy notebook

```bash
git clone https://github.com/qavahoai19-cmd/docx-extract.git
cd docx-extract
```

## Đọc đề thi trên Kaggle

Import [docx_exam_reader.ipynb](kaggle_ocr/docx_exam_reader.ipynb) vào Kaggle bằng **File → Import Notebook → Upload**.

1. Bật **Internet** và chọn **GPU T4/P100** trong cài đặt notebook.
2. Chạy **Run All** để tạo giao diện.
3. Chọn **Kaggle Input** (file DOCX đã gắn vào notebook) hoặc **Tải từ máy**.
4. Bấm **Chạy OCR**, hoặc **Đọc tất cả Input** để đọc cả bộ DOCX. Kết quả mỗi lượt nằm trong `/kaggle/working/hybrid-results/<lượt-chạy>/`; dùng nút tải ZIP kèm ảnh để lưu đủ đề.

Toàn bộ pipeline nằm sẵn trong biến `PIPELINE_SOURCE` của notebook. Không cần tải thêm file Python vào Kaggle. [docx_exam_reader.py](kaggle_ocr/docx_exam_reader.py) là bản code xuống dòng để đọc; `INPUT_FOLDER` và `INPUT_NAME` được giao diện truyền khi chạy. Bộ xử lý nằm tại [docx_ocr_pipeline.py](kaggle_ocr/docx_ocr_pipeline.py). Để tạo lại notebook từ mã nguồn, chạy `python kaggle_ocr/build_docx_exam_reader.py` tại thư mục project.

Bản này dùng DeepSeek-OCR khi cần, ưu tiên giải mã MathType/OLE và ký tự có vị trí trong WMF. Chỉ chuyển ảnh cần OCR sang PNG; có Tesseract dự phòng. LaTeX trong URL công thức được khôi phục theo vị trí; ảnh liên kết không truy cập được vẫn được đánh dấu thiếu. Kết quả đối chiếu ở `review.md` và `report.json`. Bảng do model tự suy diễn không được dùng thay đồ thị; bộ đo pixel hiện chỉ hỗ trợ một số đồ thị xanh có nhãn trục rõ và trả tọa độ xấp xỉ. Xem [hướng dẫn chi tiết](kaggle_ocr/README.md).

Đã chạy trực tiếp trên Kaggle với `de-thi-de-theo-ma-tran-de-so-2.docx`: 35 vị trí ảnh liên kết, 24 công thức khôi phục từ URL, 11 ảnh chưa truy cập được, không mất token vị trí. Các công thức ở câu 3, 4 và 10 đã xuất hiện; dấu `<` ở câu 10 có trong URL nhưng thiếu trong mô tả Word nên được đánh dấu cần đối chiếu. Máy chủ MinIO trả `403 AccessDenied` khi kiểm tra một ảnh từ máy local; bản sửa không thể khôi phục dữ liệu ảnh bị từ chối truy cập. Đã qua ba kiểm tra về vị trí công thức, ảnh lỗi và ảnh lặp; đây chưa phải xác nhận độ chính xác toàn bộ OCR bằng model.

## Colab — notebook riêng

Mở [docx_ocr_colab.ipynb](colab_ocr_server/docx_ocr_colab.ipynb) trong Google Colab.

1. Muốn dùng model OCR ảnh/công thức, chọn runtime **T4/L4 GPU** và đổi **`USE_GPU = True`** trong ô cấu hình đầu tiên.
2. Chạy các ô từ trên xuống; model nạp và warm-up trước khi báo sẵn sàng.
3. Chọn file bằng giao diện cuối notebook.

Notebook Colab mặc định `USE_GPU = False`: chế độ CPU đọc dữ liệu Word, giữ ảnh và OCR chữ bằng Tesseract; không chạy model OCR công thức ảnh. Đây là pipeline riêng, khác bản Kaggle theo code được cung cấp ở trên.

Cả hai notebook chứa code bên trong, cài thư viện trong runtime và không cần môi trường Python local để chạy trên Kaggle/Colab. Cần kết nối Internet và tài nguyên runtime phù hợp. Thời gian nạp model chưa phản ánh thời gian đọc một đề; chạy xong không tự chứng minh nội dung đã đọc đúng.
