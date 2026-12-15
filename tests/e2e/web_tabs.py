"""Exercise a pair of real Firefox tabs using a disposable WebDriver profile."""

import base64
import json
import os
import re
import subprocess
import time
from http.client import HTTPConnection
from pathlib import Path


def check_tabs(url, *, exercise_tabs=None):
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/?", url)
    with subprocess.Popen(
        [os.environ["BIOFLOW_TEST_GECKODRIVER"], "--host", "127.0.0.1", "--port", "0"],
        cwd=os.getenv("TMPDIR"),
        stdout=subprocess.PIPE,
        text=True,
        stderr=subprocess.STDOUT,
    ) as driver:
        try:
            for line in driver.stdout:
                match = re.search(r"Listening on 127\.0\.0\.1:(\d+)", line)
                if match:
                    break
            else:
                raise RuntimeError("WebDriver did not start")
            port = int(match[1])
            prefix = ""

            def request(path, params=None, *, method=None):
                conn = HTTPConnection("127.0.0.1", port, timeout=25)
                try:
                    conn.request(
                        method or ("GET" if params is None else "POST"),
                        prefix + path,
                        json.dumps(params) if params is not None else None,
                        {"Content-Type": "application/json"},
                    )
                    response = conn.getresponse()
                    result = json.loads(response.read())["value"]
                    assert response.status == 200, result
                    return result
                finally:
                    conn.close()

            prefs = {
                "network.proxy.type": 1,
                "network.proxy.http": "127.0.0.1",
                "network.proxy.http_port": 1,
                "network.proxy.ssl": "127.0.0.1",
                "network.proxy.ssl_port": 1,
                "network.proxy.no_proxies_on": "127.0.0.1",
                "network.dns.disablePrefetch": True,
                "network.prefetch-next": False,
                "network.captive-portal-service.enabled": False,
                "network.connectivity-service.enabled": False,
                "browser.newtabpage.enabled": False,
                "browser.startup.homepage": "about:blank",
                "app.update.auto": False,
                "datareporting.healthreport.uploadEnabled": False,
                "toolkit.telemetry.enabled": False,
            }
            options = {"args": ["-headless"], "prefs": prefs}
            if os.getenv("BIOFLOW_TEST_FIREFOX"):
                options["binary"] = os.environ["BIOFLOW_TEST_FIREFOX"]
            info = request(
                "/session",
                {
                    "capabilities": {
                        "alwaysMatch": {"browserName": "firefox", "moz:firefoxOptions": options}
                    }
                },
            )
            prefix = "/session/" + info["sessionId"]
            try:
                print("Firefox", info["capabilities"]["browserVersion"])
                (exercise_tabs or exercise)(request, url)
            finally:
                request("", method="DELETE")
        finally:
            driver.terminate()
            # Drain the pipe before Popen closes it and verify the driver's own exit.
            driver.communicate(timeout=12)
            assert driver.returncode == 0


def exercise(request, url):
    def evaluate(expression):
        return request("/execute/sync", {"script": "return " + expression, "args": []})

    def wait_for(expression):
        for _ in range(100):
            if evaluate(expression):
                return
            time.sleep(0.1)
        raise AssertionError((expression, evaluate("document.body.innerText.slice(0,500)")))

    first = request("/window")
    request("/url", {"url": url})
    second = request("/window/new", {"type": "tab"})["handle"]
    assert first != second
    request("/window", {"handle": second})
    request("/url", {"url": url})
    values = []
    for handle, width in ((first, 1280), (second, 390)):
        request("/window", {"handle": handle})
        request("/window/rect", {"width": width, "height": 900})
        wait_for("document.querySelectorAll('#graph .vertex').length===5")
        assert evaluate("document.documentElement.scrollWidth<=innerWidth")
        if os.getenv("BIOFLOW_TEST_SCREENSHOTS"):
            path = Path(os.environ["BIOFLOW_TEST_SCREENSHOTS"]) / f"{width}.png"
            path.write_bytes(base64.b64decode(request("/screenshot")))
        evaluate(
            "(document.querySelector('#query').value='Cluster',document.querySelector('#filters button').click())"
        )
        wait_for("document.querySelectorAll('#graph .vertex').length===1")
        evaluate("document.querySelector('#graph button').click()")
        wait_for("document.querySelector('#detail').innerText.includes('进度未知')")
        values.append(
            evaluate(
                "['project','totals','runs','graph','detail','activity'].map(id=>document.getElementById(id).innerText)"
            )
        )
    assert values[0] == values[1]
    assert "resolution" in values[0][4]
    print("two tabs agree on overview, graph, events and details")
