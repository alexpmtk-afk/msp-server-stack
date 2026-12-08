"""Validate the owner's cost row; no financial estimates or Telegram side effects."""
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import textwrap

SHEET = 'сводная общая'
GID = 0
RANGE = 'A1:J7'
CELLS = tuple(chr(column)+'7' for column in range(ord('B'),ord('J')+1))
HEADERS = ('ОБЩИЙ','WB Дмитриева','WB Новокшенов','WB Лазер','нов 1',
           'OZ Дмитриева','OZ Новокшенов','OZ Лазер','нов 2')


class NegativeCostProofRequired(RuntimeError):
    """An unbound legacy call cannot decide whether a negative amount is valid."""


def invalid_cost_cells(rows,*,negative_evidence=None,report_date=None,source_id=None):
    if len(rows)<7 or not rows[6] or str(rows[6][0]).strip().casefold()!='себестоимость':
        return list(CELLS)
    normalize=lambda value:''.join(str(value).split()).casefold()
    if len(rows[0])<10 or tuple(map(normalize,rows[0][1:10]))!=tuple(map(normalize,HEADERS)):
        return list(CELLS)
    invalid=[]
    for index,cell in enumerate(CELLS,1):
        value=rows[6][index] if len(rows[6])>index else None
        try:
            if value is None or isinstance(value,bool):
                raise ValueError()
            text=re.sub(r'\s','',str(value)).replace(',','.')
            amount=Decimal(text)
            if not amount.is_finite() or amount==0:
                raise ValueError()
            if amount<0:
                if not report_date or not source_id or negative_evidence is None:
                    raise NegativeCostProofRequired(
                        'NEGATIVE_COST_PROOF_REQUIRED: a negative amount is not a blanket report ban. '
                        'Use readiness.py --report-date YYYY-MM-DD for a fresh source-bound proof; '
                        'do not conclude that the report is blocked from this legacy call.')
                try:from .cost_returns import valid_negative
                except ImportError:from cost_returns import valid_negative
                if not negative_evidence or not valid_negative(negative_evidence,cell,value,HEADERS[index-1],report_date,source_id):
                    raise ValueError()
        except (InvalidOperation,ValueError):
            invalid.append(cell)
    return invalid


def render_notice(report_date,destination,test=False,reason=None):
    from PIL import Image,ImageDraw,ImageFont
    fonts=Path(__file__).resolve().parent/'fonts/arial'
    bold=ImageFont.truetype(str(fonts/'arialbd.ttf'),27)
    regular=ImageFont.truetype(str(fonts/'arial.ttf'),23)
    image=Image.new('RGB',(667,533),'#f5f7fa');draw=ImageDraw.Draw(image)
    draw.rounded_rectangle((20,20,647,513),radius=20,fill='white',outline='#e0e4e9',width=2)
    draw.rectangle((20,20,647,30),fill='#ce8a21')
    from datetime import date
    day=date.fromisoformat(report_date).strftime('%d.%m.%Y')
    draw.text((45,55),'Отчёт за '+day,fill='#526071',font=regular)
    if test:
        small=ImageFont.truetype(str(fonts/'arialbd.ttf'),17)
        draw.text((403,61),'ТЕСТ — ОБРАЗЕЦ',fill='#915900',font=small)
    draw.text((45,108),'Рассчитать отчёт невозможно',fill='#915900',font=bold)
    paragraphs=[
        'Причина — отсутствуют данные о себестоимости.',
        'За 40 минут и четыре повторные проверки данные так и не загрузились.',
        'Без себестоимости прибыль будет недостоверной, поэтому отчёт не отправлен.',
        'Проверьте загрузку данных на листе «сводная общая» в Google-таблице.'
    ]
    if reason=='negative_cost_unverified':
        paragraphs=[
            'Причина — отрицательная себестоимость пока не подтверждена.',
            'Цепочка количества продаж, возвратов и стоимости не прошла проверку.',
            'До подтверждения исходных данных финансовый отчёт не отправлен.',
            'Проверьте исходные расчёты на листе «сводная общая».'
        ]
    y=165
    for paragraph in paragraphs:
        for line in textwrap.wrap(paragraph,width=44):
            draw.text((45,y),line,fill='#263445',font=regular);y+=29
        y+=13
    destination=Path(destination);destination.parent.mkdir(parents=True,exist_ok=True)
    image.save(destination,'PNG')
    return destination
