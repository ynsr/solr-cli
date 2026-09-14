"""HTTP client for Solr Cloud: auth injection, retries, logging.

All logging goes to stderr so stdout stays pipe-safe. Verbose request/response
logging is enabled by `--verbose` (SOLR_CLI_VERBOSE); warnings (retries,
failures) print by default and are suppressed by `--quiet` (SOLR_CLI_QUIET).
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

import httpx

from .config import Profile

__all__ = ["ClientError", "NetworkError", "SolrHTTPError", "SolrClient"]


class ClientError(Exception):
    """Base class for client-side errors."""


class NetworkError(ClientError):
    """Connection failed / timed out after all retries."""


class SolrHTTPError(ClientError):
    """Solr (or a proxy in front of it) returned a non-2xx response."""

    def __init__(self, status_code: int, message: str, body: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


_RETRYABLE_STATUS = {429, 502, 503, 504}

_PROXY_ENV_VARS = ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy")


def _normalize_proxy_env() -> None:
    """Rewrite bare ``socks://`` proxy URLs to ``socks5://`` in this process.

    curl (and v2ray/clash shell snippets) treat ``socks://`` as SOCKS5, but
    httpx raises ``ValueError: Unknown scheme for proxy URL`` on it. Rewriting
    in-place before each client build keeps trust_env semantics otherwise.
    """
    for var in _PROXY_ENV_VARS:
        val = os.environ.get(var)
        if val and val.lower().startswith("socks://"):
            os.environ[var] = "socks5://" + val[len("socks://"):]


class SolrClient:
    """Synchronous httpx wrapper with retries and stderr logging."""

    def __init__(self, profile: Profile, *, verify: bool | None = None, timeout: float | None = None) -> None:
        self.profile = profile
        self._verify = profile.verify_tls if verify is None else verify
        self._timeout = profile.timeout if timeout is None else timeout
        self._client: httpx.Client | None = None

    # -- transport ---------------------------------------------------------

    def _build_client(self) -> httpx.Client:
        _normalize_proxy_env()
        headers: dict[str, str] = {
            "User-Agent": "solr-cli/0.1 (+https://github.com/ynsr/solr-cli)",
            "Accept": "application/json",
        }
        if self.profile.auth_cookie:
            headers["Cookie"] = f"{self.profile.cookie_name}={self.profile.auth_cookie}"
        if self.profile.donotintercept:
            headers["donotintercept"] = "true"
        headers.update(self.profile.extra_headers)

        auth = None
        if self.profile.username and self.profile.password:
            auth = httpx.BasicAuth(self.profile.username, self.profile.password)

        return httpx.Client(
            base_url=self.profile.url,
            headers=headers,
            auth=auth,
            verify=self._verify,
            timeout=self._timeout,
            follow_redirects=True,
            trust_env=True,  # honor HTTP(S)_PROXY / ALL_PROXY / NO_PROXY env
        )

    def _get_client(self) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            self._client = self._build_client()
        return self._client

    def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            self._client.close()

    def __enter__(self) -> "SolrClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- logging -----------------------------------------------------------

    def _log(self, msg: str) -> None:
        """Verbose-only logging (--verbose), always stderr."""
        if os.environ.get("SOLR_CLI_QUIET"):
            return
        if os.environ.get("SOLR_CLI_VERBOSE"):
            print(msg, file=sys.stderr)

    def _warn(self, msg: str) -> None:
        """Warnings print by default (suppressed by --quiet), always stderr."""
        if os.environ.get("SOLR_CLI_QUIET"):
            return
        print(msg, file=sys.stderr)

    def _short(self, body: str | None, limit: int = 200) -> str:
        if body is None:
            return ""
        return body if len(body) <= limit else body[:limit] + "…"

    # -- request core ------------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: str | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        retries: int | None = None,
        retry_delay: float | None = None,
        timeout: float | None = None,
        log_response: bool = True,
    ) -> dict[str, Any]:
        """Send a request with retry/backoff. Returns parsed JSON.

        Retries on connect errors, timeouts, and 429/5xx with exponential
        backoff. Raises NetworkError / SolrHTTPError on final failure.
        """
        response = self._send(
            method,
            path,
            json_body=json_body,
            data=data,
            headers=headers,
            params=params,
            retries=retries,
            retry_delay=retry_delay,
            timeout=timeout,
            log_response=log_response,
        )
        return self._handle_response(response, log_response=log_response)

    def get_text(
        self,
        path: str,
        params: dict[str, str] | None = None,
        *,
        retries: int | None = None,
        retry_delay: float | None = None,
        timeout: float | None = None,
    ) -> str:
        """GET a non-JSON resource (e.g. the XML managed-schema) as text."""
        response = self._send(
            "GET",
            path,
            params=params,
            retries=retries,
            retry_delay=retry_delay,
            timeout=timeout,
        )
        body = response.text
        self._log(f"<-- HTTP {response.status_code} {self._short(body)}")
        if response.is_error:
            raise SolrHTTPError(
                response.status_code,
                f"HTTP {response.status_code} from {response.request.url}: {self._short(body, 500)}",
                body=body,
            )
        return body

    def _send(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: str | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        retries: int | None = None,
        retry_delay: float | None = None,
        timeout: float | None = None,
        log_response: bool = True,
    ) -> httpx.Response:
        """Retry loop shared by request()/get_text(); returns the final response."""
        max_attempts = (retries if retries is not None else self.profile.retries) + 1
        delay = retry_delay if retry_delay is not None else self.profile.retry_delay

        client = self._get_client()
        attempt = 0
        last_error: Exception | None = None

        while attempt < max_attempts:
            attempt += 1
            try:
                self._log(f"--> {method} {client.base_url}{path} (attempt {attempt}/{max_attempts})")
                response = client.request(
                    method,
                    path,
                    json=json_body,
                    content=data.encode("utf-8") if data is not None else None,
                    headers=headers,
                    params=params,
                    timeout=timeout,
                )
            except (
                httpx.ConnectError,
                httpx.ConnectTimeout,
                httpx.ReadTimeout,
                httpx.WriteTimeout,
                httpx.PoolTimeout,
            ) as exc:
                last_error = exc
                if attempt < max_attempts:
                    self._warn(f"<-- attempt {attempt}/{max_attempts} failed: {exc}; retrying in {delay:.1f}s")
                    time.sleep(delay)
                    delay = min(delay * 2, 30.0)
                    continue
                raise NetworkError(
                    f"connection to {self.profile.url} failed after {max_attempts} attempts: {exc}"
                ) from exc

            if response.status_code in _RETRYABLE_STATUS and attempt < max_attempts:
                self._warn(
                    f"<-- HTTP {response.status_code} (attempt {attempt}/{max_attempts}); retrying in {delay:.1f}s"
                )
                time.sleep(delay)
                delay = min(delay * 2, 30.0)
                continue

            return response

        raise NetworkError(f"request to {self.profile.url}{path} failed after {max_attempts} attempts: {last_error}")

    def _handle_response(self, response: httpx.Response, *, log_response: bool = True) -> dict[str, Any]:
        body = response.text
        if log_response:
            self._log(f"<-- HTTP {response.status_code} {self._short(body)}")
        if response.is_error:
            raise SolrHTTPError(
                response.status_code,
                f"HTTP {response.status_code} from {response.request.url}: {self._short(body, 500)}",
                body=body,
            )
        content_type = response.headers.get("content-type", "")
        if "json" not in content_type:
            # Solr endpoints always return JSON; anything else is a proxy/auth wall.
            raise SolrHTTPError(
                response.status_code,
                f"expected JSON response but got content-type {content_type!r} "
                f"(likely an auth wall — cookie expired or missing?) body: {self._short(body, 300)}",
                body=body,
            )
        try:
            return response.json()
        except json.JSONDecodeError as exc:
            raise SolrHTTPError(response.status_code, f"invalid JSON in response: {exc}", body=body) from exc

    # -- convenience -------------------------------------------------------

    def get_json(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        return self.request("GET", path, params=params)
