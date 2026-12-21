"""Read the pinned Mini App API and optionally exercise isolated staging writes."""
import json,os,re
from datetime import datetime
from decimal import Decimal
from urllib.request import Request
from urllib.error import HTTPError,URLError
from .client import MiniAppClient,ApiError
from .engine import Event,MSK,card,digest

class StageClient(MiniAppClient):
    def __init__(self,base,token,allowed_host):
        if os.getenv("HJOPS_JACKCLUB_STAGE_WRITE_ENABLED")!="true": raise ValueError("staging writes disabled")
        super().__init__(base,token,allowed_host)
    endpoint = r"/stage/(?:schedule/(?:preview|publish)|tournaments/[1-9]\d*/rating/(?:preview|apply))/"
    def post(self,path,payload):
        from ..resilience import guarded
        service="miniapp_preview" if path.endswith("/preview/") else "miniapp_write"
        return guarded(service,lambda:self._post(path,payload),blocked=lambda:ApiError("circuit open"))
    def _post(self,path,payload):
        if not re.fullmatch(self.endpoint,path):
            raise ValueError("stage endpoint not allowed")
        raw=json.dumps(payload,ensure_ascii=False,allow_nan=False).encode()
        if len(raw)>2*1024*1024: raise ValueError("request too large")
        try:
            request=Request(self.base+path,data=raw,headers={"Authorization":"Bearer "+self.token,"Content-Type":"application/json","Accept":"application/json"},method="POST")
            with self.opener.open(request,timeout=25) as response:
                data=response.read(4*1024*1024+1)
            if len(data)>4*1024*1024: raise ApiError("oversized response")
            result=json.loads(data)
        except HTTPError as exc: raise ApiError("HTTP "+str(exc.code)) from None
        except (URLError,OSError,ValueError) as exc: raise ApiError("stage API unavailable") from None
        if not isinstance(result,dict) or result.get("schema_version")!=1: raise ApiError("schema mismatch")
        return result

class RatingClient(StageClient):
    endpoint=r"/tournaments/[1-9]\d*/rating/(?:preview|apply)/"
    def __init__(self,base,token,allowed_host):
        if os.getenv("HJOPS_JACKCLUB_RATING_WRITE_ENABLED")!="true": raise ValueError("production rating writes disabled")
        MiniAppClient.__init__(self,base,token,allowed_host)

def rating_writer():
    if os.getenv("HJOPS_JACKCLUB_RATING_WRITE_ENABLED")!="true": return None
    token=os.environ["HJOPS_JACKCLUB_RATING_WRITE_TOKEN"]
    if token in (os.environ["HJOPS_JACKCLUB_READ_TOKEN"],os.getenv("HJOPS_JACKCLUB_STAGE_WRITE_TOKEN","")):
        raise ValueError("separate rating credential required")
    if os.getenv("HJOPS_JACKCLUB_STAGE_WRITE_ENABLED")=="true": raise ValueError("production and staging mutually exclusive")
    return RatingClient(os.environ["HJOPS_JACKCLUB_API_URL"],token,os.environ["HJOPS_JACKCLUB_API_HOST"])

def clients():
    base=os.environ["HJOPS_JACKCLUB_API_URL"];host=os.environ["HJOPS_JACKCLUB_API_HOST"]
    token=os.environ["HJOPS_JACKCLUB_READ_TOKEN"]
    read=MiniAppClient(base,token,host)
    stage=None
    if os.getenv("HJOPS_JACKCLUB_STAGE_WRITE_ENABLED")=="true":
        st=os.environ["HJOPS_JACKCLUB_STAGE_WRITE_TOKEN"]
        if st==token: raise ValueError("separate credentials required")
        # A staging agent must point both readers and writers to the SAME isolated Mini App.
        if os.environ.get("HJOPS_JACKCLUB_STAGE_HOST")!=host: raise ValueError("explicit matching stage host required")
        stage=StageClient(base,st,host)
    return read,stage

def history(client):
    rows=list(client.pages("/tournaments/"))
    for row in rows:
        t=datetime.fromisoformat(row["started_at"])
        if t.tzinfo is None: raise ApiError("naive tournament date")
        row["started_at"]=t.astimezone(MSK)
    return rows

def roster(client):
    rows=list(client.pages("/users/"))
    cards=[card(x.get("phone")) for x in rows if x.get("is_active") is True]
    cards=[c for c in cards if c is not None]
    if len(set(cards))!=len(cards): raise ApiError("duplicate normalized player identity")
    return sorted(cards)

def source(client,tid,start,end,*,include_order_number=False):
    params={"start":start.isoformat(),"end":end.isoformat()}
    if include_order_number:
        params["include_order_number"]="1"
    report=client.get(f"/tournaments/{int(tid)}/olap/",params)
    if report.get("tournament_id")!=int(tid) or datetime.fromisoformat(report["start"])!=start or datetime.fromisoformat(report["end"])!=end:
        raise ApiError("wrong source tournament or interval")
    rows=report.get("items")
    if not isinstance(rows,list) or len(rows)>25000: raise ApiError("invalid OLAP rows")
    events=[]
    for row in rows:
        if not isinstance(row,dict) or not row.get("source_id") or not row.get("order"): raise ApiError("missing stable source id")
        t=datetime.fromisoformat(row["time"])
        # Legacy Mini App interprets iiko service print time as Moscow local time.
        if t.tzinfo is None: t=t.replace(tzinfo=MSK)
        events.append(Event(str(row["order"]),str(row["dish"]),t,Decimal(str(row["quantity"])),str(row.get("card") or ""),str(row.get("name") or ""),str(row.get("comment") or ""),str(row["source_id"])))
    return report,sorted(events,key=lambda e:e.source_id)


class ScheduleClient(StageClient):
    """Dedicated, disabled-by-default production schedule contract."""
    endpoint=r"/schedule/(?:preview|publish|status|manage/(?:preview|apply))/"
    def __init__(self,base,token,allowed_host):
        if os.getenv("HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED")!="true": raise ValueError("production schedule disabled")
        MiniAppClient.__init__(self,base,token,allowed_host)
    def post(self,path,payload):
        from ..resilience import guarded
        service="miniapp_schedule_write" if path.endswith(("/publish/","/apply/")) else "miniapp_schedule_read"
        return guarded(service,lambda:self._post(path,payload),blocked=lambda:ApiError("circuit open"))

def schedule_writer():
    if os.getenv("HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED")!="true": return None
    if os.getenv("HJOPS_JACKCLUB_STAGE_WRITE_ENABLED")=="true": raise ValueError("production and staging mutually exclusive")
    token=os.environ["HJOPS_JACKCLUB_SCHEDULE_WRITE_TOKEN"]
    if token in (os.environ["HJOPS_JACKCLUB_READ_TOKEN"],os.getenv("HJOPS_JACKCLUB_STAGE_WRITE_TOKEN",""),os.getenv("HJOPS_JACKCLUB_RATING_WRITE_TOKEN","")):
        raise ValueError("separate schedule credential required")
    return ScheduleClient(os.environ["HJOPS_JACKCLUB_API_URL"],token,os.environ["HJOPS_JACKCLUB_API_HOST"])
