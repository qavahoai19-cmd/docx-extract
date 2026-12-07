"""Assemble the latest standalone notebook; do not publish anything."""
import ast
import json
from pathlib import Path

root = Path(__file__).resolve().parents[1]
tree = ast.parse((root/'colab_ocr_server/ocr_logic.py').read_text(encoding='utf-8'))
adapter = ast.unparse(next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'adapt_infer_dtype'))
header = '''# Kaggle: INPUT_FOLDER / INPUT_NAME are supplied by the file-selection UI.
import os, sys, subprocess, shutil, types, time
from pathlib import Path
environment_started = time.perf_counter()
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
import importlib.metadata
requirements = {"transformers":"4.46.3", "tokenizers":"0.20.3", "Pillow":None, "numpy":None, "pymupdf":None, "requests":None, "lxml":None, "einops":None, "addict":None, "easydict":None, "accelerate":None, "olefile":None}
missing = []
for package, version in requirements.items():
    try:
        installed = importlib.metadata.version(package)
        if version and installed != version: missing.append(package+"=="+version)
    except importlib.metadata.PackageNotFoundError:
        missing.append(package+("=="+version if version else ""))
if missing:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", *missing], check=True)
if not shutil.which("pandoc") or not shutil.which("soffice"):
    environment = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    subprocess.run(["apt-get", "-qq", "update"], check=True, env=environment)
    subprocess.run(["apt-get", "-qq", "install", "-y", "pandoc", "libreoffice-core", "libreoffice-writer", "libreoffice-impress"], check=True, env=environment)
if not Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf").is_file():
    subprocess.run(["apt-get", "-qq", "update"], check=True)
    subprocess.run(["apt-get", "-qq", "install", "-y", "fonts-dejavu-core"], check=True)
import torch
if not shutil.which("tesseract"):
    subprocess.run(["apt-get", "-qq", "update"], check=True)
    subprocess.run(["apt-get", "-qq", "install", "-y", "tesseract-ocr"], check=True)
if not torch.cuda.is_available():
    raise RuntimeError("Bật GPU trong Kaggle trước khi chạy model OCR.")
print("GPU:", torch.cuda.get_device_name(0), flush=True)
environment_seconds = time.perf_counter()-environment_started
'''
footer = '''
# Reuse one loaded model across button clicks in this runtime.
runtime = sys.modules.setdefault("_hybrid_ocr_runtime", types.ModuleType("_hybrid_ocr_runtime"))
if getattr(runtime, "revision", None) != "corpus-20261207-v6":
    previous_reader = getattr(runtime, "reader", None)
    runtime.reader = SuppliedModelOCR(adapt_infer_dtype)
    if previous_reader is not None:
        runtime.reader.model = previous_reader.model
        runtime.reader.tokenizer = previous_reader.tokenizer
    runtime.revision = "corpus-20261207-v6"
if INPUT_NAME == "__ALL_INPUT__":
    files = sorted(p for p in Path("/kaggle/input").rglob("*.docx") if not p.name.startswith("~$"))
else:
    files = [Path(INPUT_FOLDER) / INPUT_NAME]
if not files or any(not p.is_file() for p in files):
    raise FileNotFoundError("Chưa chọn được file DOCX hợp lệ.")
job = Path("/kaggle/working/hybrid-results") / str(time.time_ns())
results = audit_corpus(files, job, prepare_linked_images, runtime.reader)
print_original_timing(results)
FINAL_PATH = Path(results[0]["folder"]) / "final.md" if len(results) == 1 else None
print("Đã xử lý:", len(results), "đề; báo cáo:", job / "report.json")
print("OCR trả chữ không tự chứng minh đã đọc đúng; đối chiếu chữ/công thức với ảnh đi kèm.")
if FINAL_PATH is not None and FINAL_PATH.exists():
    from IPython.display import Markdown, HTML, display
    import base64
    encoded = base64.b64encode(FINAL_PATH.read_bytes()).decode("ascii")
    display(HTML('<a download="final.md" href="data:text/markdown;charset=utf-8;base64,' + encoded + '">Tải Markdown của lần chạy này</a>'))
    bundle = base64.b64encode(portable_exam_bundle(FINAL_PATH, job/"report.json")).decode("ascii")
    display(HTML('<a download="ket-qua-kem-anh.zip" href="data:application/zip;base64,' + bundle + '">Tải đề kèm ảnh (ZIP, không phụ thuộc phiên Kaggle)</a>'))
    display(HTML(exam_preview_html(FINAL_PATH)))
'''
source = header + '\n' + (root/'kaggle_ocr/linked_image_input.py').read_text(encoding='utf-8') + '\n' + (root/'kaggle_ocr/vector_fonts.py').read_text(encoding='utf-8') + '\n' + (root/'src/docx_extract/mathnative.py').read_text(encoding='utf-8') + '\n' + (root/'kaggle_ocr/chart_reader.py').read_text(encoding='utf-8') + '\n' + (root/'kaggle_ocr/docx_ocr_pipeline.py').read_text(encoding='utf-8') + '\n' + adapter + '\n' + footer
compile(source, 'pipeline', 'exec')
path = root/'kaggle_ocr/docx_exam_reader.py'
path.write_text(source, encoding='utf-8')
nb_path = path.with_suffix('.ipynb')
nb = json.loads(nb_path.read_text(encoding='utf-8'))
nb['cells'][1]['source'] = ['PIPELINE_SOURCE = ' + repr(source) + '\n']
ui = ''.join(nb['cells'][2]['source'])
if 'if input_select.value is None and files:' not in ui:
    ui = ui.replace('input_select.options = [(str(p.relative_to(folder)), str(p)) for p in files]', 'input_select.options = [(str(p.relative_to(folder)), str(p)) for p in files]\n    if input_select.value is None and files:\n        input_select.value = str(files[0])')
if 'run_all_button' not in ui:
    ui = ui.replace('output = widgets.Output()', 'run_all_button = widgets.Button(description="Đọc tất cả Input", button_style="warning")\noutput = widgets.Output()')
    ui = ui.replace('run_button.disabled = not bool(input_select.value if is_input else uploader.value)', 'run_button.disabled = not bool(input_select.value if is_input else uploader.value)\n    run_all_button.disabled = not bool(input_select.options)\n    run_all_button.layout.display = "" if is_input else "none"')
    ui = ui.replace('p.suffix.lower() == ".docx")', 'p.suffix.lower() == ".docx" and not p.name.startswith("~$"))')
    ui = ui.replace('def run_selected(_):', 'def run_selected(_, all_inputs=False):')
    ui = ui.replace('uploader, run_button]', 'uploader, run_button, run_all_button]')
    ui = ui.replace('if source_choice.value == "input":', 'if all_inputs:\n                selected = Path("/kaggle/input/__ALL_INPUT__")\n            elif source_choice.value == "input":')
    ui = ui.replace('run_button.on_click(run_selected)', 'run_button.on_click(run_selected)\nrun_all_button.on_click(lambda event: run_selected(event, all_inputs=True))')
    ui = ui.replace('uploader, run_button, output]', 'uploader, run_button, run_all_button, output]')
compile(ui, 'ui', 'exec')
nb['cells'][2]['source'] = ui.splitlines(keepends=True)
nb['cells'][0]['source'] = ['# Đọc đề thi trên Kaggle\nBật GPU và Internet, Run All, rồi chọn file từ Input hoặc máy tính. Nút **Đọc tất cả Input** chạy cả bộ. Ảnh được chuyển sang PNG trước khi gọi DeepSeek-OCR; báo cáo `report.json` lưu trạng thái từng ảnh. Kết quả cần đối chiếu với ảnh, không mặc định OCR luôn đúng.\n']
nb_path.write_text(json.dumps(nb, ensure_ascii=False, indent=1), encoding='utf-8')
print('Standalone pipeline and Input/upload/all-Input UI updated')
