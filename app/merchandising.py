"""Backward-compatible product merchandising defaults and truthful savings."""
from decimal import Decimal


def fields(item):
    original = item.get("compare_at_price")
    price = Decimal(str(item["price"]))
    discount = int((Decimal(str(original)) - price) * 100 / Decimal(str(original))) if original and Decimal(str(original)) > price else 0
    return {"compare_at_price": original, "badge_text": item.get("badge_text", ""),
            "badge_tone": item.get("badge_tone", "navy"), "show_discount": item.get("show_discount", True),
            "show_stock": item.get("show_stock", True), "low_stock_threshold": item.get("low_stock_threshold", 10),
            "force_sold_out": item.get("force_sold_out", False), "discount_percent": discount}
