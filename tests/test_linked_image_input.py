import io
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from kaggle_ocr.linked_image_input import prepare_linked_images, restore_linked_formulas, W, R, A, REL


def fixture_docx(tmp_path, target, label='', repeat=1):
    drawing = f'<w:r><w:drawing><wp:docPr descr="{label}"/><a:blip r:link="rId1"/></w:drawing></w:r>'
    xml = f'<w:document xmlns:w="{W}" xmlns:r="{R}" xmlns:a="{A}" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"><w:body><w:p><w:r><w:t>BEFORE</w:t></w:r>{drawing * repeat}<w:r><w:t>AFTER</w:t></w:r></w:p></w:body></w:document>'
    path = tmp_path / 'source.docx'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('word/document.xml', xml)
        archive.writestr('word/_rels/document.xml.rels', f'<Relationships xmlns="{REL}"><Relationship Id="rId1" Target="{target}" TargetMode="External" Type="image"/></Relationships>')
        archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
    return path


def test_url_formula_preserves_position_and_plus_without_network(tmp_path):
    source = fixture_docx(tmp_path, 'https://latex.codecogs.com/gif.latex?x+2%3Cy', label='x+2y')
    original = source.read_bytes()
    def no_network(*args, **kwargs):
        raise AssertionError('URL already contains the formula')
    output, tokens, report = prepare_linked_images(source, tmp_path / 'ready.docx', no_network)
    with zipfile.ZipFile(output) as archive:
        text = ''.join(ET.fromstring(archive.read('word/document.xml')).itertext())
    assert restore_linked_formulas(text, tokens) == 'BEFORE$x+2<y$AFTER'
    assert report[0]['needs_review']  # URL and alt text disagree; do not silently accept it.
    assert source.read_bytes() == original


def test_unavailable_image_is_visible_and_alt_is_unverified(tmp_path):
    def unavailable(*args, **kwargs):
        raise TimeoutError()
    source = fixture_docx(tmp_path, 'https://example.com/image.png', label='M')
    _, tokens, report = prepare_linked_images(source, tmp_path / 'alt.docx', unavailable)
    assert list(tokens.values()) == ['$M$']
    assert report[0]['status'] == 'alt_text_unverified' and report[0]['needs_review']
    source = fixture_docx(tmp_path, 'https://example.com/image.png', label='Image 1')
    _, tokens, report = prepare_linked_images(source, tmp_path / 'missing.docx', unavailable)
    assert 'ẢNH 1' in list(tokens.values())[0]
    assert report[0]['status'] == 'unresolved' and report[0]['needs_review']


def test_repeated_relationship_downloads_once_and_embeds_every_occurrence(tmp_path):
    image = io.BytesIO()
    Image.new('RGBA', (20, 20), (0, 0, 0, 0)).save(image, 'PNG')
    calls = []
    def fetch(*args, **kwargs):
        calls.append(args[0])
        return SimpleNamespace(content=image.getvalue(), raise_for_status=lambda: None)
    source = fixture_docx(tmp_path, 'https://example.com/image.png', repeat=2)
    output, tokens, report = prepare_linked_images(source, tmp_path / 'embedded.docx', fetch)
    with zipfile.ZipFile(output) as archive:
        xml = ET.fromstring(archive.read('word/document.xml'))
        blips = list(xml.iter('{' + A + '}blip'))
        assert len(blips) == 2 and all(b.get('{' + R + '}embed') == 'rId1' for b in blips)
        png = archive.read('word/media/linked_000002.png')
        assert Image.open(io.BytesIO(png)).getpixel((0, 0)) == (255, 255, 255)
    assert len(calls) == 1 and len(report) == 2 and not tokens
