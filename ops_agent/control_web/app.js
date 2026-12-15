"use strict";
const tg=window.Telegram?.WebApp;
const DEMO=location.protocol==="file:" || (new URLSearchParams(location.search).get("preview")==="1" && !tg?.initData);
const app=document.querySelector("#main"), dialog=document.querySelector("#dialog"), goal=document.querySelector("#goal");
const sections=[
 ["home","⌂","Главная"],["missions","◉","Решения"],["tournaments","♠","Турниры"],["stock","▣","Склад"],
 ["tasks","☷","Поручения"],["staff","♧","Команда"],["rating","♜","Рейтинг"],["supply","◫","Закупки"],
 ["reports","▤","Отчёты"],["finance","₽","Финансы"],["jackside","◈","JackSide"],["knowledge","▧","Правила"],
 ["health","◌","Состояние"],["stream","▶","Трансляции"],["owner-link","◎","JACK OWNER2"]
];
const bottom=[...sections.slice(0,4),["more","•••","Ещё"]];
const state={section:"home",data:null,seq:0,filter:"all",query:"",busy:false,connected:false,demoMissions:[],demoCounter:0,submission:null};
const text=v=>String(v??"—");
const fmt=v=>v===null||v===undefined||v===""?"н/д":Number.isFinite(Number(v))?Number(v).toLocaleString("ru-RU",{maximumFractionDigits:3}):String(v);
const money=v=>v===null||v===undefined?"н/д":fmt(v)+" ₽";
const when=v=>{if(!v)return"—";const normalized=typeof v==="string"&&/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(v)?v.replace(" ","T")+"Z":v;const d=new Date(typeof normalized==="number"?normalized*1000:normalized);return isNaN(d)?text(v):d.toLocaleString("ru-RU",{timeZone:"Europe/Moscow",day:"2-digit",month:"short",hour:"2-digit",minute:"2-digit"});};
const e=(tag,cls,...children)=>{const el=document.createElement(tag);if(cls)el.className=cls;for(const c of children.flat(Infinity)){if(c===null||c===undefined)continue;el.append(c instanceof Node?c:document.createTextNode(String(c)));}return el;};
const button=(label,fn,cls="btn")=>{const b=e("button",cls,label);b.type="button";b.addEventListener("click",fn);return b;};
const labels={wait_model:"Выбор режима",wait_question:"Нужно уточнение",wait_approval:"Требует решения",answered:"Готово",verified:"Проверено",blocked:"Заблокировано",uncertain:"Нужна сверка",cancelled:"Отменено",expired:"Истекло",route:"Принято",plan:"Планирование",execute:"В работе",review:"Проверка",pending:"На согласовании",approved:"В работе",done:"Выполнено",rejected:"Отклонено",active:"Активно",inactive:"Завершено",registered:"Регистрация",not_connected:"Не подключено",planning_only:"Тестовый режим"};
const waiting=new Set(["wait_model","wait_question","wait_approval"]);
const closed=new Set(["answered","verified","blocked","uncertain","cancelled","expired"]);
const tag=v=>e("span","tag "+(waiting.has(v)||v==="pending"?"warn":["answered","verified","done","active"].includes(v)?"good":["blocked","uncertain","rejected","expired"].includes(v)?"bad":""),labels[v]||labels[String(v).toLowerCase()]||text(v));
const notice=(s,w=false)=>e("div","notice"+(w?" warning":""),s);
const empty=s=>e("div","empty",s);
const heading=(label,action)=>e("div","section-title",e("h2","",label),action||null);
const hero=(k,title,sub)=>e("div","hero",e("div","eyebrow",k),e("h1","",title),e("p","",sub));
const tile=(name,value,detail,em=false,fn=null)=>{const x=e(fn?"button":"div","tile"+(em?" emphasis":""),e("span","label",name),e("span","value",value),e("span","detail",detail));if(fn){x.type="button";x.onclick=fn}return x;};
const kv=(k,v)=>e("div","kv",e("span","",k),e("span","",text(v)));
const navrow=(title,desc,icon,fn)=>{const b=e("button","list-btn",e("span","glyph",icon),e("span","grow",e("strong","",title),e("small","",desc)),e("span","chevron","›"));b.type="button";b.onclick=fn;return b;};
function toast(s){const t=document.querySelector("#toast");t.textContent=s;t.hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>{t.hidden=true},4200)}
function connection(ok,s){state.connected=ok;const c=document.querySelector("#connection");c.className="connection "+(ok?"online":"error");c.replaceChildren(e("span","dot"),s)}
function navRender(){
 const make=x=>{const b=e("button","nav-btn"+(x[0]===state.section||x[0]==="more"&&!bottom.some(y=>y[0]===state.section)?" active":""),e("span","nav-icon",x[1]),e("span","",x[2]));b.type="button";b.setAttribute("aria-label",x[2]);b.onclick=()=>navigate(x[0]);return b;};
 document.querySelector("#rail").replaceChildren(...sections.map(make));
 document.querySelector("#bottom").replaceChildren(...bottom.map(make));
}
const requestId=()=>globalThis.crypto?.randomUUID?.()||("request-"+Date.now()+"-"+Math.random().toString(36).slice(2));
async function api(endpoint,payload){
 if(DEMO)return demoApi(endpoint,payload);
 if(!tg?.initData)throw new Error("Открой JACK CONTROL через меню бота @HJackAI_bot.");
 const response=await fetch("./api/"+endpoint,{method:"POST",headers:{"Content-Type":"application/json","Authorization":"tma "+tg.initData},body:JSON.stringify(payload),credentials:"omit",cache:"no-store"});
 let result;try{result=await response.json()}catch{throw new Error("Сервер недоступен.")}
 if(!response.ok||!result.ok)throw new Error(result.error||"Ошибка сервера.");
 return result.data;
}
function fill(s){goal.value=s;goal.focus();goal.scrollIntoView({block:"nearest"});}
function openBot(){if(tg?.openTelegramLink)tg.openTelegramLink("https://t.me/HJackAI_bot");else window.open("https://t.me/HJackAI_bot","_blank","noopener")}
function confirmation(title,body,action,run){
 const content=document.querySelector("#dialog-content");
 const yes=button(action,async()=>{yes.disabled=true;try{await run();dialog.close()}catch(err){toast(err.message);yes.disabled=false}},"btn primary");
 content.replaceChildren(e("h2","",title),e("div","body-text",body),e("div","actions",yes,button("Назад",()=>dialog.close())));
 if(!dialog.open)dialog.showModal();
}
async function navigate(section,{keep=false}={}){
 state.section=section;if(!keep){state.filter="all";state.query=""}navRender();const seq=++state.seq;
 if(section==="more"){renderMore();return}
 app.replaceChildren(hero("JACK / CONTROL",sections.find(x=>x[0]===section)?.[2]||"JACK","Загрузка…"),e("div","skeleton"));
 try{const data=section==="owner-link"?await api("owner-link",{action:"status"}):await api("view",{section,query:state.query});if(seq!==state.seq)return;state.data=data;connection(true,DEMO?"ДЕМО":"ПОДКЛЮЧЕНО");render()}catch(err){if(seq!==state.seq)return;state.data=null;connection(false,"НЕТ СВЯЗИ");app.replaceChildren(hero("JACK / CONTROL","Не удалось загрузить",err.message),button("Повторить",()=>navigate(section,{keep:true}),"btn primary"),button("Открыть чат с Джеком",openBot,"btn"))}
}
function setFilter(f){state.filter=f;render()}
function filters(items){return e("div","filters",items.map(([id,n])=>button(n,()=>setFilter(id),"filter"+(state.filter===id?" selected":""))))}
function search(placeholder,run){const input=e("input","search");input.type="search";input.placeholder=placeholder;input.value=state.query;input.setAttribute("aria-label",placeholder);input.oninput=()=>{state.query=input.value;run()};return input}
function matches(v){return text(v).toLocaleLowerCase("ru").includes(state.query.toLocaleLowerCase("ru"))}
function missionCard(m,compact=false){
 const el=e("article","card"+(waiting.has(m.status)?" alert":m.status==="verified"?" ok":""));
 el.append(e("div","card-header",e("h3","",m.goal||"Поручение"),tag(m.status)),e("div","meta",when(m.updated)+" МСК"+(m.tier?" · "+(m.tier==="local"?"готовый сценарий":m.tier):"")));
 if(m.id&&m.version)el.append(e("div","meta","ID "+m.id+" · "+m.status+" · ред. "+m.revision+" · "+m.version.slice(0,12)));
 if(m.prompt){
  const p=e("div","body-text",m.prompt.text);el.append(p);
  const buttons=m.prompt.buttons||[];
  if(buttons.length)el.append(e("div","actions",buttons.map(b=>button(b.label,()=>confirmation(b.label,m.prompt.text,b.label,async()=>{
    await api("decision",{id:m.id,action:b.action,binding:m.prompt.binding,revision:m.prompt.revision});
    toast(DEMO?"Демо: решение принято":"Решение принято. Исполнение контролирует JACK.");await navigate(state.section,{keep:true});
  }),"btn "+(b.action.includes(":cancel:")?"danger":"primary")))));
  if(m.status==="wait_question")el.append(button("Ответить Джеку",()=>{
    const content=document.querySelector("#dialog-content");
    const field=e("textarea","search");field.rows=4;field.maxLength=2400;field.placeholder="Ответ на этот вопрос";
    const rid=requestId();
    const send=button("Отправить",async()=>{if(!field.value.trim())return;send.disabled=true;try{await api("answer",{id:m.id,answer:field.value.trim(),revision:m.prompt.revision,binding:m.prompt.binding,request_id:rid});dialog.close();toast("Ответ принят");await navigate(state.section,{keep:true})}catch(err){toast(err.message);send.disabled=false}},"btn primary");
    content.replaceChildren(e("h2","","Ответить на вопрос"),e("div","body-text",m.prompt.text),field,e("div","actions",send,button("Назад",()=>dialog.close())));dialog.showModal();
  }));
 }else if(m.prompt_unavailable)el.append(notice("Карточка не доставлена или истекла. Не подтверждай действие повторно вслепую.",true));
 if(m.final){const d=e("details","",e("summary","","Результат"),e("div","body-text",m.final));if(!compact)d.open=true;el.append(d)}
 return el;
}
function questionDecision(x,action){
 const resolve=action==="resolve",label=resolve?"Вопрос решён":"Открыть снова";
 confirmation(label,x.title+"\n\n"+(resolve?"Карточка уйдёт из входящих в архив решённых. Рейтинг и состояние поручения не изменятся.":"Карточка вернётся в рабочие вопросы. Исходная операция не изменится."),label,async()=>{
  await api("question-decision",{question_key:x.question_key,revision:x.question_revision,action});
  toast(resolve?"Вопрос решён":"Вопрос снова открыт");await navigate(state.section,{keep:true});
 });
}
function nativeDecision(x){
 const labels={tasks:"Поручения",rating:"Рейтинг"};
 const el=x.action==="task_review"?taskCard(x):e("article","card",e("div","card-header",e("h3","",x.title),e("span","tag warn",x.kind)),e("div","meta","Существующая карточка · "+(labels[x.section]||"JACK")),
  e("div","actions",button("Подробнее",()=>navigate(x.section)),button("Решить в Telegram",openBot,"btn primary")));
 if(x.question_key)el.append(e("div","actions",button("✓ Вопрос решён",()=>questionDecision(x,"resolve"),"btn resolved wide")));
 return el;
}
function resolvedQuestion(x){
 return e("article","card ok",e("div","card-header",e("h3","",x.title),e("span","tag good","Вопрос решён")),e("div","meta",x.kind+" · "+when(x.resolved_at)+" МСК · Владелец"),
  x.source_current?e("div","actions",button("Открыть снова",()=>questionDecision(x,"reopen"))):e("div","meta","Исходная карточка изменилась или больше не актуальна."));
}
function renderHome(d){
 const tasks=d.tasks||{},wait=d.waiting||[],native=d.native||[],sales=d.sales,rev=sales?.complete?sales?.totals?.DishDiscountSumInt:null;
 const prior=d.comparison?.complete?d.comparison?.totals?.DishDiscountSumInt:null;
 const compare=rev!=null&&prior!=null&&Number(prior)>0?((Number(rev)/Number(prior)-1)*100).toLocaleString("ru-RU",{maximumFractionDigits:1})+"% к тому же дню недели":"Закрытый день OLAP";
 const events=d.tournaments_today,staff=d.staff?.employees, present=staff?.filter(x=>x.confirmation_state==="present")||[];
 const count=d.waiting_count??wait.length;
 app.append(hero("HI, JACK CLUB / OWNER","Пульт управления","Сегодня "+text(d.date)+" · МСК"));
 app.append(e("div","grid",
  tile("Продажи вчера",money(rev),sales?.complete?compare:"Нет полной выгрузки",false,()=>navigate("finance")),
  tile("Турнир сегодня",events==null?"н/д":events.length?when(events[0].started_at).split(", ").pop():"Нет в календаре",events?.length?events[0].title:"Mini App игроков",false,()=>navigate("tournaments")),
  tile("На месте",staff?String(present.length):"н/д",staff?"По подтверждениям, без плана смены":"Нет данных явки",false,()=>navigate("staff")),
  tile("Требуют внимания",fmt(count+(d.native_count??native.length)),"Решения и рабочие вопросы",true,()=>navigate("missions"))
 ));
 app.append(heading("Требуют внимания",button("Все решения →",()=>navigate("missions"),"link")));
 if(count||native.length){wait.slice(0,2).forEach(m=>app.append(missionCard(m,true)));native.slice(0,3).forEach(x=>app.append(nativeDecision(x)))}else app.append(empty("Нет ожидающих карточек в доступных источниках."));
 if(d.stock?.issues?.length){
  app.append(e("article","card alert",e("div","card-header",e("h3","","Склад: нужна сверка"),e("span","tag warn",String(d.stock.issues.length))),
   ...d.stock.issues.slice(0,3).map(x=>kv(x.name,fmt(x.quantity)+" "+(x.unit||""))),
   e("div","actions",button("Открыть склад",()=>navigate("stock")),button("План закупок",()=>navigate("supply"),"btn primary"))));
 }else if(d.stock)app.append(e("article","card",e("h3","","Склад"),e("div","meta","Нет предупреждений о сопоставимости текущего снимка."),button("План закупок",()=>navigate("supply"))));
 if(d.staff)app.append(e("article","card",e("h3","","Смена"),...staff.map(x=>kv(x.name,({present:"На месте",late:"В пути / опаздывает",left:"Смену закончил",not_confirmed:"Не подтверждено",not_due:"До контрольного времени"})[x.confirmation_state]||text(x.confirmation_state))),button("Команда →",()=>navigate("staff"))));
 if(d.next_tournaments?.length)app.append(e("article","card",e("h3","","Ближайшие турниры"),...d.next_tournaments.slice(0,3).map(t=>kv(t.title,when(t.started_at)+" МСК")),button("Календарь →",()=>navigate("tournaments"))));
 app.append(heading("Быстрые действия"),e("div","quick",
  ...[["♠","Создать турнир",tournamentForm],["♜","Рассчитать рейтинг",()=>fill("Джек, подготовь рейтинг последнего завершённого турнира")],["▣","План закупок",()=>navigate("supply")],["☷","Дать поручение",()=>fill("Джек, создай задачу ")]].map(([icon,label,fn])=>button(e("span","",e("span","",icon),e("br"),label),fn,"quick-action"))
 ));
 if(d.recent_reports?.length)app.append(heading("Последние отчёты",button("Архив →",()=>navigate("reports"),"link")),e("article","card",...d.recent_reports.map(x=>kv(text(x.text).split("\n")[0].slice(0,90),when(x.sent_at)))));
 app.append(heading("Последняя активность",button("История →",()=>navigate("missions"),"link")));
 (d.missions||[]).filter(m=>!waiting.has(m.status)).slice(0,3).forEach(m=>app.append(missionCard(m,true)));
}
function renderMissions(d){
 const native=d.native||[],resolved=d.resolved_questions||[];
 app.append(hero("01 / ВХОДЯЩИЕ","Центр решений","Миссии и предложения решаются здесь. Отчёты и рейтинг — через исходный рабочий контур."));
 app.append(e("div","grid",tile("Миссии требуют решения",fmt(d.waiting_count??(d.items||[]).filter(m=>waiting.has(m.status)).length),"Подтверждение здесь",true),tile("Рабочие вопросы",fmt(d.native_count??native.length),"Предложения и контроль")));
 app.append(filters([["all","Входящие"],["waiting","Миссии"],["native","Рабочие вопросы"],["working","В работе"],["closed","Завершены"],["resolved","Решённые ("+resolved.length+")"]]));
 const items=(d.items||[]).filter(m=>(state.filter==="all"||state.filter==="waiting")&&waiting.has(m.status)||state.filter==="working"&&!waiting.has(m.status)&&!closed.has(m.status)||state.filter==="closed"&&closed.has(m.status));
 if(state.filter!=="native"&&items.length){app.append(heading("Миссии"));items.forEach(m=>app.append(missionCard(m)))}
 if((state.filter==="all"||state.filter==="native")&&native.length){app.append(heading("Рабочие вопросы"));native.forEach(x=>app.append(nativeDecision(x)))}
 if(state.filter==="resolved"&&resolved.length){app.append(heading("Решённые вопросы"));resolved.forEach(x=>app.append(resolvedQuestion(x)))}
 if(!items.length&&(!native.length||!["all","native"].includes(state.filter))&&(state.filter!=="resolved"||!resolved.length))app.append(empty("Нет карточек в выбранном разделе."));
 if(d.review_count||d.signal_count)app.append(button("Исторические записи и сигналы →",()=>navigate("tasks")));
 if(d.rating_source_available===false)app.append(notice("Источник рейтинга недоступен, проверь раздел позже.",true));
}

function taskDecision(t,action,label){
 const source=t.source_text||t.summary;
 confirmation(label,"#"+t.id+" · "+t.summary+"\n\n"+(action==="dismiss"?"Запись будет отклонена, история сохранится.":"Исполнитель: "+(t.options||[]).find(x=>x.value===action)?.label+"\nЗадача будет запущена в штатном контуре сотрудников.")+"\n\nИсточник: "+source,label,async()=>{
  await api("task-decision",{id:String(t.id),binding:t.binding,action});
  toast(action==="dismiss"?"Отклонено":"Задача запущена");await navigate(state.section,{keep:true});
 });
}
function chooseTask(t){
 const content=document.querySelector("#dialog-content");
 const select=e("select","search");select.setAttribute("aria-label","Исполнитель");
 select.append(e("option","","Выбери исполнителя"));select.options[0].value="";select.options[0].disabled=true;
 for(const o of t.options||[]){const opt=e("option","",o.label);opt.value=o.value;select.append(opt)}
 const yes=button("Запустить задачу",()=>{if(select.value)taskDecision(t,select.value,"Запустить задачу")},"btn primary");yes.disabled=true;select.onchange=()=>yes.disabled=!select.value;
 content.replaceChildren(e("h2","","Назначить исполнителя"),e("div","body-text",t.summary),select,e("div","actions",yes,button("Назад",()=>dialog.close())));
 if(!dialog.open)dialog.showModal();
}
function taskCard(t){
 const c=e("article","card",e("div","meta","#"+t.id+" · "+({operations:"STAFF",staff:"STAFF",strategy:"EXPRESS",dealer:"DEALER",iiko:"iiko",r14:"Поручение"}[t.source_type]||"Запись")+" · "+when(t.created_at)),e("h3","",t.summary),e("div","actions",e("span","tag "+(t.bucket==="proposals"?"warn":""),t.bucket==="active"?"В работе":t.kind||"На разборе")));
 if(t.bucket==="active"||t.can_start)c.append(kv("Исполнитель",t.assignee||"Не назначен"),kv("Срок",t.due_at_utc?when(t.due_at_utc)+" МСК":"Не задан"));
 if(t.operational_status&&t.bucket==="active")c.append(e("div","meta",t.operational_status));
 if(t.source_text&&t.source_text!==t.summary)c.append(e("details","",e("summary","","Исходное сообщение"),e("div","body-text",t.source_text)));
 if(t.report)c.append(e("div","body-text",t.report));
 if(t.status==="pending"){
   if(t.bucket==="review"&&!t.can_start)c.append(e("div","meta","Не является подтверждённым поручением. Можно отклонить запись."));
   c.append(e("div","actions",t.can_start?button("Запустить задачу",()=>chooseTask(t),"btn primary"):null,t.can_dismiss?button(t.bucket==="signals"?"Снять сигнал":"Отклонить",()=>taskDecision(t,"dismiss",t.bucket==="signals"?"Снять сигнал":"Отклонить"),"btn danger"):null));
 }else c.append(button("Уточнить статус",()=>fill("Джек, проверь состояние задачи №"+t.id)));
 return c;
}
function renderTasks(d){
 const counts=d.counts||{};
 app.append(hero("02 / ОПЕРАЦИИ","Поручения","Настоящие предложения и активные задачи отдельно от сигналов и исторических записей."));
 app.append(button("+ Новое поручение",()=>fill("Джек, создай задачу "),"btn primary"),filters([["all","Рабочие ("+ (Number(counts.active||0)+Number(counts.proposals||0))+")"],["proposals","Предложения ("+(counts.proposals||0)+")"],["active","В работе ("+(counts.active||0)+")"],["signals","iiko ("+(counts.signals||0)+")"],["review","На разборе ("+(counts.review||0)+")"]]));
 const items=(d.items||[]).filter(t=>state.filter==="all"?["active","proposals"].includes(t.bucket):state.filter===t.bucket);
 if(state.filter==="review")app.append(notice("Старые записи без штатной карточки предложения. Не считаются входящими задачами. Источник можно открыть, запись — отклонить.",true));
 if(state.filter==="signals")app.append(notice("Автоматические сигналы учета, а не поручения сотруднику. Снятие сигнала не исправляет остатки в iiko."));
 if(!items.length)app.append(empty("Нет записей в этой категории."));
 items.forEach(t=>app.append(taskCard(t)));
}
function renderStaff(d){
 app.append(hero("03 / КОМАНДА","Сотрудники","Явка по подтверждениям, а не физическая проверка присутствия."));
 if(d.shift)app.append(e("article","card",e("h3","","Сегодняшняя смена"),e("div","body-text",d.shift)));
 for(const p of d.employees||[]){const c=e("article","card",e("div","card-header",e("h3","",p.name),tag(p.confirmation_state||p.status||p.attendance_status||"н/д")));for(const k of ["confirmation_state","phase","eta","as_of_moscow"])if(p[k]!==undefined&&p[k]!==null)c.append(kv({confirmation_state:"Подтверждение",phase:"Контроль явки",eta:"Ожидаемое время",as_of_moscow:"На момент"}[k],typeof p[k]==="object"?JSON.stringify(p[k]):text(p[k])));c.append(button("Проверить смену",()=>fill("Джек, уточни явку сотрудника "+p.name)));app.append(c)}
 app.append(button("График смен",()=>fill("Джек, покажи график смен"),"btn"));
}
function tournamentForm(){
 const content=document.querySelector("#dialog-content");
 const title=e("input","");title.placeholder="Например, FREE ROLL!";title.maxLength=64;
 const date=e("input","");date.type="date";date.min=new Date().toLocaleDateString("sv-SE",{timeZone:"Europe/Moscow"});
 const clock=e("input","");clock.type="time";
 date.onchange=()=>{const d=new Date(date.value+"T12:00:00Z").getUTCDay();clock.value=d===0||d===6?"19:00":"19:10"};
 const form=e("form","stack",e("label","","Название",title),e("label","","Дата (МСК)",date),e("label","","Начало (МСК)",clock));
 title.required=date.required=clock.required=true;
 const submit=e("button","btn primary","Подготовить карточку");submit.type="submit";
 form.append(notice("Параметры, правила и эмблема будут взяты из последнего аналога, если он найден. Перед созданием обязательно будет точное подтверждение."),e("div","actions",submit,button("Назад",()=>dialog.close())));
 form.onsubmit=async ev=>{ev.preventDefault();if(!form.reportValidity())return;submit.disabled=true;
  const goalText="Джек, создай турнир "+title.value.trim()+" на "+date.value+" в "+clock.value+" МСК";
  try{await api("mission",{goal:goalText,request_id:requestId()});dialog.close();toast(DEMO?"Демо: создано поручение":"Поручение принято. Проверь карточку согласования.");await navigate("missions")}catch(err){toast(err.message);submit.disabled=false}};
 content.replaceChildren(e("h2","","Новый турнир"),form);dialog.showModal();
}
function renderTournaments(d){
 app.append(hero("04 / ИГРОВОЙ ЗАЛ","Турниры","Календарь из Mini App игроков. Создание через обычную миссию JACK."));
 app.append(button("+ Создать турнир",tournamentForm,"btn primary"));
 app.append(filters([["all","Все"],["future","Предстоящие"],["past","Прошедшие"]]));
 const now=Date.now();const list=(d.items||[]).filter(t=>state.filter==="all"||(state.filter==="future"?new Date(t.started_at)>=now:new Date(t.started_at)<now));
 if(d.truncated)app.append(notice("Календарь сокращён; отображается часть турниров."));
 for(const t of list){
  const c=e("article","card",e("div","card-header",e("h3","",t.title),tag(t.status)),e("div","meta",when(t.started_at)+" МСК"),kv("Месяц рейтинга",t.rating_month||"Не задан"),e("div","actions",button("Параметры",()=>fill("Джек, покажи параметры турнира #"+t.id)),button("Рейтинг",()=>fill("Джек, проверь рейтинг турнира #"+t.id))));
  app.append(c)
 }
 if(!list.length)app.append(empty("Нет турниров в выбранном периоде."));
}
function renderStock(d){
 app.append(hero("05 / SUPPLY","Склад","Объединённые остатки основной позиции и подтверждённых дублей. Снимок: "+when(d.stock_at)+" МСК."));
 app.append(e("div","actions",button("Обновить iiko",()=>confirmation("Обновить данные","Запросить свежие остатки и каталог через штатный сервис iiko. Саму iiko не меняем.","Обновить",async()=>{const r=await api("refresh-stock",{request_id:requestId()});toast("Запрос: "+text(r.status)+". После завершения обнови экран.")}),"btn primary"),button("Закупки →",()=>navigate("supply"))));
 const groups=[["beer","Пиво и сидр"],["water","Вода"],["drinks","Безалкогольные напитки"],["tea","Чай и кофе"],["snacks","Снеки и сладости"],["food","Готовые блюда"],["desserts","Десерты"],["review","Уточнить категорию"]];
 const rows=d.items||[];
 const list=e("div","quantity-list");
 const draw=()=>{
   const filtered=rows.filter(x=>matches(x.name)||matches((x.members||[]).map(m=>m.name).join(" "))).filter(x=>state.filter==="all"||state.filter==="issues"&&(x.reasons||[]).length||state.filter==="linked"&&(x.members||[]).length>1);
   list.replaceChildren();if(!filtered.length){list.append(empty("Ничего не найдено."));return}
   for(const [id,label] of groups){
     const items=filtered.filter(x=>(x.category||"review")===id).sort((a,b)=>a.name.localeCompare(b.name,"ru")||String(a.store_name).localeCompare(String(b.store_name),"ru"));
     if(!items.length)continue;
     const group=e("details","stock-group");group.open=!!state.query||state.filter!=="all"||id==="review";
     const issueCount=items.filter(x=>x.reasons?.length).length;
     group.append(e("summary","stock-summary",e("span","grow",label),e("span","meta",String(items.length)+" поз."),issueCount?e("span","meta error",String(issueCount)+" к сверке"):null));
     const body=e("div","stock-group-body");
     for(const x of items){const q=x.estimated_quantity;const c=e("article","stock-item",e("div","row",e("div","grow",e("strong","",x.name),e("div","meta",x.store_name||"Склад")),e("span","qty"+(q!==null&&Number(q)<0?" bad":""),fmt(q)+" "+(x.unit||""))));
       if(x.reasons?.length)c.append(e("div","meta error",x.reasons.join("; ")));
       if(x.members?.length>1)c.append(e("details","stock-members",e("summary","","Состав остатка"),...x.members.map(m=>kv(m.name,fmt(m.quantity)))));
       body.append(c)
     }
     group.append(body);list.append(group)
   }
 };
 app.append(e("div","meta","Показано "+rows.length+" поз. · инвентарь скрыт: "+(d.hidden?.inventory||0)),search("Поиск по товару или дублю",draw),filters([["all","Все"],["issues","Требуют сверки"],["linked","Дубли"]]),list);draw();
}

function renderSupply(d){
 const forecast=d.forecast||[],baskets=d.baskets||[],coverage=d.coverage||{};
 app.append(hero("06 / SUPPLY","Умные закупки","Снимок "+when(d.stock_at)+" МСК · расчётные остатки и история продаж."));
 app.append(e("div","actions",button("Склад →",()=>navigate("stock")),button("Обновить расчёт",()=>navigate("supply",{keep:true}),"btn primary")));
 app.append(e("div","grid",tile("К закупке",fmt(forecast.filter(x=>x.suggested_qty>0).length),"Предварительные позиции",true),tile("К сверке",fmt(forecast.filter(x=>x.reasons?.length).length),"Нет уверенного расчёта"),tile("История",fmt(coverage["90"]??null)+"/90","Закрытых дней"),tile("Горизонт",fmt(d.horizon_days??7)+" дн.","После поставки")));
 app.append(notice(d.notice||"Проверяй реальные цены и сроки перед заказом.",true));
 if(d.method)app.append(e("div","meta",d.method));
 app.append(filters([["all","Корзины"],["forecast","Прогноз"],["review","К сверке"],["policy","Правила"]]));
 if(state.filter==="all"){
   for(const b of baskets){
     const p=d.suppliers?.[b.supplier]||{};
     const c=e("article","card",e("div","card-header",e("h3","",b.name),e("span","tag "+(b.lines?.length?"warn":""),b.lines?.length?"Черновик":"Нет потребности")));
     if(b.lines?.length){
       c.append(kv("Предлагаемое количество",fmt(b.units)+" ед."),kv("По историческим ценам",money(b.estimated_total)));
       if(b.minimum_rub)c.append(kv("Минимальный заказ",money(b.minimum_rub)));
       if(p.preferred_min_rub)c.append(kv("Желательно",money(p.preferred_min_rub)+" – "+money(p.preferred_max_rub)));
       if(p.indicative_minimum_range_rub)c.append(kv("Ориентир минимума",p.indicative_minimum_range_rub.map(money).join(" – ")));
       if(b.supplier==="qumi")c.append(kv("Известный запас",fmt(b.known_frozen_units)+" порц."),kv("Расчётное свободное место",fmt(b.approx_free_space)+" порц."),kv("Минимум / кратность","80 / 10"));
       const lines=e("details","",e("summary","","Состав корзины ("+b.lines.length+")"));
       for(const x of b.lines)lines.append(e("div","stock-item",e("div","row",e("strong","grow",x.name),e("span","qty",fmt(x.suggested_qty)+" "+(x.unit||""))),e("div","meta","Остаток "+fmt(x.balance)+" · цель "+fmt(x.target)+" · цена "+money(x.historical_unit_price)+(x.price_date?" · "+x.price_date.slice(0,10):""))));
       c.append(lines);
       for(const reason of b.reasons||[])c.append(e("div","meta error",reason));
       if(b.supplier==="metro")c.append(e("div","meta","Rioba: вопрос только при реальной подготовке заказа, не при просмотре прогноза."));
     }
     app.append(c)
   }
   if(!baskets.length)app.append(empty("Нет рассчитанных корзин. Проверь историю и политику."));
 }
 if(["forecast","review"].includes(state.filter)){
   const list=e("div","stack");
   const draw=()=>{list.replaceChildren();let rows=forecast.filter(x=>(state.filter!=="review"||x.reasons?.length)&&matches(x.name));
   for(const x of rows){const c=e("article","card",e("div","card-header",e("h3","",x.name),e("span","tag "+(x.reasons?.length?"warn":x.suggested_qty>0?"warn":"good"),x.reasons?.length?"Сверить":x.suggested_qty>0?"К закупке":"Достаточно")));
     c.append(kv("Расчётный остаток",fmt(x.balance)+" "+(x.unit||"")),kv("Запаса на",x.days_left==null?"н/д":fmt(x.days_left)+" дн."),kv("Продажи 7 / 30 / 90",["7","30","90"].map(n=>fmt(x.sales?.[n])).join(" / ")),kv("Целевой запас",fmt(x.target)),kv("Предлагаем купить",fmt(x.suggested_qty)),kv("Поставщик",d.suppliers?.[x.supplier]?.name||"Не подтверждён"));
     if(x.tournament_rate!=null)c.append(kv("На день с турниром / без",fmt(x.tournament_rate)+" / "+fmt(x.other_day_rate)));
     if(x.reasons?.length)c.append(e("div","meta error",x.reasons.join("; ")));list.append(c)}
   if(!rows.length)list.append(empty("Нет позиций."))};
   app.append(search("Поиск по товару",draw),list);draw();
 }
 if(state.filter==="policy"){
  for(const [id,p] of Object.entries(d.suppliers||{})){
   const c=e("article","card",e("h3","",p.name||id));
   if(p.minimum_rub)c.append(kv("Минимальный заказ",money(p.minimum_rub)));
   if(p.indicative_minimum_range_rub)c.append(kv("Ориентир",p.indicative_minimum_range_rub.map(money).join(" – ")));
   if(p.preferred_min_rub)c.append(kv("Желательно",money(p.preferred_min_rub)+" – "+money(p.preferred_max_rub)));
   if(p.minimum_total_units)c.append(kv("Минимум",p.minimum_total_units+" порций"),kv("Кратность",p.line_multiple+" шт."),kv("Вместимость","≈ "+p.approximate_freezer_capacity_units+" шт."));
   if(p.expected_delivery_days)c.append(kv("Доставка","Ожидается на следующий день"));
   if(id==="metro")c.append(e("div","meta","Rioba: только запрос при очередном реальном заказе, не отдельное уведомление."));
   app.append(c);
  }
 }
}
function renderReports(d){
 app.append(hero("07 / ОТЧЁТНОСТЬ","Отчёты","Последние доставленные владельцу отчёты. Исходные файлы пока остаются в Telegram."));
 const rows=e("div","stack");const draw=()=>{rows.replaceChildren();const found=(d.items||[]).filter(r=>matches(r.text));for(const r of found){const lines=text(r.text).split("\n");rows.append(e("article","card report-item",e("div","card-header",e("h3","",lines[0].slice(0,180)),e("span","tag good","Доставлен")),e("div","meta",when(r.sent_at)+" МСК"),e("details","",e("summary","","Открыть отчёт"),e("div","body-text",r.text)),button("Чат с оригиналом",openBot)))}if(!found.length)rows.append(empty("Отчёты не найдены."))};
 app.append(search("Поиск по отчётам",draw),rows);draw();
}
function renderRating(d){
 app.append(hero("08 / JACK RATING","Рейтинг","Расчёты и операции рейтинга. Публикация требует штатного согласования."));
 app.append(e("div","actions",button("Подготовить рейтинг",()=>fill("Джек, подготовь рейтинг последнего завершённого турнира"),"btn primary"),button("Проверить отчёт",()=>fill("Джек, проверь последний отчёт рейтинга"))));
 if(Array.isArray(d)){if(!d.length)app.append(empty("Операций пока нет."));for(const job of d){app.append(e("article","card",e("div","card-header",e("h3","",job.title||"Рейтинг #"+text(job.tid||job.job_id)),tag(job.state)),kv("Турнир",job.tid||"—"),kv("Версия",job.revision||"—"),e("div","meta","Публикация в Mini App отдельно проверяется."),button("Проверить публикацию",()=>fill("Джек, проверь публикацию рейтинга турнира #"+job.tid))))}}else renderData(d);
}
function renderData(d){
 // Generic structured evidence, not a fictional dashboard. Nested values
 // remain expandable, with no HTML injection from external data.
 function row(k,v,depth=0){
  if(v!==null&&typeof v==="object"){const dd=e("details","",e("summary","",k+(Array.isArray(v)?" · "+v.length:"")));dd.open=depth===0;const nested=Object.entries(v);if(!nested.length)dd.append(empty("Нет данных"));else nested.slice(0,100).forEach(([a,b])=>dd.append(row(Array.isArray(v)?String(Number(a)+1):a,b,depth+1)));return dd}
  return kv(k,text(v))
 }
 if(d.report)app.append(e("article","card",e("div","body-text",d.report)));
 const entries=Object.entries(d).filter(([k])=>k!=="report");if(entries.length){const c=e("article","card");for(const [k,v] of entries)c.append(row(k,v));app.append(c)}
}
function renderOwnerLink(d){
 app.append(hero("JACK / ДОСТУП","JACK OWNER2","ChatGPT · HI, JACK CLUB"));
 if(DEMO){app.append(notice("Управление доступом доступно только владельцу в Telegram."));return}
 const feedback=e("div","");
 feedback.setAttribute("role","status");
 const details=e("article","card");
 app.append(details,feedback);
 if(d.fingerprint)details.append(kv("Отпечаток",d.fingerprint));
 if(d.state==="revoked"){
  details.append(heading("Доступ отозван"),notice("Повторное подключение автоматически не выполняется. История поручений сохранена."));
  return;
 }
 if(!["active","unlinked"].includes(d.state)){details.append(notice("Статус доступа не получен.",true));return}
 const linked=d.state==="active";
 const field=e("input","search");
 field.type="text";field.maxLength=24;field.placeholder="Код из своего чата";
 field.setAttribute("aria-label","Код подключения JACK OWNER2");
 field.autocomplete="off";field.spellcheck=false;field.autocapitalize="characters";
 const basic="mission:read";
 const club=basic+" knowledge:read tasks:read club:read supply:read finance:read";
 const operator=club+" mission:create mission:clarify mission:decide mission:approve rating:prepare rating:publish supply:refresh";
 const descriptions={
  link:["Сверить код","Подключить JACK OWNER2?","Сверь отпечаток с ответом на свой запрос в ChatGPT. Разрешаешь чтение своих поручений, их текста, статуса и результата.","Разрешить чтение",basic],
  club:["Разрешить чтение данных клуба","Разрешить чтение данных клуба?","Поручения, правила, задачи сотрудников, турниры, рейтинги, закупки, остатки и продажи iiko, движения по счетам и сводка JC. Создание поручений и публикация будут закрыты.","Разрешить чтение клуба",club],
  basic:["Оставить только поручения","Ограничить доступ?","ChatGPT сможет читать только твои поручения. Остальные права будут отозваны.","Ограничить",basic],
  operate:["Сверить код управления","Разрешить управление клубом?","Помимо чтения данных клуба и финансов, ChatGPT сможет создавать и уточнять поручения, принимать решения, одобрять действия, обновлять сводку iiko, ставить в очередь расчёт, исправление и публикацию рейтинга. Сверь код и отпечаток. Не подтверждай чужой запрос.","Разрешить управление",operator],
  revoke:["Отозвать доступ","Отозвать доступ JACK OWNER2?","ChatGPT потеряет весь доступ. Telegram продолжит работать. Ранее принятые в работу операции сохранятся.","Подтвердить отзыв",basic]
 };
 function choice(op){
  const [label,title,message,accept,scope]=descriptions[op];
  const needsCode=op==="link"||op==="operate";
  const css=op==="revoke"||op==="operate"?"btn danger":"btn primary";
  const preview=button(label,async()=>{
   const code=field.value.replace(/[\s-]/g,"").toUpperCase();
   if(needsCode&&!/^[A-F0-9]{16}$/.test(code)){
    feedback.replaceChildren(notice("Вставь 16 символов кода из своего запроса в ChatGPT.",true));return;
   }
   preview.disabled=true;
   const seq=state.seq;
   try{
    const body={action:op==="link"?"preview":"preview-"+op};
    if(needsCode)body.code=code;
    const v=await api("owner-link",body);
    if(state.seq!==seq)return;
    if(v.operation!==op||v.scope!==scope||!v.ticket||!v.fingerprint||
       (linked&&v.fingerprint!==d.fingerprint))throw new Error("Запрос изменился. Обнови статус.");
    field.value="";
    const warning=e("div","");
    warning.setAttribute("role","alert");
    const yes=button(accept,async()=>{
     yes.disabled=true;
     try{
      if(Date.now()>=v.expires*1000)throw new Error("Срок подтверждения истёк. Обнови статус.");
      const r=await api("owner-link",{action:"confirm",operation:v.operation,ticket:v.ticket});
      if(r.state!==(op==="revoke"?"revoked":"active")||r.fingerprint!==v.fingerprint||r.scope!==scope)
       throw new Error("Обнови статус подключения.");
      dialog.close();
      if(state.seq===seq)await navigate("owner-link");
      toast(op==="revoke"?"Доступ отозван":"Права сохранены. Повтори запрос в ChatGPT.");
     }catch(err){warning.replaceChildren(notice(err.message,true));yes.disabled=false}
    },css);
    document.querySelector("#dialog-content").replaceChildren(e("h2","",title),e("div","body-text",message),
     kv("Отпечаток",v.fingerprint),kv("После решения",op==="revoke"?"Доступ закрыт":scope),
     kv("Подтвердить до",when(v.expires)+" МСК"),warning,e("div","actions",button("Отмена",()=>dialog.close()),yes));
    dialog.showModal();
   }catch(err){feedback.replaceChildren(notice(err.message,true))}
   finally{preview.disabled=false}
  },css);
  return preview;
 }
 if(linked){
  details.append(heading(d.scope===basic?"Чтение разрешено":d.scope===club?"Чтение клуба":"Управление клубом"),
   kv("Права",d.scope),notice("Для каждого изменения заново открой JACK CONTROL в Telegram."));
  if(d.scope!==club)details.append(choice("club"));
  if(d.operator_pending)details.append(field,choice("operate"));
  if(d.scope!==basic)details.append(choice("basic"));
  details.append(e("div","actions",button("Сверить поручения",()=>navigate("missions")),choice("revoke")));
 }else{
  details.append(heading("Подключить ChatGPT"),e("p","body-text","Попроси JACK OWNER2 показать поручения. Вставь код из своего чата. Он действует до 5 минут."),
   notice("Не используй коды из чужих сообщений. Пароль и токены не нужны.",true),field,e("div","actions",choice("link")));
 }
}
function renderMore(){
 app.replaceChildren(hero("JACK / МОДУЛИ","Все разделы","Единый центр управления клубом."));
 for(const [id,icon,label] of sections.slice(4))app.append(navrow(label,({"owner-link":"Доступ ChatGPT к данным клуба",tasks:"Задачи, согласования",staff:"Смена, явка, команда",rating:"Расчёт и проверка",supply:"Поставщики и потребность",reports:"История отчётов",finance:"iiko и финансовая аналитика",jackside:"JC и погашения",knowledge:"Утверждённые правила",health:"Очереди, состояние агента",stream:"Будущий модуль OBS / RTMP"})[id],icon,()=>navigate(id)));
 app.append(navrow("Чат с JACK","Открыть личку Telegram","J",openBot));
}
function render(){
 app.replaceChildren();if(DEMO)app.append(e("div","notice demo-banner","ДЕМО · Вымышленные данные. Операции не отправляются в клуб."));
 const d=state.data||{};
 switch(state.section){
 case"owner-link":renderOwnerLink(d);break;
 case"home":renderHome(d);break;
 case"missions":renderMissions(d);break;
 case"tasks":renderTasks(d);break;
 case"staff":renderStaff(d);break;
 case"tournaments":renderTournaments(d);break;
 case"stock":renderStock(d);break;
 case"supply":renderSupply(d);break;
 case"reports":renderReports(d);break;
 case"rating":renderRating(d);break;
 case"finance":app.append(hero("09 / ФИНАНСЫ","Финансы","Данные iiko; не аудированный P&L."));renderData(d);break;
 case"jackside":app.append(hero("10 / JACKSIDE","JackCoin","Покупки и погашения. Фактическая выдача требует проверки."));renderData(d);break;
 case"health":app.append(hero("11 / СИСТЕМА","Состояние JACK","Локальные сигналы компонентов, а не гарантия внешней доступности."));renderData(d);break;
 case"knowledge":app.append(hero("12 / ПРАВИЛА","Память клуба","Утверждённые правила и решения."),button("Найти правило",()=>fill("Джек, найди правило клуба о "),"btn"));renderData(d);break;
 case"stream":app.append(hero("13 / LIVE","Трансляции","Будущий модуль управления эфиром."),notice(d.notice||"Пока не подключено.",true),...["Статус OBS / RTMP","Предпросмотр эфира","Переключение сцен","Запуск / остановка трансляции","Диагностика подключения DJI"].map(x=>e("div","list-btn",e("span","glyph","▶"),e("div","grow",x),e("span","tag","В планах"))));break;
 }
}
document.querySelector("#composer").onsubmit=async ev=>{
 ev.preventDefault();if(state.busy||!goal.value.trim())return;
 const value=goal.value.trim();state.busy=true;const b=ev.currentTarget.querySelector("button");b.disabled=true;
 if(!state.submission||state.submission.goal!==value)state.submission={goal:value,request_id:requestId()};
 try{await api("mission",state.submission);state.submission=null;goal.value="";toast(DEMO?"Демо: поручение добавлено":"Поручение принято. Следи за статусом в «Решения».");await navigate("missions")}catch(err){toast(err.message)}finally{state.busy=false;b.disabled=false}
};
document.querySelector("#refresh").onclick=()=>navigate(state.section,{keep:true});
document.querySelectorAll("[data-nav]").forEach(b=>b.onclick=()=>navigate(b.dataset.nav));
try{tg?.ready();tg?.expand();tg?.setHeaderColor("#111313");tg?.setBackgroundColor("#111313")}catch{}
function demoApi(endpoint,payload){
 const stamp=Date.now()/1000;
 if(!state.demoMissions.length&&state.demoCounter===0){
  state.demoCounter=2;
  state.demoMissions=[
   {id:"1",goal:"Создать FREE ROLL! 21 декабря",status:"wait_approval",tier:"local",updated:stamp,prompt:{text:"FREE ROLL!\n21 декабря · 19:10 МСК\n40 мест + 10 резерв\nВзнос: 0 ₽\nМесяц рейтинга: декабрь\n\nТурнир ещё не создан.",revision:1,binding:"demo",buttons:[{label:"Создать турнир",action:"ag6:run:1:1"},{label:"Отменить",action:"ag6:cancel:1:1"}]}},
   {id:"2",goal:"Сверка складских остатков",status:"verified",updated:stamp-800,final:"Демо: консолидированные остатки готовы к проверке."}
  ];
 }
 if(endpoint==="mission"){const id=String(++state.demoCounter);state.demoMissions.unshift({id,goal:payload.goal,status:"route",updated:stamp});return{id,status:"route"}}
 if(endpoint==="decision"){const m=state.demoMissions.find(x=>x.id===payload.id);if(m){m.status=payload.action.includes(":cancel:")?"cancelled":"verified";m.final="Демонстрационное решение. Реального действия не было.";delete m.prompt}return{id:payload.id,status:m?.status}}
 if(endpoint==="answer"){const m=state.demoMissions.find(x=>x.id===payload.id);if(m){m.status="route";delete m.prompt}return{id:payload.id,status:m?.status}}
 if(endpoint==="refresh-stock")return{status:"demo"};
 const date=new Date().toISOString().slice(0,10),future=new Date(Date.now()+4*864e5).toISOString();
 const policy={metro:{name:"METRO",minimum_rub:10000,expected_delivery_days:1},aqualand:{name:"Акваленд",minimum_rub:10000,preferred_min_rub:11000,preferred_max_rub:12000},opttrade:{name:"Опттрейд",indicative_minimum_range_rub:[12000,13000]},qumi:{name:"Qummy",minimum_total_units:80,line_multiple:10,approximate_freezer_capacity_units:180},vodovoz:{name:"Водовоз"},foodcity:{name:"Фуд Сити"}};
 const data={home:{date,tasks:{pending:1,approved:3},waiting:state.demoMissions.filter(m=>waiting.has(m.status)),missions:state.demoMissions,sales:{complete:true,totals:{DishDiscountSumInt:"48650"}}},missions:{items:state.demoMissions},tasks:{items:[{id:1,summary:"Проверить запасы воды",status:"approved",assignee:"Администратор"},{id:2,summary:"Согласовать график на выходные",status:"pending"}]},staff:{shift:"Демо: смена с 14:00",employees:[{name:"Администратор",status:"active"},{name:"Бар",status:"active"}]},tournaments:{items:[{id:1,title:"HONOR & MORE!",status:"ACTIVE",started_at:future,rating_month:"2026-12-01"}]},stock:{stock_at:new Date().toISOString(),items:[{name:"Товар A",store_name:"Бар",unit:"шт.",estimated_quantity:"25",members:[{name:"Основная позиция",quantity:"48"},{name:"Дубль",quantity:"-23"}],reasons:[]},{name:"Товар B",store_name:"Бар",unit:"шт.",estimated_quantity:null,members:[{name:"Основная",quantity:"18"},{name:"Дубль",quantity:null}],reasons:["Неполный снимок"]}]},supply:{suppliers:policy,notice:"Демо: корзины ещё не подключены."},reports:{items:[{text:"JACK • Дневная сводка\nДемонстрационный отчёт. Реальные файлы не загружены.",sent_at:new Date().toISOString()}]},rating:{items:[{status:"verified",title:"Демонстрационная операция"}]},finance:{report:"Демо: отчёт по закрытому дню.\nВыручка: 48 650 ₽.\nЧистая прибыль не рассчитана."},jackside:{report:"Демо: агрегаты JackCoin."},health:{components:{agent:{phase:"worker",age_seconds:3}}},knowledge:{items:[{key:"Смена",value:"Демонстрационное правило"}]},stream:{status:"not_connected",notice:"OBS / RTMP ещё не подключены."}};
 return data[payload.section]||{};
}
navigate("home");
