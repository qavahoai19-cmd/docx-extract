import struct
from kaggle_ocr.vector_fonts import read_wmf_linear_formula


def rec(function,payload=b''):
    payload+=b'\0'*(len(payload)%2)
    return struct.pack('<IH',3+len(payload)//2,function)+payload


def font(name,height):
    payload=bytearray(50);struct.pack_into('<h',payload,0,-height)
    payload[18:50]=name.encode().ljust(32,b'\0')
    return rec(0x2fb,bytes(payload))


def run(index,x,y,text,advances):
    return (rec(0x12d,struct.pack('<H',index))+rec(0x214,struct.pack('<hh',y,x))
            +rec(0xa32,struct.pack('<hhHH',0,0,len(text),0)+text.encode()+b'\0'*(len(text)%2)+struct.pack('<'+'h'*len(text),*advances)))


def wmf(*records):
    return struct.pack('<HHHIHIH',1,9,0x300,0,8,0,0)+rec(0x12e,struct.pack('<H',25))+b''.join(records)+rec(0)


def test_positioned_text_not_draw_order_produces_formula():
    data=wmf(font('Times New Roman',50),font('Symbol',50),font('Symbol',60),
             run(2,80,105,'(',[0]),run(2,120,105,')',[0]),
             run(0,0,100,'yfx',[50,50,20]),run(1,20,100,'=',[10]))
    assert read_wmf_linear_formula(data)=='y=f(x)'


def test_positioned_text_keeps_interval_punctuation():
    data=wmf(font('Times New Roman',50),font('Symbol',60),
             run(1,0,105,'[',[0]),run(1,90,105,']',[0]),run(0,20,100,'1;5',[20,20,20]))
    assert read_wmf_linear_formula(data)=='[1;5]'


def test_unknown_symbols_drawings_or_scripts_are_not_flattened():
    assert read_wmf_linear_formula(wmf(font('Symbol',50),run(0,0,100,'a',[20]))) is None
    assert read_wmf_linear_formula(wmf(font('Times New Roman',50),run(0,0,100,'x',[20]),rec(0x213,b'\0'*4))) is None
    data=wmf(font('Times New Roman',50),font('Times New Roman',25),run(0,0,100,'x',[20]),run(1,20,65,'2',[10]))
    assert read_wmf_linear_formula(data) is None
