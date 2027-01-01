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
import os
import secrets
import sys
import time
import urllib.parse
from collections.abc import Callable

from jinja2 import DictLoader, Environment, select_autoescape
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from . import charts, http
from .auth import AuthError, OidcSettings, OidcVerifier
from .model import AletheiaError, Principal
from .service import Service

SESSION_COOKIE, LOGIN_COOKIE = "aletheia_session", "aletheia_login"
SESSION_SECONDS = 8 * 3600
# A commit needs a sign-in no older than this.
FRESH_SECONDS = 15 * 60

CSS = """
:root { --bg:#fbfbfa; --fg:#1c1c1a; --muted:#6b6b66; --line:#dddcd6; --card:#fff;
  --ok:#1d6b3a; --warn:#8a5a00; --bad:#a3231c; --accent:#1f4f8f;
  --s1:#257de0; --s2:#f47230; --s3:#00b894; --s4:#f2a600; }
@media (prefers-color-scheme: dark) { :root { --bg:#161615; --fg:#ecebe6; --muted:#a09f98;
  --line:#34342f; --card:#1e1e1c; --ok:#6cc08a; --warn:#e0b25a; --bad:#f08a80; --accent:#8ab4f0;
  --s1:#338ced; --s2:#e76624; --s3:#00a888; --s4:#d28e05; } }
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
a.button { display:inline-block; padding:.45rem .9rem; border-radius:.4rem; background:var(--accent);
  color:#fff; text-decoration:none; }
.card > :first-child { margin-top:0; } .card > :last-child { margin-bottom:0; }
td.same { color:var(--muted); } td.new { font-weight:600; }
details { margin:.75rem 0; } summary { cursor:pointer; color:var(--muted); }
dl.facts { display:grid; grid-template-columns:max-content 1fr; gap:.3rem 1rem; margin:.5rem 0; }
dl.facts dt { color:var(--muted); } dl.facts dd { margin:0; }
svg.chart { display:block; width:100%; height:auto; margin:.5rem 0; }
svg.meter, svg.pair, svg.swatch { vertical-align:middle; }
.chart text.axis { fill:var(--muted); font-size:12px; font-variant-numeric:tabular-nums; }
.chart .grid { stroke:var(--line); stroke-width:1; }
.chart .curve { fill:none; stroke:var(--s1); stroke-width:2; stroke-linejoin:round; }
.chart .area { fill:var(--s1); fill-opacity:.12; }
.mark { stroke-width:1.5; fill:none; } .mark.now-eal, .mark.now-tail { stroke:var(--fg); }
.mark.lim-eal, .mark.lim-tail { stroke:var(--bad); }
.mark.now-tail, .mark.lim-tail { stroke-dasharray:6 4; }
.s1 { fill:var(--s1); } .s2 { fill:var(--s2); } .s3 { fill:var(--s3); } .s4 { fill:var(--s4); }
.meter .track { fill:var(--line); } .meter .tick { fill:var(--fg); }
.meter .fill.within { fill:var(--ok); } .meter .fill.warning { fill:var(--warn); }
.meter .fill.breached { fill:var(--bad); }
ul.key { list-style:none; padding:0; margin:.25rem 0 .75rem; display:flex; flex-wrap:wrap;
  gap:.25rem 1.25rem; font-size:.9rem; } ul.key li { white-space:nowrap; }
ul.key .v { font-variant-numeric:tabular-nums; color:var(--muted); }
"""

TEMPLATES = {
    "base.html": """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} · Aletheia</title><link rel="stylesheet" href="/static/app.css"></head><body>
<header><a href="/"><strong>Aletheia</strong></a><a href="/approvals">Approvals</a>
{% if who %}<span class="who">{{ who }} · <a href="/logout">Sign out</a></span>{% endif %}</header>
<main>{% if flash %}<p class="note">{{ flash }}</p>{% endif %}{% block main %}{% endblock %}</main>
</body></html>""",
    "claim.html": """{% extends "base.html" %}{% block main %}<h1>Set up Aletheia</h1>
{% if open %}<p>Aletheia has not been set up. Enter the setup code from the server's log (or its
<code>ALETHEIA_SETUP_CODE</code>) to create the company and own it, as {{ who }}. Everything
else is granted from there.</p>
<form method="post" action="/claim"><input type="hidden" name="csrf" value="{{ csrf }}">
<p><label>Setup code <input type="text" name="code" size="30" autocomplete="off" required></label></p>
<p><label>Company <input type="text" name="company" size="40" required></label></p>
<p><label>Reporting currency <input type="text" name="currency" size="4" value="USD" required></label></p>
<p>{% if fresh %}<button class="primary">Set up</button>{% else %}<a class="button" href="/login?fresh=1&amp;next=/claim">Sign in again to set up</a>{% endif %}</p></form>
{% else %}<p>Aletheia has been set up. Ask the risk function for a role.</p>{% endif %}{% endblock %}""",
    "message.html": """{% extends "base.html" %}{% from "macros.html" import again %}
{% block main %}<h1>{{ title }}</h1>
<p>{{ message }}</p>{% if sign_in_again %}<p>{{ again(none) }}</p>{% endif %}{% endblock %}""",
    # In place of a button that needs a fresh sign-in, when the session's is
    # older. A link, not a form: the content security policy's form-action
    # stops a form's submission being redirected to the provider (STACK 9).
    "macros.html": """{% macro again(verb) -%}
<a class="button" href="/login?fresh=1&amp;next=/approvals">Sign in again{% if verb %} to {{ verb }}{% endif %}</a>
{%- endmacro %}""",
    "home.html": """{% extends "base.html" %}{% block main %}<h1>{{ company }}</h1>
{% if not scopes %}<p class="muted">You do not own a scope. Sign-in worked, but there is nothing
of yours to show.</p>{% endif %}
{% for s in scopes %}<div class="card"><h2><a href="/scope/{{ s.scope.id }}">{{ s.scope.name }}</a>
 <span class="state {{ s.budget_state }}">{{ s.budget_state }}</span></h2>
{% if s.limits %}<div class="wrap"><table><tr><th>Measure</th><th class="n">Now</th>
<th class="n">Limit</th><th>Used</th></tr>
{% for name, l in s.limits.items() %}<tr><td>{{ name|limit }}</td><td class="n">{{ l|amount(name, "measure") }}</td>
<td class="n">{{ l|amount(name, "limit") }}</td><td>{{ meter(l.used, l.state) }}
 {% if l.used is not none %}{{ "%.0f"|format(l.used * 100) }}%{% endif %}</td></tr>{% endfor %}</table></div>
<p class="muted">Amounts in {{ currency }} per year.</p>
{% else %}<p>Expected annual loss {{ s.eal|money }} · tail loss {{ s.tail|money }} {{ currency }}.
 No budget is set.</p>{% endif %}</div>{% endfor %}
<h2>Waiting on you</h2>
{% if not actions %}<p class="muted">Nothing.</p>{% else %}<div class="wrap"><table>
<tr><th>What</th><th>Where</th><th>Since</th></tr>
{% for a in actions %}<tr><td>{{ a|action }}</td><td>{{ a.scope or "" }}</td>
<td>{{ a.since[:10] }}</td></tr>{% endfor %}</table></div>
<p>Decisions in person are under <a href="/approvals">Approvals</a>; the rest are for you or your
agent to answer through the tool interface.</p>{% endif %}{% endblock %}""",
    "scope.html": """{% extends "base.html" %}{% block main %}<h1>{{ s.scope.name }}
 <span class="state {{ s.budget_state }}">{{ s.budget_state }}</span></h1>
<p class="muted">Owner {{ s.scope.owner }} · amounts in {{ s.currency }} per year</p>
<div class="wrap"><table><tr><th>Measure</th><th class="n">Now</th><th class="n">Limit</th>
<th>Used</th><th>State</th></tr>
{% for name, l in s.limits.items() %}<tr><td>{{ name|limit }}</td><td class="n">{{ l|amount(name, "measure") }}</td>
<td class="n">{{ l|amount(name, "limit") }}</td><td>{{ meter(l.used, l.state) }}
 {% if l.used is not none %}{{ "%.0f"|format(l.used * 100) }}%{% endif %}</td>
<td class="state {{ l.state }}">{{ l.state }}</td></tr>{% else %}
<tr><td colspan="5" class="muted">No budget set. Expected annual loss {{ s.eal|money }}, tail loss {{ s.tail|money }}.</td></tr>
{% endfor %}</table></div>
{% if s.loss_to_others %}<p>To people outside the company, the same risks carry an expected loss of
 {{ s.loss_to_others.eal|money }} a year and a tail loss of {{ s.loss_to_others.tail|money }}.
 <span class="muted">This is not the company's loss and is not counted against any limit.
 Most of it: {% for r in s.loss_to_others.by_risk[:3] %}{{ r.title }} ({{ r.eal|money }}){% if not loop.last %}, {% endif %}{% endfor %}.</span></p>{% endif %}
{% if s.unmodelled.share %}<p class="muted">These figures include an allowance of
 {{ "%.0f"|format(s.unmodelled.share * 100) }}% for what the register does not contain
 ({{ s.unmodelled.eal|money }} of the expected loss and {{ s.unmodelled.tail|money }} of the tail),
 set for {{ s.unmodelled.set_on }}. It belongs to no risk.</p>{% endif %}
{% if s.diversification %}{% set d = s.diversification %}<p>Its children's tail losses add up to
 {{ d.children_tail_separately|money }} taken one by one, and {{ d.children_tail_together|money }}
 together, since their worst years do not all fall at once: a saving of {{ "%.0f"|format(d.benefit * 100) }}%.
 {% if d.credit_allowed %}This scope may allocate tail budget on {{ "%.0f"|format(d.credit_allowed * 100) }}%
 of its children's limits, as allowed for {{ d.set_on }}; its allocations use {{ "%.0f"|format(d.credit_in_use * 100) }}%.
 {% else %}None of that may be allocated: it is headroom this scope holds.{% endif %}
 <span class="muted">{{ "%.0f"|format(d.tail_from_risks_with_a_driver * 100) }}% of the children's tail
 comes from risks linked to a driver; the rest is treated as independent.</span>
 {% if d.note %}<strong>{{ d.note }}</strong>{% endif %}</p>{% endif %}
{% if s.breaches %}<h2>Open breaches</h2><div class="wrap"><table>
<tr><th>Limit</th><th>Status</th><th>Held by</th><th>Due</th></tr>
{% for b in s.breaches %}<tr><td>{{ b.limit|limit }}</td><td>{{ b.status }}</td><td>{{ b.holder }}</td>
<td>{{ (b.deadline or b.plan_due or "")[:10] }}</td></tr>{% endfor %}</table></div>{% endif %}
{% if loss.chart %}<h2>Potential loss in a year</h2>
<p class="muted">The chance of losing more than each amount over the next 12 months.</p>
{{ loss.chart }}<ul class="key">{% for k in loss.key %}<li>{{ swatch(k.cls, true) }} {{ k.label }}
 <span class="v">{{ k.value|money }}{% if k.off %} (beyond the chart){% endif %}</span></li>{% endfor %}</ul>
<p>{{ loss.sentence }}</p>{% endif %}
<h2>Where the loss comes from</h2>{% if not s.top_contributors %}<p class="muted">No priced risks.</p>
{% else %}<ul class="key"><li>{{ swatch("s1") }} Loss in the tail</li>
<li>{{ swatch("s2") }} Expected annual loss</li></ul>
<div class="wrap"><table><tr><th>Risk</th><th>Arises</th><th></th><th class="n">Expected</th>
<th class="n">In the tail</th><th class="n">Share of tail</th></tr>
{% for r in s.top_contributors %}<tr><td><a href="/risk/{{ r.risk_id }}">{{ r.title }}</a></td><td>{{ r.origin|origin }}</td>
<td>{{ pair(r.tail_contribution, r.eal, risk_scale) }}</td><td class="n">{{ r.eal|money }}</td>
<td class="n">{{ r.tail_contribution|money }}</td>
<td class="n">{{ "%.0f"|format(r.tail_share * 100) }}%</td></tr>{% endfor %}</table></div>
{% if origin_chart %}<h2>Inside and outside the company</h2>
<p class="muted">How the tail loss divides between conditions and decisions within the company and
 events from outside it.</p>{{ origin_chart }}
<ul class="key">{% for o in origins %}<li>{{ swatch(o.cls) }} {{ o.label }}
 <span class="v">{{ o.tail_contribution|money }} of the tail · {{ o.eal|money }} expected</span></li>{% endfor %}</ul>{% endif %}
{% endif %}
{% if s.children %}<h2>Scopes beneath</h2><ul class="key"><li>{{ swatch("s1") }} Tail loss</li>
<li>{{ swatch("s2") }} Expected annual loss</li></ul><div class="wrap"><table>
<tr><th>Scope</th><th>Owner</th><th></th><th class="n">Expected</th><th class="n">Tail loss</th><th>State</th></tr>
{% for c in s.children %}<tr><td><a href="/scope/{{ c.scope_id }}">{{ c.name }}</a></td><td>{{ c.owner }}</td>
<td>{{ pair(c.tail, c.eal, child_scale) }}</td>
<td class="n">{{ c.eal|money }}</td><td class="n">{{ c.tail|money }}</td>
<td class="state {{ c.budget_state }}">{{ c.budget_state }}</td></tr>{% endfor %}</table></div>{% endif %}
{% if s.conditions %}<h2>Conditions</h2><ul>
{% for c in s.conditions %}<li><a href="/condition/{{ c.condition_id }}">{{ c.name }}</a>:
{% if c.measured %}{{ c.band }}{% if c.stale %} <span class="state warning">(stale)</span>{% endif %}{% else %}<span class="muted">not measured</span>{% endif %}</li>{% endfor %}</ul>{% endif %}
{% if s.possible_duplicates %}<h2>Possibly counted twice</h2>
<p class="muted">These risks read alike. If two are one risk, it is counted twice in the figures above:
retire one as a duplicate of the other, or say they are different.</p><ul>
{% for d in s.possible_duplicates %}<li><a href="/risk/{{ d.risk_ids[0] }}">{{ d.titles[0] }}</a> ({{ d.scopes[0] }})
and <a href="/risk/{{ d.risk_ids[1] }}">{{ d.titles[1] }}</a> ({{ d.scopes[1] }}),
{{ "%.0f"|format(d.similarity * 100) }}% alike{% if d.shares %}; sharing {{ d.shares|join(", ")|replace("_", " ") }}{% endif %}.</li>{% endfor %}</ul>{% endif %}
{% if decisions %}<h2>Decisions</h2><div class="wrap"><table>
<tr><th>Decision</th><th>Status</th><th>Proposed</th></tr>
{% for d in decisions %}<tr><td><a href="/decision/{{ d.decision_id }}">{{ d.untrusted_title }}</a></td>
<td>{{ d.status }}</td><td>{{ d.created_at[:10] }}</td></tr>{% endfor %}</table></div>{% endif %}
{% if s.top_contributors|length > 1 %}<p><a href="/scope/{{ s.scope.id }}/dependence">What moves together</a>:
 how much of the tail rests on what these risks share.</p>{% endif %}
{% if horizon.harm_classes or moving %}<h2>Over a longer horizon</h2>
<p class="muted">What today's position adds up to if today's estimates and defences held.</p>
{% if horizon.money and moving %}<div class="wrap"><table><tr><th>Money</th><th class="n">This year</th>
{% for y in horizon.years[1:] %}<th class="n">Year {{ y }}</th>{% endfor %}</tr>
{% for label, key, limit in (("Expected loss in that year", "expected_loss_in_year", "eal"), ("Tail loss in that year", "tail_loss_in_year", "tail")) %}
<tr><td>{{ label }}</td>{% for y in horizon.years %}<td class="n{% if horizon.money.over_the_yearly_limit and horizon.money.over_the_yearly_limit[limit][y|string] %} state breached{% endif %}">{{ horizon.money[key][y|string]|money }}</td>{% endfor %}</tr>{% endfor %}
<tr><td class="muted">Expected loss in total by then</td>{% for y in horizon.years %}<td class="n muted">{{ horizon.money.expected_loss_to_date[y|string]|money }}</td>{% endfor %}</tr>
{% if horizon.loss_to_others %}<tr><td>Expected loss to others in that year</td>{% for y in horizon.years %}<td class="n">{{ horizon.loss_to_others.expected_loss_in_year[y|string]|money }}</td>{% endfor %}</tr>
<tr><td>Tail loss to others in that year</td>{% for y in horizon.years %}<td class="n">{{ horizon.loss_to_others.tail_loss_in_year[y|string]|money }}</td>{% endfor %}</tr>{% endif %}
</table></div>{% if horizon.money.yearly_limits %}<p class="muted">The yearly limits are
 {{ horizon.money.yearly_limits.eal|money }} expected and {{ horizon.money.yearly_limits.tail|money }} tail{% if over_money %};
 figures in red are over them{% endif %}.</p>{% endif %}{% endif %}
{% if horizon.harm_classes %}<p class="muted">The chance of each kind of harm happening at least once. A yearly limit,
 kept every year, still allows more as the years add up; the second line of each pair shows how much.</p>
<div class="wrap"><table><tr><th>Harm</th><th></th><th class="n">12 months</th>
{% for y in horizon.years[1:] %}<th class="n">{{ y }} years</th>{% endfor %}</tr>
{% for c in horizon.harm_classes %}<tr><td>{{ c.harm_class_name }}</td><td>Chance</td>
{% for y in horizon.years %}<td class="n{% if c.over_what_the_limit_allows and c.over_what_the_limit_allows[y|string] %} state breached{% endif %}">{{ c.chance_within[y|string]|pct }}</td>{% endfor %}</tr>
{% if c.of_which_cannot_be_undone %}<tr><td></td><td>Of which cannot be undone</td>
{% for y in horizon.years %}<td class="n{% if y == 10 and c.ten_year_limit_on_what_cannot_be_undone is defined and c.of_which_cannot_be_undone["10"] > c.ten_year_limit_on_what_cannot_be_undone %} state breached{% endif %}">{{ c.of_which_cannot_be_undone[y|string]|pct }}</td>{% endfor %}</tr>
{% if c.ten_year_limit_on_what_cannot_be_undone is defined %}<tr><td></td><td class="muted">Its ten-year limit</td>
{% for y in horizon.years %}<td class="n muted">{% if y == 10 %}{{ c.ten_year_limit_on_what_cannot_be_undone|pct }}{% endif %}</td>{% endfor %}</tr>{% endif %}{% endif %}
{% if c.limit_allows_within %}<tr><td></td><td class="muted">The limit allows</td>
{% for y in horizon.years %}<td class="n muted">{{ c.limit_allows_within[y|string]|pct }}</td>{% endfor %}</tr>{% endif %}
{% endfor %}</table></div>{% endif %}
{% if horizon.dated_changes %}<p class="muted">Dated changes counted in these figures:
{% for d in horizon.dated_changes %}{{ d.title }}, {{ "starts" if d.what == "risk starts" else "planned for" }} {{ d.on }}{% if d.progress %}, {{ "%.0f"|format(d.progress * 100) }}% done{% endif %}{% for m in d.milestones %}{% if loop.first %} (in steps:{% endif %} {{ "%.0f"|format(m.share * 100) }}% by {{ m.on }}{% if not loop.last %},{% else %}){% endif %}{% endfor %}{% if d.overdue %}
 <span class="state breached">(overdue, so only what is done is counted)</span>{% elif d.late_step %}
 <span class="state breached">(the step due {{ d.late_step.on }} is late, so only what is done is counted)</span>{% else %} (from year {{ d.counted_from_year }}){% endif %}{% if not loop.last %}; {% endif %}{% endfor %}.</p>{% endif %}
{% if horizon.drivers %}<p class="muted">Conditions these depend on, and the chance each is present in that year:
{% for d in horizon.drivers %}{{ d.name }}{% if d.persistent %} (stays once present){% elif d.tends_to_stay %} (tends to stay once present){% endif %}
 {{ d.present_in_year["1"]|pct }}, {{ d.present_in_year["5"]|pct }}, {{ d.present_in_year["10"]|pct }}{% if not loop.last %}; {% endif %}{% endfor %}.</p>{% endif %}
{% endif %}
{% if s.intangible_risks %}<h2>Intangible risks</h2><div class="wrap"><table>
<tr><th>Risk</th><th>Class</th><th class="n">Chance in a year</th></tr>
{% for r in s.intangible_risks %}<tr><td><a href="/risk/{{ r.risk_id }}">{{ r.title }}</a></td><td>{{ r.harm_class_name }}</td>
<td class="n">{{ "%.2f"|format(r.probability * 100) }}%</td></tr>{% endfor %}</table></div>{% endif %}
{% endblock %}""",
    "dependence.html": """{% extends "base.html" %}{% block main %}<h1>What moves together</h1>
<p class="muted"><a href="/scope/{{ d.scope.id }}">{{ d.scope.name }}</a> · amounts in {{ d.currency }} per year ·
 {{ d.risks }} priced risks</p>
<p>How much of this scope's tail rests on what its risks are said to share. Only the second row is
 a measure anyone is held to; the others are the same risks with what they share changed.</p>
<div class="wrap"><table><tr><th>View</th><th class="n">Expected loss</th>
<th class="n">Tail ({{ "%g"|format(d.tail_level * 100) }}%)</th><th class="n">Further tail ({{ "%g"|format(d.further_level * 100) }}%)</th></tr>
{% for key, label in views %}<tr><td>{{ label }}</td><td class="n">{{ d.views[key].expected_loss|money }}</td>
<td class="n">{{ d.views[key].tail|money }}</td><td class="n">{{ d.views[key].tail_further|money }}</td></tr>{% endfor %}
</table></div>
<p class="muted">{{ "%.0f"|format(d.tail_from_sharing * 100) }}% of the tail is there because risks share causes.
 The unnamed cause is an assumption: present in {{ "%g"|format(d.unnamed_cause.probability * 100) }}% of years, it makes every risk
 {{ "%g"|format(d.unnamed_cause.multiplier) }} times as frequent, scaled so that no risk's expected frequency changes.
 The further tail rests on {{ d.further_trials }} simulated years and is the noisier figure.</p>
{% if d.causes %}<h2>Shared causes, by what each adds to the tail</h2><div class="wrap"><table>
<tr><th>Cause</th><th class="n">Risks</th><th class="n">Adds to the tail</th><th class="n">Adds further out</th><th>On the record</th></tr>
{% for c in d.causes %}<tr><td>{% if c.kind == "condition" %}<a href="/condition/{{ c.id }}">{{ c.name }}</a>{% else %}{{ c.name }}{% endif %}
 <span class="muted">{{ c.kind }}</span></td><td class="n">{{ c.risks }}</td>
<td class="n">{{ c.adds|money }}</td><td class="n">{{ c.adds_further|money }}</td>
<td class="muted">{% if c.record and c.record.events_saying %}present in {{ c.record.present_in }} of the {{ c.record.events_saying }} recorded {{ "event" if c.record.events_saying == 1 else "events" }} that say{% elif c.record %}no event says{% endif %}</td></tr>{% endfor %}
</table></div>
<p class="muted">What a cause adds is the tail as specified, less the tail with that one cause reaching each of its
 risks in years of their own. Evidence about a link near the top is worth more than about one near the bottom.
{% if d.causes_not_ranked %} {{ d.causes_not_ranked }} more shared causes were not ranked.{% endif %}</p>
{% else %}<p class="muted">No driver or condition is shared by two or more of these risks.</p>{% endif %}
{% if d.pairs %}<h2>Risks that happen in the same simulated year</h2><div class="wrap"><table>
<tr><th>Risks</th><th class="n">Both in a year</th><th class="n">By chance alone</th></tr>
{% for p in d.pairs %}<tr><td>{% for r in p.risks %}<a href="/risk/{{ r.risk_id }}">{{ r.title }}</a>{% if not loop.last %} and {% endif %}{% endfor %}</td>
<td class="n">{{ p.both_in_a_year|pct }}</td><td class="n">{{ p.by_chance|pct }}</td></tr>{% endfor %}</table></div>{% endif %}
{% if d.sharing_nothing.risks %}<h2>Simulated as independent of everything</h2>
<p class="muted">These share no cause with another risk here, which is an assumption and not a measurement.
 Together they carry {{ d.sharing_nothing.tail|money }} of tail.</p>
<ul>{% for r in d.sharing_nothing.risks %}<li><a href="/risk/{{ r.risk_id }}">{{ r.title }}</a></li>{% endfor %}</ul>{% endif %}
{% if d.incidents %}<h2>Incidents on the record that reached several risks</h2>
<ul>{% for i in d.incidents %}<li>{{ i.incident }}: {% for r in i.risks %}<a href="/risk/{{ r.risk_id }}">{{ r.title }}</a>{% if not loop.last %}, {% endif %}{% endfor %}</li>{% endfor %}</ul>
<p class="muted">A record of what moved together. It updates nothing, and is too short to prove or refute a link.</p>{% endif %}
{% endblock %}""",
    "risk.html": """{% extends "base.html" %}{% block main %}<h1>{{ r.title }}</h1>
<p class="muted"><a href="/scope/{{ r.scope_id }}">{{ scope }}</a> · owner {{ r.owner }} ·
 {{ r.origin|origin|lower }}{% if r.arises_from %}: {{ r.arises_from }}{% endif %}{% if r.status != "active" %} · {{ r.status }}{% endif %}</p>
{% if r.untrusted_description %}<p>{{ r.untrusted_description }}</p>{% endif %}
{% if facts %}<ul>{% for f in facts %}<li>{{ f }}</li>{% endfor %}</ul>{% endif %}
<h2>What it adds up to</h2><div class="wrap"><table>
<tr><th>Measure</th><th class="n">Now</th></tr>
<tr><td>Loss events a year</td><td class="n">{{ "%.3g"|format(r.events_per_year) }}</td></tr>
<tr><td>Chance of at least one in a year</td><td class="n">{{ r.probability_of_any_event|pct }}</td></tr>
{% if r.eal is defined %}<tr><td>Expected annual loss</td><td class="n">{{ r.eal|money }}</td></tr>
<tr><td>Tail loss</td><td class="n">{{ r.tail|money }}</td></tr>{% endif %}
{% if r.loss_to_others %}<tr><td>Expected annual loss to people outside the company</td>
<td class="n">{{ r.loss_to_others.eal|money }}</td></tr>{% endif %}</table></div>
<h2>The estimate</h2><div class="wrap"><table>
<tr><th>Factor</th><th class="n">Low</th><th class="n">Middle</th><th class="n">High</th><th>Rests on</th></tr>
{% for name, e in r.estimate.items() %}<tr><td>{{ name|capitalize }} <span class="muted">({{ e.unit }})</span></td>
<td class="n">{{ e.p5|figure(name) }}</td><td class="n">{{ e.p50|figure(name) }}</td><td class="n">{{ e.p95|figure(name) }}</td>
<td>{{ history[name] }}</td></tr>{% endfor %}
{% if r.loss_to_others %}<tr><td>Loss to others <span class="muted">(per event)</span></td>
<td class="n">{{ r.loss_to_others.per_event_now.p5|money }}</td><td class="n">{{ r.loss_to_others.per_event_now.p50|money }}</td>
<td class="n">{{ r.loss_to_others.per_event_now.p95|money }}</td>
<td>the stated range{% if r.loss_to_others.losses_it_rests_on %} and {{ r.loss_to_others.losses_it_rests_on }} confirmed loss(es){% endif %}</td></tr>{% endif %}
</table></div><p class="muted">Low and high are the 5th and 95th percentiles of what is now believed.
 Estimated by {{ r.calibration.estimated_by }}.</p>
{% if r.pooled_with_class %}<p>Its starting estimate drew on what its reference class,
 "{{ r.reference_class }}", had actually shown:{% for f, p in r.pooled_with_class.items() %}
 {{ f }} from {% if p.outside_data %}outside data ({{ p.outside_data.untrusted_source.ref }},
 counted at {{ "%g"|format(p.outside_data.relevance) }} of its weight){% if p.members %} and {% endif %}{% endif %}{% if p.members or not p.outside_data %}{{ p.members }} other risk{{ "s" if p.members != 1 }}{% endif %}{% if not loop.last %};{% else %}.{% endif %}{% endfor %}
 <span class="muted">The class counts for as much as its members agree with one another;
 outside data says where the class's centre is, not how far companies differ.</span></p>{% endif %}
{% if r.class_has_moved %}<p class="note">Its reference class has changed since its starting estimate was set:{% for f, m in r.class_has_moved.items() %}
 for {{ f }}, {{ m.then.members }} other risk{{ "s" if m.then.members != 1 }}{% if m.then.outside_data %} and outside data{% endif %} then,
 {{ m.now.members }}{% if m.now.outside_data %} and outside data{% endif %} now{% if not loop.last %};{% else %}.{% endif %}{% endfor %}
 Its estimate can be pooled again by proposal, for its owner to decide.</p>{% endif %}
{% for f in r.calibration.flags %}<p class="note">{{ f.reason|capitalize }}.</p>{% endfor %}
{% if r.drivers %}<h2>Conditions it depends on</h2><div class="wrap"><table>
<tr><th>Driver</th><th>Effect when present</th></tr>
{% for d in r.drivers %}<tr><td>{{ driver_names.get(d.driver_id, d.driver_id) }}</td>
<td>{% if d.requires %}cannot happen without it{% else %}{{ "%g"|format(d.frequency_multiplier) }} times as often{% endif %}{% if d.severity_multiplier %}; each loss {{ "%g"|format(d.severity_multiplier) }} times as large{% endif %}{% if d.strikes %}; as one incident, a {{ "%g"|format(d.strikes * 100) }}% chance of a loss here{% endif %}</td></tr>{% endfor %}
</table></div>{% endif %}
{% if r.controls %}<h2>Controls</h2><div class="wrap"><table>
<tr><th>Control</th><th>Acts on</th><th>Standing</th><th class="n">Works</th><th class="n">Removes</th></tr>
{% for c in r.controls %}<tr><td>{{ c.name }}{% if c.also_affects %}
 <span class="muted">(also affects {{ c.also_affects|length }} other risk{{ "s" if c.also_affects|length > 1 }})</span>{% endif %}{% if c.moves_drivers %}
 <span class="muted">(moves {% for m in c.moves_drivers %}{{ m.name or m.driver_id }}{{ ", " if not loop.last }}{% endfor %})</span>{% endif %}</td>
<td>{{ c.acts_on }}</td><td>{{ c|standing }}</td>
<td class="n">{{ "%.0f"|format(c.reliability.now * 100) }}%</td>
<td class="n">{{ "%.0f"|format(c.expected_share_removed * 100) }}%</td></tr>{% endfor %}</table></div>
<p class="muted">"Works" is the chance it works in a year, after {{ r.controls|sum(attribute="reliability.tests_recorded")|int }} recorded test(s).
 "Removes" is the share of its factor it is expected to remove today.</p>{% endif %}
{% if r.raised_by %}<h2>Raised by</h2><ul>
{% for a in r.raised_by %}<li>{% if a.title %}<a href="/risk/{{ a.risk_id }}">{{ a.title }}</a>{% else %}A risk{% endif %} (owner {{ a.owner }}), when it happens, makes this
 {{ "%g"|format(a.frequency_multiplier) }} times as frequent for the rest of that year{% if a.following_years %} and the {{ a.following_years }} after{% endif %}.
 It happens in {{ "%.1f"|format(a.happens_in_a_year * 100) }}% of years.</li>{% endfor %}</ul>
<p class="muted">On its own this risk would happen {{ r.events_per_year_on_its_own }} times a year; with them, {{ r.events_per_year }}.</p>{% endif %}
{% if r.raises %}<h2>Raises</h2><ul>
{% for a in r.raises %}<li>When this happens, {% if a.title %}<a href="/risk/{{ a.risk_id }}">{{ a.title }}</a>{% else %}a risk{% endif %} (owner {{ a.owner }}) becomes
 {{ "%g"|format(a.frequency_multiplier) }} times as frequent for the rest of that year{% if a.following_years %} and the {{ a.following_years }} after{% endif %}.</li>{% endfor %}</ul>{% endif %}
{% if r.drivers_moved_by_controls %}<h2>Controls that move what it depends on</h2><ul>
{% for a in r.drivers_moved_by_controls %}<li>{{ a.control }} (on {{ a.on_risk }}, owner {{ a.owner }}) multiplies the odds of
 {{ a.driver }} by {{ "%g"|format(a.odds_multiplier) }} in the years it works{% if a.planned_for %}, once in place (planned for {{ a.planned_for }}){% endif %}.</li>{% endfor %}</ul>{% endif %}
{% if r.affected_by_controls %}<h2>Changed by controls on other risks</h2><ul>
{% for a in r.affected_by_controls %}<li>{{ a.control }} (on {{ a.on_risk }}, owner {{ a.owner }}) makes this
 {{ "%g"|format(a.frequency_multiplier) }} times as frequent{% if a.planned_for %}, once in place (planned for {{ a.planned_for }}){% endif %}.</li>{% endfor %}</ul>{% endif %}
{% if evidence %}<h2>Evidence</h2><div class="wrap"><table>
<tr><th>When</th><th>Factor</th><th>Kind</th><th>What</th><th>Source</th></tr>
{% for e in evidence %}<tr><td>{{ e.recorded_at[:10] }}</td><td>{{ e.factor }}</td><td>{{ e.kind }}</td>
<td>{{ e.untrusted_summary }}</td><td>{{ e.source_ref or "" }}</td></tr>{% endfor %}</table></div>{% endif %}
{% endblock %}""",
    "condition.html": """{% extends "base.html" %}{% block main %}<h1>{{ c.name }}</h1>
<p class="muted"><a href="/scope/{{ c.scope_id }}">{{ c.scope }}</a> · a condition inside the company</p>
{% if c.untrusted_description %}<p>{{ c.untrusted_description }}</p>{% endif %}
<p>{% if c.measured %}Measured in <strong>{{ c.band }}</strong>, read {{ c.read_at[:10] }}{% if c.stale %}
 <span class="state warning">(stale: the next reading is overdue)</span>{% endif %}.{% else %}Not measured now:
 each band is drawn with its chance when not measured.{% endif %}</p>
{% if c.indicator %}<p class="muted">Measured by {{ c.indicator.name }}, expected every {{ c.indicator.cadence_days }} days{% if c.indicator.last_value is not none %};
 last reading {{ "%g"|format(c.indicator.last_value) }}{% if c.indicator.unit %} {{ c.indicator.unit }}{% endif %}{% endif %}.</p>{% endif %}
<h2>Its scope in each band</h2><div class="wrap"><table>
<tr><th>Band</th>{% if c.indicator %}<th class="n">From</th>{% endif %}<th class="n">Expected annual loss</th><th class="n">Tail loss</th><th>Budget</th></tr>
{% for row in c.if_in_band %}<tr><td>{{ row.band }}</td>{% if c.indicator %}<td class="n">{% if c.indicator.bands[loop.index0]["from"] is not none %}{{ "%g"|format(c.indicator.bands[loop.index0]["from"]) }}{% endif %}</td>{% endif %}
<td class="n">{{ row.eal|money }}</td><td class="n">{{ row.tail|money }}</td>
<td class="state {{ row.budget_state }}">{{ row.budget_state }}</td></tr>{% endfor %}</table></div>
{% if c.red_line %}<p>The red line is <strong>{{ c.red_line.band }}</strong>{% if c.red_line.reading is defined %}, from a reading of {{ "%g"|format(c.red_line.reading) }}{% endif %}:
 the first band in which the scope's budget state would change, from {{ c.red_line.usual_budget_state }} to {{ c.red_line.budget_state }}.</p>
{% else %}<p class="muted">No band would change the scope's budget state.</p>{% endif %}
{% if c.risks_depending_on_it %}<h2>Risks that depend on it</h2><ul>
{% for r in c.risks_depending_on_it %}<li><a href="/risk/{{ r.risk_id }}">{{ r.title }}</a> ({{ r.scope }}):
{% for b, m in r.multipliers.items() %}{{ "%g"|format(m) }} times as frequent when {{ b }}{% if not loop.last %}; {% endif %}{% endfor %}.</li>{% endfor %}</ul>{% endif %}
{% if c.controls_it_weakens %}<h2>Controls it weakens</h2><ul>
{% for x in c.controls_it_weakens %}<li><a href="/risk/{{ x.risk_id }}">{{ x.name }}</a>:
{% for b, m in x.odds_by_band.items() %}odds it works times {{ "%g"|format(m) }} when {{ b }}{% if b in x.own_figures_for %} (its own figure){% endif %}{% if not loop.last %}; {% endif %}{% endfor %}.</li>{% endfor %}</ul>{% endif %}
{% endblock %}""",
    "decision.html": """{% extends "base.html" %}{% block main %}<h1>{{ d.untrusted_title }}</h1>
<p class="muted"><a href="/scope/{{ d.scope_id }}">{{ scope }}</a> · {{ d.status }} ·
 proposed by {{ d.proposed_by }} on {{ d.created_at[:10] }}{% if d.decided_by %} ·
 {{ d.status }} by {{ d.decided_by }} on {{ d.decided_at[:10] }}{% endif %}</p>
{% if d.untrusted_description %}<p>{{ d.untrusted_description }}</p>{% endif %}
{% if d.expected_gain %}<p>Expected to gain {{ d.expected_gain.low|money }} to {{ d.expected_gain.high|money }}
 over the next 12 months ({{ "%.0f"|format(d.expected_gain.confidence * 100) }}% sure).</p>{% endif %}
{% if d.no_longer_applies %}<p class="note">It can no longer be taken as proposed: {{ d.no_longer_applies }}</p>{% endif %}
{% for w in d.warnings or [] %}<p class="note">It {{ w }}.</p>{% endfor %}
{% if effect %}<h2>{{ effect_title }}</h2>
{% for row in effect %}<div class="card"><h2>{{ row.name }}</h2><div class="wrap"><table>
<tr><th>Measure</th><th class="n">Before</th><th class="n">After</th><th class="n">Added</th></tr>
<tr><td>Expected annual loss</td><td class="n">{{ row.eal.before|money }}</td><td class="n">{{ row.eal.after|money }}</td>
<td class="n">{{ row.added_expected_loss|money }}</td></tr>
<tr><td>Tail loss</td><td class="n">{{ row.tail.before|money }}</td><td class="n">{{ row.tail.after|money }}</td>
<td class="n">{{ row.added_tail_loss|money }}</td></tr>
<tr><td>Budget</td><td class="n state {{ row.budget_state.before }}">{{ row.budget_state.before }}</td>
<td class="n state {{ row.budget_state.after }}">{{ row.budget_state.after }}</td><td></td></tr></table></div>
{% if row.weighing %}{% set w = row.weighing %}<p><strong>Beside the gain</strong>, in the same simulated years:</p>
<dl class="facts"><dt>Expected gain</dt><dd>{{ w.expected_gain|money }}</dd>
<dt>Gain in a poor year</dt><dd>{{ w.gain_in_a_poor_year|money }} <span class="muted">(1 year in 20 is worse)</span></dd>
<dt>Chance the gain falls short of the loss it adds</dt><dd>{{ w.chance_gain_falls_short|pct }}</dd>
<dt>Added loss for each unit of gain</dt><dd>{% if w.added_loss_per_unit_of_gain is not none %}{{ "%.3g"|format(w.added_loss_per_unit_of_gain) }}{% else %}not defined: no gain is expected{% endif %}</dd></dl>{% endif %}
</div>{% endfor %}
{% if d.expected_gain %}<p class="muted">Gain and loss are shown side by side and never netted. Budgets
 limit loss alone; whether the gain is worth it is the owner's judgement. The gain is taken as
 independent of the losses.</p>{% endif %}{% endif %}
{% if d.since_taken %}{% set t = d.since_taken %}<h2>Since it was taken</h2>
<p>{{ t.losses_on_its_risks.count }} confirmed loss(es) on the risks it created, costing
 {{ t.losses_on_its_risks.total|money }}.{% if t.realised_gain is not none %} It gained {{ t.realised_gain|money }},
 {{ "within" if t.gain_was_within_the_expected_range else "outside" }} the range expected.{% endif %}</p>{% endif %}
{% endblock %}""",
    "approvals.html": """{% extends "base.html" %}{% from "macros.html" import again %}{% block main %}<h1>Approvals</h1>
<p class="muted">These take effect only when you commit them here, yourself. Deciding needs a
sign-in from the last {{ fresh_minutes }} minutes{% if not fresh %}: yours is older, so sign in again to
decide{% endif %}.</p>
{% if not drafts and not losses %}<p>Nothing is waiting for you.</p>{% endif %}
{% for d in drafts %}<div class="card" id="draft-{{ d.draft_id }}"><h2>{{ d.kind|replace("_", " ")|capitalize }}</h2>
<p class="muted">Prepared by {{ d.drafted_by }} on {{ d.created_at[:10] }}. Their reason: “{{ d.untrusted_rationale }}”</p>
{% if d.cannot_be_committed %}<p class="note">This can no longer be committed: {{ d.cannot_be_committed }}</p>
{% else %}<p><strong>Committing this will do exactly the following.</strong></p>
{% if d.facts %}<dl class="facts">{% for k, v in d.facts %}<dt>{{ k }}</dt><dd>{{ v }}</dd>{% endfor %}</dl>{% endif %}
{% for t in d.tables %}<p>{{ t.title }}</p><div class="wrap"><table><tr>{% for h in t.head %}<th>{{ h }}</th>{% endfor %}</tr>
{% for row in t.rows %}<tr>{% for c in row %}<td>{{ c }}</td>{% endfor %}</tr>{% endfor %}</table></div>{% endfor %}
{% if d.budget_rows %}<div class="wrap"><table><tr><th>Scope</th><th>Limit</th><th class="n">Now</th>
<th class="n">If committed</th></tr>
{% for r in d.budget_rows %}<tr><td>{{ r.scope }}</td><td>{{ r.label }}</td><td class="n">{{ r.now }}</td>
<td class="n {{ "new" if r.changed else "same" }}">{{ r.new }}{% if not r.changed %} (no change){% endif %}</td></tr>
{% endfor %}</table></div>{% endif %}
<details><summary>The exact record</summary><div class="wrap"><pre>{{ d.would_do|pretty }}</pre></div></details>{% endif %}
<p>{% if not fresh %}{{ again("decline" if d.cannot_be_committed else "commit") }}
{% else %}{% if not d.cannot_be_committed %}<form class="inline" method="post" action="/approvals/{{ d.draft_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="commit">
<button class="primary">Commit</button></form> {% endif %}
<form class="inline" method="post" action="/approvals/{{ d.draft_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="decline">
<button>Decline</button></form>{% endif %}</p></div>{% endfor %}
{% if losses %}<h2>Reported losses to confirm</h2>{% endif %}
{% for e in losses %}<div class="card"><p><strong>{{ e.kind|replace("_", " ")|capitalize }}</strong>
 on {{ e.occurred_at[:10] }}{% if e.cost %}, cost {{ e.cost|money }}{% endif %}
 {% if e.risk %}· {{ e.risk }}{% else %}· matches no risk{% endif %}{% if e.scope %} · {{ e.scope }}{% endif %}</p>
<p class="muted">Reported by {{ e.reported_by }}: “{{ e.untrusted_summary }}”</p>
{% if e.system %}<p>{{ e.system.name or e.system.system_id }}{% if e.system.tier %} ({{ e.system.tier|replace("_", " ") }}){% endif %}
{% if e.hours %} was down for {{ "%g"|format(e.hours) }} hour(s){% endif %}.</p>{% endif %}
{% if e.third_party %}<p>Third party behind it: {{ e.third_party.name or e.third_party.third_party }}.</p>{% endif %}
{% if e.offered_cost %}<p>No cost was reported. At the price of {{ e.offered_cost.tier|replace("_", " ") }}
 ({{ e.offered_cost.per_hour.low|money }} to {{ e.offered_cost.per_hour.high|money }} an hour), that comes to
 {{ e.offered_cost.low|money }} to {{ e.offered_cost.high|money }}. The cost that counts is the one you confirm.</p>{% endif %}
<p>{% if fresh %}{% if e.offered_cost %}<form class="inline" method="post" action="/losses/{{ e.event_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="confirm_offered">
<button class="primary">Confirm at {{ e.offered_cost.middle|money }}</button></form>
{% endif %}<form class="inline" method="post" action="/losses/{{ e.event_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="confirm">
{% if e.kind == "loss" %}<input name="cost" inputmode="decimal" size="12" aria-label="Cost, if you know it"
 placeholder="{{ "Cost you know" if e.cost or e.offered_cost else "Cost, if known" }}"> {% endif %}
<button{% if not e.offered_cost %} class="primary"{% endif %}>Confirm it happened</button></form>
<form class="inline" method="post" action="/losses/{{ e.event_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="reject">
<button>Reject</button></form>{% else %}{{ again("confirm or reject") }}{% endif %}</p></div>{% endfor %}{% endblock %}""",
}


def _money(value) -> str:
    try:
        return f"{int(float(value)):,}"
    except (TypeError, ValueError):
        return str(value)


LIMITS = {"eal": "Expected annual loss", "tail": "Tail loss", "single_risk": "Single-risk limit"}
ORIGINS = {"endogenous": "Inside the company", "exogenous": "From outside"}


def _words(text) -> str:
    return str(text).replace("_", " ")


def _limit(name: str) -> str:
    """A limit's name as a person would say it."""
    if name.startswith("intangible:"):
        return f"{_words(name.split(':', 1)[1]).capitalize()} (chance in a year)"
    if name.startswith("irreversible:"):
        what = _words(name.split(":", 1)[1]).capitalize()
        return f"{what} that cannot be undone (chance in ten years)"
    return LIMITS.get(name, _words(name).capitalize())


def _percent(value) -> str:
    return f"{float(value) * 100:.2f}%"


def _amount(row: dict, name: str, field: str) -> str:
    """One side of a limit: money, or a chance for an intangible limit."""
    chance = name.startswith(("intangible:", "irreversible:"))
    return _percent(row[field]) if chance else _money(row[field])


def _action(a: dict) -> str:
    """One waiting item, in a sentence."""
    kind = a.get("type")
    if kind == "commit_draft":
        return f"{_words(a['kind']).capitalize()} to commit"
    if kind == "confirm_loss_event":
        about = f": {a['risk']}" if a.get("risk") else ""
        return f"Reported {_words(a['kind'])} to confirm{about}"
    if kind in ("respond_to_breach", "act_on_escalated_breach"):
        lead = (
            "Breach to respond to" if kind == "respond_to_breach" else "Escalated breach to act on"
        )
        return f"{lead}: {_limit(a['limit'])}"
    title = a.get("title") or a.get("untrusted_title")
    return _words(kind).capitalize() + (f": {title}" if title else "")


def _budget_rows(budgets: list[dict]) -> list[dict]:
    """Each limit a draft would set, beside what it is now."""
    rows = []
    for b in budgets:
        now = b.get("now") or {}

        def add(label, before, after, show=_money, b=b, now=now):
            before = None if not now else before
            rows.append(
                {
                    "scope": b["scope"],
                    "label": label,
                    "now": "not set" if before is None else show(before),
                    "new": "not set" if after is None else show(after),
                    "changed": before is None or after is None or float(before) != float(after),
                }
            )

        for part, lead in (("limits", ""), ("reserve", "Held in reserve: ")):
            new, old = b[part], now.get(part) or {"intangible": {}}
            for key in ("eal", "tail"):
                if part == "limits" or float(new[key]) or float(old.get(key) or 0):
                    add(lead + LIMITS[key], old.get(key, 0), new[key])
            for harm in sorted(set(new["intangible"]) | set(old["intangible"])):
                add(
                    lead + _limit(f"intangible:{harm}"),
                    old["intangible"].get(harm, 0),
                    new["intangible"].get(harm, 0),
                    _percent,
                )
            was = old.get("irreversible") or {}
            for harm in sorted(set(new.get("irreversible") or {}) | set(was)):
                add(
                    lead + _limit(f"irreversible:{harm}"),
                    was.get(harm),
                    new["irreversible"].get(harm),
                    _percent,
                )
        if b["single_risk_limit"] is not None or now.get("single_risk_limit") is not None:
            add(LIMITS["single_risk"], now.get("single_risk_limit"), b["single_risk_limit"])
            if not now:
                rows[-1]["now"] = "not set"
    return rows


def _draft_view(draft: dict) -> dict:
    """A draft's effect laid out for reading: facts, tables, and budget rows."""
    would = draft.get("would_do") or {}
    facts, tables = [], []
    for key, value in would.items():
        if key == "budgets" or value in (None, "", []):
            continue
        if isinstance(value, list) and all(isinstance(x, dict) for x in value):
            head = [k for k in value[0] if not k.endswith("_id")]
            tables.append(
                {
                    "title": _words(key).capitalize(),
                    "head": [_words(h).capitalize() for h in head],
                    "rows": [["" if x.get(h) is None else x[h] for h in head] for x in value],
                }
            )
        else:
            text = ", ".join(map(str, value)) if isinstance(value, list) else value
            facts.append((_words(key).capitalize(), text))
    return draft | {
        "facts": facts,
        "tables": tables,
        "budget_rows": _budget_rows(would.get("budgets") or []),
    }


def _figure(value, factor: str) -> str:
    """One number of an estimate, as its factor is read: money for a size, a
    percentage for a chance, a plain rate for a frequency."""
    if factor == "magnitude":
        return _money(value)
    if factor == "vulnerability":
        return f"{float(value) * 100:.1f}%"
    return f"{float(value):.3g}"


def _standing(control: dict) -> str:
    """Where a control stands: in place, planned, or part done."""
    if control.get("planned_for"):
        done = control.get("progress") or 0
        part = f", {done * 100:.0f}% done" if done else ""
        steps = control.get("milestones") or []
        if steps:
            part += (
                " (in steps: "
                + ", ".join(f"{m['share'] * 100:.0f}% by {m['on']}" for m in steps)
                + ")"
            )
        late = control.get("late_step")
        if late:
            part += f"; the step due {late['on']} is late"
        return f"planned for {control['planned_for']}{part}"
    if control.get("from_now_on"):
        return (
            f"in place since {control.get('in_place_since')}, covering "
            f"{control.get('covers_share_of_exposure_now', 0) * 100:.0f}% of what is exposed"
        )
    return "in place"


def _risk_facts(r: dict) -> list[str]:
    """What kind of risk this is, where it is not an ordinary one."""
    facts = []
    if r.get("harm_class"):
        facts.append(f"Not priced: a harm to {_words(r['harm_class'])}.")
    if r.get("irreversible"):
        facts.append("It could not be undone.")
    if r.get("starts_on"):
        facts.append(
            f"It cannot happen before {r['starts_on']}"
            + (" (now passed)." if r.get("live") else ", so it is not yet in the 12-month figures.")
        )
    if r.get("exposure_lasts_years"):
        facts.append(f"What is exposed stays worth having for {r['exposure_lasts_years']:g} years.")
    if r.get("precursor"):
        p = r["precursor"]
        facts.append(
            f"Watched for beforehand: {p['description']} "
            f"(expected {p['frequency']['low']:g} to {p['frequency']['high']:g} times a year)."
        )
    return facts


def _in_words(dist: dict) -> str:
    """The loss curve in a sentence, saying so plainly where most years have
    no loss at all."""
    q = {k: _money(v) for k, v in dist["quantiles"].items()}
    quiet = 1 - float(dist["chance_of_any_loss"])
    worst = f"{1 - dist['tail_level']:.0%}"
    if q["p99"] == "0":
        return (
            f"In {quiet:.1%} of years there is no loss at all. The tail loss is the average "
            f"of the worst {worst} of years, and most of those have none either: nearly all "
            "of it comes from the rare year in which this happens."
        )
    start = (
        f"In {quiet:.0%} of years there is no loss at all."
        if q["p50"] == "0"
        else f"In half of years the loss stays under {q['p50']}."
    )
    tenth = (
        "Even one year in ten has none"
        if q["p90"] == "0"
        else f"One year in ten it exceeds {q['p90']}"
    )
    tail = f"The tail loss is the average of the worst {worst} of years" + (
        "." if q["tail_starts"] == "0" else f", those above {q['tail_starts']}."
    )
    return f"{start} {tenth}, and one in a hundred exceeds {q['p99']}. {tail}"


def _loss_view(dist: dict, limits: dict) -> dict:
    """The loss curve with the measures and limits ruled on it, and its key."""
    marks = [
        {"value": dist["eal"], "cls": "now-eal", "label": "Expected annual loss"},
        {"value": dist["tail"], "cls": "now-tail", "label": "Tail loss"},
    ]
    for name in ("eal", "tail"):
        if name in limits:
            marks.append(
                {
                    "value": limits[name]["limit"],
                    "cls": f"lim-{name}",
                    "label": f"Limit on {LIMITS[name].lower()}",
                }
            )
    top = float(dist["curve"][-1][0])
    return {
        "chart": charts.exceedance(dist["curve"], marks),
        "key": [m | {"off": float(m["value"]) > 3 * top} for m in marks],
        "sentence": _in_words(dist),
    }


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def exchange_code(token_endpoint: str, fields: dict) -> dict:
    """Trade the code the provider sent back for the person's ID token."""
    body = http.request(
        token_endpoint,
        data=urllib.parse.urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        timeout=10,
        max_bytes=http.MiB,
        retries=0,  # a code is good for one exchange
    )
    return json.loads(body)


def first_run_code(
    service: Service, settings: OidcSettings, given: str | None = None
) -> str | None:
    """The code that lets the first person to sign in set Aletheia up (STACK 8),
    or None once it has been. ALETHEIA_SETUP_CODE where it is set (at least
    16 characters); otherwise a new one each start, printed to the server's
    log, which only whoever runs the server can read."""
    if service.store.read().scopes:
        return None
    code = given or os.environ.get("ALETHEIA_SETUP_CODE", "").strip()
    if code and len(code) < 16:
        raise SystemExit("ALETHEIA_SETUP_CODE must be at least 16 characters")
    where = f"{settings.public_url}/claim"
    if code:
        print(
            f"Aletheia is not set up: sign in at {where} with ALETHEIA_SETUP_CODE.", file=sys.stderr
        )
        return code
    code = secrets.token_urlsafe(18)
    print(f"Aletheia is not set up: sign in at {where} with the setup code {code}", file=sys.stderr)
    return code


def create_app(
    service: Service,
    settings: OidcSettings,
    verifier: OidcVerifier | None = None,
    exchange: Callable[[str, dict], dict] = exchange_code,
    clock: Callable[[], float] = time.time,
    setup_code: str | None = None,
) -> Starlette:
    if len(settings.session_secret) < 32:
        raise SystemExit("ALETHEIA_SESSION_SECRET must be set to at least 32 random characters")
    if not settings.client_id:
        raise SystemExit("ALETHEIA_OIDC_CLIENT_ID is not set; the web view needs it")
    verifier = verifier or OidcVerifier(settings)
    claim_code = first_run_code(service, settings, setup_code)
    secure = settings.public_url.startswith("https://")
    env = Environment(loader=DictLoader(TEMPLATES), autoescape=select_autoescape(default=True))
    env.filters["money"] = _money
    env.filters |= {"limit": _limit, "amount": _amount, "action": _action}
    env.filters["pct"] = lambda v: f"{float(v) * 100:.1f}%" if float(v) >= 0.001 else _percent(v)
    env.filters |= {"figure": _figure, "standing": _standing}
    env.filters["origin"] = lambda o: ORIGINS.get(o, o)
    env.globals |= {"meter": charts.meter, "pair": charts.pair, "swatch": charts.swatch}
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
            fresh=bool(session) and is_fresh(session),
            **context,
        )
        return HTMLResponse(html, status_code=status, headers=HEADERS)

    def message(
        request: Request, title: str, text: str, status: int, sign_in_again: bool = False
    ) -> HTMLResponse:
        return page(
            request, "message.html", status, title=title, message=text, sign_in_again=sign_in_again
        )

    def is_fresh(session: dict) -> bool:
        """Signed in at the provider within the last few minutes."""
        return clock() - session["auth_time"] <= FRESH_SECONDS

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
        state, nonce = (secrets.token_urlsafe(24) for _ in range(2))
        # A PKCE verifier must be 43 to 128 characters (RFC 7636 4.1); providers refuse shorter.
        proof = secrets.token_urlsafe(48)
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
        except (KeyError, OSError, TypeError, ValueError):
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
    async def dependence(request: Request):
        view = service.get_dependence(request.state.who, request.path_params["scope_id"])
        return page(
            request,
            "dependence.html",
            title=f"What moves together: {view['scope']['name']}",
            d=view,
            views=[
                ("nothing_shared", "Nothing shared: every risk in years of its own"),
                ("as_specified", "As specified"),
                ("with_unnamed_cause", "With a shared cause nobody named"),
                ("all_together", "All together: every risk's worst years at once"),
            ],
        )

    @signed_in
    async def scope(request: Request):
        who = request.state.who
        view = service.get_scope(who, request.path_params["scope_id"])
        dist = service.get_loss_distribution(who, view["scope"]["id"])
        horizon = service.get_horizon(who, view["scope"]["id"])
        by_origin = view["by_origin"]
        origins = [
            {"label": ORIGINS[o], "cls": cls} | by_origin[o]
            for o, cls in (("endogenous", "s3"), ("exogenous", "s4"))
        ]
        return page(
            request,
            "scope.html",
            title=view["scope"]["name"],
            s=view,
            horizon=horizon,
            decisions=service.list_decisions(who, view["scope"]["id"])["decisions"][:10],
            # Money over the years is worth showing only where something changes.
            over_money=any(
                over
                for by in ((horizon["money"] or {}).get("over_the_yearly_limit") or {}).values()
                for over in by.values()
            ),
            moving=bool(horizon["dated_changes"])
            or any(d["persistent"] or d["chance_changes_by_year"] for d in horizon["drivers"]),
            loss=_loss_view(dist, view["limits"]),
            risk_scale=max(
                (float(r["tail_contribution"]) for r in view["top_contributors"]), default=0
            ),
            child_scale=max((float(c["tail"]) for c in view["children"]), default=0),
            origins=origins,
            origin_chart=charts.split(
                [(o["label"], float(o["tail_contribution"]), o["cls"]) for o in origins]
            ),
        )

    @signed_in
    async def risk(request: Request):
        who = request.state.who
        view = service.get_risk(who, request.path_params["risk_id"])
        history, evidence = {}, []
        for factor in view["estimate"]:
            chain = service.get_estimate_history(who, view["risk_id"], factor)["chain"]
            steps = [step for step in chain if step["step"] == "evidence"]
            evidence += [step | {"factor": factor} for step in steps]
            pooled = (view["pooled_with_class"] or {}).get(factor)
            history[factor] = (
                "the stated range"
                + (f", {pooled['members']} similar risks" if pooled and pooled["members"] else "")
                + (", outside data on its class" if pooled and pooled.get("outside_data") else "")
                + (f" and {len(steps)} piece(s) of evidence" if steps else "")
            )
        scope_view = service.get_scope(who, view["scope_id"])
        drivers = {d["driver_id"]: d["name"] for d in service.list_drivers(who)["drivers"]}
        return page(
            request,
            "risk.html",
            title=view["title"],
            r=view,
            scope=scope_view["scope"]["name"],
            facts=_risk_facts(view),
            history=history,
            evidence=sorted(evidence, key=lambda e: e.get("recorded_at", "")),
            driver_names=drivers,
        )

    @signed_in
    async def decision(request: Request):
        who = request.state.who
        view = service.get_decision(who, request.path_params["decision_id"])
        if view["status"] == "proposed":
            effect, effect_title = view.get("if_taken_now"), "If it were taken now"
        elif view["status"] == "taken":
            effect, effect_title = (
                view["expected_when_taken"],
                "What it was expected to do when taken",
            )
        else:
            effect, effect_title = view["expected_when_proposed"], "What it was expected to do"
        return page(
            request,
            "decision.html",
            title=view["untrusted_title"],
            d=view,
            scope=service.get_scope(who, view["scope_id"])["scope"]["name"],
            effect=effect,
            effect_title=effect_title,
        )

    @signed_in
    async def condition(request: Request):
        view = service.get_condition(request.state.who, request.path_params["condition_id"])
        return page(request, "condition.html", title=view["name"], c=view)

    def waiting(who: Principal):
        actions = service.list_my_actions(who)["actions"]
        drafts = [
            _draft_view(service.preview_draft(who, a["draft_id"]))
            for a in actions
            if a["type"] == "commit_draft"
        ]
        return drafts, [a for a in actions if a["type"] == "confirm_loss_event"]

    @signed_in
    async def approvals(request: Request):
        drafts, losses = waiting(request.state.who)
        return page(request, "approvals.html", title="Approvals", drafts=drafts, losses=losses)

    def in_person(handler):
        """A commit: a form of ours, from a person who signed in just now.

        A stale session is refused here, with a link to sign in again: never
        redirected to the provider. The content security policy's form-action
        covers every redirect of a form's submission, so the browser would
        stop at the provider's door and show nothing (STACK 9). The approvals
        page shows that link in place of the buttons anyway."""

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
            if not is_fresh(session):
                return message(
                    request,
                    "Sign in again",
                    f"This needs a sign-in from the last {FRESH_SECONDS // 60} minutes, and yours "
                    "is older. Nothing was changed.",
                    403,
                    sign_in_again=True,
                )
            done = await handler(request, str(form.get("decision", "")))
            return RedirectResponse(f"/approvals?done={urllib.parse.quote(done)}", status_code=303)

        return wrapped

    @in_person
    async def decide_draft(request: Request, decision: str):
        out = service.commit_draft(request.state.who, request.path_params["draft_id"], decision)
        return f"The draft was {out['status']}."

    @in_person
    async def decide_loss(request: Request, decision: str):
        given = str((await request.form()).get("cost", "")).replace(",", "").strip()
        try:
            cost = float(given) if given and decision == "confirm" else None
        except ValueError:
            return "That cost is not a number. Nothing was changed."
        offered = decision == "confirm_offered"
        out = service.decide_loss(
            request.state.who,
            request.path_params["event_id"],
            "confirm" if offered else decision,
            cost,
            offered,
        )
        priced = f", at a cost of {_money(out['cost'])}" if out.get("cost") else ""
        return f"The loss event was {out['status']}{priced}."

    # --- the first-run claim (STACK 8) ---

    @signed_in
    async def claim_page(request: Request):
        open_ = not service.store.read().scopes
        return page(request, "claim.html", title="Set up Aletheia", open=open_)

    @signed_in
    async def claim(request: Request):
        session = request.state.session
        form = await request.form()
        if not hmac.compare_digest(str(form.get("csrf", "")), session["csrf"]):
            return message(
                request,
                "That could not be done",
                "The form was not sent from this site. Nothing was changed.",
                403,
            )
        if not is_fresh(session):
            return message(
                request,
                "Sign in again",
                f"This needs a sign-in from the last {FRESH_SECONDS // 60} minutes, and yours "
                "is older. Nothing was changed.",
                403,
            )
        code = str(form.get("code", "")).strip()
        if claim_code is None or not hmac.compare_digest(code.encode(), claim_code.encode()):
            raise AletheiaError("not_permitted_for_tier", "That is not the setup code.")
        who = request.state.who
        company = " ".join(str(form.get("company", "")).split())
        currency = str(form.get("currency", "")).strip().upper() or "USD"
        service.bootstrap(who, company, who.id, {"currency": currency})
        done = urllib.parse.quote(f"{company} is set up, and owned by {who.id}")
        return RedirectResponse(f"/?done={done}", status_code=303)

    # --- the feeds Aletheia publishes (DESIGN 10.8) ---

    def feed_route(what: str):
        allowed = {"snapshot": {"as_of"}, "changes": {"after", "limit"}}[what]

        def handle(request: Request):
            header = request.headers.get("authorization", "")
            if not header.lower().startswith("bearer "):
                return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
            try:
                client = verifier.feed_reader(header[7:].strip())
            except AuthError:
                return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
            query = dict(request.query_params)
            feed = request.path_params["feed"]
            if set(query) - allowed:
                return Response("unknown parameter", status_code=400)
            try:
                if what == "snapshot":
                    lines = service.feed_snapshot(client, feed, query.get("as_of"))
                else:
                    if "after" not in query:
                        return Response("changes need after", status_code=400)
                    lines = service.feed_changes(client, feed, query["after"],
                                                 query.get("limit"))  # fmt: skip
            except AletheiaError as e:
                status = 403 if e.code == "not_found" else 400
                return Response(e.message, status_code=status)
            body = "".join(json.dumps(x, separators=(",", ":")) + "\n" for x in lines)
            return Response(body, media_type="application/x-ndjson",
                            headers={"Cache-Control": "no-store"})  # fmt: skip

        return handle

    async def stylesheet(request: Request):
        return Response(CSS, media_type="text/css", headers={"Cache-Control": "max-age=3600"})

    return Starlette(
        routes=[
            Route("/", home),
            Route("/scope/{scope_id}", scope),
            Route("/scope/{scope_id}/dependence", dependence),
            Route("/risk/{risk_id}", risk),
            Route("/decision/{decision_id}", decision),
            Route("/condition/{condition_id}", condition),
            Route("/claim", claim_page),
            Route("/claim", claim, methods=["POST"]),
            Route("/approvals", approvals),
            Route("/approvals/{draft_id}", decide_draft, methods=["POST"]),
            Route("/losses/{event_id}", decide_loss, methods=["POST"]),
            Route("/login", login),
            Route("/callback", callback),
            Route("/logout", logout),
            Route("/static/app.css", stylesheet),
            Route("/feeds/v1/{feed}/snapshot", feed_route("snapshot")),
            Route("/feeds/v1/{feed}/changes", feed_route("changes")),
        ]
    )


HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; "
    "frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
