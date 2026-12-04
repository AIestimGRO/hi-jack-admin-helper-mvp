"""Explicit inventory wording resolves to a reviewed canonical SKU only."""
import pytest
from ops_agent.inventory_ledger import bind_rows


def inputs():
    products=[
        {"productId":"main","name":"Лефле блонд","amountUnitId":"unit","type":"GOODS"},
        {"productId":"duplicate","name":"leffe","amountUnitId":"unit","type":"GOODS"},
    ]
    catalog={"products":products,"stores":[{"id":"bar","name":"Бар"}]}
    stock={"stock":[{"organizationId":"org","storeId":"bar","productId":"main","quantity":19},
                    {"organizationId":"org","storeId":"bar","productId":"duplicate","quantity":0}]}
    cfg={"approved_pairs":{"duplicate":"main"}}
    return catalog,stock,cfg


def bind(name, catalog, stock, cfg):
    return bind_rows([{"name":name,"actual":"19","system":"19","sold":"0"}],
                     catalog,stock,"org",cfg,
                     "2026-12-04T11:00:00+00:00","2026-12-04T11:10:00+00:00")[0]


def test_approved_wording_keeps_source_and_canonical_identity():
    catalog,stock,cfg=inputs()
    with pytest.raises(ValueError):
        bind("Леффе блонд",catalog,stock,cfg)
    cfg["inventory_name_aliases"]={"леффе блонд":"main"}
    result=bind("ЛЕФФЕ блонд",catalog,stock,cfg)
    assert result["name"]=="ЛЕФФЕ блонд"
    assert result["product_id"]=="main"
    assert result["confirmed_alias_ids"]==["duplicate"]
    assert result["identity"]=="approved_name"
    assert result["difference"]=="0"


@pytest.mark.parametrize("target",["missing","duplicate"])
def test_mapping_rejects_missing_or_parallel_target(target):
    catalog,stock,cfg=inputs()
    cfg["inventory_name_aliases"]={"леффе блонд":target}
    with pytest.raises(ValueError):
        bind("леффе блонд",catalog,stock,cfg)


def test_mapping_never_overrides_another_exact_catalog_name():
    catalog,stock,cfg=inputs()
    catalog["products"].append({"productId":"other","name":"Леффе блонд","amountUnitId":"unit","type":"GOODS"})
    cfg["inventory_name_aliases"]={"леффе блонд":"main"}
    with pytest.raises(ValueError):
        bind("леффе блонд",catalog,stock,cfg)
