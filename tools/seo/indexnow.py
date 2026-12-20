#!/usr/bin/env python3
"""Tells Bing (and other IndexNow search engines: Yandex, Seznam, Naver, Yep)
that the pages in sitemap.xml were updated, so they re-crawl them quickly.
Google does not use IndexNow; it reads the sitemap on its own.

Run by the weekly GitHub Action after the pages are pushed. Standard library
only. Never fails the job: problems are printed and the script exits 0.
The key file 6cbd5c72b1c7279d672c8fdfd400a21b.txt must stay in the website root.
"""
import json, re, sys, urllib.request
from pathlib import Path

HOST = "watch2night.com"
KEY = "6cbd5c72b1c7279d672c8fdfd400a21b"
ROOT = Path(__file__).resolve().parents[2]


def main():
    sitemap = ROOT / "sitemap.xml"
    if not sitemap.exists():
        print("IndexNow: no sitemap.xml — skipped")
        return
    urls = re.findall(r"<loc>([^<]+)</loc>", sitemap.read_text(encoding="utf-8"))
    urls = [u.strip() for u in urls if u.strip().startswith(f"https://{HOST}/")][:10000]
    if not urls:
        print("IndexNow: no URLs — skipped")
        return
    body = json.dumps({"host": HOST, "key": KEY,
                       "keyLocation": f"https://{HOST}/{KEY}.txt",
                       "urlList": urls}).encode("utf-8")
    req = urllib.request.Request("https://api.indexnow.org/indexnow", data=body, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            print(f"IndexNow: sent {len(urls)} URLs — HTTP {r.status}")
    except urllib.error.HTTPError as ex:
        # 200/202 = accepted; 403 = key file not found yet; 422 = URL/host mismatch; 429 = too often
        print(f"IndexNow: HTTP {ex.code} — {ex.read()[:200]!r}")
    except Exception as ex:
        print(f"IndexNow: failed — {ex}")


if __name__ == "__main__":
    main()
    sys.exit(0)
