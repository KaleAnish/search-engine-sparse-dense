import re
import json
import hashlib
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlparse, urldefrag

import scrapy
from scrapy.exceptions import CloseSpider, UsageError
from bs4 import BeautifulSoup

# Utility functions
def iso_utc_now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')

def sha256_text(text):
    return hashlib.sha256(text.encode('utf-8', errors='ignore')).hexdigest()

def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()

def get_document_content(html):
    soup = BeautifulSoup(html, "lxml")

    # Remove junk tags
    for junk in soup(["script", "style", "noscript", "footer", "nav"]):
        junk.decompose()
    
    # Title, Headings, and Body text
    title = soup.title.get_text(" ", strip=True) if soup.title else ""

    headings = []
    for h in soup.select("h1, h2, h3, h4"):
        t = h.get_text(" ", strip=True)
        if t:
            headings.append(t)
    
    body = soup.get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", body).strip()

    return title, headings, text

def make_record(url, title, body_text, headings, html_hash, text_hash):
    return {
        "id": text_hash,
        "url": url,
        "crawl_timestamp": iso_utc_now(),
        "title": title,
        "headings": headings,
        "body_text": body_text,
        "metadata": {
            "html_hash": html_hash,
            "text_hash": text_hash,
            "source_domain": urlparse(url).netloc,
            "content_length": len(body_text),
        },
    }

## Spider definition
class SiteSpider(scrapy.Spider):
    name = "site_spider"
    allowed_domains = []  # Set dynamically based on start URLs

    # Custom settings for this spider
    custom_settings = {
        "USER_AGENT": "UCR_WebCrawler_Project/1.0 (+https://ucr.edu)",
        "ROBOTSTXT_OBEY": True,
        "CONCURRENT_REQUESTS": 16,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 8,
        "DOWNLOAD_DELAY": 0.3,
        "AUTOTHROTTLE_ENABLED": True,
        "AUTOTHROTTLE_START_DELAY": 0.25,
        "AUTOTHROTTLE_MAX_DELAY": 5.0,
        "DEPTH_LIMIT": 7,
        "LOG_LEVEL": "INFO",
        "RETRY_ENABLED": True,
        "REDIRECT_ENABLED": True,
        "DOWNLOAD_TIMEOUT": 25,
        "DOWNLOAD_WARNSIZE": 1024 * 1024 * 2,  # Warn if response is larger than 2MB
        "DOWNLOAD_MAXSIZE": 1024 * 1024 * 10,   # Max size to download is 10MB
    }

    # Common trap patterns to avoid
    SKIP_SUBSTRINGS = (
        "/search", "?q=",  "?query=", "?s=", "?page=", "/page/",
        "/login", "/signup", "/logout", "/account",
        "/calendar", "/events", "/event/",
        "/tag/", "/tags/", "/category/", "/categories/",
        "replytocom=", "share=", "print=", "/cdn-cgi/", "/cgi-bin/", "/wp-admin/", "/wp-login.php",
        "/xmlrpc.php", "mailto:", "tel:", "javascript:", "ftp://", "file://", "irc://", "telnet://",
    )

    # Non-HTML content types to skip
    SKIP_CONTENT_TYPES = (
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".ico", ".svg", ".webp", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", 
        ".zip", ".rar", ".7z", ".mp4", ".mp3", ".avi", ".mkv", ".exe", ".dll", ".bin", ".iso", ".gz", ".tar", ".tgz", ".bz2", ".xz", ".apk", ".dmg", ".iso", ".woff", ".woff2", ".ttf", ".eot", ".otf",
    )

    def __init__(self, start_urls=None, allowed_domains=None, byte_budget_mb="550", max_pages="200000", min_text_chars="300", out_dir="crawl_out", out_name="crawl_data.jsonl", *args, **kwargs):
        super().__init__(*args, **kwargs)

        if not start_urls:
            raise UsageError("You must provide --start-urls or a comma-separated list of URLs to crawl.")
        
        self.start_urls = [url.strip() for url in start_urls.split(",") if url.strip()]

        # Default domain is first seed unless user has allowlist
        if allowed_domains:
            self.allowed_domains = [d.strip() for d in allowed_domains.split(",") if d.strip()]
        else:
            self.allowed_domains = [urlparse(self.start_urls[0]).netloc]

        # Initialize state
        self.byte_budget = int(byte_budget_mb) * 1024 * 1024
        self.max_pages = int(max_pages)
        self.min_text_chars = int(min_text_chars)
        self.total_written = 0
        self.pages_saved = 0
        self.seen_hashes = set()

        Path(out_dir).mkdir(parents=True, exist_ok=True)
        self.out_path = Path(out_dir) / out_name
        self.out_file = open(self.out_path, "w", encoding="utf-8")

    # ---- URL filtering ----
    def _looks_like_non_html(self, url: str) -> bool:
        path = urlparse(url).path.lower()
        return any(path.endswith(ext) for ext in self.SKIP_CONTENT_TYPES)

    def _looks_like_trap(self, url: str) -> bool:
        u = url.lower()
        return any(s in u for s in self.SKIP_SUBSTRINGS)

    # ---- main parse ----
    def parse(self, response):
        if self.pages_saved >= self.max_pages:
            raise CloseSpider(reason=f"max_pages_reached:{self.max_pages}")

        # Only HTML responses
        content_type = response.headers.get("Content-Type", b"").decode("latin-1").lower()
        if "text/html" not in content_type:
            return

        # Parse content
        html_bytes = response.body
        html_str = response.text

        title, headings, body_text = get_document_content(html_str)

        # Save only "real" pages (with enough text)
        if len(body_text) >= self.min_text_chars:
            text_hash = sha256_text(body_text)

            # Only save if we haven't seen this text before (deduplication)
            if text_hash not in self.seen_hashes:
                self.seen_hashes.add(text_hash)

                # Create record and write to file
                rec = make_record(url=response.url, title=title, body_text=body_text, headings=headings, html_hash=sha256_bytes(html_bytes), text_hash=text_hash)
                
                line = json.dumps(rec, ensure_ascii=False)
                size = len(line.encode("utf-8")) + 1
                
                # Check byte budget before writing
                if self.total_written + size > self.byte_budget:
                    raise CloseSpider(reason=f"byte_budget_reached:{self.byte_budget}")

                # Write record to file and update stats
                self.out_file.write(line + "\n")
                self.total_written += size
                self.pages_saved += 1
            
                if self.pages_saved % 50 == 0:
                    self.out_file.flush()
                    self.logger.info(
                        f"saved={self.pages_saved} "
                        f"out={self.total_written/1024/1024:.1f}MB "
                        f"hashes={len(self.seen_hashes)}"
                    )

        # Follow links (still follow even if this page wasn't saved)
        for href in response.css("a::attr(href)").getall():
            if not href:
                continue

            abs_url = response.urljoin(href)
            abs_url, _ = urldefrag(abs_url)

            if not abs_url.startswith(("http://", "https://")):
                continue
            if self._looks_like_trap(abs_url):
                continue
            if self._looks_like_non_html(abs_url):
                continue

            yield scrapy.Request(abs_url, callback=self.parse)

    def closed(self, reason):
        try:
            self.out_file.close()
        except Exception:
            pass

        self.logger.info(f"Spider closed: {reason}")
        self.logger.info(f"Saved pages: {self.pages_saved}")
        self.logger.info(f"Total size: {self.total_written/1024/1024:.1f} MB")
        self.logger.info(f"Output: {self.out_path}")
