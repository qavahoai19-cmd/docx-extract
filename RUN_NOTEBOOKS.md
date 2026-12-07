# Clone và chạy notebook

```bash
git clone https://github.com/qavahoai19-cmd/docx-extract.git
cd docx-extract
```

## Kaggle — code được cung cấp và nút chọn file

Import [hybrid_supplied_input.ipynb](kaggle_ocr/hybrid_supplied_input.ipynb) vào Kaggle bằng **File → Import Notebook → Upload**.

1. Bật **Internet** và chọn **GPU T4/P100** trong cài đặt notebook.
2. Chạy **Run All** để tạo giao diện.
3. Chọn **Kaggle Input** (file DOCX đã gắn vào notebook) hoặc **Tải từ máy**.
4. Bấm **Chạy OCR**. Kết quả ghi vào `/kaggle/working/ocr_output/final.md`.

Toàn bộ pipeline nằm sẵn trong biến `PIPELINE_SOURCE` của notebook. Không cần tải thêm file Python vào Kaggle. [hybrid_supplied_input.py](kaggle_ocr/hybrid_supplied_input.py) là bản code xuống dòng để đọc; hai dòng `INPUT_FOLDER` và `INPUT_NAME` được giao diện truyền khi chạy.

Bản này giữ model và luồng OCR được cung cấp, bổ sung giao diện chọn file và xử lý ảnh liên kết ngoài trước Pandoc. LaTeX trong URL công thức được khôi phục đúng vị trí, sau bước làm sạch để tránh sửa nhầm ký hiệu. Ảnh tải được sẽ nhúng vào DOCX tạm để đưa tiếp vào luồng OCR. Nếu chỉ có mô tả Word thì đánh dấu chưa xác minh; nếu không lấy được nội dung thì giữ dấu báo thiếu tại vị trí ảnh. Xem `input-quality.json` để biết từng trường hợp.

Đã chạy trực tiếp trên Kaggle với `de-thi-de-theo-ma-tran-de-so-2.docx`: 35 vị trí ảnh liên kết, 24 công thức khôi phục từ URL, 11 ảnh chưa truy cập được, không mất token vị trí. Các công thức ở câu 3, 4 và 10 đã xuất hiện; dấu `<` ở câu 10 có trong URL nhưng thiếu trong mô tả Word nên được đánh dấu cần đối chiếu. Máy chủ MinIO trả `403 AccessDenied` khi kiểm tra một ảnh từ máy local; bản sửa không thể khôi phục dữ liệu ảnh bị từ chối truy cập. Đã qua ba kiểm tra về vị trí công thức, ảnh lỗi và ảnh lặp; đây chưa phải xác nhận độ chính xác toàn bộ OCR bằng model.

## Colab — notebook riêng

Mở [docx_ocr_colab.ipynb](colab_ocr_server/docx_ocr_colab.ipynb) trong Google Colab.

1. Muốn dùng model OCR ảnh/công thức, chọn runtime **T4/L4 GPU** và đổi **`USE_GPU = True`** trong ô cấu hình đầu tiên.
2. Chạy các ô từ trên xuống; model nạp và warm-up trước khi báo sẵn sàng.
3. Chọn file bằng giao diện cuối notebook.

Notebook Colab mặc định `USE_GPU = False`: chế độ CPU đọc dữ liệu Word, giữ ảnh và OCR chữ bằng Tesseract; không chạy model OCR công thức ảnh. Đây là pipeline riêng, khác bản Kaggle theo code được cung cấp ở trên.

Cả hai notebook chứa code bên trong, cài thư viện trong runtime và không cần môi trường Python local để chạy trên Kaggle/Colab. Cần kết nối Internet và tài nguyên runtime phù hợp. Thời gian nạp model chưa phản ánh thời gian đọc một đề; chạy xong không tự chứng minh nội dung đã đọc đúng.
