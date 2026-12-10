"""Browser acceptance test and README screenshots, using a disposable seeded database."""

import argparse
import json
import shlex
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def capture(port):
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as directory:
        with open(Path(directory) / "server.log", "w") as log:
            server = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "parcel_ledger",
                    "serve",
                    "--demo",
                    "--port",
                    str(port),
                    "--db",
                    str(Path(directory) / "proof.sqlite"),
                ],
                cwd=ROOT,
                stdout=log,
                stderr=log,
            )
            try:
                for _ in range(100):
                    if server.poll() is not None:
                        raise RuntimeError(
                            "Capture server exited. Choose an unused --port."
                        )
                    try:
                        with urllib.request.urlopen(base + "/v1/desk", timeout=1):
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("Capture server did not start")
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(
                        executable_path=os.environ.get("CHROMIUM")
                        or shutil.which("chromium"),
                        args=["--no-sandbox"],
                    )
                    context = browser.new_context(
                        permissions=["clipboard-read", "clipboard-write"],
                        viewport={"width": 1440, "height": 705},
                        device_scale_factor=1,
                    )
                    page = context.new_page()
                    failures = []
                    page.on("pageerror", lambda error: failures.append(str(error)))
                    page.on(
                        "console",
                        lambda msg: failures.append(msg.text)
                        if msg.type == "error"
                        else None,
                    )
                    page.goto(base)
                    page.locator(".page-row").first.wait_for()
                    page.evaluate("document.fonts.ready")
                    expect(page.locator("#run-list .run")).to_have_count(7)
                    page.get_by_role("button", name="Review page 4").click()
                    expect(page.locator(".details")).to_contain_text(
                        "Update the removed source URL"
                    )
                    page.get_by_role("button", name="Copy curl").click()
                    expect(page.get_by_role("status")).to_contain_text("Copied.")
                    command = page.evaluate("navigator.clipboard.readText()")
                    argv = shlex.split(command)
                    receipt_link = page.get_by_role(
                        "link", name="View JSON"
                    ).get_attribute("href")
                    assert argv == ["curl", "-fsS", "--", receipt_link]
                    assert receipt_link.startswith(base + "/v1/jobs/pl_")
                    result = subprocess.run(
                        argv, check=True, capture_output=True, timeout=5
                    )
                    fetched = json.loads(result.stdout)
                    expect(page.locator(".subline")).to_contain_text(fetched["id"])
                    assert fetched["totals"] == {"hold": 4, "charge": 3, "release": 1}
                    page.get_by_role("button", name="Page 2").click()
                    expect(
                        page.get_by_text("Switchback stool", exact=False)
                    ).to_be_visible()
                    expect(page.locator(".details")).to_contain_text("429")
                    page.locator("#receipt").screenshot(
                        path=ROOT / "docs/recovery-evidence.png"
                    )
                    page.get_by_role("button", name="Credit entries").click()
                    expect(page.locator(".entries .entry")).to_have_count(8)
                    page.get_by_role("button", name="Worker log").click()
                    expect(page.locator(".entries")).to_contain_text("Retry in 2s")
                    affected = (
                        page.locator(".run")
                        .filter(has_text="Fieldwork Supply")
                        .filter(has_text="1 to recover")
                    )
                    affected.click()
                    source_id = page.locator(".subline code").inner_text()
                    expect(
                        page.get_by_text(
                            "Page 4 returned 410 and is excluded", exact=False
                        )
                    ).to_be_visible()
                    expect(page.locator(".recovery")).to_contain_text("Recover page 2")
                    page.screenshot(
                        path=ROOT / "docs/settlement-desk.png", full_page=True
                    )
                    page.get_by_role("button", name="Queue recovery").click()
                    expect(
                        page.get_by_role("button", name="Source receipt")
                    ).to_contain_text(source_id)
                    expect(page.locator(".receipt-title")).to_contain_text(
                        "Complete", timeout=12000
                    )
                    expect(page.locator(".page-row")).to_have_count(1)
                    page.get_by_role("button", name="Page 2").click()
                    expect(page.locator(".details")).to_contain_text("Switchback stool")
                    recovered_id = page.locator(".subline code").inner_text()
                    page.locator("#receipt").screenshot(
                        path=ROOT / "docs/recovery-job.png"
                    )
                    page.get_by_role("button", name="Source receipt").click()
                    expect(page.locator(".subline code")).to_have_text(source_id)
                    expect(
                        page.get_by_role("button", name="Open recovery")
                    ).to_contain_text(recovered_id)
                    expect(
                        page.get_by_role("button", name="Queue recovery")
                    ).to_have_count(0)
                    page.get_by_role("button", name="Open recovery").click()
                    expect(page.locator(".subline code")).to_have_text(recovered_id)
                    page.get_by_role("button", name="MCP setup").click()
                    expect(page.locator("#tools-dialog")).to_contain_text(
                        "submit_catalog"
                    )
                    page.get_by_role("button", name="Close").click()
                    page.get_by_role("button", name="New job").click()
                    page.locator("#catalog").select_option("cedar")
                    page.locator("#scenario").select_option("throttled")
                    page.locator("#request-key").fill("browser-acceptance")
                    page.get_by_role("button", name="Queue job").click()
                    expect(page.locator("#new-dialog")).not_to_be_visible()
                    expect(page.locator(".receipt-title")).to_contain_text(
                        "Cedar Archive"
                    )
                    expect(page.locator(".receipt-title")).to_contain_text(
                        "Complete", timeout=15000
                    )
                    page.get_by_role("searchbox", name="Filter recent jobs").fill(
                        "no matches expected"
                    )
                    expect(page.get_by_text("No matching receipts.")).to_be_visible()
                    page.set_viewport_size({"width": 390, "height": 844})
                    assert page.evaluate(
                        "document.documentElement.scrollWidth <= window.innerWidth"
                    )
                    page.get_by_role("button", name="Page 2").click()
                    expect(page.locator(".details")).to_contain_text("429")
                    # An embedded workspace can deny clipboard access. Keep the command available for manual copying.
                    page.evaluate("""Object.defineProperty(navigator, 'clipboard', {value: {
                        writeText: async () => { throw new Error('permission denied'); }
                    }})""")
                    page.get_by_role("button", name="Copy curl").click()
                    expect(page.get_by_label("Receipt curl command")).to_be_visible()
                    fallback = page.get_by_label("Receipt curl command").input_value()
                    assert shlex.split(fallback)[-1] == page.get_by_role(
                        "link", name="View JSON"
                    ).get_attribute("href")
                    assert not failures, failures
                    browser.close()
            finally:
                server.terminate()
                server.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=14314)
    capture(parser.parse_args().port)
    print("Browser workflow passed. Screenshots saved in docs/.")
