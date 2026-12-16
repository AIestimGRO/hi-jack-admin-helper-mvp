"""Read cached OOXML data without running macros; write a three-sheet review workbook."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from zipfile import ZipFile
import xml.etree.ElementTree as ET
import re
from .engine import Event, MSK, classify, import_rows, card

NS={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
REL='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
def read_sheet(path, name):
    with ZipFile(path) as z:
        if sum(x.file_size for x in z.infolist())>100*1024*1024: raise ValueError('workbook too large')
        ss=[]
        if 'xl/sharedStrings.xml' in z.namelist():
            ss=[''.join(t.text or '' for t in s.findall('.//s:t',NS)) for s in ET.fromstring(z.read('xl/sharedStrings.xml'))]
        book=ET.fromstring(z.read('xl/workbook.xml'))
        sheet=next(s for s in book.findall('.//s:sheet',NS) if s.get('name')==name)
        rels=ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
        target=next(r.get('Target') for r in rels if r.get('Id')==sheet.get(REL))
        target=target.lstrip('/') if target.startswith('/') else 'xl/'+target
        for row in ET.fromstring(z.read(target)).findall('.//s:row',NS):
            values={}
            for c in row.findall('s:c',NS):
                k=re.match(r'[A-Z]+',c.get('r')).group(); v=c.findtext('s:v',default='',namespaces=NS)
                if c.get('t')=='s' and v: v=ss[int(v)]
                if c.get('t')=='inlineStr': v=''.join(t.text or '' for t in c.findall('.//s:t',NS))
                values[k]=v
            yield int(row.get('r')),values

def load_events(path, flat=False):
    """Flat sheet is manually reviewed intermediate input, not raw OLAP."""
    sheet='Рейтинг' if flat else 'Отчет под покер'
    current={k:'' for k in 'ABCDE'}
    for i,r in read_sheet(path,sheet):
        if i<(6 if flat else 5): continue
        total=[k for k in 'ABCDE' if r.get(k,'').strip().casefold().endswith('всего') or r.get(k,'').strip().casefold()=='итого']
        if total:
            if not flat:
                for k in 'ABCDE'['ABCDE'.index(total[0]):]: current[k]=''
            continue
        if flat: d=r
        else:
            for j,k in enumerate('ABCDE'):
                if r.get(k):
                    for lower in 'ABCDE'[j+1:]: current[lower]=''
                    current[k]=r[k]
            d={**r,**current}
        if not r.get('F') or not r.get('G'): continue
        try:
            dt=datetime(1899,12,30,tzinfo=MSK)+timedelta(seconds=round(float(r['F'])*86400))
            q=D(r['G'])
        except (ValueError,ArithmeticError):
            if classify(d.get('D',''))[0]: raise ValueError(f'Invalid game row {i}') from None
            continue
        yield Event(d.get('B',''),d.get('D',''),dt,q,d.get('C',''),d.get('A',''),d.get('E',''),f'{sheet}:{i}')

def export_review(result,path,source_events=(),preview=None):
    import xlsxwriter
    with xlsxwriter.Workbook(str(path), {'strings_to_formulas':False,'strings_to_urls':False}) as wb:
        header=wb.add_format({'bold':True,'bg_color':'#233449','font_color':'white','text_wrap':True,'valign':'vcenter'})
        yellow=wb.add_format({'bg_color':'#FFF2CC'}); red=wb.add_format({'bg_color':'#FCE4D6'})
        sh=wb.add_worksheet('Рейтинг расчет'); check=wb.add_worksheet('Проверка'); imp=wb.add_worksheet('Импорт')
        sh.write_row(0,0,['Турнир',result.rules.title,'Банк',result.bank,'Столы','≤2' if result.rules.tables==2 else '>2','Версия',result.rules.version,'База банка',result.rules.bank_base or (5000 if result.rules.tables==2 else 10000),'Призовых мест',result.rules.prize_places or (10 if result.rules.tables==2 else 15)])
        headers=['Номер карты','Имя','ФГ Тайм','БаунтиГрин 1','БаунтиБлю 1','БаунтиРед 1','БаунтиГолд 1','Энтри','ФриЭнтри','РеЭнтри','ФриРеЭнтри','Адон','ФриАдон','Доля банка','Общий итог','ИГР Рейт','ИГР Кил','Phone','Место','КО','Килы до округления','Проверка']
        sh.write_row(1,0,headers,header); sh.set_row(1,34); sh.set_column(0,0,15); sh.set_column(1,2,23); sh.set_column(3,16,14); sh.set_column(17,17,16); sh.set_column(18,20,13); sh.set_column(21,21,48); sh.freeze_panes(2,3)
        for i,p in enumerate(result.players,2):
            problems=[x for x in result.issues if x.subject==p.card]; fmt=red if any(x.blocking for x in problems) else yellow if problems else None
            values=[p.card if card(p.card) else '',p.name,p.finish.isoformat() if p.finish else '',*map(float,p.bounty),*map(float,p.quantities),float(p.share/100),float(p.total),p.rating,p.kills,'7'+p.card if card(p.card) else '',p.place,float(p.ko),float(p.kills_raw),'; '.join(x.code for x in problems) if card(p.card) else 'Не импортируется; учтён в банке и местах']
            for j,v in enumerate(values): sh.write(i,j,v,fmt)
        sh.autofilter(1,0,max(1,len(result.players)+1),len(headers)-1)
        state='Готов к согласованию' if result.ready else 'ЧАСТИЧНЫЙ ИМПОРТ ДОСТУПЕН' if result.publication_ready else 'ЗАБЛОКИРОВАНО'
        check.write_row(0,0,['Состояние',state]); check.write_row(1,0,['Хэш расчёта',result.fingerprint()]); check.write_row(2,0,['Подтверждение столов',str(result.rules.tables_confirmed_by)]); check.write_row(3,0,['Источник правил',result.rules.evidence]); check.write_row(4,0,['Код','Игрок/заказ','Описание','Блокирует полную проверку'],header); check.set_column(0,0,30);check.set_column(1,1,70);check.set_column(2,2,70);check.set_column(3,3,24);check.freeze_panes(5,0)
        for i,x in enumerate(result.issues,5): check.write_row(i,0,[x.code,x.subject,x.detail,'Да' if x.blocking else 'Нет'],red if x.blocking else yellow)
        if result.issues and source_events:
            subjects={x.subject for x in result.issues}
            relevant=[e for e in source_events if e.order in subjects or e.card in subjects or e.source_id in subjects]
            row=len(result.issues)+7
            check.write_row(row,0,['Строки по спорным заказам / игрокам'],header)
            row+=1
            check.write_row(row,0,['ID источника','Заказ','Позиция','Время','Кол-во','Карта','Имя','Комментарий'],header)
            check.set_column(4,4,14);check.set_column(5,6,20);check.set_column(7,7,48)
            for e in relevant:
                row+=1
                check.write_row(row,0,[e.source_id,e.order,e.dish,e.time.isoformat(),float(e.quantity),e.card,e.name,e.comment])
        row=check.dim_rowmax+3
        if result.publication_ready and result.omitted_players:
            check.write_row(row,0,['Частичная загрузка'],header)
            check.write(row+1,0,f'В Mini App отправятся {len(import_rows(result))} участников. {len(result.omitted_players)} участник(ов) останутся в расчёте, банке и местах, но не получат запись в Mini App.')
            check.write_row(row+2,0,['Место','Участник','Причина пропуска'],header)
            for j,p in enumerate(result.omitted_players,row+3):
                reason='Нет номера/карты' if not card(p.card) else 'Нет активного профиля в Mini App'
                check.write_row(j,0,[p.place or '—',p.name or 'Игрок без профиля',reason])
            row=check.dim_rowmax+2
        check.write_row(row,0,['Предварительная сверка с Mini App'],header)
        if preview is None:
            check.write(row+1,0,'Предварительный импорт недоступен. Запись отключена.',yellow)
        else:
            check.write_row(row+1,0,['ID игрока','Изменение рейтинга','Изменение килов'],header)
            for j,d in enumerate(preview.get('delta',[]),row+2):
                check.write_row(j,0,[d['user_id'],d['points_delta'],d['knockouts_delta']])
        if result.point_changes:
            audit=wb.add_worksheet('Правки очков')
            patch=result.point_changes[-1]
            audit.set_column(0,5,18)
            audit.write_row(0,0,['Место','Игрок','Было','Изменение','Стало','Килы'],header)
            for i,(p,before) in enumerate(zip(result.players,patch["before"]),1):
                audit.write_row(i,0,[p.place,f'P{i}',before,p.rating-before,p.rating,p.kills])
            audit.write_row(i+2,0,['Округление',patch['rounding']])
            audit.write_row(i+3,0,['Базовая версия',patch['source']])
        imp.activate();imp.set_column(0,3,18)
        if result.publication_ready:
            rows=import_rows(result)
            imp.write_row(0,0,list(rows[0]),header)
            for i,row in enumerate(rows,1): imp.write_row(i,0,list(row.values()))
        else:
            imp.write(0,0,'ИМПОРТ ЗАБЛОКИРОВАН',red)
            imp.write(1,0,'ЗАБЛОКИРОВАНО: см. Проверка',red)
