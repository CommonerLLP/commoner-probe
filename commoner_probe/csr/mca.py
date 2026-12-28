# SPDX-License-Identifier: MIT
from __future__ import annotations

import hashlib
import http.cookiejar
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

from commoner_probe.http_client import USER_AGENT, ChallengeDetected
from commoner_probe.url_safety import is_safe_url

#: Apex, not ``www``. The certificate MCA installed on 2026-07-02 (GlobalSign
#: GCC R3 DV, valid to 2027-01-17) carries a single SAN, ``DNS:mcacdm.nic.in``,
#: so every ``www.`` request fails hostname verification before a redirect can
#: be followed. Verified 2026-07-29: the apex serves ``/csr-data`` and
#: ``/cdm/export.php`` with HTTP 200 while ``www`` cannot be reached at all.
BASE_URL = "https://mcacdm.nic.in"
CSR_PAGE_PATH = "/csr-data"
EXPORT_PATH = "/cdm/export.php"
CSR_PAGE_URL = f"{BASE_URL}{CSR_PAGE_PATH}"
EXPORT_URL = f"{BASE_URL}{EXPORT_PATH}"
#: The form checks a captcha on the server since 2026. This many wrong answers
#: end the run.
CAPTCHA_TRIES = 3
EXPORT_FORM_ID = "exportForm"
_YEAR_FIELD = "financialyear[]"
EXPECTED_CSV_HEADER = (
    '"Company Name","Financial Year",PSU/Non-PSU,"CSR State",'
    '"CSR Development Sector","CSR Sub Development Sector",'
    '"Project Amount Spent (In INR Cr.)"'
)


class _CSRFParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.csrf_token: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "input":
            return
        attrs_dict = dict(attrs)
        if attrs_dict.get("name") in {"csrf_test_name", "csrf_token"}:
            self.csrf_token = attrs_dict.get("value")


def parse_csrf_token(html: str) -> str | None:
    parser = _CSRFParser()
    parser.feed(html)
    return parser.csrf_token


class ExportForm(HTMLParser):
    """The fields that the page's company-spend export form offers.

    The page holds one export form per report, each with a captcha of its own.
    Field names and option lists have changed before, so they are read from the
    page and not written here.
    """

    def __init__(self) -> None:
        super().__init__()
        self.hidden: dict[str, str] = {}
        self.options: list[tuple[str, str]] = []
        self.captcha_src: str | None = None
        self._inside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag == "form":
            self._inside = a.get("id") == EXPORT_FORM_ID
        elif self._inside and tag == "img" and "captcha" in a.get("src", ""):
            self.captcha_src = a["src"]
        elif self._inside and tag == "input" and a.get("name"):
            if a.get("type") == "hidden":
                self.hidden[a["name"]] = a.get("value", "")
            elif a.get("type") == "checkbox":
                self.options.append((a["name"], a.get("value", "")))

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = False

    def years(self) -> list[str]:
        return [v for name, v in self.options if name == _YEAR_FIELD and v != "all"]

    def fields(self, financial_year: str) -> list[tuple[str, str]]:
        """What a browser sends for one year with every other box ticked."""
        others = [(name, v) for name, v in self.options if name != _YEAR_FIELD]
        return [*self.hidden.items(), (_YEAR_FIELD, financial_year), *others, ("export", "true")]


def parse_export_form(html: str) -> ExportForm:
    form = ExportForm()
    form.feed(html)
    return form


class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-run the SSRF guard on every redirect target.

    The initial URL is validated before the open, but a public host can
    answer with a Location pointing at loopback/link-local/internal space —
    the default handler would follow it (Codex review, PR #49).
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_safe_url(newurl):
            raise ValueError(f"Redirect target rejected by SSRF guard: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class McaCsrProbe:
    """Download MCA CSR company-wise raw data with manifest logging.

    The portal has a form at ``/csr-data`` and sends the CSV from
    ``/cdm/export.php``. Each export needs a captcha, which the server checks.
    This class never answers one. *ask_captcha* gets the image as PNG bytes and
    returns what a person typed. Without it, a download raises
    :class:`~commoner_probe.http_client.ChallengeDetected`.
    """

    def __init__(
        self,
        out_dir: Path,
        *,
        sleep: float = 2.0,
        base_url: str = BASE_URL,
        source_page: str | None = None,
        export_url: str = EXPORT_URL,
        ask_captcha: Callable[[bytes], str] | None = None,
    ) -> None:
        self.out_dir = out_dir
        self.sleep = sleep
        self.base_url = base_url
        self.source_page = source_page or urllib.parse.urljoin(base_url, CSR_PAGE_PATH)
        self.export_url = export_url
        self.ask_captcha = ask_captcha
        self.form: ExportForm | None = None
        self.manifest = out_dir / "manifest.jsonl"

    def _guard(self, url: str) -> None:
        # These URLs are opened via raw urllib (no RetrySession), so the SSRF
        # guard must run here: a crafted source_page/export_url could
        # otherwise reach loopback/link-local/internal address space (Codex
        # review, PR #11). Checked at each network open, not construction, so
        # dry runs never require DNS (Codex review, PR #49).
        if not is_safe_url(url):
            raise ValueError(f"URL rejected by SSRF guard: {url}")

    def init_session(self) -> tuple[urllib.request.OpenerDirector, str | None]:
        self._guard(self.source_page)
        opener = self._build_opener()
        req = urllib.request.Request(self.source_page, headers={"User-Agent": USER_AGENT})
        with opener.open(req, timeout=30) as resp:
            html = resp.read().decode("utf-8", errors="replace")
        self.form = parse_export_form(html)
        return opener, parse_csrf_token(html)

    def _build_opener(self) -> urllib.request.OpenerDirector:
        return urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            _GuardedRedirectHandler(),
        )

    def _typed_captcha(self, opener: urllib.request.OpenerDirector, dest: Path) -> str:
        assert self.form is not None and self.form.captcha_src is not None
        if self.ask_captcha is None:
            raise ChallengeDetected(
                f"{self.source_page}: MCA asks for a captcha on every export, and a person "
                "must type it. Run `commoner-probe mca-csr --type-captcha`. Or download the "
                f"CSV in a browser and save it as {dest}. The next run records that file.")
        url = urllib.parse.urljoin(self.source_page, self.form.captcha_src)
        self._guard(url)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with opener.open(req, timeout=30) as resp:
            answer = self.ask_captcha(resp.read()).strip()
        if not answer:
            raise ChallengeDetected(f"{self.source_page}: no captcha answer was typed")
        return answer

    def _export(self, opener: urllib.request.OpenerDirector, year: str, dest: Path) -> bytes:
        assert self.form is not None
        fields = self.form.fields(_format_financial_year(year))
        for _ in range(CAPTCHA_TRIES):
            answer = ([("captcha_input", self._typed_captcha(opener, dest))]
                      if self.form.captcha_src else [])
            req = urllib.request.Request(
                self.export_url,
                data=urllib.parse.urlencode(fields + answer).encode("utf-8"),
                headers={"User-Agent": USER_AGENT, "Referer": self.source_page},
            )
            try:
                with opener.open(req, timeout=300) as resp:
                    return resp.read()
            except urllib.error.HTTPError as exc:
                message = _error_message(exc)
                if "captcha" not in message.lower():
                    raise RuntimeError(f"HTTP {exc.code} for {self.export_url}: {message}") from exc
        raise ChallengeDetected(
            f"{self.export_url}: MCA refused {CAPTCHA_TRIES} captcha answers for {year}")

    def _record(self, year: str, filename: str) -> dict:
        financial_year = _format_financial_year(year)
        return {
            "key": f"MCA_CSR|{financial_year}",
            "kind": "mca_csr_company_spend",
            "record_type": "mca_csr_company_spend",
            "year": year,
            "financial_year": financial_year,
            "filename": filename,
            "dest": str(self.out_dir / filename),
            "source_page": self.source_page,
            "url": self.export_url,
            "status": "pending",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "probed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def download_year(
        self,
        opener: urllib.request.OpenerDirector | None,
        csrf_token: str | None,
        year: str,
        *,
        dry_run: bool,
    ) -> dict:
        filename = f"mca_csr_company_spend_{year}.csv"
        dest = self.out_dir / filename
        record = self._record(year, filename)

        if dest.exists():
            record["status"] = "skipped_exists"
            record["sha256"] = hashlib.sha256(dest.read_bytes()).hexdigest()
            return record

        if dry_run:
            record["status"] = "dry_run"
            return record

        if opener is None:
            raise ValueError("opener is required when dry_run is false")

        self._guard(self.export_url)
        if self.form is None:
            raise ValueError("call init_session() before download_year()")
        financial_year = _format_financial_year(year)
        if financial_year not in self.form.years():
            raise ValueError(
                f"MCA does not offer {financial_year}. It offers: {', '.join(self.form.years())}")
        body = self._export(opener, year, dest)

        stripped = body.strip().lower()
        if stripped.startswith(b"<!doctype html") or stripped.startswith(b"<html"):
            raise ValueError("received HTML page instead of CSV; MCA export endpoint may have changed")
        first_line = body.decode("utf-8-sig", errors="replace").splitlines()[0]
        if first_line != EXPECTED_CSV_HEADER:
            # A person typed a captcha for this file, so keep it.
            rejected = dest.with_name(dest.name + ".rejected")
            rejected.write_bytes(body)
            raise ValueError(
                "received unexpected MCA CSR CSV header; source contract may have changed. "
                f"The file is saved as {rejected}. Its header is: {first_line[:300]}")

        dest.write_bytes(body)
        record["status"] = "downloaded"
        record["sha256"] = hashlib.sha256(body).hexdigest()
        if self.sleep:
            time.sleep(self.sleep)
        return record

    def append_manifest(self, record: dict) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        with self.manifest.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def probe_years(self, years: list[str], *, dry_run: bool = False) -> list[dict]:
        if dry_run:
            return [self.download_year(None, None, year, dry_run=True) for year in years]
        self.out_dir.mkdir(parents=True, exist_ok=True)
        opener, csrf_token = self.init_session()
        records = []
        for year in years:
            record = self.download_year(opener, csrf_token, year, dry_run=False)
            # Written at once, so a later failure cannot lose a finished year.
            self.append_manifest(record)
            records.append(record)
        return records


def _error_message(exc: urllib.error.HTTPError) -> str:
    """The message in MCA's JSON error body, or the start of any other body."""
    text = exc.read().decode("utf-8", errors="replace")
    try:
        return str(json.loads(text)["message"])
    except (ValueError, KeyError, TypeError):
        return text[:200]


def _format_financial_year(year: str) -> str:
    year = year.strip()
    if year.upper().startswith("FY "):
        return year
    return f"FY {year}"
