# SPDX-License-Identifier: MIT
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from .http_client import make_session

if TYPE_CHECKING:
    from .http_client import StdlibSession


@dataclass(frozen=True)
class MemberInfo:
    name: str
    party: str
    party_name: str
    state: str | None = None
    house: str | None = None


@dataclass(frozen=True)
class MemberTerm:
    """One Rajya Sabha term. ``ended`` is the day the seat fell vacant, if early."""

    member_code: int
    member_name: str
    term_number: int
    start: str | None
    end: str | None
    state: str | None
    party: str | None
    reason: str | None
    ended: str | None
    source_url: str
    fetched_at: str


def _iso_day(value: str | None) -> str | None:
    try:
        return datetime.strptime((value or "").strip(), "%d/%m/%Y").date().isoformat()
    except ValueError:
        return None


def _stripped(row: dict) -> dict:
    return {k: v.strip() if isinstance(v, str) else v for k, v in row.items()}


class MPRoster:
    """Fetches and matches members from Sansad rosters (LS/RS)."""

    def __init__(self, session: StdlibSession | None = None):
        self.session = session if session is not None else make_session()
        self._roster: dict[str, MemberInfo] = {}
        self._normalized_map: dict[str, str] = {}

    def load_ls(self) -> None:
        """Fetch and index Lok Sabha members."""
        url = "https://sansad.in/api_ls/member/member-list"
        r = self.session.get(url, timeout=30)
        r.raise_for_status()
        for row in r.json():
            name = (row.get("mpName") or "").strip()
            # LS API returns 'party' (slug) and 'partyName'
            party = (row.get("party") or "").strip()
            party_full = (row.get("partyName") or "").strip()
            info = MemberInfo(
                name=name,
                party=party,
                party_name=party_full,
                house="Lok Sabha",
            )
            self._add_to_roster(info)

    def load_rs(self) -> None:
        """Fetch and index Rajya Sabha members."""
        url = "https://sansad.in/api_rs/member/member-list"
        r = self.session.get(url, timeout=30)
        r.raise_for_status()
        for row in r.json():
            name = (row.get("mpName") or "").strip()
            # RS API returns 'partyCode' (slug) and 'partyName'
            party = (row.get("partyCode") or "").strip()
            party_full = (row.get("partyName") or "").strip()
            info = MemberInfo(
                name=name,
                party=party,
                party_name=party_full,
                house="Rajya Sabha",
            )
            self._add_to_roster(info)

    def rs_term_years(self, member_code: int) -> list[MemberTerm]:
        """Each term of one Rajya Sabha member, with why it ended.

        *member_code* is ``mpCode`` in the member list and ``mpsno`` in
        ``rs_sitting_members``. The Lok Sabha has no such service.
        """
        url = f"https://sansad.in/api_rs/member/term-years?mpCode={int(member_code)}"
        r = self.session.get(url, timeout=30)
        r.raise_for_status()
        data = r.json() or {}
        rows = data.get("records") or []
        if len(rows) != data.get("termCount"):
            raise ValueError(f"{url}: {data.get('termCount')} term(s) counted and {len(rows)} listed")
        fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        terms = []
        for row in map(_stripped, rows):
            start, _, end = (row.get("termPeriod") or "").partition("-")
            terms.append(MemberTerm(
                member_code=int(member_code), member_name=(data.get("memberName") or "").strip(),
                term_number=row["termNumber"], start=_iso_day(start), end=_iso_day(end),
                state=row.get("state"), party=row.get("party"), reason=row.get("reasonAndVacation"),
                ended=_iso_day(row.get("vacationDate")), source_url=url, fetched_at=fetched_at))
        return terms

    def rs_sitting_members(self) -> list[dict]:
        """The sitting Rajya Sabha members, as published, with padding removed.

        Each row adds ``source_url`` and ``fetched_at``. The rows hold home addresses
        and telephone numbers. Keep only the fields you need.
        """
        url = ("https://sansad.in/api_rs/member/sitting-members"
               "?state=&party=&gender=&page=1&size=1000&mpFlag=1&locale=en")
        r = self.session.get(url, timeout=60)
        r.raise_for_status()
        data = r.json()
        rows, total = data["records"], data["_metadata"]["totalElements"]
        if len(rows) != total:
            raise ValueError(f"{url}: {total} member(s) counted and {len(rows)} listed")
        fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return [{**_stripped(row), "source_url": url, "fetched_at": fetched_at} for row in rows]

    def _add_to_roster(self, info: MemberInfo) -> None:
        # Use full name as primary key
        self._roster[info.name] = info
        # Also index by normalized name for fuzzy matching
        norm = self.normalize_name(info.name)
        if norm:
            self._normalized_map[norm] = info.name

    @staticmethod
    def normalize_name(name: str) -> str:
        """Strip titles and punctuation for robust matching."""
        if not name:
            return ""
        s = name
        # Handle "Surname, Name" -> "Name Surname"
        if "," in s:
            parts = [p.strip() for p in s.split(",")]
            if len(parts) == 2:
                s = f"{parts[1]} {parts[0]}"
        # Remove common titles/honorifics (anywhere in string)
        s = re.sub(
            r"\b(Shri|Smt|Dr|Prof|Babu|Ven'ble|Kumari|Sushri|Sardar)\b\.?\s*",
            "",
            s,
            flags=re.I,
        )
        # Lowercase, strip dots, and strip non-alphanumeric (except space)
        s = s.lower().replace(".", " ")
        s = re.sub(r"[^a-z0-9\s]", "", s)
        # Sort words for a canonical word-order-independent form
        words = sorted([w for w in s.split() if w])
        return " ".join(words)

    def iter_members(self) -> "list[MemberInfo]":
        """Public iterator over members. Used by entity-store adapters."""
        return list(self._roster.values())

    def lookup(self, name: str) -> MemberInfo | None:
        """Find a member by exact or normalized name."""
        if not name:
            return None
        # Try exact first
        if name in self._roster:
            return self._roster[name]
        # Try normalized
        norm = self.normalize_name(name)
        orig_name = self._normalized_map.get(norm)
        if orig_name:
            return self._roster[orig_name]
        return None


def fetch_committee_members(house: str, code: int, ls_no: int = 18) -> list[dict]:
    """Fetch raw committee composition for a given house and code."""
    session = make_session()
    if house.lower() == "ls":
        url = f"https://sansad.in/api_ls/committee/committeeMembers?committeeCode={code}&lsNo={ls_no}"
        r = session.get(url, timeout=30)
        if r.status_code == 200:
            return r.json()
    return []
