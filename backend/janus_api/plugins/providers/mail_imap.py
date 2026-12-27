"""Reading a mailbox over IMAP (Zoho Mail, cPanel / any host's mail, Gmail or Outlook.com with
an app password), for companies that cannot forward or sign in.

- IMAPS only (port 993, TLS with the certificate checked). The host must resolve to public
  addresses only, and the connection goes to the address that was checked, so a DNS answer that
  changes in between cannot point Janus into its own network.
- Polling, not IDLE: every few minutes the worker logs in, reads what arrived since the last UID it
  saw (RFC 3501 UID SEARCH / UID FETCH), and logs out. A UIDVALIDITY change (the server renumbered
  the folder) starts again from the last few days; mail already filed is recognised by its
  Message-ID, so nothing is filed twice.
- Nothing is marked as read: messages are fetched with BODY.PEEK[] from a folder opened with
  EXAMINE (read-only), unless the admin chose "mark as read in the mailbox".
"""

import imaplib
import ipaddress
import re
import socket
import ssl
from dataclasses import dataclass
from datetime import timedelta

from janus_api.core.errors import ApiError
from janus_api.core.security import now

IMAPS_PORT = 993
TIMEOUT = 30
BATCH = 25
MAX_MESSAGE = 25 * 1024 * 1024
BACKFILL_DAYS = 7


def public_address(host: str, port: int = IMAPS_PORT) -> str:
    """The first address of a mail server that resolves only to public addresses."""
    if port != IMAPS_PORT:
        raise ApiError("imap_port_invalid", "Use IMAP over SSL on port 993.", 422)
    if not re.fullmatch(r"[A-Za-z0-9.-]{3,200}", host) or "." not in host:
        raise ApiError("imap_host_invalid", "Give the mail server's name, like imap.zoho.in.", 422)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise ApiError("imap_host_invalid", "That IMAP server name was not found.", 422) from error
    addresses = [str(info[4][0]) for info in infos]
    for address in addresses:
        if not ipaddress.ip_address(address).is_global:
            raise ApiError(
                "imap_host_invalid", "Use your email provider's public IMAP server.", 422
            )
    if not addresses:
        raise ApiError("imap_host_invalid", "That IMAP server name was not found.", 422)
    return addresses[0]


class PinnedImap(imaplib.IMAP4_SSL):
    """IMAP4_SSL that connects to an address checked beforehand, still verifying the
    certificate against the host name."""

    def __init__(self, host: str, address: str) -> None:
        self._address = address
        super().__init__(
            host, IMAPS_PORT, ssl_context=ssl.create_default_context(), timeout=TIMEOUT
        )

    def _create_socket(self, timeout: float | None = None) -> socket.socket:
        sock = socket.create_connection((self._address, self.port), timeout or TIMEOUT)
        wrapped: ssl.SSLSocket = self.ssl_context.wrap_socket(sock, server_hostname=self.host)
        return wrapped


@dataclass
class Batch:
    messages: list[bytes]
    cursor: dict[str, int]
    more: bool


def _open(host: str, username: str, password: str) -> imaplib.IMAP4_SSL:
    address = public_address(host)
    try:
        client = PinnedImap(host, address)
    except (OSError, imaplib.IMAP4.error) as error:
        raise ApiError("imap_unreachable", "The IMAP server could not be reached.", 422) from error
    try:
        client.login(username, password)
    except imaplib.IMAP4.error as error:
        _close(client)
        raise ApiError(
            "provider_auth_failed",
            "The mail server refused the login. Use an app password if the mailbox has "
            "two-step sign-in.",
            422,
        ) from error
    return client


def _close(client: imaplib.IMAP4) -> None:
    try:
        client.logout()
    except (OSError, imaplib.IMAP4.error):
        pass


def check(host: str, username: str, password: str, folder: str = "INBOX") -> None:
    """Logs in and opens the folder read-only (used before an account is saved)."""
    client = _open(host, username, password)
    try:
        status, _ = client.select(_quote(folder), readonly=True)
        if status != "OK":
            raise ApiError("imap_folder_missing", f"The mailbox has no folder {folder}.", 422)
    finally:
        _close(client)


def _quote(folder: str) -> str:
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _uids(data: list[bytes | None]) -> list[int]:
    return [int(x) for x in b" ".join(d for d in data if d).split() if x.isdigit()]


def fetch(
    host: str,
    username: str,
    password: str,
    cursor: dict[str, int],
    *,
    folder: str = "INBOX",
    mark_read: bool = False,
    backfill_days: int = BACKFILL_DAYS,
) -> Batch:
    """What arrived after the cursor's UID (at most BATCH messages), and the new cursor."""
    client = _open(host, username, password)
    try:
        status, _ = client.select(_quote(folder), readonly=not mark_read)
        if status != "OK":
            raise ApiError("imap_folder_missing", f"The mailbox has no folder {folder}.", 422)
        code = client.response("UIDVALIDITY")[1]
        validity = int(code[0]) if code and code[0] and code[0].isdigit() else 0
        last = int(cursor.get("last_uid", 0))
        if cursor.get("uidvalidity") != validity or last <= 0:
            since = (now() - timedelta(days=backfill_days)).strftime("%d-%b-%Y")
            status, data = client.uid("SEARCH", "SINCE", since)
            uids = _uids(data) if status == "OK" else []
        else:
            status, data = client.uid("SEARCH", "UID", f"{last + 1}:*")
            # "n:*" always includes the newest message, even when it is older than n.
            uids = [u for u in (_uids(data) if status == "OK" else []) if u > last]
        uids.sort()
        chosen, more = uids[:BATCH], len(uids) > BATCH
        messages: list[bytes] = []
        for uid in chosen:
            status, data = client.uid("FETCH", str(uid), "(RFC822.SIZE)")
            size = re.search(rb"RFC822\.SIZE (\d+)", b" ".join(_flat(data)))
            if size and int(size.group(1)) > MAX_MESSAGE:
                continue
            status, data = client.uid("FETCH", str(uid), "(BODY.PEEK[])")
            raw = next((part[1] for part in data if isinstance(part, tuple)), None)
            if status == "OK" and isinstance(raw, bytes):
                messages.append(raw)
                if mark_read:
                    client.uid("STORE", str(uid), "+FLAGS", "(\\Seen)")
        newest = chosen[-1] if chosen else max(last, 0)
        if cursor.get("uidvalidity") != validity and not chosen:
            # First look at an empty folder: start after whatever is there now.
            status, data = client.uid("SEARCH", "ALL")
            existing = _uids(data) if status == "OK" else []
            newest = max(existing, default=0)
        return Batch(messages, {"uidvalidity": validity, "last_uid": newest}, more)
    except (OSError, imaplib.IMAP4.error) as error:
        raise ApiError("imap_unreachable", "The IMAP server stopped answering.", 422) from error
    finally:
        _close(client)


def _flat(data: list[object]) -> list[bytes]:
    out: list[bytes] = []
    for part in data or []:
        if isinstance(part, tuple):
            out.extend(p for p in part if isinstance(p, bytes))
        elif isinstance(part, bytes):
            out.append(part)
    return out
