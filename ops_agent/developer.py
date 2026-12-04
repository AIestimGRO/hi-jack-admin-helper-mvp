"""Owner-only development requests. No code execution, credentials or Git writes in the bot."""
import json,os,re,tempfile
from pathlib import Path

ROOT=Path("/var/lib/hi-jack-ops-developer")
MAX_JSON=2*1024*1024
MODEL=re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,119}")
NATURAL=re.compile(r"^(?:джек[, !:]+\s*)?(?:нужно\s+|необходимо\s+|надо\s+)?(?:доработать|переписать|изменить|исправить|доработай|перепиши|измени|исправь)\s+(?:свой\s+|собственный\s+)?(?:код|исходный\s+код)\b\s*[:—–-]?\s*",re.I)
SECRET=re.compile(r"(?i)(?:\bsk-[A-Za-z0-9_-]{20,}|\bgh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|\b\d{5,16}:[A-Za-z0-9_-]{25,}|\b(?:token|password|api[_-]?key|secret)\s*[:=]\s*\S+)")
def enabled(): return os.getenv("HJOPS_DEVELOPER_ENABLED")=="true"
def job_path(root,folder,n):
    if type(n) is not int or not 0<n<2**63 or folder not in ("requests","results"): raise ValueError("invalid job")
    return root/folder/(str(n)+".json")
def load(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as f:
        raw=f.read(MAX_JSON+1)
    if len(raw)>MAX_JSON: raise ValueError("oversized job")
    return json.loads(raw)
def atomic(path,obj,mode=0o660):
    data=json.dumps(obj,ensure_ascii=False).encode()
    if len(data)>MAX_JSON: raise ValueError("oversized job")
    fd,tmp=tempfile.mkstemp(prefix=".jack-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            os.fchmod(f.fileno(),mode);f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

CONTROL_COMMANDS={"/dev_stop","/dev_rollback","/dev_resume"}
COMMANDS={"/dev","/dev_models","/dev_model","/dev_status","/dev_publish"}|CONTROL_COMMANDS
CONTROL_TEXT=re.compile(r"^(?:джек[, !:]+\s*)?(останови разработку|остановить разработку|откати обновление|откатить обновление|возобнови разработку|возобновить разработку)[.!]?$",re.I)
def control_command(text):
    m=CONTROL_TEXT.fullmatch(text.strip())
    if not m: return ""
    return "/dev_stop" if m[1].casefold().startswith("останов") else "/dev_rollback" if m[1].casefold().startswith("откат") else "/dev_resume"
def control(root):
    try:
        x=load(Path(root)/"control"/"state.json")
    except FileNotFoundError: return {"epoch":0,"action":"resume"}
    except (OSError,ValueError): return {"epoch":-1,"action":"stop"}
    if not isinstance(x,dict) or type(x.get("epoch")) is not int or x["epoch"]<0 or x.get("action") not in {"stop","rollback","resume"}:
        return {"epoch":-1,"action":"stop"}
    return x
def active_epoch(root,epoch):
    x=control(root)
    if x["action"]!="resume" or x["epoch"]!=epoch: return False
    if epoch==0: return True
    ack=control_ack(root)
    return ack.get("epoch")==epoch and ack.get("action")=="resume" and ack.get("status")=="done"
def control_ack(root):
    try: return load(Path(root)/"install_results"/"control.json")
    except (OSError,ValueError): return {}
def authorized(settings,message):
    source=message.get("from") or {}
    chat=message.get("chat") or {}
    return (type(source.get("id")) is int and source["id"]==settings.owner_user_id
            and chat.get("type")=="private" and chat.get("id")==settings.owner_user_id
            and not source.get("is_bot") and isinstance(message.get("text"),str)
            and not any(message.get(k) for k in ("sender_chat","forward_origin","forward_date","forward_from","forward_from_chat","is_automatic_forward","via_bot","document","photo","voice","video")))

def recognizes(text):
    parts=text.strip().split(maxsplit=1)
    cmd=parts[0].split("@",1)[0].casefold() if parts else ""
    return cmd in COMMANDS or bool(control_command(text)) or bool(NATURAL.search(text.strip()))

class DeveloperDesk:
    def __init__(self,settings,store,root=ROOT):
        self.s,self.store,self.root=settings,store,Path(root)
        store.conn.execute("CREATE TABLE IF NOT EXISTS dev_preferences(id INTEGER PRIMARY KEY CHECK(id=1),model TEXT NOT NULL,effort TEXT NOT NULL)")
        store.conn.execute("CREATE TABLE IF NOT EXISTS dev_requests(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,delivered INTEGER NOT NULL DEFAULT 0)")
    def command(self,text,update,*,message):
        if not authorized(self.s,message): return None
        cmd,_,tail=text.strip().partition(" ");cmd=cmd.split("@",1)[0].casefold();tail=tail.strip()
        explicit_control=control_command(text)
        if explicit_control: cmd,tail=explicit_control,""
        natural=bool(NATURAL.search(text.strip()))
        if cmd not in COMMANDS and not natural: return None
        if not enabled():
            if cmd=="/dev_status":
                state=control(self.root)
                return "Разработка и обновления через Telegram отключены. Технические задачи — в ChatGPT. Старый контур: "+str(state["action"])+". /health — рабочие сервисы."
            if cmd=="/dev_stop":
                if tail: return "Используй /dev_stop без параметров."
                current=control(self.root)
                if current["epoch"]<0: return "Флаг старого контура повреждён; передай в ChatGPT."
                if current["action"]!="stop":
                    try: atomic(self.root/"control"/"state.json",{"epoch":current["epoch"]+1,"action":"stop","update":update},mode=0o640)
                    except (OSError,ValueError): return "Не удалось записать аварийный флаг старого контура; передай в ChatGPT."
                return "Старый контур разработки заблокирован. Это не остановка рабочих сервисов JACK или GitHub Runner."
            return "Разработка через Telegram отключена. Передай техническую задачу в ChatGPT. /dev_status · /health"
        if cmd in CONTROL_COMMANDS: return self.emergency(cmd,tail,update)
        current=control(self.root)
        if not active_epoch(self.root,current["epoch"]) and cmd not in {"/dev_status","/dev_model"}:
            return "Разработка остановлена. /dev_status · /dev_resume"
        if cmd=="/dev_model":
            if not tail:
                row=self.store.conn.execute("SELECT model,effort FROM dev_preferences WHERE id=1").fetchone()
                return ("Модель разработки: "+row[0]+"; рассуждение: "+(row[1] or "по умолчанию")) if row else "Модель разработки: по настройкам отдельного сервиса. /dev_models"
            parts=tail.split()
            if len(parts)>2 or not MODEL.fullmatch(parts[0]) or (len(parts)==2 and parts[1] not in ("low","medium","high","xhigh")): return "Формат: /dev_model ID_модели [low|medium|high|xhigh]. /dev_models"
            self.store.conn.execute("INSERT INTO dev_preferences VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET model=excluded.model,effort=excluded.effort",(parts[0],parts[1] if len(parts)==2 else ""))
            return "Настройка модели разработки сохранена. Доступность проверю при запросе; основную модель не меняю."
        if cmd=="/dev_status":
            rows=self.store.conn.execute("SELECT id,kind FROM dev_requests ORDER BY id DESC LIMIT 10").fetchall()
            lines=[]
            for row in rows:
                try:
                    request=load(job_path(self.root,"requests",row[0]))
                    result=load(job_path(self.root,"results",row[0]))
                    status=result.get("message","Готово")[:250]
                    if request.get("epoch",0)!=current["epoch"] and result.get("status")=="ready": status="Патч сохранён; разрешение на публикацию отменено."
                except FileNotFoundError:
                    try: queued=load(job_path(self.root,"requests",row[0]))
                    except (OSError,ValueError): queued={}
                    status="Отменено аварийной остановкой" if queued.get("epoch",0)!=current["epoch"] else "В очереди или выполняется"
                except (ValueError,OSError): status="Результат недоступен"
                lines.append(f"#{row[0]} · {status}")
            ack=control_ack(self.root)
            status="Разработка: "+("разрешена" if active_epoch(self.root,current["epoch"]) else "остановлена / ожидает подтверждения")
            if ack.get("epoch")==current["epoch"]: status+="\n"+str(ack.get("message",""))[:500]
            return status+"\n"+("\n".join(lines) or "Запросов разработки пока нет.")
        if cmd=="/dev_models": kind="models";request=""
        elif cmd=="/dev_publish":
            if not tail.isdecimal() or len(tail)>19: return "Формат: /dev_publish ID подготовленного изменения."
            proposal=int(tail)
            row=self.store.conn.execute("SELECT kind FROM dev_requests WHERE id=?",(proposal,)).fetchone()
            if not row or row[0]!="proposal": return "Запрос разработки не найден."
            try:
                result=load(job_path(self.root,"results",proposal))
                if result.get("status")!="ready" or not active_epoch(self.root,result.get("epoch",0)): return "Сначала нужен новый готовый проект текущего цикла разработки."
            except (OSError,ValueError): return "Проект изменений ещё не готов."
            kind="publish";request=str(proposal)
        else:
            kind="proposal";request=NATURAL.sub("",text.strip(),count=1).strip() if natural else tail
            if len(request)<10 or len(request)>6000: return "Опиши конкретное изменение: /dev описание (10–6000 символов)."
            if SECRET.search(request): return "Не отправляй ключи и пароли в задание на разработку. Убери секреты."
        if self.store.conn.execute("SELECT 1 FROM dev_requests WHERE id=?",(update,)).fetchone(): return "Запрос уже зарегистрирован."
        active=0
        for row in self.store.conn.execute("SELECT id FROM dev_requests ORDER BY id DESC LIMIT 20"):
            if not job_path(self.root,"results",row[0]).exists():
                try: queued=load(job_path(self.root,"requests",row[0]))
                except (OSError,ValueError): continue
                if queued.get("epoch",0)==current["epoch"]: active+=1
        if active>=3: return "Уже есть три запроса в очереди. /dev_status"
        pref=self.store.conn.execute("SELECT model,effort FROM dev_preferences WHERE id=1").fetchone()
        try: atomic(job_path(self.root,"requests",update),{"id":update,"kind":kind,"request":request,"model":pref[0] if pref else "","effort":pref[1] if pref else "","epoch":current["epoch"]})
        except (OSError,ValueError): return "Очередь разработки недоступна. Проверь отдельную службу разработчика."
        self.store.conn.execute("INSERT INTO dev_requests(id,kind) VALUES(?,?)",(update,kind))
        return f"Принял запрос разработки #{update}. Работаю отдельно, не останавливая клубный бот. /dev_status"
    def emergency(self,cmd,tail,update):
        if tail: return "Используй команду без параметров: "+cmd
        current=control(self.root);ack=control_ack(self.root)
        if current["epoch"]<0: return "Аварийный флаг повреждён; требуется SSH."
        if cmd=="/dev_resume":
            if current["action"]=="resume": return "Разработка уже разрешена."
            if ack.get("epoch")!=current["epoch"] or ack.get("action")!=current["action"] or ack.get("status")!="done":
                return "Сначала дождись подтверждения остановки или отката. /dev_status"
            if ack.get("resume_blocked"): return "После отката локальная версия отстаёт от GitHub. Нужна ручная сверка ветки; автоматическая разработка остаётся выключенной."
            action="resume";epoch=current["epoch"]
        else:
            action="rollback" if cmd=="/dev_rollback" else "stop"
            if current["action"]=="rollback" and (ack.get("epoch")!=current["epoch"] or ack.get("status")!="done"):
                return "Откат уже запрошен. Разработка заблокирована."
            epoch=current["epoch"]+1
        try: atomic(self.root/"control"/"state.json",{"epoch":epoch,"action":action,"update":update},mode=0o640)
        except (OSError,ValueError): return "Аварийный флаг не записан. Используй SSH."
        if action=="resume": return "Возобновление запрошено. Старые поручения и кнопки не восстанавливаются."
        if action=="rollback": return "Откат запрошен. Новые разработки и установки заблокированы; жду подтверждения отдельной службы."
        return "Стоп запрошен. Новые разработки, публикации и установки заблокированы. Отдельная служба остановит активный процесс. /dev_status"
    def approve_install(self,update,callback):
        if not enabled() or not self.s.sending_enabled: return "Разработка выключена."
        source=callback.get("from") or {};message=callback.get("message") or {};chat=message.get("chat") or {}
        if source.get("id")!=self.s.owner_user_id or source.get("is_bot") or chat.get("id")!=self.s.owner_user_id or chat.get("type")!="private":
            return "Нет полномочий."
        found=re.fullmatch(r"dev:install:([1-9]\d{0,18}):([0-9a-f]{12}):([0-9a-f]{8})",callback.get("data",""))
        if not found: return "Кнопка устарела."
        n=int(found[1])
        from .developer_lifecycle import location
        try: state=load(location(self.root,"lifecycle",n))
        except (OSError,ValueError): return "Нет проверенного релиза."
        if state.get("id")!=n or not self.store.conn.execute("SELECT 1 FROM dev_requests WHERE id=? AND kind='proposal'",(n,)).fetchone():
            return "Проект не принадлежит зарегистрированному запросу."
        if not active_epoch(self.root,state.get("epoch",0)):
            return "Разработка остановлена или карточка отменена аварийной остановкой."
        if state.get("status")!="ready" or state.get("head","")[:12]!=found[2] or state.get("base","")[:8]!=found[3]:
            return "Версия изменилась. Дождись новой кнопки."
        key=f"dev-life:{n}:ready:{state['head']}:{state['base']}:{state['run']}"
        sent=self.store.conn.execute("SELECT sent_message_id,target_chat_id FROM outgoing WHERE event_key=?",(key,)).fetchone()
        if not sent or not sent[0] or sent[0]!=message.get("message_id") or sent[1]!=self.s.owner_user_id:
            return "Подтверди именно актуальную карточку релиза."
        if self.store.conn.execute("SELECT 1 FROM dev_requests WHERE kind='install' AND id=?",(update,)).fetchone(): return "Уже принято."
        # Same exact revision can be approved only once, even with repeated clicks.
        approval=f"{n}:{state['head']}:{state['base']}:{state['run']}"
        self.store.conn.execute("CREATE TABLE IF NOT EXISTS dev_install_approvals(revision TEXT PRIMARY KEY,update_id INTEGER NOT NULL)")
        if not self.store.conn.execute("INSERT OR IGNORE INTO dev_install_approvals VALUES(?,?)",(approval,update)).rowcount: return "Эта версия уже согласована."
        try: atomic(job_path(self.root,"requests",update),{"id":update,"kind":"install","proposal":n,"head":state["head"],"base":state["base"],"run":state["run"],"epoch":state.get("epoch",0)})
        except (OSError,ValueError):
            self.store.conn.execute("DELETE FROM dev_install_approvals WHERE revision=?",(approval,))
            return "Очередь установки недоступна."
        self.store.conn.execute("INSERT INTO dev_requests(id,kind) VALUES(?,'install')",(update,))
        return f"Подтверждена установка PR #{state['pr']}, версия {state['head'][:12]}. Повторно проверю GitHub и запрошу установку."
    def notify_lifecycle(self):
        from .developer_lifecycle import location
        from .filedesk import enqueue
        for row in self.store.conn.execute("SELECT id FROM dev_requests WHERE kind='proposal' ORDER BY id DESC LIMIT 50").fetchall():
            n=row[0]
            try: state=load(location(self.root,"lifecycle",n))
            except (OSError,ValueError): continue
            status=state.get("status")
            if status not in {"checking","ready","repairing","blocked","merging","installing","installed","install_failed","failed","cancelled"}: continue
            head=state.get("head","");base=state.get("base","");run=state.get("run")
            if not re.fullmatch("[0-9a-f]{40}",head) or not re.fullmatch("[0-9a-f]{40}",base): continue
            key=f"dev-life:{n}:{status}:{head}:{base}:{run}"
            if self.store.conn.execute("SELECT 1 FROM outgoing WHERE event_key=?",(key,)).fetchone(): continue
            markup=None
            if status=="ready" and not active_epoch(self.root,state.get("epoch",0)): continue
            if status=="ready" and type(run) is int:
                markup={"inline_keyboard":[[{"text":"🚀 Установить обновление","callback_data":f"dev:install:{n}:{head[:12]}:{base[:8]}"}]]}
            self.store.queue(key,self.s.owner_user_id,state["message"][:3500]+"\nhttps://github.com/AIestimGRO/hi-jack-admin-helper-mvp/pull/"+str(state["pr"]),markup=markup)
            if status=="ready" and state.get("patch") and os.getenv("HJOPS_FILES_ENABLED")=="true":
                enqueue(self.store,f"dev-repair:{n}:{head}",self.s.owner_user_id,f"JACK_DEV_{n}_{head[:8]}.txt",state["patch"].encode(),"Обновлённый патч после исправления CI. Проверь перед установкой.")
    def tick(self):
        if not enabled() or not self.s.sending_enabled: return
        from .filedesk import enqueue
        with self.store.conn:
            ctl=control(self.root);ack=control_ack(self.root)
            if ack.get("epoch")==ctl["epoch"] and ack.get("action")==ctl["action"] and ack.get("status")=="done":
                self.store.queue(f"dev-control:{ctl['epoch']}:{ctl['action']}",self.s.owner_user_id,str(ack.get("message",""))[:1000])
            for row in self.store.conn.execute("SELECT id FROM dev_requests WHERE delivered=0 ORDER BY id LIMIT 20").fetchall():
                n=row[0]
                try: result=load(job_path(self.root,"results",n))
                except (OSError,ValueError): continue
                if result.get("id")!=n: continue
                if result.get("epoch",0)!=ctl["epoch"]:
                    self.store.conn.execute("UPDATE dev_requests SET delivered=1 WHERE id=?",(n,));continue
                self.store.queue(f"dev-result:{n}",self.s.owner_user_id,str(result.get("message","Результат недоступен"))[:3700])
                patch=result.get("patch")
                if isinstance(patch,str) and patch and os.getenv("HJOPS_FILES_ENABLED")=="true":
                    enqueue(self.store,f"dev:{n}",self.s.owner_user_id,f"JACK_DEV_{n}.txt",patch.encode(),"Проект изменений — код не запускался и не установлен.")
                report=result.get("report")
                if isinstance(report,str) and report and os.getenv("HJOPS_FILES_ENABLED")=="true":
                    enqueue(self.store,f"dev-models:{n}",self.s.owner_user_id,f"JACK_MODELS_{n}.txt",report.encode(),"Полный список GPT-моделей, полученный от API.")
                self.store.conn.execute("UPDATE dev_requests SET delivered=1 WHERE id=?",(n,))
            self.notify_lifecycle()
