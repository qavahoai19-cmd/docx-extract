import io
import zipfile
from pathlib import Path

from lxml import etree
from PIL import Image

from kaggle_ocr.docx_ocr_pipeline import readable_png, prepare_occurrences, repetitive_rows, normalize_word_containers, transcription_only, W, R, A, V


def tiny_image():
    image = Image.new('RGBA', (12, 8), 'white')
    image.putpixel((5, 4), (0, 0, 0, 255))
    output = io.BytesIO()
    image.save(output, 'PNG')
    return output.getvalue()


def test_tiny_formula_and_palette_transparency_are_not_discarded():
    converted = Image.open(io.BytesIO(readable_png(tiny_image())))
    assert converted.mode == 'RGB' and max(converted.size) >= 768
    image = Image.new('P', (12, 8), 1)
    image.putpalette([0, 0, 0, 255, 255, 255] + [0] * 762)
    image.putpixel((5, 4), 0)
    buffer = io.BytesIO()
    image.save(buffer, 'PNG', transparency=bytes([255, 0]))
    assert readable_png(buffer.getvalue()).startswith(b'\x89PNG')


def test_ole_and_drawing_images_keep_distinct_positions_and_share_content(tmp_path):
    source = tmp_path/'source.docx'
    drawing = '<w:drawing><a:blip r:embed="img"/></w:drawing>'
    ole = '<w:object><v:shape><v:imagedata r:id="img"/></v:shape></w:object>'
    xml = f'<w:document xmlns:w="{W}" xmlns:r="{R}" xmlns:a="{A}" xmlns:v="{V}"><w:body><w:p><w:r><w:t>BEFORE</w:t>{drawing}<w:t>MIDDLE</w:t>{ole}<w:t>AFTER</w:t></w:r></w:p></w:body></w:document>'
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('word/document.xml', xml)
        archive.writestr('word/_rels/document.xml.rels', '<Relationships><Relationship Id="img" Target="media/small.png"/></Relationships>')
        archive.writestr('word/media/small.png', tiny_image())
    cache = {}
    output, records = prepare_occurrences(source, tmp_path/'out', cache)
    assert len(records) == 2 and len(cache) == 1
    assert all(r['status'] == 'ready_for_ocr' for r in records)
    with zipfile.ZipFile(output) as archive:
        text = ''.join(etree.fromstring(archive.read('word/document.xml')).itertext())
    assert text == 'BEFORE'+records[0]['token']+'MIDDLE'+records[1]['token']+'AFTER'


def test_missing_source_picture_remains_a_reported_occurrence(tmp_path):
    source = tmp_path/'missing.docx'
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('word/document.xml', f'<w:document xmlns:w="{W}" xmlns:r="{R}" xmlns:a="{A}"><w:body><w:p><w:r><w:drawing><a:blip r:embed="absent"/></w:drawing></w:r></w:p></w:body></w:document>')
        archive.writestr('word/_rels/document.xml.rels', '<Relationships/>')
    _, records = prepare_occurrences(source, tmp_path/'out', {})
    assert len(records) == 1 and records[0]['status'] == 'unresolved'
    assert records[0]['error']


def test_native_equation_survives_bad_preview_without_calling_ocr(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from kaggle_ocr import docx_ocr_pipeline as corpus
    source=tmp_path/'formula.docx'
    with zipfile.ZipFile(source,'w') as archive:
        archive.writestr('word/document.xml',f'<w:document xmlns:w="{W}" xmlns:r="{R}" xmlns:v="{V}" xmlns:o="urn:schemas-microsoft-com:office:office"><w:body><w:p><w:r><w:object><v:shape><v:imagedata r:id="preview"/></v:shape><o:OLEObject r:id="formula"/></w:object></w:r></w:p></w:body></w:document>')
        archive.writestr('word/_rels/document.xml.rels','<Relationships><Relationship Id="preview" Target="media/bad.wmf"/><Relationship Id="formula" Target="embeddings/formula.bin"/></Relationships>')
        archive.writestr('word/media/bad.wmf',b'invalid preview')
        archive.writestr('word/embeddings/formula.bin',b'equation fixture')
    monkeypatch.setattr(corpus,'ole_to_latex',lambda data:r'\frac{x+1}{2}',raising=False)
    def no_native_raster(items,cache):
        assert not items, 'Decoded native formulas must not be sent to the rasterizer'
        return {}
    monkeypatch.setattr(corpus,'render_media',no_native_raster)
    def pandoc(command,**kwargs):
        Path(command[-1]).write_text('BEFORE DOCXIMAGETOKEN000001END AFTER',encoding='utf-8')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(corpus.subprocess,'run',pandoc)
    reader=SimpleNamespace(recognize=lambda *args: (_ for _ in ()).throw(AssertionError('Native equation must not use OCR')))
    rows=corpus.audit_corpus([source],tmp_path/'output',lambda p,out:(p,{},[]),reader)
    assert rows[0]['images'][0]['status']=='native_equation'
    assert rows[0]['native_equations']==1 and rows[0]['recognized']==0
    assert 'BEFORE \n\n$\\frac{x+1}{2}$\n\n AFTER' == (Path(rows[0]['folder'])/'final.md').read_text(encoding='utf-8')


def test_observed_repetitive_table_is_flagged_without_rejecting_short_formulas():
    repeated = '<table>' + ''.join(f'<tr><td>{i}</td><td>100</td></tr>' for i in range(30)) + '</table>'
    assert repetitive_rows(repeated)
    assert not repetitive_rows('x')
    assert not repetitive_rows(r'$\frac{x+1}{2}$')
    assert not repetitive_rows('<tr><td>A</td><td>100</td></tr>')


def test_native_textbox_preserves_table_and_surrounding_text():
    xml = f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>BEFORE</w:t><w:drawing><w:txbxContent><w:p><w:r><w:t>BOX</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>CELL</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:txbxContent></w:drawing><w:t>AFTER</w:t></w:r><w:r><w:t>END</w:t></w:r></w:p></w:body></w:document>'
    document = etree.fromstring(xml)
    normalize_word_containers(document)
    assert ''.join(document.itertext()) == 'BEFOREBOXCELLAFTEREND'
    assert len(list(document.iter('{'+W+'}tbl'))) == 1
    assert not list(document.iter('{'+W+'}drawing'))


def test_modern_and_fallback_picture_is_only_read_once():
    xml = f'<w:document xmlns:w="{W}" xmlns:a="{A}" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><w:body><w:p><w:r><mc:AlternateContent><mc:Choice><w:drawing><a:blip/></w:drawing></mc:Choice><mc:Fallback><w:drawing><a:blip/></w:drawing></mc:Fallback></mc:AlternateContent></w:r></w:p></w:body></w:document>'
    document = etree.fromstring(xml)
    normalize_word_containers(document)
    assert len(list(document.iter('{'+W+'}drawing'))) == 1


def test_grounding_box_is_not_counted_as_transcribed_content():
    assert transcription_only('<|ref|>image<|/ref|><|det|>[[0,0,999,999]]<|/det|>\n![](images/0.jpg)') == ''
    assert transcription_only('<|ref|>text<|/ref|><|det|>[[0,0,1,1]]<|/det|>\n$x+1$') == '$x+1$'
    assert transcription_only('{"Line":{"line":["(0,0)--(1,1)"],"line_endpoint":[]}}') == ''
    assert transcription_only('I am sorry, but the image provided is not a data chart.') == ''


def test_cached_image_metadata_does_not_become_successful_ocr(tmp_path, monkeypatch):
    import hashlib, json
    from types import SimpleNamespace
    from kaggle_ocr import docx_ocr_pipeline as corpus
    image = tmp_path/'image.png'
    image.write_bytes(tiny_image())
    root = tmp_path/'result'
    cache = root/'ocr'/hashlib.sha256(image.read_bytes()).hexdigest()
    cache.mkdir(parents=True)
    raw = '<|ref|>image<|/ref|><|det|>[[0,0,999,999]]<|/det|>\n![](images/0.jpg)'
    (cache/'result.json').write_text(json.dumps({'text':raw,'errors':[]}),encoding='utf-8')
    monkeypatch.setattr(corpus,'prepare_occurrences',lambda p,f,c:(p,[{'token':'TOKEN','png':str(image),'status':'ready_for_ocr'}]))
    def pandoc(command, **kwargs):
        Path(command[-1]).write_text('TOKEN',encoding='utf-8')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(corpus.subprocess,'run',pandoc)
    reader = SimpleNamespace(recognize=lambda *args: (_ for _ in ()).throw(AssertionError('Should reuse checkpoint')))
    rows = corpus.audit_corpus([tmp_path/'source.docx'],root,lambda p,out:(p,{},[]),reader)
    assert rows[0]['recognized'] == 0
    assert rows[0]['images'][0]['status'] == 'ocr_failed'
    assert json.loads((cache/'result.json').read_text(encoding='utf-8'))['text'] == raw
    monkeypatch.setattr(corpus,'fallback_ocr_regions',lambda image:[{'text':'3cm','confidence':92.7,'bbox':[20,30,40,10]}])
    recovered=corpus.audit_corpus([tmp_path/'source.docx'],root,lambda p,out:(p,{},[]),reader)
    assert recovered[0]['images'][0]['status']=='ocr_regions_partial'
    assert recovered[0]['status']=='unresolved'  # not silently reported as complete
    final=(Path(recovered[0]['folder'])/'final.md').read_text(encoding='utf-8')
    assert '3cm' in final and str(image) in final and 'CHƯA OCR' not in final
    assert recovered[0]['images'][0]['ocr_regions'][0]['bbox']==[20,30,40,10]
    import itertools
    clock=itertools.count()
    monkeypatch.setattr(corpus.time,'perf_counter',lambda:float(next(clock)))
    timed=corpus.audit_corpus([tmp_path/'source.docx']*2,root,lambda p,out:(p,{},[]),reader)
    assert timed[0]['timing']['processing_s']==timed[1]['timing']['processing_s']>0
    for row in timed:
        timing=row['timing']
        steps=sum(timing[k] for k in ('read_links_s','prepare_images_s','convert_word_s','ocr_restore_s','write_output_s','overhead_s'))
        assert steps==timing['processing_s']
        assert timing['wall_s']==timing['processing_s']+timing['model_load_s']
        assert timing['scope']=='per_file_not_cumulative'
    assert 'Thời gian file:' in corpus.timing_html(timed)


def test_tsv_text_regions_preserve_duplicate_labels_and_locations():
    from kaggle_ocr.docx_ocr_pipeline import parse_text_regions
    tsv='left\ttop\twidth\theight\tconf\ttext\n10\t0\t30\t10\t92.7\t3cm\n0\t40\t30\t10\t93\t3cm\n50\t40\t30\t10\t92\t3cm\n10\t80\t30\t10\t92.9\t6cm\n0\t0\t1\t1\t20\tjunk\n'
    regions=parse_text_regions(tsv)
    assert [r['text'] for r in regions]==['3cm','3cm','3cm','6cm']
    assert regions[1]['bbox']!=regions[2]['bbox']


def test_portable_export_contains_the_actual_diagram(tmp_path):
    from kaggle_ocr.docx_ocr_pipeline import portable_exam_bundle
    diagram=tmp_path/'figure.png'
    diagram.write_bytes(tiny_image())
    final=tmp_path/'final.md'
    final.write_text('3cm\n\n![]('+str(diagram)+')',encoding='utf-8')
    with zipfile.ZipFile(io.BytesIO(portable_exam_bundle(final))) as archive:
        markdown=archive.read('final.md').decode('utf-8')
        assert 'assets/figure.png' in markdown and str(tmp_path) not in markdown
        assert archive.read('assets/figure.png')==diagram.read_bytes()


def test_color_line_removal_preserves_black_labels_and_coordinates():
    from kaggle_ocr.docx_ocr_pipeline import isolate_dark_text
    image=Image.new('RGB',(30,20),'white')
    image.putpixel((5,6),(0,0,0))
    image.putpixel((7,8),(0,0,180))
    result=isolate_dark_text(image)
    assert result.size==image.size
    assert result.getpixel((5,6))==(0,0,0)
    assert result.getpixel((7,8))==(255,255,255)


def test_generated_chart_table_cannot_replace_source_image(tmp_path,monkeypatch):
    import json,hashlib
    from types import SimpleNamespace
    from kaggle_ocr import docx_ocr_pipeline as corpus
    image=tmp_path/'graph.png';image.write_bytes(tiny_image())
    root=tmp_path/'output'
    cache=root/'ocr'/hashlib.sha256(image.read_bytes()).hexdigest();cache.mkdir(parents=True)
    wrong='<table><tr><th>x</th><th>y</th></tr><tr><td>4</td><td>1</td></tr><tr><td>5</td><td>0</td></tr></table>'
    (cache/'result.json').write_text(json.dumps({'text':wrong,'errors':[]}),encoding='utf-8')
    monkeypatch.setattr(corpus,'prepare_occurrences',lambda p,f,c:(p,[{'token':'GRAPH','png':str(image),'status':'ready_for_ocr'}]))
    def pandoc(command,**kwargs):
        Path(command[-1]).write_text('QUESTION GRAPH ANSWERS',encoding='utf-8')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(corpus.subprocess,'run',pandoc)
    rows=corpus.audit_corpus([tmp_path/'exam.docx'],root,lambda p,out:(p,{},[]),SimpleNamespace())
    folder=Path(rows[0]['folder'])
    final=(folder/'final.md').read_text(encoding='utf-8')
    assert wrong not in final and str(image) in final
    assert final.index('QUESTION')<final.index(str(image))<final.index('ANSWERS')
    assert wrong in (folder/'review.md').read_text(encoding='utf-8')
    assert rows[0]['images'][0]['status']=='ocr_structure_unverified'
    assert rows[0]['transcribed']==0 and rows[0]['unverified_structures']==1


def test_diagram_in_word_table_does_not_break_question_and_answer_rows():
    from kaggle_ocr.docx_ocr_pipeline import restore_image_token
    text='| Question | GRAPH |\n| --- | --- |\n| A. x=4 | D. x=2 |'
    fixed=restore_image_token(text,'GRAPH','\n\n![](graph.png)\n\n')
    assert fixed.splitlines()==['| Question | ![](graph.png) |','| --- | --- |','| A. x=4 | D. x=2 |']


def test_word_html_table_keeps_inline_diagram_and_safe_math(tmp_path):
    from kaggle_ocr.docx_ocr_pipeline import restore_image_token,portable_exam_bundle
    image=tmp_path/'graph.png';image.write_bytes(tiny_image())
    table='<table><tr><td>QUESTION</td><td>GRAPH</td></tr><tr><td>ANSWERS</td></tr></table>'
    fixed=restore_image_token(table,'GRAPH','\n\n![]('+str(image)+')\n\n')
    document=etree.HTML(fixed)
    assert document.xpath('//table/tr[1]/td[2]/img/@src')==[str(image)]
    assert '![]' not in fixed
    final=tmp_path/'final.md';final.write_text(fixed,encoding='utf-8')
    with zipfile.ZipFile(io.BytesIO(portable_exam_bundle(final))) as z:
        assert 'assets/graph.png' in z.read('final.md').decode('utf-8')
        assert z.read('assets/graph.png')==image.read_bytes()


def test_supported_chart_is_read_before_calling_large_ocr_model(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from kaggle_ocr import docx_ocr_pipeline as corpus
    image=tmp_path/'chart.png';image.write_bytes(tiny_image())
    monkeypatch.setattr(corpus,'prepare_occurrences',lambda p,f,c:(p,[{'token':'CHART','png':str(image),'status':'ready_for_ocr'}]))
    monkeypatch.setattr(corpus,'read_function_chart',lambda image:{'approximate':True,'points':[]},raising=False)
    monkeypatch.setattr(corpus,'chart_reading_text',lambda chart:'Measured visible curve',raising=False)
    def pandoc(command,**kwargs):
        Path(command[-1]).write_text('Question CHART',encoding='utf-8')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(corpus.subprocess,'run',pandoc)
    def forbidden(*args):raise AssertionError('A supported chart must not run the large model')
    rows=corpus.audit_corpus([tmp_path/'exam.docx'],tmp_path/'out',lambda p,out:(p,{},[]),SimpleNamespace(recognize=forbidden))
    assert rows[0]['charts_read']==1
    assert 'Measured visible curve' in (Path(rows[0]['folder'])/'final.md').read_text(encoding='utf-8')


def test_native_textbox_with_picture_preserves_text_and_picture():
    xml = f'<w:document xmlns:w="{W}" xmlns:a="{A}"><w:body><w:p><w:r><w:drawing><w:txbxContent><w:p><w:r><w:t>QUESTION</w:t><w:drawing><a:blip/></w:drawing><w:t>AFTER</w:t></w:r></w:p></w:txbxContent></w:drawing></w:r></w:p></w:body></w:document>'
    document = etree.fromstring(xml)
    normalize_word_containers(document)
    assert ''.join(document.itertext()) == 'QUESTIONAFTER'
    assert len(list(document.iter('{'+W+'}drawing'))) == 1


def test_standalone_notebook_input_upload_and_all_input_controls(tmp_path, monkeypatch):
    import json
    import IPython.display
    monkeypatch.setattr(IPython.display,'display',lambda *args,**kwargs:None)
    notebook = json.loads((Path(__file__).resolve().parents[1]/'kaggle_ocr/docx_exam_reader.ipynb').read_text(encoding='utf-8'))
    namespace = {'PIPELINE_SOURCE': 'PASS = True'}
    exec(''.join(notebook['cells'][2]['source']),namespace)
    real_path = Path
    def mapped_path(value):
        return real_path(str(value).replace('/kaggle/input',str(tmp_path/'input')).replace('/kaggle/working',str(tmp_path/'working')))
    namespace['Path'] = mapped_path
    folder = tmp_path/'input'
    folder.mkdir()
    (folder/'exam.docx').write_bytes(b'fixture')
    marker = tmp_path/'called.json'
    namespace['PIPELINE_SOURCE'] = 'import json; from pathlib import Path; Path('+repr(str(marker))+').write_text(json.dumps([INPUT_FOLDER,INPUT_NAME]))'
    namespace['refresh_input']()
    assert not namespace['run_button'].disabled
    namespace['run_selected'](None)
    assert json.loads(marker.read_text())[1] == 'exam.docx'
    namespace['run_selected'](None,all_inputs=True)
    assert json.loads(marker.read_text())[1] == '__ALL_INPUT__'
    namespace['source_choice'].value = 'upload'
    from datetime import datetime, timezone
    namespace['uploader'].value = ({'name':'uploaded.docx','type':'application/octet-stream','size':7,'content':memoryview(b'fixture'),'last_modified':datetime.now(timezone.utc)},)
    namespace['run_selected'](None)
    assert json.loads(marker.read_text())[1] == 'uploaded.docx'
    assert (tmp_path/'working/uploaded_docx/uploaded.docx').read_bytes() == b'fixture'
    assert not namespace['run_button'].disabled


def test_ocr_wrong_sign_is_reported_and_source_number_is_preserved(tmp_path, monkeypatch):
    import struct
    from types import SimpleNamespace
    from kaggle_ocr import docx_ocr_pipeline as corpus
    def rec(function, payload=b''):
        payload += b'\0' * (len(payload) % 2)
        return struct.pack('<IH', 3+len(payload)//2, function)+payload
    font = bytearray(50)
    struct.pack_into('<h', font, 0, -384)
    font[18:50] = b'Euclid'.ljust(32,b'\0')
    data = (struct.pack('<HHHIHIH',1,9,0x300,0,8,0,0)+rec(0x12E,struct.pack('<H',25))
            +rec(0x2FB,bytes(font))+rec(0x12D,struct.pack('<H',0))
            +rec(0x214,struct.pack('<hh',100,100))+rec(0xA32,struct.pack('<hhHH',0,0,2,0)+b'-2')+rec(0))
    source = tmp_path/'number.docx'
    with zipfile.ZipFile(source,'w') as archive:
        archive.writestr('word/document.xml',f'<w:document xmlns:w="{W}" xmlns:r="{R}" xmlns:a="{A}"><w:body><w:p><w:r><w:drawing><a:blip r:embed="img"/></w:drawing></w:r></w:p></w:body></w:document>')
        archive.writestr('word/_rels/document.xml.rels','<Relationships><Relationship Id="img" Target="media/number.wmf"/></Relationships>')
        archive.writestr('word/media/number.wmf',data)
    def render(items,cache):
        cache.update({key:readable_png(tiny_image()) for key in items})
        return {}
    def pandoc(command,**kwargs):
        Path(command[-1]).write_text('Answer: DOCXIMAGETOKEN000001END',encoding='utf-8')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(corpus,'render_media',render)
    monkeypatch.setattr(corpus.subprocess,'run',pandoc)
    reader = SimpleNamespace(recognize=lambda *args: ('2',[]))
    rows = corpus.audit_corpus([source],tmp_path/'results',lambda p,out:(p,{},[]),reader)
    record = rows[0]['images'][0]
    assert record['ocr_text'] == '2' and record['source_vector_number'] == '-2'
    assert record['number_matches_source'] is False
    assert record['status'] == 'source_vector_number_used'
    assert '$-2$' in (Path(rows[0]['folder'])/'final.md').read_text(encoding='utf-8')
