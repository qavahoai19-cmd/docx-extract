"""Audit every DOCX image occurrence and run the supplied OCR model on PNGs."""
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import time
import zipfile
from copy import deepcopy
from collections import Counter
from pathlib import Path, PurePosixPath

from lxml import etree as ET
from PIL import Image, ImageOps

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
V = 'urn:schemas-microsoft-com:vml'


def repetitive_rows(text):
    rows = re.findall(r'<tr[^>]*>(.*?)</tr>', text, re.I | re.S)
    values = []
    for row in rows[-16:]:
        cells = re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', row, re.I | re.S)
        if cells:
            values.append(cells[-1].strip())
    return len(values) >= 12 and max(Counter(values).values()) / len(values) >= 0.9


def portable_exam_bundle(final_path, report_path=None):
    """Bundle referenced figures, not session-only absolute image links."""
    final_path = Path(final_path)
    text = final_path.read_text(encoding='utf-8')
    assets = {}
    def replace(match):
        target = match.group(2).strip('<>')
        image = Path(target)
        if not image.is_absolute():
            image = final_path.parent/image
        if not image.is_file():
            return match.group(0)
        name = 'assets/'+image.name
        assets[name] = image.read_bytes()
        return '!['+match.group(1)+']('+name+')'
    text = re.sub(r'!\[([^\]]*)\]\(([^)]+)\)',replace,text)
    def html_image(match):
        import html
        target = Path(html.unescape(match.group(2)))
        if not target.is_absolute():target=final_path.parent/target
        if not target.is_file():return match.group(0)
        name='assets/'+target.name
        assets[name]=target.read_bytes()
        return match.group(1)+name+match.group(3)
    text = re.sub(r'''(<img\b[^>]*\bsrc=["'])([^"']+)(["'])''',html_image,text,flags=re.I)
    output = io.BytesIO()
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('final.md',text)
        for name,data in assets.items():archive.writestr(name,data)
        if report_path and Path(report_path).is_file():archive.write(report_path,'report.json')
    return output.getvalue()


def exam_preview_html(final_path):
    import base64,html,mimetypes
    final_path=Path(final_path)
    result=subprocess.run(['pandoc','-f','markdown+tex_math_dollars','-t','html','--mathjax'],
                          input=final_path.read_text(encoding='utf-8'),capture_output=True,text=True,timeout=60)
    if result.returncode:raise RuntimeError(result.stderr)
    def embed(match):
        path=Path(html.unescape(match.group(2)))
        if not path.is_absolute():path=final_path.parent/path
        if not path.is_file():return match.group(0)
        data='data:'+ (mimetypes.guess_type(path.name)[0] or 'image/png')+';base64,'+base64.b64encode(path.read_bytes()).decode('ascii')
        return match.group(1)+data+match.group(3)
    body=re.sub(r'''(<img\b[^>]*\bsrc=["'])([^"']+)(["'])''',embed,result.stdout,flags=re.I)
    return '<div class="exam-preview"><style>.exam-preview img{max-width:100%;height:auto}.exam-preview table{border-collapse:collapse;max-width:100%}.exam-preview td{vertical-align:top;padding:6px}</style>'+body+'</div>'


def parse_text_regions(tsv):
    import csv
    regions = []
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t'):
        try:
            confidence = float(row['conf'])
            text = row['text'].strip()
            if confidence < 80 or not text or not any(c.isalnum() for c in text):
                continue
            regions.append(dict(text=text, confidence=confidence,
                                bbox=[int(row[k]) for k in ('left','top','width','height')]))
        except (ValueError, KeyError, TypeError):
            continue
    return regions


def isolate_dark_text(image):
    import numpy as np
    pixels = np.array(image.convert('RGB'))
    pixels[pixels.max(axis=2)-pixels.min(axis=2)>35] = 255
    return Image.fromarray(pixels)


def fallback_ocr_regions(image):
    """Independent sparse text OCR; regions are partial, not reconstructed geometry."""
    import shutil
    if not shutil.which('tesseract'):
        return []
    try:
        for mode in (11,6,12):
            result = subprocess.run(['tesseract',str(image),'stdout','--psm',str(mode),'tsv'],
                                    capture_output=True,text=True,timeout=30,
                                    env=dict(os.environ,OMP_THREAD_LIMIT='2'))
            regions = parse_text_regions(result.stdout) if result.returncode == 0 else []
            if regions:
                for region in regions:region['segmentation'] = mode
                return regions
        with tempfile.TemporaryDirectory(prefix='ocr-text-regions-') as folder:
            masked = Path(folder)/'text.png'
            with Image.open(image) as original:
                isolate_dark_text(original).save(masked)
            result = subprocess.run(['tesseract',str(masked),'stdout','--psm','11','tsv'],
                                    capture_output=True,text=True,timeout=30,
                                    env=dict(os.environ,OMP_THREAD_LIMIT='2'))
            regions = parse_text_regions(result.stdout) if result.returncode == 0 else []
            regions = [r for r in regions if re.fullmatch(r'(?:[A-Z]|[+\-−]?\d+(?:[.,]\d+)?(?:cm|mm|km|m|°|%)?)',r['text'])]
            for region in regions:region['preprocessing']='remove_colored_lines'
            return regions
    except (OSError, subprocess.TimeoutExpired):
        return []


def transcription_only(text):
    # DeepSeek may emit its geometry schema or a refusal instead of OCR text.
    # Keep those raw in the checkpoint, but never count them as a transcription.
    candidate = re.sub(r'^```(?:json)?\s*|\s*```$', '', text.strip())
    try:
        structured = json.loads(candidate)
    except (ValueError, TypeError):
        structured = None
    if isinstance(structured, dict) and isinstance(structured.get('Line'), dict) and 'line' in structured['Line']:
        return ''
    if re.search(r'I am sorry.*(?:not a data chart|does not contain any data)', text, re.I | re.S):
        return ''
    text = re.sub(r'<\|ref\|>.*?<\|/ref\|>\s*<\|det\|>.*?<\|/det\|>', '', text, flags=re.S)
    text = re.sub(r'!\[[^\]]*\]\([^)]+\)', '', text)
    text = re.sub(r'<\|(?:grounding|endofsentence|end▁of▁sentence)\|>', '', text)
    return text.strip()


def unverified_structured_ocr(text):
    """A generated table is not verified chart data. Keep it in review only."""
    return bool(re.search(r'<(?:table|tr|td|th)\b',text,re.I)
                or re.search(r'^\s*\|?.*\|.*\n\s*\|?\s*:?-{3,}',text,re.M)
                or re.search(r'^\s*x\s*(?:\||\t| +)\s*y\s*$',text,re.M|re.I))


def restore_image_token(text, token, replacement, display_width=None):
    """Do not split a Word-derived Markdown table row with block newlines."""
    position = text.find(token)
    if position < 0:
        return text
    if text.rfind('<table',0,position)>text.rfind('</table',0,position):
        import html
        pieces=re.split(r'(!\[[^\]]*\]\([^)]+\))',replacement)
        rendered=[]
        for piece in pieces:
            image=re.fullmatch(r'!\[([^\]]*)\]\(([^)]+)\)',piece)
            if image:rendered.append('<img alt="'+html.escape(image[1],quote=True)+'" src="'+html.escape(image[2],quote=True)+'"'+(' width="'+str(display_width)+'"' if display_width else '')+' />')
            else:rendered.append(html.escape(piece))
        return text.replace(token,''.join(rendered))
    if display_width:
        replacement=re.sub(r'!\[[^\]]*\]\([^)]+\)',lambda m:m[0]+'{width='+str(display_width)+'px}',replacement)
    line = text[text.rfind('\n',0,position)+1:text.find('\n',position) if '\n' in text[position:] else len(text)]
    if line.lstrip().startswith('|') and line.rstrip().endswith('|'):
        replacement = re.sub(r'\s*\n\s*','<br>',replacement.strip()).replace('|','&#124;')
    return text.replace(token,replacement)


def normalize_word_containers(document):
    # Word often stores both a modern picture and a legacy fallback. Read one branch.
    for alternate in reversed(document.xpath('//*[local-name()="AlternateContent"]')):
        branches = list(alternate)
        if not branches:
            continue
        chosen = next((branch for branch in branches
                       if branch.xpath('.//*[local-name()="blip" or local-name()="imagedata" or local-name()="txbxContent"]')), branches[0])
        parent = alternate.getparent()
        position = parent.index(alternate)
        for child in list(chosen):
            parent.insert(position, child)
            position += 1
        parent.remove(alternate)
    # A text box is already Word text, not an image. Preserve its paragraphs/tables.
    for _ in range(1000):
        candidate = None
        for node in document.xpath('//*[local-name()="drawing" or local-name()="pict"]'):
            boxes = node.findall('.//{'+W+'}txbxContent')
            if (len(boxes) == 1 and not node.xpath('.//*[local-name()="grpSp" or local-name()="wgp"]')
                    and node.getparent().tag == '{'+W+'}r'
                    and node.getparent().getparent().tag == '{'+W+'}p'):
                candidate = (node, boxes[0])
                break
        if candidate is None:
            return
        node, box = candidate
        run = node.getparent()
        paragraph = run.getparent()
        host = paragraph.getparent()
        position = paragraph.index(run)
        following = list(paragraph)[position+1:]
        before = deepcopy(run)
        node_position = run.index(node)
        for child in list(before)[node_position:]:
            before.remove(child)
        # Keep formatting properties and the content that follows the box in its run.
        after = ET.Element('{'+W+'}r')
        properties = run.find('{'+W+'}rPr')
        if properties is not None:
            after.append(deepcopy(properties))
        for child in list(run)[node_position+1:]:
            after.append(deepcopy(child))
        paragraph.replace(run, before)
        for child in following:
            paragraph.remove(child)
        tail = ET.Element('{'+W+'}p')
        properties = paragraph.find('{'+W+'}pPr')
        if properties is not None:
            tail.append(deepcopy(properties))
        tail.append(after)
        for child in following:
            tail.append(child)
        insertion = host.index(paragraph)+1
        for child in box:
            host.insert(insertion, deepcopy(child))
            insertion += 1
        host.insert(insertion, tail)
    raise ValueError('Too many nested text boxes')


def readable_png(data):
    with Image.open(io.BytesIO(data)) as original:
        rgba = original.convert('RGBA')
        background = Image.new('RGBA', rgba.size, 'white')
        background.alpha_composite(rgba)
        image = background.convert('RGB')
    ink = ImageOps.invert(image.convert('L')).point(lambda v: 255 if v > 15 else 0).getbbox()
    if ink is None:
        raise ValueError('Image has no visible ink')
    left, top, right, bottom = ink
    image = image.crop((max(0, left-16), max(0, top-16), min(image.width, right+16), min(image.height, bottom+16)))
    if max(image.size) < 768:
        scale = 768 / max(image.size)
        image = image.resize((max(1, round(image.width*scale)), max(1, round(image.height*scale))), Image.Resampling.LANCZOS)
    image = ImageOps.expand(image, border=24, fill='white')
    output = io.BytesIO()
    image.save(output, 'PNG')
    return output.getvalue()


def render_media(items, cache):
    """Convert vectors before Pillow; never reject images by small dimensions."""
    vectors, errors = {}, {}
    for key, (data, suffix) in items.items():
        if key in cache:
            continue
        if suffix == '.wmf':
            try:
                font_prepare = globals().get('prepare_wmf')
                if font_prepare is None:
                    from kaggle_ocr.vector_fonts import prepare_wmf as font_prepare
                data, extension = font_prepare(data)
                suffix = '.' + extension
            except Exception as exc:
                errors[key] = 'WMF font mapping: ' + str(exc)
                continue
        if os.name == 'nt' and suffix in {'.wmf', '.emf'}:
            try:
                from docx_extract.raster import prepare_image
                rendered, extension = prepare_image(data, suffix.lstrip('.'))
                if extension != 'png':
                    raise ValueError('Windows vector rendering failed')
                cache[key] = readable_png(rendered)
            except Exception as exc:
                errors[key] = str(exc)
            continue
        if suffix in {'.wmf', '.emf', '.svg', '.wdp'}:
            vectors[key] = (data, suffix)
        else:
            try:
                cache[key] = readable_png(data)
            except Exception as exc:
                errors[key] = str(exc)
    pairs = list(vectors.items())
    for offset in range(0, len(pairs), 32):
        with tempfile.TemporaryDirectory(prefix='hybrid-render-') as directory:
            directory = Path(directory)
            batch = pairs[offset:offset+32]
            sources = []
            for key, (data, suffix) in batch:
                path = directory / (key + suffix)
                path.write_bytes(data)
                sources.append(str(path))
            try:
                result = subprocess.run(['soffice', '-env:UserInstallation=' + (directory/'profile').as_uri(),
                    '--headless', '--norestore', '--convert-to', 'png', '--outdir', str(directory), *sources],
                    capture_output=True, timeout=180)
                for key, _ in batch:
                    try:
                        cache[key] = readable_png((directory/(key+'.png')).read_bytes())
                    except Exception as exc:
                        errors[key] = str(exc) + '; ' + result.stderr.decode(errors='replace')[:200]
            except Exception as exc:
                errors.update({key: str(exc) for key, _ in batch})
    return errors


def render_native_shape(node, parts):
    """Render Word vector groups that have no embedded picture preview."""
    import fitz
    import shutil
    if not shutil.which('soffice'):
        raise ValueError('LibreOffice is required to render native Word shapes')
    document = ET.fromstring(parts['word/document.xml'])
    body = document.find('{'+W+'}body')
    section = body.find('{'+W+'}sectPr')
    section = deepcopy(section) if section is not None else None
    for child in list(body):
        body.remove(child)
    paragraph = ET.SubElement(body, '{'+W+'}p')
    run = ET.SubElement(paragraph, '{'+W+'}r')
    shape = deepcopy(node)
    for anchor in shape.xpath('.//*[local-name()="anchor"]'):
        inline = ET.Element('{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}inline')
        for child in anchor:
            if child.tag.rsplit('}',1)[-1] in {'extent','effectExtent','docPr','cNvGraphicFramePr','graphic'}:
                inline.append(deepcopy(child))
        anchor.getparent().replace(anchor, inline)
    run.append(shape)
    if section is not None:
        for child in list(section):
            if child.tag.rsplit('}',1)[-1] in {'headerReference','footerReference'}:
                section.remove(child)
        body.append(section)
    with tempfile.TemporaryDirectory(prefix='hybrid-shape-') as directory:
        directory = Path(directory)
        source = directory/'shape.docx'
        with zipfile.ZipFile(source, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, data in parts.items():
                archive.writestr(name, ET.tostring(document, encoding='utf-8', xml_declaration=True)
                                 if name == 'word/document.xml' else data)
        subprocess.run(['soffice','-env:UserInstallation='+(directory/'profile').as_uri(),
                        '--headless','--convert-to','pdf','--outdir',str(directory),str(source)],
                       check=True, capture_output=True, timeout=120)
        rendered = []
        with fitz.open(directory/'shape.pdf') as pdf:
            for page in pdf:
                try:
                    png = page.get_pixmap(matrix=fitz.Matrix(2,2), alpha=False).tobytes('png')
                    rendered.append(Image.open(io.BytesIO(readable_png(png))).copy())
                except ValueError:
                    continue
        if not rendered:
            raise ValueError('Native shape rendered blank')
        canvas = Image.new('RGB',(max(p.width for p in rendered),sum(p.height for p in rendered)),'white')
        top = 0
        for page in rendered:
            canvas.paste(page,(0,top))
            top += page.height
        output = io.BytesIO()
        canvas.save(output,'PNG')
        return output.getvalue()


def prepare_occurrences(source, folder, png_cache):
    """Replace image containers with stable tokens so Pandoc cannot drop them."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(source) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    document = ET.fromstring(parts['word/document.xml'])
    normalize_word_containers(document)
    rels = {e.get('Id'): e for e in ET.fromstring(parts['word/_rels/document.xml.rels'])}
    media, records, containers = {}, [], []
    # The outermost container owns its picture, including MathType OLE previews.
    for node in document.iter():
        if node.tag not in {'{'+W+'}drawing', '{'+W+'}object', '{'+W+'}pict'}:
            continue
        if any(parent.tag in {'{'+W+'}drawing', '{'+W+'}object', '{'+W+'}pict'} for parent in node.iterancestors()):
            continue
        containers.append(node)
    for node in containers:
        blip = node.find('.//{'+A+'}blip')
        vml = node.find('.//{'+V+'}imagedata')
        rid = (blip.get('{'+R+'}embed') or blip.get('{'+R+'}link')) if blip is not None else (vml.get('{'+R+'}id') if vml is not None else None)
        relation = rels.get(rid)
        token = 'DOCXIMAGETOKEN%06dEND' % (len(records)+1)
        alt = next((e.get('descr', '') for e in node.iter() if e.tag.rsplit('}', 1)[-1] == 'docPr'), '')
        row = {'token': token, 'alt_text': alt, 'status': 'unresolved'}
        extents=node.xpath('.//*[local-name()="extent"][@cx][@cy]')
        if extents:
            try:row['display_width_px']=max(8,min(1200,round(int(extents[0].get('cx'))*96/914400)))
            except (ValueError,TypeError):pass
        if 'display_width_px' not in row:
            shape=node.find('.//{'+V+'}shape')
            style=shape.get('style','') if shape is not None else ''
            width=re.search(r'(?:^|;)\s*width\s*:\s*([0-9.]+)\s*(pt|px|in|cm|mm)\b',style)
            if width:
                scale={'pt':96/72,'px':1,'in':96,'cm':96/2.54,'mm':96/25.4}[width[2]]
                row['display_width_px']=max(8,min(1200,round(float(width[1])*scale)))
        # MathType OLE already carries structured equation data. Decode that
        # before asking a vision model to guess from its preview picture.
        for obj in node.xpath('.//*[local-name()="OLEObject"]'):
            ole_relation = rels.get(obj.get('{'+R+'}id'))
            if ole_relation is None or ole_relation.get('TargetMode') == 'External':
                continue
            import posixpath
            target = ole_relation.get('Target', '').replace('\\', '/')
            part = posixpath.normpath(posixpath.join('word',target)) if not target.startswith('/') else target.lstrip('/')
            try:
                equation_reader = globals().get('ole_to_latex')
                if equation_reader is None:
                    from docx_extract.mathnative import ole_to_latex as equation_reader
                row['native_latex'] = equation_reader(parts[part])
                row['native_part'] = part
                break
            except Exception as exc:
                row['native_parse_error'] = type(exc).__name__ + ': ' + str(exc)
        native_text = ' '.join(t.text or '' for t in node.iter('{'+W+'}t'))
        if native_text:
            row['native_text'] = native_text
        if relation is None:
            if blip is None and vml is None and node.find('.//{'+A+'}graphic') is not None:
                key = hashlib.sha256(ET.tostring(node)).hexdigest()
                row.update(key=key, original='native_word_shape')
                try:
                    if key not in png_cache:
                        png_cache[key] = render_native_shape(node, parts)
                except Exception as exc:
                    row['error'] = 'Native shape: ' + str(exc)
            else:
                row['error'] = 'Missing image relationship or no picture preview'
        elif relation.get('TargetMode') == 'External':
            row['error'] = 'External image still unavailable'
        else:
            import posixpath
            target = relation.get('Target', '').replace('\\', '/')
            name = posixpath.normpath(posixpath.join('word', target)) if not target.startswith('/') else target.lstrip('/')
            data = parts.get(name)
            if data:
                key = hashlib.sha256(data).hexdigest()
                row.update(key=key, original=name)
                media[key] = (data, PurePosixPath(name).suffix.lower())
                if PurePosixPath(name).suffix.lower() == '.wmf':
                    linear_reader = globals().get('read_wmf_linear_formula')
                    if linear_reader is None:
                        from kaggle_ocr.vector_fonts import read_wmf_linear_formula as linear_reader
                    linear = linear_reader(data) if not row.get('native_latex') else None
                    if linear:
                        row.update(native_latex=linear,native_part=name,native_method='wmf_positioned_text')
                    number_reader = globals().get('read_wmf_number')
                    if number_reader is None:
                        from kaggle_ocr.vector_fonts import read_wmf_number as number_reader
                    reference = number_reader(data)
                    if reference is not None:
                        row['source_vector_number'] = reference
            else:
                row['error'] = 'Image part is missing: ' + name
        parent = node.getparent()
        text = ET.Element('{'+W+'}t')
        text.text = token
        parent.replace(node, text)
        records.append(row)
    required = {r.get('key') for r in records if not r.get('native_latex')}
    errors = render_media({key:value for key,value in media.items() if key in required}, png_cache)
    for row in records:
        key = row.get('key')
        if key in png_cache:
            image = folder / (key+'.png')
            image.write_bytes(png_cache[key])
            row.update(status='ready_for_ocr', png=str(image))
        elif key and not row.get('native_latex'):
            row['error'] = row.get('error') or errors.get(key, 'Rendering failed')
        if row.get('native_latex'):
            row['status'] = 'native_equation'
    parts['word/document.xml'] = ET.tostring(document, encoding='utf-8', xml_declaration=True)
    prepared = folder / 'prepared.docx'
    with zipfile.ZipFile(prepared, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return prepared, records


class SuppliedModelOCR:
    def __init__(self, dtype_adapter):
        self.dtype_adapter = dtype_adapter
        self.model = self.tokenizer = None

    def load(self):
        if self.model is not None:
            if not getattr(self, '_generation_configured', False):
                self.configure_generation()
            return
        import torch
        from transformers import AutoModel, AutoTokenizer
        load_started = time.perf_counter()
        dtype = torch.bfloat16 if torch.cuda.get_device_capability(0)[0] >= 8 else torch.float16
        name = 'deepseek-ai/DeepSeek-OCR'
        self.tokenizer = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
        self.model = AutoModel.from_pretrained(name, trust_remote_code=True, torch_dtype=dtype,
            _attn_implementation='eager', low_cpu_mem_usage=True).eval().cuda()
        self.dtype_adapter(self.model, dtype, torch)
        self.configure_generation()
        self.model_load_seconds = getattr(self,'model_load_seconds',0.0) + time.perf_counter()-load_started
        print('MODEL_READY', name, str(dtype), flush=True)

    def configure_generation(self):
        import torch
        from transformers import StoppingCriteria, StoppingCriteriaList
        owner = self
        class RepetitionGuard(StoppingCriteria):
            def __init__(self):
                self.steps = 0
            def __call__(self, input_ids, scores, **kwargs):
                self.steps += 1
                if self.steps % 32 == 0:
                    text = owner.tokenizer.decode(input_ids[0][-512:], skip_special_tokens=True)
                    if repetitive_rows(text):
                        owner.repetition_detected = True
                        return True
                return False
        original = self.model.generate
        def generate(*args, **kwargs):
            self.repetition_detected = False
            guards = list(kwargs.get('stopping_criteria') or [])
            kwargs['stopping_criteria'] = StoppingCriteriaList(guards + [RepetitionGuard()])
            kwargs['max_new_tokens'] = 4096
            eos = self.tokenizer.eos_token_id
            if eos is None:
                eos = self.model.generation_config.eos_token_id
            if eos is None:
                vocabulary = self.tokenizer.get_vocab()
                eos = next((vocabulary[token] for token in ('<｜end▁of▁sentence｜>', '<|endoftext|>', '</s>') if token in vocabulary), None)
            if eos is not None:
                kwargs['eos_token_id'] = eos
                kwargs['pad_token_id'] = self.tokenizer.pad_token_id if self.tokenizer.pad_token_id is not None else (eos[0] if isinstance(eos, list) else eos)
            input_ids = kwargs.get('input_ids', args[0] if args else None)
            if input_ids is not None and kwargs.get('attention_mask') is None:
                kwargs['attention_mask'] = torch.ones_like(input_ids)
            kwargs['do_sample'] = False
            kwargs['temperature'] = 1.0
            return original(*args, **kwargs)
        self.model.generate = generate
        self._generation_configured = True

    def recognize(self, image, destination):
        import contextlib
        import torch
        self.load()
        errors = []
        prompts = ('<image>\nFree OCR.', '<image>\n<|grounding|>Convert the document to markdown.')
        for attempt, prompt in enumerate(prompts):
            size = 1024
            output = Path(destination) / str(attempt)
            output.mkdir(parents=True, exist_ok=True)
            try:
                with (output/'inference.log').open('w', encoding='utf-8') as log, contextlib.redirect_stdout(log), contextlib.redirect_stderr(log), torch.inference_mode():
                    returned = self.model.infer(self.tokenizer,
                        prompt=prompt, image_file=str(image), output_path=str(output),
                        base_size=size, image_size=size, crop_mode=False,
                        save_results=True, test_compress=False)
                result = output / 'result.mmd'
                text = result.read_text(encoding='utf-8').strip() if result.exists() else (returned if isinstance(returned, str) else '')
                if getattr(self, 'repetition_detected', False) or repetitive_rows(text):
                    errors.append('Suspected repetitive hallucination; raw result retained at ' + str(output))
                    continue
                text = transcription_only(text)
                if text:
                    return text, errors
                errors.append('Empty OCR at size ' + str(size))
            except Exception as exc:
                errors.append(type(exc).__name__ + ': ' + str(exc)[:500])
                if isinstance(exc, torch.cuda.OutOfMemoryError):
                    torch.cuda.empty_cache()
        return '', errors


def print_original_timing(rows):
    """Keep the supplied notebook's plain-text timing summary."""
    for row in rows:
        t = row.get('timing')
        if not t:
            continue
        path = Path(row['folder'])/'final.md'
        final = path.read_text(encoding='utf-8') if path.exists() else ''
        print('\n'+'='*60)
        print('  HOAN THANH!' if row['status']!='error' else '  CO LOI XU LY!')
        print('='*60)
        print('\n  File ket qua : '+str(path))
        print('  Kich thuoc   : '+str(len(final))+' ky tu | '+str(final.count(chr(10)))+' dong')
        print('\n  THOI GIAN:')
        step1 = t['read_links_s']+t['prepare_images_s']+t['convert_word_s']
        print('     Buoc 1 : '+str(round(step1,1))+'s')
        count = sum(bool(r.get('png')) and not r.get('native_latex') for r in row.get('images',[]))
        if count:
            print('     Buoc 2 : '+str(round(t['model_load_s'],1))+'s (load model)')
            print('     Buoc 3 : '+str(round(t['ocr_restore_s'],1))+'s (OCR '+str(count)+' anh)')
        print('     TONG   : '+str(round(t['wall_s'],1))+'s')
        print('='*60)


def timing_html(rows, setup_seconds=None):
    import html
    parts = []
    if setup_seconds is not None:
        parts.append('<p>Chuẩn bị môi trường (riêng): %.2f s</p>' % setup_seconds)
    labels = [('read_links_s','Đọc file/liên kết'),('prepare_images_s','Chuẩn bị ảnh + MathType'),
              ('convert_word_s','Chuyển nội dung Word'),('ocr_restore_s','OCR + ghép nội dung'),
              ('write_output_s','Ghi kết quả'),('overhead_s','Điều phối khác')]
    for row in rows:
        t = row.get('timing')
        if not t:
            continue
        parts.append('<section><h4>'+html.escape(Path(row['source']).name)+' — Thời gian file: %.2f s</h4><table>' % t['processing_s'])
        parts.extend('<tr><td>'+label+'</td><td>%.2f s</td></tr>' % t[key] for key,label in labels)
        parts.append('</table><p>Tải/khởi động model (riêng): %.2f s. Không cộng thời gian file trước; không gồm tải lên/tải về và tạo ZIP.</p></section>' % t['model_load_s'])
    return ''.join(parts)


def audit_corpus(files, output_root, prepare_links, ocr=None):
    """All files get a row. OCR text is unverified until compared with the image."""
    output_root = Path(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    png_cache, text_cache, rows = {}, {}, []
    for index, source in enumerate(files, 1):
        started = time.perf_counter()
        model_before = getattr(ocr,'model_load_seconds',0.0)
        stages = dict.fromkeys(('read_links_s','prepare_images_s','convert_word_s','ocr_restore_s','write_output_s'),0.0)
        folder = output_root / ('%03d' % index)
        folder.mkdir(exist_ok=True)
        row = {'source': str(source), 'folder': str(folder), 'status': 'needs_review'}
        print('CORPUS_START', index, '/', len(files), Path(source).name, flush=True)
        try:
            step = time.perf_counter()
            linked, tokens, linked_report = prepare_links(source, folder/'linked.docx')
            stages['read_links_s'] = time.perf_counter()-step
            step = time.perf_counter()
            prepared, records = prepare_occurrences(linked, folder, png_cache)
            stages['prepare_images_s'] = time.perf_counter()-step
            row.update(images=records, linked_images=linked_report)
            print('IMAGES_PREPARED', len(records), dict(Counter(r['status'] for r in records)), flush=True)
            md = folder/'pandoc.md'
            step = time.perf_counter()
            process = subprocess.run(['pandoc', str(prepared), '-t', 'markdown+tex_math_dollars-grid_tables-multiline_tables-simple_tables-pipe_tables',
                '--wrap=none', '-o', str(md)], capture_output=True, text=True, timeout=90)
            if process.returncode:
                raise RuntimeError(process.stderr)
            text = md.read_text(encoding='utf-8')
            stages['convert_word_s'] = time.perf_counter()-step
            step = time.perf_counter()
            missing_link_tokens = [token for token in tokens if token not in text]
            for token, value in tokens.items():
                text = text.replace(token, value)
            review = []
            for record in records:
                token = record['token']
                record['position_preserved'] = token in text
                image = record.get('png')
                native = record.get('native_latex')
                recognized = '$' + native + '$' if native else ''
                if image and not native and record.get('source_vector_number') is None:
                    try:
                        chart_reader=globals().get('read_function_chart')
                        chart_formatter=globals().get('chart_reading_text')
                        if chart_reader is None:
                            from kaggle_ocr.chart_reader import read_function_chart as chart_reader, chart_reading_text as chart_formatter
                        chart=chart_reader(image)
                        if chart:
                            recognized=chart_formatter(chart)
                            record.update(chart_reading=chart,chart_text=recognized,ocr_text=recognized,
                                          ocr_engine='axis_ticks_and_curve_pixels',status='chart_pixels_approximate')
                    except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
                        record['chart_read_error']=str(exc)
                if image and ocr is not None and not native and not record.get('chart_reading'):
                    key = hashlib.sha256(Path(image).read_bytes()).hexdigest()
                    if key not in text_cache:
                        checkpoint = output_root/'ocr'/key/'result.json'
                        if checkpoint.exists():
                            saved = json.loads(checkpoint.read_text(encoding='utf-8'))
                            cleaned = transcription_only(saved['text'])
                            errors = list(saved.get('errors', []))
                            if saved['text'] and not cleaned:
                                errors.append('Cached output is metadata, diagram schema or refusal, not recognized text')
                            text_cache[key] = (cleaned, errors)
                        else:
                            print('OCR_IMAGE', index, record['token'], flush=True)
                            text_cache[key] = ocr.recognize(image, output_root/'ocr'/key)
                            checkpoint.parent.mkdir(parents=True, exist_ok=True)
                            checkpoint.write_text(json.dumps({'text':text_cache[key][0], 'errors':text_cache[key][1]},ensure_ascii=False),encoding='utf-8')
                    recognized, errors = text_cache[key]
                    record.update(ocr_text=recognized, ocr_errors=errors,
                                  status='ocr_text_unverified' if recognized else 'ocr_failed')
                    if re.fullmatch(r'(?:\s*[A-Z](?:[0-9]|[′\u2032])?\s*){4,}', recognized):
                        record['warning'] = 'Only point labels recognized; geometry is not reconstructed'
                    if not recognized:
                        region_file = output_root/'ocr'/key/'regions.json'
                        regions = json.loads(region_file.read_text(encoding='utf-8')) if region_file.exists() else fallback_ocr_regions(image)
                        if regions:
                            region_file.parent.mkdir(parents=True,exist_ok=True)
                            region_file.write_text(json.dumps(regions,ensure_ascii=False),encoding='utf-8')
                            recognized = '\n'.join(r['text'] for r in regions)
                            record.update(ocr_text=recognized,ocr_regions=regions,status='ocr_regions_partial',
                                          warning='Text regions recovered; figure geometry still requires the original image')
                marker = '[CHƯA OCR ĐƯỢC ẢNH %s]' % token
                reference = record.get('source_vector_number')
                if reference is not None and not native:
                    from decimal import Decimal, InvalidOperation
                    normalized = recognized.replace('−','-').replace(',','.').replace('$','')
                    normalized = re.sub(r'\\[\[\]()]', '', normalized).strip().rstrip('.')
                    try:
                        matched = Decimal(normalized) == Decimal(reference.replace(',','.'))
                    except InvalidOperation:
                        matched = False
                    record['number_matches_source'] = matched
                    if not matched:
                        record.update(status='source_vector_number_used', warning='OCR differs from a verified numeric WMF text run; output uses the source number')
                        recognized = '$' + reference + '$'
                replacement = ('\n\n' + recognized + '\n\n') if recognized else marker
                if image and record['status']=='ocr_text_unverified' and not native and reference is None:
                    # Unchecked OCR must not corrupt the clean source question.
                    # It remains available alongside the source in review.md.
                    replacement = ''
                    record['presentation']='source_image_with_ocr_in_review'
                if not native and reference is None and unverified_structured_ocr(recognized):
                    record.update(status='ocr_structure_unverified',
                                  warning='Generated structure quarantined in review.md; original image retained')
                    replacement = ''
                if record['status'] == 'ocr_regions_partial':
                    replacement = '\n\nChữ/số trong hình (OCR bổ sung, cần đối chiếu vị trí):\n\n' + recognized + '\n\n'
                if not recognized and record.get('native_text'):
                    replacement += '\n\nNhãn chữ trong hình (chưa khôi phục hình vẽ): ' + record['native_text']
                # Vision OCR is not a verified replacement for its source figure.
                # Only native MathType / numeric vector data may omit the preview.
                if image and not native and reference is None:
                    replacement += '\n\n![](' + image + ')\n\n'
                review.append('## ' + token + '\n\n' + (recognized or marker)
                              + ('\n\n![](' + image + ')\n\n' if image else '\n\n'))
                text = restore_image_token(text,token,replacement,record.get('display_width_px'))
            row.update(images=records, linked_images=linked_report,
                       missing_link_tokens=missing_link_tokens,
                       position_loss=sum(not r['position_preserved'] for r in records),
                       status='unresolved' if any(r['status'] in {'unresolved','ocr_failed','ocr_regions_partial','ocr_structure_unverified'} for r in records)
                       or any(r['needs_review'] for r in linked_report) or missing_link_tokens
                       or any(not r['position_preserved'] for r in records) else 'needs_review',
                       image_count=len(records), recognized=sum(bool(r.get('ocr_text')) for r in records),
                       native_equations=sum(bool(r.get('native_latex')) for r in records),
                       charts_read=sum(bool(r.get('chart_reading')) for r in records),
                       unverified_structures=sum(r['status']=='ocr_structure_unverified' or r.get('model_output_quarantined',False) for r in records),
                       transcribed=sum(bool(r.get('native_latex') or r.get('ocr_text') or r.get('source_vector_number')) and r['status']!='ocr_structure_unverified' for r in records))
            stages['ocr_restore_s'] = max(0.0,time.perf_counter()-step-(getattr(ocr,'model_load_seconds',0.0)-model_before))
            step = time.perf_counter()
            (folder/'final.md').write_text(text, encoding='utf-8')
            (folder/'review.md').write_text(''.join(review), encoding='utf-8')
            stages['write_output_s'] = time.perf_counter()-step
        except Exception as exc:
            row.update(status='error', error=type(exc).__name__+': '+str(exc))
        model_elapsed = getattr(ocr,'model_load_seconds',0.0)-model_before
        wall = time.perf_counter()-started
        processing = max(0.0,wall-model_elapsed)
        row['timing'] = dict(stages,overhead_s=max(0.0,processing-sum(stages.values())),
                             processing_s=processing,model_load_s=model_elapsed,wall_s=wall,
                             scope='per_file_not_cumulative')
        print('THOI_GIAN_FILE',Path(source).name,'%.2f s' % processing,flush=True)
        rows.append(row)
        (output_root/'report.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf-8')
        print('CORPUS', index, '/', len(files), Path(source).name, row['status'],
              row.get('image_count',0), row.get('recognized',0), flush=True)
    return rows
