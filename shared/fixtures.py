"""Fictional customer sites. The single source of inventory fixture data.

Subscribed speed is the rate the customer buys today. Circuit and router limits
describe the installed equipment. All values are in Mbps.
"""

from __future__ import annotations

from dataclasses import dataclass

UNIT = "Mbps"


@dataclass(frozen=True)
class Site:
    site_id: str
    name: str
    service_id: str
    subscribed_mbps: int
    circuit_limit_mbps: int
    router_limit_mbps: int


SITES: dict[str, Site] = {
    "st-louis": Site(
        site_id="st-louis",
        name="St. Louis",
        service_id="SVC-STL-40917",
        subscribed_mbps=50,
        circuit_limit_mbps=1000,
        router_limit_mbps=2000,
    ),
    "tulsa": Site(
        site_id="tulsa",
        name="Tulsa",
        service_id="SVC-TUL-52803",
        subscribed_mbps=50,
        circuit_limit_mbps=1000,
        router_limit_mbps=100,
    ),
}


def find_site(site_id: str) -> Site | None:
    return SITES.get(site_id)
