"""Deterministic sample feeds for three very different (fictional) merchants.

Writes sample_data/*.csv|json and manifest.json (ground truth used by the tests and the demo).
Run:  python scripts/generate_sample_feeds.py [--out sample_data] [--products 240]

Scenario timeline for the 'freshmart' merchant:
  v1 (with injected bad rows) -> v2 (price/stock/name changes, new + removed products)
  -> incremental (price changes + discontinued flags) -> bad feeds -> ID churn
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import random
from pathlib import Path

CATEGORIES = {
    "Beverages": ["Cola", "Orange Juice", "Green Tea", "Sparkling Water", "Cold Coffee"],
    "Snacks": ["Salted Chips", "Choco Cookies", "Roasted Peanuts", "Granola Bar"],
    "Dairy": ["Full Cream Milk", "Greek Yogurt", "Paneer", "Salted Butter"],
    "Staples": ["Basmati Rice", "Whole Wheat Flour", "Toor Dal", "Sunflower Oil"],
    "Personal Care": ["Herbal Shampoo", "Aloe Soap", "Toothpaste", "Hand Wash"],
}
SHORT = {"Beverages": "bev", "Snacks": "snk", "Dairy": "dai", "Staples": "stp", "Personal Care": "pc"}
BRANDS = ["Aurora", "Greenleaf", "Farmfresh", "Nova", "Sunrise", "Crispo", "Himalaya Pure", "Daily Basket"]
SIZES = ["200 ml", "500 ml", "1 l", "100 g", "250 g", "500 g", "1 kg", "6 pcs"]
STORES = ["BLR-001", "BLR-002", "HYD-001"]


def ean13(body12: str) -> str:
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(body12))
    return body12 + str((10 - total % 10) % 10)


def break_ean(ean: str) -> str:
    return ean[:-1] + str((int(ean[-1]) + 1) % 10)


# --------------------------------------------------------------------------- freshmart
FM_HEADER = ["store_code", "sku", "product_name", "brand", "ean", "pack_size", "dept", "mrp", "stock_qty", "image", "discontinued"]


def make_freshmart_state(rng: random.Random, n: int) -> dict:
    products = {}
    for i in range(n):
        cat = rng.choice(list(CATEGORIES))
        brand = rng.choice(BRANDS)
        products[f"SKU-{100000 + i}"] = {
            "name": f"{brand} {rng.choice(CATEGORIES[cat])}", "brand": brand,
            "ean": ean13("890" + f"{i + 1000:09d}"), "size": rng.choice(SIZES), "cat": cat,
            "base": rng.randint(1500, 90000) // 5 * 5,
        }
    state = {}
    for sku, p in products.items():
        for store in STORES:
            if rng.random() < 0.85:
                jitter = rng.uniform(0.95, 1.05)
                state[(store, sku)] = {**p, "price": int(p["base"] * jitter) // 5 * 5,
                                       "qty": rng.choice([0, 0, 3, 12, 40, 120])}
    return state


def render_price(minor: int, rng: random.Random) -> str:
    major = minor / 100
    return rng.choice([f"{major:.2f}", f"₹ {major:,.2f}", f"Rs. {major:.2f}", f"{major:.1f}"]) if minor % 10 == 0 else \
        rng.choice([f"{major:.2f}", f"₹ {major:,.2f}", f"Rs. {major:.2f}"])


def render_fm_row(key, v, rng: random.Random, discontinued: bool = False) -> list:
    store, sku = key
    name = v["name"]
    name = rng.choice([name, name, name.upper(), name.lower(), f"  {name}  ", name.replace(" ", "  ")])
    size = rng.choice([v["size"], v["size"].upper(), v["size"].replace(" ", "")])
    dept = rng.choice([v["cat"], v["cat"].upper(), v["cat"].lower(), SHORT[v["cat"]]])
    return [store, sku, name, v["brand"], v["ean"], size, dept, render_price(v["price"], rng), str(v["qty"]),
            f"https://cdn.freshmart.example/img/{sku}.jpg", "Y" if discontinued else ""]


def write_csv(path: Path, header: list, rows: list, delimiter=",", encoding="utf-8"):
    with open(path, "w", newline="", encoding=encoding) as fh:
        w = csv.writer(fh, delimiter=delimiter)
        w.writerow(header)
        w.writerows(rows)


def generate(out: Path, n_products: int = 240, seed: int = 7) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    manifest: dict = {"seed": seed}

    # ---- freshmart v1: clean rows + 6 bad rows + 1 harmless exact duplicate
    v1 = make_freshmart_state(rng, n_products)
    keys = list(v1)
    rows = [render_fm_row(k, v, rng) for k, v in v1.items()]
    bad = []
    k = keys[10]; r = render_fm_row(k, v1[k], rng); r[2] = ""; bad.append(("missing_name", r))
    k = keys[40]; r = render_fm_row(k, v1[k], rng); r[7] = "-45.00"; bad.append(("negative_price", r))
    k = keys[70]; r = render_fm_row(k, v1[k], rng); r[7] = "N/A"; bad.append(("non_numeric_price", r))
    k = keys[100]; r = render_fm_row(k, v1[k], rng); r[4] = break_ean(r[4]); bad.append(("bad_ean_checksum", r))
    k = keys[130]; r = render_fm_row(k, v1[k], rng)[:6]; bad.append(("malformed_short_row", r))
    k = keys[160]; r = render_fm_row(k, v1[k], rng); r[7] = "9999.00"; bad.append(("duplicate_key_conflict", r))
    for pos, (_, r) in zip([15, 55, 95, 135, 175, len(rows) - 5], bad):
        rows.insert(pos, r)
    dup_src = rows[200][:]  # exact duplicate of an existing good row (not a bad row)
    rows.insert(210, dup_src)
    # make sure the conflicting duplicate really comes *after* its original
    conflict_row = [r for n, r in bad if n == "duplicate_key_conflict"][0]
    rows.remove(conflict_row)
    rows.append(conflict_row)
    write_csv(out / "freshmart_full_v1.csv", FM_HEADER, rows)
    manifest["freshmart_v1"] = {
        "clean_unique_rows": len(v1), "injected_bad_rows": [n for n, _ in bad],
        "bad_rows": len(bad), "exact_duplicates": 1, "rows_total": len(v1) + len(bad) + 1,
        "stores": STORES,
    }

    # ---- freshmart v2: modifications relative to the clean v1 state
    v2 = copy.deepcopy(v1)
    skus = sorted({s for _, s in v2})
    removed = set(rng.sample(skus, max(3, len(skus) // 20)))
    for key in [k for k in v2 if k[1] in removed]:
        del v2[key]
    price_changed = rng.sample(list(v2), len(v2) // 10)
    for key in price_changed:
        v2[key]["price"] = max(5, int(v2[key]["price"] * rng.uniform(0.85, 1.15)) // 5 * 5)
    qty_flipped = rng.sample(list(v2), len(v2) // 20)
    for key in qty_flipped:
        v2[key]["qty"] = 0 if v2[key]["qty"] else 25
    renamed_skus = set(rng.sample(sorted({s for _, s in v2}), 3))
    for key in v2:
        if key[1] in renamed_skus:
            v2[key]["name"] = v2[key]["name"] + " Value Pack"
    new_skus = []
    for j in range(8):
        sku = f"SKU-{900000 + j}"
        new_skus.append(sku)
        cat = rng.choice(list(CATEGORIES)); brand = rng.choice(BRANDS)
        base = rng.randint(1500, 90000) // 5 * 5
        for store in STORES[:2]:
            v2[(store, sku)] = {"name": f"{brand} {rng.choice(CATEGORIES[cat])} Deluxe", "brand": brand,
                                "ean": ean13("890" + f"{j + 500000:09d}"), "size": rng.choice(SIZES), "cat": cat,
                                "base": base, "price": base, "qty": 30}
    write_csv(out / "freshmart_full_v2.csv", FM_HEADER, [render_fm_row(k, v, rng) for k, v in v2.items()])
    manifest["freshmart_v2"] = {"rows": len(v2), "removed_products": len(removed), "new_products": len(new_skus),
                                "renamed_products": len(renamed_skus)}

    # ---- incremental: 6 price changes + 4 discontinued flags
    live = copy.deepcopy(v2)
    inc_keys = rng.sample(list(live), 10)
    inc_rows, disc = [], 0
    for idx, key in enumerate(inc_keys):
        if idx < 6:
            live[key]["price"] = max(5, int(live[key]["price"] * 1.08) // 5 * 5)
            inc_rows.append(render_fm_row(key, live[key], rng))
        else:
            inc_rows.append(render_fm_row(key, live[key], rng, discontinued=True))
            del live[key]
            disc += 1
    write_csv(out / "freshmart_incremental.csv", FM_HEADER, inc_rows)
    manifest["freshmart_incremental"] = {"rows": len(inc_rows), "price_changes": 6, "discontinued": disc}

    # ---- bad feeds, all derived from the live state (what the platform currently serves)
    zero = [render_fm_row(k, {**v, "price": 0}, rng) for k, v in live.items()]
    write_csv(out / "freshmart_bad_zero_prices.csv", FM_HEADER, zero)
    only_one = [render_fm_row(k, v, rng) for k, v in list(live.items()) if k[0] == "BLR-001"][:40]
    write_csv(out / "freshmart_bad_truncated.csv", FM_HEADER, only_one)
    drift_header = ["price" if h == "mrp" else h for h in FM_HEADER]
    write_csv(out / "freshmart_bad_schema_drift.csv", drift_header, [render_fm_row(k, v, rng) for k, v in live.items()])
    write_csv(out / "freshmart_bad_empty.csv", FM_HEADER, [])

    # ---- ID churn: same catalog, every SKU renamed
    churn_rows = []
    for k, v in live.items():
        r = render_fm_row(k, v, rng)
        r[1] = "FM-" + r[1].split("-")[1]
        churn_rows.append(r)
    write_csv(out / "freshmart_idchurn_full.csv", FM_HEADER, churn_rows)
    manifest["freshmart_live_items_after_incremental"] = len(live)

    # ---- medico: nested JSON, paise, enum stock
    med_products = ["Paracetamol 500 mg", "Ibuprofen 400 mg", "Cetirizine 10 mg", "Vitamin C 500 mg", "ORS Sachet",
                    "Antacid Gel", "Cough Syrup", "Hand Sanitizer 100 ml", "Multivitamin", "Zinc 50 mg"]
    packs = ["10 tablets", "15 tablets", "100 ml", "200 ml", "1 sachet"]
    cats = ["Pain Relief", "Allergy", "Vitamins", "Digestive", "Hygiene"]
    makers = ["Cura Labs", "Vita Health", "MediTrust", "Healwell"]
    recs = []
    for i in range(60):
        base = rng.randint(2000, 45000) // 5 * 5
        for store in ("MED-DEL-01", "MED-MUM-02"):
            recs.append({
                "store": {"id": store, "name": f"Medico {store}"}, "sku": f"M-{i:04d}",
                "title": f"{med_products[i % len(med_products)]} ({i})", "manufacturer": rng.choice(makers),
                "gtin": ean13("890" + f"{i + 7000:09d}"), "pack": rng.choice(packs),
                "category": {"name": rng.choice(cats)},
                "pricing": {"amount_paise": base + (store == "MED-MUM-02") * 100, "currency": "INR"},
                "stock": rng.choice(["IN_STOCK", "IN_STOCK", "OUT_OF_STOCK"]), "rx_required": rng.random() < 0.3,
            })
    bad_med = [copy.deepcopy(recs[3]), copy.deepcopy(recs[8]), copy.deepcopy(recs[13])]
    bad_med[0]["stock"] = "MAYBE"; bad_med[0]["sku"] = "M-BAD1"
    bad_med[1]["title"] = ""; bad_med[1]["sku"] = "M-BAD2"
    bad_med[2]["gtin"] = break_ean(bad_med[2]["gtin"]); bad_med[2]["sku"] = "M-BAD3"
    with open(out / "medico_full_v1.json", "w", encoding="utf-8") as fh:
        json.dump({"generated_at": "2026-12-01T06:00:00Z", "products": recs + bad_med}, fh, indent=1)
    manifest["medico_v1"] = {"clean_rows": len(recs), "bad_rows": 3, "rows_total": len(recs) + 3}

    # ---- mercato: semicolon CSV, latin-1, German headers, European decimals
    german = ["Käse", "Würstchen", "Müsli", "Brötchen", "Joghurt", "Schokolade", "Äpfel", "Rübenzucker"]
    mrows = []
    for i in range(80):
        price = rng.randint(99, 24999)
        eu = f"{price // 100:,}".replace(",", ".") + "," + f"{price % 100:02d}"
        mrows.append([f"A-{i:05d}", f"{rng.choice(german)} {i}", rng.choice(["Bergland", "Nordmark", "Sonnental"]),
                      ean13("400" + f"{i + 100:09d}"), eu, rng.choice(["ja", "ja", "nein"]),
                      rng.choice(["Molkerei", "Backwaren", "Süßwaren", "Obst"])])
    write_csv(out / "mercato_full_v1.csv", ["Artikelnr", "Bezeichnung", "Marke", "Barcode", "Preis", "Verfuegbar", "Kategorie"],
              mrows, delimiter=";", encoding="latin-1")
    manifest["mercato_v1"] = {"rows_total": len(mrows), "bad_rows": 0}

    with open(out / "manifest.json", "w") as fh:
        json.dump(manifest, fh, indent=2)
    return manifest


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="sample_data")
    ap.add_argument("--products", type=int, default=240)
    args = ap.parse_args()
    m = generate(Path(args.out), args.products)
    print(json.dumps(m, indent=2))
