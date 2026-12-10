"""Offline source adapter for synthetic ecommerce pages with real JSON-LD extraction."""

import json
from dataclasses import dataclass
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).with_name("catalogs")
CATALOGS = {
    "fieldwork": {
        "name": "Fieldwork Supply",
        "collection": "Trail equipment",
        "pages": 4,
    },
    "tilt": {"name": "Tilt Objects", "collection": "Studio accessories", "pages": 3},
    "cedar": {"name": "Cedar Archive", "collection": "Desk essentials", "pages": 2},
}
SCENARIOS = {
    "interrupted": "Page 2 returns 503 until the recovery job. A fourth page, when present, returns 410.",
    "mixed": "Page 2 returns 429 on the first attempt. The last page has been removed.",
    "clean": "Every fixture page is available.",
    "throttled": "Page 2 returns 429 once with a two-second Retry-After.",
    "outage": "The origin returns 503 on every attempt.",
}


class JsonLD(HTMLParser):
    def __init__(self):
        super().__init__()
        self.collecting = False
        self.parts = []
        self.documents = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self.collecting = True
            self.parts = []

    def handle_data(self, data):
        if self.collecting:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.collecting:
            self.collecting = False
            self.documents.append(json.loads("".join(self.parts)))


@dataclass(frozen=True)
class Outcome:
    code: int
    records: tuple = ()
    retry_after: float = 0


def extract(catalog, number, scenario, attempt, *, recovery=False):
    if scenario == "interrupted":
        if number == 2 and not recovery:
            return Outcome(503)
        if number == 4:
            return Outcome(410)
    if scenario == "outage":
        return Outcome(503)
    if scenario in ("mixed", "throttled") and number == 2 and attempt == 1:
        return Outcome(429, retry_after=2)
    if scenario == "mixed" and number == CATALOGS[catalog]["pages"]:
        return Outcome(410)
    document = JsonLD()
    document.feed((ROOT / f"{catalog}-{number}.html").read_text())
    records = []
    for block in document.documents:
        for item in block.get("@graph", [block]):
            if item.get("@type") == "Product":
                offer = item["offers"]
                records.append(
                    {
                        "sku": item["sku"],
                        "product": item["name"],
                        "currency": offer["priceCurrency"],
                        "price_minor": int(Decimal(offer["price"]) * 100),
                    }
                )
    return Outcome(200 if records else 422, tuple(records))
