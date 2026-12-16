#!/usr/bin/env python3
"""Loopback map server with isolated persistent account routes."""

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit, quote, parse_qs

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from auth import AccountHandlerMixin, attach_accounts, ThreadingHTTPServer
from game import GameHandlerMixin, attach_game
from game_runner import DshRunner
from admin import AdminHandlerMixin, AdminStore
from world import WorldStore
from auth import AccountError

try:
    from characters import CharacterHandlerMixin, attach_characters
except ImportError as exc:
    if exc.name != "characters":
        raise
    class CharacterHandlerMixin:
        def handle_characters(self):
            return False
    attach_characters = None

PUBLIC_DATA_FILENAMES = ("map.json", "buildings.json", "map-vectors.json")
LOGIN_ASSETS = {"/login.html", "/account.js", "/style.css", "/auth.css", "/favicon.ico"}

PUBLIC_DOC = "AGENT-UPDATES.md"


def resolve_request(root, request_path):
    """Route by whitelist, never by the current working directory."""
    root = Path(root).resolve()
    try:
        decoded = unquote(urlsplit(request_path).path, errors="strict")
    except (ValueError, UnicodeError):
        return None
    if "\\" in decoded or "\0" in decoded or not decoded.startswith("/"):
        return None
    parts = decoded.lstrip("/").split("/") if decoded != "/" else []
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        return None
    if parts and parts[0] == "data":
        if len(parts) != 2 or parts[1] not in PUBLIC_DATA_FILENAMES:
            return None
        base = root / "data"
        target = base / parts[1]
    elif parts and parts[0] == "docs":
        if parts != ["docs", PUBLIC_DOC]:
            return None
        base = root / "docs"
        target = base / PUBLIC_DOC
    else:
        if parts and parts[0] in {"sources", "history", "scripts", "tests", "dist", "node_modules", "game-logs"}:
            return None
        base = root / "public" if (root / "public").is_dir() else root
        if (not parts or parts == ['index.html']) and (base / 'play.html').is_file():
            target = base / 'play.html'
        else:
            target = base.joinpath(*(parts or ["index.html"]))
    base, target = base.resolve(), target.resolve()
    return target if (target == base or base in target.parents) and target.is_file() else None


class MapHandler(AdminHandlerMixin, GameHandlerMixin, CharacterHandlerMixin, AccountHandlerMixin, SimpleHTTPRequestHandler):
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".webp": "image/webp",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".md": "text/plain; charset=utf-8",
    }

    def __init__(self, *args, site_root=ROOT, **kwargs):
        self.site_root = Path(site_root).resolve()
        super().__init__(*args, **kwargs)

    def log_message(self, _format, *_args):
        # Tile/image requests are numerous. Avoid blocking a detached preview on
        # a full terminal pipe; browser diagnostics records resource failures.
        pass

    def log_error(self, format, *args):
        sys.stderr.write("Map HTTP error: " + (format % args) + "\n")

    def do_GET(self):
        if self.handle_admin():
            return
        if self.handle_account():
            return
        if self.handle_characters():
            return
        if self.handle_game():
            return
        if resolve_request(self.site_root, self.path) is None:
            self.send_error(404, "File not found")
            return
        if not self.authorize_static():
            return
        super().do_GET()

    def do_HEAD(self):
        if self.handle_admin():
            return
        if self.handle_account():
            return
        if self.handle_characters():
            return
        if self.handle_game():
            return
        if resolve_request(self.site_root, self.path) is None:
            self.send_error(404, "File not found")
            return
        if not self.authorize_static():
            return
        super().do_HEAD()

    def authorize_static(self):
        path = unquote(urlsplit(self.path).path, errors='strict')
        if path == '/admin.html' or path == '/map.html' and parse_qs(urlsplit(self.path).query).get('admin', [''])[0] == '1':
            try:
                self.server.characters.require_admin(self.current_account())
                return True
            except AccountError as exc:
                self.admin_access_response(exc.status)
                return False
        if path in LOGIN_ASSETS or self.current_account(required=False) is not None:
            return True
        if path == "/" or path.endswith(".html"):
            self.send_response(303)
            self.send_header("Location", "/login.html?next=" + quote(self.path, safe=""))
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.account_response(401, {"error": "请先登录。"})
        return False

    def admin_access_response(self, status):
        message = '请先登录。' if status == 401 else '仅管理员可操作。'
        body = ('''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="darkreader-lock">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="only light">
<title>''' + message + ''' · 徵羽经辞录·天康</title><link rel="stylesheet" href="/style.css">
<style>body{margin:0;background:#f7f7ef;color:#233d34;font-family:serif;min-height:100svh;display:grid;place-items:center}
main{box-sizing:border-box;width:min(420px,calc(100% - 40px));padding:36px 28px;border:1px solid #d7ddcd;background:#fffef9}
h1{font-size:24px;line-height:1.6;margin:0 0 28px;font-weight:500}a{display:inline-block;color:#fff;background:#244b3e;padding:12px 20px;text-decoration:none;border-radius:3px}a:hover{background:#15392e}a:focus-visible{outline:3px solid #a27f48;outline-offset:5px}</style>
<main><h1>''' + message + '''</h1><a href="/">返回游戏</a></main></html>''').encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def translate_path(self, path):
        resolved = resolve_request(self.site_root, path)
        # GET/HEAD have already rejected disallowed requests.
        return str(resolved) if resolved else str(self.site_root / ".not-a-public-file")

    def list_directory(self, _path):
        self.send_error(404, "Directory listing disabled")
        return None

    def end_headers(self):
        path = unquote(urlsplit(self.path).path)
        if not path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store" if path.startswith("/data/") or path.endswith(".html") or path == "/" else "private, no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN" if path == '/map.html' else "DENY")
        if path == '/map.html':
            self.send_header('Content-Security-Policy', "frame-ancestors 'self'")
        super().end_headers()

    def reject_write(self):
        self.close_connection = True
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        body = b'{"error":"Read-only server. Use the authorized local manage.py command."}\n'
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self.handle_admin() and not self.handle_account() and not self.handle_characters() and not self.handle_game():
            self.reject_write()

    do_PUT = do_PATCH = do_DELETE = reject_write


def make_server(root=ROOT, port=8787, database=None, origin="", proxy=False,
                game_worker=False, game_runner=None, game_database=None, game_budget=None, game_budget_approval=None):
    server = ThreadingHTTPServer(("127.0.0.1", port), partial(MapHandler, site_root=Path(root)))
    server.site_root = Path(root).resolve()
    account_database = Path(database or Path(root) / ".accounts" / "accounts.sqlite3")
    attach_accounts(server, account_database, origin, proxy)
    if attach_characters:
        attach_characters(server)
    runner = game_runner or DshRunner(state_root=account_database.parent / 'dsh')
    attach_game(server, database=game_database or account_database.parent / 'game.sqlite3',
                run_agent=runner, owner_username='陆白', daily_budget_cny=game_budget,
                start_worker=False, budget_approval=game_budget_approval)
    server.world = WorldStore(server.game, server.site_root)
    server.characters.places_provider = server.world.catalogue
    server.admin = AdminStore(server.game, server.world)
    server.game.admin = server.admin
    server.game.sync_profile_actors()
    if game_worker:
        server.game_service.start()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--root", type=Path, default=ROOT, help="Project directory, or built dist directory")
    parser.add_argument("--database", type=Path, help="Private account database outside public assets")
    parser.add_argument("--origin", default="", help="Exact public origin for same-origin request validation")
    parser.add_argument("--proxy", action="store_true", help="Trust X-Real-IP from the dedicated loopback nginx")
    parser.add_argument("--game", action="store_true", help="Run the persistent game task worker")
    parser.add_argument("--game-budget", type=float, help="Initialize the daily model budget in CNY")
    parser.add_argument("--game-budget-approval", help="Apply this approved budget once; later administrator settings persist")
    args = parser.parse_args(argv)
    if not resolve_request(args.root, "/"):
        parser.error("The selected root has no public/index.html (or built index.html).")
    try:
        server = make_server(args.root, args.port, args.database, args.origin, args.proxy,
                             game_worker=args.game, game_budget=args.game_budget, game_budget_approval=args.game_budget_approval)
    except OSError as exc:
        parser.exit(2, f"Cannot start local server: {exc}\n")
    print(f"Tiankang map: http://127.0.0.1:{server.server_port}/", flush=True)
    print("Accounts enabled; catalogue updates use scripts/manage.py. Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.game_service.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
