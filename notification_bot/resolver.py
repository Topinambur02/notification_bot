from __future__ import annotations

import ipaddress

import dns.asyncresolver


class EmptyDnsAnswerError(RuntimeError):
    pass


async def resolve_ipv4(domain: str, timeout: float = 10.0) -> tuple[str, ...]:
    """Resolve and normalize all IPv4 addresses for a domain."""

    answer = await dns.asyncresolver.resolve(domain, "A", lifetime=timeout)
    unique_addresses = {record.address for record in answer}
    if not unique_addresses:
        raise EmptyDnsAnswerError(f"DNS не вернул A-записи для {domain}")

    return tuple(sorted(unique_addresses, key=ipaddress.ip_address))
