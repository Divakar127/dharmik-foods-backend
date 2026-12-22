"""Google and Meta are mocked; real API, Mongo transactions and permissions use QA collections."""
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

import requests
from fastapi.testclient import TestClient
from pydantic import SecretStr


class LocationAndOTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.core.config import settings
        from app import mongo_repository as db
        from app.main import app
        cls.settings,cls.db=settings,db
        cls.old={k:getattr(settings,k) for k in ("mongo_collection_prefix","google_maps_api_key",
            "whatsapp_access_token","whatsapp_phone_number_id","whatsapp_otp_template","whatsapp_otp_secret")}
        cls.prefix="qa_"+uuid4().hex[:12]+"_"
        settings.mongo_collection_prefix=cls.prefix
        settings.google_maps_api_key=SecretStr("test-maps-key")
        settings.whatsapp_access_token=SecretStr("test-meta-token")
        settings.whatsapp_phone_number_id="123456"
        settings.whatsapp_otp_template="test_authentication"
        settings.whatsapp_otp_secret=SecretStr("test-secret-at-least-thirty-two-characters")
        cls.context=TestClient(app);cls.api=cls.context.__enter__()

    @classmethod
    def tearDownClass(cls):
        try:
            for name in cls.db.database().list_collection_names():
                if name.startswith(cls.prefix):cls.db.database().drop_collection(name)
            cls.context.__exit__(None,None,None)
        finally:
            for name,value in cls.old.items():setattr(cls.settings,name,value)

    def setUp(self):
        self.db.collection("auth_limits").delete_many({})
        self.db.collection("otp_challenges").delete_many({})
        self.phone="+919000000001"
        self.meta=patch("app.whatsapp_auth.requests.post",return_value=Mock(json=lambda:{"messages":[{"id":"test-message"}]},raise_for_status=lambda:None)).start()
        self.addCleanup(patch.stopall)
        patch("app.whatsapp_auth.secrets.randbelow",return_value=123456).start()

    def start(self,phone=None):
        return self.api.post("/api/v1/auth/whatsapp/start",json={"phone":phone or self.phone,"consent":True})

    def verify(self,challenge,code="123456",phone=None,guest=""):
        return self.api.post("/api/v1/auth/whatsapp/verify",json={"phone":phone or self.phone,
            "challenge_id":challenge,"code":code,"guest_token":guest})

    def test_otp_session_replay_and_multiple_phone_accounts(self):
        from app import commerce
        first=self.start();self.assertEqual(first.status_code,200,first.text)
        self.assertNotIn("123456",first.text)
        record=self.db.collection("otp_challenges").find_one({"_id":commerce.digest(self.phone)})
        self.assertNotEqual(record["code_hash"],"123456")
        sent=self.meta.call_args.kwargs["json"]
        self.assertEqual(sent["type"],"template")
        self.assertEqual(sent["template"]["components"][0]["parameters"][0]["text"],"123456")
        challenge=first.json()["challenge_id"]
        result=self.verify(challenge);self.assertEqual(result.status_code,200,result.text)
        user=result.json()["user"]
        self.assertTrue(user["phone_verified"]);self.assertFalse(user["email_verified"])
        self.assertEqual(self.api.get("/api/v1/auth/me",headers={"Authorization":"Bearer "+result.json()["token"]}).status_code,200)
        self.assertIsNone(self.db.collection("customer_sessions").find_one({"_id":result.json()["token"]}))
        self.assertEqual(self.verify(challenge).status_code,401)
        other="+919000000002";second=self.start(other)
        self.assertEqual(self.verify(second.json()["challenge_id"],phone=other).status_code,200)

    def test_legacy_google_index_is_migrated_without_losing_uniqueness(self):
        from app import commerce
        from pymongo.errors import DuplicateKeyError
        migration=self.db.collection("migration_users")
        migration.create_index("google_sub",unique=True)
        migration.insert_one({"_id":"google","google_sub":"existing-subject"})
        original=self.db.collection
        with patch("app.commerce.db.collection",side_effect=lambda name:migration if name=="users" else original(name)):
            commerce.initialize()
            commerce.initialize()  # Repeat startup is safe.
        migration.insert_many([{"_id":"phone-one"},{"_id":"phone-two"}])
        with self.assertRaises(DuplicateKeyError):
            migration.insert_one({"_id":"duplicate-google","google_sub":"existing-subject"})

    def test_attempts_expiration_and_cooldown(self):
        challenge=self.start().json()["challenge_id"]
        self.assertEqual(self.start().status_code,429)
        for _ in range(5):self.assertEqual(self.verify(challenge,"000000").status_code,401)
        self.assertEqual(self.verify(challenge).status_code,401)
        self.db.collection("otp_challenges").delete_many({})
        challenge=self.start().json()["challenge_id"]
        from app import commerce
        self.db.collection("otp_challenges").update_one({"challenge":challenge},{"$set":{"expires_at":commerce.now()-timedelta(seconds=1)}})
        self.assertEqual(self.verify(challenge).status_code,401)

    def test_resend_invalidates_old_challenge(self):
        from app import commerce
        challenge=self.start().json()["challenge_id"]
        self.db.collection("otp_challenges").update_one({"challenge":challenge},{"$set":{"resend_after":commerce.now()-timedelta(seconds=1)}})
        newer=self.start().json()["challenge_id"]
        self.assertNotEqual(challenge,newer)
        self.assertEqual(self.verify(challenge).status_code,401)
        self.assertEqual(self.verify(newer).status_code,200)

    def test_provider_failure_and_configuration_never_fake_login(self):
        self.meta.side_effect=requests.Timeout("private provider details")
        failed=self.start();self.assertEqual(failed.status_code,503)
        self.assertNotIn("private provider",failed.text)
        self.settings.whatsapp_access_token=SecretStr("")
        try:
            self.assertFalse(self.api.get("/api/v1/auth/config").json()["whatsapp_configured"])
            self.assertEqual(self.start().status_code,503)
        finally:self.settings.whatsapp_access_token=SecretStr("test-meta-token")
        self.assertEqual(self.api.post("/api/v1/auth/whatsapp/start",json={"phone":self.phone,"consent":False}).status_code,422)

    def test_guest_cart_is_merged_and_profile_verification_is_truthful(self):
        import secrets
        from app import commerce
        from app.data import seed_products
        product=self.db.write_product({**next(seed_products()),"sku":"","stock":10})
        guest=secrets.token_urlsafe(32)
        self.api.put("/api/v1/cart/items",headers={"X-Cart-Token":guest},json={"product_id":product["id"],"quantity":2,"version":0})
        result=self.verify(self.start().json()["challenge_id"],guest=guest)
        self.assertEqual(result.status_code,200,result.text)
        headers={"Authorization":"Bearer "+result.json()["token"]}
        self.assertIn(product["id"],[p["product_id"] for p in self.api.get("/api/v1/cart",headers=headers).json()["items"]])
        self.assertIsNone(self.db.collection("carts").find_one({"_id":commerce.cart_key(None,guest)}))
        profile=self.api.patch("/api/v1/auth/me",headers=headers,json={"name":"QA Customer","phone":self.phone})
        self.assertTrue(profile.json()["phone_verified"])
        profile=self.api.patch("/api/v1/auth/me",headers=headers,json={"name":"QA Customer","phone":"+919000000009"})
        self.assertFalse(profile.json()["phone_verified"])

    def test_checkout_needs_an_email_and_keeps_google_addresses(self):
        from app import commerce
        result=self.verify(self.start(phone="+919000000002").json()["challenge_id"],phone="+919000000002")
        headers={"Authorization":"Bearer "+result.json()["token"]}
        user=self.db.collection("users").find_one({"_id":result.json()["user"]["id"]})
        self.api.patch("/api/v1/auth/me",headers=headers,json={"name":"QA Customer","phone":"+919000000002"})
        body=type("Body",(),{"idempotency_key":"x"*24})()
        with self.assertRaises(commerce.HTTPException) as missing:
            commerce.create_order(self.db.collection("users").find_one({"_id":user["_id"]}),body)
        self.assertIn("email",missing.exception.detail)
        bad=self.api.patch("/api/v1/auth/me",headers=headers,json={"name":"QA Customer","phone":"+919000000002","email":"not-an-email"})
        self.assertEqual(bad.status_code,422)
        saved=self.api.patch("/api/v1/auth/me",headers=headers,json={"name":"QA Customer","phone":"+919000000002","email":" Priya@Example.com "})
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual(saved.json()["email"],"priya@example.com");self.assertFalse(saved.json()["email_verified"])
        ident=uuid4().hex
        self.db.collection("users").insert_one({"_id":ident,"google_sub":"google-"+ident,"name":"Google Customer",
            "email":"google@example.com","email_verified":True,"phone":"","created_at":commerce.now()})
        google=commerce.update_profile
        with self.assertRaises(commerce.HTTPException):
            google(self.db.collection("users").find_one({"_id":ident}),type("Body",(),{"name":"Google Customer","phone":"+919000000003","email":"other@example.com"})())
        same=google(self.db.collection("users").find_one({"_id":ident}),type("Body",(),{"name":"Google Customer","phone":"+919000000003","email":"google@example.com"})())
        self.assertEqual(same["email"],"google@example.com");self.assertTrue(same["email_verified"])

    def test_location_lookup_uses_warehouse_allowlist(self):
        self.db.collection("pages").update_one({"_id":"delivery"},{"$set":{"enabled":True,"areas":[{"pincode":"641005","label":"Served area","enabled":True}]}})
        components=[{"types":["country"],"shortText":"IN"},{"types":["postal_code"],"longText":"641005"}]
        response=Mock(raise_for_status=lambda:None,json=lambda:{"id":"test-place","formattedAddress":"QA address","addressComponents":components})
        with patch("app.locations.requests.request",return_value=response) as google:
            body={"place_id":"test-place","session_token":"test-session-token-1234"}
            result=self.api.post("/api/v1/delivery/place",json=body)
            self.assertEqual(result.status_code,200,result.text);self.assertTrue(result.json()["available"])
            self.assertEqual(google.call_args.kwargs["headers"]["X-Goog-FieldMask"],"id,formattedAddress,addressComponents")
            components[1]["longText"]="600001"
            self.assertFalse(self.api.post("/api/v1/delivery/place",json=body).json()["available"])
            components[0]["shortText"]="US"
            self.assertEqual(self.api.post("/api/v1/delivery/place",json=body).status_code,422)
            self.assertEqual(self.api.post("/api/v1/delivery/location",json={"latitude":100,"longitude":0}).status_code,422)

    def test_self_reported_google_phone_does_not_link_accounts(self):
        from app import commerce
        ident=uuid4().hex
        self.db.collection("users").insert_one({"_id":ident,"google_sub":"google-"+ident,
            "name":"Google Customer","email":"test@example.com","phone":self.phone,
            "email_verified":True,"phone_verified":False,"created_at":commerce.now()})
        result=self.verify(self.start().json()["challenge_id"])
        self.assertEqual(result.status_code,200,result.text)
        self.assertNotEqual(result.json()["user"]["id"],ident)
        self.assertEqual(self.db.collection("users").find_one({"_id":ident})["email"],"test@example.com")

    def test_failed_cart_merge_does_not_consume_code_or_create_session(self):
        import secrets
        from fastapi import HTTPException
        challenge=self.start().json()["challenge_id"]
        before=self.db.collection("customer_sessions").count_documents({})
        with patch("app.whatsapp_auth.commerce.merge_guest",side_effect=HTTPException(409,"Cart changed")):
            self.assertEqual(self.verify(challenge,guest=secrets.token_urlsafe(32)).status_code,409)
        self.assertEqual(self.db.collection("customer_sessions").count_documents({}),before)
        self.assertEqual(self.verify(challenge).status_code,200)

    def test_autocomplete_reverse_and_google_failure(self):
        response=Mock(raise_for_status=lambda:None,json=lambda:{"suggestions":[{"placePrediction":{"placeId":"test-place","text":{"text":"QA locality"}}}]})
        with patch("app.locations.requests.request",return_value=response):
            result=self.api.get("/api/v1/delivery/places",params={"q":"locality","session_token":"test-session-token-1234"})
            self.assertEqual(result.json()["items"][0]["place_id"],"test-place")
        response.json=lambda:{"status":"OK","results":[{"place_id":"resolved","formatted_address":"QA address","address_components":[{"types":["country"],"short_name":"IN"},{"types":["postal_code"],"long_name":"641005"}]}]}
        with patch("app.locations.requests.request",return_value=response):
            result=self.api.post("/api/v1/delivery/location",json={"latitude":11,"longitude":77})
            self.assertEqual(result.status_code,200,result.text);self.assertEqual(result.json()["pincode"],"641005")
        with patch("app.locations.requests.request",side_effect=requests.Timeout("private-key")):
            result=self.api.get("/api/v1/delivery/places",params={"q":"locality","session_token":"test-session-token-1234"})
            self.assertEqual(result.status_code,503);self.assertNotIn("private-key",result.text)
