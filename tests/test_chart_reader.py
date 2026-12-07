import numpy as np
from PIL import Image,ImageDraw
from kaggle_ocr.chart_reader import calibrate_function_chart


def chart():
    image=Image.new('RGB',(320,300),'white');draw=ImageDraw.Draw(image)
    draw.line([(50,10),(50,250)],fill='black',width=2)
    draw.line([(10,200),(290,200)],fill='black',width=2)
    draw.line([(90,140),(130,120),(210,200),(250,160)],fill='blue',width=2)
    words=[]
    for value,x in [(2,90),(4,130),(6,170),(8,210),(10,250)]:
        words.append(dict(text=str(value),confidence=95,bbox=[x-5,215,10,10]))
    for value,y in [(0.5,180),(1,160),(1.5,140),(2,120)]:
        words.append(dict(text=str(value),confidence=95,bbox=[30,y-5,10,10]))
    return image,words


def test_chart_uses_axis_values_not_a_fixed_expected_answer():
    image,words=chart();result=calibrate_function_chart(np.array(image),words)
    assert result and result['approximate']
    peak=next(p for p in result['points'] if p['role']=='maximum')
    assert abs(peak['x']-4)<0.12 and abs(peak['y']-2)<0.12
    assert result['scope']=='visible_curve_only_not_arbitrary_question_domain'


def test_chart_refuses_missing_or_conflicting_tick_calibration():
    image,words=chart()
    assert calibrate_function_chart(np.array(image),[]) is None
    words[2]['text']='500'
    assert calibrate_function_chart(np.array(image),words) is None


def test_chart_refuses_two_blue_branches_for_the_same_x():
    image,words=chart();draw=ImageDraw.Draw(image)
    draw.line([(90,75),(250,80)],fill='blue',width=2)
    assert calibrate_function_chart(np.array(image),words) is None


def test_distinct_equal_maxima_are_not_replaced_by_a_fake_middle_peak():
    image,words=chart();draw=ImageDraw.Draw(image)
    draw.rectangle((85,60,255,202),fill='white')
    draw.line([(10,200),(290,200)],fill='black',width=2)
    draw.line([(90,140),(130,120),(170,160),(210,120),(250,160)],fill='blue',width=2)
    assert calibrate_function_chart(np.array(image),words) is None
