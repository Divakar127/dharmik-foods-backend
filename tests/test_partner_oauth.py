"""Partner OAuth for connector screens (Claude.ai, ChatGPT), end to end over HTTP.

Runs the flow a connector runs: discovery, dynamic registration, /authorize,
the Dharmik sign-in page, code exchange with PKCE, MCP calls with the access
token, refresh rotation and revocation. Uses disposable QA Mongo collections.
"""
import base64
import hashlib
import secrets
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import test_remote_mcp as base
from test_remote_mcp import live, payload

REDIRECT = "https://claude.ai/api/mcp/auth_callback"


class PartnerOAuthTests(base.RemoteMCPTests):
    # The inherited remote MCP tests already run in their own module.
    test_requires_a_valid_key_and_advertises_metadata = None
    test_scoped_writes_are_versioned_audited_and_published = None
    test_pricing_validation_and_shopper_view = None
    test_revoked_keys_suspended_clients_and_rate_limits = None
    test_staff_client_management_never_returns_key_hashes = None

    async def register(self, name="QA Claude"):
        response = await self.http.post("/register", json={
            "redirect_uris": [REDIRECT], "client_name": name, "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["client_id"]

    async def start(self, app_id, state="xyz", scope=None):
        """Begin authorization; returns (sign-in path, PKCE verifier)."""
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {"response_type": "code", "client_id": app_id, "redirect_uri": REDIRECT, "code_challenge": challenge,
                  "code_challenge_method": "S256", "state": state, "resource": f"{self.settings.public_api_url}/mcp"}
        if scope:
            params["scope"] = scope
        response = await self.http.get("/authorize", params=params)
        self.assertEqual(response.status_code, 302, response.text)
        location = urlparse(response.headers["location"])
        self.assertEqual(location.path, "/oauth/partner/sign-in")
        return f"{location.path}?{location.query}", verifier

    async def approve_with_key(self, sign_in, key, origin=None):
        """Post the key form the way a browser does: with the Origin header the sign-in page's policy allows."""
        request = parse_qs(urlparse(sign_in).query)["request"][0]
        page = await self.http.get(sign_in)
        self.assertEqual(page.headers.get("referrer-policy"), "same-origin")
        headers = {"Origin": origin or self.settings.public_api_url, "Sec-Fetch-Site": "same-origin"}
        return await self.http.post("/oauth/partner/sign-in", data={"request": request, "action": "approve", "key": key}, headers=headers)

    def code_from(self, response, state="xyz"):
        self.assertEqual(response.status_code, 303, response.text)
        location = response.headers["location"]
        self.assertTrue(location.startswith(REDIRECT + "?"), location)
        query = parse_qs(urlparse(location).query)
        self.assertEqual(query["state"], [state])
        return query["code"][0]

    async def exchange(self, app_id, code, verifier):
        return await self.http.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                                                    "client_id": app_id, "code_verifier": verifier})

    async def connected(self, scopes=("catalog:read", "inventory:write")):
        """A partner, a key, and an OAuth connection approved with that key."""
        client, key = await self.new_client(list(scopes))
        app_id = await self.register()
        sign_in, verifier = await self.start(app_id)
        code = self.code_from(await self.approve_with_key(sign_in, key["key"]))
        tokens = await self.exchange(app_id, code, verifier)
        self.assertEqual(tokens.status_code, 200, tokens.text)
        return client, key, app_id, tokens.json()

    @live
    async def test_connector_flow_with_key_approval_refresh_and_scope_changes(self):
        metadata = (await self.http.get("/.well-known/oauth-authorization-server")).json()
        self.assertIn("S256", metadata["code_challenge_methods_supported"])
        self.assertTrue(metadata["registration_endpoint"].endswith("/register"))
        self.assertTrue(metadata["revocation_endpoint"].endswith("/revoke"))
        resource = (await self.http.get("/.well-known/oauth-protected-resource/mcp")).json()
        self.assertEqual(resource["authorization_servers"][0].rstrip("/"), self.settings.public_api_url)

        client, key = await self.new_client(["catalog:read", "inventory:write"])
        app_id = await self.register()
        sign_in, verifier = await self.start(app_id)

        page = await self.http.get(sign_in)
        self.assertEqual(page.status_code, 200)
        self.assertIn("QA Claude wants to connect", page.text)
        self.assertIn("<strong>claude.ai</strong>", page.text)
        self.assertEqual(page.headers["x-frame-options"], "DENY")
        self.assertIn("frame-ancestors 'none'", page.headers["content-security-policy"])
        self.assertEqual(page.headers["cache-control"], "no-store")

        wrong = await self.approve_with_key(sign_in, "dmk_" + "x" * 43)
        self.assertEqual(wrong.status_code, 401)
        self.assertIn("4 attempts left", wrong.text)
        code = self.code_from(await self.approve_with_key(sign_in, key["key"]))
        self.assertTrue(code.startswith("dmc_"))
        self.assertEqual((await self.http.get(sign_in)).status_code, 400, "a sign-in link works once")

        bad_verifier = await self.exchange(app_id, code, secrets.token_urlsafe(48))
        self.assertEqual(bad_verifier.status_code, 400, "PKCE: the code is useless without the app's verifier")
        tokens = await self.exchange(app_id, code, verifier)
        self.assertEqual(tokens.status_code, 200, tokens.text)
        body = tokens.json()
        self.assertTrue(body["access_token"].startswith("dma_"))
        self.assertTrue(body["refresh_token"].startswith("dmr_"))
        self.assertEqual(sorted(body["scope"].split()), ["catalog:read", "inventory:write"])
        self.assertEqual((await self.exchange(app_id, code, verifier)).status_code, 400)

        async with self.connect(body["access_token"]) as session:
            who = payload(await session.call_tool("whoami", {}))
            self.assertEqual(who["client_id"], client["id"])
            self.assertEqual(sorted(who["scopes"]), ["catalog:read", "inventory:write"])
            denied = await session.call_tool("update_price", {"product_id": 1, "version": 1, "price": "10"})
            self.assertTrue(denied.is_error)

        status, connections = await self.staff("GET", f"api-clients/{client['id']}/connections")
        self.assertEqual(status, 200)
        self.assertEqual(len(connections["items"]), 1)
        self.assertEqual(connections["items"][0]["app_name"], "QA Claude")
        self.assertTrue(connections["items"][0]["via"].startswith("key dmk_"))
        status, log = await self.staff("GET", f"api-activity?client_id={client['id']}")
        self.assertIn("connect_app", [item["tool"] for item in log["items"]])

        # Narrowing the partner's scopes applies to existing connections at once.
        status, current = await self.staff("GET", f"api-clients/{client['id']}")
        status, _ = await self.staff("PATCH", f"api-clients/{client['id']}", {"version": current["version"], "scopes": ["catalog:read"]})
        self.assertEqual(status, 200)
        async with self.connect(body["access_token"]) as session:
            self.assertEqual(payload(await session.call_tool("whoami", {}))["scopes"], ["catalog:read"])

        # Refresh rotates both tokens.
        refreshed = await self.http.post("/token", data={"grant_type": "refresh_token", "refresh_token": body["refresh_token"], "client_id": app_id})
        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        fresh = refreshed.json()
        self.assertNotEqual(fresh["access_token"], body["access_token"])
        self.assertEqual(await self.status_with(body["access_token"]), 401)
        self.assertEqual(await self.status_with(fresh["access_token"]), 200)
        reused = await self.http.post("/token", data={"grant_type": "refresh_token", "refresh_token": body["refresh_token"], "client_id": app_id})
        self.assertEqual(reused.status_code, 400)

        # Revoking the key that approved the connection ends the connection.
        status, _ = await self.staff("DELETE", f"api-clients/{client['id']}/keys/{key['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(await self.status_with(fresh["access_token"]), 401)

    @live
    async def test_denial_revocation_suspension_and_page_guards(self):
        client, key, app_id, tokens = await self.connected()
        self.assertEqual(await self.status_with(tokens["access_token"]), 200)

        status, connections = await self.staff("GET", f"api-clients/{client['id']}/connections")
        grant = connections["items"][0]["id"]
        status, _ = await self.staff("DELETE", f"api-clients/{client['id']}/connections/{grant}")
        self.assertEqual(status, 200)
        self.assertEqual(await self.status_with(tokens["access_token"]), 401)
        refreshed = await self.http.post("/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": app_id})
        self.assertEqual(refreshed.status_code, 400)

        # The app can revoke its own tokens.
        client2, key2, app2, tokens2 = await self.connected()
        revoke = await self.http.post("/revoke", data={"token": tokens2["refresh_token"], "client_id": app2, "client_secret": ""})
        self.assertEqual(revoke.status_code, 200, revoke.text)
        self.assertEqual(await self.status_with(tokens2["access_token"]), 401)

        # Suspending the partner blocks its connections.
        client3, key3, app3, tokens3 = await self.connected()
        status, current = await self.staff("GET", f"api-clients/{client3['id']}")
        await self.staff("PATCH", f"api-clients/{client3['id']}", {"version": current["version"], "status": "suspended"})
        self.assertEqual(await self.status_with(tokens3["access_token"]), 401)

        # Cancel returns access_denied to the app.
        sign_in, _ = await self.start(app_id, state="s2")
        request = parse_qs(urlparse(sign_in).query)["request"][0]
        cancelled = await self.http.post("/oauth/partner/sign-in", data={"request": request, "action": "deny"})
        self.assertEqual(cancelled.status_code, 303)
        query = parse_qs(urlparse(cancelled.headers["location"]).query)
        self.assertEqual(query["error"], ["access_denied"])
        self.assertEqual(query["state"], ["s2"])

        # Cross-site posts, unknown links, wrong resources and too many key attempts are refused.
        sign_in, _ = await self.start(app_id)
        request = parse_qs(urlparse(sign_in).query)["request"][0]
        cross = await self.http.post("/oauth/partner/sign-in", data={"request": request, "key": key["key"]},
                                     headers={"Origin": "https://evil.example"})
        self.assertEqual(cross.status_code, 403)
        # "Origin: null" (a page under no-referrer) passes only when the browser marks the post same-origin.
        opaque = await self.http.post("/oauth/partner/sign-in", data={"request": request, "key": key["key"]},
                                      headers={"Origin": "null", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(opaque.status_code, 403)
        self.assertEqual((await self.http.get("/oauth/partner/sign-in?request=nope")).status_code, 400)
        for _ in range(5):
            last = await self.approve_with_key(sign_in, "dmk_" + "y" * 43)
        self.assertIn("Too many attempts", last.text)
        self.assertEqual((await self.approve_with_key(sign_in, key3["key"])).status_code, 400)

        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        wrong_resource = await self.http.get("/authorize", params={
            "response_type": "code", "client_id": app_id, "redirect_uri": REDIRECT, "code_challenge": challenge,
            "code_challenge_method": "S256", "state": "r", "resource": "https://elsewhere.example/mcp"})
        self.assertIn("invalid_target", wrong_resource.headers.get("location", wrong_resource.text))
        unregistered = await self.http.get("/authorize", params={
            "response_type": "code", "client_id": app_id, "redirect_uri": "https://evil.example/cb", "code_challenge": challenge,
            "code_challenge_method": "S256", "state": "r"})
        self.assertEqual(unregistered.status_code, 400)

        # Apps can only register redirects on approved connector hosts or the user's own machine.
        for uri, status in (("https://evil.example/cb", 400), ("https://claude.ai.evil.example/cb", 400), ("http://claude.ai/cb", 400),
                            ("https://chatgpt.com/connector_platform_oauth_redirect", 201), ("http://127.0.0.1:33418/callback", 201)):
            registered = await self.http.post("/register", json={"redirect_uris": [uri], "client_name": "QA", "token_endpoint_auth_method": "none"})
            self.assertEqual(registered.status_code, status, (uri, registered.text))

        # Requested scopes are capped by the partner's scopes.
        client4, key4 = await self.new_client(["catalog:read"])
        sign_in, verifier = await self.start(app_id, scope="catalog:read pricing:write")
        code = self.code_from(await self.approve_with_key(sign_in, key4["key"]))
        self.assertEqual((await self.exchange(app_id, code, verifier)).json()["scope"], "catalog:read")

    @live
    async def test_google_sign_in_links_to_partner_by_email(self):
        from app import commerce, partner_oauth
        app_id = await self.register("QA ChatGPT")
        sign_in, verifier = await self.start(app_id)
        request = parse_qs(urlparse(sign_in).query)["request"][0]
        self.assertEqual((await self.http.get(f"/oauth/partner/google?request={request}")).status_code, 404, "off by default")
        self.assertNotIn("Continue with Google", (await self.http.get(sign_in)).text)

        email = f"qa-{uuid4().hex[:8]}@partner.example"
        client, key = await self.new_client(["catalog:read"], sign_in_emails=[email.upper(), email])
        self.assertEqual(client["sign_in_emails"], [email])
        status, clash = await self.staff("POST", "api-clients", {"name": "QA clash", "sign_in_emails": [email]})
        self.assertEqual(status, 409, clash)

        with mock.patch.object(self.settings, "partner_google_sign_in", True), \
                mock.patch.object(commerce, "google_configured", return_value=True), \
                mock.patch.object(self.settings, "google_client_id", "qa-client"):
            self.assertIn("Continue with Google", (await self.http.get(sign_in)).text)
            started = await self.http.get(f"/oauth/partner/google?request={request}")
            self.assertEqual(started.status_code, 303)
            google = parse_qs(urlparse(started.headers["location"]).query)
            self.assertEqual(google["redirect_uri"], [f"{self.settings.public_api_url}/oauth/partner/google/callback"])
            state = google["state"][0]

            # A partner state is never accepted by the shopper Google callback.
            with mock.patch.object(commerce, "verify_google", return_value={"email": email, "sub": "1", "email_verified": True}):
                with self.assertRaises(Exception):
                    commerce.google_finish(state, "code")

            with mock.patch.object(commerce, "verify_google", return_value={"email": "stranger@else.example", "sub": "2"}) as verify:
                denied = await self.http.get(f"/oauth/partner/google/callback?state={state}&code=c")
            self.assertEqual(denied.status_code, 403)
            self.assertIn("not linked to an active Dharmik Foods partner", denied.text)
            self.assertEqual(verify.call_args.kwargs["redirect_uri"], partner_oauth.google_redirect_uri())

            started = await self.http.get(f"/oauth/partner/google?request={request}")
            state = parse_qs(urlparse(started.headers["location"]).query)["state"][0]
            with mock.patch.object(commerce, "verify_google", return_value={"email": email.upper(), "sub": "3"}):
                finished = await self.http.get(f"/oauth/partner/google/callback?state={state}&code=c")
            code = self.code_from(finished)
            replay = await self.http.get(f"/oauth/partner/google/callback?state={state}&code=c")
            self.assertEqual(replay.status_code, 400)

        tokens = await self.exchange(app_id, code, verifier)
        self.assertEqual(tokens.status_code, 200, tokens.text)
        async with self.connect(tokens.json()["access_token"]) as session:
            self.assertEqual(payload(await session.call_tool("whoami", {}))["client_id"], client["id"])
        status, connections = await self.staff("GET", f"api-clients/{client['id']}/connections")
        self.assertEqual(connections["items"][0]["via"], f"Google {email}")


if __name__ == "__main__":
    unittest.main()
