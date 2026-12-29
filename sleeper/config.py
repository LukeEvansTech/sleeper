"""Settings from the environment. Every value has a default that works on a laptop."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from fieldkit import guard
from fieldkit.config import Common, env_bool

log = logging.getLogger(__name__)


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name, "")
    return float(raw) if raw.strip() else default


def _snipe_percent() -> int:
    """A malformed percentage disables bidding without taking down the rest of Sleeper."""
    try:
        return int(os.environ.get("SLEEPER_SNIPE_PERCENT", "85"))
    except ValueError:
        return 0


def _account(field_name: str) -> str:
    # Never pair one account's username with the other account's password.
    if os.getenv("SLEEPER_GIXEN_USERNAME") or os.getenv("SLEEPER_GIXEN_PASSWORD"):
        return os.getenv(f"SLEEPER_GIXEN_{field_name}", "")
    return os.getenv(f"SLEEPER_AUCTION_{field_name}", "")


@dataclass(frozen=True)
class Snipes:
    # An upgrade must not turn a deployment that relied on a separate key into a bidding site.
    enabled: bool = field(default_factory=lambda: os.getenv("SLEEPER_SNIPES") == "gateway")
    polling: bool = field(default_factory=lambda: os.getenv("SLEEPER_AUCTION_POLL") == "1")
    username: str = field(default_factory=lambda: _account("USERNAME"), repr=False)
    password: str = field(default_factory=lambda: _account("PASSWORD"), repr=False)
    percent: int = field(default_factory=_snipe_percent)


@dataclass(frozen=True)
class Settings:
    # The settings every collector app shares; the recipient stays in SLEEPER_SUMMARY_TO.
    common: Common = field(
        default_factory=lambda: Common.load("SLEEPER", mail_to="SLEEPER_SUMMARY_TO")
    )
    # The address `serve` listens on. The container image sets 0.0.0.0. Empty counts as not set.
    host: str = field(
        default_factory=lambda: os.environ.get("SLEEPER_BIND", "").strip() or "127.0.0.1"
    )
    # Host names the pages answer under, comma separated, beside SLEEPER_PUBLIC_URL's host.
    # With neither set, only localhost names are answered.
    allowed_hosts: str = field(default_factory=lambda: os.environ.get("SLEEPER_ALLOWED_HOSTS", ""))
    # Register a phone only to the account the gateway verified (`accounts.py`).
    require_account: bool = field(default_factory=lambda: env_bool("APNS_REQUIRE_ACCOUNT", False))
    schedule: str = field(
        default_factory=lambda: os.environ.get("SLEEPER_SCHEDULE", "0 2,8,14,20 * * *")
    )
    # Alerts per run sent one by one (each opens its own deal page); the rest go in one digest.
    alert_individual: int = field(
        default_factory=lambda: int(os.environ.get("SLEEPER_ALERT_INDIVIDUAL", "5"))
    )
    grading_fee: float = field(default_factory=lambda: _float("SLEEPER_GRADING_FEE", 39.99))
    grading_ship: float = field(default_factory=lambda: _float("SLEEPER_GRADING_SHIP", 6.0))
    fetch_tries: int = field(default_factory=lambda: int(os.environ.get("SLEEPER_TRIES", "8")))
    # eBay sends signed-out sold searches to sign-in and a captcha, so sold comps arrive through
    # POST /api/sold from a signed-in browser instead. Set SLEEPER_EBAY_SOLD=1 to try anyway.
    ebay_sold: bool = field(default_factory=lambda: os.environ.get("SLEEPER_EBAY_SOLD", "0") == "1")
    # PSA 10 and raw sales from PriceCharting, a page every three minutes.
    sold_prices: bool = field(
        default_factory=lambda: os.environ.get("SLEEPER_SOLD_PRICES", "1") != "0"
    )
    market_reports: bool = field(
        default_factory=lambda: os.environ.get("SLEEPER_REPORT_REFRESH", "1") != "0"
    )
    pokewallet_key: str = field(
        default_factory=lambda: os.environ.get("SLEEPER_POKEWALLET_API_KEY", "").strip(),
        repr=False,
    )
    justtcg_key: str = field(
        default_factory=lambda: os.environ.get("SLEEPER_JUSTTCG_API_KEY", "").strip(),
        repr=False,
    )
    cardtrader_token: str = field(
        default_factory=lambda: os.environ.get("SLEEPER_CARDTRADER_TOKEN", "").strip(),
        repr=False,
    )
    # Browse API keyset (production, client credentials). When both are set the sweep searches
    # through the API instead of headless Chromium.
    ebay_client_id: str = field(default_factory=lambda: os.environ.get("EBAY_CLIENT_ID", ""))
    ebay_client_secret: str = field(
        default_factory=lambda: os.environ.get("EBAY_CLIENT_SECRET", "")
    )
    # Daily summary email: SMTP host, sender and recipient are on `common`.
    summary_schedule: str = field(
        default_factory=lambda: os.environ.get("SLEEPER_SUMMARY_SCHEDULE", "30 8 * * *")
    )
    headless: bool = field(default_factory=lambda: os.environ.get("SLEEPER_HEADLESS", "1") != "0")

    snipes: Snipes = field(default_factory=Snipes)

    @property
    def snipe_origin(self) -> str:
        """Match the browser's HTTPS Origin, including only a non-default port."""
        try:
            url = urlsplit(self.common.public_url)
            host, port = url.hostname, url.port
        except ValueError:
            return ""
        if url.scheme != "https" or not host or url.username is not None:
            return ""
        if url.path or url.query or url.fragment:
            return ""
        if ":" in host:
            host = f"[{host}]"
        return f"https://{host}" + ("" if port in (None, 443) else f":{port}")

    @property
    def sniping(self) -> bool:
        opts = self.snipes
        return bool(
            opts.enabled
            and self.ebay_api
            and self.common.llm_url
            and (self.common.apprise_urls.strip() or self.common.push_on)
            and self.snipe_origin
            and opts.username
            and opts.password
            and 0 < opts.percent <= 100
        )

    @property
    def ebay_api(self) -> bool:
        return bool(self.ebay_client_id and self.ebay_client_secret)

    @property
    def refs_dir(self) -> Path:
        return self.common.data_dir / "refs"

    @property
    def photos_dir(self) -> Path:
        return self.common.data_dir / "photos"

    @property
    def img_dir(self) -> Path:
        """Listing photos kept by a sweep, named by their content."""
        return self.common.data_dir / "img"


def answered_hosts(s: Settings) -> frozenset[str]:
    """The configured names. ``HostGuard`` adds this machine's own, also to an empty set."""
    hosts = guard.allowed_hosts(s.allowed_hosts, s.common.public_url)
    if hosts is None:
        log.warning(
            "Only localhost names are answered until SLEEPER_ALLOWED_HOSTS"
            " or SLEEPER_PUBLIC_URL is set"
        )
    return hosts or frozenset()


def load() -> Settings:
    s = Settings()
    for d in (s.common.data_dir, s.refs_dir, s.photos_dir, s.img_dir):
        d.mkdir(parents=True, exist_ok=True)
    old = s.common.data_dir / "cardhound.db"  # the app was called cardhound until 2026-11-05
    if old.exists() and not s.common.db_path.exists():
        # sidecars first, the database last: an interrupted move resumes on the next start
        for suffix in ("-wal", "-shm", ""):
            src = old.with_name(old.name + suffix)
            if src.exists():
                src.rename(s.common.db_path.with_name(s.common.db_path.name + suffix))
    return s
