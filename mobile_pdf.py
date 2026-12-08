"""Portable phone-sized recipe PDFs; all generated text is retained."""
import html, os, re
from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.colors import HexColor
from PIL import Image, ImageDraw, ImageFont
ROOT=Path(__file__).resolve().parent
W,H=360,640

def fonts():
    regular=ROOT/'assets/fonts/Lato-Regular.ttf';bold=ROOT/'assets/fonts/Lato-Bold.ttf'
    if not regular.exists() and os.name=='nt':regular=Path('C:/Windows/Fonts/arial.ttf');bold=Path('C:/Windows/Fonts/arialbd.ttf')
    pdfmetrics.registerFont(TTFont('Recipe',str(regular)));pdfmetrics.registerFont(TTFont('RecipeBold',str(bold)))
    return regular,bold

def render_recipe(r,folder,rid,image_path=None):
    regular,bold=fonts()
    body=ParagraphStyle('body',fontName='Recipe',fontSize=16,leading=23,textColor=HexColor('#193B35'))
    head=ParagraphStyle('head',fontName='RecipeBold',fontSize=25,leading=30,textColor=HexColor('#193B35'))
    def para(text,style=body):return Paragraph(html.escape(text).replace('\n','<br/>'),style)
    def num(x):return str(int(x)) if int(x)==x else str(x)
    ingredients='\n'.join(f"{i['name']} — {num(i['amount'])} {i['unit']}" for i in r['ingredients'])
    text=r['title']+'\n'+r['portion_note']+'\nВремя: '+r['time']+'\nПосуда: '+r['equipment']+'\n\nИнгредиенты на всю заготовку\n'+ingredients+'\nВода: '+r['water']+'\n\nПошаговое приготовление\n\n'+'\n\n'.join(f'{i}. {s}' for i,s in enumerate(r['steps'],1))+'\n\nДля ребёнка\n'+r['child_notes']+'\n\nХранение\n'+r['storage']+'\n\nРазогрев\n'+r['reheat']
    if image_path is not None:
        imagepath=Path(image_path).resolve()
        if not imagepath.is_file():raise ValueError("Missing recipe illustration")
    else:
        # An honest graphic cover, never a stock photo of a different dish.
        image=Image.new('RGB',(900,900),'#FAF8F2');d=ImageDraw.Draw(image)
        d.rounded_rectangle((50,55,850,845),radius=45,fill='#E2ECD9')
        d.ellipse((245,135,655,545),fill='#FAF8F2',outline='#193B35',width=5)
        d.ellipse((295,185,605,495),outline='#A4BFA1',width=5)
        d.line((195,180,195,510),fill='#193B35',width=9)
        for x in (174,195,216):d.line((x,180,x,270),fill='#193B35',width=7)
        d.arc((174,250,216,290),0,180,fill='#193B35',width=7)
        d.line((705,180,705,510),fill='#193B35',width=9)
        d.text((85,585),'МЕНЮ НА ТРОИХ',font=ImageFont.truetype(str(bold),28),fill='#193B35')
        f=ImageFont.truetype(str(bold),38);words=r['title'].split();lines=[];line=''
        for word in words:
            candidate=(line+' '+word).strip()
            if d.textlength(candidate,font=f)>725 and line:lines.append(line);line=word
            else:line=candidate
        lines.append(line)
        for j,line in enumerate(lines):d.text((85,635+j*48),line,font=f,fill='#193B35')
        imagepath=folder/(rid+'.jpg');image.save(imagepath,quality=88)
    blocks=[('О блюде',r['title'],r['portion_note'],'cover'),('Перед началом','Время и посуда','Время: '+r['time']+'\n\nПосуда: '+r['equipment'],'prep'),('Продукты','Ингредиенты на всю заготовку',ingredients,'ingredients'),('Подготовка','Вода',r['water'],'water')]
    blocks += [('Приготовление',f'Шаг {i} из {len(r["steps"])}',s,'step'+str(i)) for i,s in enumerate(r['steps'],1)]
    blocks += [('Для ребёнка','Для ребёнка',r['child_notes'],'child'),('После готовки','Хранение',r['storage'],'storage'),('Перед подачей','Разогрев',r['reheat'],'reheat')]
    if image_path is not None:
        blocks[0]=(blocks[0][0],blocks[0][1],blocks[0][2],"portions")
    pages=[("Готовое блюдо",r["title"],None,"cover")] if image_path is not None else []
    for label,title,txt,anchor in blocks:
        titlepara=para(title,head);_,th=titlepara.wrap(304,1000)
        content=para(txt);available=480-th
        parts=content.split(304,available)
        if not parts:raise ValueError('PDF paragraph cannot fit')
        first=True
        while parts:
            part=parts.pop(0);_,height=part.wrap(304,10000)
            if height>available:
                split=part.split(304,available)
                if len(split)<2:raise ValueError('PDF overflow')
                parts=split+parts;continue
            pages.append((label,title if first else title+' (продолжение)',part,anchor if first else None))
            first=False
    target=folder/(rid+'.pdf');c=canvas.Canvas(str(target),pagesize=(W,H),pageCompression=1);c.setTitle(r['title']);c.setAuthor('Меню на троих')
    for n,(label,title,part,anchor) in enumerate(pages,1):
        c.setFillColor(HexColor('#FAF8F2'));c.rect(0,0,W,H,fill=1,stroke=0)
        c.setFont('RecipeBold',10);c.setFillColor(HexColor('#61756C'));c.drawString(28,610,'МЕНЮ НА ТРОИХ');c.drawRightString(332,610,f'{n} / {len(pages)}')
        c.setFillColor(HexColor('#D7E9D7'));c.roundRect(28,566,304,24,8,fill=1,stroke=0);c.setFont('RecipeBold',11);c.setFillColor(HexColor('#193B35'));c.drawString(40,574,label)
        if anchor:c.bookmarkPage(anchor)
        hp=para(title,head);_,hh=hp.wrap(304,1000);hp.drawOn(c,28,547-hh)
        if part is None:
            edge=min(304,527-hh-95)
            c.drawImage(str(imagepath),28+(304-edge)/2,527-hh-edge,width=edge,height=edge,preserveAspectRatio=True,anchor="c")
            c.setFont("Recipe",10);c.drawString(28,76,"Иллюстрация ожидаемого результата, созданная ИИ.")
        _,ph=part.wrap(304,1000) if part is not None else (0,0);bottom=527-hh-ph
        if bottom<60:raise ValueError('PDF page overflow')
        if part is not None:part.drawOn(c,28,bottom)
        if image_path is None and anchor=='cover' and bottom>270:
            c.drawImage(str(imagepath),90,75,width=180,height=180)
        c.setStrokeColor(HexColor('#D9E0D6'));c.line(28,48,332,48);c.setFont('Recipe',11)
        for textlink,x,dest,rect in [('Продукты',28,'ingredients',(20,15,110,44)),('Шаги',155,'step1',(130,15,225,44)),('Начало',285,'cover',(245,15,340,44))]:
            c.drawString(x,28,textlink);c.linkAbsolute('',dest,Rect=rect,thickness=0)
        c.showPage()
    c.save()
    return imagepath,target,text
