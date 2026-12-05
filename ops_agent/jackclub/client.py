"""Read-only contract for a future, independently authenticated Mini App API.
Disabled unless explicitly instantiated. Not compatible with legacy Django SECRET_KEY.
"""
import json,ssl,re
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler,HTTPSHandler
from urllib.parse import urlsplit,urlencode
from urllib.error import HTTPError,URLError

class ApiError(RuntimeError): pass
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

class MiniAppClient:
    def __init__(self,base,token,allowed_host):
        u=urlsplit(base)
        if u.scheme!='https' or u.hostname!=allowed_host or u.username or u.password or u.query or u.fragment or u.path.rstrip('/')!='/api/ops/v1' or u.port not in (None,443): raise ValueError('pinned HTTPS API required')
        if not isinstance(token,str) or len(token)<32 or not token.isascii() or any(c.isspace() for c in token): raise ValueError('independent service token required')
        self.base=base.rstrip('/');self.token=token
        self.opener=build_opener(ProxyHandler({}),NoRedirect(),HTTPSHandler(context=ssl.create_default_context()))
    def get(self,path,params=None):
        from ..resilience import guarded
        service="miniapp_olap" if path.endswith("/olap/") else "miniapp_read"
        return guarded(service,lambda:self._get(path,params),blocked=lambda:ApiError("circuit open"))
    def _get(self,path,params=None):
        if not re.fullmatch(r'/(?:capabilities|users(?:/[1-9]\d*(?:/history)?)?|tournaments(?:/[1-9]\d*(?:/participants|/olap|/rating/configuration)?)?|reward-templates|ratings)/',path): raise ValueError('endpoint not allowlisted')
        url=self.base+path+('?' + urlencode(params) if params else '')
        try:
            with self.opener.open(Request(url,headers={'Authorization':'Bearer '+self.token,'Accept':'application/json'}),timeout=15) as response:
                raw=response.read(4*1024*1024+1)
            if len(raw)>4*1024*1024: raise ApiError('response limit exceeded')
            value=json.loads(raw)
        except HTTPError as e: raise ApiError(f'HTTP {e.code}') from None
        except (URLError,OSError,ValueError) as e: raise ApiError('invalid API response or connection') from None
        if not isinstance(value,dict) or value.get('schema_version')!=1: raise ApiError('schema mismatch')
        return value
    def pages(self,path,limit=200):
        if type(limit) is not int or not 1<=limit<=500: raise ValueError('invalid page size')
        after=0
        for _ in range(500):
            page=self.get(path,{'limit':limit,'after_id':after});items=page.get('items');more=page.get('has_more')
            if not isinstance(items,list) or len(items)>limit or type(more) is not bool: raise ApiError('invalid page')
            for row in items:
                if not isinstance(row,dict) or type(row.get('id')) is not int or row['id']<=after: raise ApiError('non-monotonic source ids')
                after=row['id'];yield row
            if page.get('next_cursor') != (after if items else None): raise ApiError('invalid cursor')
            if not more: return
            if not items: raise ApiError('empty continuation')
        raise ApiError('page limit exceeded')
