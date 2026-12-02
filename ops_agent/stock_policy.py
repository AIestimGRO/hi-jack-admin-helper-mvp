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


def mode(product, config=None):
    maps=policy_maps(config)
    return maps["products"].get(product.get("productId"),
        maps["groups"].get(product.get("parentGroupId"),
        DEFAULT_NAMES.get(norm(product.get("name")),"standard")))


def counts(products,config=None):
    result={k:0 for k in MODES}
    for p in products:
        if not p.get("isDeleted"):
            result[mode(p,config)]+=1
    return result
