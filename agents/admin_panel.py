"""Minimal stdlib-only, mobile-friendly local admin panel.

The panel is secondary to the core agent.  It reads/writes the same JSON
stores as the CLI, binds to localhost by default, never accepts passwords
or raw platform tokens, and never fakes external publishing/marketing.
"""

from __future__ import annotations

import html
import hmac
import os
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import config
from agents.common import read_json
from agents.editorial import EditorialStore
from agents.marketing import destination_status, enqueue_marketing, load_outbox, load_settings, save_settings
from agents.pipeline import output_paths


def _esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


class AdminApp:
    def __init__(self, output_dir: str | Path | None = None, *, admin_token: str | None = None) -> None:
        self.paths = output_paths(output_dir)
        self.paths["dir"].mkdir(parents=True, exist_ok=True)
        self.store = EditorialStore(self.paths["articles"], self.paths["published"], self.paths["audit"])
        self.admin_token = admin_token if admin_token is not None else os.environ.get("NOVAPRESS_ADMIN_TOKEN", "")
        self.csrf_token = secrets.token_urlsafe(24)
        self._session_token = secrets.token_urlsafe(32)

    # -- auth -------------------------------------------------------------
    def _authenticated(self, headers: dict[str, str]) -> bool:
        if not self.admin_token:
            return True
        lowered = {key.casefold(): value for key, value in headers.items()}
        if hmac.compare_digest(lowered.get("x-admin-token", ""), self.admin_token):
            return True
        cookie = lowered.get("cookie", "")
        return f"novapress_admin={self._session_token}" in cookie

    def _login_page(self, message: str = "") -> tuple[int, dict[str, str], str]:
        body = self._page(
            "Admin login",
            f"""
            <h1>NovaPress AI Admin</h1>
            <p>{_esc(message)}</p>
            <form method="post" action="/login">
              <label>Admin token <input type="password" name="token" autocomplete="current-password" required></label>
              <button type="submit">Log in</button>
            </form>
            <p class="muted">Set NOVAPRESS_ADMIN_TOKEN in the environment before exposing this panel beyond localhost.</p>
            """,
            authenticated=False,
        )
        return 401, {"Content-Type": "text/html; charset=utf-8"}, body

    # -- rendering --------------------------------------------------------
    def _page(self, title: str, content: str, *, authenticated: bool = True) -> str:
        nav = ""
        if authenticated:
            nav = """
            <nav>
              <a href="/">Dashboard</a><a href="/articles">Articles</a>
              <a href="/sources">Sources</a><a href="/settings">Destinations</a>
              <a href="/marketing">Marketing outbox</a>
            </nav>
            """
        return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} · NovaPress AI</title>
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,sans-serif;margin:0;background:#f6f7f9;color:#17202a}}
header{{background:#102a43;color:white;padding:14px 18px}} header strong{{font-size:20px}}
nav{{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}} nav a{{color:white;text-decoration:none;border:1px solid #ffffff66;padding:6px 9px;border-radius:999px}}
main{{max-width:980px;margin:0 auto;padding:18px}} .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}}
.card{{background:white;border:1px solid #d9e2ec;border-radius:14px;padding:14px;margin:12px 0;box-shadow:0 1px 3px #00000012}}
.big{{font-size:32px;font-weight:750}} .muted{{color:#627d98}} .badge{{display:inline-block;background:#e0e7ff;border-radius:999px;padding:2px 8px;font-size:13px}}
button{{border:0;border-radius:9px;padding:9px 12px;margin:4px 4px 4px 0;background:#14532d;color:white;cursor:pointer}}
button.reject{{background:#991b1b}} button.hold{{background:#92400e}} button.publish{{background:#1d4ed8}}
input,select,textarea{{box-sizing:border-box;width:100%;padding:10px;margin:5px 0 12px;border:1px solid #bcccdc;border-radius:9px}}
label{{font-weight:650}} table{{width:100%;border-collapse:collapse}} th,td{{text-align:left;padding:8px;border-bottom:1px solid #e5e7eb;vertical-align:top}}
code{{background:#eef2f7;padding:1px 5px;border-radius:5px}} @media(max-width:640px){{main{{padding:12px}} th,td{{padding:6px}}}}
</style></head><body><header><strong>NovaPress AI</strong><div>Editor-first local admin</div>{nav}</header>
<main>{content}</main></body></html>"""

    def _counts(self) -> dict[str, int]:
        def count(path: Path) -> int:
            data = read_json(path, default=[])
            return len(data) if isinstance(data, list) else 0

        articles = self.store.load_articles()
        return {
            "collected": count(self.paths["news"]),
            "analyzed": count(self.paths["analyzed"]),
            "drafts": len(articles),
            "editor_review": sum(1 for item in articles if item.get("state") == "editor_review"),
            "quality_hold": sum(1 for item in articles if item.get("state") == "quality_hold"),
            "approved": sum(1 for item in articles if item.get("state") == "approved"),
            "scheduled": sum(1 for item in articles if item.get("state") == "scheduled"),
            "published": len(self.store.load_published(active_only=True)),
            "outbox": len(load_outbox(self.paths["outbox"])),
        }

    def _dashboard(self) -> str:
        counts = self._counts()
        cards = "".join(
            f'<section class="card"><div class="big">{value}</div><div>{_esc(label.replace("_", " ").title())}</div></section>'
            for label, value in counts.items()
        )
        return self._page(
            "Dashboard",
            f"""
            <h1>Dashboard</h1>
            <p class="muted">Core agent first: collect → analyze → SEO draft → quality gate → manual approval → local publish/outbox. Nothing is auto-published.</p>
            <div class="grid">{cards}</div>
            <section class="card"><h2>Next actions</h2>
            <p>Review drafts in <a href="/articles">Articles</a>. Configure Blogspot/marketing destinations later in <a href="/settings">Destinations</a>; credentials are environment/OAuth only.</p></section>
            """,
        )

    def _articles_page(self, state: str = "") -> str:
        items = self.store.list_queue(state=state or None)
        rows = []
        for item in items:
            article_id = quote(str(item.get("id") or ""), safe="")
            rows.append(
                f"""<tr><td><a href="/article?id={article_id}">{_esc(item.get('title'))}</a><br>
                <span class="muted">{_esc(item.get('category'))} · {_esc(item.get('source'))}</span></td>
                <td><span class="badge">{_esc(item.get('state'))}</span><br>{_esc(', '.join(item.get('review_flags') or []))}</td></tr>"""
            )
        return self._page(
            "Articles",
            f"""
            <h1>Article queue</h1>
            <form method="get" action="/articles"><label>State
              <select name="state"><option value="">All</option>
              {''.join(f'<option value="{s}" {"selected" if state == s else ""}>{s}</option>' for s in ('editor_review','quality_hold','approved','scheduled','published','archived','retracted'))}
              </select></label><button type="submit">Filter</button></form>
            <section class="card"><table><tr><th>Article</th><th>State / flags</th></tr>{''.join(rows) or '<tr><td colspan="2">No articles yet. Run the demo or pipeline.</td></tr>'}</table></section>
            """,
        )

    def _article_page(self, article_id: str) -> tuple[int, str]:
        articles = self.store.load_articles()
        article = next((item for item in articles if str(item.get("id")) == article_id or str(item.get("slug")) == article_id), None)
        if not article:
            return 404, self._page("Not found", "<h1>Article not found</h1>")
        quality = article.get("quality") or {}
        failures = ", ".join(quality.get("failures") or []) or "none"
        warnings = ", ".join(quality.get("warnings") or []) or "none"
        destinations = "".join(
            f'<label><input type="checkbox" name="destination" value="{name}" style="width:auto"> {name}</label><br>'
            for name in ("blogger", "facebook", "x", "instagram", "threads", "medium")
        )
        action = f"/articles/{quote(str(article.get('id')), safe='')}"
        content = f"""
        <h1>{_esc(article.get('title'))}</h1>
        <p><span class="badge">{_esc(article.get('state'))}</span> {_esc(article.get('category'))} · {_esc(article.get('source'))}</p>
        <section class="card"><h2>SEO</h2><p><strong>Meta:</strong> {_esc(article.get('meta_description'))}</p>
        <p><strong>Slug:</strong> <code>{_esc(article.get('slug'))}</code></p>
        <p><strong>Tags:</strong> {_esc(', '.join(article.get('tags') or []))}</p>
        <p><strong>Quality failures:</strong> {_esc(failures)}<br><strong>Warnings:</strong> {_esc(warnings)}</p></section>
        <section class="card"><h2>Draft</h2><pre style="white-space:pre-wrap;font:inherit">{_esc(article.get('article'))}</pre>
        <p>{_esc(article.get('attribution'))}: <a href="{_esc(article.get('canonical_url'))}">{_esc(article.get('canonical_url'))}</a></p></section>
        <section class="card"><h2>Image prompts</h2>
        <p><strong>Featured:</strong> {_esc((article.get('image') or {}).get('featured_image_prompt'))}</p>
        <p><strong>Social:</strong> {_esc((article.get('image') or {}).get('social_thumbnail_prompt'))}</p>
        <p><strong>Alt:</strong> {_esc((article.get('image') or {}).get('alt_text'))}</p></section>
        <section class="card"><h2>Editor actions</h2>
          <form method="post" action="{action}/approve"><input type="hidden" name="csrf" value="{self.csrf_token}">
          <label>Reason <input name="reason"></label><button type="submit">Approve</button></form>
          <form method="post" action="{action}/hold"><input type="hidden" name="csrf" value="{self.csrf_token}">
          <label>Reason <input name="reason"></label><button class="hold" type="submit">Hold</button></form>
          <form method="post" action="{action}/reject"><input type="hidden" name="csrf" value="{self.csrf_token}">
          <label>Reason <input name="reason"></label><button class="reject" type="submit">Reject</button></form>
          <form method="post" action="{action}/publish"><input type="hidden" name="csrf" value="{self.csrf_token}">
          <button class="publish" type="submit">Publish locally</button></form>
        </section>
        <section class="card"><h2>Marketing outbox</h2>
          <form method="post" action="{action}/marketing"><input type="hidden" name="csrf" value="{self.csrf_token}">
          {destinations}<button type="submit">Queue locally</button></form>
          <p class="muted">Queueing records intent only. It does not post externally.</p></section>
        """
        return 200, self._page(str(article.get("title") or "Article"), content)

    def _sources_page(self) -> str:
        health = read_json(self.paths["health"], default={})
        records = health.get("sources", []) if isinstance(health, dict) else []
        rows = "".join(
            f"<tr><td>{_esc(item.get('name'))}</td><td>{_esc(item.get('category'))}</td>"
            f"<td><span class='badge'>{_esc(item.get('status'))}</span></td>"
            f"<td>{_esc(item.get('entries_kept', 0))}/{_esc(item.get('entries_seen', 0))}</td>"
            f"<td>{_esc(item.get('error') or '')}</td></tr>"
            for item in records
        )
        errors = health.get("registry_errors", []) if isinstance(health, dict) else []
        return self._page(
            "Sources",
            f"""<h1>Source / feed health</h1>
            <section class="card"><table><tr><th>Source</th><th>Category</th><th>Status</th><th>Kept/seen</th><th>Error</th></tr>
            {rows or '<tr><td colspan="5">No collection run yet.</td></tr>'}</table></section>
            <section class="card"><h2>Registry errors</h2><pre style="white-space:pre-wrap">{_esc(errors)}</pre></section>""",
        )

    def _settings_page(self, message: str = "") -> str:
        settings = load_settings(self.paths["settings"])
        statuses = destination_status(settings)
        status_rows = "".join(
            f"""<tr><td><strong>{_esc(item['label'])}</strong><br><span class="muted">{_esc(item['kind'])}</span></td>
            <td><span class="badge">{_esc(item['status'])}</span><br>Adapter ready: {_esc(item['adapter_ready'])}</td>
            <td>{_esc(item['setup'])}<br><span class="muted">{_esc(item['cost_risk'])}</span><br>
            Env: <code>{_esc(', '.join(item['required_env']))}</code></td></tr>"""
            for item in statuses
        )
        marketing_fields = ""
        for destination in ("facebook", "x", "instagram", "threads", "medium"):
            values = settings["marketing"][destination]
            marketing_fields += f"""
            <fieldset><legend>{destination.title()}</legend>
            <label><input type="checkbox" name="{destination}_enabled" value="1" style="width:auto" {'checked' if values.get('enabled') else ''}> Enabled for outbox planning</label>
            <label>Public handle or URL <input name="{destination}_handle" value="{_esc(values.get('handle_or_url'))}"></label></fieldset>
            """
        return self._page(
            "Destinations",
            f"""<h1>Publishing & marketing destinations</h1>
            <p>{_esc(message)}</p>
            <section class="card"><h2>Secure connection rule</h2>
            <p>Do not enter passwords or raw tokens here. Save only public URLs/handles. Credentials belong in environment variables or a future OAuth flow; several platforms also need developer-app approval.</p></section>
            <section class="card"><table><tr><th>Destination</th><th>Status</th><th>Setup / risk</th></tr>{status_rows}</table></section>
            <section class="card"><h2>Non-secret settings</h2>
            <form method="post" action="/settings"><input type="hidden" name="csrf" value="{self.csrf_token}">
            <label>Blogspot blog URL <input name="blogger_blog_url" value="{_esc(settings['publishing'].get('blogger_blog_url'))}" placeholder="https://yourblog.blogspot.com"></label>
            <label><input type="checkbox" name="blogger_enabled" value="1" style="width:auto" {'checked' if settings['publishing'].get('blogger_enabled') else ''}> Blogger enabled for outbox planning</label>
            {marketing_fields}
            <button type="submit">Save settings</button></form></section>""",
        )

    def _marketing_page(self) -> str:
        records = load_outbox(self.paths["outbox"])
        rows = "".join(
            f"""<tr><td>{_esc(item.get('destination'))}</td><td>{_esc((item.get('payload') or {}).get('title'))}</td>
            <td><span class="badge">{_esc(item.get('status'))}</span></td>
            <td>{_esc((item.get('delivery') or {}).get('message'))}</td></tr>"""
            for item in records
        )
        return self._page(
            "Marketing outbox",
            f"""<h1>Marketing outbox</h1>
            <p class="muted">Local intent queue only. No external post is attempted until a platform adapter, OAuth/app approval, and credentials are ready.</p>
            <section class="card"><table><tr><th>Destination</th><th>Article</th><th>Status</th><th>Delivery note</th></tr>
            {rows or '<tr><td colspan="4">Outbox is empty.</td></tr>'}</table></section>""",
        )

    # -- request handling -------------------------------------------------
    def handle(
        self,
        method: str,
        raw_path: str,
        *,
        form: dict[str, list[str]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], str]:
        method = method.upper()
        parsed = urlparse(raw_path)
        path = parsed.path.rstrip("/") or "/"
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        form = form or {}
        headers = headers or {}

        def first(name: str) -> str:
            values = form.get(name) or [""]
            return str(values[0])

        if path == "/login" and method == "POST":
            if self.admin_token and hmac.compare_digest(first("token"), self.admin_token):
                return 303, {
                    "Location": "/",
                    "Set-Cookie": f"novapress_admin={self._session_token}; HttpOnly; SameSite=Lax; Path=/",
                }, ""
            return self._login_page("Invalid admin token.")
        if not self._authenticated(headers):
            return self._login_page("Admin token required.")
        if method == "POST" and path != "/login":
            if not hmac.compare_digest(first("csrf"), self.csrf_token):
                return 403, {"Content-Type": "text/html; charset=utf-8"}, self._page("Forbidden", "<h1>Invalid CSRF token</h1>")

        try:
            if method == "GET" and path == "/":
                body = self._dashboard()
            elif method == "GET" and path == "/articles":
                body = self._articles_page(query.get("state", ""))
            elif method == "GET" and path == "/article":
                status, body = self._article_page(query.get("id", ""))
                return status, {"Content-Type": "text/html; charset=utf-8"}, body
            elif method == "GET" and path == "/sources":
                body = self._sources_page()
            elif method == "GET" and path == "/settings":
                body = self._settings_page()
            elif method == "GET" and path == "/marketing":
                body = self._marketing_page()
            elif method == "POST" and path == "/settings":
                settings = {
                    "publishing": {
                        "blogger_blog_url": first("blogger_blog_url"),
                        "blogger_enabled": first("blogger_enabled") == "1",
                    },
                    "marketing": {
                        destination: {
                            "enabled": first(f"{destination}_enabled") == "1",
                            "handle_or_url": first(f"{destination}_handle"),
                        }
                        for destination in ("facebook", "x", "instagram", "threads", "medium")
                    },
                }
                save_settings(settings, self.paths["settings"])
                return 303, {"Location": "/settings"}, ""
            elif method == "POST" and path.startswith("/articles/"):
                parts = path.strip("/").split("/")
                if len(parts) != 3:
                    raise ValueError("Invalid article action")
                article_id, action = parts[1], parts[2]
                if action in {"approve", "reject", "hold"}:
                    self.store.decide(article_id, action, actor="admin", reason=first("reason"))
                elif action == "publish":
                    self.store.publish(article_id, actor="admin")
                elif action == "marketing":
                    articles = self.store.load_articles()
                    article = next((item for item in articles if str(item.get("id")) == article_id), None)
                    if not article:
                        raise KeyError(f"Article not found: {article_id}")
                    enqueue_marketing(
                        article,
                        form.get("destination") or [],
                        outbox_file=self.paths["outbox"],
                        settings=load_settings(self.paths["settings"]),
                        actor="admin",
                        audit_file=self.paths["audit"],
                    )
                else:
                    raise ValueError("Unknown article action")
                return 303, {"Location": f"/article?id={quote(article_id, safe='')}"}, ""
            else:
                return 404, {"Content-Type": "text/html; charset=utf-8"}, self._page("Not found", "<h1>Not found</h1>")
        except Exception as exc:
            return 400, {"Content-Type": "text/html; charset=utf-8"}, self._page(
                "Action failed", f"<h1>Action failed</h1><p>{_esc(exc)}</p><p><a href='/articles'>Back to articles</a></p>"
            )
        return 200, {"Content-Type": "text/html; charset=utf-8"}, body

    def serve(self, host: str = "127.0.0.1", port: int = 8765) -> None:
        app = self

        class Handler(BaseHTTPRequestHandler):
            def _dispatch(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8") if length else ""
                form = parse_qs(raw) if method == "POST" else {}
                status, headers, body = app.handle(
                    method,
                    self.path,
                    form=form,
                    headers={key: value for key, value in self.headers.items()},
                )
                payload = body.encode("utf-8")
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if payload:
                    self.wfile.write(payload)

            def do_GET(self) -> None:  # noqa: N802 - http.server API
                self._dispatch("GET")

            def do_POST(self) -> None:  # noqa: N802 - http.server API
                self._dispatch("POST")

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = ThreadingHTTPServer((host, port), Handler)
        print(f"NovaPress AI admin panel: http://{host}:{port}/")
        if host not in {"127.0.0.1", "localhost"} and not self.admin_token:
            print("WARNING: set NOVAPRESS_ADMIN_TOKEN before exposing the panel beyond localhost.")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


def serve_admin(host: str = "127.0.0.1", port: int = 8765, output_dir: str | Path | None = None) -> None:
    AdminApp(output_dir).serve(host=host, port=port)
