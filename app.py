import os, base64, hmac, io, secrets, sqlite3
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlencode, quote
import qrcode, qrcode.image.svg
from dotenv import load_dotenv
from flask import Flask, request, redirect, abort, Response, render_template_string

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
app = Flask(__name__)
DB = os.getenv("DB_PATH", "panipuri_v2.db")
UPI_ID = os.getenv("UPI_ID", "").strip()
UPI_NAME = os.getenv("UPI_NAME", "Pani Theory")
ADMIN = os.getenv("ADMIN_PASSWORD")
IST = timezone(timedelta(hours=5, minutes=30))
today = lambda: datetime.now(IST).strftime("%Y-%m-%d")

PG = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
if os.getenv("VERCEL") and not PG:
    raise RuntimeError("Set DATABASE_URL: SQLite cannot keep orders on Vercel")

class Conn:
    """Same interface for SQLite (your PC) and Postgres (online)."""
    def __init__(self):
        if PG:
            import psycopg
            from psycopg.rows import dict_row
            self.c = psycopg.connect(PG, autocommit=True, row_factory=dict_row, prepare_threshold=None)
        else:
            self.c = sqlite3.connect(DB, timeout=10, isolation_level=None)
            self.c.row_factory = sqlite3.Row
    def execute(self, sql, a=()):
        if PG: sql = sql.replace("?", "%s").replace("GROUP_CONCAT(", "STRING_AGG(")
        return self.c.execute(sql, a)
    def lock(self):
        """One writer at a time, so token numbers never repeat."""
        if PG:
            self.c.execute("BEGIN"); self.c.execute("SELECT pg_advisory_xact_lock(1)")
        else: self.c.execute("BEGIN IMMEDIATE")
    def close(self): self.c.close()

db = Conn

def q(sql, *a):
    c = db()
    try:
        cur = c.execute(sql, a)
        return cur.fetchall() if cur.description else []
    finally: c.close()

CATS = {"The Puri Classics": "Motherland OGs",
        "The Stuffed Theory": "A fusion twist on the Classics",
        "The Sweet Theory": "Sweet Little Indulgences",
        "The Cooler Theory": "Sip into Refreshens"}
P, T, W, C = CATS
MENU = [
    ("A1", P, "Pani Puri", 69, 1, "Crispy puris filled with flavourful potato masala and refreshing spiced water."),
    ("A2", P, "Pani Puri (Mint, Meetha, Jeera, Amchur)", 69, 1, "One bite, four flavours, endless happiness."),
    ("A3", P, "Dahi Puri", 99, 1, "Crisp puris topped with creamy curd, chutneys and crunchy sev."),
    ("A4", P, "Sev Puri", 79, 1, "A crunchy street-style favourite layered with chutneys, potatoes and sev."),
    ("B1", T, "Chick'n' Crunch Puri", 149, 1, "Crispy puris loaded with a savoury, spiced chicken filling."),
    ("B2", T, "Paneer Gourmet Puri", 139, 1, "Golden puris stuffed with flavourful, seasoned paneer."),
    ("B3", T, "Golden Corn Puri", 109, 1, "Crunchy puris filled with creamy, seasoned sweet corn."),
    ("B4", T, "Cheese Burst Puri", 139, 1, "Crisp puris with a rich, gooey cheese-filled centre."),
    ("C1", W, "Ferrero Blast", 189, 0, "Nutty, chocolatey and made for your sweetest cravings."),
    ("C2", W, "Kinder Magic", 169, 1, "A creamy, milky chocolate indulgence wrapped in crisp puris."),
    ("C3", W, "Dubai Crunch", 199, 1, "A golden crunchy delight with luscious pistachio and chocolate."),
    ("C4", W, "Brownie Sundae", 159, 1, "Your favourite brownie sundae, now with a crispy little twist."),
    ("S", C, "Buttermilk", 69, 1, "Fresh, creamy and refreshingly tangy with a hint of desi spice."),
]

def init():
    c = db()
    pk = "SERIAL PRIMARY KEY" if PG else "INTEGER PRIMARY KEY"
    for t in (f"items(id {pk}, name TEXT, price INT, active INT DEFAULT 1)",
              f"orders(id {pk}, key TEXT UNIQUE, total INT, status TEXT DEFAULT 'pending', day TEXT, "
              "token INT, note TEXT, method TEXT, printed INT DEFAULT 0, UNIQUE(day, token))",
              "lines(order_id INT, name TEXT, price INT, qty INT)"):
        c.execute("CREATE TABLE IF NOT EXISTS " + t)
    if PG:  # block Supabase's public API from reading these tables
        for t in ("items", "orders", "lines"):
            c.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
    else:  # upgrade older local databases
        have = [r["name"] for r in c.execute("PRAGMA table_info(orders)").fetchall()]
        for col, kind in (("method", "TEXT"), ("printed", "INT DEFAULT 0")):
            if col not in have: c.execute(f"ALTER TABLE orders ADD COLUMN {col} {kind}")
    for col in ("code", "category", "description"):
        if PG: c.execute(f"ALTER TABLE items ADD COLUMN IF NOT EXISTS {col} TEXT")
        elif col not in [r["name"] for r in c.execute("PRAGMA table_info(items)").fetchall()]:
            c.execute(f"ALTER TABLE items ADD COLUMN {col} TEXT")
    c.lock()  # load the menu once, replacing the old sample items
    if not c.execute("SELECT 1 FROM items WHERE code IS NOT NULL").fetchone():
        c.execute("DELETE FROM items")
        for code, cat, name, price, active, about in MENU:
            c.execute("INSERT INTO items(code,category,name,price,active,description) VALUES(?,?,?,?,?,?)",
                      (code, cat, name, price * 100, active, about))
    c.execute("COMMIT")
    c.close()

def upi(o):
    """Payment link and QR image for this order's exact amount."""
    if not UPI_ID: return None, None
    link = "upi://pay?" + urlencode({"pa": UPI_ID, "pn": UPI_NAME, "am": "%.2f" % (o["total"]/100),
                                     "cu": "INR", "tn": f"Order {o['id']}"}, quote_via=quote, safe="@")
    b = io.BytesIO()
    qrcode.make(link, image_factory=qrcode.image.svg.SvgPathFillImage).save(b)
    return link, "data:image/svg+xml;base64," + base64.b64encode(b.getvalue()).decode()

def staff(f):
    @wraps(f)
    def wrap(*a, **k):
        au = request.authorization
        if not ADMIN or not au or not hmac.compare_digest((au.password or "").encode(), ADMIN.encode()):
            return Response("Staff login needed", 401, {"WWW-Authenticate": 'Basic realm="staff"'})
        if request.method == "POST" and request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            abort(403)
        return f(*a, **k)
    return wrap

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
{% if refresh %}<meta http-equiv=refresh content={{refresh}}>{% endif %}<title>Pani Theory</title>
<style>
body{font:17px/1.5 system-ui,sans-serif;max-width:34rem;margin:auto;padding:1rem;background:#f1f7e8;color:#23160f}
h1{color:#f1f7e8;background:#1f5c38;padding:1rem;border-radius:1.5rem 1.5rem .3rem .3rem}
.row{display:flex;gap:.8rem;justify-content:space-between;align-items:center;padding:.8rem 0;border-bottom:2px dotted #8aa876;flex-wrap:wrap}
input,select,button{font:inherit;padding:.6rem;border:2px solid #1f5c38;border-radius:.5rem;background:#fff;color:#23160f}
input[type=number]{width:4.5rem}button{background:#8c2f1b;border-color:#8c2f1b;color:#fff;font-weight:700}
.token{font-size:7rem;font-weight:900;text-align:center;color:#8c2f1b;line-height:1.1}
@media print{button,form,h1{display:none}}
</style><h1>{{title}}</h1>""" 

def page(title, body, refresh=0, **k):
    return render_template_string(PAGE + body, title=title, refresh=refresh, **k)

@app.get("/")
def menu():
    items = q("SELECT * FROM items WHERE active=1 ORDER BY id")
    groups = [(c, t, [i for i in items if i["category"] == c]) for c, t in CATS.items()]
    groups.append(("More", "", [i for i in items if i["category"] not in CATS]))
    return page("Pani Theory", """<form method=post action=/order>
{% for cat, tag, list in groups if list %}<h2>{{cat}}</h2><small>{{tag}}</small>
{% for i in list %}<div class=row><label for=i{{i.id}} style=flex:1;min-width:12rem><b>{{i.name}}</b><br><small>{{i.description or ''}}</small><br><b>₹{{'%.0f'%(i.price/100) if i.price % 100 == 0 else '%.2f'%(i.price/100)}}</b></label>
<input id=i{{i.id}} type=number name=q{{i.id}} min=0 max=20 value=0 inputmode=numeric></div>{% endfor %}{% endfor %}
<p><select name=note><option>Medium</option><option>Spicy</option><option>Less spicy</option><option>Sweet</option></select>
<button>Place order</button></p></form>""", groups=groups)

@app.post("/order")
def order():
    lines = []
    for i in q("SELECT * FROM items WHERE active=1"):
        n = request.form.get(f"q{i['id']}", 0, type=int)
        if 0 < n <= 20: lines.append((i["name"], i["price"], n))
    if not lines: return redirect("/")
    total, key, d = sum(p*n for _, p, n in lines), secrets.token_urlsafe(16), today()
    c = db()
    c.execute("BEGIN")
    oid = c.execute("INSERT INTO orders(key,total,note,day,status) VALUES(?,?,?,?,'pending') RETURNING id",
                    (key, total, request.form.get("note", "")[:30], d)).fetchone()["id"]
    for l in lines:
        c.execute("INSERT INTO lines VALUES(?,?,?,?)", (oid, *l))
    c.execute("COMMIT"); c.close()
    return redirect(f"/o/{key}")

def get(key):
    r = q("SELECT * FROM orders WHERE key=?", key)
    return r[0] if r else abort(404)

@app.get("/o/<key>")
def status(key):
    o = get(key)
    if o["status"] == "pending":
        link, img = upi(o)
        return page("Pay and wait for confirmation", """{% if img %}<p style=text-align:center><a href="{{link}}"><button>Pay with UPI app</button></a></p>
<p style=text-align:center><img src="{{img}}" alt="UPI payment QR" style="width:80%;max-width:18rem"><br>{{name}}<br>{{vpa}}</p>{% endif %}<p>Order number <b>{{o.id}}</b></p><p>Pay ₹{{'%.2f'%(o.total/100)}} and tell the staff your order number. Your token appears here once payment is confirmed.</p>""", 8, o=o, link=link, img=img, name=UPI_NAME, vpa=UPI_ID)
    if o["status"] == "rejected":
        return page("Order not confirmed", "<p>Please speak to the staff at the counter.</p><p><a href=/>Order again</a></p>")
    text = {"new": "Being prepared. Say your token at the counter", "ready": "Ready. Say your token at the counter", "served": "Served. Enjoy!"}
    return page("Your token", "<div class=token>{{o.token}}</div><p>{{msg}}</p><p>Total ₹{{'%.2f'%(o.total/100)}}, paid.</p><p>{{o.day}}. Keep this page open.</p>",
                0, o=o, msg=text[o["status"]])

KOT = """<!doctype html><meta charset=utf-8><title>KOT {{o.token}}</title>
<style>@page{margin:0}body{width:48mm;margin:0;padding:2mm;font:13px monospace;color:#000}
h1{font-size:42px;margin:4px 0;text-align:center}p{margin:4px 0;text-align:center}
div{display:flex;gap:6px;border-top:1px dashed #000;padding:4px 0}@media print{button{display:none}}</style>
<p>KITCHEN ORDER</p><h1>{{o.token}}</h1><p>{{o.day}} · {{now}}<br>{{o.note}}</p>
{% for l in ls %}<div><b>{{l.qty}} ×</b><span>{{l.name}}</span></div>{% endfor %}
<button onclick=print()>Print</button><script>onload=()=>print()</script>"""

PANES = """<section><h2>New orders ({{pending|length}})</h2>
{% for o,ls in pending %}<div class=row data-id={{o.id}}><div><b>Order {{o.id}}</b>: ₹{{'%.2f'%(o.total/100)}} ({{o.note}})
{% for l in ls %}<br>{{l.qty}} × {{l.name}}{% endfor %}</div><form method=post action=/orders/{{o.id}}>
<button name=do value=Cash>Cash received</button> <button name=do value=UPI>UPI received</button> <button name=do value=reject>Reject</button></form></div>
{% else %}<p>No orders waiting.</p>{% endfor %}</section>
<section><h2>Kitchen</h2>
{% for o,ls in kot %}<div class=row><div><b>Token {{o.token}}</b> ({{o.note}})
{% for l in ls %}<br>{{l.qty}} × {{l.name}}{% endfor %}</div>
<a href=/kot/{{o.id}} target=_blank><button>{{'Reprint KOT' if o.printed else 'Print KOT'}}</button></a></div>
{% else %}<p>Confirmed orders appear here.</p>{% endfor %}</section>"""

@app.get("/orders")
@staff
def orders():
    return redirect("/kitchen")

@app.post("/orders/<int:oid>")
@staff
def decide(oid):
    c = db()
    c.lock()
    do = request.form.get("do")
    if do in ("Cash", "UPI"):
        d = today()
        n = c.execute("SELECT COALESCE(MAX(token),0)+1 AS n FROM orders WHERE day=?", (d,)).fetchone()["n"]
        c.execute("UPDATE orders SET status='new', day=?, token=?, method=? WHERE id=? AND status='pending'", (d, n, do, oid))
    elif do == "reject":
        c.execute("UPDATE orders SET status='rejected' WHERE id=? AND status='pending'", (oid,))
    c.execute("COMMIT"); c.close()
    return redirect("/kitchen")

@app.get("/kitchen")
@staff
def kitchen():
    def load(where, order):
        rows = q(f"SELECT * FROM orders WHERE day=? AND {where} ORDER BY {order}", today())
        return [(o, q("SELECT * FROM lines WHERE order_id=?", o["id"])) for o in rows]
    data = dict(pending=load("status='pending'", "id"), kot=load("status IN('new','ready','served')", "printed, token"))
    if "part" in request.args: return render_template_string(PANES, **data)
    return page("Counter and kitchen", """<style>body{max-width:75rem}#panes{display:grid;grid-template-columns:1fr 1fr;gap:2rem}
@media(max-width:700px){ #panes{grid-template-columns:1fr} }</style>
<button id=on>Turn on alerts</button><div id=panes>""" + PANES + """</div>
<script>
let audio;
const ids = () => [...panes.querySelectorAll('[data-id]')].map(e => e.dataset.id);
const seen = new Set(ids());
on.onclick = () => { audio = new AudioContext(); on.textContent = 'Alerts on'; };
async function load() {
  const r = await fetch('/kitchen?part=1');
  if (!r.ok) return;
  panes.innerHTML = await r.text();
  const fresh = ids().filter(id => !seen.has(id));
  fresh.forEach(id => seen.add(id));
  if (fresh.length && audio) { const o = audio.createOscillator(); o.connect(audio.destination); o.start(); o.stop(audio.currentTime + 0.4); }
}
panes.addEventListener('submit', async ev => {  // no page reload, so alerts stay on
  ev.preventDefault();
  await fetch(ev.target.action, {method: 'POST', body: new URLSearchParams({do: ev.submitter.value})});
  load();
});
(async function poll() { try { await load(); } catch (e) {} setTimeout(poll, 4000); })();
</script>""", **data)

@app.get("/kot/<int:oid>")
@staff
def kot(oid):
    r = q("SELECT * FROM orders WHERE id=? AND token IS NOT NULL", oid)
    if not r: abort(404)
    q("UPDATE orders SET printed=1 WHERE id=?", oid)
    return render_template_string(KOT, o=r[0], ls=q("SELECT * FROM lines WHERE order_id=?", oid),
                                  now=datetime.now(IST).strftime("%I:%M %p"))

@app.route("/admin", methods=["GET", "POST"])
@staff
def admin():
    if request.method == "POST":
        f = request.form
        name, price = f.get("name", "").strip()[:60], round(f.get("price", 0, type=float) * 100)
        cat, about = f.get("category", ""), f.get("description", "").strip()[:160]
        if name and 100 <= price <= 1000000:
            if f.get("id"): q("UPDATE items SET name=?,price=?,active=?,category=?,description=? WHERE id=?", name, price, int("active" in f), cat, about, int(f["id"]))
            else: q("INSERT INTO items(name,price,category,description) VALUES(?,?,?,?)", name, price, cat, about)
        return redirect("/admin")
    s = q("SELECT COUNT(*) n, COALESCE(SUM(total),0) t FROM orders WHERE day=? AND status IN('new','ready','served')", today())[0]
    return page("Admin", """<p>Today: {{s.n}} orders, ₹{{'%.2f'%(s.t/100)}}</p><p><a href=/kitchen>Counter and kitchen</a> <a href=/qr>Shop QR code</a> <a href=/history>Sales history</a></p>
{% for i in items %}<form method=post class=row><input type=hidden name=id value={{i.id}}><input name=name value="{{i.name}}">
<select name=category>{% for c in cats %}<option {{'selected' if c == i.category}}>{{c}}</option>{% endfor %}</select>
<input name=description value="{{i.description or ''}}" placeholder=Description style=flex:1>
<input type=number step=0.01 name=price value={{i.price/100}}><label><input type=checkbox name=active {{'checked' if i.active}}> In stock</label><button>Save</button></form>{% endfor %}
<form method=post class=row><input name=name placeholder="New item" required><select name=category>{% for c in cats %}<option>{{c}}</option>{% endfor %}</select><input name=description placeholder=Description><input type=number step=0.01 name=price placeholder=₹ required><button>Add item</button></form>""",
                s=s, cats=list(CATS), items=q("SELECT * FROM items ORDER BY code IS NULL, code, id"))

@app.get("/history")
@staff
def history():
    sold = "status IN('new','ready','served')"
    days = q(f"SELECT day, COUNT(*) n, SUM(total) t FROM orders WHERE {sold} GROUP BY day ORDER BY day DESC")
    day = request.args.get("day") or (days[0]["day"] if days else today())
    rows = q(f"""SELECT o.token, o.total, o.method, GROUP_CONCAT(l.qty || ' × ' || l.name, ', ') items
        FROM orders o JOIN lines l ON l.order_id=o.id WHERE o.day=? AND o.{sold} GROUP BY o.id ORDER BY o.token""", day)
    by = q(f"SELECT COALESCE(method,'Not recorded') m, COUNT(*) n, SUM(total) t FROM orders WHERE day=? AND {sold} GROUP BY m", day)
    return page("Sales history", """<p><a href=/admin>Back to admin</a></p>
{% for d in days %}<div class=row><a href="?day={{d.day}}">{{d.day}}</a><span>{{d.n}} orders</span><b>₹{{'%.2f'%(d.t/100)}}</b></div>
{% else %}<p>No sales yet. Confirmed orders appear here.</p>{% endfor %}
{% if rows %}<h2>Orders on {{day}}</h2>{% for b in by %}<p><b>{{b.m}}</b>: {{b.n}} orders, ₹{{'%.2f'%(b.t/100)}}</p>{% endfor %}{% for r in rows %}<div class=row><div><b>Token {{r.token}}</b> ({{r.method or 'Not recorded'}})<br>{{r['items']}}</div><b>₹{{'%.2f'%(r.total/100)}}</b></div>{% endfor %}{% endif %}""",
                days=days, rows=rows, day=day, by=by)

@app.get("/qr")
@staff
def qr():
    b = io.BytesIO()
    qrcode.make(os.getenv("PUBLIC_URL", request.url_root), image_factory=qrcode.image.svg.SvgPathFillImage, box_size=30).save(b)
    return Response(b.getvalue(), mimetype="image/svg+xml")

init()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
