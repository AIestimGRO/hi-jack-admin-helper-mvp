"""R2.2 stock-control policy; raw iiko datasets are never modified."""
import re

MODES = frozenset({"standard", "simplified", "excluded"})
LABELS = {"standard": "стандартный", "simplified": "упрощённый", "excluded": "исключённый"}
PERISHABLES = ("молоко", "сметана", "лимон", "лайм")


def norm(value):
    return " ".join(str(value or "").casefold().replace("ё","е").split())


# Conservative exact aliases; do not exclude every item containing "вода",
# "лимон", or "турнир" (e.g. bottled water, cocktails, tournament snacks).
DEFAULT_NAMES = {
    **{name:"simplified" for name in PERISHABLES},
    "вода фильтрованная":"excluded", "фильтрованная вода":"excluded",
    "вода фильтрованая":"excluded", "фильтрованая вода":"excluded",

}


def policy_maps(config=None):
    policy=(config or {}).get("stock_policy",{})
    if not isinstance(policy,dict):
        raise ValueError("Invalid stock policy")
    result={}
    for key in ("products","groups"):
        mapping=policy.get(key,{})
        if not isinstance(mapping,dict) or any(
            not isinstance(k,str) or not k or v not in MODES for k,v in mapping.items()
        ):
            raise ValueError("Invalid stock policy mapping")
        result[key]=mapping
    return result


def gaming_name(value):
    """Reuse the actual rating classifier; exact aliases only, no broad substrings."""
    from .jackclub.engine import classify
    name=norm(value)
    compact=re.sub(r"[\s_\-–—]+","",name)
    return bool(re.match(r"^чай\s+дил(?:ер(?:а|ов|ский)?)?(?:\b|[._-])",name) or classify(name)[0] or compact in {
        "entry","reentry","addon","freeentry","freereentry","freeaddon",
        "энтри","реэнтри","аддон","адон","фриэнтри","фриреэнтри","фриаддон","фриадон",
        "финишгейм","finishgame","ко","ko","баунтигрин","баунтиблю","баунтиред","баунтиголд"
    })

def catalog_config(products,config=None):
    """Resolve named gaming groups and descendants from the same catalog."""
    config=dict(config or {})
    groups={p.get("productId"):p for p in products if not p.get("isDeleted")}
    game_groups={k for k,p in groups.items() if k and norm(p.get("name")) in {
        "игровые позиции","игровые услуги","игровые товары","покерные позиции"}}
    descendants=set(game_groups)
    for _ in range(len(groups)):
        more={k for k,p in groups.items() if k and p.get("parentGroupId") in descendants}
        if more<=descendants:break
        descendants.update(more)
    config["gaming_catalog_ids"]=descendants
    return config

def mode(product, config=None):
    maps=policy_maps(config)
    if gaming_name(product.get("name")) or product.get("productId") in (config or {}).get("gaming_catalog_ids",()):
        return "excluded"
    # Owner policy: actual milk SKU names may include fat percentage or packaging.
    # Do not silently include them in automated negative/minimum stock tasks.
    if re.fullmatch(r"молоко(?:\s+(?:\d+(?:[,.]\d+)?\s*%|\d+(?:[,.]\d+)?\s*(?:л|мл|кг|г)|пастеризованное|ультрапастеризованное|стерилизованное))*",norm(product.get("name"))):
        return "simplified"
    return maps["products"].get(product.get("productId"),
        maps["groups"].get(product.get("parentGroupId"),
        DEFAULT_NAMES.get(norm(product.get("name")),"standard")))

def controlled(product,config=None):
    return bool(product and not product.get("isDeleted") and product.get("type")!="OUTER" and mode(product,config)=="standard")


def counts(products,config=None):
    result={k:0 for k in MODES}
    for p in products:
        if not p.get("isDeleted"):
            result[mode(p,config)]+=1
    return result


def observation_labels(products,config=None):
    """Same last-approved observation for all stock reports. Historical
    physical counts are explicitly distinguished from accounting balances."""
    import json
    from datetime import datetime
    from .iiko import MSK
    config=config or {}
    index={p["productId"]:p for p in products if not p.get("isDeleted")}
    pairs=config.get("approved_pairs",{})
    labels={}
    for r in config.get("physical_counts",[]):
        pid,sid=r["product_id"],r["store_id"]
        p=index.get(pid)
        if not controlled(p,config) or p.get("amountUnitId")!=r["unit_id"]:continue
        stamp=datetime.fromisoformat(r["observed_at"]).astimezone(MSK)
        label=f"последний утверждённый пересчёт {p.get('name',pid)}: {r['actual']} на {stamp:%d.%m %H:%M} МСК (время сообщения; не текущий остаток)"
        labels[sid,pid]=label
        for alias in json.loads(r["alias_ids"]):
            q=index.get(alias)
            if pairs.get(alias)==pid and controlled(q,config) and q.get("amountUnitId")==r["unit_id"]:
                labels[sid,alias]=label
    return labels
