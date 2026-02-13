import json, hashlib, sys
from urllib.parse import urlparse

IN_PATH  = sys.argv[1]  # ..\crawl_out\crawl_data.jsonl (raw)
OUT_PATH = sys.argv[2]  # ..\crawl_out\crawl_data_lucene.jsonl (lucene-style)

def get_domain(url: str) -> str:
    try:
        return urlparse(url).netloc.lower()
    except:
        return ""

def join_headings(headings):
    if not headings:
        return ""
    # headings is usually list[str]
    return " | ".join([h.strip() for h in headings if isinstance(h, str) and h.strip()])

def make_all_text(title, headings_text, body_text):
    parts = []
    if title: parts.append(title.strip())
    if headings_text: parts.append(headings_text.strip())
    if body_text: parts.append(body_text.strip())
    return "\n".join(parts)

bad = 0
n = 0

with open(IN_PATH, "r", encoding="utf-8") as fin, open(OUT_PATH, "w", encoding="utf-8") as fout:
    for line in fin:
        n += 1
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except:
            bad += 1
            continue

        # raw crawler uses "id"
        doc_id = obj.get("doc_id") or obj.get("id")
        url = obj.get("url", "")
        title = obj.get("title", "") or ""
        headings = obj.get("headings", []) or []
        body_text = obj.get("body_text", "") or ""
        crawl_ts = obj.get("crawl_timestamp")

        domain = obj.get("domain") or get_domain(url)
        headings_text = obj.get("headings_text") or join_headings(headings)
        all_text = obj.get("all_text") or make_all_text(title, headings_text, body_text)

        out = {
            "doc_id": doc_id,
            "url": url,
            "domain": domain,
            "crawl_timestamp": crawl_ts,
            "title": title,
            "headings": headings,
            "headings_text": headings_text,
            "body_text": body_text,
            "all_text": all_text,
        }

        fout.write(json.dumps(out, ensure_ascii=False) + "\n")

print(f"Done. lines={n} bad_json={bad} wrote={OUT_PATH}")
