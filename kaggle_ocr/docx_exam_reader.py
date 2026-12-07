# Kaggle: INPUT_FOLDER / INPUT_NAME are supplied by the file-selection UI.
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

"""Preserve externally linked DOCX images before Pandoc can discard them."""
import io
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit
from lxml import etree as ET

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'


def select_word_alternatives(document):
    for alternate in reversed(document.xpath('//*[local-name()="AlternateContent"]')):
        branches = list(alternate)
        if not branches:
            continue
        chosen = next((branch for branch in branches if branch.xpath('.//*[local-name()="blip" or local-name()="imagedata" or local-name()="txbxContent"]')), branches[0])
        parent, position = alternate.getparent(), alternate.getparent().index(alternate)
        for child in list(chosen):
            parent.insert(position, child)
            position += 1
        parent.remove(alternate)


def prepare_linked_images(source, destination, fetch=None):
    """Return a temporary DOCX, formula tokens and a per-occurrence report."""
    import requests
    from PIL import Image
    fetch = fetch or requests.get
    with zipfile.ZipFile(source) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    document = ET.fromstring(parts['word/document.xml'])
    select_word_alternatives(document)
    relationships = ET.fromstring(parts['word/_rels/document.xml.rels'])
    rels = {item.get('Id'): item for item in relationships}
    external_targets = {key: value.get('Target', '') for key, value in rels.items()
                        if value.get('TargetMode') == 'External'}
    parents = {child: parent for parent in document.iter() for child in parent}
    tokens, report, downloaded, failed_hosts = {}, [], {}, set()
    for drawing in list(document.iter('{' + W + '}drawing')):
        blip = drawing.find('.//{' + A + '}blip')
        if blip is None:
            continue
        owner = next((parent for parent in blip.iterancestors() if parent.tag == '{'+W+'}drawing'), None)
        if owner is not drawing:
            continue
        rid = blip.get('{' + R + '}link')
        relationship = rels.get(rid)
        if relationship is None or rid not in external_targets:
            continue
        target = external_targets[rid]
        location = urlsplit(target)
        label = next((e.get('descr', '') for e in drawing.iter()
                      if e.tag.rsplit('}', 1)[-1] == 'docPr'), '').strip()
        index = len(report) + 1
        token = 'DOCXLINKTOKEN%06dEND' % index
        item = {'id': index, 'token': token, 'host': location.hostname,
                'alt_text': label, 'status': 'unresolved', 'needs_review': True}
        # These endpoints store the actual LaTeX in the URL, not just an image caption.
        formula_url = (location.hostname in {'latex.codecogs.com', 'lms.vnedu.vn'}
                       and location.path.endswith('/gif.latex') and bool(location.query))
        formula = unquote(location.query).strip() if formula_url else ''
        if formula:
            item.update(status='latex_from_url', latex=formula, needs_review=False)
            if label and re.sub(r'\s+', '', label) != re.sub(r'\s+', '', formula):
                item['needs_review'] = True
                item['warning'] = 'URL formula differs from Word description; compare with source.'
        else:
            try:
                if location.scheme not in {'http', 'https'} or location.hostname in failed_hosts:
                    raise ValueError('External image is unavailable')
                if target not in downloaded:
                    response = fetch(target, timeout=(3, 8))
                    response.raise_for_status()
                    with Image.open(io.BytesIO(response.content)) as image:
                        rgba = image.convert('RGBA')
                        rgb = Image.new('RGBA', rgba.size, 'white')
                        rgb.alpha_composite(rgba)
                        buffer = io.BytesIO()
                        rgb.convert('RGB').save(buffer, format='PNG')
                    downloaded[target] = buffer.getvalue()
                name = 'linked_%06d.png' % index
                parts['word/media/' + name] = downloaded[target]
                relationship.set('Target', 'media/' + name)
                relationship.attrib.pop('TargetMode', None)
                blip.attrib.pop('{' + R + '}link', None)
                blip.set('{' + R + '}embed', rid)
                item.update(status='embedded_for_ocr', image_filename=name, needs_review=True)
                report.append(item)
                continue
            except Exception as exc:
                failed_hosts.add(location.hostname)
                item['error'] = type(exc).__name__
            generic_label = re.match(r'^(?:Picture|Image|Hình|Ảnh|Ảnh)\s*\d*$', label, re.I)
            if label and not generic_label:
                formula = label
                item.update(status='alt_text_unverified', latex=formula)
        tokens[token] = ('$' + formula + '$') if formula else ('[CHƯA ĐỌC ĐƯỢC ẢNH %d]' % index)
        parent = parents[drawing]
        replacement = ET.Element('{' + W + '}t')
        replacement.text = token
        position = list(parent).index(drawing)
        parent.remove(drawing)
        parent.insert(position, replacement)
        report.append(item)
    if not report:
        return Path(source), tokens, report
    parts['word/document.xml'] = ET.tostring(document, encoding='utf-8', xml_declaration=True)
    parts['word/_rels/document.xml.rels'] = ET.tostring(relationships, encoding='utf-8', xml_declaration=True)
    types = ET.fromstring(parts['[Content_Types].xml'])
    if downloaded and not any(e.get('Extension') == 'png' for e in types):
        ET.SubElement(types, '{' + CT + '}Default', Extension='png', ContentType='image/png')
    parts['[Content_Types].xml'] = ET.tostring(types, encoding='utf-8', xml_declaration=True)
    with zipfile.ZipFile(destination, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return Path(destination), tokens, report


def restore_linked_formulas(markdown, tokens):
    for token, value in tokens.items():
        markdown = markdown.replace(token, value)
    return markdown

"""Repair MathType WMF fonts; standalone copies are generated by the builder."""
import io
from pathlib import Path
import struct
import re


def _records(data):
    start = 22 if data[:4] == b'\xd7\xcd\xc6\x9a' else 0
    if len(data) < start + 18:
        raise ValueError('invalid WMF header')
    offset = start + 18
    while offset + 6 <= len(data):
        words, function = struct.unpack_from('<IH', data, offset)
        end = offset + words * 2
        if words < 3 or end > len(data):
            raise ValueError('invalid WMF record')
        yield offset, function, data[offset + 6:end]
        if function == 0:
            return
        offset = end


def _render_real_number_symbol():
    from PIL import Image, ImageDraw, ImageFont
    candidates = [Path('C:/Windows/Fonts/cambria.ttc'),
                  Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
                  Path('/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf')]
    path = next((p for p in candidates if p.is_file()), None)
    if path is None:
        raise ValueError('Euclid Extra real-number glyph requires Cambria or fonts-dejavu-core')
    font = ImageFont.truetype(str(path), 240)
    box = font.getbbox('\u211d')
    image = Image.new('RGB', (box[2] - box[0] + 48, box[3] - box[1] + 48), 'white')
    ImageDraw.Draw(image).text((24 - box[0], 24 - box[1]), '\u211d', font=font, fill='black')
    stream = io.BytesIO()
    image.save(stream, 'PNG')
    return stream.getvalue()


def prepare_wmf(data):
    """Repair verified font aliases/charset; preserve unknown encodings for review.

    Font records have fixed 32-byte names, so record lengths stay intact.
    Euclid Extra 0xA1 is supported only as an isolated real-number-set glyph.
    """
    records = list(_records(data))
    fonts, texts = [], []
    drawings = {0x213, 0x324, 0x325, 0x41B, 0x418, 0x817, 0x830, 0xB41, 0xF43}
    for _, function, payload in records:
        if function == 0x2FB and len(payload) >= 50:
            fonts.append(payload[18:50].split(b'\0', 1)[0].decode('ascii', errors='replace'))
        elif function == 0xA32 and len(payload) >= 8:
            count, flags = struct.unpack_from('<HH', payload, 4)
            start = 16 if flags & 6 else 8
            texts.append(payload[start:start + count])
        elif function == 0x521 and len(payload) >= 2:
            count = struct.unpack_from('<H', payload)[0]
            texts.append(payload[2:2 + count])
    if 'Euclid Extra' in fonts:
        if (texts == [b'\xa1'] and fonts[0] == 'Euclid Extra'
                and not any(function in drawings for _, function, _ in records)):
            return _render_real_number_symbol(), 'png'
        raise ValueError('unsupported Euclid Extra encoding; preserve vector for review')
    repaired = bytearray(data)
    for offset, function, payload in records:
        if function != 0x2FB or len(payload) < 50:
            continue
        name = payload[18:50].split(b'\0', 1)[0]
        replacement = {b'Euclid': b'Times New Roman', b'Euclid Symbol': b'Symbol'}.get(name)
        if replacement:
            repaired[offset + 24:offset + 56] = replacement.ljust(32, b'\0')
        if name in {b'Euclid Symbol', b'Symbol'}:
            repaired[offset + 19] = 2  # SYMBOL_CHARSET: 0xA5 is infinity, not yen.
    return bytes(repaired), 'wmf'


def read_wmf_linear_formula(data):
    """Read positioned ASCII math text, rejecting spatial math/unknown glyphs.

    Uses actual glyph advances, not OCR or string concatenation in draw order.
    Large parentheses/brackets may share a centered baseline with the text.
    """
    try: records=list(_records(data))
    except ValueError:return None
    objects=[];current=None;position=(0,0);alignment=0;glyphs=[];runs=[]
    ordinary={'Times New Roman','Euclid','Arial','Cambria','Calibri'}
    drawing={0x213,0x324,0x325,0x41B,0x418,0x817,0x830,0xB41,0xF43,0x2FA,0x2FC}
    for _,function,payload in records:
        if function in drawing:return None
        if function==0x2FB and len(payload)>=50:
            item=(payload[18:50].split(b'\0',1)[0].decode('ascii',errors='replace'),
                  abs(struct.unpack_from('<h',payload)[0]),struct.unpack_from('<hh',payload,4))
            if None in objects:objects[objects.index(None)]=item
            else:objects.append(item)
        elif function==0x12D and len(payload)>=2:
            index=struct.unpack_from('<H',payload)[0];current=objects[index] if index<len(objects) else None
        elif function==0x1F0 and len(payload)>=2:
            index=struct.unpack_from('<H',payload)[0]
            if index<len(objects):objects[index]=None
        elif function==0x214 and len(payload)>=4:position=struct.unpack_from('<hh',payload)
        elif function==0x12E and len(payload)>=2:alignment=struct.unpack_from('<H',payload)[0]
        elif function==0xA32:
            if current is None or current[2]!=(0,0) or alignment&25!=25 or len(payload)<8:return None
            count,flags=struct.unpack_from('<HH',payload,4)
            if flags or count<1 or count>128:return None
            text=payload[8:8+count]
            if not re.fullmatch(rb'[A-Za-z0-9=+*/()\[\];,.<>| -]+',text):return None
            family,height,_=current
            if family not in ordinary and not (family in {'Symbol','Euclid Symbol'} and re.fullmatch(rb'[=+*/()\[\];,.<>| -]+',text)):return None
            begin=8+count+(count%2)
            if len(payload)<begin+count*2:return None
            advances=struct.unpack_from('<'+'h'*count,payload,begin)
            if any(v<=0 for v in advances[:-1]):return None
            x=position[1];y=position[0]
            fence=all(c in b'()[]' for c in text)
            runs.append((y,height,fence))
            for char,advance in zip(text,advances):
                glyphs.append((x,chr(char)));x+=advance
        elif function==0x521:return None
    body=[r for r in runs if not r[2]]
    if not body or len(glyphs)>128 or len({(r[0],r[1]) for r in body})!=1:return None
    baseline,height,_=body[0]
    if not height or any(abs(y-baseline)>height*0.2 for y,h,f in runs):return None
    if any(not f and h!=height for y,h,f in runs):return None
    glyphs.sort()
    if len({x for x,c in glyphs})!=len(glyphs):return None
    text=''.join(c for x,c in glyphs)
    stack=[]
    for c in text:
        if c in '([':stack.append(c)
        elif c in ')]':
            if not stack or stack.pop()!=('(' if c==')' else '['):return None
    if stack:return None
    return text


def read_wmf_number(data):
    """Decode one numeric text run, optionally preceded spatially by a sign.

    Accept only equal-size runs on one baseline; spatial math, drawing,
    scripts and unknown fonts always fall through to OCR.
    """
    try:
        records = list(_records(data))
    except ValueError:
        return None
    objects, runs = [], []
    current, position, alignment = None, (0, 0), 0
    normal = {'Euclid', 'Times New Roman', 'Arial', 'Cambria', 'Calibri', 'System'}
    for _, function, payload in records:
        if function in {0x213, 0x324, 0x325, 0x41B, 0x418, 0x817, 0x830, 0xB41, 0xF43, 0x2FA, 0x2FC}:
            return None
        if function == 0x2FB and len(payload) >= 50:
            item = (payload[18:50].split(b'\0', 1)[0].decode('ascii', errors='replace'),
                    abs(struct.unpack_from('<h', payload)[0]), struct.unpack_from('<hh', payload, 4))
            if None in objects:
                objects[objects.index(None)] = item
            else:
                objects.append(item)
        elif function == 0x12D and len(payload) >= 2:
            index = struct.unpack_from('<H', payload)[0]
            current = objects[index] if index < len(objects) else None
        elif function == 0x1F0 and len(payload) >= 2:
            index = struct.unpack_from('<H', payload)[0]
            if index < len(objects):
                objects[index] = None
        elif function == 0x214 and len(payload) >= 4:
            position = struct.unpack_from('<hh', payload)
        elif function == 0x12E and len(payload) >= 2:
            alignment = struct.unpack_from('<H', payload)[0]
        elif function in {0xA32, 0x521}:
            if current is None or current[2] != (0, 0) or alignment & 25 != 25:
                return None
            if function == 0xA32 and len(payload) >= 8:
                count, flags = struct.unpack_from('<HH', payload, 4)
                begin = 16 if flags & 6 else 8
            elif function == 0x521 and len(payload) >= 2:
                count = struct.unpack_from('<H', payload)[0]
                begin = 2
            else:
                return None
            text = payload[begin:begin + count]
            family = current[0]
            if family not in normal and not (family in {'Symbol', 'Euclid Symbol'} and text in {b'-', b'+'}):
                return None
            runs.append((position[1], position[0], current[1], text))
    if len(runs) not in {1, 2} or len({(run[1], run[2]) for run in runs}) != 1:
        return None
    runs.sort()
    if len(runs) == 2 and runs[0][3] not in {b'-', b'+'}:
        return None
    text = b''.join(run[3] for run in runs)
    return text.decode('ascii') if re.fullmatch(rb'[+-]?[0-9]+(?:[.,][0-9]+)?', text) else None

"""Read supported MathType MTEF v5 directly; reject incomplete conversions.

Binary layout: Design Science's published MTEF v5 specification, mirrored at
https://rtf2latex2e.sourceforge.net/MTEF5.html . Unknown structures are errors,
so callers can use image OCR instead of silently losing part of an equation.
"""
from dataclasses import dataclass, field
import io
import struct

import olefile


class UnsupportedMath(ValueError):
    pass


@dataclass
class Node:
    kind: int
    data: tuple = ()
    children: list = field(default_factory=list)


class Reader:
    def __init__(self, data):
        self.data, self.pos, self.count = data, 0, 0
        self.styles = {}
        self.fonts = []
        self.custom_styles = 0

    def take(self, n):
        if n < 0 or self.pos + n > len(self.data):
            raise UnsupportedMath("Truncated MTEF")
        value = self.data[self.pos:self.pos+n]
        self.pos += n
        return value

    def byte(self):
        return self.take(1)[0]

    def uint16(self):
        return int.from_bytes(self.take(2), "little")

    def uint(self):
        value = self.byte()
        return self.uint16() if value == 255 else value

    def string(self):
        end = self.data.find(b"\0", self.pos, self.pos+1024)
        if end < 0:
            raise UnsupportedMath("Unterminated MTEF string")
        value = self.take(end-self.pos)
        self.take(1)
        return value

    def nudge(self, options):
        if options & 8:
            if self.take(2) == b"\x80\x80":
                self.take(4)

    def dimensions(self):
        count, pending = self.byte(), None
        def nibble():
            nonlocal pending
            if pending is not None:
                value, pending = pending, None
                return value
            value = self.byte()
            pending = value & 15
            return value >> 4
        for _ in range(count):
            if nibble() > 4:
                raise UnsupportedMath("Unknown MTEF dimension unit")
            for _ in range(128):
                value = nibble()
                if value == 15:
                    break
                if value > 11:
                    raise UnsupportedMath("Invalid MTEF dimension")
            else:
                raise UnsupportedMath("Unterminated MTEF dimension")
        if pending not in (None, 0):
            raise UnsupportedMath("Invalid dimension padding")

    def objects(self, depth=0):
        if depth > 64:
            raise UnsupportedMath("MTEF nesting limit")
        result = []
        while True:
            tag = self.byte()
            self.count += 1
            if self.count > 20000:
                raise UnsupportedMath("MTEF record limit")
            if tag == 0:
                return result
            node = self.record(tag, depth)
            if node is not None:
                result.append(node)

    def record(self, tag, depth):
        if tag in range(10, 15):
            return None  # Logical font size, not equation content.
        if tag in (1, 2, 3, 4, 5, 6):
            options = self.byte()
            self.nudge(options)
            if tag == 1:
                if options & ~15:
                    raise UnsupportedMath("Unknown LINE options")
                if options & 4:
                    self.take(2)
                if options & 2:
                    raise UnsupportedMath("Embedded ruler")
                return Node(tag, (), [] if options & 1 else self.objects(depth+1))
            if tag == 2:
                if options & ~63 or options & 32 or options & 20 == 20:
                    raise UnsupportedMath("Character without unambiguous MTCode")
                typeface, code = self.byte()-128, self.uint16()
                if options & 4:
                    self.take(1)
                if options & 16:
                    self.take(2)
                embell = self.objects(depth+1) if options & 1 else []
                if any(n.kind != 6 for n in embell):
                    raise UnsupportedMath("Unexpected character embellishment")
                return Node(tag, (code, typeface), embell)
            if tag == 3:
                if options & ~8:
                    raise UnsupportedMath("Unknown template options")
                selector, variation = self.byte(), self.byte()
                if variation & 128:
                    variation = (variation & 127) | (self.byte() << 8)
                specific = self.byte()
                return Node(tag, (selector, variation, specific), self.objects(depth+1))
            if tag == 4:
                if options & ~10 or options & 2:
                    raise UnsupportedMath("Pile with unsupported ruler/options")
                align, valign = self.byte(), self.byte()
                return Node(tag, (align, valign), self.objects(depth+1))
            if tag == 5:
                if options & ~8:
                    raise UnsupportedMath("Unknown matrix options")
                self.take(3)  # Vertical/horizontal justification.
                rows, cols = self.byte(), self.byte()
                if not rows or not cols or rows*cols > 4096:
                    raise UnsupportedMath("Invalid matrix dimensions")
                partitions = self.take((rows+4)//4 + (cols+4)//4)
                if any(partitions):
                    raise UnsupportedMath("Matrix partition lines")
                return Node(tag, (rows, cols), self.objects(depth+1))
            if options & ~8:
                raise UnsupportedMath("Unknown embellishment options")
            return Node(tag, (self.byte(),))
        if tag == 7:
            self.take(self.byte()*3)
        elif tag == 8:
            font, style = self.uint(), self.byte()
            self.custom_styles += 1
            if 0 < font <= len(self.fonts) and style & ~3 == 0:
                if self.fonts[font-1].lower() in {b"times new roman",b"times",b"arial",b"calibri",b"cambria",b"courier new"}:
                    self.styles[-self.custom_styles] = style | 256
        elif tag == 9:
            size = self.byte()
            self.take(2 if size == 101 else 3 if size == 100 else 1)
        elif tag == 15:
            self.uint()
        elif tag == 16:
            options = self.byte()
            if options & ~5:
                raise UnsupportedMath("Unknown color options")
            self.take(8 if options & 1 else 6)
            if options & 4:
                self.string()
        elif tag == 17:
            self.uint(); self.fonts.append(self.string())
        elif tag == 18:
            if self.byte() != 0:
                raise UnsupportedMath("Unknown equation preferences")
            self.dimensions(); self.dimensions()
            for index in range(1, self.byte()+1):
                font = self.uint()
                self.styles[index] = self.byte() if font else 0
        elif tag == 19:
            self.string()
        elif tag == 102:
            # MathType's length-delimited MT_COMMENT metadata record.
            self.take(self.uint())
        else:
            raise UnsupportedMath(f"Unknown MTEF record {tag}")
        return None


_CHAR = dict(zip("αβγδεζηθικλμνξπρστυφχψωΓΔΘΛΞΠΣΥΦΨΩ",
    ("\\"+s+" " for s in "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi pi rho sigma tau upsilon varphi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega".split())))
_CHAR.update({"−":"-", "⋅":r"\cdot ", "×":r"\times ", "÷":r"\div ",
    "≤":r"\leq ", "≥":r"\geq ", "≠":r"\ne ", "≈":r"\approx ", "≃":r"\simeq ",
    "∞":r"\infty ", "¥":r"\infty ", "∈":r"\in ", "∉":r"\notin ", "∀":r"\forall ", "∃":r"\exists ",
    "→":r"\rightarrow ", "←":r"\leftarrow ", "⇒":r"\Rightarrow ", "⇔":r"\Leftrightarrow ",
    "↑":r"\uparrow ", "↓":r"\downarrow ", "ℝ":r"\mathbb{R}", "∘":r"\circ ",
    "ϕ":r"\phi ", "∂":r"\partial ", "∑":r"\sum ", "∏":r"\prod ", "∫":r"\int ",
    "±":r"\pm ", "∓":r"\mp ", "∪":r"\cup ", "∩":r"\cap ", "∅":r"\varnothing ",
    "\xa0":r"\,", "\uef02":r"\,", "\uef04":r"\;", "\uef07":r"\,"})
_ESCAPE = {"{":r"\{", "}":r"\}", "_":r"\_", "%":r"\%", "#":r"\#", "&":r"\&", "$":r"\$", "\\":r"\backslash "}
_ACCENTS = {2:r"\dot", 3:r"\ddot", 4:r"\dddot", 8:r"\tilde", 9:r"\hat",
            11:r"\vec", 12:r"\overleftarrow", 13:r"\overleftrightarrow", 17:r"\overline"}
_FENCES = {ord(k):v for k,v in {"(":"(", ")":")", "[":"[", "]":"]", "{":r"\{", "}":r"\}",
    "|":"|", "‖":r"\Vert", "⌊":r"\lfloor", "⌋":r"\rfloor", "⌈":r"\lceil", "⌉":r"\rceil",
    "〈":r"\langle", "〉":r"\rangle", "⟨":r"\langle", "⟩":r"\rangle"}.items()}


def _character(node, styles):
    code, face = node.data
    char = chr(code)
    if char in _CHAR:
        value = _CHAR[char]
    elif 32 <= code < 127 and char not in "^~":
        value = _ESCAPE.get(char, char)
    else:
        raise UnsupportedMath(f"Unsupported MTCode U+{code:04X}")
    custom = face < 0 and bool(styles.get(face, 0) & 256)
    if face not in (*range(1,13),24) and not custom:
        raise UnsupportedMath(f"Unsupported custom typeface {face}")
    if face in (1, 2) or (custom and not styles[face] & 2):
        value = r"\mathrm{" + value + "}"
    if face == 7 or styles.get(face, 0) & 1:
        value = r"\boldsymbol{" + value + "}"
    for embell in node.children:
        code = embell.data[0]
        if code in (5, 6, 18):
            value = "{"+value+"}" + {5:"'", 6:"''", 18:"'''"}[code]
        elif code in _ACCENTS:
            value = _ACCENTS[code] + "{" + value + "}"
        else:
            raise UnsupportedMath(f"Unsupported embellishment {code}")
    return value


def _sequence(nodes, styles):
    parts = []
    for node in nodes:
        if node.kind == 3 and node.data[0] in (27, 28, 29):
            selector, variation, _ = node.data
            if variation & ~1 or any(n.kind != 1 for n in node.children):
                raise UnsupportedMath("Unsupported script variation")
            slots = [_sequence(n.children, styles) for n in node.children]
            if len(slots) != 2:
                raise UnsupportedMath("Unexpected number of script slots")
            sub, sup = slots
            if (selector == 27 and sup) or (selector == 28 and sub):
                raise UnsupportedMath("Script slot/selector mismatch")
            suffix = ("_{"+sub+"}" if sub else "") + ("^{"+sup+"}" if sup else "")
            if not suffix:
                raise UnsupportedMath("Empty script")
            base = "" if variation & 1 else parts.pop() if parts else ""
            parts.append("{"+base+"}"+suffix)
        else:
            parts.append(_render(node, styles))
    return "".join(parts)


def _render(node, styles):
    if node.kind == 1:
        return _sequence(node.children, styles)
    if node.kind == 2:
        return _character(node, styles)
    if node.kind == 4:
        if any(n.kind != 1 for n in node.children):
            raise UnsupportedMath("Unexpected pile content")
        align = {1:"l", 2:"c", 3:"r"}.get(node.data[0])
        if align is None:
            raise UnsupportedMath("Unsupported pile alignment")
        return r"\begin{array}{"+align+"}"+r"\\".join(_render(n, styles) for n in node.children)+r"\end{array}"
    if node.kind == 5:
        rows, cols = node.data
        if len(node.children) != rows*cols or any(n.kind != 1 for n in node.children):
            raise UnsupportedMath("Matrix cell count mismatch")
        values = [_render(n, styles) for n in node.children]
        return r"\begin{matrix}"+r"\\".join("&".join(values[i:i+cols]) for i in range(0,len(values),cols))+r"\end{matrix}"
    if node.kind != 3:
        raise UnsupportedMath("Unexpected structural node")
    selector, variation, specific = node.data
    if specific not in ((0,1,2) if selector <= 9 else (0,1) if selector == 15 else (0,)):
        raise UnsupportedMath("Unknown template-specific options")
    slots = [n for n in node.children if n.kind == 1]
    decorations = [n for n in node.children if n.kind != 1]
    if any(n.kind != 2 or n.children for n in decorations):
        raise UnsupportedMath("Unexpected template decoration")
    values = [_render(n, styles) for n in slots]
    if selector == 36:
        # MTEF tvST_UP (0x0002): a lower-left to upper-right strike.
        # The corpus uses it on the existential quantifier: ∄, not ∃.
        # Do not reinterpret arbitrary crossed-out expressions as negation.
        if variation == 2 and not decorations and len(values) == 1 and values[0].strip() == r"\exists":
            return r"\nexists "
        raise UnsupportedMath(f"Unsupported overstrike {variation}")
    if selector <= 7:
        if variation & ~3 or len(values) != 1 or len(decorations) != bool(variation&1)+bool(variation&2):
            raise UnsupportedMath("Unsupported fence structure")
        try:
            glyphs = iter(_FENCES[n.data[0]] for n in decorations)
            left = next(glyphs) if variation&1 else "."
            right = next(glyphs) if variation&2 else "."
        except KeyError as exc:
            raise UnsupportedMath("Unsupported fence glyph") from exc
        return r"\left"+left+" "+values[0]+r"\right"+right
    if selector == 10:
        if variation not in (0,1) or decorations or len(values) not in (1,2):
            raise UnsupportedMath("Unsupported root structure")
        if variation == 0 and len(values) == 2 and values[1]:
            raise UnsupportedMath("Unexpected square root index")
        if variation == 1 and (len(values) != 2 or not values[1]):
            raise UnsupportedMath("Missing root index")
        return r"\sqrt"+("["+values[1]+"]" if variation else "")+"{"+values[0]+"}"
    if selector == 11:
        if variation & ~7 or decorations or len(values) != 2:
            raise UnsupportedMath("Unsupported fraction structure")
        a,b = values
        # Preserve numerator/denominator grouping even for a slanted bar.
        return r"\frac{"+a+"}{"+b+"}"
    if selector in (12,13):
        if variation & ~1 or decorations or len(values) != 1:
            raise UnsupportedMath("Unsupported bar structure")
        command = r"\underline" if selector == 12 else r"\overline"
        value = command+"{"+values[0]+"}"
        return command+"{"+value+"}" if variation&1 else value
    if selector in (31,32,33):
        if len(values) != 1 or len(decorations) != 1:
            raise UnsupportedMath("Unsupported accent structure")
        if selector == 31:
            if variation not in (1,2,3):
                raise UnsupportedMath("Unsupported vector variation")
            command = {1:r"\overleftarrow",2:r"\overrightarrow",3:r"\overleftrightarrow"}[variation]
            allowed = {1:{0x20D6,0x2190},2:{0x20D7,0x2192},3:{0x20E1,0x2194}}[variation]
        else:
            if variation:
                raise UnsupportedMath("Unsupported accent variation")
            command = r"\widetilde" if selector == 32 else r"\widehat"
            allowed = {0x303} if selector == 32 else {0x302}
        if decorations[0].data[0] not in allowed:
            raise UnsupportedMath("Accent glyph/variation mismatch")
        return command+"{"+values[0]+"}"
    if selector in range(15,23):
        operators = {0x222B:r"\int",0x222C:r"\iint",0x222D:r"\iiint",0x222E:r"\oint",
                     0x2211:r"\sum",0x220F:r"\prod",0x2210:r"\coprod",0x22C3:r"\bigcup",0x22C2:r"\bigcap"}
        if len(values) != 3 or len(decorations) != 1 or decorations[0].data[0] not in operators:
            raise UnsupportedMath("Unsupported large operator structure")
        body, upper, lower = values
        return operators[decorations[0].data[0]]+("_{"+lower+"}" if lower else "")+("^{"+upper+"}" if upper else "")+" "+body
    raise UnsupportedMath(f"Unsupported template {selector}/{variation}")


def mtef_to_latex(data):
    reader = Reader(data)
    if reader.byte() != 5:
        raise UnsupportedMath("Only MTEF v5 is supported")
    reader.take(4)
    reader.string()
    if reader.byte() & ~1:
        raise UnsupportedMath("Unknown equation options")
    nodes = reader.objects()
    if any(reader.take(len(data)-reader.pos)):
        raise UnsupportedMath("Unconsumed MTEF content")
    result = _sequence(nodes, reader.styles).strip()
    if not result:
        raise UnsupportedMath("Empty MTEF equation")
    return result


def ole_to_latex(data):
    if len(data) > 2*1024*1024:
        raise UnsupportedMath("OLE equation too large")
    with olefile.OleFileIO(io.BytesIO(data)) as ole:
        if not ole.exists("Equation Native"):
            raise UnsupportedMath("No Equation Native stream")
        native = ole.openstream("Equation Native").read()
    if len(native) < 28:
        raise UnsupportedMath("Truncated Equation Native header")
    header_size, = struct.unpack_from("<H", native)
    object_size, = struct.unpack_from("<I", native, 8)
    if header_size != 28 or not 0 < object_size <= len(native)-header_size:
        raise UnsupportedMath("Invalid Equation Native length")
    return mtef_to_latex(native[header_size:header_size+object_size])

"""Conservative pixel reading of one blue function curve with green axis ticks.

No values are generated by a language model. Unsupported plots return None.
All reported coordinates are approximate measurements, not source tabular data.
"""
import csv
import io
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image


def _axes_and_curve(pixels):
    a=np.asarray(pixels).astype('int16')
    dark=a.max(axis=2)<100
    x0=int(dark.sum(axis=0).argmax());y0=int(dark.sum(axis=1).argmax())
    h,w=dark.shape
    if dark[:,x0].sum()<h*.4 or dark[y0,:].sum()<w*.4:return None
    if not w*.05<x0<w*.8 or not h*.2<y0<h*.95:return None
    blue=(a[:,:,2]-a[:,:,0]>60)&(a[:,:,2]-a[:,:,1]>35)&(a[:,:,2]>100)
    blue[:,:x0]=False
    ys,xs=np.where(blue)
    if len(xs)<80:return None
    return x0,y0,xs,ys


def calibrate_function_chart(pixels, words):
    axes=_axes_and_curve(pixels)
    if axes is None:return None
    x0,y0,xs,ys=axes
    h,w=np.asarray(pixels).shape[:2]
    xt=[];yt=[]
    for word in words:
        if word['confidence']<80 or not re.fullmatch(r'-?\d+(?:[.,]\d+)?',word['text']):continue
        value=float(word['text'].replace(',','.'))
        left,top,width,height=word['bbox'];x=left+width/2;y=top+height/2
        if value>0 and x>x0+20 and y0<y<y0+h*.13:xt.append((value,x))
        if value>0 and x0-w*.15<x<x0 and y<y0-15:yt.append((value,y))
    if len(xt)<3 or len(yt)<3:return None
    def fit(ticks):
        values=np.array([v for v,p in ticks]);positions=np.array([p for v,p in ticks])
        if len(set(values))!=len(values):return None
        slope,offset=np.polyfit(values,positions,1)
        if abs(slope)<8 or np.max(abs(positions-(slope*values+offset)))>abs(slope)*.08:return None
        return float(slope),float(offset)
    xf=fit(xt);yf=fit(yt)
    if xf is None or yf is None:return None
    sx,bx=xf;sy,by=yf
    if sx<=0 or sy>=0 or abs(bx-x0)>sx*.15 or abs(by-y0)>abs(sy)*.15:return None
    if xs.max()-xs.min()<sx:return None
    # A vertical slice must describe one function value, not several curves.
    for x in np.unique(xs):
        column=np.sort(ys[xs==x])
        if column.max()-column.min()>abs(sy)*.5:return None
        if len(column)>1 and np.max(np.diff(column))>max(3,abs(sy)*.04):return None
    unique=np.unique(xs)
    if np.max(np.diff(unique))>3:return None
    def point(role,x,y):
        return dict(role=role,x=round((float(x)-bx)/sx,3),y=round((float(y)-by)/sy,3),
                    pixel=[round(float(x),2),round(float(y),2)])
    first=xs.min();last=xs.max()
    high=ys.min();low=ys.max()
    # Several equally high peaks (or a flat interval) must not be collapsed
    # into a fictitious midpoint between distinct extrema.
    for selected in (xs[ys<=high+2],xs[ys>=low-2]):
        if selected.max()-selected.min()>max(sx*.3,(last-first)*.08):return None
    points=[point('start',first,np.median(ys[xs==first])),
            point('maximum',np.median(xs[ys<=high+2]),high),
            point('minimum',np.median(xs[ys>=low-2]),low),
            point('end',last,np.median(ys[xs==last]))]
    return dict(method='axis_tick_ocr_and_blue_curve_pixels',approximate=True,
                x_ticks=xt,y_ticks=yt,x_calibration=xf,y_calibration=yf,points=points,
                scope='visible_curve_only_not_arbitrary_question_domain')


def read_function_chart(image):
    if not shutil.which('tesseract'):return None
    with Image.open(image) as original:pixels=np.array(original.convert('RGB'))
    if _axes_and_curve(pixels) is None:return None
    a=pixels.astype('int16')
    green=(a[:,:,1]-a[:,:,0]>20)&(a[:,:,1]-a[:,:,2]>20)&(a[:,:,1]<220)
    masked=np.full_like(pixels,255);masked[green]=0
    with tempfile.TemporaryDirectory(prefix='chart-ticks-') as folder:
        path=Path(folder)/'ticks.png';Image.fromarray(masked).save(path)
        result=subprocess.run(['tesseract',str(path),'stdout','--psm','6','tsv'],
                              capture_output=True,text=True,timeout=30,env=dict(os.environ,OMP_THREAD_LIMIT='2'))
    if result.returncode:return None
    words=[]
    for row in csv.DictReader(io.StringIO(result.stdout),delimiter='\t'):
        try:words.append(dict(text=row['text'].strip(),confidence=float(row['conf']),bbox=[int(row[k]) for k in ('left','top','width','height')]))
        except (KeyError,TypeError,ValueError):continue
    return calibrate_function_chart(pixels,words)


def chart_reading_text(result):
    def value(number):
        return str(round(number)) if abs(number-round(number))<0.08 else str(round(number,2))
    roles={'start':'điểm đầu','maximum':'điểm cao nhất','minimum':'điểm thấp nhất','end':'điểm cuối'}
    points='; '.join(roles[p['role']]+' ≈ ('+value(p['x'])+'; '+value(p['y'])+')' for p in result['points'])
    return 'Đọc đồ thị từ nhãn trục và pixel đường cong (xấp xỉ, không phải bảng số liệu gốc): '+points+'.'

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

def adapt_infer_dtype(model, dtype, torch_module):
    """Adapt only this model instance's hardcoded BF16 input/autocast sites.

    DeepSeek's upstream infer() fixes torch.bfloat16 independently of the model
    weights. Loading weights as FP16 alone does not make it run on T4/P100.
    Clone the method with a private dtype binding; leave torch and the shared
    Hugging Face module/cache unchanged. Pinned model revisions make this
    adaptation reproducible. No global monkeypatches or model-file edits.
    """
    if dtype == torch_module.bfloat16:
        return 0
    import ast
    import inspect
    import textwrap
    import types
    original = model.infer.__func__
    if original.__closure__:
        raise RuntimeError('Cannot adapt a model infer method with closure state')
    tree = ast.parse(textwrap.dedent(inspect.getsource(original)))

    class DtypeAdapter(ast.NodeTransformer):
        count = 0

        def visit_Attribute(self, node):
            if isinstance(node.value, ast.Name) and node.value.id == 'torch' and (node.attr == 'bfloat16'):
                self.count += 1
                return ast.copy_location(ast.Name(id='_docx_infer_dtype', ctx=ast.Load()), node)
            return self.generic_visit(node)
    adapter = DtypeAdapter()
    tree = ast.fix_missing_locations(adapter.visit(tree))
    if adapter.count:
        namespace = dict(original.__globals__)
        namespace['_docx_infer_dtype'] = dtype
        exec(compile(tree, inspect.getsourcefile(original) or '<ocr-infer-dtype>', 'exec'), namespace)
        model.infer = types.MethodType(namespace[original.__name__], model)
    return adapter.count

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
