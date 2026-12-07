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

Bản này giữ logic code người dùng cung cấp, chỉ khôi phục cú pháp bị lỗi khi chuyển tin nhắn và thêm giao diện chọn file. Không phải bản đã sửa mọi lỗi nhận dạng. Đã kiểm tra cú pháp và hai luồng chọn file với pipeline giả lập; chưa xác nhận toàn bộ OCR bằng model thật. Kiểm tra trực tiếp trên Kaggle cho thấy file DOCX có 35 ảnh liên kết bên ngoài bị Pandoc bỏ mất; ảnh không nhúng trong DOCX có thể làm đầu ra thiếu công thức dù chương trình báo hoàn thành. Một liên kết thử tải bị timeout. Chưa sửa lỗi này trong bản code được cung cấp.

## Colab — notebook riêng

Mở [docx_ocr_colab.ipynb](colab_ocr_server/docx_ocr_colab.ipynb) trong Google Colab.

1. Muốn dùng model OCR ảnh/công thức, chọn runtime **T4/L4 GPU** và đổi **`USE_GPU = True`** trong ô cấu hình đầu tiên.
2. Chạy các ô từ trên xuống; model nạp và warm-up trước khi báo sẵn sàng.
3. Chọn file bằng giao diện cuối notebook.

Notebook Colab mặc định `USE_GPU = False`: chế độ CPU đọc dữ liệu Word, giữ ảnh và OCR chữ bằng Tesseract; không chạy model OCR công thức ảnh. Đây là pipeline riêng, khác bản Kaggle theo code được cung cấp ở trên.

Cả hai notebook chứa code bên trong, cài thư viện trong runtime và không cần môi trường Python local để chạy trên Kaggle/Colab. Cần kết nối Internet và tài nguyên runtime phù hợp. Thời gian nạp model chưa phản ánh thời gian đọc một đề; chạy xong không tự chứng minh nội dung đã đọc đúng.
