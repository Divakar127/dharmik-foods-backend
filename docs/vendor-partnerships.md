# Vendor partnerships

Storefront `/vendors` collects a two-step application without requiring an account. Footer and Contact Us link here. Applicants select online, physical-store, or both channels and existing catalog categories. No products are automatically created, even on approval.

Warehouse `/vendors` provides searchable, paginated applications, status counts, private detail views, owner assignment, follow-up dates, notes and chronological review events. Staff can review, request information, approve, decline or archive. Changes use optimistic versions to prevent lost updates.

## API

- `POST /api/v1/vendors/applications`: public validated intake; returns only a reference and receipt status.
- `GET /api/v1/warehouse/vendors`: staff list; q, status, page and page_size.
- `GET /api/v1/warehouse/vendors/{id}`: staff details.
- `PUT /api/v1/warehouse/vendors/{id}`: version, status, notes, assigned_to, follow_up (ISO date or null).

Mongo collections `vendors` and `vendor_limits` use the configured prefix. Startup creates unique submission/reference indexes and TTL rate-limit indexes. Retrying the same UUID and payload returns the original receipt; reuse with different data conflicts. Email/network counters limit submissions; honeypot and consent validation apply. Both frontend proxies enforce same origin; warehouse operations require the existing staff session/key.

This is application and relationship review, not a self-service seller marketplace. No automatic emails/WhatsApp messages, document uploads, purchase orders, vendor payouts, or automatic catalog publishing are included. Catalogue links are validated HTTPS references; the server never fetches them. Staff review supplied claims and supporting documents separately.

Run `python -m unittest tests.test_vendors` with development requirements. Tests use isolated in-memory Mongo-compatible collections, not the live database. Production Mongo connectivity must also be checked before release.

## Research

- https://www.wholefoodsmarket.com/company-info/information-potential-suppliers — supplier/business intake and clear review expectations.
- https://thrivemarket.com/brand-partnerships — brand introduction and range fit.
- https://www.jlpsuppliers.com/supplier-finance-queries/new-connections/setting-up-as-a-supplier-for-waitrose — dedicated supplier onboarding entry.
