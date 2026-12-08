import json, re, html
from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from PIL import Image, ImageOps, ImageDraw
import pypdfium2 as pdfium
from pypdf import PdfReader
ROOT=Path(__file__).parent
OUT=ROOT/'content'/'pdf'
TMP=ROOT/'tmp'/'pdfs'
OUT.mkdir(parents=True,exist_ok=True); TMP.mkdir(parents=True,exist_ok=True)
pdfmetrics.registerFont(TTFont('Arial','C:/Windows/Fonts/arial.ttf'))
pdfmetrics.registerFont(TTFont('ArialBold','C:/Windows/Fonts/arialbd.ttf'))
W,H=360,640
INK='#193B35'; MUTED='#61756C'; CREAM='#FAF8F2'; ACCENT='#D7E9D7'
body=ParagraphStyle('body',fontName='Arial',fontSize=16,leading=23,textColor=HexColor(INK),spaceAfter=12)
heading=ParagraphStyle('heading',fontName='ArialBold',fontSize=26,leading=31,textColor=HexColor(INK))
small=ParagraphStyle('small',fontName='Arial',fontSize=11,leading=15,textColor=HexColor(MUTED))
def norm(s): return re.sub(r'\s+','',s).replace('–','-').replace('—','-')
def clean(s): return s.replace('–','-').replace('—','-')
def paragraph(c,s,y,style=body):
    par=Paragraph(html.escape(clean(s)).replace('\n','<br/>'),style)
    _,height=par.wrap(304,1000)
    par.drawOn(c,28,y-height)
    return y-height

def base(c,r,section,num,total,anchor=None):
    c.setFillColor(HexColor(CREAM)); c.rect(0,0,W,H,fill=1,stroke=0)
    c.setFont('ArialBold',10); c.setFillColor(HexColor(MUTED)); c.drawString(28,610,'МЕНЮ НА ТРОИХ')
    c.setFont('Arial',10); c.drawRightString(332,610,f'{num:02d} / {total:02d}')
    if anchor: c.bookmarkPage(anchor)
    c.setFillColor(HexColor(ACCENT)); c.roundRect(28,566,304,24,8,fill=1,stroke=0)
    c.setFont('ArialBold',11); c.setFillColor(HexColor(INK)); c.drawString(40,574,section)
    c.setStrokeColor(HexColor('#D9E0D6')); c.line(28,48,332,48)
    c.setFont('Arial',11); c.drawString(28,28,'Продукты'); c.drawCentredString(180,28,'Шаги'); c.drawRightString(332,28,'Обложка')
    for rect,dest in [((20,15,104,44),'ingredients'),((135,15,220,44),'step1'),((245,15,340,44),'cover')]:
        c.linkAbsolute('',dest,Rect=rect,thickness=0)

def diagram(c,kind,label):
    c.setFillColor(HexColor('#EDF1E6')); c.roundRect(28,85,304,120,14,fill=1,stroke=0)
    c.setStrokeColor(HexColor(INK)); c.setLineWidth(2)
    if kind=='cubes':
        for x,y in [(60,135),(97,135),(78,170)]:
            c.setFillColor(HexColor('#DBAD74')); c.rect(x,y,23,23,fill=1,stroke=1)
        c.line(58,124,124,124)
        paragraph(c,label,171,small)
    elif kind=='oven':
        c.roundRect(49,105,90,77,6,stroke=1,fill=0); c.rect(58,115,72,45,stroke=1,fill=0)
        for x in [68,91,115]: c.circle(x,172,3,stroke=1,fill=0)
        c.line(65,130,122,130)
    elif kind=='pot':
        c.roundRect(50,105,90,60,12,stroke=1,fill=0); c.line(44,166,146,166); c.line(80,176,110,176)
        for x in [70,95,120]: c.circle(x,145,3,stroke=1,fill=0)
    elif kind=='tray':
        c.roundRect(48,111,112,65,8,stroke=1,fill=0)
        for x in [61,94,127]:
            c.setFillColor(HexColor('#D68A55')); c.ellipse(x,123,x+22,164,stroke=1,fill=1)
    if kind!='cubes':
        par=Paragraph(html.escape(label).replace('&lt;br/&gt;','<br/>'),small); _,hh=par.wrap(150,100); par.drawOn(c,173,155-hh)

DIAGRAMS={('peppers',4):('tray','Перцы начинкой вверх, в один слой. Соус на дне.'),('peppers',5):('oven','190 °C<br/>45 минут под фольгой,<br/>затем 10-15 минут.'),('beef',2):('pot','Слабое кипение:<br/>редкие пузырьки,<br/>без бурления.'),('souffle',4):('oven','180 °C<br/>Слой до 4 см.<br/>Контроль центра: 74 °C.')}
pack=json.loads((ROOT/'content/current.json').read_text(encoding='utf8'))
for r in pack['recipes']:
    before,steps=r['text'].split('Пошаговое приготовление',1)
    intro,ing=before.split('Ингредиенты на всю заготовку',1)
    intro_lines=intro.strip().splitlines()
    steptext,reheat=steps.split('Разогрев',1)
    steps_list=re.split(r'\n\s*\n',steptext.strip())
    inglines=ing.strip().splitlines(); water=inglines.pop()
    pages=[('О блюде',r['title'],intro_lines[1],'cover','cover'),
           ('Перед началом','Время и посуда','\n\n'.join(intro_lines[2:]),'prep',None),
           ('Ингредиенты на всю заготовку','Ингредиенты','\n'.join(inglines),'ingredients',None),
           ('Отмерить заранее','Вода',water,'water',None)]
    for i,t in enumerate(steps_list,1): pages.append(('Пошаговое приготовление',f'Шаг {i} из {len(steps_list)}',t,f'step{i}',DIAGRAMS.get((r['id'],i))))
    pages.append(('После приготовления','Разогрев',reheat.strip(),'reheat',None))
    target=OUT/(r['id']+'.pdf'); c=canvas.Canvas(str(target),pagesize=(W,H),pageCompression=1)
    c.setTitle(r['title']); c.setAuthor('Меню на троих'); c.setSubject('Полный рецепт для просмотра на телефоне')
    for n,(section,title,text,anchor,visual) in enumerate(pages,1):
        base(c,r,section,n,len(pages),anchor)
        y=paragraph(c,title,547,heading)-20
        if visual=='cover':
            image=Image.open(ROOT/'content'/r['image']).convert('RGB')
            thumb=ImageOps.fit(image,(912,600),centering=(.5,.5))
            c.drawImage(ImageReader(thumb),28,y-200,width=304,height=200)
            y-=220; y=paragraph(c,text,y)
            paragraph(c,'Иллюстрация блюда создана ИИ.',y-10,small)
        else:
            y=paragraph(c,text,y)
            if y<62: raise ValueError(f'Overflow: {r["id"]} {anchor} {y}')
            if visual and y>225: diagram(c,*visual)
        c.showPage()
    c.save()
    reader=PdfReader(target); extracted='\n'.join(page.extract_text() for page in reader.pages)
    assert all(norm(line) in norm(extracted) for line in r['text'].splitlines() if line.strip()),r['id']+' missing text'
    doc=pdfium.PdfDocument(str(target))
    thumbs=[]
    for i,page in enumerate(doc):
        im=page.render(scale=1.4).to_pil().convert('RGB'); im.save(TMP/f'{r["id"]}-{i+1:02}.png')
        im.thumbnail((252,448)); thumbs.append(im.copy())
    sheet=Image.new('RGB',(252*4,448*((len(thumbs)+3)//4)),'#c9d0c8')
    for i,im in enumerate(thumbs):sheet.paste(im,((i%4)*252,(i//4)*448))
    sheet.save(TMP/f'{r["id"]}-contact.jpg')
    print(r['id'],len(reader.pages),'pages; text preserved;',round(target.stat().st_size/1024),'KB')
