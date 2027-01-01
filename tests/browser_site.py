"""A small site for the browser tests. Made-up login: tester / correct-horse&1."""

from __future__ import annotations

import html
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from urllib.parse import parse_qs, quote, urlsplit

PASSWORD = "correct-horse&1"

# Like a dev server: an empty page first, the error later and inside a shadow root.
BROKEN = """<title>Error</title><body></body><script>setTimeout(() => {
  const box = document.createElement('dev-error-overlay')
  box.attachShadow({mode: 'open'}).innerHTML =
    '<style>p{color:red}</style><p>Cannot find module "useKeptt"</p><p hidden>not shown</p>'
  document.body.append(box)
}, 1500)</script>"""
LOGIN = """<title>Sign in</title><h1>Sign in</h1>
<form method=post action=/login>
<label>Email <input name=user></label><label>Password <input name=password type=password></label>
<button>Sign in</button></form>
<a href=/forgot>Forgot your password?</a>"""

MANY = """<title>Many</title><button onclick="document.title='first'">Save</button>
<button onclick="document.title='second'">Save</button><button>Save draft</button>
<a href=/tab target=_blank>Open tab</a>
<button onclick="alert('Careful')">Warn</button>
<button onclick="fetch('/broken')">Break</button>
<label>Colour <select><option>Red<option>Green</select></label>
<label><input type=checkbox> Agree</label>"""


# Dots that change their class with every click, as on many start pages.
SLIDER = """<title>Slider</title><main><h2 class=headline></h2><div class=dots></div></main>
<button>Same</button><section id=second><button onclick="document.title='right'">Same</button></section>
<x-box></x-box><script>
const names = ['First slide', 'Second slide', 'Third slide']
const show = now => {
  document.querySelector('.headline').textContent = names[now]
  const dots = document.querySelector('.dots')
  dots.replaceChildren(...names.map((_, at) => {
    const dot = document.createElement('div')
    dot.className = at === now ? 'dot-selected' : 'dot-not-selected'
    dot.style = 'width:20px;height:20px;background:teal'
    dot.onclick = () => show(at)
    return dot
  }))
}
show(0)
document.querySelector('x-box').attachShadow({mode: 'open'}).innerHTML =
  '<div><button onclick="this.textContent=\\'Done\\'">Inside</button></div>'
</script>"""


class _Site(ThreadingHTTPServer):
    daemon_threads = True
    paths: list[str]
    url: str


class _Handler(BaseHTTPRequestHandler):
    @property
    def paths(self) -> list[str]:
        return cast(_Site, self.server).paths

    def log_message(self, format, *args):
        pass

    def _send(self, body: str, status: int = 200, kind: str = "text/html", **headers):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        self.paths.append(self.path)
        at = urlsplit(self.path)
        signed_in = "sid=ok" in (self.headers.get("Cookie") or "")
        if at.path == "/login":
            self._send(LOGIN)
        elif at.path == "/home":
            shown = parse_qs(at.query).get("p", [""])[0]
            self._send(f"<title>Home</title><h1>Welcome</h1><p>You typed {html.escape(shown)}</p>")
        elif at.path == "/api/me":
            self._send('{"name": "tester"}' if signed_in else "{}", 200 if signed_in else 401, "application/json")
        elif at.path == "/api/echo":
            self._send(PASSWORD, kind="text/plain", Set_Cookie="other=1", X_Kept="yes")
        elif at.path == "/slow":
            self._send("<p id=t>Soon</p><script>setTimeout(()=>t.textContent='Late',1500)</script>")
        elif at.path == "/noisy":
            self._send("<p>Noisy</p><script>console.error('boom')</script>")
        elif at.path == "/many":
            self._send(MANY)
        elif at.path == "/forgot":
            self._send("<title>Reset password</title><label>Email <input></label><button>Send</button>")
        elif at.path == "/sign-up":
            self._send(
                "<title>Join</title><form><label>First name <input></label><label>City <input></label>"
                "<label>Email <input type=email></label><label>Password <input type=password></label></form>"
            )
        elif at.path == "/table":
            self._send(
                "<title>Preview</title><h1>Preview</h1><table><tr><td><button>Show details</button></td>"
                "<td>Port 1: A <b>Free</b></td><td>C01</td></tr><tr><td><button>Show details</button></td>"
                "<td>Port 2</td><td>C02</td></tr></table><p class=count>2 rows</p>"
                "<button onclick=\"document.querySelector('tr').remove();this.textContent='Removed';"
                "document.querySelector('.count').textContent='1 row'\">Remove first</button>"
                "<iframe srcdoc='<button onclick=this.textContent=1>In frame</button>'></iframe>"
            )
        elif at.path == "/upload":
            self._send(
                "<title>Import</title><label>Plan <input type=file id=plain></label>"
                "<input type=file id=covered style=display:none>"
                "<button onclick=covered.click()>Pick a file</button><button>Other</button><p id=out></p><script>"
                "for (const field of [plain, covered]) field.onchange = async () => {"
                " out.textContent = field.id + ': ' + await field.files[0].text() }</script>"
            )
        elif at.path == "/slider":
            self._send(SLIDER)
        elif at.path == "/tab":
            self._send("<title>Tab</title><h1>New tab</h1>")
        elif at.path == "/long":
            self._send("".join(f"<button>Button {i}</button>" for i in range(1500)))
        elif at.path == "/frame":
            self._send("<title>Frame</title><iframe src=/login></iframe>")
        elif at.path == "/away":
            self._send("", 302, Location=parse_qs(at.query)["to"][0])
        elif at.path == "/moving":
            self._send("<p id=t></p><script>let n=0;setInterval(()=>t.textContent=++n,50)</script>")
        elif at.path == "/blank-first":
            # A dev server can send its error before the page listens. Then it is lost.
            self._send("<title>Error</title>" if self.paths.count(self.path) == 1 else "<p>Cannot find module</p>", 500)
        elif at.path == "/dev-error":
            self._send(BROKEN, 500)
        elif at.path == "/keys":
            self._send(
                "<title>Keys</title><input id=i autofocus style='position:absolute;left:0;top:0;width:200px;height:40px'>"
                "<button onclick=\"document.title='clicked'\" "
                "style='position:absolute;left:300px;top:200px;width:100px;height:50px'>Go</button>"
                "<div style='height:3000px'></div>"
            )
        elif at.path == "/wait":
            time.sleep(3)
            self._send("<h1>Waited</h1>")
        else:
            self._send("gone", 404)

    def do_POST(self):  # noqa: N802
        self.paths.append(f"POST {self.path}")
        form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
        if self.path == "/post-blank":
            self._send("<title>Error</title>", 500)
            return
        password = form.get("password", [""])[0]
        if password == PASSWORD:
            self._send("", 302, Location=f"/home?p={quote(password)}", Set_Cookie="sid=ok; HttpOnly")
        else:
            self._send(f"{LOGIN}<p>Wrong password</p>", 401)


@contextmanager
def site():
    """Yields ``http://localhost:PORT``. ``.paths`` of the server lists what was asked for."""
    server = _Site(("127.0.0.1", 0), _Handler)
    server.paths = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.url = f"http://localhost:{server.server_port}"
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
