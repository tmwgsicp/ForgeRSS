#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 ForgeRSS Contributors
# Licensed under AGPL-3.0

"""
Anthropic Engineering Feed Generator.
Uses curl_cffi - the page embeds article data in Next.js script tags.
"""

import re
import logging
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin

import pytz
from bs4 import BeautifulSoup

from generators.base import Article, BaseFeedGenerator, stable_fallback_date
from generators.http_utils import smart_fetch, parse_date

logger = logging.getLogger(__name__)


def _unescape(text: str) -> str:
    """Undo the JSON-in-JS escaping used in the flight data."""
    return re.sub(r'\\(.)', r'\1', text)


class AnthropicEngineeringGenerator(BaseFeedGenerator):
    """RSS feed generator for Anthropic Engineering Blog."""
    
    FEED_NAME = "anthropic_engineering"
    FEED_TITLE = "Anthropic Engineering"
    FEED_URL = "https://www.anthropic.com/engineering"
    FEED_DESCRIPTION = "Engineering blog from Anthropic - MCP, Claude Code, and more"
    FEED_LANGUAGE = "en"
    FEED_LOGO = "https://www.anthropic.com/favicon.ico"
    
    # curl_cffi works for this site (SSR with embedded JSON)
    REQUIRE_JS = False
    CONTENT_CHECK = "engineering"
    
    def fetch_articles(self) -> list[Article]:
        """Fetch articles from Anthropic engineering page."""
        html = smart_fetch(
            self.FEED_URL,
            require_js=self.REQUIRE_JS,
            content_check=self.CONTENT_CHECK
        )
        
        if not html:
            self.logger.error("Failed to fetch page")
            return []
        
        return self._parse_from_nextjs_data(html)
    
    def _parse_from_nextjs_data(self, html: str) -> list[Article]:
        """Parse articles from the Next.js flight data embedded in the page.

        The page links its posts under /research/ (older ones under
        /engineering/), and the flight data holds two object shapes whose key
        order differs. So the post list comes from the page links plus objects
        tagged with the Engineering category, and each post's metadata is read
        from the data between its slug and the next slug.
        """
        soup = BeautifulSoup(html, "html.parser")
        data = "".join(s.string or "" for s in soup.find_all("script") if s.string and "publishedOn" in s.string)
        if not data:
            self.logger.warning("No Next.js page data, falling back to HTML parsing")
            return self._parse_from_html(soup)

        slugs = []
        for a in soup.select('a[href^="/research/"], a[href^="/engineering/"]'):
            slug = a.get("href", "").rstrip("/").rsplit("/", 1)[-1]
            if slug and slug not in ("research", "engineering") and slug not in slugs:
                slugs.append(slug)
        for m in re.finditer(r'\\"publishedOn\\":\\"[0-9-]+\\",\\"category\\":\\"Engineering\\"', data):
            obj = data[data.rfind('{\\"_id\\":', 0, m.start()):m.end()]
            sm = re.search(r'\\"current\\":\\"([^"\\]+)\\"', obj)
            if sm and sm.group(1) not in slugs:
                slugs.append(sm.group(1))

        articles = []
        for slug in slugs:
            meta = self._slug_metadata(data, slug)
            if not meta:
                continue
            published_on, title, summary = meta
            # /engineering/<slug> redirects to the current location; keep it
            # stable so existing feed items keep their identity.
            link = f"https://www.anthropic.com/engineering/{slug}"
            articles.append(Article(
                url=link,
                title=(title or slug.replace("-", " ").title()).strip(),
                published_at=parse_date(published_on) or stable_fallback_date(link),
                summary=summary or title,
                category="Engineering",
            ))

        if not articles:
            self.logger.warning("No articles in page data, falling back to HTML parsing")
            return self._parse_from_html(soup)

        articles.sort(key=lambda a: a.published_at, reverse=True)
        self.logger.info(f"Extracted {len(articles)} articles from page data")
        return articles

    @staticmethod
    def _slug_metadata(data: str, slug: str) -> Optional[tuple[str, str, str]]:
        """Return (publishedOn, title, summary) for the richest object of a slug."""
        best = None
        marker = '\\"current\\":\\"' + slug + '\\"'
        pos = data.find(marker)
        obj_marker = '\\"_type\\":\\"article\\"'
        while pos != -1:
            # Bound the lookup to this article object: from its type marker to
            # the next article's, since publishedOn may sit before or after the slug.
            start = data.rfind(obj_marker, 0, pos)
            nxt = data.find(obj_marker, pos)
            window = data[max(start, 0):nxt if nxt != -1 else len(data)]
            date_m = re.search(r'\\"publishedOn\\":\\"([0-9-]+)\\"', window)
            if date_m:
                after = re.search(re.escape(marker) + r'\},\\"title\\":\\"(.*?)(?<!\\\\)\\"', window)
                before = re.search(r'\\"title\\":\\"((?:(?!\\"title\\").)*?)(?<!\\\\)\\",\\"slug\\":\{[^{}]*$', data[max(start, pos - 600, 0):pos])
                title = _unescape((after or before).group(1)) if (after or before) else ""
                sum_m = re.search(r'\\"summary\\":\\"(.*?)(?<!\\\\)\\"', window)
                summary = _unescape(sum_m.group(1)).strip() if sum_m else ""
                cand = (date_m.group(1), title, summary)
                if best is None or (summary and not best[2]) or (title and not best[1]):
                    best = cand
            pos = data.find(marker, pos + len(marker))
        return best

    def _parse_from_html(self, soup: BeautifulSoup) -> list[Article]:
        """Fallback: parse articles from HTML links."""
        articles = []
        seen_urls = set()
        
        links = soup.select('a[href*="/engineering/"]')
        self.logger.info(f"Found {len(links)} potential links")
        
        for link in links:
            href = link.get("href", "")
            if not href:
                continue
            
            url = urljoin("https://www.anthropic.com", href)
            
            if url in seen_urls:
                continue
            if url.endswith("/engineering") or url.endswith("/engineering/"):
                continue
            
            seen_urls.add(url)
            
            # Extract title
            title = None
            for selector in ["h3", "h2", "h4", "[class*='title']"]:
                elem = link.select_one(selector)
                if elem and elem.text.strip():
                    title = elem.text.strip()
                    break
            
            if not title:
                title = link.get_text(strip=True)
            
            if not title or len(title) < 5:
                continue
            
            articles.append(Article(
                url=url,
                title=title,
                published_at=stable_fallback_date(url),
                summary=title,
                category="Engineering",
            ))
        
        self.logger.info(f"Extracted {len(articles)} articles from HTML")
        return articles
    
    def fetch_article_content(self, url: str) -> Optional[Article]:
        """Fetch full article content."""
        html = smart_fetch(url, require_js=False, content_check="anthropic")
        if not html:
            return None
        
        soup = BeautifulSoup(html, "html.parser")
        
        content = None
        for selector in ["article", ".post-content", "main", "[class*='content']"]:
            elem = soup.select_one(selector)
            if elem:
                for tag in elem.select("nav, footer, aside, script, style"):
                    tag.decompose()
                
                paragraphs = elem.find_all(["p", "h2", "h3", "li", "pre", "code"])
                if paragraphs:
                    content = "\n\n".join(
                        p.get_text(strip=True) for p in paragraphs 
                        if p.get_text(strip=True) and len(p.get_text(strip=True)) > 20
                    )
                    if content and len(content) > 200:
                        break
        
        if not content or len(content) < 100:
            return None
        
        summary = content[:500] + "..." if len(content) > 500 else content
        
        return Article(
            url=url,
            title="",
            published_at=None,
            content=content,
            summary=summary,
            category="Engineering",
        )


if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser()
    parser.add_argument("--max", type=int, default=50)
    args = parser.parse_args()
    
    logging.basicConfig(level=logging.INFO)
    
    gen = AnthropicEngineeringGenerator()
    gen.run(max_articles=args.max)
