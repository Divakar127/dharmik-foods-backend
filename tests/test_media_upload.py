"""Agent image uploads, end to end over MCP and the one-time link, using disposable QA Mongo collections."""
import base64
import io
import socket
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from PIL import Image

from tests import test_remote_mcp as remote
from tests.test_remote_mcp import error_text, live, payload


def picture(fmt="PNG", mode="RGB", colour=(200, 40, 40), size=(60, 40)):
    out = io.BytesIO()
    Image.new(mode, size, colour).save(out, fmt)
    return out.getvalue()


def resolves_to(*addresses):
    rows = [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 443)) for a in addresses]
    return mock.patch("app.media_upload.socket.getaddrinfo", return_value=rows)


class Reply:
    def __init__(self, status=200, body=b"", location=None):
        self.status, self.body, self.headers = status, body, {"Location": location} if location else {}

    def stream(self, size):
        yield from (self.body[i:i + size] for i in range(0, len(self.body), size))

    def close(self):
        pass


class LinkTests(unittest.TestCase):
    """No database needed."""
    def test_private_addresses_are_refused(self):
        from app import media_upload
        for address in ("127.0.0.1", "10.0.0.4", "169.254.169.254", "192.168.1.2", "100.64.0.1", "::1", "fd00::1", "::ffff:10.0.0.1", "64:ff9b::a00:1", "224.0.0.1"):
            with self.subTest(address), resolves_to(address), self.assertRaises(HTTPException):
                media_upload.public_address("images.example")
        with resolves_to("93.184.215.14", "10.0.0.4"), self.assertRaises(HTTPException):
            media_upload.public_address("images.example")
        with resolves_to("93.184.215.14"):
            self.assertEqual(media_upload.public_address("images.example"), "93.184.215.14")

    def test_azure_host_service_is_refused(self):
        from app import media_upload
        with resolves_to("168.63.129.16"), self.assertRaises(HTTPException):
            media_upload.public_address("images.example")

    def test_only_plain_https_links(self):
        from app import media_upload
        for url in ("http://a.example/x.png", "file:///etc/passwd", "https://u:p@a.example/x", "https://a.example:8443/x", "https://a.example/x y", "https://", "https://a.example:bad/x"):
            with self.subTest(url), self.assertRaises(HTTPException) as caught:
                media_upload.fetch(url)
            self.assertEqual(caught.exception.status_code, 422)

    def test_redirects_are_checked_and_size_is_limited(self):
        from app import experience, media_upload
        request = "app.media_upload.urllib3.HTTPSConnectionPool.request"
        with resolves_to("93.184.215.14"):
            with mock.patch(request, return_value=Reply(302, location="http://127.0.0.1/admin")), self.assertRaises(HTTPException):
                media_upload.fetch("https://a.example/x.png")
            with mock.patch(request, side_effect=[Reply(302, location="/real.png"), Reply(body=b"ok")]) as calls:
                self.assertEqual(media_upload.fetch("https://a.example/x.png"), b"ok")
                self.assertEqual(calls.call_args.args[1], "/real.png")
            with mock.patch(request, return_value=Reply(302, location="/again")), self.assertRaises(HTTPException):
                media_upload.fetch("https://a.example/x.png")
            with mock.patch(request, return_value=Reply(body=b"0" * (experience.MAX_UPLOAD + 1))), self.assertRaises(HTTPException) as caught:
                media_upload.fetch("https://a.example/x.png")
            self.assertEqual(caught.exception.status_code, 413)

    def test_transparent_pictures_get_a_white_background(self):
        from app.experience import convert_image
        clear = convert_image(picture(mode="RGBA", colour=(0, 0, 0, 0)))
        self.assertGreater(min(Image.open(io.BytesIO(clear)).getpixel((5, 5))), 245)
        solid = Image.open(io.BytesIO(convert_image(picture("JPEG")))).getpixel((5, 5))
        self.assertGreater(solid[0], 180)
        self.assertLess(solid[1], 70)


class AgentUploadTests(unittest.IsolatedAsyncioTestCase):
    setUpClass, cleanup = remote.RemoteMCPTests.__dict__["setUpClass"], remote.RemoteMCPTests.__dict__["cleanup"]
    staff, new_client, connect = remote.RemoteMCPTests.staff, remote.RemoteMCPTests.new_client, remote.RemoteMCPTests.connect

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for patch in (mock.patch("app.experience.UPLOAD_DIR", self.folder), mock.patch.object(self.settings, "media_storage", "local"),
                      mock.patch.object(self.settings, "public_api_url", "http://localhost:8000")):
            patch.start()
            self.addCleanup(patch.stop)

    @live
    async def test_every_way_to_upload(self):
        client, key = await self.new_client(["catalog:read", "products:write", "media:write"])
        async with self.connect(key["key"]) as session:
            tools = {t.name: t for t in (await session.list_tools()).tools}
            tool = tools["upload_image"].model_dump(by_alias=True)
            self.assertEqual(tool["_meta"]["openai/fileParams"], ["image"])
            schema = tool.get("inputSchema") or tool["input_schema"]
            shape = schema["$defs"][schema["properties"]["image"]["$ref"].split("/")[-1]]
            self.assertEqual(set(shape["properties"]), {"download_url", "file_id", "mime_type", "file_name"})
            self.assertEqual(set(shape["required"]), {"download_url", "file_id"})
            self.assertTrue(all(field["type"] == "string" for field in shape["properties"].values()))

            # ChatGPT hands over a file link; other agents may give a public link.
            with mock.patch("app.media_upload.fetch", return_value=picture()) as fetch:
                first = payload(await session.call_tool("upload_image", {"image": {"download_url": "https://files.example/abc", "file_id": "file_1", "mime_type": "image/png"}}))
                fetch.assert_called_once_with("https://files.example/abc")
                second = payload(await session.call_tool("import_image_from_url", {"image_url": "https://a.example/x.png"}))
            third = payload(await session.call_tool("upload_image_data", {"image_base64": "data:image/png;base64," + base64.b64encode(picture()).decode()}))
            for saved in (first, second, third):
                self.assertRegex(saved["url"], r"^/media/[a-f0-9]{32}\.webp$")
                self.assertTrue((self.folder / saved["url"].split("/")[-1]).exists())
                record = self.db.collection("media").find_one({"url": saved["url"]})
                self.assertEqual(record["actor"], f"api:{client['id']}")

            # One-time link: a bad file can be retried, a good one closes the link.
            link = payload(await session.call_tool("create_image_upload", {}))
            path = link["upload_url"].removeprefix("http://localhost:8000")
            self.assertEqual(payload(await session.call_tool("get_uploaded_image", {"upload_id": link["upload_id"]}))["status"], "waiting")
            shown = await self.http.get(path)
            self.assertEqual(shown.status_code, 200)
            self.assertIn("no-store", shown.headers["cache-control"])
            self.assertEqual((await self.http.put(path, content=b"not an image")).status_code, 422)
            self.assertEqual((await self.http.put(path, content=b"")).status_code, 422)
            self.assertEqual((await self.http.post(path, files={"file": picture()})).status_code, 415)
            self.assertEqual((await self.http.put(path, content=b"0" * (8 * 1024 * 1024 + 1))).status_code, 413)
            sent = await self.http.put(path, content=picture())
            self.assertEqual(sent.status_code, 201, sent.text)
            self.assertEqual((await self.http.put(path, content=picture())).status_code, 410)
            self.assertEqual((await self.http.get(path)).status_code, 410)
            done = payload(await session.call_tool("get_uploaded_image", {"upload_id": link["upload_id"]}))
            self.assertEqual((done["status"], done["url"]), ("done", sent.json()["url"]))
            self.assertEqual(self.db.collection("media").find_one({"url": done["url"]})["actor"], f"api:{client['id']}")

            # The returned url goes straight into the product tool.
            made = payload(await session.call_tool("create_product", {"product": dict(
                name="QA picture ragi", description="Food for the image upload regression test.", price="99", category="Grains & millets",
                collection="Balanced eating", pack_size="500 g", ingredients="Ragi", allergens="None", storage="Cool and dry", origin="India",
                image_url=done["url"], gallery_images=[first["url"]])}))
            self.assertEqual((made["image_url"], made["gallery_images"]), (done["url"], [first["url"]]))

        _, other_key = await self.new_client(["media:write"])
        async with self.connect(other_key["key"]) as other:
            self.assertIn("404", error_text(await other.call_tool("get_uploaded_image", {"upload_id": link["upload_id"]})))

    @live
    async def test_permission_expiry_and_storage_guard(self):
        _, plain = await self.new_client(["catalog:read", "products:write"])
        async with self.connect(plain["key"]) as session:
            self.assertIn("media:write", error_text(await session.call_tool("create_image_upload", {})))
        _, key = await self.new_client(["media:write"])
        async with self.connect(key["key"]) as session:
            self.assertIn("base64", error_text(await session.call_tool("upload_image_data", {"image_base64": "!" * 40})))
            link = payload(await session.call_tool("create_image_upload", {}))
            path = link["upload_url"].removeprefix("http://localhost:8000")
            from app import media_upload
            self.db.collection("media_uploads").update_one({"upload_id": link["upload_id"]}, {"$set": {"expires_at": media_upload.now() - timedelta(minutes=1)}})
            self.assertEqual((await self.http.put(path, content=picture())).status_code, 410)
            self.assertEqual(payload(await session.call_tool("get_uploaded_image", {"upload_id": link["upload_id"]}))["status"], "expired")
            self.assertEqual((await self.http.put("/api/v1/media/uploads/" + "x" * 43, content=picture())).status_code, 410)
            # A hosted server without permanent storage must say so, not hand out links that will break.
            with mock.patch.object(self.settings, "public_api_url", "https://api.example"):
                self.assertIn("Permanent image storage", error_text(await session.call_tool("create_image_upload", {})))
                self.assertIn("Permanent image storage", error_text(await session.call_tool("import_image_from_url", {"image_url": "https://a.example/x.png"})))


if __name__ == "__main__":
    unittest.main()
