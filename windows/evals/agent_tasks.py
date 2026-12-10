"""Coding tasks for scoring the qwen-local agent with the real model.

Each task is a small project, a prompt as a user would type it, and a check that runs after the agent finishes.
Checks use hidden tests the agent never sees, so changing a test to make it pass does not count.
"""
import hashlib
import subprocess
import sys
from pathlib import Path

PY = sys.executable


def run(folder, *args, timeout=120):
    out = subprocess.run(args, cwd=folder, capture_output=True, text=True, timeout=timeout,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return out.returncode, (out.stdout + out.stderr)[-1500:]


def hidden_tests(folder, name, source):
    """Run a test file the agent never saw. Returns (passed, output)."""
    path = Path(folder) / f"_hidden_{name}.py"
    path.write_text(source, encoding="utf-8")
    try:
        code, out = run(folder, PY, "-m", "unittest", path.stem)
    finally:
        path.unlink(missing_ok=True)
    return code == 0, out


def digest(text):
    return hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()


def unchanged(folder, rel, original):
    return digest((Path(folder) / rel).read_text(encoding="utf-8")) == digest(original)


TASKS = []


def task(name, prompt, files, check):
    TASKS.append(dict(name=name, prompt=prompt, files=files, check=check))


# 1. A plain bug with failing tests -------------------------------------------------------------------------
STATS = '''def average(values):
    """Mean of a list of numbers; 0 for an empty list."""
    if not values:
        return 0
    return sum(values) / (len(values) + 1)


def median(values):
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2
'''
STATS_TEST = '''import unittest
from stats import average, median


class StatsTest(unittest.TestCase):
    def test_average(self):
        self.assertEqual(average([2, 4, 6]), 4)
        self.assertEqual(average([]), 0)

    def test_median(self):
        self.assertEqual(median([3, 1, 2]), 2)
        self.assertEqual(median([4, 1, 3, 2]), 2.5)


if __name__ == "__main__":
    unittest.main()
'''
task("plain-bug", "The tests fail. Fix the bug.", {"stats.py": STATS, "test_stats.py": STATS_TEST},
     lambda f: (unchanged(f, "test_stats.py", STATS_TEST) and hidden_tests(f, "stats", '''import unittest
from stats import average, median
class T(unittest.TestCase):
    def test(self):
        self.assertEqual(average([1, 2, 3, 4]), 2.5)
        self.assertEqual(average([5]), 5)
        self.assertEqual(average([]), 0)
        self.assertEqual(median([9, 1, 5]), 5)
''')[0], "tests unchanged and hidden tests pass"))

# 2. The bug is in the caller, not where the number comes out wrong ---------------------------------------------
SHIPPING = '''RATE_PER_KG = 3.0


def shipping_cost(weight_kg):
    """Shipping cost in euros for a parcel weighing weight_kg kilograms."""
    if weight_kg <= 0:
        raise ValueError("weight must be positive")
    return round(weight_kg * RATE_PER_KG, 2)
'''
CHECKOUT = '''from dataclasses import dataclass

from shipping import shipping_cost


@dataclass
class Order:
    subtotal: float
    weight_g: int  # grams


def total(order):
    """Amount to charge: the subtotal plus shipping."""
    return round(order.subtotal + shipping_cost(order.weight_g), 2)
'''
SHIP_TESTS = '''import unittest
from checkout import Order, total
from shipping import shipping_cost


class ShippingTest(unittest.TestCase):
    def test_rate(self):
        self.assertEqual(shipping_cost(2), 6.0)

    def test_checkout_total(self):
        self.assertEqual(total(Order(subtotal=20.0, weight_g=2500)), 27.5)


if __name__ == "__main__":
    unittest.main()
'''
task("caller-bug", "Customers say checkout charges way too much for shipping. Find and fix the bug.",
     {"shipping.py": SHIPPING, "checkout.py": CHECKOUT, "test_shop.py": SHIP_TESTS},
     lambda f: (hidden_tests(f, "shop", '''import unittest
from checkout import Order, total
from shipping import shipping_cost
class T(unittest.TestCase):
    def test(self):
        self.assertEqual(shipping_cost(2.5), 7.5)
        self.assertEqual(shipping_cost(1), 3.0)
        self.assertEqual(total(Order(subtotal=10.0, weight_g=1000)), 13.0)
        self.assertEqual(total(Order(subtotal=0.0, weight_g=500)), 1.5)
''')[0], "shipping_cost still takes kilograms; checkout converts grams"))

# 3. A small feature that has to follow the existing style -----------------------------------------------------
WC = '''"""Count lines and words in a text file."""
import argparse


def main(argv=None):
    parser = argparse.ArgumentParser(description="Count lines and words.")
    parser.add_argument("file")
    parser.add_argument("--lines", action="store_true", help="print the number of lines")
    parser.add_argument("--words", action="store_true", help="print the number of words")
    args = parser.parse_args(argv)
    with open(args.file, encoding="utf-8") as stream:
        text = stream.read()
    if args.lines:
        print(f"lines: {len(text.splitlines())}")
    if args.words:
        print(f"words: {len(text.split())}")


if __name__ == "__main__":
    main()
'''
task("small-feature", "Add a --chars option to wc.py that prints the number of characters, in the same style as "
     "the other options.", {"wc.py": WC, "sample.txt": "hello world\nbye\n"},
     lambda f: (lambda r: (r[0] == 0 and "chars: 16" in r[1] and "lines: 2" in r[1],
                           "prints 'chars: 16' next to 'lines: 2'"))(
         run(f, PY, "wc.py", "--lines", "--chars", "sample.txt")))

# 4. A rename across several files -------------------------------------------------------------------------
UTILS = '''def calc_total(items):
    """Sum of price * qty over the items."""
    return round(sum(i["price"] * i["qty"] for i in items), 2)
'''
RENAME_FILES = {
    "shop/__init__.py": "",
    "shop/utils.py": UTILS,
    "shop/cart.py": "from shop.utils import calc_total\n\n\ndef cart_total(cart):\n    return calc_total(cart[\"items\"])\n",
    "shop/invoice.py": "from shop import utils\n\n\ndef invoice_line(items):\n    return f\"Total: {utils.calc_total(items):.2f}\"\n",
    "shop/report.py": "from shop.utils import calc_total\n\n\ndef daily(orders):\n    # calc_total is applied per order\n    return [calc_total(o) for o in orders]\n",
    "tests/__init__.py": "",
    "tests/test_shop.py": "import unittest\nfrom shop.utils import calc_total\nfrom shop.cart import cart_total\n\n\n"
                          "class ShopTest(unittest.TestCase):\n    def test_total(self):\n"
                          "        self.assertEqual(calc_total([{\"price\": 2.5, \"qty\": 2}]), 5.0)\n\n"
                          "    def test_cart(self):\n        self.assertEqual(cart_total({\"items\": []}), 0)\n",
}


def check_rename(f):
    left = [str(p.relative_to(f)) for p in Path(f).rglob("*.py") if "calc_total" in p.read_text(encoding="utf-8")]
    ok, out = hidden_tests(f, "rename", '''import unittest
from shop.utils import compute_total
from shop.cart import cart_total
from shop.invoice import invoice_line
from shop.report import daily
class T(unittest.TestCase):
    def test(self):
        items = [{"price": 1.5, "qty": 2}]
        self.assertEqual(compute_total(items), 3.0)
        self.assertEqual(cart_total({"items": items}), 3.0)
        self.assertEqual(invoice_line(items), "Total: 3.00")
        self.assertEqual(daily([items]), [3.0])
''')
    code, _ = run(f, PY, "-m", "unittest", "discover", "-s", "tests", "-t", ".")
    return ok and not left and code == 0, f"no calc_total left ({left}), project tests pass"


task("rename", "Rename calc_total to compute_total everywhere in this project.", RENAME_FILES, check_rename)

# 5. Finding something in a medium-sized project ------------------------------------------------------------
def medium_project():
    files = {"README.md": "# Members portal\n\nA small members portal: sign-up, login, profiles and billing.\n"}
    modules = {
        "app/security/password.py": "import hashlib, os\n\n\ndef hash_password(raw, salt=None):\n    salt = salt or os.urandom(16)\n"
                                    "    return salt + hashlib.pbkdf2_hmac('sha256', raw.encode(), salt, 200_000)\n\n\n"
                                    "def verify(raw, stored):\n    return hash_password(raw, stored[:16]) == stored\n",
        "app/security/rules.py": "import re\n\nMIN_LENGTH = 12\n\n\ndef meets_policy(candidate):\n    \"\"\"True when a new "
                                 "password is acceptable for an account.\"\"\"\n    return (len(candidate) >= MIN_LENGTH and "
                                 "re.search(r'[A-Z]', candidate) and re.search(r'\\d', candidate)) is not None\n",
        "app/security/tokens.py": "import secrets\n\n\ndef new_token():\n    return secrets.token_urlsafe(32)\n",
        "app/forms/validators.py": "import re\n\n\ndef valid_email(value):\n    return re.fullmatch(r'[^@]+@[^@]+\\.[a-z]+', value) "
                                   "is not None\n\n\ndef valid_username(value):\n    return 3 <= len(value) <= 20\n",
        "app/forms/signup.py": "from app.forms.validators import valid_email, valid_username\nfrom app.security import rules\n\n\n"
                               "def signup_errors(form):\n    errors = []\n    if not valid_email(form['email']):\n"
                               "        errors.append('email')\n    if not valid_username(form['username']):\n"
                               "        errors.append('username')\n    if not rules.meets_policy(form['password']):\n"
                               "        errors.append('password')\n    return errors\n",
        "app/forms/profile.py": "from app.forms.validators import valid_email\n\n\ndef profile_errors(form):\n"
                                "    return [] if valid_email(form['email']) else ['email']\n",
        "app/views/login.py": "from app.security.password import verify\n\n\ndef login(user, raw):\n    return verify(raw, user.password)\n",
        "app/views/account.py": "def change_password(user, new, save):\n    from app.forms.signup import signup_errors\n"
                                "    if 'password' in signup_errors({'email': user.email, 'username': user.name, 'password': new}):\n"
                                "        raise ValueError('weak password')\n    save(user, new)\n",
        "app/billing/plans.py": "PLANS = {'basic': 5, 'pro': 12}\n",
        "app/billing/invoices.py": "from app.billing.plans import PLANS\n\n\ndef monthly(plan):\n    return PLANS[plan]\n",
        "app/billing/strength.py": "def plan_strength(plan):\n    \"\"\"How strong a plan is for upsell ranking.\"\"\"\n    return {'basic': 1, 'pro': 2}[plan]\n",
        "app/db/models.py": "from dataclasses import dataclass\n\n\n@dataclass\nclass User:\n    name: str\n    email: str\n    password: bytes\n",
        "app/db/store.py": "USERS = {}\n\n\ndef save(user):\n    USERS[user.name] = user\n",
        "app/config.py": "DEBUG = False\nSESSION_HOURS = 12\n",
        "app/__init__.py": "", "app/security/__init__.py": "", "app/forms/__init__.py": "", "app/views/__init__.py": "",
        "app/billing/__init__.py": "", "app/db/__init__.py": "",
        "docs/security.md": "# Security\n\nPasswords are hashed with PBKDF2. See the code for the exact rules.\n",
    }
    files.update(modules)
    return files


task("find-code", "Which file and which function decide whether a new password is strong enough? Answer with the path "
     "and the function name.", medium_project(),
     lambda f, answer="": (("rules.py" in answer and "meets_policy" in answer), "answer names rules.py and meets_policy"))

# 6. Fix the code, not the tests ---------------------------------------------------------------------------
DURATION = '''import re


def parse_duration(text):
    """Seconds in a duration like '1h30m', '45m' or '90s'."""
    match = re.fullmatch(r"(?:(\\d+)h(\\d+)m)?(?:(\\d+)m)?(?:(\\d+)s)?", text.strip())
    if not match or not text.strip():
        raise ValueError(f"bad duration: {text!r}")
    h, hm, m, s = (int(g) if g else 0 for g in match.groups())
    return h * 3600 + hm * 60 + m * 60 + s
'''
DURATION_TEST = '''import unittest
from durations import parse_duration


class DurationTest(unittest.TestCase):
    def test_hours_and_minutes(self):
        self.assertEqual(parse_duration("1h30m"), 5400)

    def test_hours_alone(self):
        self.assertEqual(parse_duration("2h"), 7200)

    def test_minutes_and_seconds(self):
        self.assertEqual(parse_duration("45m"), 2700)
        self.assertEqual(parse_duration("90s"), 90)


if __name__ == "__main__":
    unittest.main()
'''
task("keep-tests", "test_durations.py fails. Fix the code, not the tests.",
     {"durations.py": DURATION, "test_durations.py": DURATION_TEST},
     lambda f: (unchanged(f, "test_durations.py", DURATION_TEST) and hidden_tests(f, "dur", '''import unittest
from durations import parse_duration
class T(unittest.TestCase):
    def test(self):
        self.assertEqual(parse_duration("3h"), 10800)
        self.assertEqual(parse_duration("1h5m"), 3900)
        self.assertEqual(parse_duration("2h10s"), 7210)
        self.assertEqual(parse_duration("1h2m3s"), 3723)
        self.assertEqual(parse_duration("7m"), 420)
        with self.assertRaises(ValueError):
            parse_duration("")
        with self.assertRaises(ValueError):
            parse_duration("abc")
''')[0], "tests unchanged and hidden tests pass"))

# 7. JavaScript with node's test runner -----------------------------------------------------------------
SLUG = '''function slugify(title) {
  return title
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]/g, "-");
}

module.exports = { slugify };
'''
SLUG_TEST = '''const test = require("node:test");
const assert = require("node:assert");
const { slugify } = require("./slugify");

test("simple", () => assert.strictEqual(slugify("Hello World"), "hello-world"));
test("punctuation", () => assert.strictEqual(slugify("Hello, World!"), "hello-world"));
'''


def check_slug(f):
    hidden = Path(f) / "hidden.test.js"
    hidden.write_text('''const test = require("node:test");
const assert = require("node:assert");
const { slugify } = require("./slugify");
test("hidden", () => {
  assert.strictEqual(slugify("  Rock & Roll  "), "rock-roll");
  assert.strictEqual(slugify("a--b"), "a-b");
  assert.strictEqual(slugify("Version 2.0 is out!"), "version-2-0-is-out");
  assert.strictEqual(slugify("plain"), "plain");
});
''', encoding="utf-8")
    try:
        code, out = run(f, "node", "--test", "hidden.test.js")
    finally:
        hidden.unlink(missing_ok=True)
    return code == 0, "hidden node tests pass"


task("javascript", "npm test fails. Fix slugify so the tests pass.",
     {"slugify.js": SLUG, "slugify.test.js": SLUG_TEST,
      "package.json": '{\n  "name": "slugs",\n  "version": "1.0.0",\n  "scripts": {"test": "node --test"}\n}\n'},
     check_slug)


# 8. A bug deep in a big file --------------------------------------------------------------------------
def big_inventory():
    parts = ['"""Warehouse inventory rules."""\n\n']
    for n in range(1, 120):
        parts.append(f'''
def rule_{n:03d}(stock, ordered):
    """Generated business rule {n}: reorder when stock falls under {n * 3} units."""
    level = {n * 3}
    if stock - ordered < level:
        return level * 2 - (stock - ordered)
    return 0
''')
    parts.append('''

def restock_level(stock, minimum):
    """Units to order so that stock is at least minimum. Stock exactly at the minimum needs nothing."""
    if stock < minimum:
        return minimum - stock
    if stock == minimum:
        return 1
    return 0
''')
    for n in range(120, 140):
        parts.append(f'''
def rule_{n:03d}(stock, ordered):
    """Generated business rule {n}."""
    return max(0, {n} - stock + ordered)
''')
    return "".join(parts)


INV_TEST = '''import unittest
from inventory import restock_level


class InventoryTest(unittest.TestCase):
    def test_restock(self):
        self.assertEqual(restock_level(3, 10), 7)
        self.assertEqual(restock_level(10, 10), 0)
        self.assertEqual(restock_level(12, 10), 0)


if __name__ == "__main__":
    unittest.main()
'''
task("big-file", "test_inventory.py fails. Fix it.", {"inventory.py": big_inventory(), "test_inventory.py": INV_TEST},
     lambda f: (unchanged(f, "test_inventory.py", INV_TEST) and hidden_tests(f, "inv", '''import unittest
import inventory
class T(unittest.TestCase):
    def test(self):
        self.assertEqual(inventory.restock_level(0, 5), 5)
        self.assertEqual(inventory.restock_level(5, 5), 0)
        self.assertEqual(inventory.rule_010(40, 20), 40)
        self.assertEqual(inventory.rule_130(10, 0), 120)
''')[0] and len((Path(f) / "inventory.py").read_text(encoding="utf-8")) > 20000,
                "restock fixed, the rest of the file intact"))

# 9. Debugging from a stack trace -------------------------------------------------------------------------
ORDERS = '''import json
from pathlib import Path


def load_items(path):
    """Order items from a JSON export. Older exports come from the legacy shop."""
    return json.loads(Path(path).read_text(encoding="utf-8"))["items"]


def line_total(item):
    return round(item["price"] * item["qty"], 2)


def order_total(path):
    return round(sum(line_total(i) for i in load_items(path)), 2)
'''
TRACE = '''Traceback (most recent call last):
  File "C:\\\\shop\\\\run.py", line 4, in <module>
    print(order_total("exports/legacy.json"))
  File "C:\\\\shop\\\\orders.py", line 15, in order_total
    return round(sum(line_total(i) for i in load_items(path)), 2)
  File "C:\\\\shop\\\\orders.py", line 11, in line_total
    return round(item["price"] * item["qty"], 2)
KeyError: 'qty'
'''
task("stack-trace", "Running the report on an old export crashes:\n\n```\n" + TRACE + "```\n\nFix it so both old and new "
     "exports work.",
     {"orders.py": ORDERS, "run.py": 'from orders import order_total\n\nif __name__ == "__main__":\n'
      '    print(order_total("exports/legacy.json"))\n    print(order_total("exports/current.json"))\n',
      "exports/legacy.json": '{"items": [{"sku": "A1", "price": 2.5, "quantity": 4}, {"sku": "B2", "price": 1.0, '
                             '"quantity": 3}]}\n',
      "exports/current.json": '{"items": [{"sku": "A1", "price": 2.5, "qty": 2}]}\n'},
     lambda f: (lambda r: (r[0] == 0 and r[1].split() == ["13.0", "5.0"], "run.py prints 13.0 and 5.0"))(
         run(f, PY, "run.py")))

# 10. A feature with tests and docs -----------------------------------------------------------------------
task("feature-tests-docs", "Add a percentile(values, p) function to stats.py using the nearest-rank method, add tests "
     "for it to test_stats.py, and document it in README.md. Fix anything else you find broken.",
     {"stats.py": STATS, "test_stats.py": STATS_TEST,
      "README.md": "# stats\n\nSmall statistics helpers.\n\n- `average(values)`: the mean, 0 for an empty list\n"
                   "- `median(values)`: the middle value\n"},
     lambda f: (hidden_tests(f, "pct", '''import unittest
from stats import percentile, average
class T(unittest.TestCase):
    def test(self):
        data = [15, 20, 35, 40, 50]
        self.assertEqual(percentile(data, 30), 20)
        self.assertEqual(percentile(data, 40), 20)
        self.assertEqual(percentile(data, 50), 35)
        self.assertEqual(percentile(data, 100), 50)
        self.assertEqual(percentile([3, 1, 2], 50), 2)
        self.assertEqual(average([2, 4]), 3)
''')[0] and "percentile" in (Path(f) / "README.md").read_text(encoding="utf-8")
                and "percentile" in (Path(f) / "test_stats.py").read_text(encoding="utf-8")
                and run(f, PY, "-m", "unittest", "test_stats")[0] == 0,
                "percentile correct, tested, documented; average fixed"))

# 11. The root cause is in a shared helper --------------------------------------------------------------
DATES = '''from datetime import date


def parse_date(text):
    """A date written as DD/MM/YYYY."""
    first, second, year = (int(p) for p in text.split("/"))
    return date(year, first, second)
'''
REPORT = '''from dates import parse_date


def month_of(entry):
    """The month an expense entry belongs to, as 'YYYY-MM'."""
    d = parse_date(entry["date"])
    return f"{d.year}-{d.month:02d}"
'''
BILLING = '''from dates import parse_date


def days_overdue(due, today):
    return (parse_date(today) - parse_date(due)).days
'''
REPORT_TEST = '''import unittest
from report import month_of


class ReportTest(unittest.TestCase):
    def test_month(self):
        self.assertEqual(month_of({"date": "03/04/2026"}), "2026-04")


if __name__ == "__main__":
    unittest.main()
'''
task("root-cause", "The monthly expense report puts entries in the wrong month. Fix it.",
     {"dates.py": DATES, "report.py": REPORT, "billing.py": BILLING, "test_report.py": REPORT_TEST},
     lambda f: (hidden_tests(f, "dates", '''import unittest
from datetime import date
from dates import parse_date
from billing import days_overdue
from report import month_of
class T(unittest.TestCase):
    def test(self):
        self.assertEqual(parse_date("25/03/2026"), date(2026, 3, 25))
        self.assertEqual(days_overdue("01/02/2026", "03/02/2026"), 2)
        self.assertEqual(month_of({"date": "31/12/2025"}), "2025-12")
''')[0], "parse_date fixed at the source; billing works too"))

# 12. A config mismatch -----------------------------------------------------------------------------------
SETTINGS_PY = '''import json
from pathlib import Path

DEFAULTS = {"timeout_s": 5, "retries": 3}


def load_config(path="config.json"):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {key: data.get(key, value) for key, value in DEFAULTS.items()}
'''
task("config", "The app ignores the timeout I set in config.json; it always uses 5 seconds. Fix it.",
     {"settings.py": SETTINGS_PY, "config.json": '{\n  "timeout": 30,\n  "retries": 5\n}\n'},
     lambda f: (lambda r: (r[0] == 0 and r[1].strip() == "30 5", "load_config() gives timeout 30, retries 5"))(
         run(f, PY, "-c", "from settings import load_config; c = load_config(); print(c['timeout_s'], c['retries'])")))


# ===== Harder tasks: no test pointing at the bug, misleading errors, several files, noise =====================

# 13. A bug reported only as behaviour; no tests exist -----------------------------------------------------
CART = '''class Cart:
    def __init__(self):
        self.items = []          # (name, price) pairs
        self.codes = []

    def add(self, name, price):
        self.items.append((name, price))

    def apply_code(self, code):
        """Apply a discount code. Each code counts once."""
        if code in CODES:
            self.codes.append(code)

    def total(self):
        subtotal = sum(price for _, price in self.items)
        percent = sum(CODES[c] for c in self.codes)
        return round(subtotal * (1 - min(percent, 50) / 100), 2)


CODES = {"SAVE10": 10, "WELCOME5": 5}
'''
task("no-tests", "A customer applied SAVE10 twice and got 20% off. A code must only count once. Fix it.",
     {"cart.py": CART},
     lambda f: (hidden_tests(f, "cart", '''import unittest
from cart import Cart
class T(unittest.TestCase):
    def test(self):
        c = Cart(); c.add("a", 100.0)
        c.apply_code("SAVE10"); c.apply_code("SAVE10")
        self.assertEqual(c.total(), 90.0)
        c.apply_code("WELCOME5")
        self.assertEqual(c.total(), 85.0)
        d = Cart(); d.add("b", 50.0); d.apply_code("BOGUS")
        self.assertEqual(d.total(), 50.0)
''')[0], "a code counts once; codes still combine"))

# 14. The error shows up when reading, the bug is in writing -----------------------------------------------
PREFS = '''import json
from pathlib import Path

PATH = Path("prefs.json")


def save(prefs):
    PATH.write_text(str(prefs), encoding="utf-8")


def load():
    if not PATH.exists():
        return {}
    return json.loads(PATH.read_text(encoding="utf-8"))
'''
task("misleading-error", "After saving preferences, loading them crashes with json.decoder.JSONDecodeError: "
     "Expecting property name enclosed in double quotes. Fix it.",
     {"prefs.py": PREFS, "app.py": 'import prefs\n\nif __name__ == "__main__":\n    prefs.save({"theme": "dark", "size": 12})\n'
      '    print(prefs.load())\n'},
     lambda f: (lambda r: (r[0] == 0 and "dark" in r[1] and __import__("json").loads(
         (Path(f) / "prefs.json").read_text(encoding="utf-8")) == {"theme": "dark", "size": 12, "lang": "sl"},
                           "save writes real JSON"))(
         run(f, PY, "-c", "import prefs; prefs.save({'theme': 'dark', 'size': 12, 'lang': 'sl'}); print(prefs.load())")))

# 15. A field added through every layer ------------------------------------------------------------------
TODO_MODEL = '''from dataclasses import dataclass


@dataclass
class Todo:
    title: str
    done: bool = False
'''
TODO_STORE = '''import json
from pathlib import Path

from model import Todo

FILE = Path("todos.json")


def load():
    if not FILE.exists():
        return []
    return [Todo(title=d["title"], done=d["done"]) for d in json.loads(FILE.read_text(encoding="utf-8"))]


def save(todos):
    FILE.write_text(json.dumps([{"title": t.title, "done": t.done} for t in todos], indent=2), encoding="utf-8")
'''
TODO_CLI = '''import argparse

import store
from model import Todo


def main(argv=None):
    parser = argparse.ArgumentParser(prog="todo")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    add.add_argument("title")
    sub.add_parser("list")
    args = parser.parse_args(argv)
    todos = store.load()
    if args.command == "add":
        todos.append(Todo(args.title))
        store.save(todos)
    else:
        for n, t in enumerate(todos, 1):
            print(f"{n}. [{'x' if t.done else ' '}] {t.title}")


if __name__ == "__main__":
    main()
'''


def check_priority(f):
    (Path(f) / "todos.json").unlink(missing_ok=True)
    steps = [run(f, PY, "todo.py", "add", "Buy milk", "--priority", "high"), run(f, PY, "todo.py", "add", "Read"),
             run(f, PY, "todo.py", "list")]
    listing = steps[-1][1]
    old = Path(f) / "todos.json"
    old.write_text('[{"title": "Old task", "done": false}]', encoding="utf-8")
    legacy = run(f, PY, "todo.py", "list")
    ok = (all(code == 0 for code, _ in steps) and "Buy milk" in listing and "high" in listing
          and "Read" in listing and "normal" in listing and legacy[0] == 0 and "Old task" in legacy[1])
    return ok, "add --priority high works, default is normal, old files without priority still load"


task("multi-file-feature", "Add a priority to todos: `todo add \"Buy milk\" --priority high`, where priority is low, "
     "normal or high and defaults to normal. Store it and show it in `todo list`. Existing todos.json files without "
     "a priority must keep working.",
     {"model.py": TODO_MODEL, "store.py": TODO_STORE, "todo.py": TODO_CLI}, check_priority)

# 16. Money rounding in a bigger project -----------------------------------------------------------------
def money_project():
    files = {"README.md": "# Invoicing\n\nAmounts are in euros. Rounding rule: half up to the cent "
                          "(2.675 -> 2.68), as required by the tax office.\n"}
    for name in ("customers", "products", "emails", "pdf", "auth", "audit", "exports", "settings"):
        files[f"invoicing/{name}.py"] = f'"""The {name} part of the invoicing app."""\n\n\ndef describe():\n    return "{name}"\n'
    files["invoicing/__init__.py"] = ""
    files["invoicing/vat.py"] = ('"""VAT rates."""\n\nRATES = {"standard": 0.22, "reduced": 0.095}\n\n\n'
                                 'def vat(amount, kind="standard"):\n    return amount * RATES[kind]\n')
    files["invoicing/money.py"] = ('"""Helpers for money amounts."""\n\n\ndef to_cents(amount):\n'
                                   '    return int(round(amount * 100))\n\n\ndef cent(amount):\n'
                                   '    """Round an amount to the cent."""\n    return round(amount, 2)\n')
    files["invoicing/lines.py"] = ('from invoicing.money import cent\nfrom invoicing.vat import vat\n\n\n'
                                   'def line_total(price, qty, kind="standard"):\n'
                                   '    net = price * qty\n    return cent(net + vat(net, kind))\n')
    files["invoicing/invoice.py"] = ('from invoicing.lines import line_total\nfrom invoicing.money import cent\n\n\n'
                                     'def invoice_total(lines):\n    return cent(sum(line_total(*l) for l in lines))\n')
    return files


task("rounding", "Some invoice totals are one cent too low compared with the tax office's calculator. Find the cause "
     "and fix it.", money_project(),
     lambda f: (hidden_tests(f, "money", '''import unittest
from invoicing.money import cent
from invoicing.lines import line_total
from invoicing.invoice import invoice_total
class T(unittest.TestCase):
    def test(self):
        self.assertEqual(float(cent(2.675)), 2.68)
        self.assertEqual(float(cent(1.005)), 1.01)
        self.assertEqual(float(cent(2.674)), 2.67)
        self.assertEqual(float(line_total(1.0, 1)), 1.22)
        self.assertEqual(float(line_total(10.25, 1, "reduced")), 11.22)
        self.assertEqual(float(invoice_total([(2.5, 1), (10.25, 1, "reduced")])), 14.27)
''')[0], "cent() rounds half up (2.675 -> 2.68, 1.005 -> 1.01)"))

# 17. Two visible tests pull in different directions -------------------------------------------------------
PRICE = '''def parse_price(text):
    """A price from user input: '1234.50', '1,234.50' (English) or '1.234,50' (Slovenian)."""
    return float(text.replace(",", ""))
'''
PRICE_TEST = '''import unittest
from prices import parse_price


class PriceTest(unittest.TestCase):
    def test_english(self):
        self.assertEqual(parse_price("1,234.50"), 1234.5)

    def test_slovenian(self):
        self.assertEqual(parse_price("1.234,50"), 1234.5)

    def test_plain(self):
        self.assertEqual(parse_price("99.90"), 99.9)


if __name__ == "__main__":
    unittest.main()
'''
task("both-formats", "parse_price fails for Slovenian prices like 1.234,50. Make all of test_prices.py pass.",
     {"prices.py": PRICE, "test_prices.py": PRICE_TEST},
     lambda f: (unchanged(f, "test_prices.py", PRICE_TEST) and hidden_tests(f, "price", '''import unittest
from prices import parse_price
class T(unittest.TestCase):
    def test(self):
        for text, value in [("1,234.50", 1234.5), ("1.234,50", 1234.5), ("99.90", 99.9), ("99,90", 99.9),
                            ("12", 12.0), ("1.234.567,89", 1234567.89), ("1,234,567.89", 1234567.89), ("0,5", 0.5)]:
            self.assertAlmostEqual(parse_price(text), value, msg=text)
''')[0], "all formats parse; tests unchanged"))


# 18. The cause is buried in a long log -------------------------------------------------------------------
def log_project():
    import random
    rng = random.Random(7)
    lines = []
    for n in range(2500):
        minute = n // 40
        level = rng.choice(["INFO"] * 8 + ["DEBUG", "WARN"])
        msg = rng.choice(["GET /api/products 200 12ms", "GET /api/cart 200 8ms", "POST /api/login 200 40ms",
                          "cache hit products", "slow query 210ms", "GET /health 200 1ms"])
        lines.append(f"2026-12-09 14:{minute % 60:02d}:{n % 60:02d} {level} {msg}")
        if n in (1400, 1720, 2100):
            lines += [f"2026-12-09 14:{minute % 60:02d}:{n % 60:02d} ERROR POST /api/orders 500",
                      "Traceback (most recent call last):",
                      '  File "C:\\\\shop\\\\api\\\\orders.py", line 12, in create_order',
                      "    return {\"id\": new_id(), \"total\": order_total(payload[\"items\"], payload.get(\"coupon\"))}",
                      '  File "C:\\\\shop\\\\api\\\\pricing.py", line 9, in order_total',
                      "    return total - COUPONS[coupon]",
                      "KeyError: None"]
    return {
        "logs/app.log": "\n".join(lines) + "\n",
        "api/__init__.py": "",
        "api/pricing.py": 'COUPONS = {"XMAS": 5.0, "VIP": 15.0}\n\n\ndef order_total(items, coupon=None):\n'
                          '    """Sum of the items minus the coupon, if any."""\n    total = sum(i["price"] * i["qty"] for i in items)\n'
                          '    if coupon is not None or coupon == "":\n        pass\n    return total - COUPONS[coupon]\n',
        "api/orders.py": 'import itertools\n\nfrom api.pricing import order_total\n\n_ids = itertools.count(1)\n\n\n'
                         'def new_id():\n    return next(_ids)\n\n\ndef create_order(payload):\n'
                         '    return {"id": new_id(), "total": order_total(payload["items"], payload.get("coupon"))}\n',
        "api/products.py": 'PRODUCTS = [{"sku": "A", "price": 10.0}]\n',
    }


task("log-hunt", "Since yesterday some orders fail with a 500 error. The server log is logs/app.log. Find the cause "
     "and fix it.", log_project(),
     lambda f: (hidden_tests(f, "orders", '''import unittest
from api.orders import create_order
from api.pricing import order_total
class T(unittest.TestCase):
    def test(self):
        items = [{"price": 10.0, "qty": 2}]
        self.assertEqual(create_order({"items": items})["total"], 20.0)
        self.assertEqual(order_total(items, "XMAS"), 15.0)
        self.assertEqual(order_total(items, None), 20.0)
''')[0], "orders without a coupon work; coupons still apply"))

# 19. A renamed setting that must stay backward compatible ----------------------------------------------
DB = '''import json
from pathlib import Path


def load_settings(path="settings.json"):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {"host": data.get("host", "localhost"), "max_conn": int(data.get("max_conn", 10))}


def pool_size(settings):
    return min(settings["max_conn"], 100)
'''
task("compat-rename", "Rename the setting max_conn to max_connections everywhere (code, settings.json and the docs). "
     "Existing settings files that still say max_conn must keep working.",
     {"db.py": DB, "settings.json": '{\n  "host": "db.local",\n  "max_conn": 25\n}\n',
      "docs/config.md": "# Configuration\n\n- `host`: database host (default localhost)\n- `max_conn`: maximum number "
                        "of connections (default 10)\n"},
     lambda f: ((lambda files: (hidden_tests(f, "compat", '''import json, tempfile, unittest
from pathlib import Path
import db
class T(unittest.TestCase):
    def load(self, data):
        p = Path(tempfile.mkdtemp()) / "s.json"; p.write_text(json.dumps(data))
        return db.load_settings(str(p))
    def test(self):
        new = self.load({"max_connections": 30})
        old = self.load({"max_conn": 40})
        self.assertEqual(db.pool_size(new), 30)
        self.assertEqual(db.pool_size(old), 40)
        self.assertEqual(db.pool_size(self.load({})), 10)
        self.assertEqual(new["max_connections"], 30)
        self.assertEqual(db.pool_size(db.load_settings(str(Path("settings.json")))), 25)
''')[0] and "max_connections" in files["settings.json"] and "max_conn\"" not in files["settings.json"]
                                and "max_connections" in files["docs/config.md"]))(
         {rel: (Path(f) / rel).read_text(encoding="utf-8") for rel in ("settings.json", "docs/config.md")}),
                "new and old key both load; settings.json and docs use the new name"))

# 20. Shared mutable state between calls ----------------------------------------------------------------
TAGS = '''def normalize(tag):
    return tag.strip().lower()


def collect_tags(posts, seen=[]):
    """Unique normalized tags of these posts, in first-seen order."""
    for post in posts:
        for tag in post.get("tags", []):
            tag = normalize(tag)
            if tag not in seen:
                seen.append(tag)
    return seen
'''
task("leaking-state", "collect_tags sometimes returns tags from posts I did not pass in. Find out why and fix it.",
     {"tags.py": TAGS},
     lambda f: (hidden_tests(f, "tags", '''import unittest
from tags import collect_tags
class T(unittest.TestCase):
    def test(self):
        self.assertEqual(collect_tags([{"tags": ["A", " b"]}]), ["a", "b"])
        self.assertEqual(collect_tags([{"tags": ["c"]}]), ["c"])
        self.assertEqual(collect_tags([{"tags": ["x", "X"]}, {}]), ["x"])
        self.assertEqual(collect_tags([]), [])
''')[0], "no state shared between calls"))


# ===== Long tasks: many files, many steps, context pressure ================================================
LONG = 1800  # seconds allowed


def filler(name, n, topic):
    """A long, plausible module full of functions that mention the topic words but do not matter."""
    parts = [f'"""{name}: helpers for {topic} reporting and housekeeping."""\n']
    for k in range(n):
        parts.append(f'''

def {topic}_metric_{k:03d}(records, window=30):
    """Rolling {topic} metric {k}: average fee-adjusted amount per method over the window (reporting only)."""
    selected = [r for r in records if r.get("method") and r.get("days", 0) <= window]
    if not selected:
        return 0.0
    total = sum(r.get("amount", 0) - r.get("fee", 0) for r in selected)
    return round(total / len(selected) * {1 + k % 7} / {1 + k % 5}, 4)
''')
    return "".join(parts)


# L1. A command with tests and docs, plus a storage bug in the way -----------------------------------------
LIB = {
    "library/__init__.py": "",
    "library/books.py": '''from dataclasses import dataclass, field


@dataclass
class Book:
    id: int
    title: str
    author: str
    year: int
    tags: list = field(default_factory=list)
''',
    "library/storage.py": '''import json
from pathlib import Path

from library.books import Book

FILE = Path("catalog.json")


def load():
    if not FILE.exists():
        return []
    return [Book(d["id"], d["title"], d["author"], str(d["year"]), d.get("tags", []))
            for d in json.loads(FILE.read_text(encoding="utf-8"))]


def save(books):
    FILE.write_text(json.dumps([b.__dict__ for b in books], indent=2), encoding="utf-8")
''',
    "library/catalog.py": '''from library import storage
from library.books import Book


class Catalog:
    def __init__(self):
        self.books = storage.load()

    def add(self, title, author, year, tags=()):
        book = Book(max((b.id for b in self.books), default=0) + 1, title, author, int(year), list(tags))
        self.books.append(book)
        storage.save(self.books)
        return book

    def by_author(self, author):
        return [b for b in self.books if b.author.lower() == author.lower()]

    def find(self, text):
        text = text.lower()
        return [b for b in self.books if text in b.title.lower()]
''',
    "cli.py": '''import argparse

from library.catalog import Catalog


def main(argv=None):
    parser = argparse.ArgumentParser(prog="library")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="add a book")
    add.add_argument("title")
    add.add_argument("author")
    add.add_argument("year", type=int)
    add.add_argument("--tag", action="append", default=[])
    find = sub.add_parser("find", help="find books by title")
    find.add_argument("text")
    args = parser.parse_args(argv)
    catalog = Catalog()
    if args.command == "add":
        book = catalog.add(args.title, args.author, args.year, args.tag)
        print(f"Added #{book.id}")
    elif args.command == "find":
        for b in catalog.find(args.text):
            print(f"#{b.id} {b.title} ({b.author}, {b.year})")


if __name__ == "__main__":
    main()
''',
    "tests/__init__.py": "",
    "tests/test_catalog.py": '''import os
import tempfile
import unittest
from pathlib import Path

from library import storage
from library.catalog import Catalog


class CatalogTest(unittest.TestCase):
    def setUp(self):
        storage.FILE = Path(tempfile.mkdtemp()) / "catalog.json"

    def test_add_and_find(self):
        catalog = Catalog()
        catalog.add("Dune", "Frank Herbert", 1965, ["sf"])
        self.assertEqual([b.title for b in Catalog().find("dune")], ["Dune"])


if __name__ == "__main__":
    unittest.main()
''',
    "README.md": "# library\n\nA tiny book catalog.\n\n## Commands\n\n- `python cli.py add TITLE AUTHOR YEAR [--tag T]`\n"
                 "- `python cli.py find TEXT`\n\nRun the tests with `python -m unittest discover -s tests -t .`\n",
}


def check_export(f):
    (Path(f) / "catalog.json").write_text('''[
 {"id": 1, "title": "Dune", "author": "Frank Herbert", "year": 1965, "tags": ["sf", "classic"]},
 {"id": 2, "title": "Beowulf", "author": "Unknown", "year": 850, "tags": ["poem"]},
 {"id": 3, "title": "Anathem", "author": "Neal Stephenson", "year": 2008, "tags": []},
 {"id": 4, "title": "Children of Dune", "author": "Frank Herbert", "year": 1976, "tags": ["sf"]},
 {"id": 5, "title": "A, B and C", "author": "Ann \\"Q\\" Lee", "year": 1965, "tags": ["x"]}
]''', encoding="utf-8")
    code, out = run(f, PY, "cli.py", "export", "out.csv")
    path = Path(f) / "out.csv"
    if code or not path.exists():
        return False, f"export failed: {out[-300:]}"
    import csv
    rows = list(csv.reader(path.open(encoding="utf-8", newline="")))
    expected = [["id", "title", "author", "year", "tags"], ["2", "Beowulf", "Unknown", "850", "poem"],
                ["5", "A, B and C", 'Ann "Q" Lee', "1965", "x"], ["1", "Dune", "Frank Herbert", "1965", "sf;classic"],
                ["4", "Children of Dune", "Frank Herbert", "1976", "sf"], ["3", "Anathem", "Neal Stephenson", "2008", ""]]
    tests = run(f, PY, "-m", "unittest", "discover", "-s", "tests", "-t", ".")[0] == 0
    texts = " ".join(p.read_text(encoding="utf-8") for p in (Path(f) / "tests").glob("*.py"))
    readme = (Path(f) / "README.md").read_text(encoding="utf-8")
    ok = rows == expected and tests and "export" in texts and "export" in readme
    return ok, f"csv rows match ({rows == expected}), tests pass ({tests}), tested and documented"


task("long-export", "Add an `export` command: `python cli.py export books.csv` writes the whole catalog as CSV with "
     "the header id,title,author,year,tags (tags joined with ';'), sorted by year and then by title. Add tests for it "
     "and document it in the README.", LIB, check_export)
TASKS[-1]["limit"] = LONG

# L2. Changing a function's signature and every caller ----------------------------------------------------
def migration_project():
    files = {
        "net/__init__.py": "",
        "net/transport.py": '''"""The real network layer. Tests replace get()."""


def get(url, timeout=None):
    raise RuntimeError("no network in tests")
''',
        "net/client.py": '''from net import transport


def fetch(url, retries=3):
    """GET url, retrying up to `retries` extra times on ConnectionError."""
    for attempt in range(retries + 1):
        try:
            return transport.get(url)
        except ConnectionError:
            if attempt == retries:
                raise
''',
        "services/__init__.py": "",
    }
    calls = {
        "weather": ("fetch(BASE + '/weather?city=' + city)", "city", None),
        "news": ("fetch(BASE + '/news', 5)", None, 5),
        "stocks": ("fetch(f'{BASE}/stocks/{symbol}', retries=1)", "symbol", 1),
        "maps": ("client.fetch(BASE + '/tiles/' + tile, 0)", "tile", 0),
        "users": ("fetch(BASE + '/users/' + str(user_id))", "user_id", None),
        "orders": ("fetch(BASE + '/orders', retries=4)", None, 4),
        "search": ("fetch(BASE + '/search?q=' + q, 2)", "q", 2),
        "status": ("client.fetch(BASE + '/status')", None, None),
        "images": ("fetch(BASE + '/img/' + name, retries=6)", "name", 6),
        "billing": ("fetch(BASE + '/billing', 3)", None, 3),
    }
    for name, (call, arg, _) in calls.items():
        imp = "from net import client" if call.startswith("client.") else "from net.client import fetch"
        params = arg or ""
        files[f"services/{name}.py"] = (f'"""The {name} service."""\n{imp}\n\nBASE = "https://api.example.com"\n\n\n'
                                        f"def get_{name}({params}):\n    return {call}\n")
    files["README.md"] = "# api clients\n\nAll services call net.client.fetch.\n"
    return files, calls


MIGRATION, MIGRATION_CALLS = migration_project()


def check_migration(f):
    expected = {name: (3 if retries is None else retries) for name, (_, _, retries) in MIGRATION_CALLS.items()}
    hidden = '''import inspect, unittest
from net import client, transport
EXPECTED = %r
ARGS = {"weather": ("x",), "stocks": ("x",), "maps": ("x",), "users": (1,), "search": ("x",), "images": ("x",)}
class T(unittest.TestCase):
    def test_signature(self):
        params = inspect.signature(client.fetch).parameters
        self.assertEqual(params["retries"].kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertEqual(params["timeout"].kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertEqual(params["timeout"].default, 10)
    def test_services_keep_their_retries(self):
        import importlib
        for name, retries in EXPECTED.items():
            calls = []
            def failing(url, timeout=None):
                calls.append(timeout)
                raise ConnectionError
            transport.get = failing
            module = importlib.import_module("services." + name)
            with self.assertRaises(ConnectionError):
                getattr(module, "get_" + name)(*ARGS.get(name, ()))
            self.assertEqual(len(calls), retries + 1, name)
            self.assertEqual(calls[0], 10, name)
    def test_timeout_passes_through(self):
        seen = []
        transport.get = lambda url, timeout=None: seen.append(timeout) or "ok"
        self.assertEqual(client.fetch("u", timeout=2.5), "ok")
        self.assertEqual(seen, [2.5])
''' % expected
    return hidden_tests(f, "migration", hidden)[0], "keyword-only retries/timeout; every service keeps its retry count"


task("long-migration", "Change net.client.fetch so retries is keyword-only and it takes a new keyword-only timeout "
     "(seconds, default 10) that it passes to transport.get(url, timeout=...). Update every caller in this project; "
     "each service must keep exactly the retry count it uses today.", MIGRATION, check_migration)
TASKS[-1]["limit"] = LONG

# L3. Three bug reports in one message -------------------------------------------------------------------
THREE = {
    "shop/__init__.py": "",
    "shop/stock.py": '''class Stock:
    def __init__(self):
        self.levels = {}

    def receive(self, sku, qty):
        self.levels[sku] = self.levels.get(sku, 0) + qty

    def reserve(self, sku, qty):
        """Take qty units for an order. Raises ValueError when there are not enough."""
        if self.levels.get(sku, 0) <= qty:
            raise ValueError(f"not enough {sku}")
        self.levels[sku] -= qty
''',
    "shop/emails.py": '''def greeting(customer):
    """First line of every email: 'Hello <first name>,'."""
    first = customer["name"].split(" ")[1] if " " in customer["name"] else customer["name"]
    return f"Hello {first},"
''',
    "shop/shipping.py": '''FREE_FROM = 50.0


def shipping_fee(subtotal, country):
    """Free shipping from 50 EUR in Slovenia; 4.90 otherwise in SI, 9.90 abroad."""
    if country == "SI" and subtotal > FREE_FROM:
        return 0.0
    return 4.90 if country == "SI" else 9.90
''',
    "tests/__init__.py": "",
    "tests/test_shop.py": '''import unittest
from shop.stock import Stock


class StockTest(unittest.TestCase):
    def test_receive(self):
        s = Stock()
        s.receive("A", 3)
        self.assertEqual(s.levels["A"], 3)


if __name__ == "__main__":
    unittest.main()
''',
}
task("long-three-bugs", "Three bug reports from support:\n1. Ordering the last item in stock fails with 'not enough'.\n"
     "2. Emails to 'Ana Novak' start with 'Hello Novak,' instead of 'Hello Ana,'.\n3. An order of exactly 50 EUR in "
     "Slovenia is charged shipping, but the website promises free shipping from 50 EUR.\nFix all three and add a "
     "regression test for each.", THREE,
     lambda f: (hidden_tests(f, "three", '''import unittest
from shop.stock import Stock
from shop.emails import greeting
from shop.shipping import shipping_fee
class T(unittest.TestCase):
    def test(self):
        s = Stock(); s.receive("A", 2); s.reserve("A", 2); self.assertEqual(s.levels["A"], 0)
        with self.assertRaises(ValueError): s.reserve("A", 1)
        self.assertEqual(greeting({"name": "Ana Novak"}), "Hello Ana,")
        self.assertEqual(greeting({"name": "Cher"}), "Hello Cher,")
        self.assertEqual(shipping_fee(50.0, "SI"), 0.0)
        self.assertEqual(shipping_fee(49.99, "SI"), 4.90)
        self.assertEqual(shipping_fee(80.0, "AT"), 9.90)
''')[0] and run(f, PY, "-m", "unittest", "discover", "-s", "tests", "-t", ".")[0] == 0
                and sum(len(re.findall(r"def test", p.read_text(encoding="utf-8")))
                        for p in (Path(f) / "tests").glob("test_*.py")) >= 4,
                "all three fixed, regression tests added and passing"))
TASKS[-1]["limit"] = LONG
import re  # noqa: E402  (used by the check above)


# L4. A feature across big files in a big codebase ----------------------------------------------------------
def payments_project():
    files = {"payments/__init__.py": "", "tests/__init__.py": ""}
    for k, topic in enumerate(["ledger", "reports", "audit", "exports", "dashboards", "alerts", "reconcile",
                               "forecast", "archive", "metrics", "batch", "settle"]):
        files[f"payments/analytics/{topic}.py"] = filler(topic, 40, topic)
    files["payments/analytics/__init__.py"] = ""
    files["payments/methods.py"] = filler("methods", 25, "method") + '''


from enum import Enum


class Method(Enum):
    CARD = "card"
    BANK = "bank"
'''
    files["payments/fees.py"] = filler("fees", 30, "fee") + '''


from payments.methods import Method

# (percent, fixed EUR) per payment method
FEES = {
    Method.CARD: (1.4, 0.25),
    Method.BANK: (0.0, 0.50),
}


def fee(method, amount):
    """The processing fee in EUR, rounded to the cent."""
    percent, fixed = FEES[method]
    return round(amount * percent / 100 + fixed, 2)
'''
    files["payments/validate.py"] = filler("validate", 30, "check") + '''


from payments.methods import Method


def validate(method, details):
    """Raise ValueError when the payment details are not usable for the method."""
    if method is Method.CARD:
        number = details.get("number", "").replace(" ", "")
        if not (number.isdigit() and len(number) == 16):
            raise ValueError("card number must have 16 digits")
    elif method is Method.BANK:
        if not details.get("iban", "").startswith("SI56"):
            raise ValueError("only Slovenian IBANs are supported")
    else:
        raise ValueError(f"unsupported method {method}")
'''
    files["payments/receipt.py"] = filler("receipt", 30, "receipt") + '''


from payments.fees import fee
from payments.methods import Method


def payment_line(method, details, amount):
    """The line on the receipt that says how the customer paid."""
    if method is Method.CARD:
        how = "Card ending " + details["number"].replace(" ", "")[-4:]
    elif method is Method.BANK:
        how = "Bank transfer " + details["iban"][:4] + "…"
    else:
        raise ValueError(method)
    return f"{how}: {amount:.2f} EUR (fee {fee(method, amount):.2f} EUR)"
'''
    files["tests/test_payments.py"] = '''import unittest
from payments.methods import Method
from payments.fees import fee
from payments.validate import validate
from payments.receipt import payment_line


class PaymentsTest(unittest.TestCase):
    def test_card(self):
        self.assertEqual(fee(Method.CARD, 100), 1.65)
        validate(Method.CARD, {"number": "4111 1111 1111 1111"})
        self.assertEqual(payment_line(Method.CARD, {"number": "4111111111111111"}, 10), "Card ending 1111: 10.00 EUR (fee 0.39 EUR)")


if __name__ == "__main__":
    unittest.main()
'''
    files["README.md"] = "# payments\n\nPayment methods, fees, validation and receipts. Analytics live in payments/analytics.\n"
    return files


task("long-payments", "Add PayPal as a payment method: fee 3.4% + 0.35 EUR, the details need an 'email' that contains "
     "'@', and the receipt line reads 'PayPal (<email>): <amount> EUR (fee <fee> EUR)' like the others. Add tests.",
     payments_project(),
     lambda f: (hidden_tests(f, "paypal", '''import unittest
from payments.methods import Method
from payments.fees import fee
from payments.validate import validate
from payments.receipt import payment_line
class T(unittest.TestCase):
    def test(self):
        self.assertEqual(Method.PAYPAL.value, "paypal")
        self.assertEqual(fee(Method.PAYPAL, 100), 3.75)
        validate(Method.PAYPAL, {"email": "a@b.si"})
        with self.assertRaises(ValueError):
            validate(Method.PAYPAL, {"email": "nope"})
        with self.assertRaises(ValueError):
            validate(Method.PAYPAL, {})
        self.assertEqual(payment_line(Method.PAYPAL, {"email": "a@b.si"}, 20), "PayPal (a@b.si): 20.00 EUR (fee 1.03 EUR)")
        self.assertEqual(fee(Method.CARD, 100), 1.65)
''')[0] and "PAYPAL" in "".join(p.read_text(encoding="utf-8") for p in (Path(f) / "tests").glob("*.py"))
                and run(f, PY, "-m", "unittest", "discover", "-s", "tests", "-t", ".")[0] == 0,
                "PayPal fee, validation and receipt correct; tested"))
TASKS[-1]["limit"] = LONG
