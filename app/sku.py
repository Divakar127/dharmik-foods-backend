"""Stable inventory identifiers: brand, initial category, global sequence."""
from app.taxonomy import CODES

def make_sku(category, product_id):
    return f"DF-{CODES[category]}-{product_id:06d}"
