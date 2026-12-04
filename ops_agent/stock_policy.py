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
    "entry":"excluded", "re-entry":"excluded", "reentry":"excluded",
    "add-on":"excluded", "addon":"excluded", "free entry":"excluded",
    "free re-entry":"excluded", "free reentry":"excluded",
    "free add-on":"excluded", "free addon":"excluded",
    "энтри":"excluded", "реэнтри":"excluded", "аддон":"excluded",
    "фриэнтри":"excluded", "фриреэнтри":"excluded", "фриаддон":"excluded",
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
    return bool(classify(name)[0] or compact in {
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
