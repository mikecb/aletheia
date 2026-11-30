"""The web view (STACK 9): pages for reading a scope's position, and the one
place a person commits the actions only a person may take.

People sign in through the company's identity provider. A commit needs a
sign-in made in the last few minutes, and the page shows exactly what is being
signed before it is."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
import urllib.request
from collections.abc import Callable

from jinja2 import DictLoader, Environment, select_autoescape
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from .auth import AuthError, OidcSettings, OidcVerifier
from .model import AletheiaError, Principal
from .service import Service

SESSION_COOKIE, LOGIN_COOKIE = "aletheia_session", "aletheia_login"
SESSION_SECONDS = 8 * 3600
# A commit needs a sign-in no older than this.
FRESH_SECONDS = 15 * 60

CSS = """
:root { --bg:#fbfbfa; --fg:#1c1c1a; --muted:#6b6b66; --line:#dddcd6; --card:#fff;
  --ok:#1d6b3a; --warn:#8a5a00; --bad:#a3231c; --accent:#1f4f8f; }
@media (prefers-color-scheme: dark) { :root { --bg:#161615; --fg:#ecebe6; --muted:#a09f98;
  --line:#34342f; --card:#1e1e1c; --ok:#6cc08a; --warn:#e0b25a; --bad:#f08a80; --accent:#8ab4f0; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
  font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; }
header, main { max-width:60rem; margin:0 auto; padding:1rem; }
header { display:flex; gap:1rem; align-items:baseline; flex-wrap:wrap; border-bottom:1px solid var(--line); }
header a { color:var(--fg); text-decoration:none; } header .who { margin-left:auto; color:var(--muted); }
h1 { font-size:1.4rem; margin:.2rem 0 1rem; } h2 { font-size:1.05rem; margin:1.6rem 0 .5rem; }
a { color:var(--accent); }
table { width:100%; border-collapse:collapse; } th, td { text-align:left; padding:.4rem .5rem;
  border-bottom:1px solid var(--line); vertical-align:top; } th { color:var(--muted); font-weight:500; }
td.n, th.n { text-align:right; font-variant-numeric:tabular-nums; }
.card { background:var(--card); border:1px solid var(--line); border-radius:.5rem; padding:1rem; margin:0 0 1rem; }
.state { font-weight:600; } .within { color:var(--ok); } .warning { color:var(--warn); }
.breached { color:var(--bad); } .unbudgeted, .muted { color:var(--muted); }
.note { border-left:3px solid var(--warn); padding:.5rem .75rem; background:var(--card); margin:0 0 1rem; }
.wrap { overflow-x:auto; } pre { white-space:pre-wrap; word-break:break-word; margin:0; }
form.inline { display:inline; } button { font:inherit; padding:.45rem .9rem; border-radius:.4rem;
  border:1px solid var(--line); background:var(--card); color:var(--fg); cursor:pointer; }
button.primary { background:var(--accent); color:#fff; border-color:var(--accent); }
"""

TEMPLATES = {
    "base.html": """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} · Aletheia</title><link rel="stylesheet" href="/static/app.css"></head><body>
<header><a href="/"><strong>Aletheia</strong></a><a href="/approvals">Approvals</a>
{% if who %}<span class="who">{{ who }} · <a href="/logout">Sign out</a></span>{% endif %}</header>
<main>{% if flash %}<p class="note">{{ flash }}</p>{% endif %}{% block main %}{% endblock %}</main>
</body></html>""",
    "message.html": """{% extends "base.html" %}{% block main %}<h1>{{ title }}</h1>
<p>{{ message }}</p>{% endblock %}""",
    "home.html": """{% extends "base.html" %}{% block main %}<h1>{{ company }}</h1>
{% if not scopes %}<p class="muted">You do not own a scope. Sign-in worked, but there is nothing
of yours to show.</p>{% endif %}
{% for s in scopes %}<div class="card"><h2 style="margin-top:0"><a href="/scope/{{ s.scope.id }}">{{ s.scope.name }}</a>
 <span class="state {{ s.budget_state }}">{{ s.budget_state }}</span></h2>
<p>Expected annual loss {{ s.eal|money }} · tail loss {{ s.tail|money }} {{ currency }}</p></div>{% endfor %}
<h2>Waiting on you</h2>
{% if not actions %}<p class="muted">Nothing.</p>{% else %}<div class="wrap"><table>
<tr><th>What</th><th>Where</th><th>Since</th></tr>
{% for a in actions %}<tr><td>{{ a.type|replace("_", " ") }}{% if a.title %}: {{ a.title }}{% endif %}
{% if a.limit %}: {{ a.limit }}{% endif %}</td><td>{{ a.scope or a.scope_id or "" }}</td>
<td>{{ a.since[:10] }}</td></tr>{% endfor %}</table></div>
<p>Decisions in person are under <a href="/approvals">Approvals</a>; the rest are for you or your
agent to answer through the tool interface.</p>{% endif %}{% endblock %}""",
    "scope.html": """{% extends "base.html" %}{% block main %}<h1>{{ s.scope.name }}
 <span class="state {{ s.budget_state }}">{{ s.budget_state }}</span></h1>
<p class="muted">Owner {{ s.scope.owner }} · amounts in {{ s.currency }} per year</p>
<div class="wrap"><table><tr><th>Limit</th><th class="n">Now</th><th class="n">Limit</th>
<th class="n">Used</th><th>State</th></tr>
{% for name, l in s.limits.items() %}<tr><td>{{ name }}</td><td class="n">{{ l.measure|money }}</td>
<td class="n">{{ l.limit|money }}</td><td class="n">{% if l.used is not none %}{{ "%.0f"|format(l.used * 100) }}%{% endif %}</td>
<td class="state {{ l.state }}">{{ l.state }}</td></tr>{% else %}
<tr><td colspan="5" class="muted">No budget set. Expected {{ s.eal|money }}, tail {{ s.tail|money }}.</td></tr>
{% endfor %}</table></div>
{% if s.breaches %}<h2>Open breaches</h2><div class="wrap"><table>
<tr><th>Limit</th><th>Status</th><th>Held by</th><th>Due</th></tr>
{% for b in s.breaches %}<tr><td>{{ b.limit }}</td><td>{{ b.status }}</td><td>{{ b.holder }}</td>
<td>{{ (b.deadline or b.plan_due or "")[:10] }}</td></tr>{% endfor %}</table></div>{% endif %}
{% if s.children %}<h2>Scopes beneath</h2><div class="wrap"><table>
<tr><th>Scope</th><th>Owner</th><th class="n">Expected</th><th class="n">Tail</th><th>State</th></tr>
{% for c in s.children %}<tr><td><a href="/scope/{{ c.scope_id }}">{{ c.name }}</a></td><td>{{ c.owner }}</td>
<td class="n">{{ c.eal|money }}</td><td class="n">{{ c.tail|money }}</td>
<td class="state {{ c.budget_state }}">{{ c.budget_state }}</td></tr>{% endfor %}</table></div>{% endif %}
<h2>What contributes most to the tail</h2>{% if not s.top_contributors %}<p class="muted">No priced risks.</p>
{% else %}<div class="wrap"><table><tr><th>Risk</th><th class="n">Expected</th><th class="n">Share of tail</th></tr>
{% for r in s.top_contributors %}<tr><td>{{ r.title }}</td><td class="n">{{ r.eal|money }}</td>
<td class="n">{{ "%.0f"|format(r.tail_share * 100) }}%</td></tr>{% endfor %}</table></div>{% endif %}
{% if s.intangible_risks %}<h2>Intangible risks</h2><div class="wrap"><table>
<tr><th>Risk</th><th>Class</th><th class="n">Chance in a year</th></tr>
{% for r in s.intangible_risks %}<tr><td>{{ r.title }}</td><td>{{ r.harm_class|replace("_", " ") }}</td>
<td class="n">{{ "%.2f"|format(r.probability * 100) }}%</td></tr>{% endfor %}</table></div>{% endif %}
{% endblock %}""",
    "approvals.html": """{% extends "base.html" %}{% block main %}<h1>Approvals</h1>
<p class="muted">These take effect only when you commit them here, yourself. Committing needs a
sign-in from the last {{ fresh_minutes }} minutes; you will be asked to sign in again if yours is older.</p>
{% if not drafts and not losses %}<p>Nothing is waiting for you.</p>{% endif %}
{% for d in drafts %}<div class="card"><h2 style="margin-top:0">{{ d.kind|replace("_", " ")|capitalize }}</h2>
<p class="muted">Prepared by {{ d.drafted_by }} on {{ d.created_at[:10] }}. Their reason: “{{ d.untrusted_rationale }}”</p>
{% if d.cannot_be_committed %}<p class="note">This can no longer be committed: {{ d.cannot_be_committed }}</p>
{% else %}<p><strong>Committing this will do exactly the following.</strong></p>
<div class="wrap"><pre>{{ d.would_do|pretty }}</pre></div>{% endif %}
<p style="margin-bottom:0">{% if not d.cannot_be_committed %}<form class="inline" method="post" action="/approvals/{{ d.draft_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="commit">
<button class="primary">Commit</button></form> {% endif %}
<form class="inline" method="post" action="/approvals/{{ d.draft_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="decline">
<button>Decline</button></form></p></div>{% endfor %}
{% if losses %}<h2>Reported losses to confirm</h2>{% endif %}
{% for e in losses %}<div class="card"><p style="margin-top:0"><strong>{{ e.kind|replace("_", " ")|capitalize }}</strong>
 on {{ e.occurred_at[:10] }}{% if e.cost %}, cost {{ e.cost|money }}{% endif %}
 {% if e.risk %}· {{ e.risk }}{% else %}· matches no risk{% endif %}</p>
<p class="muted">Reported by {{ e.reported_by }}: “{{ e.untrusted_summary }}”</p>
<p style="margin-bottom:0"><form class="inline" method="post" action="/losses/{{ e.event_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="confirm">
<button class="primary">Confirm it happened</button></form>
<form class="inline" method="post" action="/losses/{{ e.event_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="reject">
<button>Reject</button></form></p></div>{% endfor %}{% endblock %}""",
}


def _money(value) -> str:
    try:
        return f"{int(float(value)):,}"
    except (TypeError, ValueError):
        return str(value)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def exchange_code(token_endpoint: str, fields: dict) -> dict:
    """Trade the code the provider sent back for the person's ID token."""
    request = urllib.request.Request(
        token_endpoint,
        data=urllib.parse.urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def create_app(
    service: Service,
    settings: OidcSettings,
    verifier: OidcVerifier | None = None,
    exchange: Callable[[str, dict], dict] = exchange_code,
    clock: Callable[[], float] = time.time,
) -> Starlette:
    if len(settings.session_secret) < 32:
        raise SystemExit("ALETHEIA_SESSION_SECRET must be set to at least 32 random characters")
    if not settings.client_id:
        raise SystemExit("ALETHEIA_OIDC_CLIENT_ID is not set; the web view needs it")
    verifier = verifier or OidcVerifier(settings)
    secure = settings.public_url.startswith("https://")
    env = Environment(loader=DictLoader(TEMPLATES), autoescape=select_autoescape(default=True))
    env.filters["money"] = _money
    env.filters["pretty"] = lambda v: json.dumps(v, indent=2, ensure_ascii=False)

    # --- signed cookies ---

    def seal(data: dict) -> str:
        body = _b64(json.dumps(data, separators=(",", ":")).encode())
        mac = hmac.new(settings.session_secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        return f"{body}.{mac}"

    def unseal(value: str | None) -> dict | None:
        if not value or "." not in value:
            return None
        body, mac = value.rsplit(".", 1)
        good = hmac.new(settings.session_secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(mac, good):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        except ValueError:
            return None
        return data if data.get("exp", 0) > clock() else None

    def set_cookie(response: Response, name: str, data: dict, seconds: int) -> None:
        response.set_cookie(
            name,
            seal({**data, "exp": clock() + seconds}),
            max_age=seconds,
            httponly=True,
            samesite="lax",
            secure=secure,
            path="/",
        )

    # --- rendering ---

    def page(request: Request, name: str, status: int = 200, **context) -> HTMLResponse:
        session = unseal(request.cookies.get(SESSION_COOKIE))
        html = env.get_template(name).render(
            who=session["sub"] if session else None,
            flash=request.query_params.get("done"),
            csrf=session["csrf"] if session else "",
            fresh_minutes=FRESH_SECONDS // 60,
            **context,
        )
        return HTMLResponse(html, status_code=status, headers=HEADERS)

    def message(request: Request, title: str, text: str, status: int) -> HTMLResponse:
        return page(request, "message.html", status, title=title, message=text)

    def local(path: str | None) -> str:
        """Only ever send someone back to a page of ours."""
        return path if path and path.startswith("/") and not path.startswith("//") else "/"

    def signed_in(handler):
        async def wrapped(request: Request):
            session = unseal(request.cookies.get(SESSION_COOKIE))
            if session is None:
                target = urllib.parse.quote(local(request.url.path))
                return RedirectResponse(f"/login?next={target}", status_code=303)
            request.state.session = session
            request.state.who = Principal(id=session["sub"], human=True)
            try:
                return await handler(request)
            except AletheiaError as e:
                status = 404 if e.code == "not_found" else 400
                return message(request, "That could not be done", e.message, status)

        return wrapped

    # --- sign-in ---

    async def login(request: Request):
        config = verifier.config()
        fresh = request.query_params.get("fresh") == "1"
        state, nonce, proof = (secrets.token_urlsafe(24) for _ in range(3))
        query = {
            "response_type": "code",
            "client_id": settings.client_id,
            "redirect_uri": f"{settings.public_url}/callback",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": _b64(hashlib.sha256(proof.encode()).digest()),
            "code_challenge_method": "S256",
        }
        if fresh:
            # Ask the provider to make the person sign in again, now.
            query |= {"prompt": "login", "max_age": "0"}
        response = RedirectResponse(
            f"{config['authorization_endpoint']}?{urllib.parse.urlencode(query)}", status_code=303
        )
        set_cookie(
            response,
            LOGIN_COOKIE,
            {
                "state": state,
                "nonce": nonce,
                "proof": proof,
                "fresh": fresh,
                "next": local(request.query_params.get("next")),
            },
            600,
        )
        return response

    async def callback(request: Request):
        pending = unseal(request.cookies.get(LOGIN_COOKIE))
        if pending is None or not hmac.compare_digest(
            pending["state"], request.query_params.get("state", "")
        ):
            return message(
                request,
                "Sign-in failed",
                "The sign-in response did not match a request from this browser. Please try again.",
                400,
            )
        code = request.query_params.get("code")
        if not code:
            return message(
                request, "Sign-in failed", "The identity provider did not sign you in.", 400
            )
        try:
            tokens = exchange(
                verifier.config()["token_endpoint"],
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": f"{settings.public_url}/callback",
                    "client_id": settings.client_id,
                    "client_secret": settings.client_secret,
                    "code_verifier": pending["proof"],
                },
            )
            claims = verifier.verify(
                tokens["id_token"], audience=settings.client_id, nonce=pending["nonce"]
            )
            who = verifier.principal(claims)
        except AuthError as e:
            return message(request, "Sign-in failed", str(e), 400)
        except (KeyError, OSError, ValueError):
            return message(
                request,
                "Sign-in failed",
                "The identity provider could not be reached or gave an unusable answer.",
                502,
            )
        now = clock()
        # When the person actually signed in at the provider, if it says; a
        # sign-in we asked to be fresh counts as now only if it says nothing.
        signed_in_at = float(claims.get("auth_time", now))
        response = RedirectResponse(pending["next"], status_code=303)
        set_cookie(
            response,
            SESSION_COOKIE,
            {"sub": who, "auth_time": min(signed_in_at, now), "csrf": secrets.token_urlsafe(24)},
            SESSION_SECONDS,
        )
        response.delete_cookie(LOGIN_COOKIE, path="/")
        return response

    async def logout(request: Request):
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    # --- pages ---

    @signed_in
    async def home(request: Request):
        who = request.state.who
        me = service.whoami(who)
        return page(
            request,
            "home.html",
            title="Your scopes",
            company=me["company"] or "Aletheia",
            currency=me["currency"],
            scopes=[service.get_scope(who, s["scope_id"]) for s in me["owns"]],
            actions=service.list_my_actions(who)["actions"],
        )

    @signed_in
    async def scope(request: Request):
        view = service.get_scope(request.state.who, request.path_params["scope_id"])
        return page(request, "scope.html", title=view["scope"]["name"], s=view)

    def waiting(who: Principal):
        actions = service.list_my_actions(who)["actions"]
        drafts = [
            service.preview_draft(who, a["draft_id"])
            for a in actions
            if a["type"] == "commit_draft"
        ]
        return drafts, [a for a in actions if a["type"] == "confirm_loss_event"]

    @signed_in
    async def approvals(request: Request):
        drafts, losses = waiting(request.state.who)
        return page(request, "approvals.html", title="Approvals", drafts=drafts, losses=losses)

    def in_person(handler):
        """A commit: a form of ours, from a person who signed in just now."""

        @signed_in
        async def wrapped(request: Request):
            session = request.state.session
            form = await request.form()
            if not hmac.compare_digest(str(form.get("csrf", "")), session["csrf"]):
                return message(
                    request,
                    "That could not be done",
                    "The form was not sent from this site. Nothing was changed.",
                    403,
                )
            if clock() - session["auth_time"] > FRESH_SECONDS:
                return RedirectResponse("/login?fresh=1&next=/approvals", status_code=303)
            done = await handler(request, str(form.get("decision", "")))
            return RedirectResponse(f"/approvals?done={urllib.parse.quote(done)}", status_code=303)

        return wrapped

    @in_person
    async def decide_draft(request: Request, decision: str):
        out = service.commit_draft(request.state.who, request.path_params["draft_id"], decision)
        return f"The draft was {out['status']}."

    @in_person
    async def decide_loss(request: Request, decision: str):
        out = service.decide_loss(request.state.who, request.path_params["event_id"], decision)
        return f"The loss event was {out['status']}."

    async def stylesheet(request: Request):
        return Response(CSS, media_type="text/css", headers={"Cache-Control": "max-age=3600"})

    return Starlette(
        routes=[
            Route("/", home),
            Route("/scope/{scope_id}", scope),
            Route("/approvals", approvals),
            Route("/approvals/{draft_id}", decide_draft, methods=["POST"]),
            Route("/losses/{event_id}", decide_loss, methods=["POST"]),
            Route("/login", login),
            Route("/callback", callback),
            Route("/logout", logout),
            Route("/static/app.css", stylesheet),
        ]
    )


HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; "
    "frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
