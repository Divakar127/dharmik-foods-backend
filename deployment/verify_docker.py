"""Smoke-test built images using disposable MongoDB; never reads local .env files."""
import json
import secrets
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, stderr=subprocess.STDOUT).strip()


def request(base, path, method="GET", body=None, headers=None, follow_redirects=True):
    payload = None if body is None else json.dumps(body).encode()
    req = Request(base + path, data=payload, method=method,
                  headers={"Content-Type": "application/json", **(headers or {})})
    try:
        response = (urlopen(req, timeout=20) if follow_redirects
                    else build_opener(NoRedirect).open(req, timeout=20))
    except HTTPError as error:
        response = error
    with response:
        return response.status, response.headers, response.read()


def wait_until(check, message, seconds=120):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if check():
                return
        except (OSError, subprocess.CalledProcessError):
            pass
        time.sleep(1)
    raise RuntimeError(message)


def main():
    suffix = secrets.token_hex(5)
    network = "dm-smoke-" + suffix
    names = []
    key = secrets.token_urlsafe(32)
    backend_image = "dharmik-foods-backend:local"
    store_image = "dharmik-foods-storefront:local"
    warehouse_image = "dharmik-foods-warehouse:local"
    docker("network", "create", network)

    def start(role, image, *args):
        name = network + "-" + role
        names.append(name)
        docker("run", "--detach", "--name", name, "--network", network,
               "--network-alias", role, *args, image,
               *(["--replSet", "rs0", "--bind_ip_all"] if role == "mongo" else []))
        return name

    def published(name, port):
        mapping = docker("port", name, str(port)).splitlines()[0]
        return "http://localhost:" + mapping.rsplit(":", 1)[1]

    try:
        mongo = start("mongo", "mongo:7.0")
        wait_until(lambda: docker("exec", mongo, "mongosh", "--quiet", "--eval",
                                   "db.adminCommand({ping:1}).ok") == "1", "Mongo did not start")
        docker("exec", mongo, "mongosh", "--quiet", "--eval",
               'rs.initiate({_id:"rs0",members:[{_id:0,host:"mongo:27017"}]})')
        wait_until(lambda: docker("exec", mongo, "mongosh", "--quiet", "--eval",
                                   "db.hello().isWritablePrimary") == "true", "Mongo primary election failed")
        backend = start("backend", backend_image, "--env", "DATABASE_BACKEND=mongodb",
                        "--env", "MONGODB_URI=mongodb://mongo:27017/?replicaSet=rs0",
                        "--env", "WAREHOUSE_API_KEY=" + key, "--publish", "127.0.0.1::8000")
        api = published(backend, 8000)
        wait_until(lambda: request(api, "/health")[0] == 200, "Backend not ready")
        docker("exec", backend, "python", "-m", "app.seed")
        store = start("storefront", store_image, "--env", "API_URL=http://backend:8000",
                      "--publish", "127.0.0.1::3000")
        warehouse = start("warehouse", warehouse_image, "--env", "API_URL=http://backend:8000",
                          "--env", "WAREHOUSE_API_KEY=" + key, "--env", "STOREFRONT_URL=https://store.example",
                          "--publish", "127.0.0.1::3001")
        shop, staff = published(store, 3000), published(warehouse, 3001)
        for base in (shop, staff):
            wait_until(lambda: request(base, "/api/health")[0] == 200, "Frontend not ready")
        print("PASS: all three servers start in isolated containers")

        for name in (backend, store, warehouse):
            assert docker("exec", name, "id", "-u") != "0", "Runtime must be non-root"
            docker("exec", name, "sh", "-c", "test ! -e /app/.env && test ! -e /app/.env.local")
        print("PASS: runtimes are non-root and do not contain local env files")

        status, _, payload = request(shop, "/api/catalog/products")
        assert status == 200 and json.loads(payload)["total"] > 0, "Catalog proxy failed"
        assert request(shop, "/products")[0] == 200, "Product page failed"
        assert request(shop, "/campaigns/promo-v3/millets.webp")[0] == 200, "Static asset missing"
        status, headers, payload = request(shop, "/api/shop/cart")
        assert status == 200 and "Secure" in headers.get("Set-Cookie", ""), "Production cart cookie failed"
        cart_cookie = headers["Set-Cookie"].split(";", 1)[0]
        cart_version = json.loads(payload)["version"]
        product = json.loads(request(shop, "/api/catalog/products?in_stock=true")[2])["items"][0]
        status, _, payload = request(shop, "/api/shop/cart/items", "PUT",
                                      {"product_id": product["id"], "quantity": 1, "version": cart_version},
                                      {"Origin": shop, "Cookie": cart_cookie})
        assert status == 200, "Cart write through proxy failed: " + payload.decode()
        assert request(shop, "/api/shop/cart/items", "PUT", {}, {"Origin": "https://other.example"})[0] == 403
        print("PASS: catalog rendering, guest cart, secure cookie and origin protection")

        assert request(staff, "/api/warehouse/products")[0] == 401
        status, headers, payload = request(staff, "/api/session", "POST", {"password": key}, {"Origin": staff})
        assert status == 200, "Staff sign-in failed: " + payload.decode()
        assert "Secure" in headers.get("Set-Cookie", "")
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        assert request(staff, "/api/warehouse/products", headers={"Cookie": cookie})[0] == 200
        assert request(staff, "/api/session", "POST", {"password": key}, {"Origin": "https://other.example"})[0] == 403
        # Simulate TLS terminated at Azure ingress while the container receives HTTP.
        status, _, payload = request(staff, "/api/session", "POST", {"password": key},
                                      {"Host": "warehouse.example", "Origin": "https://warehouse.example", "X-Forwarded-Proto": "https"})
        assert status == 200, "Staff HTTPS ingress origin failed: " + payload.decode()
        assert request(staff, "/api/session", "POST", {"password": key},
                       {"Host": "warehouse.example", "Origin": "https://other.example", "X-Forwarded-Proto": "https"})[0] == 403
        status, headers, _ = request(staff, "/store", follow_redirects=False)
        assert status == 307 and headers.get("Location") == "https://store.example/", "Store link must use runtime URL"
        print("PASS: protected staff API, sign-in, secure cookie and HTTPS ingress")

        docker("exec", backend, "python", "-c",
               "from app.experience import UPLOAD_DIR; p=UPLOAD_DIR/'smoke.txt'; p.write_text('ok'); p.unlink()")
        for name in (backend, store, warehouse):
            wait_until(lambda: json.loads(docker("inspect", "--format", "{{json .State.Health.Status}}", name)) == "healthy",
                       "Docker health check failed", seconds=90)
        print("PASS: upload directory permissions and Docker health checks")
    finally:
        for name in reversed(names):
            subprocess.run(["docker", "rm", "--force", "--volumes", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["docker", "network", "rm", network], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("Removed disposable containers and network; existing services were untouched.")


if __name__ == "__main__":
    main()
