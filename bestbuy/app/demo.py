"""Simulated Best Buy open-box catalog for trying the app without an API key.

Prices random-walk between scans and offers come and go, so every alert type fires.
"""
from __future__ import annotations

import random

from .bestbuy import site_url

CATALOG = [
    # (sku, title, category, regular price, rating, reviews)
    ("6571367", 'Samsung - 65" Class S90D OLED 4K Smart Tizen TV', "abcat0101000", 1999.99, 4.7, 812),
    ("6578570", 'LG - 77" Class C4 Series OLED evo 4K Smart webOS TV', "abcat0101000", 3299.99, 4.8, 455),
    ("6522223", 'Sony - 75" Class BRAVIA 7 Mini LED QLED 4K Google TV', "abcat0101000", 1999.99, 4.6, 230),
    ("6535934", 'TCL - 85" Class QM8 Mini-LED QLED 4K Google TV', "abcat0101000", 2499.99, 4.5, 1203),
    ("6563245", 'Hisense - 65" Class U8 Series Mini-LED QLED 4K Google TV', "abcat0101000", 1199.99, 4.6, 640),
    ("6565837", 'Apple - MacBook Pro 14" Laptop - M4 Pro chip - 24GB Memory - 512GB SSD', "abcat0502000", 1999.00, 4.9, 512),
    ("6565862", 'Apple - MacBook Air 15" Laptop - M3 chip - 16GB Memory - 512GB SSD', "abcat0502000", 1499.00, 4.8, 2210),
    ("6575363", 'ASUS - ROG Zephyrus G16 16" OLED Gaming Laptop - Intel Core Ultra 9 - RTX 4080', "abcat0502000", 2899.99, 4.4, 88),
    ("6570243", 'Lenovo - Legion Pro 7i 16" Gaming Laptop - Intel Core i9 - RTX 4090', "abcat0502000", 3499.99, 4.6, 140),
    ("6571085", 'Dell - XPS 14 OLED Touch Laptop - Intel Core Ultra 7 - 32GB - 1TB', "abcat0502000", 1899.99, 4.3, 76),
    ("6587822", 'HP - OMEN Transcend 14" OLED Gaming Laptop - RTX 4070', "abcat0502000", 1799.99, 4.5, 64),
    ("6572931", 'Microsoft - Surface Laptop 7th Edition 13.8" Snapdragon X Elite 16GB', "abcat0502000", 1399.99, 4.6, 302),
    ("6505727", 'Sony - WH-1000XM5 Wireless Noise-Canceling Headphones - Black', "abcat0204000", 399.99, 4.6, 9800),
    ("6554464", 'Bose - QuietComfort Ultra Wireless Noise Cancelling Headphones', "abcat0204000", 429.00, 4.5, 3100),
    ("6447382", 'Apple - AirPods Max - Space Gray', "abcat0204000", 549.99, 4.7, 7600),
    ("6418599", 'Sonos - Arc Ultra Soundbar with Dolby Atmos - Black', "abcat0200000", 999.00, 4.6, 410),
    ("6544011", 'Samsung - HW-Q990D 11.1.4ch Soundbar with Wireless Subwoofer', "abcat0200000", 1999.99, 4.7, 520),
    ("6566040", 'Apple - 13-Inch iPad Pro M4 Wi-Fi 512GB - Space Black', "pcmcat209000050006", 1499.00, 4.8, 990),
    ("6565206", 'Samsung - Galaxy Tab S10 Ultra 14.6" 256GB Wi-Fi', "pcmcat209000050006", 1199.99, 4.7, 330),
    ("6574613", 'Samsung - Odyssey OLED G9 49" Curved Gaming Monitor 240Hz', "abcat0509000", 1599.99, 4.5, 870),
    ("6578122", 'ASUS - ROG Swift 32" 4K QD-OLED 240Hz Gaming Monitor', "abcat0509000", 1299.99, 4.7, 205),
    ("6582910", 'LG - UltraGear 27" OLED 480Hz Gaming Monitor', "abcat0509000", 999.99, 4.6, 120),
    ("6560989", 'Sony - Alpha 7 IV Full-frame Mirrorless Camera (Body Only)', "abcat0401000", 2499.99, 4.8, 640),
    ("6539960", 'Canon - EOS R6 Mark II Mirrorless Camera with RF 24-105mm Lens', "abcat0401000", 3099.99, 4.9, 380),
    ("6417788", 'Nikon - Z6 III Mirrorless Camera Body', "abcat0401000", 2499.95, 4.7, 98),
    ("6562576", 'Sony - PlayStation 5 Pro Console', "abcat0700000", 699.99, 4.7, 4400),
    ("6522371", 'Microsoft - Xbox Series X 1TB Console', "abcat0700000", 499.99, 4.8, 12000),
    ("6577260", 'ASUS - ROG Ally X Handheld Gaming Console', "abcat0700000", 799.99, 4.5, 350),
    ("6560522", 'LG - 27 Cu. Ft. French Door Smart Refrigerator with Craft Ice', "abcat0901000", 3399.99, 4.4, 210),
    ("6553081", 'Samsung - Bespoke 4-Door Flex Refrigerator 29 cu. ft.', "abcat0901000", 3999.99, 4.3, 160),
    ("6535112", 'Dyson - V15 Detect Cordless Vacuum - Yellow/Nickel', "abcat0900000", 749.99, 4.6, 2800),
    ("6584001", 'iRobot - Roomba Combo j9+ Self-Emptying Robot Vacuum & Mop', "abcat0900000", 1399.99, 4.2, 900),
    ("6614151", 'NVIDIA - GeForce RTX 5090 32GB GDDR7 Graphics Card - Dark Gun Metal', "abcat0507000", 1999.99, 4.6, 410),
    ("6614153", 'NVIDIA - GeForce RTX 5080 16GB GDDR7 Graphics Card - Dark Gun Metal', "abcat0507000", 999.99, 4.7, 820),
    ("6621112", 'ASUS - TUF Gaming NVIDIA GeForce RTX 5070 Ti 16GB GDDR7 PCI Express 5.0 Graphics Card', "abcat0507000", 899.99, 4.6, 230),
    ("6611030", 'XFX - AMD Radeon RX 9070 XT 16GB GDDR6 PCI Express 5.0 Gaming Graphics Card', "abcat0507000", 729.99, 4.7, 360),
    ("6612450", 'AMD - Ryzen 7 9800X3D 8-Core 16-Thread 4.7 GHz Socket AM5 Desktop Processor', "abcat0507000", 479.99, 4.9, 2100),
    ("6587540", 'Intel - Core Ultra 9 285K 24-Core 3.7 GHz LGA1851 Desktop Processor', "abcat0507000", 589.99, 4.4, 300),
    ("6589012", 'ASUS - ROG STRIX X870E-E GAMING WIFI (Socket AM5) USB4 ATX Motherboard', "abcat0507000", 499.99, 4.6, 140),
    ("6589100", 'MSI - MAG B850 TOMAHAWK WIFI (Socket AM5) DDR5 ATX Motherboard', "abcat0507000", 259.99, 4.7, 260),
    ("6560011", 'CORSAIR - VENGEANCE RGB 32GB (2PK x 16GB) DDR5 6000MHz C30 Desktop Memory', "abcat0507000", 129.99, 4.8, 1900),
    ("6548400", 'G.SKILL - Trident Z5 RGB 64GB (2PK x 32GB) DDR5 6400MHz Desktop Memory', "abcat0507000", 239.99, 4.7, 410),
    ("6559220", 'CORSAIR - RM1000x SHIFT 1000W 80 PLUS Gold ATX 3.1 Modular Power Supply', "abcat0507000", 229.99, 4.8, 640),
    ("6567020", 'NZXT - Kraken Elite 360 RGB 360mm AIO Liquid CPU Cooler with LCD', "abcat0507000", 329.99, 4.6, 510),
    ("6533020", 'Lian Li - O11 Vision Mid-Tower ATX Case - Black', "abcat0507000", 149.99, 4.7, 300),
    ("6577700", 'Samsung - 990 PRO 4TB Internal SSD PCIe Gen 4x4 NVMe with Heatsink', "abcat0504000", 369.99, 4.8, 3200),
    ("6584410", 'WD - BLACK SN850X 2TB Internal SSD PCIe Gen 4 x4 NVMe', "abcat0504000", 179.99, 4.8, 5400),
    ("6582600", 'Samsung - T7 Shield 2TB External USB 3.2 Gen 2 Portable SSD', "abcat0504000", 179.99, 4.8, 8800),
    ("6579900", 'Dell - 27" Plus 4K UHD Monitor (USB-C) - Ash White', "abcat0509000", 299.99, 4.4, 900),
    ("6578230", 'Apple - Mac mini M4 Pro - 24GB Memory - 512GB SSD', "abcat0501000", 1399.00, 4.9, 410),
    ("6570400", 'Alienware - Aurora R16 Gaming Desktop - Core i9 - RTX 4080 Super', "abcat0501000", 2999.99, 4.4, 150),
    ("6576541", 'Samsung - Galaxy S24 Ultra 512GB (Unlocked) - Titanium Black', "abcat0800000", 1419.99, 4.7, 2300),
    ("6578122X", 'Google - Pixel 9 Pro XL 256GB (Unlocked) - Obsidian', "abcat0800000", 1219.00, 4.6, 640),
]
CONDITIONS = [("excellent", 0.80, 0.93), ("certified", 0.85, 0.95), ("good", 0.70, 0.86), ("fair", 0.60, 0.78)]


class DemoClient:
    """Mimics BestBuyClient's interface with a drifting fake catalog."""

    _state: dict[tuple[str, str], dict] = {}
    _sale: dict[str, float] = {}

    def __init__(self, *_, on_call=None, **__):
        self.on_call = on_call

    async def close(self):
        pass

    def _tick(self):
        rnd = random.Random()
        for sku, *_rest in CATALOG:
            regular = _rest[2]
            # new item occasionally on sale (can make an open-box worse than new)
            self._sale[sku] = round(regular * rnd.choice([1, 1, 1, 0.9, 0.85]), 2)
            for cond, lo, hi in CONDITIONS:
                key = (sku, cond)
                st = self._state.get(key)
                if st is None:
                    st = {"active": rnd.random() < 0.55, "price": round(regular * rnd.uniform(lo, hi), 2)}
                    self._state[key] = st
                    continue
                r = rnd.random()
                if st["active"] and r < 0.08:
                    st["active"] = False
                elif not st["active"] and r < 0.12:
                    st["active"] = True
                    st["price"] = round(regular * rnd.uniform(lo, hi), 2)
                elif st["active"] and r < 0.30:
                    st["price"] = round(max(regular * (lo - 0.15), st["price"] * rnd.uniform(0.85, 0.98)), 2)
                elif st["active"] and r < 0.36:
                    st["price"] = round(min(regular * hi, st["price"] * rnd.uniform(1.02, 1.08)), 2)

    def _items(self, pred) -> list[dict]:
        out = []
        for sku, title, cat, regular, rating, reviews in CATALOG:
            if not pred(sku, title, cat):
                continue
            offers = [
                {"condition": c, "price": st["price"], "regular": regular}
                for c, *_ in CONDITIONS
                if (st := self._state.get((sku, c))) and st["active"]
            ]
            if not offers:
                continue
            out.append({
                "sku": sku, "name": title,
                "image": f"https://placehold.co/300x220/1b2433/9fb3c8?text={title.split(' - ')[0].replace(' ', '+')}",
                "web_url": site_url(sku), "cart_url": None,
                "regular_price": regular, "new_price": self._sale.get(sku, regular),
                "rating": rating, "review_count": reviews, "offers": offers,
            })
        return out

    def _call(self):
        if self.on_call:
            self.on_call()

    async def openbox_all(self, max_pages: int):
        self._call()
        self._tick()
        return self._items(lambda *_: True), True

    async def openbox_category(self, category_id: str, max_pages: int):
        self._call()
        if not self._state:
            self._tick()
        cid = category_id
        parent = cid.startswith("abcat") and cid.endswith("00000")
        return self._items(lambda s, t, c: c == cid or (parent and c.startswith(cid[:7]))), True

    async def openbox_skus(self, skus: list[str]):
        self._call()
        if not self._state:
            self._tick()
        want = set(skus)
        return self._items(lambda s, t, c: s in want), True

    async def search_skus(self, terms: str, pages: int) -> list[str]:
        self._call()
        words = [w.lower() for w in terms.split() if w]
        return [s for s, t, *_ in CATALOG if all(w in t.lower() for w in words)]

    async def search_categories(self, name: str) -> list[dict]:
        from .categories import QUICK_CATEGORIES
        n = name.lower()
        return [c for c in QUICK_CATEGORIES if n in c["name"].lower()]

    async def test(self) -> str:
        return f"Demo mode ✔ — simulated catalog with {len(CATALOG)} products (no real API calls)"
