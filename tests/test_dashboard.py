import re
from pathlib import Path

from budline.api.app import STATIC

JS = (STATIC / "dashboard.js").read_text()


def test_dashboard_served(api):
    page = api.get("/dashboard/")
    assert page.status_code == 200
    assert "dashboard.js" in page.text
    assert api.get("/dashboard/dashboard.js").headers["content-type"].startswith(("text/javascript",
                                                                                   "application/javascript"))
    assert api.get("/dashboard/dashboard.css").status_code == 200


def _route_patterns(app):
    out = []
    for r in app.routes:
        path = getattr(r, "path", None)
        if path:
            out.append(re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", path) + "$"))
    return out


def test_every_path_the_dashboard_calls_exists(env):
    client, _, _ = env
    patterns = _route_patterns(client.app)
    called = re.findall(r'call\(`([^`]+)`', JS) + re.findall(r'call\("([^"]+)"', JS)
    assert called, "dashboard makes no calls?"
    for path in called:
        concrete = re.sub(r"\$\{[^}]+\}", "1", path)
        assert any(p.match(concrete) for p in patterns), path


def test_dashboard_never_logs_or_sends_token_elsewhere():
    assert "console.log" not in JS
    assert JS.count("localStorage.setItem") == 2
    assert 'value = ""' in JS
    assert not re.search(r"https?://", JS)


def test_static_dir_is_packaged():
    assert {p.name for p in Path(STATIC).iterdir()} >= {"index.html", "dashboard.js", "dashboard.css"}


def test_dashboard_signs_in_with_email_or_token():
    html = (STATIC / "index.html").read_text()
    assert 'id="email"' in html and 'autocomplete="current-password"' in html
    assert '"/session"' in JS and '"/session/me"' in JS
