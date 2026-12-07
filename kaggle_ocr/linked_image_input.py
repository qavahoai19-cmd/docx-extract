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
