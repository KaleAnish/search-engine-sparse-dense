# index_docs.py
# Bulk-index a JSONL crawl file into Elasticsearch with:
# - runtime measurement
# - success/fail counts
# - ES doc count verification
# - results/index_metrics.json + results/index_build_log.txt output
#
# Usage (PowerShell):
#   python .\index_docs.py --jsonl ..\crawl_out\crawl_data.jsonl --index ucr_pages
#   python .\index_docs.py --jsonl ..\crawl_out\crawl_data_lucene.jsonl --index ucr_pages

from __future__ import annotations

import argparse
import json
import os
import time
from typing import Dict, Any, Iterator, Tuple, Optional

from elasticsearch import Elasticsearch
from elasticsearch.helpers import bulk


def safe_domain_from_url(url: str) -> str:
    # minimal, no extra deps
    # https://example.com/foo -> example.com
    if not url:
        return ""
    u = url.strip()
    if "://" in u:
        u = u.split("://", 1)[1]
    u = u.split("/", 1)[0]
    return u.lower()


def iter_jsonl(path: str) -> Iterator[Tuple[int, Optional[Dict[str, Any]], Optional[str]]]:
    """
    Yields (line_no, obj, error_msg).
    - obj is None if JSON parse failed.
    - error_msg is None if ok.
    """
    with open(path, "r", encoding="utf-8") as f:
        for i, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                yield i, json.loads(line), None
            except Exception as e:
                yield i, None, str(e)


def to_es_doc(obj: Dict[str, Any]) -> Dict[str, Any]:
    """
    Convert crawler JSON into the document format expected by our ES mapping.
    Adjust here if your JSONL fields differ.

    Expected crawl JSON fields (common):
      id, url, crawl_timestamp, title, headings (list), body_text
      metadata.source_domain (optional)
    """
    doc_id = obj.get("id") or obj.get("doc_id")
    url = obj.get("url", "")
    domain = (
        (obj.get("metadata") or {}).get("source_domain")
        or obj.get("domain")
        or safe_domain_from_url(url)
    )

    title = obj.get("title") or ""
    headings = obj.get("headings") or []
    if isinstance(headings, list):
        headings_text = " ".join([str(h) for h in headings if h is not None])
    else:
        headings_text = str(headings)

    body_text = obj.get("body_text") or obj.get("body") or ""

    # convenient combined field for simple queries
    all_text = " ".join([title, headings_text, body_text]).strip()

    crawl_ts = obj.get("crawl_timestamp")  # should be ISO8601; ES date type will parse it

    return {
        "doc_id": doc_id,
        "url": url,
        "domain": domain,
        "crawl_timestamp": crawl_ts,
        "title": title,
        "headings_text": headings_text,
        "body_text": body_text,
        "all_text": all_text,
    }


def build_actions(jsonl_path: str, index: str) -> Iterator[Dict[str, Any]]:
    """
    Yield Elasticsearch bulk actions.
    """
    for line_no, obj, err in iter_jsonl(jsonl_path):
        if err is not None or obj is None:
            # skip bad lines; counted elsewhere
            continue

        doc = to_es_doc(obj)
        doc_id = doc.get("doc_id")  # stable ID prevents duplicates

        action = {
            "_op_type": "index",
            "_index": index,
            "_source": doc,
        }
        if doc_id:
            action["_id"] = str(doc_id)
        yield action


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="http://localhost:9200", help="Elasticsearch URL")
    ap.add_argument("--index", default="ucr_pages", help="Index name")
    ap.add_argument("--jsonl", required=True, help="Path to input JSONL")
    ap.add_argument("--batch", type=int, default=1000, help="Bulk chunk size")
    ap.add_argument("--request-timeout", type=int, default=120, help="Request timeout (seconds)")
    ap.add_argument("--verify-count", action="store_true", help="Check ES count after indexing")
    args = ap.parse_args()

    jsonl_path = args.jsonl
    index = args.index

    # output folder for reproducible reporting
    os.makedirs("results", exist_ok=True)
    log_path = os.path.join("results", "index_build_log.txt")
    metrics_path = os.path.join("results", "index_metrics.json")

    def log(msg: str) -> None:
        print(msg)
        with open(log_path, "a", encoding="utf-8") as out:
            out.write(msg + "\n")

    es = Elasticsearch(args.host, request_timeout=args.request_timeout)

    # quick connectivity check
    info = es.info()
    log(f"ES connected: {info.get('name')}  version={info.get('version', {}).get('number')}")

    # Count bad JSON lines up front (so you can report data quality)
    bad_json = 0
    total_lines = 0
    for _, obj, err in iter_jsonl(jsonl_path):
        total_lines += 1
        if err is not None or obj is None:
            bad_json += 1

    log(f"Input: {jsonl_path}")
    log(f"Total lines: {total_lines}   Bad JSON lines skipped: {bad_json}")

    # Bulk index
    start = time.time()
    ok, fail = bulk(
        es,
        build_actions(jsonl_path, index),
        chunk_size=args.batch,
        raise_on_error=False,
        raise_on_exception=False,
        request_timeout=args.request_timeout,
    )
    end = time.time()

    secs = end - start
    docs_per_sec = (ok / secs) if secs > 0 else 0.0

    log(f"Indexing: {ok}  FAIL={fail}")
    log(f"Time seconds={secs:.2f}   docs/sec={docs_per_sec:.2f}")

    es_count = None
    if args.verify_count:
        try:
            es_count = es.count(index=index)["count"]
            log(f"ES count={es_count}")
        except Exception as e:
            log(f"WARNING: could not fetch ES count: {e}")

    # Save metrics JSON for your report
    metrics = {
        "es_host": args.host,
        "index": index,
        "jsonl_path": os.path.abspath(jsonl_path),
        "total_lines": total_lines,
        "bad_json_lines_skipped": bad_json,
        "docs_indexed_ok": int(ok),
        "docs_failed": int(fail) if isinstance(fail, int) else fail,
        "time_seconds": round(secs, 2),
        "docs_per_second": round(docs_per_sec, 2),
        "es_count": es_count,
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with open(metrics_path, "w", encoding="utf-8") as out:
        json.dump(metrics, out, indent=2)

    log(f"Wrote {metrics_path}")
    log(f"Wrote {log_path}")


if __name__ == "__main__":
    main()
