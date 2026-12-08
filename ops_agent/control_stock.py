"""Owner stock presentation only. Does not change consolidation or purchasing."""
from .iiko_discrepancies import _products

GROUPS = {
    "16aacd85-db1c-40f9-a8af-2135d9efc35e": "beer",
    "87979c75-9969-45de-abc8-c2c19d2945ab": "drinks",
    "96a627f8-9a09-43ad-8a08-1dc5eee3f0fe": "tea",
    "024831f1-d164-4c37-af34-ee9b06c4d6fe": "snacks",
    "f9500172-2127-4c7b-b657-54e7b0727eba": "snacks",
    "0eb01d7d-2eec-4e2b-b231-d33f4e93404f": "food",
    "91f5e2fc-ec0c-4467-8757-b262f1451de1": "food",
    "d264d8d0-d1f3-4da6-a359-a061be06e9d0": "food",
    "8469da13-b7c4-4665-8f2a-003148eef510": "desserts",
}
INVENTORY = frozenset({
    "171172a5-c076-4339-bf51-db45dfeeb62e",
    "307aedfe-3ecc-43d7-9134-0316b802c93f",
    "40394498-f2a9-4508-9560-1e9d09c051a3",
    "44e06718-ab12-492c-8c63-8ce53bbb7499",
    "65c2de69-c60d-4431-bb8b-89a2e4a33e16",
    "7198af9e-5692-4c99-b803-df4cb6e5336d",
    "77f254ec-47f1-421d-859a-e28a6f6f9d83",
    "8e27c722-a17a-41dd-92fb-2192fd97da4b",
    "91a00af6-fc1c-4985-97f1-864bf1187c40",
    "93a438e6-f20f-4d00-bfa5-ea3733db9e4c",
    "a2691714-9603-4af0-a051-b9dbd9435400",
    "a57dea78-b04b-4e6a-9357-921aa43c58bb",
    "d4cb3c6f-9fb4-4c7e-bb80-4f24ae75ad59",
    "f1043d08-926c-4774-919a-c61574b121e3",
    "f4e2e1b7-a8b3-4dc6-8a23-f239213e8197",
    "f51f2bc3-5893-48c3-a1ed-4336038c5816",
})
def organize_stock(rows, catalog):
    """Use reviewed stable group IDs, not arbitrary name matching.
    Unknown groups remain explicitly reviewable rather than disappearing.
    """
    products = _products(catalog.get("products", []))
    visible = []
    hidden = {"inventory": 0}
    for row in rows:
        p = products.get(row["product_id"], {})
        group = p.get("parentGroupId")
        if group in INVENTORY:
            hidden["inventory"] += 1
            continue
        category = GROUPS.get(group, "review")
        name = p.get("name", row.get("name", "")).casefold()
        # Le Jardin juices are in the beer parent group in iiko.
        if category == "beer" and (name.startswith("ле жарден") or name.startswith("клаустхайлер")):
            category = "drinks"
        if category == "drinks" and name.startswith(("тбау", "боржоми", "рычал")):
            category = "water"
        visible.append({**row, "category": category})
    return visible, hidden
