#!/usr/bin/env python3
"""Browser check for Drug Explorer: load the app, pick diseases and drugs, check every request.

Works against any deployment of the same front end: the local serve.py, the
CloudFront URL, or the live Flask site. It reads the disease list and names
from the site itself, so it needs no local files.

For each of 5 diseases (including grouped IDs) it selects the disease by name
in the UI, adds the first 3 predicted drugs, and checks that every request
returned 200, that no LOADING indicator is left, and that the drug names are
drawn. A negative control then makes one predictions request 404 (in the
browser only; nothing extra reaches the server) and confirms the spinner
sticks, which shows the check would catch a missing file.

Requires Playwright and Google Chrome:
    uv run --with playwright python tests/browser_check.py http://127.0.0.1:8002
    (or: pip install playwright; python3 tests/browser_check.py URL)
Uses the installed Chrome (channel="chrome"); with no Chrome, run
`playwright install chromium` and pass --bundled-chromium.

Exit status is 0 if every check passed, 1 otherwise.
"""

import argparse
import json
import os
import re
import sys
import tempfile
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright


def loading_visible(page):
    return (page.locator("svg text", has_text="LOADING...").count()
            + page.locator(".ant-select-item-option", has_text="data is loading..").count())


def watch(page, base, sink):
    def on_response(r):
        if r.url.startswith(base):
            sink["requests"].append({"url": r.url[len(base):], "status": r.status})
    page.on("response", on_response)
    page.on("requestfailed", lambda r: sink["failed"].append({"url": r.url, "error": r.failure}))
    page.on("console", lambda m: m.type == "error" and sink["console_errors"].append(m.text))
    page.on("pageerror", lambda e: sink["page_errors"].append(str(e)))


def new_sink():
    return {"requests": [], "failed": [], "console_errors": [], "page_errors": []}


def choose_disease(page, disease_id, name):
    page.locator(".ant-layout-sider .ant-select").first.click()
    page.keyboard.type(name[:40])
    option = page.locator(".ant-select-dropdown:visible .ant-select-item-option").filter(
        has=page.get_by_text(name, exact=True)).first
    with page.expect_response(lambda r: "/api/drug_predictions" in r.url and
                              parse_qs(urlparse(r.url).query).get("disease_id") == [disease_id]) as resp:
        option.click()
    return resp.value


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url", help="site URL, e.g. http://127.0.0.1:8002 or the CloudFront URL")
    parser.add_argument("--out", help="directory for screenshots and result.json (default: a temp dir)")
    parser.add_argument("--bundled-chromium", action="store_true",
                        help="use Playwright's Chromium instead of the installed Chrome")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    out = args.out or tempfile.mkdtemp(prefix="drug-explorer-check-")
    os.makedirs(out, exist_ok=True)

    result = {"url": base, "diseases": [], **new_sink()}
    problems = []

    with sync_playwright() as p:
        browser = (p.chromium.launch(headless=True) if args.bundled_chromium
                   else p.chromium.launch(channel="chrome", headless=True))
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        watch(page, base, result)
        page.goto(base + "/", wait_until="networkidle", timeout=120_000)
        page.wait_for_selector(".ant-layout-sider .ant-select")
        page.screenshot(path=f"{out}/0-initial.png")

        # Disease list and names come from the site under test, like the app's own.
        diseases = page.request.get(base + "/api/diseases").json()
        names = page.request.get(base + "/data/node_name_dict.json").json()
        disease_names, drug_names = names["disease"], names["drug"]
        grouped = [d for d in diseases if "_" in d]
        plain = [d for d in diseases if "_" not in d]
        picks = plain[:3] + grouped[:1] + grouped[-1:] if len(grouped) >= 2 else diseases[:5]

        for n, disease_id in enumerate(picks, 1):
            entry = {"id": disease_id, "name": disease_names.get(disease_id)}
            r = choose_disease(page, disease_id, entry["name"])
            entry["predictions_status"] = r.status
            page.wait_for_load_state("networkidle")
            options = page.locator(".ant-select-dropdown:visible .ant-select-item-option")
            entry["pairs"] = []
            for i in range(3):
                with page.expect_response(lambda r: "/api/attention_pair" in r.url) as resp:
                    options.nth(i).click()
                q = parse_qs(urlparse(resp.value.url).query)
                entry["pairs"].append({"drug": q["drug"][0], "drug_name": drug_names.get(q["drug"][0]),
                                       "disease_matches": q["disease"] == [disease_id],
                                       "status": resp.value.status})
                page.wait_for_load_state("networkidle")
            page.wait_for_timeout(500)
            entry["loading_visible_after"] = loading_visible(page)
            entry["drug_names_drawn"] = sum(
                page.locator(".main").get_by_text(pr["drug_name"]).count() > 0
                for pr in entry["pairs"] if pr["drug_name"])
            page.screenshot(path=f"{out}/{n}-{re.sub('[^A-Za-z0-9.]', '_', disease_id)[:30]}.png")
            result["diseases"].append(entry)

            label = f"{entry['name']} ({disease_id})"
            if entry["predictions_status"] != 200:
                problems.append(f"{label}: predictions returned {entry['predictions_status']}")
            for pr in entry["pairs"]:
                if pr["status"] != 200 or not pr["disease_matches"]:
                    problems.append(f"{label}: pair with {pr['drug']} returned {pr['status']}")
            if entry["loading_visible_after"]:
                problems.append(f"{label}: LOADING indicator still visible")
            if entry["drug_names_drawn"] != 3:
                problems.append(f"{label}: {entry['drug_names_drawn']} of 3 drug names drawn")

        # Negative control: a 404 for one predictions file must leave the spinner stuck.
        neg = new_sink()
        page2 = browser.new_page(viewport={"width": 1600, "height": 1000})
        watch(page2, base, neg)
        target = next(d for d in diseases if d not in picks)
        page2.route(re.compile(r".*/api/drug_predictions\?disease_id=" + re.escape(target) + "$"),
                    lambda route: route.fulfill(status=404, body="Not Found"))
        page2.goto(base + "/", wait_until="networkidle", timeout=120_000)
        page2.wait_for_selector(".ant-layout-sider .ant-select")
        choose_disease(page2, target, disease_names.get(target))
        page2.wait_for_timeout(5000)
        result["negative_control"] = {"disease": target,
                                      "loading_visible_after_5s": loading_visible(page2)}
        page2.screenshot(path=f"{out}/neg-control.png")
        if not result["negative_control"]["loading_visible_after_5s"]:
            problems.append("negative control: spinner did not stick, so the check cannot detect missing files")
        browser.close()

    bad = [r for r in result["requests"] if r["status"] != 200]
    problems += [f"{r['status']} {r['url']}" for r in bad]
    problems += [f"request failed: {r['url']} ({r['error']})" for r in result["failed"]]
    problems += [f"page error: {e}" for e in result["page_errors"]]
    problems += [f"console error: {e}" for e in result["console_errors"]]
    result["problems"] = problems
    with open(f"{out}/result.json", "w") as f:
        json.dump(result, f, indent=1)

    for d in result["diseases"]:
        print(f"{d['name']} ({d['id'][:40]}): predictions {d['predictions_status']}, "
              f"pairs {[p['status'] for p in d['pairs']]}, loading left {d['loading_visible_after']}, "
              f"names drawn {d['drug_names_drawn']}/3")
    print(f"{len(result['requests'])} requests, {len(bad)} not 200; "
          f"negative control spinner stuck: {bool(result['negative_control']['loading_visible_after_5s'])}")
    print(f"screenshots and result.json in {out}")
    if problems:
        print("FAILED:\n  " + "\n  ".join(problems))
        sys.exit(1)
    print("PASSED")


if __name__ == "__main__":
    main()
