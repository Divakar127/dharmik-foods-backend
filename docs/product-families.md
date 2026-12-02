# Product-family browsing

A family groups a range such as Honey or Horse gram. A variety is a distinct type within that range. Brand and pack size are separate fields. Every sellable pack keeps its own SKU, price, stock and order history.

## Warehouse workflow

1. Open **Product families** in warehouse. Create a permanent URL, name, category, introduction and optional photo. Choose relevant filters, order and homepage featuring.
2. In the product editor, select the family and enter the distinct variety name and brand. Enter the pack size, price, stock and visibility as usual.
3. Use **Add pack** for another size of the same variety/brand. Use **Add variety** for a different type. New copies start as drafts with zero stock and receive new SKUs.
4. Publish the family and its real products. Public directory counts use published SKUs only; empty or draft families are not listed. Sold-out published varieties remain in the range count. Availability is counted separately.

Ten varieties in three sizes are ten varieties and thirty SKUs. Brand differences do not inflate the distinct-variety count. Duplicate equivalent pack sizes (250g / 250 g / 0.25 kg) within one variety/brand are rejected.

Family URL and category are permanent. Metadata writes use optimistic versions and reject stale edits. A family can be hidden by setting Draft; product publishing remains separately controlled per SKU. No automatic product migration or sample family entries are created.

## Storefront

- `/families`: searchable category-filtered family directory.
- `/families/[slug]`: introduction, live counts, family-specific filters, variety/brand cards and separate pack selection.
- Homepage and Shop: up to six featured (or first ordered) published non-empty families, with live variety counts.
- Comparison: up to three options on desktop and two on phones. Pack changes update comparison prices. Unit prices are shown only for unambiguous g/kg/ml/l labels.
- Existing standalone products and legacy option groups remain compatible.

## API

Public: `GET /api/v1/families`, `GET /api/v1/families/{slug}`.
Staff: `GET/POST /api/v1/warehouse/families`, `PUT /api/v1/warehouse/families/{slug}`.
Product fields: `family_slug`, `variety_name`, `brand`, `preparation`, `taste_notes`, `best_for`.
Product filtering: `family`, `brand`, `origin`, `preparation`, `taste_notes`, `best_for`, combined with existing stock/price/search/sort/pagination filters.

New family-linked packs receive a deterministic internal option group for family + variety + brand. Legacy group semantics are unchanged. The family may contain more than 24 SKUs; each individual variety/brand supports up to 24 pack options.

## Validation

SQLite and disposable MongoDB API tests cover distinct counts, visibility, category binding, duplicate packs, optimistic versions, filtered pagination, deep ranges and exact-SKU cart selection. Visual fixtures under the ignored storefront `.taste-skill` directory use labelled QA data; they are not live catalog entries. Full browser-interaction testing with live family records was not performed, because the live backend remains stopped and no product migration was requested.
