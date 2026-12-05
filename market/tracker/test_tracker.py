"""Offline tests for the tracker: matching rules + reconcile logic. No network.

    python3 -m pytest tracker/test_tracker.py -q     (or: python3 tracker/test_tracker.py)
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tracker import config, db, deals, engine  # noqa: E402
from tracker.matching import Rule, build_rule, normalize, parse_track_list  # noqa: E402


def rule_for(name: str, category: str) -> Rule:
    spec = build_rule(name, category)
    spec["category"] = category
    return Rule.from_item(spec)


def accepts(rule: Rule, title: str, price: float = 2000.0) -> bool:
    return rule.check(title, price)[0]


# ------------------------------------------------------------------ matching

def test_normalize_splits_letters_and_digits():
    assert normalize("RTX4060Ti") == " rtx 4060 ti "
    assert normalize("Core i5-12400F") == " core i 5 12400 f "
    assert normalize("Zotac &#8211; RTX") == " zotac rtx "
    assert normalize("16GB (2×8GB)") == " 16 gb 2 x 8 gb "


def test_gpu_variants_are_separate_models():
    r4060 = rule_for("GeForce RTX 4060", "gpu")
    assert accepts(r4060, "Palit Dual RTX 4060 8GB GDDR6 Graphics Card")
    assert not accepts(r4060, "MSI GeForce RTX 4060 Ti VENTUS 2X")
    assert not accepts(r4060, "GAME SEKRET Gaming PC – Core i7 | RTX 4060Ti 8GB")
    assert not accepts(r4060, "Lenovo LOQ 15IRX9 Laptop, RTX 4060 8GB")
    assert not accepts(r4060, "BLUMENIT NEXUS Gaming PC | i5-12400F | RTX 4060 | 16GB DDR4")
    assert not accepts(r4060, "RTX 4060 backplate", price=2000)
    assert not accepts(r4060, "Palit RTX 4060 8GB", price=90)  # below the GPU floor

    xt = rule_for("Radeon RX 7900 XT", "gpu")
    xtx = rule_for("Radeon RX 7900 XTX", "gpu")
    assert accepts(xt, "Sapphire PULSE Radeon RX 7900 XT 20GB")
    assert not accepts(xt, "Sapphire NITRO+ Radeon RX 7900 XTX 24GB")
    assert accepts(xtx, "Sapphire NITRO+ Radeon RX 7900XTX 24GB")
    assert not accepts(rule_for("Radeon RX 9070", "gpu"), "ASUS Prime RX 9070 XT OC")
    assert accepts(rule_for("Intel Arc B580", "gpu"), "Intel Arc B580 Limited Edition 12GB")


def test_cpu_suffixes():
    k = rule_for("Core i5-13600K", "cpu")
    assert accepts(k, "Intel Core i5-13600K Desktop Processor", 900)
    assert not accepts(k, "Intel Core i5-13600KF Desktop Processor", 900)
    r5600 = rule_for("Ryzen 5 5600", "cpu")
    assert accepts(r5600, "AMD Ryzen™ 5 5600 6-Core Processor", 400)
    assert not accepts(r5600, "AMD Ryzen 5 5600X", 400)
    assert not accepts(r5600, "AMD Ryzen 5 5600G with Radeon Graphics", 400)
    r5800 = rule_for("Ryzen 7 5800", "cpu")
    assert accepts(r5800, "AMD Ryzen 7 5800X 8-Core", 700)
    assert not accepts(r5800, "AMD Ryzen 7 5800X3D", 700)


def test_ram_kits_and_sodimm():
    kit = rule_for("16GB DDR4 (2×8GB)", "ram")
    single = rule_for("16GB DDR4 (1×16GB)", "ram")
    so = rule_for("16GB DDR4 SO-DIMM", "ram")
    assert accepts(kit, "Corsair Vengeance LPX 16GB (2 x 8GB) DDR4 3200", 300)
    assert accepts(kit, "Kingston FURY 16GB (8GB x2) DDR4", 300)
    assert not accepts(kit, "Corsair Vengeance LPX 16GB DDR4 3200", 300)
    assert accepts(single, "Corsair Vengeance LPX 16GB DDR4 3200", 300)
    assert not accepts(single, "Corsair Vengeance 32GB (2x16GB) DDR4", 300)
    assert not accepts(single, "Kingston 16GB DDR4 SODIMM 3200", 300)
    assert accepts(so, "Kingston 16GB DDR4 SO-DIMM 3200 Laptop Memory", 300)
    assert not accepts(so, "Kingston 16GB DDR5 SO-DIMM", 300)
    assert not accepts(rule_for("8GB DDR4 (1×8GB)", "ram"), "RTX 4060 8GB GDDR6", 300)


def test_motherboard_e_variants():
    b650 = rule_for("B650", "motherboard")
    assert accepts(b650, "MSI MAG B650 TOMAHAWK WIFI", 800)
    assert accepts(b650, "ASUS TUF GAMING B650M-PLUS", 800)
    assert not accepts(b650, "ASUS ROG STRIX B650E-F GAMING WIFI", 800)
    assert accepts(rule_for("B650E", "motherboard"), "ASUS ROG STRIX B650E-F GAMING WIFI", 800)


def test_parse_track_list():
    text = "Graphics Cards — 2\n#\tModel\n1\tGeForce RTX 4060\n2\tRadeon RX 7600\n🧠 RAM — 1\n1\t16GB DDR4 (2×8GB)\n"
    items = parse_track_list(text)
    assert [(i["name"], i["category"]) for i in items] == [
        ("GeForce RTX 4060", "gpu"), ("Radeon RX 7600", "gpu"), ("16GB DDR4 (2×8GB)", "ram")]
    real = Path(__file__).resolve().parent.parent / "TRACK_IT.txt"
    if real.exists():
        assert len(parse_track_list(real.read_text(encoding="utf-8"))) == 79


def test_url_key():
    assert engine.url_key("https://www.shop.ae/p/rtx-4060/?utm_source=x") == "shop.ae/p/rtx-4060"
    assert engine.url_key("https://shop.ae/index.php?route=product&product_id=5") == \
        "shop.ae/index.php?product_id=5&route=product"


# ------------------------------------------------------------------ reconcile

def _fresh_db():
    tmp = tempfile.mkdtemp(prefix="tracker-test-")
    config.DB_PATH = str(Path(tmp) / "t.db")
    db.init()
    with db.tx() as con:
        con.execute("INSERT INTO items(id, name, category, query, must, must_not, created_at) "
                    "VALUES(1, 'GeForce RTX 4060', 'gpu', 'RTX 4060', '[]', '[]', 0)")
    return db.get_item(1)


def _hit(store, url, price, stock=True):
    return {"store": store, "store_name": store.title(), "url": url, "name": f"{store} RTX 4060",
            "price": price, "in_stock": stock}


def _run(item, hits, conclusive, kind="track"):
    matched = {(h["store"], engine.url_key(h["url"])): h for h in hits}
    stats = engine.reconcile(db.get_item(item["id"]), matched, set(conclusive), kind, db.get_settings())
    return stats


def _events():
    return [e["type"] for e in db.rows("SELECT type FROM events ORDER BY id")]


def test_reconcile_lifecycle():
    item = _fresh_db()
    a, b = _hit("alpha", "https://a.ae/p/1", 1000), _hit("beta", "https://b.ae/p/1", 1200)
    stats = _run(item, [a, b], {"alpha", "beta"}, kind="discover")
    assert stats["new"] == 2
    assert _events() == []  # first look = baseline, no noise

    # price drop at alpha, beta unchanged → one point added, drop + new low events
    _run(item, [{**a, "price": 950}, b], {"alpha", "beta"})
    assert _events() == ["price_drop", "new_low"]
    assert db.scalar("SELECT COUNT(*) FROM price_points") == 3

    # beta errors out (not conclusive) → its listing is left alone
    _run(item, [{**a, "price": 950}], {"alpha"})
    assert db.row("SELECT miss_count FROM listings WHERE store = 'beta'")["miss_count"] == 0

    # beta answers but without the listing, 3 times → gone
    for _ in range(3):
        _run(item, [{**a, "price": 950}], {"alpha", "beta"})
    assert db.row("SELECT status FROM listings WHERE store = 'beta'")["status"] == "gone"
    assert _events()[-1] == "gone"

    # it comes back, out of stock, then back in stock
    _run(item, [{**a, "price": 950}, {**b, "in_stock": False}], {"alpha", "beta"})
    assert "returned" in _events()
    _run(item, [{**a, "price": 950}, b], {"alpha", "beta"})
    assert _events()[-1] == "back_in_stock"

    snap = db.row("SELECT * FROM item_snapshots ORDER BY ts DESC, rowid DESC LIMIT 1")
    assert snap["best"] == 950 and snap["n_listings"] == 2


def test_muted_listing_leaves_best_price():
    item = _fresh_db()
    _run(item, [_hit("alpha", "https://a.ae/p/1", 900), _hit("beta", "https://b.ae/p/1", 1200)],
         {"alpha", "beta"}, kind="discover")
    assert engine.snapshot_values(db.conn(), 1)["best"] == 900
    with db.tx() as con:
        con.execute("UPDATE listings SET ignored = 1 WHERE store = 'alpha'")
    assert engine.snapshot_values(db.conn(), 1)["best"] == 1200


def test_hanging_store_is_cut_off_and_benched():
    import time as _time

    calls = []
    real = engine.fetch_store

    def hang(client, store, query, limit):
        calls.append(store)
        _time.sleep(5)
        return engine.FetchResult()

    engine.fetch_store = hang
    try:
        cache = engine.JobCache(client=None, limit=5, deadline=0.2)
        started = _time.monotonic()
        first = cache.fetch("slow", "a")
        second = cache.fetch("slow", "b")
        third = cache.fetch("slow", "c")  # benched: no new call
        assert _time.monotonic() - started < 2
        assert first.error.startswith("timed out") and second.error.startswith("timed out")
        assert "skipped" in third.error and len(calls) == 2
        assert not first.conclusive  # a timeout never marks listings as gone
    finally:
        engine.fetch_store = real


# ------------------------------------------------------------------ deals

def test_market_ref_mapping():
    ref = deals.auto_ref
    assert ref("GeForce RTX 3070", "gpu") == "rtx3070"
    assert ref("Radeon RX 6650 XT", "gpu") == "rx6650xt"
    assert ref("Radeon RX 7900 XTX", "gpu") == "rx7900xtx"
    assert ref("Intel Arc B580", "gpu") == "arc_b580"
    assert ref("Core i5-12400F", "cpu") == "core_i5_12400f"
    assert ref("Ryzen 7 5800", "cpu") == "ryzen_7_5800x"   # tracked as the X chip
    assert ref("Ryzen 5 5600", "cpu") == "ryzen_5_5600"    # not the 5600X
    assert ref("B650E", "motherboard") == "b650e"
    assert ref("32GB DDR5 (2×16GB)", "ram") == "ddr5_32gb"
    assert ref("16GB DDR4 (1×16GB)", "ram") is None        # single stick ≠ kit
    assert ref("16GB DDR4 SO-DIMM", "ram") is None
    item = {"name": "GeForce RTX 3070", "category": "gpu"}
    assert deals.ref_for({**item, "ref_id": "-"}) is None
    assert deals.ref_for({**item, "ref_id": "rtx3070ti"}) == "rtx3070ti"


def test_summarize_picks_a_window_with_enough_sales():
    sales = {"last_updated": "2026-10-05", "periods": {
        "30days": {"total_sales": 3, "median_price": 100, "percentiles": {}},
        "90days": {"total_sales": 40, "median_price": 200, "percentiles": {"p25": 180, "p75": 220}},
        "all": {"price_history": [{"date": "2026-01-01", "price": 250}]}}}
    out = deals.summarize(sales, msrp_usd=500, eur_usd=1.0)
    assert out["used"]["window"] == "90d" and out["used"]["median"] == round(200 * 3.6725, 2)
    assert out["msrp"] == round(500 * 3.6725, 2) and len(out["history"]) == 1
    thin = deals.summarize({"periods": {"30days": {"total_sales": 2, "median_price": 9}}}, None, 1.0)
    assert thin["used"] is None and thin["msrp"] is None


def test_deal_tiers():
    ctx = {"market": 1000, "history": 1000, "msrp": 1000, "used": {"median": 600, "p25": 500}}
    tier = lambda price, c=ctx: deals.rate(price, c)["tier"]  # noqa: E731
    assert tier(640) == "mind"       # -36%
    assert tier(760) == "crazy"      # -24%
    assert tier(870) == "great"
    assert tier(940) == "good"
    assert tier(1000) == tier(1040) == "normal"
    assert tier(1100) == "high"
    assert tier(1300) == "over"
    # new, yet at/under the used median → at least crazy; under used p25 → mind-blowing
    used = {**ctx, "used": {"median": 960, "p25": 900}}
    v = deals.rate(950, used)
    assert v["below_used"] and v["tier"] == "crazy" and v["reasons"]
    assert tier(890, used) == "mind"
    # used dearer than new (shortage part): no override, MSRP left out
    v = deals.rate(1000, {"market": 1000, "msrp": 600, "used": {"median": 1200, "p25": 1100}})
    assert v["msrp_ignored"] and v["tier"] == "normal" and not v["below_used"]
    # only MSRP to go on: never above Great
    assert tier(500, {"msrp": 1000}) == "great"
    assert tier(300, {"msrp": 1000, "used": {"median": 700, "p25": 600}}) == "great"
    assert deals.rate(500, {}) is None
    assert deals.better("mind", "crazy") and not deals.better("normal", "good")


def test_market_reference_is_the_cheaper_stores():
    assert deals._quartile([1000, 1100, 1200, 1300, 1400]) == 1100
    assert deals._quartile([900, 1000, 2000]) == 950


def test_hot_deal_event_once_per_day():
    item = _fresh_db()
    with db.tx() as con:
        con.execute("INSERT INTO market_refs(ref_id, fetched_at, ok, data) VALUES('rtx4060', ?, 1, ?)",
                    (db.now(), '{"msrp": 1300, "used": {"median": 900}}'))
    hits = [_hit("alpha", "https://a.ae/p/1", 1250), _hit("beta", "https://b.ae/p/1", 1300),
            _hit("gamma", "https://g.ae/p/1", 1350)]
    _run(item, hits, {"alpha", "beta", "gamma"}, kind="discover")
    assert "hot_deal" not in _events()
    _run(item, [{**hits[0], "price": 1050}, *hits[1:]], {"alpha", "beta", "gamma"})
    assert _events().count("hot_deal") == 1
    _run(item, [{**hits[0], "price": 1050}, {**hits[1], "price": 1290}, hits[2]], {"alpha", "beta", "gamma"})
    assert _events().count("hot_deal") == 1          # same price again: no repeat
    _run(item, [{**hits[0], "price": 990}, *hits[1:]], {"alpha", "beta", "gamma"})
    assert _events().count("hot_deal") == 2          # cheaper still: flag again



def test_deals_page_and_watchlist():
    from fastapi.testclient import TestClient
    from tracker import app as webapp

    test_hot_deal_event_once_per_day()   # leaves a hot deal at alpha (990 AED)
    client = TestClient(webapp.app)
    d = client.get("/api/deals").json()
    top = d["live"][0]
    assert top["store"] == "alpha" and top["deal"]["tier"] == "great" and top["is_best"]
    assert top["saving"] > 0 and d["summary"]["great"] == 1 and len(d["history"]) == 2
    assert client.post("/api/deals/watch", json={"listing_id": top["listing_id"]}).status_code == 200
    with db.tx() as con:
        con.execute("UPDATE listings SET price = 1100 WHERE id = ?", (top["listing_id"],))
    w = client.get("/api/deals").json()["watched"]
    assert len(w) == 1 and w[0]["saved_price"] == 990 and w[0]["chg_saved"] > 0
    client.post("/api/deals/watch", json={"listing_id": top["listing_id"], "on": False})
    assert client.get("/api/deals").json()["watched"] == []



def test_alerts_follow_the_rank_floor():
    from fastapi.testclient import TestClient
    from tracker import app as webapp

    test_hot_deal_event_once_per_day()   # two "great" hot deals
    client = TestClient(webapp.app)
    assert client.get("/api/alerts").json()["alerts"] == []          # default floor: crazy
    client.put("/api/settings", json={"alert_min_tier": "great"})
    a = client.get("/api/alerts").json()["alerts"]
    assert len(a) == 2 and all(x["unread"] for x in a) and a[0]["now"] == "live"
    assert client.get("/api/status").json()["alerts"]["unread"] == 2
    assert client.post("/api/alerts/seen", json={}).json()["unread"] == 0




if __name__ == "__main__":
    failures = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok    {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL  {name}: {exc!r}")
    sys.exit(1 if failures else 0)
