from datetime import date
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from app.claims import MEDICAL
from app.taxonomy import CATEGORIES, LEGACY_ALIASES, SKU_PATTERN, collection_name, department_for

Category = Literal[tuple(CATEGORIES) + tuple(LEGACY_ALIASES)]
Collection = Literal["Everyday nourishment", "Mindful sugar", "Hydration", "Balanced eating", "High in fibre, low in sugar", "General essentials"]

# The storefront and warehouse draw these (src/shared/highlight-icon.tsx in both apps); keep the three lists the same.
PointIcon = Literal["protein", "fibre", "sugar", "energy", "bone", "baby", "person", "allergen", "wheat", "nut", "egg", "milk", "traces", "ask",
                    "medicine", "avoid", "sprout", "press", "origin", "flower", "pure", "ready", "water", "heat", "cold", "time", "check"]

class ProductPoint(BaseModel):
    """One highlighted line on the product page: an icon, a few words, and an optional sentence that explains it."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    icon: PointIcon = "check"
    title: str = Field(min_length=2, max_length=40)
    detail: str = Field(default="", max_length=200)

class ProductWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, validate_default=True)
    @field_validator("collection", mode="before")
    @classmethod
    def canonical_collection(cls, value):
        return collection_name(value) if isinstance(value, str) else value

    sku: str = Field(default="", max_length=40, pattern=SKU_PATTERN)
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(min_length=10, max_length=3000)
    good_points: list[ProductPoint] = Field(default_factory=list, max_length=6)
    avoid_points: list[ProductPoint] = Field(default_factory=list, max_length=6)
    auto_good_points: bool = True
    how_to_use: str = Field(default="", max_length=1000)
    price: Decimal = Field(gt=0, le=1000000, decimal_places=2)
    compare_at_price: Decimal | None = Field(default=None, gt=0, le=1000000, decimal_places=2)
    badge_text: str = Field(default="", max_length=32)
    badge_tone: Literal["navy", "green", "amber"] = "navy"
    show_discount: bool = True
    show_stock: bool = True
    low_stock_threshold: int = Field(default=10, ge=0, le=1000)
    force_sold_out: bool = False
    category: Category
    collection: Collection
    pack_size: str = Field(min_length=1, max_length=60)
    family_slug: str = Field(default="", max_length=80, pattern=r"^(?:[a-z0-9]+(?:-[a-z0-9]+)*)?$")
    variety_name: str = Field(default="", max_length=100)
    brand: str = Field(default="", max_length=100)
    preparation: str = Field(default="", max_length=100)
    taste_notes: str = Field(default="", max_length=160)
    best_for: str = Field(default="", max_length=160)
    variety_group: str = Field(default="", max_length=60)
    swatch: str = Field(default="", pattern=r"^(?:#[0-9a-fA-F]{6})?$")
    flavour_level: int = Field(default=0, ge=0, le=5)
    effort_level: int = Field(default=0, ge=0, le=5)
    variant_group: str = Field(default="", max_length=80, pattern=r"^(?:[a-z0-9][a-z0-9_-]{0,79})?$")
    variant_label: str = Field(default="", max_length=60)
    ingredients: str = Field(min_length=1, max_length=1500)
    allergens: str = Field(min_length=1, max_length=500)
    storage: str = Field(min_length=1, max_length=500)
    origin: str = Field(min_length=1, max_length=120)
    image_url: str = Field(default="", max_length=1000)
    image_credit: str = Field(default="", max_length=500)
    image_source: str = Field(default="", max_length=1000)
    gallery_images: list[str] = Field(default_factory=list, max_length=6)
    search_aliases: list[str] = Field(default_factory=list, max_length=30)
    sugar_smart: bool = False
    glycemic_index: int | None = Field(default=None, ge=0, le=100)
    glycemic_source: str = Field(default="", max_length=1000)
    carbohydrate_g: Decimal | None = Field(default=None, ge=0, le=100, decimal_places=2)
    stock: int = Field(default=0, ge=0, le=1000000)
    location: str = Field(default="A-01", min_length=1, max_length=60)
    best_before: date | None = None
    status: Literal["draft", "published"] = "draft"
    protein_g: Decimal = Field(default=0, ge=0, le=100, decimal_places=2)
    fibre_g: Decimal = Field(default=0, ge=0, le=100, decimal_places=2)
    sugar_g: Decimal = Field(default=0, ge=0, le=100, decimal_places=2)
    nutrition_basis: str = Field(default="per 100 g", min_length=1, max_length=60)

    @field_validator("variety_name", "brand", "preparation", "taste_notes", "best_for", "variety_group", mode="before")
    @classmethod
    def tidy_family_fields(cls, value):
        import re, unicodedata
        return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip() if isinstance(value, str) else value

    @field_validator("variant_group", mode="before")
    @classmethod
    def normalized_variant_group(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("sku", mode="before")
    @classmethod
    def normalized_sku(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("good_points")
    @classmethod
    def honest_points(cls, points):
        for point in points:
            if word := MEDICAL.search(f"{point.title} {point.detail}"):
                raise ValueError(f"Take out \u201c{word.group(0)}\u201d. A food can't be described as treating or preventing an illness")
        return points

    @field_validator("good_points", "avoid_points")
    @classmethod
    def distinct_points(cls, points):
        titles = [point.title.casefold() for point in points]
        if len(titles) != len(set(titles)):
            raise ValueError("Two points have the same title")
        return points

    @field_validator("image_source", "glycemic_source")
    @classmethod
    def safe_source(cls, value):
        from urllib.parse import urlsplit
        if value:
            parsed = urlsplit(value)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or any(c.isspace() for c in value):
                raise ValueError("Use a valid public HTTPS source URL")
        return value

    @field_validator("image_url")
    @classmethod
    def safe_image(cls, value):
        import re
        from urllib.parse import urlsplit
        if value.startswith("https://"):
            parsed = urlsplit(value)
            if not parsed.hostname or parsed.username or parsed.password or any(c.isspace() for c in value):
                raise ValueError("Use a valid public HTTPS image URL without credentials")
        if value and not (value.startswith("https://") and len(value) <= 1000) and not re.fullmatch(r"/media/[a-f0-9]{32}\.webp", value) and not re.fullmatch(r"/varieties/[a-z0-9]+(?:-[a-z0-9]+)*/[a-z0-9]+(?:-[a-z0-9]+)*\.webp", value) and value not in {f"/campaigns/{version}/{name}.webp" for version in ("promo-v2", "promo-v3") for name in ("everyday", "millets", "nuts", "tea", "pottery", "tradition")} and value not in {f"/campaigns/wide/{name}.webp" for name in ("everyday", "millets", "nuts", "tea", "pottery", "tradition")} and value not in {f"/campaigns/{name}.webp" for name in ("millets", "nuts", "tea", "pottery", "tradition")} and value not in {f"/food/photos/{name}.webp" for name in ("ragi", "oats", "almonds", "chia", "coconut", "water", "tea", "millet")} and value not in {f"/food/{name}.svg" for name in ("ragi", "oats", "almonds", "chia", "coconut", "water", "tea", "millet", "placeholder")}:
            raise ValueError("Use an HTTPS image URL")
        return value

    @field_validator("gallery_images")
    @classmethod
    def safe_gallery(cls, values):
        return list(dict.fromkeys(cls.safe_image(v) for v in values if v))

    @field_validator("search_aliases")
    @classmethod
    def clean_aliases(cls, values):
        if any(not v.strip() or len(v) > 80 for v in values):
            raise ValueError("Search aliases must contain 1–80 characters")
        return list(dict.fromkeys(v.strip() for v in values))

    @model_validator(mode="after")
    def valid_nutrition(self):
        if self.family_slug:
            if not self.variety_name:
                raise ValueError("A product family requires a distinct variety name; pack size is entered separately")
            import hashlib
            identity = "\x1f".join(value.casefold() for value in (self.family_slug, self.variety_name, self.brand))
            self.variant_group = "fv-" + hashlib.sha256(identity.encode()).hexdigest()[:32]
            self.variant_label = self.pack_size
        elif self.variety_name or self.brand or self.preparation or self.taste_notes or self.best_for or self.variety_group or self.swatch or self.flavour_level or self.effort_level:
            raise ValueError("Choose a product family before setting variety and brand details")
        if bool(self.variant_group) != bool(self.variant_label):
            raise ValueError("Set both a variety group and an option label, or leave both empty")
        if self.compare_at_price is not None and self.compare_at_price <= self.price:
            raise ValueError("Original price must be greater than the selling price, or leave it empty")
        if self.glycemic_index is not None and not self.glycemic_source.startswith("https://"):
            raise ValueError("A product-specific HTTPS evidence source is required for a reported GI value")
        if self.carbohydrate_g is not None and self.sugar_g > self.carbohydrate_g:
            raise ValueError("Total sugars cannot exceed total carbohydrate")
        if department_for(self.category) == "Non-food":
            allowed = {"General essentials", "Everyday nourishment"} if self.category == "Pottery" else {"General essentials"}
            if self.sugar_smart or self.glycemic_index is not None or self.collection not in allowed or any((self.protein_g, self.fibre_g, self.sugar_g, self.carbohydrate_g)):
                raise ValueError("Non-food products must use General essentials and cannot have dietary claims or nutrition values")
        elif self.collection == "General essentials":
            raise ValueError("Choose a food collection for a food product")
        if self.protein_g + self.fibre_g + self.sugar_g > 100:
            raise ValueError("Combined nutrients cannot exceed 100 g")
        return self

class ProductUpdate(ProductWrite):
    version: int = Field(ge=1)

class ProductOption(ProductWrite):
    id: int
    version: int
    currency: str = "INR"
    available: bool
    discount_percent: int = Field(default=0, ge=0, le=99)
    rating_average: float | None = None
    rating_count: int = 0

class Product(ProductOption):
    variants: list[ProductOption] = Field(default_factory=list, max_length=24)
    family_name: str = ""
    family_variety_count: int = 0

class ProductDetail(Product):
    """One product as shoppers open it, with its approved guide (see app/product_guides.py)."""
    guide: dict | None = None

class ProductPage(BaseModel):
    items: list[Product]
    total: int
    page: int
    page_size: int
    search_suggestions: list[str] = Field(default_factory=list)
